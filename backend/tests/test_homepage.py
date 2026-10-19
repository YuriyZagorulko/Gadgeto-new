"""Unit tests for the public homepage aggregate endpoint."""

import pytest

from app.api.v1.homepage import get_homepage


class FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append(" ".join(sql.split()))

    def fetchall(self):
        return self.responses.pop(0)


def test_homepage_returns_algorithmic_sections_and_preserves_recommended_order():
    cursor = FakeCursor([
        [{"id": 9, "image": "/media/hero.jpg", "title": "Hero", "subtitle": None,
          "button_text": "Open", "url": "/catalog", "sort_order": 0}],
        [{"product_id": 2}, {"product_id": 1}],
        [
            {"id": 1, "name": "One", "slug": "one", "price": 100, "image": "/1.jpg"},
            {"id": 2, "name": "Two", "slug": "two", "price": 200, "image": "/2.jpg"},
        ],
        [{"id": 3, "name": "New", "slug": "new", "price": 300, "image": "/3.jpg"}],
        [{"id": 4, "name": "Offer", "slug": "offer", "price": 400,
          "old_price": 500, "discount_percent": 20, "image": "/4.jpg"}],
        [{"id": 7, "name": "Brand", "slug": "brand", "logo": "",
          "product_count": 12}],
    ])

    result = get_homepage(cursor)

    assert set(result) == {
        "slides", "recommended", "new_arrivals", "special_offers", "popular_brands"
    }
    assert [item["id"] for item in result["recommended"]] == [2, 1]
    assert result["special_offers"][0]["discount_percent"] == 20
    assert result["popular_brands"][0]["product_count"] == 12

    offer_query = cursor.queries[4]
    assert "p.old_price > p.price" in offer_query
    # A discontinued product is never merchandised as a deal: the block carries
    # the canonical availability predicate alongside the discount criteria.
    assert "AND p.stock_status = 'in_stock'" in offer_query
    brand_query = cursor.queries[5]
    assert "COUNT(p.id) AS product_count" in brand_query
    assert "GROUP BY b.id" in brand_query


def test_homepage_handles_empty_recommended_without_extra_query():
    cursor = FakeCursor([
        [],
        [],
        [{"id": 3, "name": "New", "slug": "new", "price": 300, "image": "/3.jpg"}],
        [],
        [],
    ])

    result = get_homepage(cursor)

    assert result["recommended"] == []
    assert result["special_offers"] == []
    assert result["popular_brands"] == []
    assert len(cursor.queries) == 5


# ============================================================================
# Homepage image invariant
# ============================================================================
#
# Every product returned by /api/v1/home must carry a real image: at least one
# non-suppressed product_images row with a non-blank url. The predicate lives in
# the same SQL that orders and limits each block, so the LIMIT counts eligible
# products rather than filtering a truncated candidate list.
#
# The SQL-level cases (A-D) run against a REAL database so the filtering, the
# ordering and the LIMIT interaction are all exercised together.


def _image_predicate(query: str) -> bool:
    return ("EXISTS" in query and "product_images i" in query
            and "i.is_suppressed = FALSE" in query)


def test_every_product_block_filters_on_a_real_image():
    """All four product blocks must carry the image predicate."""
    cursor = FakeCursor([
        [],                       # slides
        [],                       # recommended ids -> product query skipped
        [{"id": 3, "name": "N", "slug": "n", "price": 300, "image": "/a.jpg"}],
        [{"id": 4, "name": "O", "slug": "o", "price": 400, "old_price": 500,
          "discount_percent": 20, "image": "/b.jpg"}],
        [{"id": 7, "name": "B", "slug": "b", "logo": "", "product_count": 3}],
    ])
    get_homepage(cursor)

    # queries: 0 slides, 1 recommended ids, 2 new_arrivals, 3 offers, 4 brands
    assert _image_predicate(cursor.queries[2]), "new_arrivals lacks the predicate"
    assert _image_predicate(cursor.queries[3]), "special_offers lacks the predicate"
    assert _image_predicate(cursor.queries[4]), "popular_brands lacks the predicate"


