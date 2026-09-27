"""Storefront search must not return products that are not currently available.

The storefront search page (``GET /api/v1/products?q=``, see
``frontend/src/app/[locale]/search/page.tsx`` → ``buildProductsApiUrl``) and the
header type-ahead (``GET /api/v1/search``, proxied by the Next.js rewrite
``/api/search``) both used to return out-of-stock products: a shopper searching
for a part was shown items that could not be bought. The requirement is that
search offers only what is available, and the fix belongs in SQL — not in the
frontend and not behind a hidden element.

Two layers are covered:

* :class:`TestSearchSql` (no database) runs the real handlers against a cursor
  that records SQL, proving the availability predicate reaches every statement
  — including the ``COUNT(*)`` — and precedes ``LIMIT``/``OFFSET``.
* :class:`TestSearchResults` (real PostgreSQL, rolled back) seeds in-stock and
  out-of-stock products and runs the real query, proving what a shopper
  actually gets, that ``total`` and pagination are computed after the
  exclusion, and that browsing behaviour is untouched.
"""

import pytest
from starlette.datastructures import QueryParams

from app.api.v1.catalog_new import (
    IN_STOCK_SQL,
    list_products,
    search_products,
)


# ---------------------------------------------------------------------------
# SQL construction (no database)
# ---------------------------------------------------------------------------


class RecordingCursor:
    """Records every statement; answers each ``COUNT(*)`` with a preset value."""

    def __init__(self, counts):
        self.counts = list(counts)
        self.statements = []
        self._rows = []
        self.connection = self  # handlers call cur.connection.close()

    def execute(self, sql, params=None):
        self.statements.append(" ".join(str(sql).split()))
        self._rows = []

    def fetchone(self):
        return {"count": self.counts.pop(0)}

    def fetchall(self):
        return self._rows

    def close(self):
        pass


def _statements(counts):
    """Run ``search_products`` and return the normalised SQL it produced."""
    cur = RecordingCursor(counts)
    search_products(q="ssd", page=1, page_size=20, cur=cur)
    return cur.statements


@pytest.mark.unit
class TestSearchSql:
    """``GET /api/v1/search`` must carry the availability predicate in SQL."""

    def test_every_statement_filters_by_availability(self):
        # counts=[3] -> full-text match found, so the full-text branch runs.
        for stmt in _statements([3]):
            assert IN_STOCK_SQL in stmt, f"statement does not filter availability:\n{stmt}"

    def test_count_query_is_filtered_so_total_is_accurate(self):
        """The COUNT must exclude unavailable products, not just the page."""
        count_stmts = [s for s in _statements([3]) if "count(*)" in s.lower()]
        assert count_stmts, "expected a COUNT(*) statement"
        for stmt in count_stmts:
            assert IN_STOCK_SQL in stmt, f"total would count unavailable products:\n{stmt}"

    def test_availability_filter_precedes_pagination(self):
        """Exclusion happens in WHERE, before ordering and LIMIT/OFFSET.

        Both are anchored on the *last* occurrence: the statement's SELECT list
        contains its own subqueries with their own ``ORDER BY``/``LIMIT``.
        """
        for stmt in _statements([3]):
            if "LIMIT %s OFFSET %s" not in stmt:
                continue  # a COUNT statement, checked separately
            where_at = stmt.rindex(" WHERE ")
            order_at = stmt.rindex("ORDER BY")
            assert where_at < stmt.index(IN_STOCK_SQL) < order_at, (
                f"availability must be applied in WHERE, before ordering and "
                f"pagination:\n{stmt}"
            )

    def test_trigram_fallback_branch_is_also_filtered(self):
        # counts=[0, 2] -> full-text finds nothing, the trigram fallback runs.
        stmts = _statements([0, 2])
        assert any("lower(p.name) LIKE" in s for s in stmts), "fallback did not run"
        for stmt in stmts:
            assert IN_STOCK_SQL in stmt, f"statement does not filter availability:\n{stmt}"

    def test_availability_rule_is_not_duplicated_in_the_handler(self):
        """The predicate comes from the canonical constant, not a second copy."""
        import inspect

        src = inspect.getsource(search_products)
        # The response still *projects* stock_status, but the rule itself must
        # exist in exactly one place: the shared constant.
        assert "'in_stock'" not in src, (
            "search_products must reuse IN_STOCK_SQL instead of restating the rule"
        )
        assert src.count("AND {IN_STOCK_SQL}") == 4, (
            "all four statements (2 counts + 2 pages) must be filtered"
        )


