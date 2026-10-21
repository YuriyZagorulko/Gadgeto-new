#!/usr/bin/env python3
"""Build self-contained JSON payloads for migration 074 (run from repo root).

Reads finalized audit artifacts under reports/royaltoys-mapping-audit/ and writes
JSON under migrations/data/royaltoys/. Does not connect to the database.
"""
from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
REPORT = REPO / "reports" / "royaltoys-mapping-audit"
OUT = Path(__file__).resolve().parent
IMPORTS_DATA = REPO / "backend" / "app" / "imports" / "data"


def _read_manifest() -> dict:
    return json.loads((REPORT / "MIGRATION_DATA_MANIFEST.json").read_text(encoding="utf-8"))


def main() -> None:
    man = _read_manifest()
    ap = man["attribute_plan"]["approved_for_migration_074"]

    # Stage-0 supplier dictionaries
    cats = []
    with (REPORT / "categories_full.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            cats.append(
                {
                    "external_id": row["external_id"].strip(),
                    "name": row["name"].strip(),
                    "parent_external_id": (row.get("parent_external_id") or "").strip() or None,
                }
            )
    attrs = []
    with (REPORT / "attributes_inventory.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            name = (row.get("param_name") or "").strip()
            if name:
                attrs.append({"name": name})

    new_categories = []
    seen_cat_slugs: set[str] = set()

    def _add_category(slug: str, display_name: str, parent_slug: str | None) -> None:
        if not slug or slug in seen_cat_slugs:
            return
        seen_cat_slugs.add(slug)
        new_categories.append(
            {"slug": slug, "display_name": display_name, "parent_slug": parent_slug}
        )

    with (REPORT / "proposed_new_internal_categories.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            _add_category(
                row["proposed_slug"].strip(),
                row["display_name"].strip(),
                (row.get("parent_slug") or "").strip() or None,
            )

    # Approved new leaves from category plan (not duplicated in proposed TSV batch).
    for leaf in man.get("approved_for_migration_074", {}).get("new_leaf_categories") or []:
        _add_category(
            (leaf.get("proposed_slug") or "").strip(),
            (leaf.get("display_name") or "").strip(),
            leaf.get("parent_slug") or None,
        )

    category_mappings = []
    with (REPORT / "category_mapping_final_proposed.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["manifest_status"] not in ("approved", "validated_proposed"):
                continue
            category_mappings.append(
                {
                    "rt_external_id": row["external_id"].strip(),
                    "rt_name": row["rt_name"].strip(),
                    "target_kind": row["target_kind"].strip(),
                    "target_slug": (row.get("target_slug") or "").strip(),
                }
            )

    attribute_mappings = ap["attribute_mappings"]
    value_mappings = ap["attribute_value_mappings"]
    normalization_rules = ap["normalization_rules"]

    new_attributes = []
    with (REPORT / "proposed_new_internal_attributes.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row.get("manifest_status") != "approved":
                continue
            new_attributes.append(
                {
                    "slug": row["proposed_slug"].strip(),
                    "name": row["proposed_name"].strip(),
                    "type": row["proposed_type"].strip(),
                }
            )

    enum_values = []
    seen_enum: set[tuple[str, str]] = set()
    for vm in value_mappings:
        if vm["mapping_status"] not in ("approved", "approved_new_enum"):
            continue
        key = (vm["internal_attribute_slug"], vm.get("proposed_target_key") or vm["proposed_target_value"])
        if key in seen_enum:
            continue
        seen_enum.add(key)
        enum_values.append(
            {
                "attribute_slug": vm["internal_attribute_slug"],
                "value": vm["proposed_target_value"],
                "value_slug": (vm.get("proposed_target_key") or "").strip(),
            }
        )

    meta = {
        "supplier_code": "royaltoys",
        "stage0_categories": len(cats),
        "stage0_attributes": len(attrs),
        "new_categories": len(new_categories),
        "category_mappings": len(category_mappings),
        "new_attributes": len(new_attributes),
        "attribute_mappings": len(attribute_mappings),
        "value_mappings_total": len(value_mappings),
        "value_enum_definitions": len(enum_values),
        "normalization_rules": len(normalization_rules),
        "category_offers_mapped": man["category_baseline"]["offers_mapped"],
        "checksum_offers": man["category_baseline"]["checksum_offers"],
        "excluded_from_074": {
            "cross_attribute_routes": [
                {
                    "rt_param_name": "Конструкція",
                    "rt_source_value": "кругла",
                    "reason": "Tier-1 resolver: one supplier-wide attribute mapping per param; no safe cross-target value route",
                }
            ],
            "leave_unmapped_params": 8,
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    payloads = {
        "meta.json": meta,
        "stage0_categories.json": cats,
        "stage0_attributes.json": attrs,
        "new_categories.json": new_categories,
        "category_mappings.json": category_mappings,
        "new_attributes.json": new_attributes,
        "attribute_mappings.json": attribute_mappings,
        "attribute_value_mappings.json": value_mappings,
        "attribute_enum_values.json": enum_values,
        "normalization_rules.json": normalization_rules,
    }
    for name, data in payloads.items():
        (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    IMPORTS_DATA.mkdir(parents=True, exist_ok=True)
    norm_for_import = list(normalization_rules)
    with (REPORT / "value_normalization_proposed.tsv").open(encoding="utf-8", newline="") as f:
        seen = {(r.get("attribute"), r.get("source_value")) for r in norm_for_import}
        for row in csv.DictReader(f, delimiter="\t"):
            if row.get("approval_status") != "blocked":
                continue
            key = (row["attribute"].strip(), row["source_value"].strip())
            if key in seen:
                continue
            seen.add(key)
            norm_for_import.append(
                {
                    "attribute": key[0],
                    "source_value": key[1],
                    "target_value": "",
                    "approval_status": "blocked",
                    "test_id": (row.get("test_id") or "").strip(),
                }
            )
    (IMPORTS_DATA / "royaltoys_value_normalization.json").write_text(
        json.dumps(norm_for_import, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