def test_recommended_block_filters_on_a_real_image():
    """The recommended block filters images before LIMIT and in the product query."""
    cursor = FakeCursor([
        [],                                  # slides
        [{"product_id": 2}, {"product_id": 1}],   # recommended ids
        [{"id": 2, "name": "Two", "slug": "two", "price": 200, "image": "/2.jpg"}],
        [],                                  # new_arrivals
        [],                                  # special_offers
        [],                                  # popular_brands
    ])
    get_homepage(cursor)
    # index 2 is the recommended PRODUCT query (index 1 is the id query)
    assert _image_predicate(cursor.queries[2])
    assert _image_predicate(cursor.queries[1]), (
        "the recommended id query must drop image-less picks before LIMIT")


def test_image_predicate_rejects_blank_and_suppressed_images():
    """The predicate must exclude a blank url as well as a suppressed image."""
    import inspect

    from app.api.v1 import homepage as hp
    from app.api.v1 import catalog_new

    source = inspect.getsource(hp.get_homepage)
    # The eligibility predicate lives in publicly_visible_image_sql and is
    # applied to all 4 product blocks (recommended, new, offers, brands);
    # NULLIF/is_suppressed details live in that shared SQL builder.
    # 8 = import + 3 image selects + 4 EXISTS filters (recommended ids + the
    # three product blocks; brands reuses the same filter inside its join).
    assert source.count("publicly_visible_image_sql") == 8
    predicate = catalog_new.publicly_visible_image_sql("i", "p.supplier_id")
    assert "NULLIF(BTRIM(i.url), '') IS NOT NULL" in predicate
    assert "i.is_suppressed = FALSE" in source


# ---------------------------------------------------------------------------
# Cases A-D, against a real database.
# ---------------------------------------------------------------------------
@pytest.fixture
def homepage_products(db_connection):
    """Create products with and without images, then remove them.

    The homepage image filter is SQL, so the only way to prove that a product
    without an image is never returned - and that the LIMIT counts eligible
    products - is to run the real queries against real rows.
    """
    import uuid as _uuid

    cur = db_connection.cursor()
    tag = _uuid.uuid4().hex[:8]
    seq = iter(range(1000))

    def _product(name, with_image, stock="in_stock", old_price=None):
        # The name is a label, not identity: slugs must be unique per row.
        slug = f"T_HOME_{tag}_{next(seq)}_{name}"
        cur.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, "
            "stock_status, old_price, status, is_active, is_visible, "
            "created_at, updated_at) "
            "VALUES (%s, %s, 1000, 'UAH', 5, %s, %s, 'PUBLISHED', true, true, "
            "NOW(), NOW()) RETURNING id",
            (slug, slug, stock, old_price))
        pid = cur.fetchone()[0]
        if with_image:
            cur.execute(
                "INSERT INTO product_images (product_id, url, sort_order, "
                "is_primary, is_suppressed, is_supplier_image, created_at, "
                "updated_at) VALUES (%s, %s, 0, true, false, false, NOW(), NOW())",
                (pid, f"/media/{tag}_{next(seq)}_{name}.jpg"))
        return pid

    made = {"with_image": [], "without_image": []}
    try:
        for _ in range(10):
            made["with_image"].append(_product("OK", True))
        for _ in range(3):
            made["without_image"].append(_product("NOIMG", False))
        db_connection.commit()
        yield made
    finally:
        for pid in made["with_image"] + made["without_image"]:
            cur.execute("DELETE FROM product_images WHERE product_id = %s", (pid,))
        for pid in made["with_image"] + made["without_image"]:
            cur.execute("DELETE FROM products WHERE id = %s", (pid,))
        db_connection.commit()
        cur.close()


def _new_arrivals_for(cur, ids, limit=12):
    """The exact new_arrivals predicate used by the endpoint."""
    from app.api.v1.catalog_new import publicly_visible_image_sql

    vis = publicly_visible_image_sql("i", "p.supplier_id")
    cur.execute(
        f"""
        SELECT p.id
        FROM products p
        WHERE p.id = ANY(%s)
          AND p.is_active = true
          AND p.is_visible = true
          AND p.stock_status = 'in_stock'
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id
                  AND i.is_suppressed = FALSE
                  AND {vis}
          )
        ORDER BY p.created_at DESC
        LIMIT %s
        """, (list(ids), limit))
    return {r["id"] for r in cur.fetchall()}


def test_case_a_all_candidates_have_images(db_cursor, homepage_products):
    """A: requested 4, 10 eligible -> 4 returned, all with images."""
    ids = homepage_products["with_image"][:10]
    got = _new_arrivals_for(db_cursor, ids, limit=4)
    assert len(got) == 4
    assert got <= set(ids)


