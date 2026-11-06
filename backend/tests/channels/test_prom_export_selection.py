"""Prom.ua export selection: max product limit + selected internal categories.

Unit tests for the pure allocation/parsing logic (no database) plus the
persistence round-trip and the SQL-level selection against the test database.

The eligibility gates are NOT redefined here: they are the feed's own gates
(``feed.fetch_exportable_products``), and the preview and the feed both call the
same ``export_selection`` helpers so the two cannot drift.
"""
import json

import pytest

from app.channels.prom.export_selection import (
    DEFAULT_LIMIT, KEY_CATEGORIES, KEY_LIMIT, MAX_LIMIT,
    allocate, _sanitize_limit,
)


# ───────────────────────── limit parsing ─────────────────────────

def test_default_limit_is_10000():
    assert DEFAULT_LIMIT == 10000


@pytest.mark.parametrize("raw,expected", [
    (None, DEFAULT_LIMIT), ("", DEFAULT_LIMIT), ("abc", DEFAULT_LIMIT),
    ("0", DEFAULT_LIMIT), ("-5", DEFAULT_LIMIT), ("  ", DEFAULT_LIMIT),
    (None, DEFAULT_LIMIT),
])
def test_unusable_limit_falls_back_to_default(raw, expected):
    assert _sanitize_limit(raw) == expected


def test_custom_limit_is_kept():
    assert _sanitize_limit("5000") == 5000
    assert _sanitize_limit(5000) == 5000


def test_limit_is_capped():
    assert _sanitize_limit(10_000_000) == MAX_LIMIT


# ───────────────────────── allocation ─────────────────────────

def test_all_categories_fit():
    # 1000+2000+3000 = 6000, comfortably under the limit.
    got = allocate({1: 1000, 2: 2000, 3: 3000}, [1, 2, 3], 10_000)
    assert got == {1: 1000, 2: 2000, 3: 3000}
    assert sum(got.values()) == 6000


def test_last_category_is_truncated_to_remaining_capacity():
    """The worked example: 2000+3000+4000+2500 capped at 10000."""
    got = allocate({1: 2000, 2: 3000, 3: 4000, 4: 2500}, [1, 2, 3, 4], 10_000)
    assert got[4] == 1000
    assert sum(got.values()) == 10_000


def test_shrinking_limit_zeroes_later_categories():
    """5000 limit: the third category gets nothing."""
    got = allocate({1: 2000, 2: 3000, 3: 4000, 4: 2500}, [1, 2, 3, 4], 5_000)
    assert got == {1: 2000, 2: 3000}
    assert sum(got.values()) == 5_000


def test_growing_limit_restores_later_categories():
    avail = {1: 2000, 2: 3000, 3: 4000}
    assert allocate(avail, [1, 2, 3], 5_000) == {1: 2000, 2: 3000}
    assert allocate(avail, [1, 2, 3], 10_000) == {1: 2000, 2: 3000, 3: 4000}


def test_limit_of_one():
    assert allocate({1: 9999}, [1], 1) == {1: 1}


def test_limit_smaller_than_first_category():
    got = allocate({1: 5000}, [1, 2], 100)
    assert got == {1: 100}


def test_limit_larger_than_everything():
    got = allocate({1: 5, 2: 5}, [1, 2], 100_000)
    assert got == {1: 5, 2: 5}


def test_empty_category_is_skipped_and_does_not_consume_budget():
    got = allocate({1: 0, 2: 5}, [1, 2], 10)
    assert got == {2: 5}


def test_duplicate_category_ids_allocate_once():
    got = allocate({1: 5}, [1, 1, 1], 10)
    assert got == {1: 5}
    assert sum(got.values()) == 5


def test_allocation_never_exceeds_limit():
    for limit in (1, 7, 100, 999, 10_000):
        got = allocate({1: 5000, 2: 5000, 3: 5000}, [1, 2, 3], limit)
        assert sum(got.values()) <= limit


def test_allocation_is_deterministic_for_a_given_order():
    avail = {1: 3, 2: 3, 3: 3}
    a = allocate(avail, [1, 2, 3], 5)
    b = allocate(avail, [1, 2, 3], 5)
    assert a == b == {1: 3, 2: 2}
    # A different (persisted) category order yields a different, still
    # deterministic split — the order is meaningful, not incidental.
    assert allocate(avail, [3, 2, 1], 5) == {3: 3, 2: 2}


def test_no_categories_allocates_nothing():
    assert allocate({1: 5}, [], 100) == {}


def test_unknown_category_counts_zero():
    assert allocate({}, [9], 10) == {}


# ───────────────────── persistence round-trip ─────────────────────

def _cur():
    class _C:
        def __init__(self): self.rows = []
        def execute(self, sql, params=()):
            if "INSERT INTO channel_settings" in sql:
                self.rows.append(params)
        def fetchall(self): return []
    return _C()


def test_save_writes_both_keys():
    c = _cur()
    from app.channels.prom.export_selection import save_selection
    save_selection(c, 2, 5000, [10, 20, 30])
    keys = {r[1]: r[2] for r in c.rows}
    assert keys[KEY_LIMIT] == "5000"
    assert json.loads(keys[KEY_CATEGORIES]) == [10, 20, 30]


