"""Stage-1 audit artifact checks (no migration applied).

Validates proposal TSVs under ``reports/royaltoys-mapping-audit/`` for
internal consistency before the consolidated ``074_royaltoys_*`` migration
is authored and approved.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

REPORT = Path(__file__).resolve().parents[2] / "reports" / "royaltoys-mapping-audit"


def _read_tsv(name: str) -> list[dict[str, str]]:
    path = REPORT / name
    assert path.is_file(), f"missing audit file: {path}"
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def test_category_proposals_cover_all_rt_external_ids():
    full = _read_tsv("categories_full.tsv")
    proposed = _read_tsv("category_mapping_proposed.tsv")
    full_ids = {r["external_id"] for r in full}
    prop_ids = {r["rt_external_id"] for r in proposed}
    assert full_ids == prop_ids


def test_no_duplicate_category_external_ids_in_proposals():
    proposed = _read_tsv("category_mapping_proposed.tsv")
    ids = [r["rt_external_id"] for r in proposed]
    assert len(ids) == len(set(ids))


def test_attribute_proposals_match_inventory():
    inv = _read_tsv("attributes_inventory.tsv")
    proposed = _read_tsv("attribute_mapping_proposed.tsv")
    assert {r["param_name"] for r in inv} == {r["rt_param_name"] for r in proposed}


def test_blocked_typ_attribute_not_mapped_to_device_type():
    proposed = _read_tsv("attribute_mapping_proposed.tsv")
    typ = next(r for r in proposed if r["rt_param_name"] == "Тип")
    assert typ["action"] == "pending_review"
    assert "тип пристрою" not in (typ.get("internal_lookup") or "").lower()


def test_rrc_pseudo_category_marked_exclude():
    proposed = _read_tsv("category_mapping_proposed.tsv")
    rrc = next(r for r in proposed if r["rt_external_id"] == "100")
    assert rrc["action"] == "exclude"


def test_manifest_validated_category_plan_coverage():
    import json

    manifest = json.loads((REPORT / "MIGRATION_DATA_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["version"].startswith("category_plan_validated")
    cov_path = REPORT / "CATEGORY_COVERAGE_FINAL.json"
    assert cov_path.is_file()
    cov = json.loads(cov_path.read_text(encoding="utf-8"))
    assert cov["checksum_ok"] is True
    assert cov["meets_95pct_combined_mapped"] is True
    assert cov["combined_mapped_offers"] == 17881
    block = manifest["approved_for_migration_074"]
    reuse = block["category_mappings_existing_internal"]
    leaves = block["category_mappings_to_new_leaves"]
    assert len(reuse) == 28
    assert sum(m["offer_count_xml"] for m in reuse) == 3263
    assert len(block["new_leaf_categories"]) == 8
    assert len(leaves) == 12
    assert sum(m["offer_count_xml"] for m in leaves) == 2390
    assert manifest["policy_locked"]["category_100"]["status"] == "excluded"
    assert manifest["policy_locked"]["category_263"]["status"] == "approved"
    assert manifest["policy_locked"]["category_263"]["internal_leaf_slug"] == "utsinka"
    assert manifest["policy_locked"]["category_945"]["status"] == "orphan_deferred"
    cov = manifest["coverage"]["by_status"]
    assert cov["approved"] == 5653
    assert cov["validated_proposed"] == 12228
    assert cov["promo_deferred"] == 0
    assert cov["orphan_deferred"] == 8
    assert cov["excluded"] == 1
    assert manifest["coverage"]["checksum_ok"] is True
    assert cov["unmapped"] == 95
    assert manifest["coverage"]["combined_mapped_pct"] == 99.42
    assert manifest["category_plan_validated"]["new_leaf_categories_validated"] == 279
    leaves = manifest["approved_for_migration_074"]["new_leaf_categories"]
    assert any(l["proposed_slug"] == "utsinka" for l in leaves)
    maps = manifest["approved_for_migration_074"]["category_mappings_to_new_leaves"]
    assert any(m["rt_external_id"] == "263" for m in maps)
    assert cov_path.with_name("category_mapping_final_proposed.tsv").is_file()


def test_offer_reconciliation_eight_orphan_category_945():
    import json

    recon = json.loads((REPORT / "offer_reconciliation.json").read_text(encoding="utf-8"))
    assert recon["offers_unknown_count"] == 8
    assert recon["categoryIds_in_xml_not_in_tsv"] == ["945"]


def test_promo_category_263_not_create_new():
    proposed = _read_tsv("category_mapping_proposed.tsv")
    promo = next(r for r in proposed if r["rt_external_id"] == "263")
    assert promo["action"] == "pending_promo_review"
    catalog = _read_tsv("category_create_new_catalog.tsv")
    assert not any(r["rt_external_id"] == "263" for r in catalog)


@pytest.mark.integration
def test_high_confidence_attribute_slugs_exist_in_db(db_cursor):
    """Proposal slugs for high-confidence attrs must resolve on the connected DB."""
    proposed = _read_tsv("attribute_mapping_proposed.tsv")
    cur = db_cursor
    for row in proposed:
        if row["confidence"] != "high":
            continue
        lookup = row.get("internal_lookup") or ""
        if not lookup.startswith("slug:"):
            continue
        slug = lookup[5:]
        cur.execute("SELECT id FROM attributes WHERE slug=%s", (slug,))
        assert cur.fetchone(), f"missing internal attribute slug {slug!r} for {row['rt_param_name']}"
