"""Royal Toys attribute plan artifacts (no DB migration)."""
from __future__ import annotations

import csv
import json
from pathlib import Path

REPORT = Path(__file__).resolve().parents[2] / "reports" / "royaltoys-mapping-audit"


def test_attribute_plan_covers_all_175_params():
    inv = {r["param_name"] for r in csv.DictReader((REPORT / "attributes_inventory.tsv").open(), delimiter="\t")}
    prop = {r["rt_param_name"] for r in csv.DictReader((REPORT / "attribute_mapping_final_proposed.tsv").open(), delimiter="\t")}
    assert len(prop) == 175
    assert inv == prop


def test_typ_and_dimensions_strip():
    rows = {r["rt_param_name"]: r for r in csv.DictReader((REPORT / "attribute_mapping_final_proposed.tsv").open(), delimiter="\t")}
    for name in ("Тип", "Габарити: довжина", "Габарити: ширина", "Вага товару", "Країна реєстрації бренду"):
        assert rows[name]["manifest_status"] == "strip"
        assert rows[name]["proposed_action"] == "strip"


def test_attribute_coverage_metrics():
    cov = json.loads((REPORT / "ATTRIBUTE_COVERAGE_FINAL.json").read_text(encoding="utf-8"))
    assert cov["attributes_total"] == 175
    assert cov["param_instance_attribute_coverage_pct"] >= 65
    assert cov["value_coverage_on_mapped_attributes_pct"] >= 90
    assert cov["category_plan_unchanged"] is True


def test_manifest_category_plan_preserved():
    man = json.loads((REPORT / "MIGRATION_DATA_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["version"].startswith("category_plan_validated")
    assert man["attribute_plan"]["version"] == "attribute_plan_v3_final"
    approved = man["attribute_plan"]["approved_for_migration_074"]["attribute_mappings"]
    assert len(approved) == 47
    assert man["attribute_plan"]["status_counts"].get("proposed", 0) == 0
    assert man["attribute_plan"]["status_counts"].get("pending_review", 0) == 0
    assert man["category_baseline"]["checksum_offers"] == 17985
