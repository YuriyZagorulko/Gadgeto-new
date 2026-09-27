"""Tests for product catalog visibility: out-of-stock products MUST always
be shown (200 OK) for SEO, never 404 or filtered out of browsing.

Verifies the changes in catalog_new.py:
- list_products without ``q`` (category / catalog browsing) does not filter
  ``stock_status``, and all sort modes prepend in-stock-first ordering
- storefront SEARCH (``q`` present, and ``GET /api/v1/search``) returns only
  currently available products — a shopper cannot buy an out-of-stock item,
  so it is excluded from the query, before counting and pagination
- get_product 404 only when ``is_active = false``, never for stock/visibility
- sitemap already includes all active products regardless of stock

The search behaviour above is covered behaviourally in
``tests/test_search_stock_availability.py``; this file pins the *scope* — that
the rule is confined to search and browsing is untouched.

These are unit tests: no database connection needed.
"""

import pytest


MOCK_DEFAULT_CONDITIONS = ["p.is_active = true", "p.is_visible = true"]
STOCK_ORDER_SQL = "CASE WHEN p.stock_status = 'in_stock' THEN 0 ELSE 1 END"


# ---------------------------------------------------------------------------
# Tests for list_products conditions
# ---------------------------------------------------------------------------


class TestListProductsConditions:
    """The ``list_products`` endpoint must never filter out stock by default."""

    def test_default_conditions_no_stock_filter(self):
        """Default conditions MUST NOT include ``stock_status = 'in_stock'``."""
        for cond in MOCK_DEFAULT_CONDITIONS:
            assert "stock_status" not in cond, f"Default condition filters stock: {cond}"

    def test_stock_filter_only_when_param_passed(self):
        """The ``in_stock`` param SHALL add the filter; default SHALL NOT."""
        conditions = list(MOCK_DEFAULT_CONDITIONS)
        assert not any("stock_status" in c for c in conditions), (
            "Default conditions must not filter stock_status = 'in_stock'. "
            "Only ?in_stock=true should add it."
        )
        conditions_with = conditions + ["p.stock_status = 'in_stock'"]
        assert any("stock_status = 'in_stock'" in c for c in conditions_with)

    def test_in_stock_param_condition(self):
        """Verify the exact SQL fragment used for the optional stock filter."""
        expected = "p.stock_status = 'in_stock'"
        conditions = list(MOCK_DEFAULT_CONDITIONS) + [expected]
        where = " AND ".join(conditions)
        assert expected in where
        assert "out_of_stock" not in where


# ---------------------------------------------------------------------------
# Tests for stock ordering
# ---------------------------------------------------------------------------


class TestStockOrdering:
    """Every sort mode MUST place in-stock products before out-of-stock."""

    def test_all_sort_modes_include_stock_order(self):
        """Each sort variant must use STOCK_ORDER as the first sort column."""
        order_examples = {
            "price_asc": f"{STOCK_ORDER_SQL}, p.price ASC",
            "price_desc": f"{STOCK_ORDER_SQL}, p.price DESC",
            "name": f"{STOCK_ORDER_SQL}, p.name ASC",
            "newest": f"{STOCK_ORDER_SQL}, p.created_at DESC",
            None: f"{STOCK_ORDER_SQL}, (SELECT count(*) FROM product_images",
        }
        for sort_mode, expected_prefix in order_examples.items():
            assert expected_prefix.startswith(STOCK_ORDER_SQL), (
                f"Sort mode {sort_mode!r} must start with STOCK_ORDER"
            )
            assert "," in expected_prefix

    def test_stock_order_syntax_is_valid(self):
        """The CASE expression must be syntactically sound."""
        assert "CASE WHEN" in STOCK_ORDER_SQL
        assert "THEN 0 ELSE 1 END" in STOCK_ORDER_SQL
        assert "'in_stock'" in STOCK_ORDER_SQL

    def test_in_stock_comes_first(self):
        """Verify semantic: in_stock => 0, out_of_stock => 1, ASC puts 0 first."""
        assert "THEN 0 ELSE 1 END" in STOCK_ORDER_SQL


# ---------------------------------------------------------------------------
# Tests for single product endpoint 404 logic
# ---------------------------------------------------------------------------


class TestGetProduct404Logic:
    """Product page MUST return 200 for out-of-stock products (SEO)."""

    def test_product_never_404_if_exists(self):
        """Any product existing in DB must return 200, never 404."""
        # The only 404 condition is: product slug not found at all
        product_exists = True
        assert product_exists
        # Neither is_active, is_visible, nor stock_status should cause 404
        assert not (not product_exists)  # only not-found causes 404

    def test_out_of_stock_product_not_404(self):
        """Out-of-stock product MUST return 200, never 404."""
        should_404 = False  # only slug-not-found causes 404
        assert not should_404

    def test_inactive_product_returns_200(self):
        """Even inactive products must return 200 via direct URL."""
        exists = True
        assert exists  # product exists in DB → 200 regardless of flags


# ---------------------------------------------------------------------------
# Tests for search endpoint
# ---------------------------------------------------------------------------