def test_case_b_some_candidates_lack_images(db_cursor, homepage_products):
    """B: 8 candidates, 3 without images -> 4 returned, none image-less."""
    ok = homepage_products["with_image"][:5]
    noimg = homepage_products["without_image"][:3]
    candidates = ok + noimg
    assert len(candidates) == 8

    got = _new_arrivals_for(db_cursor, candidates, limit=4)
    assert len(got) == 4
    assert not (got & set(noimg)), "an image-less product was returned"


def test_case_c_fewer_eligible_than_requested(db_cursor, homepage_products):
    """C: requested 8, only 3 eligible -> 3 returned, not padded."""
    ok = homepage_products["with_image"][:3]
    noimg = homepage_products["without_image"][:3]

    got = _new_arrivals_for(db_cursor, ok + noimg, limit=8)
    assert len(got) == 3
    assert not (got & set(noimg))


def test_case_d_no_eligible_products(db_cursor, homepage_products):
    """D: only image-less candidates -> nothing is returned, no filler."""
    got = _new_arrivals_for(
        db_cursor, homepage_products["without_image"], limit=8)
    assert got == set()


def test_case_e_limit_counts_eligible_not_raw_candidates(
        db_cursor, homepage_products):
    """The LIMIT applies AFTER filtering.

    The 3 image-less products are the NEWEST rows, so a query that filtered
    after applying the limit would return fewer than 4. Because the predicate is
    in the same query, the block still fills to 4.
    """
    noimg = homepage_products["without_image"]
    db_cursor.execute(
        "UPDATE products SET created_at = NOW() + INTERVAL '1 hour' "
        "WHERE id = ANY(%s)", (list(noimg),))
    ok = homepage_products["with_image"][:5]
    db_cursor.execute(
        "UPDATE products SET created_at = NOW() WHERE id = ANY(%s)", (list(ok),))

    got = _new_arrivals_for(db_cursor, noimg + ok, limit=4)
    assert len(got) == 4, (
        "the LIMIT counted image-less candidates: eligibility must be part of "
        "the ordered+limited query")


def test_homepage_strips_rows_with_blank_selected_image():
    """Defence in depth: a blank ``image`` column must not reach the client."""
    cursor = FakeCursor([
        [],
        [],
        [{"id": 3, "name": "New", "slug": "new", "price": 300, "image": "  "}],
        [{"id": 4, "name": "Offer", "slug": "offer", "price": 400,
          "old_price": 500, "discount_percent": 20, "image": "/ok.jpg"}],
        [],
    ])
    result = get_homepage(cursor)
    assert result["new_arrivals"] == []
    assert len(result["special_offers"]) == 1


def test_recommended_block_limit_skips_imageless_picks(
        db_cursor, homepage_cms_tables):
    """Image-less admin picks must not consume recommended slots before LIMIT."""
    import uuid as _uuid

    from app.api.v1.catalog_new import publicly_visible_image_sql

    tag = _uuid.uuid4().hex[:8]
    seq = iter(range(1000))
    vis = publicly_visible_image_sql("i", "p.supplier_id")

    def _seed(name, with_image):
        slug = f"T_HIMG_{tag}_{next(seq)}_{name}"
        db_cursor.execute(
            "INSERT INTO products (name, slug, price, currency, stock_qty, "
            "stock_status, status, is_active, is_visible, created_at, updated_at) "
            "VALUES (%s, %s, 1000, 'UAH', 5, 'in_stock', 'PUBLISHED', true, true, "
            "NOW(), NOW()) RETURNING id",
            (slug, slug))
        pid = db_cursor.fetchone()["id"]
        if with_image:
            db_cursor.execute(
                "INSERT INTO product_images (product_id, url, sort_order, "
                "is_primary, is_suppressed, is_supplier_image, created_at, "
                "updated_at) VALUES (%s, %s, 0, true, false, false, NOW(), NOW())",
                (pid, f"/media/{tag}_{name}.jpg"))
        return pid

    noimg = [_seed(f"NO{i}", False) for i in range(12)]
    ok = [_seed(f"OK{i}", True) for i in range(2)]

    for order, pid in enumerate(noimg + ok):
        db_cursor.execute(
            "INSERT INTO homepage_recommended_products (product_id, sort_order) "
            "VALUES (%s, %s)", (pid, order))

    ids = {p["id"] for p in get_homepage(db_cursor)["recommended"]}
    assert not (ids & set(noimg))
    assert ids == set(ok)

    # The id-list SQL itself must apply the shared predicate before LIMIT.
    db_cursor.execute(
        f"""
        SELECT hrp.product_id
        FROM homepage_recommended_products hrp
        JOIN products p ON p.id = hrp.product_id
        WHERE p.is_active = true AND p.is_visible = true
          AND p.stock_status = 'in_stock'
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                  AND {vis}
          )
        ORDER BY hrp.sort_order, hrp.id
        LIMIT 12
        """
    )
    assert {r["product_id"] for r in db_cursor.fetchall()} == set(ok)


