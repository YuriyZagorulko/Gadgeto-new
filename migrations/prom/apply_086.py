"""Prom.ua category remediation payload (Alembic 086)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "prom"
PAYLOAD_NAME = "category_remediation_086.json"
PROM_CHANNEL_ID = 2
SOURCE_MARKER = "prom_cat_remediation"


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def _external_exists(conn, external_id: str) -> bool:
    """086 runs before revision 087 adds ``taxonomy_kind`` — do not reference it."""
    row = conn.execute(
        sa.text(
            "SELECT 1 FROM channel_external_categories "
            "WHERE channel_id = :ch AND external_id = :e"
        ),
        {"ch": PROM_CHANNEL_ID, "e": external_id},
    ).fetchone()
    return row is not None


def _upsert_mapping(
    conn,
    internal_category_id: int,
    external_id: str,
    external_name: str,
    confidence: float,
) -> str:
    """Upsert accepted Prom mapping. Returns action label."""
    existing = conn.execute(
        sa.text(
            "SELECT id, external_category_id, status, source "
            "FROM channel_category_mappings "
            "WHERE channel_id = :ch AND internal_category_id = :ic"
        ),
        {"ch": PROM_CHANNEL_ID, "ic": internal_category_id},
    ).fetchone()

    if existing:
        cur_eid, status, source = existing[1], existing[2], existing[3]
        if status == "accepted" and source == "manual" and cur_eid != external_id:
            return "skipped_manual"
        conn.execute(
            sa.text(
                "UPDATE channel_category_mappings SET "
                "external_category_id = :e, external_category_name = :n, "
                "status = 'accepted', source = :src, confidence = :c, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {
                "e": external_id,
                "n": external_name,
                "src": SOURCE_MARKER,
                "c": confidence,
                "id": existing[0],
            },
        )
        return "updated" if cur_eid != external_id else "refreshed"

    conn.execute(
        sa.text(
            "INSERT INTO channel_category_mappings "
            "(channel_id, internal_category_id, external_category_id, "
            "external_category_name, status, source, confidence, created_at, updated_at) "
            "VALUES (:ch, :ic, :e, :n, 'accepted', :src, :c, NOW(), NOW())"
        ),
        {
            "ch": PROM_CHANNEL_ID,
            "ic": internal_category_id,
            "e": external_id,
            "src": SOURCE_MARKER,
            "c": confidence,
            "n": external_name,
        },
    )
    return "inserted"


def upgrade(conn) -> dict[str, int]:
    data = _load()
    stats = {
        "applied": 0,
        "skipped_missing_taxonomy": 0,
        "skipped_manual": 0,
        "updated": 0,
        "inserted": 0,
        "refreshed": 0,
    }
    for row in data.get("prom_category_mappings", []):
        icid = int(row["internal_category_id"])
        eid = str(row["external_category_id"])
        ename = str(row["external_category_name"])
        conf = float(row.get("confidence") or 0.9)
        if not _external_exists(conn, eid):
            stats["skipped_missing_taxonomy"] += 1
            continue
        action = _upsert_mapping(conn, icid, eid, ename, conf)
        stats[action] = stats.get(action, 0) + 1
        if action not in ("skipped_manual",):
            stats["applied"] += 1
    return stats


def downgrade(conn) -> dict[str, int]:
    """Remove only mappings introduced by this revision's source marker."""
    result = conn.execute(
        sa.text(
            "DELETE FROM channel_category_mappings "
            "WHERE channel_id = :ch AND source = :src"
        ),
        {"ch": PROM_CHANNEL_ID, "src": SOURCE_MARKER},
    )
    return {"deleted": result.rowcount or 0}
