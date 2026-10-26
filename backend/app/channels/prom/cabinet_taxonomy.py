"""Prom.ua marketplace categories from the seller cabinet XLS export.

Official source (Bearer ``PROM_TOKEN``):
``https://my.prom.ua/cabinet/export_categories/xls``

This is the full portal ``categoryId`` / ``portal_category_id`` tree (≈5.8k
leaves).  It is **not** the same as ``GET /groups/list`` (seller cabinet groups).
"""

from __future__ import annotations

import io
import logging
from typing import Any, Optional

import httpx

from app.channels.prom.errors import PROM_NOT_CONFIGURED_MESSAGE, PromNotConfiguredError
from app.core.config import settings

logger = logging.getLogger("prom.cabinet_taxonomy")

CABINET_EXPORT_XLS_URL = "https://my.prom.ua/cabinet/export_categories/xls"


def _require_token() -> str:
    token = (settings.PROM_TOKEN or "").strip()
    if not token:
        raise PromNotConfiguredError(PROM_NOT_CONFIGURED_MESSAGE)
    return token


def fetch_cabinet_export_xlsx_bytes(timeout: float = 60.0) -> bytes:
    """Download the cabinet category spreadsheet."""
    token = _require_token()
    resp = httpx.get(
        CABINET_EXPORT_XLS_URL,
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return resp.content


def parse_cabinet_export_xlsx(
    content: bytes,
    *,
    source_label: str = "cabinet_export_xls",
) -> list[dict[str, Any]]:
    """Parse XLSX bytes into marketplace category records.

    Each row supplies a leaf ``Идентификатор_подраздела`` and up to four
    hierarchy name columns.  ``parent_external_id`` is left ``None`` because
    the export only lists leaf section ids (path is stored in ``raw_json``).
    """
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError(
            "openpyxl is required to parse Prom cabinet category XLSX"
        ) from exc

    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
    ws = wb[wb.sheetnames[0]]
    records: list[dict[str, Any]] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[-1]:
            continue
        levels = [str(x).strip() for x in row[:4] if x]
        if not levels:
            continue
        try:
            external_id = str(int(row[-1]))
        except (TypeError, ValueError):
            continue
        url = (row[-2] or "").strip() if len(row) >= 2 else ""
        path = " / ".join(levels)
        records.append({
            "external_id": external_id,
            "name": levels[-1],
            "parent_external_id": None,
            "path": path,
            "portal_url": url,
            "source": source_label,
        })
    return records


def fetch_cabinet_portal_categories() -> list[dict[str, Any]]:
    """Download and parse the full marketplace category list."""
    return parse_cabinet_export_xlsx(fetch_cabinet_export_xlsx_bytes())


__all__ = [
    "CABINET_EXPORT_XLS_URL",
    "fetch_cabinet_export_xlsx_bytes",
    "fetch_cabinet_portal_categories",
    "parse_cabinet_export_xlsx",
]