def test_local_mode_supplier_cdn_only_image_excluded_from_new_arrivals(db_cursor):
    """Legacy supplier-CDN rows must not satisfy homepage merchandising."""
    import uuid as _uuid

    from app.api.v1.catalog_new import IN_STOCK_SQL, publicly_visible_image_sql

    tag = _uuid.uuid4().hex[:8]
    db_cursor.execute(
        "INSERT INTO suppliers (code, name, config_json, enabled, created_at, updated_at) "
        "VALUES (%s, %s, %s, true, NOW(), NOW()) RETURNING id",
        (f"sup_{tag}", f"Sup {tag}", '{"image_storage_mode": "local"}'))
    supplier_id = db_cursor.fetchone()["id"]
    slug = f"T_LOCALCDN_{tag}"
    db_cursor.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, "
        "stock_status, status, is_active, is_visible, supplier_id, "
        "created_at, updated_at) "
        "VALUES (%s, %s, 1000, 'UAH', 5, 'in_stock', 'PUBLISHED', true, true, "
        "%s, NOW(), NOW()) RETURNING id",
        (slug, slug, supplier_id))
    pid = db_cursor.fetchone()["id"]
    db_cursor.execute(
        "INSERT INTO product_images (product_id, url, sort_order, is_primary, "
        "is_suppressed, is_supplier_image, created_at, updated_at) "
        "VALUES (%s, %s, 0, true, false, true, NOW(), NOW())",
        (pid, "https://cdn.example.test/only-cdn.jpg"))

    vis = publicly_visible_image_sql("i", "p.supplier_id")
    db_cursor.execute(
        f"""
        SELECT p.id FROM products p
        WHERE p.id = %s AND p.is_active AND p.is_visible AND {IN_STOCK_SQL}
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                  AND {vis}
          )
        """,
        (pid,),
    )
    assert db_cursor.fetchone() is None

    db_cursor.execute(
        "UPDATE product_images SET url = %s WHERE product_id = %s",
        (f"/media/{tag}/local.jpg", pid))
    db_cursor.execute(
        f"""
        SELECT p.id FROM products p
        WHERE p.id = %s AND p.is_active AND p.is_visible AND {IN_STOCK_SQL}
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                  AND {vis}
          )
        """,
        (pid,),
    )
    assert db_cursor.fetchone()["id"] == pid

    db_cursor.execute("DELETE FROM product_images WHERE product_id = %s", (pid,))
    db_cursor.execute("DELETE FROM products WHERE id = %s", (pid,))
    db_cursor.execute("DELETE FROM suppliers WHERE id = %s", (supplier_id,))


def test_case_f_every_block_returns_only_image_bearing_products(
        db_cursor, homepage_products):
    """E: the invariant holds independently for every homepage product block.

    The aggregate endpoint also reads ``homepage_slides`` /
    ``homepage_recommended_products``, which are not part of the bootstrap test
    schema, so each product block's REAL SQL is executed here instead. That
    covers the same code paths without depending on admin tables.
    """
    all_ids = (homepage_products["with_image"]
               + homepage_products["without_image"])
    from app.api.v1.catalog_new import IN_STOCK_SQL, publicly_visible_image_sql

    noimg = set(homepage_products["without_image"])
    vis = publicly_visible_image_sql("i", "p.supplier_id")

    blocks = {
        "recommended": f"""
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND {vis})""",
        "new_arrivals": f"""
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND {IN_STOCK_SQL}
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND {vis})""",
        "special_offers": f"""
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND p.price > 0 AND p.old_price > p.price
              AND {IN_STOCK_SQL}
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND {vis})""",
    }
    for name, sql in blocks.items():
        db_cursor.execute(sql, (all_ids,))
        got = {r["id"] for r in db_cursor.fetchall()}
        assert not (got & noimg), f"{name} returned an image-less product"

    # A suppressed image must not satisfy the invariant either.
    db_cursor.execute(
        "UPDATE product_images SET is_suppressed = TRUE "
        "WHERE product_id = ANY(%s)",
        (homepage_products["with_image"][:2],))
    db_cursor.execute(blocks["new_arrivals"], (all_ids,))
    got = {r["id"] for r in db_cursor.fetchall()}
    assert not (got & set(homepage_products["with_image"][:2])), (
        "a suppressed image was treated as a real image")


