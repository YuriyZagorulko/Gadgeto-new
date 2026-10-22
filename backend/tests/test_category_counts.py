"""Phase 5 — live category counts and public category-API consistency.

Regressions guarded here:

1. **Stale ``categories.product_count`` leaking into live behaviour.** The column
   has no writer in the application and is wrong in both directions
   (``komplektuyuchi`` stored 0 / real 1,578; ``monitory-2`` stored 54 / real 0).
   No public catalog query may select it any more.
2. **Inactive categories served as public catalog pages.** ``/categories``
   filtered ``is_active`` while ``/categories/{slug}`` did not, so
   ``uncategorized`` and ``monitory-2`` were indexable 200 pages excluded from
   the sitemap. Both must now agree, and an inactive slug must 404.
3. **Double counting.** A product assigned to both a parent and a descendant is
   reachable through two join paths in the subtree closure, so the count must be
   ``COUNT(DISTINCT products.id)``. Category assignments are not guaranteed to be
   mutually exclusive, even though today's data happens to be.
4. **Count/listing drift.** The count and ``GET /products?category=`` must apply
   identical eligibility, otherwise a page can promise products it does not show.

Unit tests: no database connection required. One test at the end runs a purely
synthetic, read-only SQL statement and skips itself if no DB is reachable.
"""

import pytest
from fastapi import HTTPException

from app.api.v1.catalog_new import (
    get_category,
    list_categories,
    list_homepage_categories,
)
from app.services.category_counts import (
    IN_STOCK_PRODUCT_PREDICATE,
    LIVE_IN_STOCK_PRODUCT_PREDICATE,
    LIVE_PRODUCT_PREDICATE,
    live_in_stock_subtree_count,
    live_in_stock_subtree_counts,
    live_visible_direct_count,
    live_visible_descendant_count,
    live_visible_subtree_count,
    live_visible_subtree_counts,
)


class FakeCursor:
    """psycopg2-cursor stand-in that replays results in the order they are asked for.

    A single ``results`` queue is consumed by both ``fetchone()`` and
    ``fetchall()``, exactly like a real cursor whose result set advances per
    statement. Each queue item is either a dict (single row) or a list of dicts
    (row set), which keeps the call order of a multi-statement handler honest —
    the earlier revision returned the same row for every ``fetchone()`` and so
    could not model the breadcrumb walk.
    """

    def __init__(self, results=None):
        self.results = list(results or [])
        self.queries = []
        self.params = []
        self.connection = self  # handlers call cur.connection.close()

    def execute(self, sql, params=None):
        self.queries.append(" ".join(sql.split()))
        self.params.append(params)

    def _next(self):
        if not self.results:
            return None
        item = self.results.pop(0)
        if isinstance(item, list):
            return item
        return [item]

    def fetchone(self):
        rows = self._next() or []
        return rows[0] if rows else None

    def fetchall(self):
        return self._next() or []

    def close(self):
        pass


def all_sql(cur):
    return " || ".join(cur.queries)


# ===========================================================================
# 1. Eligibility predicate
# ===========================================================================


class TestEligibilityPredicate:
    def test_requires_active_and_visible(self):
        assert "p.is_active = true" in LIVE_PRODUCT_PREDICATE
        assert "p.is_visible = true" in LIVE_PRODUCT_PREDICATE

    def test_does_not_filter_stock(self):
        """Out-of-stock products stay listed and stay counted (design decision).

        Stock changes must not make a category's inventory count jump around,
        and an OOS product keeps a valid canonical URL, so the count must not
        apply a stock filter that the listing does not apply by default.
        """
        assert "stock" not in LIVE_PRODUCT_PREDICATE.lower()


# ===========================================================================
# 2. Helper query shape
# ===========================================================================


