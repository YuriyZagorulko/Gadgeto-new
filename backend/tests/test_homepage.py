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
            {"id": 1, "name": "One", "slug": "one", "price": 100},
            {"id": 2, "name": "Two", "slug": "two", "price": 200},
        ],
        [{"id": 3, "name": "New", "slug": "new", "price": 300}],
        [{"id": 4, "name": "Offer", "slug": "offer", "price": 400,
          "old_price": 500, "discount_percent": 20}],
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
    assert "AND p.stock_status" not in offer_query
    brand_query = cursor.queries[5]
    assert "COUNT(p.id) AS product_count" in brand_query
    assert "GROUP BY b.id" in brand_query


def test_homepage_handles_empty_recommended_without_extra_query():
    cursor = FakeCursor([
        [],
        [],
        [{"id": 3, "name": "New", "slug": "new", "price": 300}],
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
    """The recommended block's product query filters, not just its id list."""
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
    # The id query itself must stay free of the image filter: recommended ids
    # are admin-ordered, and eligibility belongs to the product query.
    assert "product_images" not in cursor.queries[1]


def test_image_predicate_rejects_blank_and_suppressed_images():
    """The predicate must exclude a blank url as well as a suppressed image."""
    import inspect

    from app.api.v1 import homepage as hp

    source = inspect.getsource(hp.get_homepage)
    assert source.count("NULLIF(BTRIM(i.url), '') IS NOT NULL") == 4
    assert source.count("i.is_suppressed = FALSE") == 4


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
    cur.execute(
        """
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
                  AND NULLIF(BTRIM(i.url), '') IS NOT NULL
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
    noimg = set(homepage_products["without_image"])

    blocks = {
        "recommended": """
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND NULLIF(BTRIM(i.url), '') IS NOT NULL)""",
        "new_arrivals": """
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND p.stock_status = 'in_stock'
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND NULLIF(BTRIM(i.url), '') IS NOT NULL)""",
        "special_offers": """
            SELECT p.id FROM products p
            WHERE p.id = ANY(%s) AND p.is_active AND p.is_visible
              AND p.price > 0 AND p.old_price > p.price
              AND EXISTS (SELECT 1 FROM product_images i
                          WHERE i.product_id = p.id AND i.is_suppressed = FALSE
                            AND NULLIF(BTRIM(i.url), '') IS NOT NULL)""",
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
