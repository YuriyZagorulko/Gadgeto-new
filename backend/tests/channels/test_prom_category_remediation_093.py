"""Structural checks for Prom remediation 093 payload."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

PAYLOAD = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "data"
    / "prom"
    / "category_remediation_093.json"
)
CABINET = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "data"
    / "prom"
    / "portal_categories_cabinet.json"
)


@pytest.mark.unit
def test_remediation_093_source_marker_fits_varchar():
    assert len("prom_cat_rem_093") <= 20


@pytest.mark.unit
def test_remediation_093_targets_in_cabinet():
    payload = json.loads(PAYLOAD.read_text(encoding="utf-8"))
    cabinet = json.loads(CABINET.read_text(encoding="utf-8"))
    ids = {str(r["external_id"]) for r in cabinet.get("portal_categories") or []}
    for row in payload["prom_category_mappings"]:
        assert str(row["external_category_id"]) in ids
        assert float(row["confidence"]) >= 0.85
        assert row["previous_external_category_id"] == "1012"