class TestHelperQueryShape:
    def test_single_count_uses_count_distinct(self):
        cur = FakeCursor([{"product_count": 7}])
        assert live_visible_subtree_count(cur, 1) == 7
        sql = all_sql(cur)
        assert "COUNT(DISTINCT p.id)" in sql
        assert "product_categories pc ON pc.category_id = s.descendant_id" in sql
        assert "products p ON p.id = pc.product_id" in sql
        assert LIVE_PRODUCT_PREDICATE in sql

    def test_direct_and_descendant_counts_also_deduplicate(self):
        for fn in (live_visible_direct_count, live_visible_descendant_count):
            cur = FakeCursor([{"product_count": 3}])
            fn(cur, 1)
            assert "COUNT(DISTINCT p.id)" in all_sql(cur)

    def test_batch_query_groups_by_ancestor(self):
        cur = FakeCursor([[{"id": 1, "product_count": 5},
                        {"id": 2, "product_count": 0}]])
        assert live_visible_subtree_counts(cur) == {1: 5, 2: 0}
        sql = all_sql(cur)
        assert "GROUP BY s.ancestor_id" in sql
        assert "COUNT(DISTINCT p.id)" in sql

    def test_never_reads_the_stale_column(self):
        """No helper may select or filter on ``categories.product_count``."""
        for fn, args, result in (
            (live_visible_subtree_count, (1,), [{"product_count": 1}]),
            (live_visible_subtree_counts, (), [{"id": 1, "product_count": 1}]),
            (live_visible_direct_count, (1,), [{"product_count": 1}]),
            (live_visible_descendant_count, (1,), [{"product_count": 1}]),
        ):
            cur = FakeCursor(result)
            fn(cur, *args)
            sql = all_sql(cur)
            assert "categories.product_count" not in sql, f"{fn.__name__} reads the stale column"
            # `product_count` may only ever appear as the output alias.
            assert "product_count," not in sql, f"{fn.__name__} selects the stale column"
            assert "product_count)" not in sql

    def test_subtree_cte_includes_self(self):
        """The closure must start from the category itself (path length 0)."""
        cur = FakeCursor([{"product_count": 1}])
        live_visible_subtree_count(cur, 42)
        sql = all_sql(cur)
        assert "SELECT c.id, c.id" in sql  # (ancestor_id, descendant_id) seed
        assert "ch.parent_id = s.descendant_id" in sql

    def test_descendant_count_excludes_self(self):
        cur = FakeCursor([{"product_count": 4}])
        live_visible_descendant_count(cur, 9)
        assert "s.descendant_id <> s.ancestor_id" in all_sql(cur)
        assert cur.params[0] == (9,)


class TestHelperResults:
    def test_zero_and_none_are_normalised_to_zero(self):
        assert live_visible_subtree_count(FakeCursor([]), 1) == 0
        assert live_visible_subtree_count(FakeCursor([{"product_count": None}]), 1) == 0
        assert live_visible_direct_count(FakeCursor([{"product_count": None}]), 1) == 0
        assert live_visible_descendant_count(FakeCursor([]), 1) == 0

    def test_categories_without_inventory_are_absent_from_the_batch_map(self):
        """Absent key means "no eligible products"; callers use .get(id, 0)."""
        cur = FakeCursor([[{"id": 1, "product_count": 4}]])
        counts = live_visible_subtree_counts(cur)
        assert 99 not in counts
        assert counts.get(99, 0) == 0


# ===========================================================================
# 3. get_category — inactive categories must 404
# ===========================================================================


ACTIVE_CATEGORY = {
    "id": 5, "name": "Комплектуючі", "slug": "komplektuyuchi", "parent_id": 4,
    "description": "<p>text</p>", "is_active": True, "seo_title": "T", "seo_description": "D",
}


