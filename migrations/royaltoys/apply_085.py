"""Royal Toys outbound category mappings (085) — confirmed tier-A only."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_apply079_path = Path(__file__).resolve().parent / "apply_079.py"
_spec = importlib.util.spec_from_file_location("royaltoys_apply_079", _apply079_path)
_apply079 = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_apply079)

PROM_CHANNEL_ID = _apply079.PROM_CHANNEL_ID
ROZETKA_CHANNEL_ID = _apply079.ROZETKA_CHANNEL_ID
_category_id_by_slug = _apply079._category_id_by_slug
_upsert_channel_category = _apply079._upsert_channel_category

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "royaltoys"
PAYLOAD_NAME = "channel_mappings_085.json"
SOURCE_MARKER = "rt085_cat"


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def upgrade(conn) -> dict[str, int]:
    data = _load()
    stats = {"rozetka_upserted": 0, "prom_upserted": 0, "rozetka_skipped": 0, "prom_skipped": 0}
    for row in data.get("rozetka_category_mappings", []):
        cid = _category_id_by_slug(conn, row["internal_slug"])
        if cid is None:
            stats["rozetka_skipped"] += 1
            continue
        if _upsert_channel_category(
            conn,
            ROZETKA_CHANNEL_ID,
            cid,
            row["external_category_id"],
            row["external_category_name"],
            float(row.get("confidence", 0.98)),
            SOURCE_MARKER,
        ):
            stats["rozetka_upserted"] += 1
    for row in data.get("prom_category_mappings", []):
        cid = _category_id_by_slug(conn, row["internal_slug"])
        if cid is None:
            stats["prom_skipped"] += 1
            continue
        if _upsert_channel_category(
            conn,
            PROM_CHANNEL_ID,
            cid,
            row["external_category_id"],
            row["external_category_name"],
            float(row.get("confidence", 0.85)),
            SOURCE_MARKER,
        ):
            stats["prom_upserted"] += 1
    return stats


def downgrade(conn) -> dict[str, int]:
    data = _load()
    removed = {"rozetka": 0, "prom": 0}
    for section, ch_id, key in (
        ("rozetka_category_mappings", ROZETKA_CHANNEL_ID, "rozetka"),
        ("prom_category_mappings", PROM_CHANNEL_ID, "prom"),
    ):
        for row in data.get(section, []):
            cid = _category_id_by_slug(conn, row["internal_slug"])
            if cid is None:
                continue
            res = conn.execute(
                sa.text(
                    "DELETE FROM channel_category_mappings "
                    "WHERE channel_id = :ch AND internal_category_id = :ic AND source = :src"
                ),
                {"ch": ch_id, "ic": cid, "src": SOURCE_MARKER},
            )
            removed[key] += res.rowcount or 0
    return removed