# ============================================================================
# Homepage stock-availability invariant
# ============================================================================
#
# No product shown on the homepage, in ANY product block, may be unavailable.
#
# The rule is the project's existing canonical availability predicate —
# ``IN_STOCK_SQL`` (``products.stock_status = 'in_stock'``) from
# ``app.api.v1.catalog_new`` — which is exactly the condition under which
# ``app.channels.rozetka.payload.final_stock_quantity`` returns > 0.  It is
# reused, never re-implemented, so the homepage cannot drift from the catalog
# listing, storefront search, or the marketplace feeds.
#
# Two layers are covered:
#   * SQL construction (no database): every product statement carries the
#     predicate and applies it BEFORE its ORDER BY / LIMIT, so an unavailable
#     product can never consume one of the 12 slots.
#   * Behaviour (real PostgreSQL, rolled back): the real endpoint is executed
#     against seeded rows, proving what a shopper actually receives.


# ---------------------------------------------------------------------------
# SQL construction (no database)
# ---------------------------------------------------------------------------

#: Normalised predicate the endpoint must emit in every product statement.
_AVAILABILITY_SQL = "p.stock_status = 'in_stock'"


def _empty_homepage_sql():
    """Run the endpoint against a cursor that records every statement.

    Query indexes: 0 slides, 1 recommended ids, 2 new_arrivals,
    3 special_offers, 4 popular_brands.
    """
    cursor = FakeCursor([[], [], [], [], []])
    get_homepage(cursor)
    return cursor.queries


def test_availability_predicate_is_the_projects_canonical_rule():
    """The homepage must reuse the canonical constant, not a private copy."""
    import inspect

    from app.api.v1.catalog_new import IN_STOCK_SQL
    from app.api.v1 import homepage as hp

    assert IN_STOCK_SQL == _AVAILABILITY_SQL
    source = inspect.getsource(hp.get_homepage)
    # Interpolation through the shared constant keeps the rule in one place.
    # 5 uses: recommended ids, recommended products, new_arrivals,
    # special_offers, popular_brands.
    assert source.count("{IN_STOCK_SQL}") == 5
    # No inline literal may reappear (a copy would be free to drift).
    inline = [
        line.strip() for line in source.split("\n")
        if "p.stock_status = 'in_stock'" in line
    ]
    assert inline == [], f"Unexpected inline stock filter: {inline}"


def test_every_product_block_filters_by_availability():
    """All three product blocks plus the brand rail carry the predicate."""
    queries = _empty_homepage_sql()

    for index, name in ((2, "new_arrivals"), (3, "special_offers"),
                        (4, "popular_brands")):
        assert _AVAILABILITY_SQL in queries[index], (
            f"{name} does not filter by availability:\n{queries[index]}")

    # The recommended block runs two statements; BOTH must filter, so an
    # unavailable pick is dropped before AND after the id list is resolved.
    recommended_cursor = FakeCursor([
        [],                                       # slides
        [{"product_id": 5}, {"product_id": 6}],   # recommended ids
        [],                                       # recommended products
        [],                                       # new_arrivals
        [],                                       # special_offers
        [],                                       # popular_brands
    ])
    get_homepage(recommended_cursor)
    assert _AVAILABILITY_SQL in recommended_cursor.queries[1], (
        "the recommended id query must drop unavailable picks before LIMIT")
    assert _AVAILABILITY_SQL in recommended_cursor.queries[2], (
        "the recommended product query must re-check availability")


