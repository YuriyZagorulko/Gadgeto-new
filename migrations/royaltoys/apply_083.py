"""Royal Toys outbound category mappings wave 2 (083) + legacy Roz id remediation."""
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
PAYLOAD_NAME = "channel_mappings_083.json"
SOURCE_MARKER = "rt083_cat"
SOURCE_FIX = "rt083_fix"

# Orphan Roz ids from legacy auto-mapping (not in channel_external_categories).
INVALID_LEGACY_ROZ_IDS = frozenset({"80249"})

ROZETKA_REMEDIATIONS: tuple[tuple[str, str, str], ...] = (
    ("pazly", "102848", "Пазли"),
    ("rozmalovky", "100784", "Розвиток і творчість"),
)


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def _valid_rozetka_external_ids(conn) -> set[str]:
    rows = conn.execute(
        sa.text(
            "SELECT external_id::text FROM channel_external_categories WHERE channel_id = :ch"
        ),
        {"ch": ROZETKA_CHANNEL_ID},
    ).fetchall()
    return {str(r[0]) for r in rows}


def _remediate_legacy_rozetka(conn) -> dict[str, int]:
    valid = _valid_rozetka_external_ids(conn)
    stats = {"updated": 0, "skipped": 0}
    for slug, ext_id, ext_name in ROZETKA_REMEDIATIONS:
        cid = _category_id_by_slug(conn, slug)
        if cid is None:
            stats["skipped"] += 1
            continue
        existing = conn.execute(
            sa.text(
                "SELECT id, external_category_id, status FROM channel_category_mappings "
                "WHERE channel_id = :ch AND internal_category_id = :ic"
            ),
            {"ch": ROZETKA_CHANNEL_ID, "ic": cid},
        ).fetchone()
        if not existing or existing[2] != "accepted":
            stats["skipped"] += 1
            continue
        cur_ext = str(existing[1])
        if cur_ext == ext_id:
            stats["skipped"] += 1
            continue
        if cur_ext in valid and cur_ext not in INVALID_LEGACY_ROZ_IDS:
            stats["skipped"] += 1
            continue
        conn.execute(
            sa.text(
                "UPDATE channel_category_mappings SET "
                "external_category_id = :e, external_category_name = :n, "
                "source = :src, confidence = 0.95, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {"e": ext_id, "n": ext_name, "src": SOURCE_FIX, "id": existing[0]},
        )
        stats["updated"] += 1
    return stats


def upgrade(conn) -> dict[str, Any]:
    data = _load()
    stats: dict[str, Any] = {
        "remediation": _remediate_legacy_rozetka(conn),
        "rozetka_upserted": 0,
        "prom_upserted": 0,
        "rozetka_skipped": 0,
        "prom_skipped": 0,
    }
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
            float(row.get("confidence", 0.95)),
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
    removed = {"rozetka": 0, "prom": 0, "fix": 0}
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
    for slug, _, _ in ROZETKA_REMEDIATIONS:
        cid = _category_id_by_slug(conn, slug)
        if cid is None:
            continue
        res = conn.execute(
            sa.text(
                "DELETE FROM channel_category_mappings "
                "WHERE channel_id = :ch AND internal_category_id = :ic AND source = :src"
            ),
            {"ch": ROZETKA_CHANNEL_ID, "ic": cid, "src": SOURCE_FIX},
        )
        removed["fix"] += res.rowcount or 0
    return removed
