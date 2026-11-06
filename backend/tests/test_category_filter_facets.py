"""Category filter facet counts must match storefront listing rules."""

import pytest
from starlette.datastructures import QueryParams

from app.api.v1.catalog_new import (
    IN_STOCK_SQL,
    _ATTRIBUTE_FILTER_EXISTS_SQL,
    _CATEGORY_SUBTREE_SQL,
    get_category_filters,
)


class RecordingCursor:
    def __init__(self):
        self.statements: list[str] = []
        self.params: list[list] = []
        self._category = {"id": 7, "name": "Ігри"}
        self._filters = [{"id": 42, "name": "Лінійка", "attr_slug": "line", "position": 0, "filter_type": "multi-select"}]
        self._values = [{"value": "Advanced", "cnt": 4}]
        self._phase = 0
        self.connection = self

    def execute(self, sql, params=None):
        self.statements.append(" ".join(str(sql).split()))
        self.params.append(list(params or []))
        self._phase += 1

    def fetchone(self):
        if self._phase == 1:
            return self._category
        return None

    def fetchall(self):
        if len(self.statements) == 2:
            return self._filters
        return self._values

    def close(self):
        pass


class _FakeRequest:
    def __init__(self, query_string=""):
        self.query_params = QueryParams(query_string)


@pytest.mark.unit
class TestCategoryFilterFacetSql:
    def test_value_count_query_uses_in_stock_and_subtree(self):
        cur = RecordingCursor()
        get_category_filters("ihry", _FakeRequest(), cur=cur)
        facet_sql = cur.statements[-1]
        assert IN_STOCK_SQL in facet_sql
        assert "p.is_active = true" in facet_sql
        assert "p.is_visible = true" in facet_sql
        assert "WITH RECURSIVE cat_tree" in facet_sql
        assert "count(DISTINCT p.id)" in facet_sql
        assert "HAVING count(DISTINCT p.id) > 0" in facet_sql

    def test_other_attribute_filters_apply_to_facet_counts(self):
        cur = RecordingCursor()
        get_category_filters(
            "ihry",
            _FakeRequest("f99=Red%2CBlue"),
            cur=cur,
        )
        facet_sql = cur.statements[-1]
        assert _ATTRIBUTE_FILTER_EXISTS_SQL.split()[0] in facet_sql
        assert cur.params[-1][0] == 42  # pa.attribute_id for this facet
        assert 99 in cur.params[-1]

    def test_facet_query_excludes_its_own_attribute_filter(self):
        cur = RecordingCursor()
        get_category_filters(
            "ihry",
            _FakeRequest("f42=Advanced"),
            cur=cur,
        )
        facet_params = cur.params[-1]
        assert facet_params[0] == 42
        assert 42 not in facet_params[1:]

    def test_shared_listing_helpers_defined_once(self):
        assert _CATEGORY_SUBTREE_SQL.strip().startswith("(pc.category_id IN")
        assert "ANY(%s)" in _ATTRIBUTE_FILTER_EXISTS_SQL
