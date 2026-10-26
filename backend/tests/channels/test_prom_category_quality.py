"""Unit tests for Prom category mapping quality classification."""

import pytest

from app.channels.prom.category_quality import (
    MappingQuality,
    build_parent_index,
    classify_prom_mapping,
    is_denied_prom_category,
    name_alignment_ratio,
)

EXT = {
    "2001": {"name": "Корпуси", "parent_external_id": "1001"},
    "1001": {"name": "Комплектуючі для ПК", "parent_external_id": None},
    "1011": {"name": "Дозвілля", "parent_external_id": None},
    "144117055": {"name": "Корневая группа", "parent_external_id": None},
}
PARENTS = build_parent_index(EXT)


@pytest.mark.unit
def test_denied_root_categories():
    assert is_denied_prom_category("144117055")
    assert is_denied_prom_category("1011")
    assert not is_denied_prom_category("2001")


@pytest.mark.unit
def test_name_alignment_for_phone_cases():
    ratio = name_alignment_ratio(
        "Чохли для телефонів",
        "Чохли для смартфонів",
    )
    assert ratio >= 0.62


@pytest.mark.unit
def test_leaf_mapping_high_trust_source():
    q = classify_prom_mapping(
        external_category_id="2001",
        external_categories=EXT,
        parent_index=PARENTS,
        map_status="accepted",
        map_source="prom_map_remediation",
        confidence=0.95,
        internal_category_name="Корпуси для ПК",
        prom_category_name="Корпуси",
    )
    assert q.tier == "verified_high"
    assert q.is_verified


@pytest.mark.unit
def test_root_bucket_is_not_verified():
    q = classify_prom_mapping(
        external_category_id="144117055",
        external_categories=EXT,
        parent_index=PARENTS,
        map_status="accepted",
        map_source="gapfill_root",
        confidence=0.5,
    )
    assert q.tier == "root_or_top_bucket"
    assert not q.is_verified


@pytest.mark.unit
def test_auto_matcher_aligns_by_name_at_medium_confidence():
    q = classify_prom_mapping(
        external_category_id="2001",
        external_categories=EXT,
        parent_index=PARENTS,
        map_status="accepted",
        map_source="auto_matcher",
        confidence=0.75,
        internal_category_name="Корпуси для ПК",
        prom_category_name="Корпуси",
    )
    assert q.tier == "verified_medium"
    assert isinstance(q, MappingQuality)