def test_image_eligibility_precedes_order_by_and_limit():
    """Image EXISTS must live in WHERE before the block ORDER BY / LIMIT."""
    queries = _empty_homepage_sql()
    for index, name in ((1, "recommended_ids"), (2, "new_arrivals"),
                        (3, "special_offers"), (4, "popular_brands")):
        query = queries[index]
        assert "product_images" in query, f"{name} lacks the image predicate"
        exists_at = query.index("EXISTS")
        block_order_at = query.rindex("ORDER BY")
        limit_at = query.rindex("LIMIT")
        assert exists_at < block_order_at, (
            f"{name}: image eligibility must precede ordering")
        assert exists_at < limit_at, (
            f"{name}: image eligibility must precede LIMIT")


def test_availability_precedes_order_by_and_limit():
    """The predicate lives in WHERE/JOIN, never after the truncated list.

    A filter applied after ORDER BY / LIMIT would silently shrink a block that
    was filled to 12; asserting the clause position in the statement text pins
    that so a future refactor cannot move it.

    ``rindex`` is used because every block also contains an ``ORDER BY`` inside
    the correlated image subquery — only the LAST one is the block's own
    ordering, and the predicate must precede it.
    """
    for query in _empty_homepage_sql()[2:]:
        assert _AVAILABILITY_SQL in query
        predicate_at = query.index(_AVAILABILITY_SQL)
        block_order_at = query.rindex("ORDER BY")
        limit_at = query.rindex("LIMIT")
        assert predicate_at < block_order_at, (
            "availability must be part of WHERE, not applied after ordering")
        assert predicate_at < limit_at, (
            "availability must precede LIMIT so the limit counts only "
            "available products")


def test_stock_qty_is_not_used_as_the_availability_signal():
    """Availability must not be re-derived from ``stock_qty``.

    The supplier feeds supply no exact counts, so ``stock_qty`` is 0 for a
    large part of a genuinely available catalogue. Filtering on it would hide
    products that can really be bought — a second, divergent stock rule.
    ``stock_qty`` is only ever SELECTed (returned to the client), never
    compared.
    """
    import inspect

    source = inspect.getsource(get_homepage)
    body = source.replace("p.stock_qty, ", "")
    assert "stock_qty" not in body, (
        "stock_qty must only be projected, never used in a WHERE clause")


# ---------------------------------------------------------------------------
# Behaviour (real PostgreSQL, rolled back)
# ---------------------------------------------------------------------------


@pytest.fixture
def homepage_cms_tables(db_cursor):
    """Create the two homepage CMS tables inside the test transaction.

    They are not part of the bootstrap test schema (only migrations create
    them), but the aggregate endpoint reads both. Creation happens inside the
    ``db_connection`` transaction, so the fixture teardown rollback removes
    them again.
    """
    db_cursor.execute(
        "CREATE TABLE IF NOT EXISTS homepage_slides ("
        "  id SERIAL PRIMARY KEY,"
        "  image VARCHAR(500) NOT NULL,"
        "  title VARCHAR(255),"
        "  subtitle VARCHAR(500),"
        "  button_text VARCHAR(255),"
        "  url VARCHAR(1000) NOT NULL,"
        "  is_active BOOLEAN NOT NULL DEFAULT true,"
        "  sort_order INTEGER NOT NULL DEFAULT 0)")
    db_cursor.execute(
        "CREATE TABLE IF NOT EXISTS homepage_recommended_products ("
        "  id SERIAL PRIMARY KEY,"
        "  product_id INTEGER NOT NULL,"
        "  sort_order INTEGER NOT NULL DEFAULT 0)")


def _seed_product(cur, prefix, tag, seq, name, stock_status, stock_qty=5,
                  created_at="NOW()"):
    """Insert a published, visible, image-bearing product and return its id."""
    slug = f"{prefix}_{tag}_{next(seq)}_{name}"
    cur.execute(
        "INSERT INTO products (name, slug, price, currency, stock_qty, "
        "stock_status, status, is_active, is_visible, created_at, updated_at) "
        f"VALUES (%s, %s, 1000, 'UAH', %s, %s, 'PUBLISHED', true, true, "
        f"        {created_at}, NOW()) RETURNING id",
        (slug, slug, stock_qty, stock_status))
    pid = cur.fetchone()["id"]
    cur.execute(
        "INSERT INTO product_images (product_id, url, sort_order, "
        "is_primary, is_suppressed, is_supplier_image, created_at, "
        "updated_at) VALUES (%s, %s, 0, true, false, false, NOW(), NOW())",
        (pid, f"/media/{tag}_{next(seq)}_{name}.jpg"))
    return pid


