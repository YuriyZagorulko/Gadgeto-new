"""Storefront listings must not return products that are not currently available.

The storefront listing endpoint ``GET /api/v1/products`` backs three surfaces:
the search page (``?q=``), the header type-ahead (``GET /api/v1/search``) and
catalog browsing (``/catalog/<slug>?page=N`` → ``?category=<slug>``; see
``frontend/src/app/[locale]/catalog/[slug]/page.tsx`` → ``buildProductsApiUrl``).
All three used to return out-of-stock products, so a shopper was shown items
badged "Немає в наявності" that could not be bought.

The predicate was first applied only inside the keyword-search branch, so
browsing kept leaking unavailable products and the reported symptom persisted
(``/catalog/kompyutery?page=108`` came back 20/20 out-of-stock). It is now
applied unconditionally, before sorting and pagination. The fix belongs in SQL —
not in the frontend and not behind a hidden element.

Two layers are covered:

* :class:`TestSearchSql` / :class:`TestListingSql` (no database) run the real
  handlers against a cursor that records SQL, proving the availability predicate
  reaches every statement — including the ``COUNT(*)`` — and precedes
  ``LIMIT``/``OFFSET``, and that it is not gated on ``?q`` or ``?in_stock``.
* :class:`TestSearchResults` (real PostgreSQL, rolled back) seeds in-stock and
  out-of-stock products and runs the real query, proving what a shopper
  actually gets, and that ``total`` and pagination are computed after the
  exclusion for browsing as well as for search.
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
    """Catalog browsing and search share one unconditional availability rule."""

    def test_default_conditions_have_no_availability_filter(self):
        """The rule is added explicitly, not smuggled into the base WHERE.

        It must be a separate, visible condition so a reader can see that the
        listing endpoint is availability-filtered.
        """
        import inspect

        src = inspect.getsource(list_products)
        assert 'conditions = ["p.is_active = true", "p.is_visible = true"]' in src
        default = src.split("conditions = [")[1].split("]")[0]
        assert "stock_status" not in default, (
            "availability must stay an explicit, auditable condition"
        )

    def test_availability_is_added_unconditionally(self):
        """Guards the regression: browsing used to skip the predicate.

        The predicate must be applied for every request shape — with or without
        a keyword, with or without ``?in_stock``.
        """
        import inspect

        src = inspect.getsource(list_products)
        assert "if IN_STOCK_SQL not in conditions:" in src
        assert "if in_stock and" not in src, (
            "availability must not be conditional on the ?in_stock parameter"
        )
        assert "if q and q.strip():" not in src.split(
            "if IN_STOCK_SQL not in conditions:"
        )[-1], "availability must not be gated on a keyword search"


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

    # -- catalog / category browsing is availability-filtered too -----------

    def test_browsing_excludes_unavailable_products(self, db_cursor, catalogue):
        """The regression: plain category browsing leaked out-of-stock rows.

        Reproduces ``/catalog/<slug>?page=N`` with no keyword, which used to
        return products the UI then badged "Немає в наявності".
        """
        result = _browse(db_cursor, category=catalogue["category_slug"])
        found = {i["id"] for i in result["items"]}
        assert catalogue["ids"]["out_ssd_1"] not in found, (
            "category browsing must not list unavailable products"
        )
        assert catalogue["ids"]["in_ssd_1"] in found

    def test_browsing_reports_the_filtered_total(self, db_cursor, catalogue):
        """``total`` must describe the same available-only dataset as the pages."""
        result = _browse(db_cursor, category=catalogue["category_slug"])
        assert result["total"] == 4  # 3 in-stock + 1 in another category
        assert len(result["items"]) == result["total"]
        assert all(i["stock_status"] == "in_stock" for i in result["items"])

    def test_browsing_returns_only_available_rows(self, db_cursor, catalogue):
        result = _browse(db_cursor, category=catalogue["category_slug"])
        statuses = {i["stock_status"] for i in result["items"]}
        assert statuses <= {"in_stock"}

    def test_in_stock_param_does_not_change_browsing(self, db_cursor, catalogue):
        """``?in_stock=true`` stays accepted and idempotent (product page uses it)."""
        result = _browse(db_cursor, category=catalogue["category_slug"], in_stock=True)
        found = {i["id"] for i in result["items"]}
        assert found == {
            catalogue["ids"]["in_ssd_1"],
            catalogue["ids"]["in_ssd_2"],
            catalogue["ids"]["in_ssd_3"],
            catalogue["ids"]["in_other"],
        }
        assert result["total"] == 4

    def test_empty_query_still_excludes_unavailable_products(self, db_cursor, catalogue):
        """``q=""`` is not a search, and must not re-enable out-of-stock rows."""
        result = _browse(db_cursor, category=catalogue["category_slug"], q="")
        found = {i["id"] for i in result["items"]}
        assert catalogue["ids"]["out_ssd_1"] not in found
        assert result["total"] == 4


# ---------------------------------------------------------------------------
# The reported regression: deep-paginated catalog browsing
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestDeepPaginatedCatalogBrowsing:
    """``/catalog/<slug>?page=N`` used to be padded with unavailable products.

    Reproduces the exact reported symptom. A category is seeded where the
    out-of-stock products outnumber the available ones, so the unfiltered query
    produced many pages — and the tail pages (the reported ``page=108``) were
    100% "Немає в наявності", because availability was applied only when a
    keyword (``q``) was present.

    These tests assert the full contract: the predicate runs before
    pagination, every page is available-only, pages partition the available
    set exactly, and ``total``/``total_pages`` describe that same set.
    """

    @pytest.fixture
    def many_products(self, db_cursor):
        """50 available + 120 unavailable in one category (unfiltered = 8 pages)."""
        cur = db_cursor
        cur.execute(
            "INSERT INTO categories (name, slug, is_active, sort_order, created_at, updated_at) "
            "VALUES (%s, %s, true, 0, NOW(), NOW()) RETURNING id",
            ("Тестова категорія", f"{TOKEN}-deep"),
        )
        category_id = cur.fetchone()["id"]

        def _seed(status, i):
            cur.execute(
                "INSERT INTO products (name, slug, sku, price, currency, stock_status,"
                " stock_qty, is_active, is_visible, status, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, 'UAH', %s, %s, true, true, 'PUBLISHED',"
                " NOW() + (%s || ' hours')::interval, NOW()) RETURNING id",
                (f"Деталь {status} {i} {TOKEN}", f"{TOKEN}-deep-{status}-{i}",
                 f"{TOKEN}-DEEP-{status}-{i}", 1000 + i, status,
                 5 if status == "in_stock" else 0, i),
            )
            pid = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO product_categories (product_id, category_id, created_at,"
                " updated_at) VALUES (%s, %s, NOW(), NOW())",
                (pid, category_id),
            )
            return pid

        available = [_seed("in_stock", i) for i in range(50)]
        unavailable = [_seed("out_of_stock", i) for i in range(120)]
        return {"slug": f"{TOKEN}-deep", "available": available,
                "unavailable": unavailable}

    def _page(self, db_cursor, slug, page, page_size=20):
        return _browse(db_cursor, category=slug, page=page, page_size=page_size)

    def test_unfiltered_totals_would_have_padded_the_tail_pages(
        self, db_cursor, many_products
    ):
        """Sanity check: the old, unfiltered shape is what produced page 108.

        Without the predicate this category yields 170 rows = 9 pages, so a deep
        page exists purely because unavailable products were counted in. This is
        the condition the reported bug lived in.
        """
        unfiltered_total = 50 + 120
        assert unfiltered_total // 20 >= 8, "fixture must reproduce deep pagination"

    def test_total_reflects_only_available_products(self, db_cursor, many_products):
        result = self._page(db_cursor, many_products["slug"], 1)
        assert result["total"] == len(many_products["available"])
        assert result["total"] == 50
        assert result["total_pages"] == 3  # ceil(50 / 20)

    def test_reported_page_number_has_no_unavailable_products(
        self, db_cursor, many_products
    ):
        """The literal report: a deep page must not be all out-of-stock."""
        result = self._page(db_cursor, many_products["slug"], 8)
        assert all(i["stock_status"] == "in_stock" for i in result["items"])
        assert result["items"] == [], "page 8 is past the available dataset"

    def test_every_page_is_available_only(self, db_cursor, many_products):
        for page in range(1, 4):
            result = self._page(db_cursor, many_products["slug"], page)
            assert result["items"], f"available page {page} must not be empty"
            assert all(i["stock_status"] == "in_stock" for i in result["items"])
            assert not set(i["id"] for i in result["items"]) & set(
                many_products["unavailable"]
            )

    def test_pages_partition_the_available_set_exactly(self, db_cursor, many_products):
        """Every available product appears exactly once, across the pages.

        Compared as a set: the default order is newest-first, which is a
        separate concern from the availability filter.
        """
        seen = []
        for page in range(1, 4):
            seen += [i["id"] for i in self._page(db_cursor, many_products["slug"], page)["items"]]
        assert set(seen) == set(many_products["available"])
        assert len(set(seen)) == len(seen), "no product may appear on two pages"
        assert len(seen) == len(many_products["available"])

    def test_total_equals_the_number_of_items_across_pages(
        self, db_cursor, many_products
    ):
        first = self._page(db_cursor, many_products["slug"], 1)
        total_items = 0
        for page in range(1, first["total_pages"] + 1):
            total_items += len(self._page(db_cursor, many_products["slug"], page)["items"])
        assert total_items == first["total"]

    def test_availability_precedes_pagination_in_sql(self, db_cursor):
        """Static proof on the real handler: the predicate is added to WHERE.

        Guards against a future refactor moving the filter after ``LIMIT`` or
        into the ``COUNT(*)`` only, which would keep totals wrong while pages
        looked right.
        """
        import inspect

        from app.api.v1 import catalog_new

        src = inspect.getsource(catalog_new.list_products)
        where_build = src.index("where = ")
        assert src.index("conditions.append(IN_STOCK_SQL)") < where_build
        # Both the COUNT and the paged query interpolate the same ``where``.
        assert src.count("WHERE {where}") == 2