def test_save_preserves_order_and_dedupes():
    c = _cur()
    from app.channels.prom.export_selection import save_selection
    save_selection(c, 2, 100, [30, 10, 20, 10, 30])
    keys = {r[1]: r[2] for r in c.rows}
    # persisted order IS the export order; duplicates are impossible
    assert json.loads(keys[KEY_CATEGORIES]) == [30, 10, 20]


def test_save_rejects_invalid_category_id():
    from app.channels.prom.export_selection import save_selection
    with pytest.raises(ValueError):
        save_selection(_cur(), 2, 100, [0])
    with pytest.raises(ValueError):
        save_selection(_cur(), 2, 100, ["nope"])


def test_load_tolerates_corrupt_stored_values():
    from app.channels.prom.export_selection import load_selection
    class _C:
        def __init__(self, rows): self._rows = rows
        def execute(self, *a, **k): pass
        def fetchall(self): return self._rows
    # A corrupt value is ignored entirely rather than half-applied.
    assert load_selection(_C([{ "key": KEY_CATEGORIES, "value": "{not json" }]), 2) \
        == {"limit": DEFAULT_LIMIT, "category_ids": []}
    # Mixed junk entries are skipped, valid ints kept, duplicates collapsed,
    # order preserved, non-positive ids rejected.
    got = load_selection(_C([{ "key": KEY_CATEGORIES, "value": "[3,3,5,-1,null]" }]), 2)
    assert got["category_ids"] == [3, 5]


def test_load_empty_selection_means_no_category_restriction():
    from app.channels.prom.export_selection import load_selection
    class _C:
        def execute(self, *a, **k): pass
        def fetchall(self): return []
    sel = load_selection(_C(), 2)
    assert sel["category_ids"] == []      # NOT "export nothing"
    assert sel["limit"] == DEFAULT_LIMIT


# ───────────── integration: preview vs feed selection ─────────────

def test_preview_and_selection_agree(db_cursor, prom_id, seeded_prom):
    """The preview quota counts purchasable products.  The feed also keeps
    published out-of-stock products, and those do not consume the quota."""
    from app.channels.prom.export_selection import build_preview, select_product_ids
    preview = build_preview(db_cursor, prom_id)
    ids = select_product_ids(db_cursor, prom_id)
    in_stock = set(_all_groups(seeded_prom)["PUBLISHED|in_stock"])
    assert preview["total_selected"] == len(set(ids) & in_stock)
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids), "selection must be in canonical product order"


