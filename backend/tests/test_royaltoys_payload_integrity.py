"""Migration 074 payload ↔ manifest integrity (static, no DB)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.imports.royaltoys_value_passthrough import load_normalization_rules

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "migrations" / "data" / "royaltoys"
MANIFEST = REPO / "reports" / "royaltoys-mapping-audit" / "MIGRATION_DATA_MANIFEST.json"

VM = json.loads((DATA / "attribute_value_mappings.json").read_text(encoding="utf-8"))
META = json.loads((DATA / "meta.json").read_text(encoding="utf-8"))
NEW_ATTR = {r["slug"]: r["type"] for r in json.loads((DATA / "new_attributes.json").read_text())}

# Reuse attrs approved as select enum-match passthrough (audit v3).
REUSE_SELECT_SLUGS = frozenset(
    {
        "колір",
        "матеріал",
        "жанр",
        "тематика",
        "форма",
        "орієнтація",
        "призначення",
        "основа",
        "розмір",
        "вага",
        "довжина",
        "кількість кольорів",
        "кількість аркушів",
        "кількість елементів",
        "матеріал рами",
        "типорозмір",
    }
)


def _classify_passthrough(row: dict) -> str:
    slug = row["internal_attribute_slug"]
    typ = NEW_ATTR.get(slug)
    if typ in ("text", "number", "boolean"):
        return "text_like"
    if typ == "select":
        return "new_select_should_be_rare"
    if slug in REUSE_SELECT_SLUGS:
        return "reuse_select_enum_match"
    return "reuse_text_like"


def test_meta_counts_match_payload():
    assert META["value_mappings_total"] == len(VM)
    assert META["value_mappings_total"] == 2066
    assert META["attribute_mappings"] == 47
    assert META["category_mappings"] == 346
    assert META["normalization_rules"] == 39


def test_explicit_and_passthrough_row_counts():
    explicit = [r for r in VM if r["mapping_status"] in ("approved", "approved_new_enum")]
    passthrough = [r for r in VM if r["mapping_status"] == "approved_passthrough"]
    assert len(explicit) == 413
    assert len(passthrough) == 1653
    assert len(explicit) + len(passthrough) == 2066


def test_blocked_values_excluded_from_migration_bundle():
    assert not any(r["mapping_status"] == "blocked" for r in VM)
    assert not any(r.get("rt_source_value") == "Жіночий" for r in VM)
    rules, blocked = load_normalization_rules()
    assert ("Стать", "Жіночий") in blocked


def test_passthrough_classification_buckets():
    from collections import Counter

    passthrough = [r for r in VM if r["mapping_status"] == "approved_passthrough"]
    buckets = Counter(_classify_passthrough(r) for r in passthrough)
    assert buckets["text_like"] == 1158
    assert buckets["reuse_select_enum_match"] == 408
    assert buckets.get("new_select_should_be_rare", 0) == 0
    # Remaining reuse slugs (e.g. rozmiri, kilkist-arkushiv) are text-storage passthrough.
    assert buckets["reuse_text_like"] == 87


@pytest.mark.skipif(not MANIFEST.is_file(), reason="manifest not in workspace")
def test_manifest_attribute_plan_row_count():
    man = json.loads(MANIFEST.read_text(encoding="utf-8"))
    ap = man["attribute_plan"]["approved_for_migration_074"]
    assert len(ap["attribute_value_mappings"]) == 2066
    assert len(ap["attribute_mappings"]) == 47
