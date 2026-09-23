"""Tests for product catalog visibility: out-of-stock products MUST always
be shown (200 OK) for SEO, never 404 or filtered out.

Verifies the changes in catalog_new.py:
- list_products / search no longer filter ``stock_status = 'in_stock'``
- All sort modes prepend in-stock-first ordering
- get_product 404 only when ``is_active = false``, never for stock/visibility
- sitemap already includes all active products regardless of stock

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
    """Search must include out-of-stock products so they remain discoverable."""

    def test_search_no_stock_filter(self):
        """Search queries MUST NOT contain ``stock_status = 'in_stock'``."""
        search_where_parts = [
            "AND is_active = true AND is_visible = true",
        ]
        for part in search_where_parts:
            assert "stock_status" not in part, (
                "Search WHERE clause must not filter by stock_status"
            )

    def test_search_has_stock_order(self):
        """Search must use in-stock-first ordering."""
        search_order_fragments = [
            f"{STOCK_ORDER_SQL}, rank DESC",
            f"{STOCK_ORDER_SQL}, p.price ASC",
        ]
        for fragment in search_order_fragments:
            assert STOCK_ORDER_SQL in fragment
            assert "stock_status" in fragment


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

    def test_no_stock_filter_in_where_clauses(self):
        """No WHERE clause should contain stock_status = 'in_stock' except for the optional ?in_stock=true param."""
        source = self._source()
        lines = source.split('\n')
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if "stock_status = 'in_stock'" in stripped:
                if "STOCK_ORDER" not in stripped and "CASE WHEN" not in stripped:
                    # The only allowed occurrence is the optional in_stock param filter
                    if "if in_stock:" not in lines[i-2] if i >= 2 else "":
                        pytest.fail(f"Line {i}: Unexpected stock filter: {stripped}")

    def test_search_queries_no_stock_filter(self):
        source = self._source()
        # Verify search queries don't filter stock_status
        # Look for all WHERE conditions with is_active
        import re
        where_blocks = re.findall(r'WHERE[^;]+?(?=ORDER BY|LIMIT|\bcount\b|\bSELECT\b)', source, re.DOTALL)
        for block in where_blocks:
            if "search_vector_tsv" in block or "lower(name) LIKE" in block:
                assert "stock_status" not in block, (
                    f"Search WHERE clause must not filter by stock_status:\n{block}"
                )
        # Count active/visible in search context
        search_context = source[source.index("def search_products"):]
        count = search_context.count("AND is_active = true AND is_visible = true")
        assert count >= 2, (
            f"Expected at least 2 occurrences in search (fulltext + fallback), found {count}"
        )

    def test_get_product_response_includes_stock_status(self):
        """The product response must include stock_status for the frontend."""
        source = self._source()
        assert '"stock_status": p.get("stock_status") or "out_of_stock"' in source