class TestGetCategoryActiveSemantics:
    def test_lookup_filters_inactive_categories(self):
        cur = FakeCursor([ACTIVE_CATEGORY, []])
        get_category("komplektuyuchi", cur)
        assert "WHERE slug = %s AND is_active = true" in all_sql(cur)

    def test_inactive_or_unknown_slug_returns_404(self):
        # The lookup matches nothing for an inactive slug exactly as for an
        # unknown one, and both surface as 404.
        for slug in ("uncategorized", "monitory-2", "does-not-exist"):
            cur = FakeCursor([])
            with pytest.raises(HTTPException) as exc:
                get_category(slug, cur)
            assert exc.value.status_code == 404, slug

    def test_no_redirect_response_is_raised(self):
        """A 404 is data semantics; Phase 5 makes no SEO decision here."""
        cur = FakeCursor([])
        with pytest.raises(HTTPException) as exc:
            get_category("uncategorized", cur)
        assert exc.value.status_code == 404
        assert "RedirectResponse" not in all_sql(cur)

    def test_children_are_active_only(self):
        """An inactive child 404s, so it must not be advertised as a subcategory."""
        cur = FakeCursor([ACTIVE_CATEGORY, []])
        get_category("komplektuyuchi", cur)
        assert "parent_id = %s AND is_active = true" in cur.queries[1]

    def test_breadcrumbs_stop_at_an_inactive_ancestor(self):
        """The trail must not link an ancestor that now 404s.

        Ancestor 4 is inactive, so it is omitted and the walk stops; the active
        category still renders, with a shorter breadcrumb.
        """
        cur = FakeCursor([ACTIVE_CATEGORY, []])  # children, then ancestor 4 -> inactive
        result = get_category("komplektuyuchi", cur)
        assert result["breadcrumbs"] == []
        assert "id = %s AND is_active = true" in cur.queries[2]

    def test_breadcrumbs_collected_root_first(self):
        parent = {"id": 4, "name": "Комп'ютери", "slug": "kompyutery", "parent_id": None}
        cur = FakeCursor([ACTIVE_CATEGORY, [], [parent]])
        result = get_category("komplektuyuchi", cur)
        assert [b["slug"] for b in result["breadcrumbs"]] == ["kompyutery"]

    def test_detail_returns_image(self):
        row = dict(ACTIVE_CATEGORY, image="/images/categories/kompyutery.webp")
        cur = FakeCursor([row, [], None, [{"id": 5, "product_count": 1}]])
        result = get_category("komplektuyuchi", cur)
        assert result["image"] == "/images/categories/kompyutery.webp"
        assert "image" in cur.queries[0]

    def test_product_count_is_the_live_value(self):
        # lookup, children, ancestor (no row -> walk stops), live counts
        cur = FakeCursor([ACTIVE_CATEGORY, [], None, [{"id": 5, "product_count": 1578}]])
        result = get_category("komplektuyuchi", cur)
        assert result["product_count"] == 1578
        # The stale column is not selected anywhere in the handler.
        assert "categories.product_count" not in all_sql(cur)
        assert "product_count," not in cur.queries[0]


# ===========================================================================
# 4. Tree endpoints
# ===========================================================================


