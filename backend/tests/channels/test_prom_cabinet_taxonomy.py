"""Unit tests for Prom cabinet XLS marketplace taxonomy parsing."""

from __future__ import annotations

import io

import pytest

from app.channels.prom.cabinet_taxonomy import parse_cabinet_export_xlsx
from app.channels.prom.taxonomy_kinds import TAXONOMY_KIND_MARKETPLACE, TAXONOMY_KIND_SELLER_GROUP


@pytest.mark.unit
def test_parse_cabinet_export_xlsx_minimal():
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Категории"
    ws.append([
        "Категория1",
        "Категория2",
        "Категория3",
        "Категория4",
        "Адрес_подраздела",
        "Идентификатор_подраздела",
    ])
    ws.append([
        "Техніка",
        "Аудіо",
        "Навушники",
        None,
        "https://prom.ua/ua/example",
        63715,
    ])
    buf = io.BytesIO()
    wb.save(buf)

    rows = parse_cabinet_export_xlsx(buf.getvalue())
    assert len(rows) == 1
    assert rows[0]["external_id"] == "63715"
    assert rows[0]["name"] == "Навушники"
    assert "Техніка" in rows[0]["path"]


@pytest.mark.unit
def test_taxonomy_kind_values_distinct():
    assert TAXONOMY_KIND_MARKETPLACE != TAXONOMY_KIND_SELLER_GROUP
