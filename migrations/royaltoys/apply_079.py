"""Royal Toys outbound channel category mappings (Alembic 079)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "royaltoys"
PAYLOAD_NAME = "channel_mappings_079.json"

ROZETKA_CHANNEL_ID = 1
PROM_CHANNEL_ID = 2
# ``channel_category_mappings.source`` is VARCHAR(20) — keep markers short.
SOURCE_MARKER = "rt079_cat"


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def _category_id_by_slug(conn, slug: str) -> int | None:
    row = conn.execute(
        sa.text("SELECT id FROM categories WHERE slug = :s"),
        {"s": slug},
    ).fetchone()
    return int(row[0]) if row else None


def _upsert_channel_category(
    conn,
    channel_id: int,
    internal_category_id: int,
    external_id: str,
    external_name: str,
    confidence: float,
    source: str,
) -> bool:
    """Insert or update accepted mapping. Returns True if a row was written."""
    existing = conn.execute(
        sa.text(
            "SELECT id, external_category_id, status FROM channel_category_mappings "
            "WHERE channel_id = :ch AND internal_category_id = :ic"
        ),
        {"ch": channel_id, "ic": internal_category_id},
    ).fetchone()
    if existing and existing[2] == "accepted" and existing[1] != external_id:
        # Do not overwrite another accepted marketplace category mapping.
        return False
    if existing and existing[1] == external_id and existing[2] == "accepted":
        return False
    if existing:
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
                "src": source,
                "c": confidence,
                "id": existing[0],
            },
        )
        return True
    conn.execute(
        sa.text(
            "INSERT INTO channel_category_mappings "
            "(channel_id, internal_category_id, external_category_id, external_category_name, "
            "status, source, confidence, created_at, updated_at) "
            "VALUES (:ch, :ic, :e, :n, 'accepted', :src, :c, NOW(), NOW())"
        ),
        {
            "ch": channel_id,
            "ic": internal_category_id,
            "e": external_id,
            "n": external_name,
            "src": source,
            "c": confidence,
        },
    )
    return True


def upgrade(conn) -> dict[str, int]:
    data = _load()
    stats = {
        "rozetka_upserted": 0,
        "prom_upserted": 0,
        "rozetka_skipped_missing_slug": 0,
        "prom_skipped_missing_slug": 0,
    }
    for row in data.get("rozetka_category_mappings", []):
        cid = _category_id_by_slug(conn, row["internal_slug"])
        if cid is None:
            stats["rozetka_skipped_missing_slug"] += 1
            continue
        if _upsert_channel_category(
            conn,
            ROZETKA_CHANNEL_ID,
            cid,
            row["external_category_id"],
            row["external_category_name"],
            float(row.get("confidence", 1.0)),
            SOURCE_MARKER,
        ):
            stats["rozetka_upserted"] += 1

    for row in data.get("prom_category_mappings", []):
        cid = _category_id_by_slug(conn, row["internal_slug"])
        if cid is None:
            stats["prom_skipped_missing_slug"] += 1
            continue
        if _upsert_channel_category(
            conn,
            PROM_CHANNEL_ID,
            cid,
            row["external_category_id"],
            row["external_category_name"],
            float(row.get("confidence", 0.75)),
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
                    "WHERE channel_id = :ch AND internal_category_id = :ic "
                    "AND source = :src"
                ),
                {"ch": ch_id, "ic": cid, "src": SOURCE_MARKER},
            )
            removed[key] += res.rowcount or 0
    return removed
