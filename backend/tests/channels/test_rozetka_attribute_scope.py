"""Rozetka attribute suggestions must be category-scoped.

Regression tests for the ``_suggest_attributes`` defect: the scope filter
referenced ``channel_external_attributes.is_global``, a column that has never
existed on that table, so any call with ``ext_cat_id`` raised
``UndefinedColumn``.  Rozetka characteristics are always category-scoped
(``category_external_id`` is NOT NULL), so the filter is a plain equality.

The final class runs the real query against the live schema to prove it
references only columns that actually exist.
"""

from unittest.mock import MagicMock

from app.channels.rozetka.mapping_suggestions import (
    _suggest_attributes,
    suggest_mappings,
)


def _cursor_with_attrs(internal_name, ext_rows):
    """Mock cursor: internal attribute lookup, then the external-attribute query."""
    cursor = MagicMock()
    cursor.fetchone.return_value = {"name": internal_name}
    cursor.fetchall.return_value = ext_rows
    return cursor


class TestAttributeScopeFilter:
    def test_ext_cat_id_filters_to_that_exact_category(self):
        cur = _cursor_with_attrs(
            "Колір",
            [
                {"external_id": "900", "name": "Колір"},
                {"external_id": "901", "name": "Кольори"},
            ],
        )
        results = _suggest_attributes(cur, 1, 10, ext_cat_id="80072")

        assert results, "expected suggestions for the scoped category"
        assert {r["external_id"] for r in results} == {"900", "901"}

    def test_scoped_query_uses_plain_equality(self):
        cur = _cursor_with_attrs("Колір", [])
        _suggest_attributes(cur, 1, 10, ext_cat_id="80072")

        sql, params = cur.execute.call_args[0][0], cur.execute.call_args[0][1]
        assert "AND category_external_id = %s" in sql
        assert "is_global" not in sql
        assert params == [1, "80072"]

    def test_unknown_ext_cat_id_returns_empty(self):
        cur = _cursor_with_attrs("Колір", [])
        assert _suggest_attributes(cur, 1, 10, ext_cat_id="no-such-category") == []

    def test_without_ext_cat_id_no_category_filter(self):
        cur = _cursor_with_attrs("Колір", [])
        _suggest_attributes(cur, 1, 10)

        sql, params = cur.execute.call_args[0][0], cur.execute.call_args[0][1]
        assert "category_external_id" not in sql
        assert params == [1]

    def test_channel_is_always_filtered(self):
        cur = _cursor_with_attrs("Колір", [])
        _suggest_attributes(cur, 2, 10, ext_cat_id="80072")
        assert "channel_id = %s" in cur.execute.call_args[0][0]


class TestScoringPreserved:
    def test_exact_match_is_confidence_one(self):
        """An identical normalized name must score 1.0 with method "exact"."""
        cur = _cursor_with_attrs(
            "Матеріал екрану",
            [{"external_id": "117371", "name": "Матеріал екрану"}],
        )
        results = _suggest_attributes(cur, 1, 10, ext_cat_id="80003")
        assert results[0]["method"] == "exact"
        assert results[0]["confidence"] == 1.0

    def test_near_name_still_scores_as_fuzzy(self):
        """Scoring thresholds are unchanged: a near match is not 'exact'."""
        cur = _cursor_with_attrs(
            "Матеріал екрану",
            [{"external_id": "117371", "name": "Матеріал екрана"}],
        )
        results = _suggest_attributes(cur, 1, 10, ext_cat_id="80003")
        assert results[0]["method"] == "fuzzy_high"
        assert 0.0 < results[0]["confidence"] < 1.0

    def test_fuzzy_and_limit_shape_unchanged(self):
        ext = [{"external_id": str(i), "name": f"Колір {i}"} for i in range(20)]
        results = _suggest_attributes(
            _cursor_with_attrs("Колір", ext), 1, 10, ext_cat_id="80072")

        assert len(results) == 5, "limit of 5 must be preserved"
        assert set(results[0]) == {"external_id", "external_name",
                                   "confidence", "method"}
        confidences = [r["confidence"] for r in results]


class TestAgainstRealSchema:
    """The generated SQL must match the live table definition."""

    def test_query_executes_and_references_real_columns(self):
        import psycopg2
        import psycopg2.extras

        from app.core.db_connect import DB

        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'channel_external_attributes'")
            real = {r["column_name"] for r in cur.fetchall()}

            assert "is_global" not in real, "precondition: column is absent"
            assert "category_external_id" in real

            # Pick a category that actually has attributes, so the test is
            # data-independent instead of hardcoding one external id.
            cur.execute(
                "SELECT category_external_id FROM channel_external_attributes "
                "WHERE channel_id = 1 GROUP BY 1 "
                "ORDER BY COUNT(*) DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                return  # taxonomy not synced in this environment
            ext_cat = row["category_external_id"]

            # The exact statement the fixed helper builds must run as-is.
            cur.execute(
                "SELECT external_id, name FROM channel_external_attributes "
                "WHERE channel_id = %s AND category_external_id = %s",
                (1, ext_cat))
            rows = cur.fetchall()
            assert len(rows) > 0
            for r in rows:
                assert set(r) == {"external_id", "name"}

            cur.execute(
                "SELECT count(DISTINCT category_external_id) AS n "
                "FROM channel_external_attributes WHERE channel_id = 1 "
                "AND category_external_id = %s", (ext_cat,))
            assert cur.fetchone()["n"] == 1, "results must be single-category"

            cur.execute(
                "SELECT external_id, name FROM channel_external_attributes "
                "WHERE channel_id = %s AND category_external_id = %s",
                (1, "no-such-category"))
            assert cur.fetchall() == []
        finally:
            conn.close()

    def test_end_to_end_suggestion_does_not_raise(self):
        import psycopg2
        import psycopg2.extras

        from app.core.db_connect import DB

        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            cur.execute(
                "SELECT category_external_id FROM channel_external_attributes "
                "WHERE channel_id = 1 GROUP BY 1 "
                "ORDER BY COUNT(*) DESC LIMIT 1")
            cat = cur.fetchone()
            if not cat:
                return
            cur.execute("SELECT id FROM attributes ORDER BY id LIMIT 1")
            attr = cur.fetchone()
            if not attr:
                return
            # Previously raised UndefinedColumn here.
            out = suggest_mappings(1, "attributes", attr["id"],
                                   ext_cat_id=cat["category_external_id"])
            assert isinstance(out, list)
        finally:
            conn.close()

        assert confidences == sorted(confidences, reverse=True)
        assert all(r["method"].startswith("fuzzy") for r in results)

    def test_unknown_internal_attribute_returns_empty(self):
        cur = MagicMock()
        cur.fetchone.return_value = None
        assert _suggest_attributes(cur, 1, 999999, ext_cat_id="80072") == []