class TestListCategories:
    def test_counts_come_from_the_live_batch_query(self):
        cur = FakeCursor([
            # tree rows: root + its child
            [{"id": 1, "name": "Root", "slug": "root", "parent_id": None, "is_active": True, "seo_title": ""},
             {"id": 2, "name": "Child", "slug": "child", "parent_id": 1, "is_active": True, "seo_title": ""}],
            # live visible counts for both
            [{"id": 1, "product_count": 12}, {"id": 2, "product_count": 5}],
            # live in-stock counts
            [{"id": 1, "product_count": 7}, {"id": 2, "product_count": 2}],
        ])
        result = list_categories(cur)
        # `total` counts every active category, not just the roots.
        assert result["total"] == 2
        root = result["items"][0]
        assert root["product_count"] == 12
        assert root["in_stock_product_count"] == 7
        assert root["children"][0]["product_count"] == 5
        assert root["children"][0]["in_stock_product_count"] == 2

    def test_stale_column_is_not_selected(self):
        cur = FakeCursor([[], [], []])
        list_categories(cur)
        assert "product_count" not in cur.queries[0]
        assert "categories.product_count" not in all_sql(cur)

    def test_tree_shape_and_active_filter_unchanged(self):
        """The sitemap consumes this endpoint, so its shape must not move."""
        cur = FakeCursor([[], [], []])
        list_categories(cur)
        assert "WHERE is_active = true" in cur.queries[0]
        assert "ORDER BY COALESCE(sort_order, 0), name" in cur.queries[0]

    def test_tree_selects_and_returns_image(self):
        cur = FakeCursor([
            [{"id": 1, "name": "Комп'ютери", "slug": "kompyutery", "parent_id": None,
              "is_active": True, "seo_title": "",
              "image": "/images/categories/kompyutery.webp"}],
            [{"id": 1, "product_count": 3}],
            [{"id": 1, "product_count": 1}],
        ])
        result = list_categories(cur)
        assert result["items"][0]["image"] == "/images/categories/kompyutery.webp"
        assert "image" in cur.queries[0]

    def test_uses_batch_queries_not_one_per_node(self):
        cur = FakeCursor([
            [{"id": i, "name": f"c{i}", "slug": f"c{i}", "parent_id": None,
              "is_active": True, "seo_title": ""} for i in range(1, 50)],
            [{"id": i, "product_count": i} for i in range(1, 50)],
            [{"id": i, "product_count": max(0, i - 1)} for i in range(1, 50)],
        ])
        list_categories(cur)
        assert len(cur.queries) == 3, "tree counts must cost exactly two batch statements"

    def test_in_stock_zero_when_absent_from_batch_map(self):
        cur = FakeCursor([
            [{"id": 1, "name": "Empty", "slug": "empty", "parent_id": None,
              "is_active": True, "seo_title": "", "image": None}],
            [{"id": 1, "product_count": 4}],
            [],
        ])
        result = list_categories(cur)
        assert result["items"][0]["product_count"] == 4
        assert result["items"][0]["in_stock_product_count"] == 0


class TestListHomepageCategories:
    def test_root_selection_uses_live_counts_not_the_stale_column(self):
        cur = FakeCursor([
            [{"id": 1, "product_count": 10}, {"id": 2, "product_count": 0}],  # live batch
            [{"id": 1}, {"id": 2}],                                            # roots
            [{"id": 1, "name": "A", "slug": "a", "parent_id": None, "is_active": True, "seo_title": ""}],
            [],                                                                 # children
        ])
        result = list_homepage_categories(cur)
        # Root 2 has no eligible product anywhere in its subtree and is dropped.
        assert [r["slug"] for r in result["items"]] == ["a"]
        assert "SUM(s.product_count)" not in all_sql(cur)
        assert "HAVING" not in all_sql(cur)

    def test_parent_with_only_descendant_inventory_is_kept(self):
        """The regression the stale column caused: a parent stores 0 but is real."""
        cur = FakeCursor([
            [{"id": 5, "product_count": 1578}],  # live: komplektuyuchi subtree
            [{"id": 5}],                          # it is an active root
            [{"id": 5, "name": "K", "slug": "k", "parent_id": None, "is_active": True, "seo_title": ""}],
            [],
        ])
        result = list_homepage_categories(cur)
        assert len(result["items"]) == 1
        assert result["items"][0]["product_count"] == 1578

    def test_limit_of_eight_preserved(self):
        top8 = list(range(1, 9))  # ids 1..8 have the highest live counts
        cur = FakeCursor([
            [{"id": i, "product_count": 100 - i} for i in range(1, 13)],  # live batch
            [{"id": i} for i in range(1, 13)],                            # 12 active roots
            [{"id": i, "name": f"r{i}", "slug": f"r{i}",
              "parent_id": None, "is_active": True, "seo_title": ""} for i in top8],  # roots fetch
            [],                                                           # children
        ])
        result = list_homepage_categories(cur)
        assert len(result["items"]) == 8, "only the top 8 roots may be returned"
        requested = [p[0] for p in cur.params
                     if p and isinstance(p[0], (list, tuple))]
        assert requested, "root ids must be passed to SQL"
        assert max(len(ids) for ids in requested) == 8, "LIMIT of 8 must be preserved"
        # Ordered by live inventory, descending.
        assert [r["id"] for r in result["items"]] == top8


# ===========================================================================
# 5. In-stock subtree counts (catalog root cards)
# ===========================================================================