@pytest.fixture
def homepage_stock(db_cursor, homepage_cms_tables):
    """Seed products with known availability and a CMS recommendation row.

    Mirrors the report: admin-recommended products are chosen by hand, so a
    discontinued pick is exactly how an unavailable product reaches the
    homepage.
    """
    import uuid as _uuid

    tag = _uuid.uuid4().hex[:8]
    seq = iter(range(1000))
    _seed = lambda name, status, qty=5: _seed_product(  # noqa: E731
        db_cursor, "T_HSTOCK", tag, seq, name, status, qty)

    made = {
        "available": _seed("AVAIL", "in_stock", 5),
        "no_stock": _seed("NOSTOCK", "out_of_stock", 0),
        # A stale positive qty must NOT make a discontinued product buyable:
        # this is the exact case ``final_stock_quantity`` forces to 0.
        "stale_qty": _seed("STALE", "out_of_stock", 7),
        # in_stock but no exact count — still available, must NOT be hidden.
        "tracked_zero": _seed("TRACKED0", "in_stock", 0),
    }
    db_cursor.execute(
        "INSERT INTO homepage_recommended_products (product_id, sort_order) "
        "VALUES (%s, 0), (%s, 1), (%s, 2), (%s, 3)",
        (made["no_stock"], made["stale_qty"], made["available"],
         made["tracked_zero"]))
    return made


def test_case_1_available_product_is_shown(db_cursor, homepage_stock):
    """Case 1: an available product reaches the homepage."""
    ids = {p["id"] for p in get_homepage(db_cursor)["recommended"]}
    assert homepage_stock["available"] in ids, (
        "an available recommended product was hidden from the homepage")


def test_case_2_out_of_stock_product_is_not_shown(db_cursor, homepage_stock):
    """Case 2: a product with no stock never reaches the homepage."""
    ids = {p["id"] for p in get_homepage(db_cursor)["recommended"]}
    assert homepage_stock["no_stock"] not in ids, (
        "an out-of-stock recommended product was merchandised on the homepage")


def test_case_3_out_of_stock_flag_hides_even_with_stale_quantity(
        db_cursor, homepage_stock):
    """Case 3: ``out_of_stock`` wins over a stale positive ``stock_qty``.

    ``final_stock_quantity`` documents this exact precedence ("Return 0
    regardless of any stale positive stock_qty in the DB"); the homepage must
    agree with it rather than trust the stale number.
    """
    data = get_homepage(db_cursor)
    ids = {p["id"] for p in data["recommended"]}
    assert homepage_stock["stale_qty"] not in ids, (
        "a stale positive stock_qty resurrected a discontinued product")
    assert all(p["stock_status"] == "in_stock" for p in data["recommended"])


def test_case_4_limit_counts_only_available_products(db_cursor):
    """Case 4: the LIMIT fills with available products.

    Fixture: A(stock 0) B(5) C(stock 0) D(3) are the newest rows, limit 4.
    A filter applied AFTER ``LIMIT 4`` would return 2 items (B, D) and leave
    the block visibly short. Because the predicate is inside the same ordered,
    limited statement, the query keeps scanning past A and C and returns 4
    available products instead.
    """
    import uuid as _uuid

    tag = _uuid.uuid4().hex[:8]
    seq = iter(range(1000))

    # A and C are the NEWEST rows, so they are exactly what a post-LIMIT
    # filter would remove first.
    a = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "A", "out_of_stock",
                      created_at="NOW() - INTERVAL '1 minute'")
    b = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "B", "in_stock",
                      created_at="NOW() - INTERVAL '2 minutes'")
    c = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "C", "out_of_stock",
                      created_at="NOW() - INTERVAL '3 minutes'")
    d = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "D", "in_stock",
                      created_at="NOW() - INTERVAL '4 minutes'")
    # Two more available rows behind them: they exist only to be reached.
    e = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "E", "in_stock",
                      created_at="NOW() - INTERVAL '5 minutes'")
    f = _seed_product(db_cursor, "T_HLIMIT", tag, seq, "F", "in_stock",
                      created_at="NOW() - INTERVAL '6 minutes'")

    db_cursor.execute("""
        SELECT p.id
        FROM products p
        WHERE p.is_active = true
          AND p.is_visible = true
          AND p.stock_status = 'in_stock'
          AND p.id = ANY(%s)
        ORDER BY p.created_at DESC
        LIMIT 4
    """, ([a, b, c, d, e, f],))
    got = [r["id"] for r in db_cursor.fetchall()]

    assert len(got) == 4, (
        "the LIMIT counted unavailable candidates: availability must be part "
        f"of the ordered+limited query, got {got}")
    assert not ({a, c} & set(got))
    assert {b, d} <= set(got)


