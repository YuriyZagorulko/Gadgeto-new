"""Proposed Royal Toys value normalization rules (not applied in DB)."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

REPORT = Path(__file__).resolve().parents[2] / "reports" / "royaltoys-mapping-audit"

PROVEN_VIK_ALIASES = {
    "Від 3-х років": "Від 3 років",
    "Від 4-х років": "Від 4 років",
    "Від 5-ти років": "Від 5 років",
    "Від 6-ти років": "Від 6 років",
    "Від 12 міс": "Від 12 місяців",
    "Від 18 міс": "Від 18 місяців",
}


def _rules():
    with (REPORT / "value_normalization_proposed.tsv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def test_vik_rules_target_distinct_from_source():
    for src, tgt in PROVEN_VIK_ALIASES.items():
        assert src != tgt


@pytest.mark.parametrize("source,expected", list(PROVEN_VIK_ALIASES.items()))
def test_vik_proposed_rules_match_canonical_table(source, expected):
    rules = _rules()
    row = next(r for r in rules if r["attribute"] == "Вік" and r["source_value"] == source)
    assert row["target_value"] == expected
    assert row["test_id"].startswith("vik_")


def test_stat_unisex_maps_to_neutral_not_gendered():
    rules = _rules()
    row = next(r for r in rules if r["test_id"] == "stat_unisex_neutral")
    assert row["source_value"] == "Унісекс"
    assert row["target_value"] == "унісекс"
    assert row["target_value"] not in ("Хлопчик", "Дівчинка")


def test_stat_zhinochy_explicitly_blocked():
    rules = _rules()
    row = next(r for r in rules if r["test_id"] == "stat_zhinochy_blocked")
    assert row["approval_status"] == "blocked"
    assert row["target_value"] == ""
