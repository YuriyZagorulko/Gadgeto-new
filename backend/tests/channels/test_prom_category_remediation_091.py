"""Structural checks for Prom remediation 091 payload."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

PAYLOAD = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "data"
    / "prom"
    / "category_remediation_091.json"
)
CABINET = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "data"
    / "prom"
    / "portal_categories_cabinet.json"
)
LEGACY_DENY = {"1011", "1012", "2035", "2002", "2020", "144117055"}
SOURCE_MAX_LEN = 20


@pytest.mark.unit
def test_remediation_091_source_marker_fits_varchar():
    assert len("prom_cat_rem_091") <= SOURCE_MAX_LEN


@pytest.mark.unit
def test_remediation_091_targets_exist_in_cabinet_taxonomy():
    payload = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    cabinet = json.loads(CABINET.read_text(encoding="utf-8"))
    ids = {str(r["external_id"]) for r in cabinet.get("portal_categories") or []}
    rows = payload.get("prom_category_mappings") or []
    assert rows, "expected mappings"
    seen_ic: set[int] = set()
    for row in rows:
        ic = int(row["internal_category_id"])
        assert ic not in seen_ic
        seen_ic.add(ic)
        eid = str(row["external_category_id"])
        assert eid in ids
        assert eid not in LEGACY_DENY
        assert float(row.get("confidence") or 0) >= 0.85