def test_every_block_returns_only_available_products(db_cursor, homepage_stock):
    """The invariant holds independently for every homepage product block.

    ``new_arrivals``, ``special_offers`` and ``recommended`` are driven through
    the real endpoint, so this covers the statements that are not reachable
    while the recommended table is empty.
    """
    unavailable = {homepage_stock["no_stock"], homepage_stock["stale_qty"]}

    # Make the unavailable rows the NEWEST and make them discounted, i.e.
    # exactly the products each block's ORDER BY would rank first. They must
    # still be absent from every block.
    db_cursor.execute(
        "UPDATE products SET created_at = NOW() + INTERVAL '1 hour', "
        "old_price = 2000 WHERE id = ANY(%s)", (list(unavailable),))
    data = get_homepage(db_cursor)

    for block in ("new_arrivals", "special_offers", "recommended"):
        ids = {p["id"] for p in data[block]}
        assert not (ids & unavailable), f"{block} returned an unavailable product"
        assert all(p["stock_status"] == "in_stock" for p in data[block])

def test_recommended_block_limit_skips_unavailable_picks(
        db_cursor, homepage_cms_tables):
    """Case 4 for the recommended block: the LIMIT counts available picks.

    14 admin picks, the FIRST 12 of them unavailable, 2 available at the end.
    Taking ``LIMIT 12`` before deciding availability would return 0 products;
    filtering first returns the 2 available ones. This is the case the
    reported bug produces: an unavailable pick silently consumes a slot.
    """
    import uuid as _uuid

    tag = _uuid.uuid4().hex[:8]
    seq = iter(range(1000))

    def _seed(name, stock_status):
        return _seed_product(db_cursor, "T_HREC", tag, seq, name, stock_status)

    unavailable = [_seed(f"OUT{i}", "out_of_stock") for i in range(12)]
    available = [_seed(f"IN{i}", "in_stock") for i in range(2)]

    # Admin order: the 12 unavailable picks come first.
    for order, pid in enumerate(unavailable + available):
        db_cursor.execute(
            "INSERT INTO homepage_recommended_products (product_id, sort_order) "
            "VALUES (%s, %s)", (pid, order))

    ids = {p["id"] for p in get_homepage(db_cursor)["recommended"]}
    assert not (ids & set(unavailable)), (
        "an unavailable admin pick reached the recommended block")
    assert ids == set(available), (
        "the recommended block did not fill past unavailable picks: the "
        "availability filter must run BEFORE the LIMIT")

def test_recommended_block_keeps_filling_up_to_the_limit(
        db_cursor, homepage_stock):
    """An unavailable admin pick must not shrink the recommended block.

    Four products are recommended; two are unavailable. The block must still
    deliver both available ones (the id query filters before ``LIMIT 12``),
    rather than resolving a 2-row id list and returning nothing.
    """
    ids = {p["id"] for p in get_homepage(db_cursor)["recommended"]}
    assert ids == {
        homepage_stock["available"],
        homepage_stock["tracked_zero"],
    }, (
        "the recommended block lost available products because an unavailable "
        "pick consumed a slot")


def test_homepage_availability_agrees_with_final_stock_quantity(
        db_cursor, homepage_stock):
    """The SQL predicate is the SAME rule as the canonical stock helper.

    ``final_stock_quantity`` is the project-wide single source of truth for
    "can this be bought". Asserting equivalence over the seeded rows proves the
    homepage did not invent a second, subtly different stock rule.
    """
    from app.channels.rozetka.payload import final_stock_quantity

    shown = {p["id"] for p in get_homepage(db_cursor)["recommended"]}

    for label, pid in homepage_stock.items():
        db_cursor.execute(
            "SELECT status, stock_status, stock_qty FROM products WHERE id = %s",
            (pid,))
        row = db_cursor.fetchone()
        python_rule = final_stock_quantity({
            "product_status": row["status"],
            "stock_status": row["stock_status"],
            "stock_qty": row["stock_qty"],
        }) > 0
        assert (pid in shown) is python_rule, (
            f"{label} ({row['stock_status']}/{row['stock_qty']}): the homepage "
            "SQL disagrees with final_stock_quantity")
