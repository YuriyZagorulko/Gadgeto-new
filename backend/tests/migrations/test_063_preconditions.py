"""Regression tests for 063 preconditions (no production DB required)."""
from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3] / "migrations/versions/063_marketplace_mapping_remediation.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_063", _MIGRATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mig():
    return _load_migration()


class TestPlannedMoves:
    def test_category_875_includes_split_product(self, mig):
        by_src = mig._planned_product_moves()
        assert 875 in by_src
        assert 131412 in by_src[875]

    def test_audit_snapshot_count_not_used_in_checks(self, mig):
        """108 was audit-only; 120 products must not be a precondition."""
        assert mig.PRECONDITIONS[875][0] == 108
        by_src = mig._planned_product_moves()
        assert len(by_src[875]) == 1
        src = inspect.getsource(mig._check_preconditions)
        assert "products, expected" not in src
        assert "has {p} products" not in src

    def test_extra_products_in_875_validated_via_move_list_only(self, mig):
        """120 vs 108 members: migration only checks explicit move PIDs, not totals."""
        by_src = mig._planned_product_moves()
        assert len(by_src[875]) == 1
        assert sum(len(pids) for pids in by_src.values()) >= 1


class TestCheckMoveProducts:
    def test_valid_single_link(self, mig):
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = (1,)
        mig._check_move_products(conn, {875: {131412}})

    def test_fails_when_product_not_in_source(self, mig):
        conn = MagicMock()
        conn.execute.return_value.fetchone.side_effect = [(1,), (0,)]
        with pytest.raises(RuntimeError, match="product 131412"):
            mig._check_move_products(conn, {875: {131412}})


class TestCategory875Scenario:
    """Simulate post-incident state: 120 products in 875, mapping still 2035."""

    def test_mapping_check_uses_external_id_only(self, mig):
        conn = MagicMock()
        row = MagicMock()
        row.fetchone.return_value = ("Multipechi",)
        conn.execute.return_value = row

        def execute(sql, params=None):
            m = MagicMock()
            s = str(sql)
            if "FROM categories WHERE id" in s:
                m.fetchone.return_value = ("Test cat",)
            elif "external_category_id" in s:
                m.scalar.return_value = "2035"
            else:
                m.fetchone.return_value = None
            return m

        conn.execute.side_effect = execute
        mig._check_category_mapping(conn, 2, 875, "2035")

    def test_wrong_mapping_still_fails(self, mig):
        conn = MagicMock()

        def execute(sql, params=None):
            m = MagicMock()
            s = str(sql)
            if "FROM categories WHERE id" in s:
                m.fetchone.return_value = ("Cat",)
            elif "external_category_id" in s:
                m.scalar.return_value = "9999"
            return m

        conn.execute.side_effect = execute
        with pytest.raises(RuntimeError, match="maps to"):
            mig._check_category_mapping(conn, 2, 875, "2035")

    def test_missing_category_fails(self, mig):
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = None
        with pytest.raises(RuntimeError, match="category 875 not found"):
            mig._check_category_mapping(conn, 2, 875, "2035")

    def test_prom_pricing_rule_uniqueness_still_enforced(self, mig):
        conn = MagicMock()

        def scalar(conn, sql, params=None):
            s = str(sql)
            if "prom_category_pricing_rules" in s:
                return 0
            if "channels WHERE code" in s:
                return 2
            if "count(*) FROM prom_pricing_imports WHERE is_active" in s:
                return 1
            return 1

        with patch.object(mig, "_scalar", side_effect=scalar):
            with pytest.raises(RuntimeError, match="prom cat"):
                mig._check_preconditions(conn)
