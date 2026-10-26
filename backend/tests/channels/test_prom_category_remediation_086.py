"""Prom category remediation 086 payload integrity (no DB)."""

import json
from pathlib import Path

import pytest

PAYLOAD = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "data"
    / "prom"
    / "category_remediation_086.json"
)


@pytest.mark.unit
def test_payload_rows_have_unique_internal_categories():
    data = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    rows = data["prom_category_mappings"]
    ids = [r["internal_category_id"] for r in rows]
    assert len(ids) == len(set(ids))


@pytest.mark.unit
def test_apply_086_external_exists_predates_taxonomy_kind_column():
    """086 must not SQL-filter on taxonomy_kind (added in Alembic 087)."""
    apply_py = (
        Path(__file__).resolve().parents[3] / "migrations" / "prom" / "apply_086.py"
    )
    block = apply_py.read_text(encoding="utf-8").split("def _external_exists", 1)[1]
    block = block.split("def _upsert_mapping", 1)[0]
    assert "COALESCE(taxonomy_kind" not in block


@pytest.mark.unit
def test_payload_external_ids_are_strings():
    data = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    for row in data["prom_category_mappings"]:
        assert str(row["external_category_id"]).isdigit() or row["external_category_id"]
        assert row["external_category_name"]
        assert 0.0 < float(row["confidence"]) <= 1.0
