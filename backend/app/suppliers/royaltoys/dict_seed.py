"""Idempotent Royal Toys supplier dictionary seed (Tier 1, stage 0).

Populates ``supplier_categories`` and ``supplier_attributes`` for
``supplier_code='royaltoys'`` without creating any mappings or touching
internal catalog tables.
"""

from __future__ import annotations

import csv
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.imports.supplier_dict_sync import SupplierDictSync

SUPPLIER_CODE = "royaltoys"


@dataclass
class SeedStats:
    categories_seen: int = 0
    categories_synced: int = 0
    categories_skipped: int = 0
    categories_errors: int = 0
    attributes_seen: int = 0
    attributes_synced: int = 0
    attributes_skipped: int = 0
    attributes_errors: int = 0
    error_messages: list[str] = field(default_factory=list)


def _parse_categories_from_xml(xml_path: Path) -> list[tuple[str, str, Optional[str]]]:
    """Return (external_id, name, parent_external_id) rows from YML."""
    rows: list[tuple[str, str, Optional[str]]] = []
    for _, elem in ET.iterparse(xml_path, events=("end",)):
        if elem.tag != "category":
            continue
        cid = (elem.attrib.get("id") or "").strip()
        name = (elem.text or "").strip()
        if not cid or not name:
            elem.clear()
            continue
        pid = (elem.attrib.get("parentId") or "").strip() or None
        rows.append((cid, name, pid))
        elem.clear()
    return rows


def seed_categories_from_xml(
    xml_path: Path,
    *,
    sync: Optional[SupplierDictSync] = None,
) -> SeedStats:
    """Upsert supplier_categories from a Royal Toys YML export."""
    stats = SeedStats()
    sync = sync or SupplierDictSync(SUPPLIER_CODE)
    xml_path = Path(xml_path)
    if not xml_path.is_file():
        raise FileNotFoundError(f"XML feed not found: {xml_path}")

    for cid, name, pid in _parse_categories_from_xml(xml_path):
        stats.categories_seen += 1
        try:
            sc_id = sync.sync_category(
                external_id=cid,
                name=name,
                parent_external_id=pid,
                allow_name_backfill=False,
            )
            if sc_id:
                stats.categories_synced += 1
            else:
                stats.categories_skipped += 1
        except Exception as exc:
            stats.categories_errors += 1
            if len(stats.error_messages) < 20:
                stats.error_messages.append(f"category {cid}: {exc}")
    return stats


def seed_attributes_from_inventory_tsv(
    tsv_path: Path,
    *,
    sync: Optional[SupplierDictSync] = None,
) -> SeedStats:
    """Upsert supplier_attributes (name-only, no external_id) from inventory TSV."""
    stats = SeedStats()
    sync = sync or SupplierDictSync(SUPPLIER_CODE)
    tsv_path = Path(tsv_path)
    if not tsv_path.is_file():
        raise FileNotFoundError(f"Attribute inventory not found: {tsv_path}")

    with tsv_path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            name = (row.get("param_name") or "").strip()
            if not name:
                continue
            stats.attributes_seen += 1
            try:
                sa_id = sync.sync_attribute(external_id=None, name=name)
                if sa_id:
                    stats.attributes_synced += 1
                else:
                    stats.attributes_skipped += 1
            except Exception as exc:
                stats.attributes_errors += 1
                if len(stats.error_messages) < 20:
                    stats.error_messages.append(f"attribute {name!r}: {exc}")
    return stats


def seed_stage0_dictionaries(
    xml_path: Path,
    attributes_tsv_path: Path,
) -> tuple[SeedStats, SeedStats]:
    """Run category + attribute dictionary seed in one pass (shared sync instance)."""
    sync = SupplierDictSync(SUPPLIER_CODE)
    cat_stats = seed_categories_from_xml(xml_path, sync=sync)
    attr_stats = seed_attributes_from_inventory_tsv(attributes_tsv_path, sync=sync)
    return cat_stats, attr_stats