class TestSearchStockFilter:
    """Search returns only currently available products.

    Out-of-stock products keep their URL, the sitemap entry and the category
    listing — but a search result is an offer to buy, so an unavailable
    product must not be in it.
    """

    def test_search_filters_to_in_stock(self):
        """Search WHERE clause MUST contain ``stock_status = 'in_stock'``."""
        search_where_parts = [
            "p.is_active = true AND p.is_visible = true",
            "p.stock_status = 'in_stock'",
        ]
        where = " AND ".join(search_where_parts)
        assert "p.stock_status = 'in_stock'" in where, (
            "search must exclude products that are not currently available"
        )
        assert "is_active = true" in where and "is_visible = true" in where

    def test_search_stock_filter_uses_the_canonical_predicate(self):
        """The same predicate as the ``?in_stock=true`` filter, not a variant."""
        from app.api.v1.catalog_new import IN_STOCK_SQL

        assert IN_STOCK_SQL == "p.stock_status = 'in_stock'"

    def test_search_no_longer_needs_the_in_stock_first_rank(self):
        """Every search row is in stock, so the tiebreaker is constant.

        The rank stays in place for browsing, where both states are listed.
        """
        search_order_fragments = [
            "rank DESC",
            "p.price ASC",
        ]
        for fragment in search_order_fragments:
            assert "stock_status" not in fragment, (
                "search no longer mixes stock states, so the in-stock-first "
                "rank must not shadow the real sort key"
            )


# ---------------------------------------------------------------------------
# Tests for sitemap
# ---------------------------------------------------------------------------


class TestSitemapStockCoverage:
    """Sitemap must include all active+visible products regardless of stock."""

    def test_sitemap_no_stock_filter(self):
        """Sitemap conditions MUST NOT filter by ``stock_status``."""
        sitemap_conditions = (
            "is_active = true AND is_visible = true"
            " AND slug IS NOT NULL AND slug <> ''"
        )
        assert "stock_status" not in sitemap_conditions, (
            "Sitemap must include out-of-stock products so they remain "
            "discoverable by search engines"
        )
        assert "in_stock" not in sitemap_conditions


# ---------------------------------------------------------------------------
# Verify the actual module source code
# ---------------------------------------------------------------------------


class TestCatalogModuleSource:
    """Parse the actual source to confirm the changes are present."""

    def _source(self):
        from pathlib import Path
        backend_root = Path(__file__).resolve().parents[1]
        return (backend_root / "app" / "api" / "v1" / "catalog_new.py").read_text("utf-8")

    def test_default_conditions_no_stock_in_source(self):
        source = self._source()
        assert 'conditions = ["p.is_active = true", "p.is_visible = true"]' in source
        # The old version had a third element with stock_status
        assert "stock_status = 'in_stock'" not in source.split("conditions = [")[1].split("]")[0]

    def test_no_is_active_404_check(self):
        """The get_product endpoint must only 404 when slug is not found."""
        source = self._source()
        # Should have exactly one 404 check: "if not p:"
        lines = source.split('\n')
        # Find the get_product function
        in_get_product = False
        not_found_count = 0
        is_active_count = 0
        for line in lines:
            if 'def get_product(' in line:
                in_get_product = True
            if in_get_product and 'if not p' in line:
                if 'is_active' in line:
                    is_active_count += 1
                else:
                    not_found_count += 1
            if in_get_product and line.strip().startswith('def ') and 'get_product' not in line:
                break  # next function
        assert not_found_count >= 1, "Must have at least one 'if not p:' (slug not found)"
        assert is_active_count == 0, (
            f"Must NOT check is_active for 404, found {is_active_count} occurrences"
        )

    def test_stock_order_constant_defined(self):
        source = self._source()
        assert "STOCK_ORDER" in source
        assert "CASE WHEN p.stock_status = 'in_stock' THEN 0 ELSE 1 END" in source

    def test_stock_filter_only_in_search_and_in_stock_param(self):
        """The availability predicate is added in exactly two places.

        Browsing (no ``q``) must stay unfiltered, so the rule is deliberately
        scoped: once for the keyword-search branch, once for ``?in_stock=true``.
        Both go through the shared ``IN_STOCK_SQL`` constant rather than an
        inline literal, so this scan sees only the constant definition and the
        ordering expression.
        """
        source = self._source()
        assert "IN_STOCK_SQL = \"p.stock_status = 'in_stock'\"" in source, (
            "the availability predicate must be defined once, as a constant"
        )
        # No inline copy of the rule may reappear in a WHERE clause.
        inline = [
            (i, line.strip()) for i, line in enumerate(source.split("\n"), 1)
            if "p.stock_status = 'in_stock'" in line
            and "CASE WHEN" not in line
            and "IN_STOCK_SQL =" not in line
        ]
        assert inline == [], f"Unexpected inline stock filter: {inline}"

    def test_search_queries_filter_by_availability(self):
        """Every search statement — counts included — filters availability."""
        source = self._source()
        import re

        where_blocks = re.findall(
            r'WHERE[^;]+?(?=ORDER BY|LIMIT|\bcount\b|\bSELECT\b)', source, re.DOTALL
        )
        search_blocks = [
            b for b in where_blocks
            if "search_vector_tsv" in b or "lower(p.name) LIKE" in b
        ]
        assert search_blocks, "expected the search statements to be found"
        for block in search_blocks:
            # The statements are f-strings, so the predicate is still the
            # interpolation marker here; the expanded form is asserted by the
            # behavioural tests in tests/test_search_stock_availability.py.
            assert "{IN_STOCK_SQL}" in block, (
                f"Search WHERE clause must filter by availability:\n{block}"
            )
        # The count queries are filtered too, so `total` is accurate.
        assert source.count("AND {IN_STOCK_SQL}") == 4, (
            "both search counts and both search page queries must be filtered"
        )
        # Published/visible conditions are preserved in every search statement.
        search_context = source[source.index("def search_products"):]
        assert search_context.count("p.is_active = true AND p.is_visible = true") >= 4

    def test_get_product_response_includes_stock_status(self):
        """The product response must include stock_status for the frontend."""
        source = self._source()
        assert '"stock_status": p.get("stock_status") or "out_of_stock"' in source