class TestInStockSubtreeCounts:
    def test_predicate_matches_catalog_in_stock_sql(self):
        from app.api.v1.catalog_new import IN_STOCK_SQL

        assert IN_STOCK_PRODUCT_PREDICATE == IN_STOCK_SQL
        assert IN_STOCK_PRODUCT_PREDICATE in LIVE_IN_STOCK_PRODUCT_PREDICATE
        assert LIVE_PRODUCT_PREDICATE in LIVE_IN_STOCK_PRODUCT_PREDICATE

    def test_in_stock_batch_uses_count_distinct_and_stock_filter(self):
        cur = FakeCursor([{"id": 1, "product_count": 2}])
        assert live_in_stock_subtree_counts(cur) == {1: 2}
        sql = all_sql(cur)
        assert "COUNT(DISTINCT p.id)" in sql
        assert IN_STOCK_PRODUCT_PREDICATE in sql

    def test_in_stock_single_category(self):
        cur = FakeCursor([{"product_count": 3}])
        assert live_in_stock_subtree_count(cur, 9) == 3
        assert cur.params[-1] == (9,)


# ===========================================================================
# 6. Double counting — SQL semantics on a real engine (read-only, synthetic)
# ===========================================================================


DOUBLE_COUNT_SQL = """
WITH RECURSIVE
cats(id, parent_id) AS (
    VALUES (1, NULL::int), (2, 1), (3, 2), (4, 1)
),
pc(product_id, category_id) AS (
    -- Product 100 is assigned to BOTH the root (1) and a deep descendant (3),
    -- so a subtree walk from 1 reaches it through two different join paths.
    VALUES (100, 1), (100, 3), (200, 2), (300, 4), (400, 3)
),
prods(id, is_active, is_visible) AS (
    VALUES (100, true, true), (200, true, true),
           (300, true, false),   -- hidden    -> never counted
           (400, false, true),   -- inactive -> never counted
           (500, true, true)     -- assigned to nothing
),
subtree(ancestor_id, descendant_id) AS (
    SELECT id, id FROM cats
    UNION ALL
    SELECT s.ancestor_id, c.id FROM subtree s JOIN cats c ON c.parent_id = s.descendant_id
)
SELECT a.ancestor_id AS id, COUNT(DISTINCT p.id) AS product_count
FROM subtree a
JOIN pc ON pc.category_id = a.descendant_id
JOIN prods p ON p.id = pc.product_id AND p.is_active AND p.is_visible
GROUP BY a.ancestor_id
ORDER BY a.ancestor_id
"""

# A category whose only product is ineligible produces NO group at all — the
# inner joins drop it. Absence is how the batch helper encodes "0", which is
# exactly why callers must use .get(id, 0).
EXPECTED_DOUBLE_COUNT = {1: 2, 2: 2, 3: 1}


def test_double_counting_semantics_against_postgres():
    """A product on both a parent and a descendant must be counted once.

    Purely synthetic (VALUES-based) and read-only: it creates no table, writes
    no row and never touches application data, so it is safe on any connection.
    Expected:
      root(1) -> 200 (self) + 100 (via cat 2 and again via cat 3) = 2, NOT 3
      cat 2   -> 200 (self) + 100 (descendant 3)                  = 2
      cat 3   -> 100 only                                          = 1
      cat 4   -> 300 is not visible                                = 0
    Skips itself when no database is reachable, so the DB-free suite stays green.
    """
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        from app.core.db_connect import DB
        conn = psycopg2.connect(DB)
    except Exception as exc:  # no DB in this environment
        pytest.skip(f"no database reachable: {exc}")

    try:
        with conn.cursor() as cur:
            cur.execute(DOUBLE_COUNT_SQL)
            got = {r[0]: r[1] for r in cur.fetchall()}
    finally:
        conn.rollback()
        conn.close()

    assert got == EXPECTED_DOUBLE_COUNT, f"double-count/eligibility regression: {got}"
    # Without DISTINCT the root would report 3 instead of 2.
    assert got[1] == 2
    # cat 4 only holds a non-visible product -> absent from the map, reads as 0.
    assert got.get(4, 0) == 0