@pytest.mark.unit
class TestListingSql:
    """Browsing keeps its out-of-stock products; only the search branch filters."""

    def test_default_conditions_have_no_availability_filter(self):
        import inspect

        src = inspect.getsource(list_products)
        assert 'conditions = ["p.is_active = true", "p.is_visible = true"]' in src
        default = src.split("conditions = [")[1].split("]")[0]
        assert "stock_status" not in default, "browsing must not filter by stock"

    def test_availability_is_added_in_exactly_two_places(self):
        """Once for the search branch, once for ``?in_stock=true``."""
        import inspect

        src = inspect.getsource(list_products)
        assert src.count("conditions.append(IN_STOCK_SQL)") == 2
        assert "if q and q.strip():" in src
        assert "if in_stock and IN_STOCK_SQL not in conditions:" in src


# ---------------------------------------------------------------------------
# Real query against PostgreSQL
# ---------------------------------------------------------------------------


class _KeepAliveConnection:
    """Stand-in for ``cur.connection`` whose ``close()`` does nothing.

    The handlers close the connection they were handed. The test cursor belongs
    to a transaction the ``db_cursor`` fixture rolls back, so the real close is
    intercepted here — otherwise the fixture's own teardown would operate on an
    already closed connection.
    """

    def close(self):
        pass


class _TestCursor:
    """Pass-through wrapper around the fixture's RealDictCursor."""

    def __init__(self, cur):
        self._cur = cur
        self.connection = _KeepAliveConnection()

    def execute(self, *args, **kwargs):
        return self._cur.execute(*args, **kwargs)

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()


class _FakeRequest:
    """Minimal ``Request`` for the attribute-filter params the handler reads."""

    def __init__(self, query_string=""):
        self.query_params = QueryParams(query_string)


# Unique marker in every seeded name, so a match can only come from this
# fixture's rows and the expected totals stay exact.
TOKEN = "zqsearch"


@pytest.fixture
def catalogue(db_cursor):
    """Seed in-stock / out-of-stock products inside the rolled-back transaction."""
    cur = db_cursor
    cur.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
        "VALUES (%s, %s, true, 0, NOW(), NOW()) RETURNING id",
        ("Тестові компоненти", f"{TOKEN}-category"),
    )
    category_id = cur.fetchone()["id"]
    cur.execute(
        "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
        "VALUES (%s, %s, true, 1, NOW(), NOW()) RETURNING id",
        ("Тестова периферія", f"{TOKEN}-peripherals"),
    )
    other_category_id = cur.fetchone()["id"]

    cur.execute(
        "INSERT INTO brands (name, slug, is_active, created_at, updated_at) "
        "VALUES (%s, %s, true, NOW(), NOW()) RETURNING id",
        ("Acme", f"{TOKEN}-acme"),
    )
    brand_id = cur.fetchone()["id"]

    def _product(key, name, price, stock_status, sku, category=category_id,
                 brand=brand_id, created_offset=0):
        cur.execute(
            "INSERT INTO products (name, slug, sku, price, currency, stock_status, stock_qty,"
            " is_active, is_visible, status, brand_id, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, 'UAH', %s, %s, true, true, 'PUBLISHED', %s,"
            " NOW() + (%s || ' hours')::interval, NOW()) RETURNING id",
            (name, f"{TOKEN}-{key}", sku, price, stock_status,
             5 if stock_status == "in_stock" else 0, brand, created_offset),
        )
        product_id = cur.fetchone()["id"]
        if category is not None:
            cur.execute(
                "INSERT INTO product_categories (product_id, category_id, created_at, updated_at) "
                "VALUES (%s, %s, NOW(), NOW())",
                (product_id, category),
            )
        return product_id

    ids = {
        # in-stock matches for the keyword "SSD"
        "in_ssd_1": _product("in-ssd-1", f"SSD накопичувач Acme 1TB {TOKEN}", 100000,
                             "in_stock", f"{TOKEN}-IN-1", created_offset=1),
        "in_ssd_2": _product("in-ssd-2", f"SSD накопичувач Acme 2TB {TOKEN}", 200000,
                             "in_stock", f"{TOKEN}-IN-2", created_offset=2),
        "in_ssd_3": _product("in-ssd-3", f"SSD накопичувач Acme 3TB {TOKEN}", 300000,
                             "in_stock", f"{TOKEN}-IN-3", created_offset=3),
        # out-of-stock matches for the same keyword
        "out_ssd_1": _product("out-ssd-1", f"SSD накопичувач Acme 4TB {TOKEN}", 400000,
                              "out_of_stock", f"{TOKEN}-OUT-1", created_offset=4),
        "out_ssd_2": _product("out-ssd-2", f"SSD накопичувач Acme 5TB {TOKEN}", 500000,
                              "out_of_stock", f"{TOKEN}-OUT-2", created_offset=5),
        # a "pre_order" product is not currently available either
        "pre_ssd": _product("pre-ssd", f"SSD накопичувач Acme 6TB {TOKEN}", 600000,
                            "pre_order", f"{TOKEN}-PRE-1", created_offset=6),
        # non-matching rows: prove browsing is untouched and search stays narrow
        "in_other": _product("in-other", f"Клавіатура Acme {TOKEN}", 70000,
                             "in_stock", f"{TOKEN}-KEY-1", created_offset=7),
        "out_other": _product("out-other", f"Миша Acme {TOKEN}", 80000,
                              "out_of_stock", f"{TOKEN}-MOU-1",
                              category=other_category_id, created_offset=8),
    }
    return {"ids": ids, "category_slug": f"{TOKEN}-category",
            "other_category_slug": f"{TOKEN}-peripherals"}