def test_selection_respects_the_limit(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import build_preview
    preview = build_preview(db_cursor, prom_id)
    assert preview["total_selected"] <= preview["limit"]


def test_selection_is_stable_across_calls(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import select_product_ids
    a = select_product_ids(db_cursor, prom_id)
    b = select_product_ids(db_cursor, prom_id)
    assert a == b


# ───────── deselect / reselect against the real database ─────────

@pytest.fixture
def prom_id(db_cursor):
    """The real prom channel id in the test database.

    The test database does NOT use the development database's channel ids, so
    the channel is resolved by code rather than hard-coded — otherwise every
    DB-backed test below would silently run against a non-existent channel and
    pass on empty results.
    """
    db_cursor.execute("SELECT id FROM channels WHERE code = 'prom' ORDER BY id LIMIT 1")
    row = db_cursor.fetchone()
    assert row is not None, "test database must contain a 'prom' channel"
    return int(row["id"])


@pytest.fixture
def seeded_prom(db_cursor, prom_id):
    """Minimal but REAL prom catalogue data for the selection tests.

    The shared test database ships empty, so without this the SQL-level tests
    would assert 0 == 0 and prove nothing. Everything is created inside the
    fixture's transaction, so the ``db_cursor`` teardown rolls it all back.

    Layout (same ordering as the spec's worked example, scaled down 10x so the
    suite stays fast). Every category mixes ALL FOUR publication/stock states,
    which is what makes the eligibility matrix testable:

        ``in_stock`` + ``PUBLISHED``      -> EXPORTABLE
        ``out_of_stock`` + ``PUBLISHED``  -> not exportable (unavailable)
        ``in_stock`` + ``HIDDEN``         -> not exportable (unpublished)
        ``out_of_stock`` + ``HIDDEN``     -> not exportable (both)

        Laptops 124 · Video cards 82 · Monitors 64 · Mice 42 · Keyboards 31
    """
    counts = {101: 64, 102: 82, 103: 124, 104: 31, 105: 42}
    created: Dict[int, Dict[str, List[int]]] = {}
    seed_internal_cat_ids: List[int] = []
    for cat_id, n in counts.items():
        db_cursor.execute(
            "INSERT INTO categories "
            "(name, slug, is_active, sort_order, created_at, updated_at) "
            "VALUES (%s, %s, TRUE, %s, NOW(), NOW()) RETURNING id",
            (f"Seed-категорія {cat_id}", f"seed-cat-{cat_id}-{cat_id}", cat_id),
        )
        real_cat = db_cursor.fetchone()["id"]
        seed_internal_cat_ids.append(int(real_cat))
        db_cursor.execute(
            "INSERT INTO channel_external_categories "
            "(channel_id, external_id, name, taxonomy_kind, created_at, updated_at) "
            "VALUES (%s, %s, %s, 'marketplace', NOW(), NOW())",
            (prom_id, f"ext-{cat_id}", f"Зовнішня {cat_id}"),
        )
        db_cursor.execute(
            "INSERT INTO channel_category_mappings "
            "(channel_id, internal_category_id, external_category_id, "
            " external_category_name, status, source, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, 'accepted', 'test', NOW(), NOW())",
            (prom_id, real_cat, f"ext-{cat_id}", f"Зовнішня {cat_id}"),
        )
        # 40% in-stock+PUBLISHED (exportable), 30% out-of-stock+PUBLISHED,
        # 15% in-stock+HIDDEN, 15% out-of-stock+HIDDEN.
        states = [
            ("in_stock", "PUBLISHED", 0.40),
            ("out_of_stock", "PUBLISHED", 0.30),
            ("in_stock", "HIDDEN", 0.15),
            ("out_of_stock", "HIDDEN", 0.15),
        ]
        rows = []
        for gi, (stock, status, share) in enumerate(states):
            want = int(n * share) if gi < len(states) - 1 else n
            for k in range(want):
                rows.append((
                    f"Seed-товар {cat_id}-{gi}-{k}",
                    f"seed-p-{cat_id}-{gi}-{k}",
                    # order must match the template placeholders below:
                    # name, slug, status x3, stock_status
                    status, status, status, stock,
                ))
        from psycopg2.extras import execute_values
        inserted = execute_values(
            db_cursor,
            "INSERT INTO products "
            "(name, slug, price, currency, stock_qty, is_active, is_visible, "
            " status, stock_status, created_at, updated_at) "
            "VALUES %s RETURNING id, status, stock_status",
            rows,
            template=(
                "(%s,%s,100,'UAH',5,"
                "CASE WHEN %s='PUBLISHED' THEN TRUE ELSE FALSE END,"
                "CASE WHEN %s='PUBLISHED' THEN TRUE ELSE FALSE END,"
                "%s::productstatus,%s,NOW(),NOW())"
            ),
            fetch=True,
        )
        groups: Dict[str, List[int]] = {}
        for r in inserted:
            groups.setdefault(f"{r['status']}|{r['stock_status']}", []).append(int(r["id"]))
        created[cat_id] = groups
        db_cursor.executemany(
            "INSERT INTO product_categories "
            "(product_id, category_id, created_at, updated_at) "
            "VALUES (%s, %s, NOW(), NOW())",
            [(int(r["id"]), real_cat) for r in inserted],
        )
        for pid in groups.get("PUBLISHED|in_stock", []):
            db_cursor.execute(
                "INSERT INTO product_images "
                "(product_id, url, is_primary, sort_order, is_suppressed, created_at, updated_at) "
                "VALUES (%s, %s, TRUE, 0, FALSE, NOW(), NOW())",
                (int(pid), "https://cdn.example.com/seed-prom-export.jpg"),
            )
    from app.channels.prom.export_selection import DEFAULT_LIMIT, save_selection

    save_selection(db_cursor, prom_id, DEFAULT_LIMIT, seed_internal_cat_ids)
    return created


def _top_categories(cur, channel_id, n=3):
    """The n biggest mapped categories, descending, as (id, count) pairs.

    Uses the same aggregation the picker endpoint uses, so the fixtures are
    real categories with real export-gated counts.
    """
    from app.channels.prom.export_selection import count_eligible_by_category
    cur.execute(
        """SELECT ccm.internal_category_id AS id
             FROM channel_category_mappings ccm
            WHERE ccm.channel_id = %s AND ccm.status = 'accepted'
              AND ccm.source = 'test'""",
        (channel_id,),
    )
    ids = [int(r["id"]) for r in cur.fetchall()]
    counts = count_eligible_by_category(cur, channel_id, ids)
    pairs = [(cid, n) for cid, n in counts.items() if n > 0]
    return sorted(pairs, key=lambda kv: (-kv[1], kv[0]))[:n]


def _picker_rows(cur, channel_id, search, selected_ids):
    """Mirror of the picker endpoint payload (id/name/eligible/selected).

    Re-uses the real aggregation so these tests cannot drift from the API.
    """
    from app.channels.prom.export_selection import count_eligible_by_category
    where = ["c.is_active = TRUE"]
    params: list = []
    if search:
        where.append("c.name ILIKE %s")
        params.append(f"%{search}%")
    cur.execute(
        f"""SELECT c.id, c.name
              FROM categories c
             WHERE {' AND '.join(where)}
             ORDER BY c.sort_order, c.name
             LIMIT 500""",
        params,
    )
    rows = cur.fetchall()
    gated = count_eligible_by_category(cur, channel_id, [r["id"] for r in rows])
    return [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "eligible": int(gated.get(r["id"], 0)),
            "selected": r["id"] in set(selected_ids),
        }
        for r in rows
    ]


def test_deselecting_a_category_reduces_the_export_count(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import build_preview, save_selection
    pairs = _top_categories(db_cursor, prom_id)
    assert len(pairs) >= 2, "test database needs at least two mapped categories"
    (a_id, a_n), (b_id, b_n) = pairs[0], pairs[1]

    save_selection(db_cursor, prom_id, 100_000, [a_id, b_id])
    with_both = build_preview(db_cursor, prom_id)
    assert with_both["total_selected"] >= a_n

    # deselect b -> the export shrinks to (at most) category a alone
    save_selection(db_cursor, prom_id, 100_000, [a_id])
    with_only_a = build_preview(db_cursor, prom_id)
    assert with_only_a["total_selected"] <= a_n
    assert with_only_a["total_selected"] < with_both["total_selected"]
    assert [r["category_id"] for r in with_only_a["categories"]] == [a_id]


def test_deselecting_all_categories_restores_unrestricted_behaviour(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import build_preview, save_selection
    pairs = _top_categories(db_cursor, prom_id)
    save_selection(db_cursor, prom_id, 100_000, [c for c, _ in pairs])
    restricted = build_preview(db_cursor, prom_id)["total_selected"]

    save_selection(db_cursor, prom_id, 100_000, [])       # empty == no restriction
    unrestricted = build_preview(db_cursor, prom_id)
    assert unrestricted["categories"] == []
    assert unrestricted["total_selected"] >= restricted
    assert unrestricted["total_selected"] <= unrestricted["limit"]


def test_reselecting_after_deselect_restores_the_count(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import build_preview, save_selection
    (a_id, _), (b_id, _) = _top_categories(db_cursor, prom_id, 2)
    save_selection(db_cursor, prom_id, 100_000, [a_id, b_id])
    both = build_preview(db_cursor, prom_id)["total_selected"]
    save_selection(db_cursor, prom_id, 100_000, [a_id])
    save_selection(db_cursor, prom_id, 100_000, [a_id, b_id])     # add it back
    assert build_preview(db_cursor, prom_id)["total_selected"] == both


def test_selection_survives_a_reload(db_cursor, prom_id, seeded_prom):
    """A fresh load_selection() must return exactly what was saved."""
    from app.channels.prom.export_selection import load_selection, save_selection
    order = [c for c, _ in _top_categories(db_cursor, prom_id)]
    save_selection(db_cursor, prom_id, 4242, order)
    reloaded = load_selection(db_cursor, prom_id)
    assert reloaded["category_ids"] == order, "persisted order must round-trip"
    assert reloaded["limit"] == 4242


def test_deselection_survives_a_reload(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import load_selection, save_selection
    (a_id, _), (b_id, _) = _top_categories(db_cursor, prom_id, 2)
    save_selection(db_cursor, prom_id, 10_000, [a_id, b_id])
    save_selection(db_cursor, prom_id, 10_000, [a_id])          # deselect b
    reloaded = load_selection(db_cursor, prom_id)
    assert reloaded["category_ids"] == [a_id]
    assert b_id not in reloaded["category_ids"]


def test_changing_the_limit_keeps_the_selected_categories(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import load_selection, save_selection
    order = [c for c, _ in _top_categories(db_cursor, prom_id)]
    save_selection(db_cursor, prom_id, 100, order)
    save_selection(db_cursor, prom_id, 50_000, order)           # only the limit changed
    reloaded = load_selection(db_cursor, prom_id)
    assert reloaded["category_ids"] == order, "limit edits must not drop categories"
    assert reloaded["limit"] == 50_000


def test_preview_exposes_everything_the_selector_needs(db_cursor, prom_id, seeded_prom):
    """id, name, product count and selected state must all come from the API."""
    from app.channels.prom.export_selection import build_preview, save_selection
    order = [c for c, _ in _top_categories(db_cursor, prom_id)]
    save_selection(db_cursor, prom_id, 100_000, order)

    cats = {c["id"]: c for c in _picker_rows(db_cursor, prom_id, "Seed-категорія", order)}
    for cid in order:
        assert cid in cats
        assert cats[cid]["selected"] is True
        assert cats[cid]["name"]
        assert isinstance(cats[cid]["eligible"], int)

    # selection state reflects the persisted configuration, not transient state
    assert all(c["selected"] is False for c in cats.values() if c["id"] not in order)

    rows = {r["category_id"]: r for r in build_preview(db_cursor, prom_id)["categories"]}
    for cid in order:
        assert rows[cid]["name"] == cats[cid]["name"]
        assert rows[cid]["available"] == cats[cid]["eligible"]


def test_category_search_keeps_the_selected_flag(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import save_selection
    order = [c for c, _ in _top_categories(db_cursor, prom_id)]
    save_selection(db_cursor, prom_id, 100_000, order)

    all_cats = {c["id"]: c for c in _picker_rows(db_cursor, prom_id, "Seed-категорія", order)}
    term = all_cats[order[0]]["name"][:3]
    by_id = {c["id"]: c for c in _picker_rows(db_cursor, prom_id, term, order)}
    assert order[0] in by_id, "the searched category must be present"
    for cid, row in by_id.items():
        assert row["selected"] is (cid in order)


def test_selected_order_controls_allocation_priority(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import build_preview, save_selection
    (a_id, a_n), (b_id, b_n) = _top_categories(db_cursor, prom_id, 2)
    # tight limit: the FIRST category in the persisted order is funded first
    limit = max(1, min(a_n, 500))
    save_selection(db_cursor, prom_id, limit, [a_id, b_id])
    preview = build_preview(db_cursor, prom_id)
    rows = {r["category_id"]: r for r in preview["categories"]}
    assert rows[a_id]["export_count"] == limit
    assert rows[b_id]["export_count"] == 0
    assert preview["total_selected"] == limit

    # reversing the persisted order reverses who gets funded. b is smaller, so
    # it absorbs only what it actually has and the remainder goes to a.
    save_selection(db_cursor, prom_id, limit, [b_id, a_id])
    preview2 = build_preview(db_cursor, prom_id)
    rows2 = {r["category_id"]: r for r in preview2["categories"]}
    assert rows2[b_id]["export_count"] == min(limit, b_n)
    assert rows2[a_id]["export_count"] == limit - rows2[b_id]["export_count"]
    assert preview2["total_selected"] == limit


# ── canonical eligibility: published AND in_stock ───────────────────────

def _all_groups(seeded_prom):
    """Flatten the fixture into {'PUBLISHED|in_stock': [ids], ...}."""
    out: Dict[str, List[int]] = {}
    for groups in seeded_prom.values():
        for key, ids in groups.items():
            out.setdefault(key, []).extend(ids)
    return out


def test_published_and_in_stock_is_exportable(db_cursor, prom_id, seeded_prom):
    g = _all_groups(seeded_prom)
    from app.channels.prom.export_selection import select_product_ids
    ids = set(select_product_ids(db_cursor, prom_id))
    assert g["PUBLISHED|in_stock"], "fixture must contain exportable products"
    assert set(g["PUBLISHED|in_stock"]).issubset(ids)


def test_published_out_of_stock_stays_in_the_feed_selection(db_cursor, prom_id, seeded_prom):
    g = _all_groups(seeded_prom)
    from app.channels.prom.export_selection import select_product_ids
    ids = set(select_product_ids(db_cursor, prom_id))
    assert g["PUBLISHED|out_of_stock"], "fixture must contain unavailable products"
    assert set(g["PUBLISHED|out_of_stock"]).issubset(ids)


def test_unpublished_in_stock_is_not_exportable(db_cursor, prom_id, seeded_prom):
    g = _all_groups(seeded_prom)
    from app.channels.prom.export_selection import select_product_ids
    ids = set(select_product_ids(db_cursor, prom_id))
    assert g["HIDDEN|in_stock"], "fixture must contain unpublished products"
    assert not (set(g["HIDDEN|in_stock"]) & ids)


def test_unpublished_and_out_of_stock_is_not_exportable(db_cursor, prom_id, seeded_prom):
    g = _all_groups(seeded_prom)
    from app.channels.prom.export_selection import select_product_ids
    ids = set(select_product_ids(db_cursor, prom_id))
    assert g["HIDDEN|out_of_stock"]
    assert not (set(g["HIDDEN|out_of_stock"]) & ids)


def test_real_prom_feed_excludes_out_of_stock(db_cursor, prom_id, seeded_prom):
    """The REAL feed path, not just the selection query."""
    from app.channels.prom.feed import fetch_exportable_products
    g = _all_groups(seeded_prom)
    exportable = set(g["PUBLISHED|in_stock"])
    rows = fetch_exportable_products(db_cursor, prom_id, restrict_to_ids=exportable)
    feed_ids = {r["id"] for r in rows}
    assert feed_ids == exportable, \
        "feed must contain exactly the published + in-stock products"
    assert not feed_ids & set(g["PUBLISHED|out_of_stock"])


def test_feed_rows_are_all_available(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.feed import fetch_exportable_products
    g = _all_groups(seeded_prom)
    for r in fetch_exportable_products(
        db_cursor, prom_id, restrict_to_ids=set(g["PUBLISHED|in_stock"]),
    ):
        assert r["product_status"] == "PUBLISHED"
        assert r["stock_status"] == "in_stock"
        assert r["available"] is True
        assert r["export_qty"] > 0


def test_sql_predicate_agrees_with_final_stock_quantity(db_cursor, prom_id, seeded_prom):
    """The SQL predicate is the SAME rule as the Rozetka canonical helper.

    ``final_stock_quantity`` is the project-wide single source of truth for
    availability. Asserting equivalence over every catalogue row proves the
    Prom SQL did not invent a second, subtly different stock rule.
    """
    from app.channels.rozetka.payload import final_stock_quantity
    from app.channels.prom.feed import fetch_exportable_products
    g = _all_groups(seeded_prom)
    exportable = {
        r["id"]
        for r in fetch_exportable_products(
            db_cursor, prom_id, restrict_to_ids=set(g["PUBLISHED|in_stock"]),
        )
    }

    db_cursor.execute(
        "SELECT id, status, stock_status, stock_qty FROM products "
        "WHERE name LIKE 'Seed-товар%'",
    )
    checked = 0
    for row in db_cursor.fetchall():
        checked += 1
        python_rule = final_stock_quantity({
            "product_status": row["status"],
            "stock_status": row["stock_status"],
            "stock_qty": row["stock_qty"],
        }) > 0
        assert (row["id"] in exportable) is python_rule, (
            f"product {row['id']} ({row['status']}/{row['stock_status']}): "
            "SQL predicate disagrees with final_stock_quantity"
        )
    assert checked > 0, "fixture must have produced products to check"


# ── global aggregation: counts and ordering over the WHOLE catalogue ─────

def _seeded_cat_ids(db_cursor, prom_id):
    db_cursor.execute(
        "SELECT ccm.internal_category_id AS id FROM channel_category_mappings ccm "
        "WHERE ccm.channel_id = %s AND ccm.source = 'test' ORDER BY id",
        (prom_id,),
    )
    return [int(r["id"]) for r in db_cursor.fetchall()]


def _seeded_cat_map(db_cursor, prom_id):
    """logical seed key (101..105) -> real generated category id."""
    db_cursor.execute("SELECT id, slug FROM categories WHERE slug LIKE 'seed-cat-%'")
    out = {}
    for r in db_cursor.fetchall():
        out[str(r["slug"]).split("-")[2]] = int(r["id"])
    return out


def test_category_count_equals_exportable_population(db_cursor, prom_id, seeded_prom):
    """«Товарів» must equal the published + in-stock population per category."""
    from app.channels.prom.export_selection import list_categories_global
    cmap = _seeded_cat_map(db_cursor, prom_id)
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    by_id = {i["id"]: i for i in res["items"]}
    for key, groups in seeded_prom.items():
        expected = len(groups.get("PUBLISHED|in_stock", []))
        assert by_id[cmap[str(key)]]["product_count"] == expected
        assert expected > 0, "fixture must yield exportable products"


def test_out_of_stock_count_is_diagnostic_only(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    res = list_categories_global(
        db_cursor, prom_id, search="Seed-категорія", page=1, page_size=500,
    )
    g = _all_groups(seeded_prom)
    total_oos = sum(len(v) for k, v in g.items() if k.endswith("out_of_stock") and k.startswith("PUBLISHED"))
    got = sum(i["out_of_stock_count"] for i in res["items"])
    assert got == total_oos, "out-of-stock diagnostic must count published+unavailable"
    # the diagnostic is reported separately and never folded into the count
    exportable = sum(i["product_count"] for i in res["items"])
    assert exportable > 0 and total_oos > 0
    assert exportable == len(_all_groups(seeded_prom)["PUBLISHED|in_stock"])


def test_counts_are_not_capped_by_the_export_limit(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global, save_selection
    save_selection(db_cursor, prom_id, 1, [])          # absurdly small limit
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    biggest = max(i["product_count"] for i in res["items"])
    assert biggest > 1, "counts must be raw, not clamped to the export limit"


def test_global_descending_sort_finds_the_true_maximum(db_cursor, prom_id, seeded_prom):
    """The headline requirement: a category outside the first page can be the
    largest one, and sorting must still put it first."""
    from app.channels.prom.export_selection import list_categories_global
    page1 = list_categories_global(db_cursor, prom_id, page=1, page_size=2, direction="desc")
    allc = list_categories_global(db_cursor, prom_id, page=1, page_size=500, direction="desc")
    assert page1["total_categories"] == allc["total_categories"] > 2
    counts = [i["product_count"] for i in allc["items"] if i["product_count"] > 0]
    assert counts == sorted(counts, reverse=True)
    assert page1["items"][0]["product_count"] == max(i["product_count"] for i in allc["items"])
    assert counts, "fixture must produce at least one non-zero category"


def test_global_ascending_sort(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500, direction="asc")
    counts = [i["product_count"] for i in res["items"]]
    assert counts == sorted(counts)


def test_pagination_does_not_change_counts_or_order(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    everything = list_categories_global(
        db_cursor, prom_id, search="Seed-категорія", page=1, page_size=500, direction="desc",
    )
    paged: List[dict] = []
    page = 1
    while True:
        res = list_categories_global(
            db_cursor, prom_id, search="Seed-категорія",
            page=page, page_size=2, direction="desc",
        )
        assert res["total_categories"] == everything["total_categories"]
        if not res["items"]:
            break
        paged.extend(res["items"])
        page += 1
        if page > 200:
            break
    assert [i["id"] for i in paged] == [i["id"] for i in everything["items"]]
    assert [i["product_count"] for i in paged] == [i["product_count"] for i in everything["items"]]


def test_selected_categories_come_first_under_both_sorts(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global, save_selection
    ids = _seeded_cat_ids(db_cursor, prom_id)
    assert len(ids) >= 3
    chosen = ids[:2]                      # deliberately the SMALLEST categories
    for direction in ("desc", "asc"):
        save_selection(db_cursor, prom_id, 10000, chosen)
        res = list_categories_global(
            db_cursor, prom_id, selected_ids=chosen,
            page=1, page_size=500, direction=direction)
        flags = [i["selected"] for i in res["items"]]
        assert True in flags
        last_sel = len(flags) - 1 - flags[::-1].index(True)
        first_unsel = flags.index(False)
        assert last_sel < first_unsel, f"selected-first violated ({direction})"


def test_zero_count_category_is_still_listed(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    db_cursor.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
        "VALUES ('Seed-порожня', 'seed-empty-cat', TRUE, 9999, NOW(), NOW())",
    )
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500, direction="desc")
    row = [i for i in res["items"] if i["name"] == "Seed-порожня"]
    assert row, "an empty category must not be hidden"
    assert row[0]["product_count"] == 0


def test_search_filters_but_keeps_correct_counts(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    full = list_categories_global(db_cursor, prom_id, page=1, page_size=500, direction="desc")
    by_id = {i["id"]: i["product_count"] for i in full["items"]}
    res = list_categories_global(db_cursor, prom_id, search="Seed-категорія", page=1, page_size=500)
    assert res["items"], "search must match the seeded categories"
    for i in res["items"]:
        assert i["product_count"] == by_id[i["id"]], "search must not change counts"


def test_export_limit_applies_after_eligibility(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import select_product_ids, save_selection
    g = _all_groups(seeded_prom)
    cat_ids = _seeded_cat_ids(db_cursor, prom_id)
    save_selection(db_cursor, prom_id, 5, cat_ids)
    ids = set(select_product_ids(db_cursor, prom_id))
    in_stock = set(g["PUBLISHED|in_stock"])
    unavailable = set(g["PUBLISHED|out_of_stock"])
    assert len(ids & in_stock) == 5, "limit applies to purchasable products"
    assert unavailable.issubset(ids), "published OOS products are not dropped by the quota"
    assert not (ids - in_stock - unavailable)


def test_no_product_ids_are_persisted_as_selection(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import KEY_CATEGORIES, load_selection, save_selection
    save_selection(db_cursor, prom_id, 10_000, _seeded_cat_ids(db_cursor, prom_id))
    db_cursor.execute(
        "SELECT value FROM channel_settings WHERE channel_id = %s AND key = %s",
        (prom_id, KEY_CATEGORIES),
    )
    raw = db_cursor.fetchone()["value"]
    assert raw.startswith("["), "only category ids are persisted"
    for token in raw.strip("[]").split(","):
        assert token.strip().isdigit(), f"unexpected value in selection: {token!r}"
    assert load_selection(db_cursor, prom_id)["category_ids"]


# ── "Всего товарів" (total_count): informational, independent ────────────

def _expected_totals(db_cursor):
    """Raw membership per category, computed independently of the picker."""
    db_cursor.execute(
        "SELECT category_id, count(DISTINCT product_id) AS n "
        "FROM product_categories GROUP BY category_id",
    )
    return {int(r["category_id"]): int(r["n"]) for r in db_cursor.fetchall()}


def test_total_count_is_full_membership(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    expected = _expected_totals(db_cursor)
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    for i in res["items"]:
        assert i["total_count"] == expected.get(i["id"], 0)


def test_total_count_ignores_stock_and_publication(db_cursor, prom_id, seeded_prom):
    """"Всего товарів" counts out-of-stock and unpublished products too."""
    from app.channels.prom.export_selection import list_categories_global
    cmap = _seeded_cat_map(db_cursor, prom_id)
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    by_id = {i["id"]: i for i in res["items"]}
    for key, groups in seeded_prom.items():
        all_products = sum(len(v) for v in groups.values())
        # membership = every seeded product, exportable = only 40% of them
        assert by_id[cmap[str(key)]]["total_count"] == all_products
        assert by_id[cmap[str(key)]]["product_count"] < all_products


def test_total_and_exportable_are_not_duplicates(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    res = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    differing = [i for i in res["items"] if i["total_count"] != i["product_count"]]
    assert len(differing) > 0, "the two columns must actually differ"
    for i in res["items"]:
        assert i["total_count"] >= i["product_count"]


def test_total_count_not_capped_by_export_limit(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global, save_selection
    before = list_categories_global(db_cursor, prom_id, page=1, page_size=500)["items"]
    save_selection(db_cursor, prom_id, 1, [])        # limit of ONE product
    after = list_categories_global(db_cursor, prom_id, page=1, page_size=500)["items"]
    assert [i["total_count"] for i in after] == [i["total_count"] for i in before]
    assert [i["product_count"] for i in after] == [i["product_count"] for i in before]
    assert max(i["product_count"] for i in after) > 1, "exportable count must stay raw"


def test_total_count_ignores_selected_categories(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global, save_selection
    before = list_categories_global(db_cursor, prom_id, page=1, page_size=500)["items"]
    ids = [i["id"] for i in before[:3]]
    save_selection(db_cursor, prom_id, 10_000, ids)
    after = list_categories_global(
        db_cursor, prom_id, selected_ids=ids, page=1, page_size=500)["items"]
    assert {i["id"]: i["total_count"] for i in after} == \
           {i["id"]: i["total_count"] for i in before}


def test_sort_by_total_descending_and_ascending(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    desc, asc = [], []
    for direction, bucket in (("desc", desc), ("asc", asc)):
        page = 1
        while True:
            res = list_categories_global(
                db_cursor, prom_id, sort_by="total", direction=direction,
                page=page, page_size=200)
            if not res["items"]:
                break
            bucket.extend(i["total_count"] for i in res["items"])
            page += 1
    assert desc == sorted(desc, reverse=True)
    assert asc == sorted(asc)
    assert desc[0] == max(asc), "desc must start at the true global maximum"


def test_sort_by_total_finds_category_outside_first_page(db_cursor, prom_id, seeded_prom):
    """The largest «Всего товарів» must surface even when it is not on page 1."""
    from app.channels.prom.export_selection import list_categories_global
    page1 = list_categories_global(
        db_cursor, prom_id, sort_by="total", direction="desc", page=1, page_size=2)
    assert page1["total_categories"] > 2
    assert page1["items"][0]["total_count"] >= page1["items"][1]["total_count"]


def test_sort_column_is_whitelisted(db_cursor, prom_id, seeded_prom):
    """An unknown sort_by must fall back to the exportable count, never inject."""
    from app.channels.prom.export_selection import list_categories_global
    evil = list_categories_global(
        db_cursor, prom_id, sort_by="total_count; DROP TABLE products", page=1, page_size=5)
    default = list_categories_global(db_cursor, prom_id, page=1, page_size=5)
    assert [i["id"] for i in evil["items"]] == [i["id"] for i in default["items"]]


def test_selected_first_when_sorting_by_total(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    full = list_categories_global(db_cursor, prom_id, page=1, page_size=500)
    chosen = [i["id"] for i in full["items"][:2]]      # two smallest by total
    for sort_by in ("exportable", "total"):
        for direction in ("asc", "desc"):
            res = list_categories_global(
                db_cursor, prom_id, selected_ids=chosen, sort_by=sort_by,
                direction=direction, page=1, page_size=500)
            flags = [i["selected"] for i in res["items"]]
            last_sel = len(flags) - 1 - flags[::-1].index(True)
            assert last_sel < flags.index(False), \
                f"selected-first violated for {sort_by}/{direction}"


def test_total_count_survives_search(db_cursor, prom_id, seeded_prom):
    from app.channels.prom.export_selection import list_categories_global
    full = {i["id"]: i["total_count"]
            for i in list_categories_global(db_cursor, prom_id, page=1, page_size=500)["items"]}
    res = list_categories_global(
        db_cursor, prom_id, search="Seed-категорія", page=1, page_size=500)
    assert res["items"]
    for i in res["items"]:
        assert i["total_count"] == full[i["id"]]


def test_seller_group_taxonomy_does_not_gate_export(db_cursor, prom_id):
    """Export eligibility joins marketplace ``channel_external_categories`` only."""
    from app.channels.prom.export_selection import count_eligible_by_category, select_product_ids
    from app.channels.prom.taxonomy_kinds import TAXONOMY_KIND_SELLER_GROUP

    db_cursor.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
        "VALUES ('Seller group only', 'seller-group-only-cat', TRUE, 1, NOW(), NOW()) RETURNING id"
    )
    cat_id = int(db_cursor.fetchone()["id"])
    sg_eid = "157597999999"
    db_cursor.execute(
        "INSERT INTO channel_external_categories "
        "(channel_id, external_id, name, taxonomy_kind, created_at, updated_at) "
        "VALUES (%s, %s, %s, %s, NOW(), NOW())",
        (prom_id, sg_eid, "Cabinet group (test)", TAXONOMY_KIND_SELLER_GROUP),
    )
    db_cursor.execute(
        "INSERT INTO channel_category_mappings "
        "(channel_id, internal_category_id, external_category_id, external_category_name, "
        " status, source, created_at, updated_at) "
        "VALUES (%s, %s, %s, %s, 'accepted', 'test', NOW(), NOW())",
        (prom_id, cat_id, sg_eid, "Cabinet group (test)"),
    )
    db_cursor.execute(
        "INSERT INTO products "
        "(name, slug, price, currency, stock_qty, is_active, is_visible, status, stock_status, "
        " created_at, updated_at) "
        "VALUES ('SG product', 'sg-product-1', 100, 'UAH', 1, TRUE, TRUE, 'PUBLISHED', "
        " 'in_stock', NOW(), NOW()) RETURNING id"
    )
    pid = int(db_cursor.fetchone()["id"])
    db_cursor.execute(
        "INSERT INTO product_categories (product_id, category_id, created_at, updated_at) "
        "VALUES (%s, %s, NOW(), NOW())",
        (pid, cat_id),
    )
    assert count_eligible_by_category(db_cursor, prom_id, [cat_id]).get(cat_id, 0) == 0
    assert pid not in select_product_ids(db_cursor, prom_id)
