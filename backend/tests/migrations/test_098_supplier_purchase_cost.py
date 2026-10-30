"""Migration 098 structure smoke test."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION = REPO_ROOT / "migrations/versions/098_supplier_purchase_cost_usd.py"


def test_098_migration_file_present_and_chained():
    assert MIGRATION.is_file()
    sql = MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "097_product_variation_group_option_attribute"' in sql
    assert "supplier_product_purchase_cost_history" in sql
    assert "purchase_cost_usd" in sql