def _search(q, db_cursor, **kwargs):
    """Call the real ``list_products`` search branch; return the response."""
    params = dict(page=1, page_size=20, q=q, cur=_TestCursor(db_cursor),
                  request=_FakeRequest())
    params.update(kwargs)
    return list_products(**params)


def _browse(db_cursor, **kwargs):
    """Call the real ``list_products`` without ``q`` (catalog behaviour).

    ``q`` is passed explicitly: the FastAPI signature default is a ``Query``
    descriptor, not ``None``, and the handler does ``q.strip()``.
    """
    params = dict(page=1, page_size=50, q=None, cur=_TestCursor(db_cursor),
                  request=_FakeRequest())
    params.update(kwargs)
    return list_products(**params)


@pytest.mark.integration
class TestSearchResults:
    """Regression tests against the real query executed by PostgreSQL."""

    def test_in_stock_match_is_returned(self, db_cursor, catalogue):
        result = _search("SSD", db_cursor)
        assert catalogue["ids"]["in_ssd_1"] in {i["id"] for i in result["items"]}

    def test_out_of_stock_match_is_excluded(self, db_cursor, catalogue):
        """The regression: these used to be returned to the shopper."""
        result = _search("SSD", db_cursor)
        found = {i["id"] for i in result["items"]}
        for key in ("out_ssd_1", "out_ssd_2", "pre_ssd"):
            assert catalogue["ids"][key] not in found, (
                f"{key} is not available and must not appear in search results"
            )

    def test_total_excludes_out_of_stock_products(self, db_cursor, catalogue):
        result = _search("SSD", db_cursor)
        assert result["total"] == 3, "total must count only available products"
        assert len(result["items"]) == 3
        assert all(i["stock_status"] == "in_stock" for i in result["items"])

    def test_pagination_has_no_empty_slots(self, db_cursor, catalogue):
        """With page_size=2 the three available products fill two pages."""
        page1 = _search("SSD", db_cursor, page=1, page_size=2)
        assert len(page1["items"]) == 2
        assert page1["total"] == 3
        assert page1["total_pages"] == 2

        page2 = _search("SSD", db_cursor, page=2, page_size=2)
        assert len(page2["items"]) == 1
        assert page2["total_pages"] == 2

        # A page past the end is empty rather than holding out-of-stock rows.
        page3 = _search("SSD", db_cursor, page=3, page_size=2)
        assert page3["items"] == []
        assert page3["total"] == 3

    def test_pages_partition_the_available_products(self, db_cursor, catalogue):
        page1 = _search("SSD", db_cursor, page=1, page_size=2)
        page2 = _search("SSD", db_cursor, page=2, page_size=2)
        ids1 = {i["id"] for i in page1["items"]}
        ids2 = {i["id"] for i in page2["items"]}
        assert not (ids1 & ids2), "pages must not repeat products"
        assert ids1 | ids2 == {
            catalogue["ids"]["in_ssd_1"],
            catalogue["ids"]["in_ssd_2"],
            catalogue["ids"]["in_ssd_3"],
        }

    # -- the search itself still works -----------------------------------

    def test_partial_name_search(self, db_cursor, catalogue):
        result = _search(f"2TB {TOKEN}", db_cursor)
        assert {i["id"] for i in result["items"]} == {catalogue["ids"]["in_ssd_2"]}

    def test_sku_search_excludes_out_of_stock_sku(self, db_cursor, catalogue):
        result = _search(f"{TOKEN}-IN-2", db_cursor)
        assert {i["id"] for i in result["items"]} == {catalogue["ids"]["in_ssd_2"]}

        gone = _search(f"{TOKEN}-OUT-1", db_cursor)
        assert gone["items"] == [] and gone["total"] == 0, (
            "an unavailable SKU must not be found by identifier either"
        )

    def test_no_match_returns_empty_result(self, db_cursor, catalogue):
        result = _search("немаєтакого", db_cursor)
        assert result["items"] == [] and result["total"] == 0
        assert result["total_pages"] == 1  # max(1, ...) contract preserved

    def test_inactive_products_stay_excluded(self, db_cursor, catalogue):
        """Search narrows availability, it does not replace the other rules."""
        db_cursor.execute(
            "UPDATE products SET is_active = false WHERE id = %s",
            (catalogue["ids"]["in_ssd_1"],),
        )
        result = _search("SSD", db_cursor)
        assert catalogue["ids"]["in_ssd_1"] not in {i["id"] for i in result["items"]}
        assert result["total"] == 2

    def test_response_contract_is_unchanged(self, db_cursor, catalogue):
        """The storefront consumes the same shape; only the rows changed."""
        result = _search("SSD", db_cursor)
        assert set(result) == {"items", "total", "page", "page_size", "total_pages"}
        assert result["page"] == 1 and result["page_size"] == 20
        assert set(result["items"][0]) == {
            "id", "sku", "name", "slug", "price", "old_price",
            "stock_status", "brand", "image", "category",
        }

    # -- existing search filters still work -------------------------------

    def test_category_filter_combines_with_search(self, db_cursor, catalogue):
        elsewhere = _search("SSD", db_cursor, category=catalogue["other_category_slug"])
        assert elsewhere["items"] == [] and elsewhere["total"] == 0

        same = _search("SSD", db_cursor, category=catalogue["category_slug"])
        assert same["total"] == 3

    def test_price_filter_combines_with_search(self, db_cursor, catalogue):
        result = _search("SSD", db_cursor, price_min=250000, price_max=350000)
        assert {i["id"] for i in result["items"]} == {catalogue["ids"]["in_ssd_3"]}
        assert result["total"] == 1

    def test_price_filter_never_reaches_unavailable_products(self, db_cursor, catalogue):
        """The out-of-stock 400000 row must not appear even inside the range."""
        result = _search("SSD", db_cursor, price_min=350000)
        assert result["items"] == [] and result["total"] == 0

    def test_brand_filter_combines_with_search(self, db_cursor, catalogue):
        result = _search("SSD", db_cursor, brand="Acme")
        assert result["total"] == 3

        other = _search("SSD", db_cursor, brand="НемаєтакогоБренду")
        assert other["items"] == [] and other["total"] == 0

    def test_sorting_still_works_on_search_results(self, db_cursor, catalogue):
        asc = _search("SSD", db_cursor, sort="price_asc")
        assert [i["price"] for i in asc["items"]] == [100000, 200000, 300000]

        desc = _search("SSD", db_cursor, sort="price_desc")
        assert [i["price"] for i in desc["items"]] == [300000, 200000, 100000]

        by_name = _search("SSD", db_cursor, sort="name")
        assert [i["id"] for i in by_name["items"]] == [
            catalogue["ids"]["in_ssd_1"],
            catalogue["ids"]["in_ssd_2"],
            catalogue["ids"]["in_ssd_3"],
        ]

    def test_in_stock_param_does_not_duplicate_the_search_condition(
        self, db_cursor, catalogue
    ):
        """``q`` + ``in_stock=true`` must stay a single, valid predicate."""
        result = _search("SSD", db_cursor, in_stock=True)
        assert result["total"] == 3
        assert all(i["stock_status"] == "in_stock" for i in result["items"])

    # -- catalog / category behaviour must be untouched -------------------

    def test_browsing_is_unchanged_by_the_search_rule(self, db_cursor, catalogue):
        """No ``q`` — the category listing must still show out-of-stock items."""
        result = _browse(db_cursor, category=catalogue["category_slug"])
        found = {i["id"] for i in result["items"]}
        assert catalogue["ids"]["out_ssd_1"] in found, (
            "category browsing must keep listing unavailable products"
        )
        assert catalogue["ids"]["in_ssd_1"] in found
        # 3 in-stock + 2 out-of-stock + 1 pre_order + 1 keyboard = 7
        assert result["total"] == 7

    def test_browsing_still_ranks_in_stock_first(self, db_cursor, catalogue):
        result = _browse(db_cursor, category=catalogue["category_slug"])
        statuses = [i["stock_status"] for i in result["items"]]
        assert statuses[0] == "in_stock"
        assert "out_of_stock" in statuses, (
            "unavailable products are still listed — just after the available ones"
        )

    def test_in_stock_param_still_filters_browsing(self, db_cursor, catalogue):
        result = _browse(db_cursor, category=catalogue["category_slug"], in_stock=True)
        found = {i["id"] for i in result["items"]}
        assert found == {
            catalogue["ids"]["in_ssd_1"],
            catalogue["ids"]["in_ssd_2"],
            catalogue["ids"]["in_ssd_3"],
            catalogue["ids"]["in_other"],
        }
        assert result["total"] == 4

    def test_empty_query_behaves_as_browsing(self, db_cursor, catalogue):
        """``q=""`` is not a search, so the availability rule must not kick in."""
        result = _browse(db_cursor, category=catalogue["category_slug"], q="")
        found = {i["id"] for i in result["items"]}
        assert catalogue["ids"]["out_ssd_1"] in found
        assert result["total"] == 7
