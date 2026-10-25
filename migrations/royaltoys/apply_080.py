"""Royal Toys Rozetka outbound attribute/value mappings (Alembic 080)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "royaltoys"
PAYLOAD_NAME = "channel_mappings_080.json"

ROZETKA_CHANNEL_ID = 1
SOURCE_ATTR = "rt080_attr"
SOURCE_VAL = "rt080_val"


def _load() -> dict[str, Any]:
    return json.loads((DATA_DIR / PAYLOAD_NAME).read_text(encoding="utf-8"))


def _attr_id(conn, slug: str) -> int | None:
    row = conn.execute(sa.text("SELECT id FROM attributes WHERE slug = :s"), {"s": slug}).fetchone()
    return int(row[0]) if row else None


def _upsert_attr_mapping(conn, row: dict) -> bool:
    aid = _attr_id(conn, row["internal_attribute_slug"])
    if aid is None:
        return False
    ext_cat = row["external_category_id"]
    existing = conn.execute(
        sa.text(
            "SELECT id, external_attribute_id, status FROM channel_attribute_mappings "
            "WHERE channel_id = :ch AND internal_attribute_id = :ia AND external_category_id = :ec"
        ),
        {"ch": ROZETKA_CHANNEL_ID, "ia": aid, "ec": ext_cat},
    ).fetchone()
    if existing and existing[2] == "accepted" and existing[1] != row["external_attribute_id"]:
        return False
    if existing and existing[1] == row["external_attribute_id"] and existing[2] == "accepted":
        return False
    if existing:
        conn.execute(
            sa.text(
                "UPDATE channel_attribute_mappings SET "
                "external_attribute_id = :eid, external_attribute_name = :en, "
                "status = 'accepted', source = :src, confidence = :c, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {
                "eid": row["external_attribute_id"],
                "en": row["external_attribute_name"],
                "src": SOURCE_ATTR,
                "c": float(row.get("confidence", 1.0)),
                "id": existing[0],
            },
        )
        return True
    conn.execute(
        sa.text(
            "INSERT INTO channel_attribute_mappings "
            "(channel_id, internal_attribute_id, external_attribute_id, external_attribute_name, "
            "external_category_id, status, source, confidence, created_at, updated_at) "
            "VALUES (:ch, :ia, :eid, :en, :ec, 'accepted', :src, :c, NOW(), NOW())"
        ),
        {
            "ch": ROZETKA_CHANNEL_ID,
            "ia": aid,
            "eid": row["external_attribute_id"],
            "en": row["external_attribute_name"],
            "ec": ext_cat,
            "src": SOURCE_ATTR,
            "c": float(row.get("confidence", 1.0)),
        },
    )
    return True


def _resolve_value_id(conn, attr_slug: str, value_text: str) -> int | None:
    row = conn.execute(
        sa.text(
            "SELECT av.id FROM attribute_values av "
            "JOIN attributes a ON a.id = av.attribute_id "
            "WHERE a.slug = :slug AND av.value = :v LIMIT 1"
        ),
        {"slug": attr_slug, "v": value_text},
    ).fetchone()
    return int(row[0]) if row else None


def _upsert_val_mapping(conn, row: dict) -> bool:
    ext_cat = row["external_category_id"]
    iv = row.get("internal_value_id")
    if iv is None:
        iv = _resolve_value_id(
            conn, row["internal_attribute_slug"], row["internal_value_text"]
        )
    if iv is None:
        return False
    iv = int(iv)
    existing = conn.execute(
        sa.text(
            "SELECT id, external_value_id, status FROM channel_value_mappings "
            "WHERE channel_id = :ch AND internal_value_id = :iv AND external_category_id = :ec"
        ),
        {"ch": ROZETKA_CHANNEL_ID, "iv": iv, "ec": ext_cat},
    ).fetchone()
    eid = row.get("external_value_id") or None
    if existing and existing[2] == "accepted" and existing[1] != eid:
        return False
    if existing and existing[1] == eid and existing[2] == "accepted":
        return False
    if existing:
        conn.execute(
            sa.text(
                "UPDATE channel_value_mappings SET "
                "external_value_id = :eid, external_value_name = :en, "
                "status = 'accepted', source = :src, confidence = :c, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {
                "eid": eid,
                "en": row["external_value_name"],
                "src": SOURCE_VAL,
                "c": float(row.get("confidence", 1.0)),
                "id": existing[0],
            },
        )
        return True
    conn.execute(
        sa.text(
            "INSERT INTO channel_value_mappings "
            "(channel_id, internal_value_id, external_value_id, external_value_name, "
            "external_category_id, status, source, confidence, created_at, updated_at) "
            "VALUES (:ch, :iv, :eid, :en, :ec, 'accepted', :src, :c, NOW(), NOW())"
        ),
        {
            "ch": ROZETKA_CHANNEL_ID,
            "iv": iv,
            "eid": eid,
            "en": row["external_value_name"],
            "ec": ext_cat,
            "src": SOURCE_VAL,
            "c": float(row.get("confidence", 1.0)),
        },
    )
    return True


def upgrade(conn) -> dict[str, int]:
    data = _load()
    stats = {"attr_upserted": 0, "val_upserted": 0, "attr_skipped": 0, "val_skipped": 0}
    for row in data.get("rozetka_attribute_mappings", []):
        if _upsert_attr_mapping(conn, row):
            stats["attr_upserted"] += 1
        else:
            stats["attr_skipped"] += 1
    for row in data.get("rozetka_value_mappings", []):
        if _upsert_val_mapping(conn, row):
            stats["val_upserted"] += 1
        else:
            stats["val_skipped"] += 1
    return stats


def downgrade(conn) -> dict[str, int]:
    a = conn.execute(
        sa.text("DELETE FROM channel_value_mappings WHERE channel_id = :ch AND source = :s"),
        {"ch": ROZETKA_CHANNEL_ID, "s": SOURCE_VAL},
    )
    b = conn.execute(
        sa.text("DELETE FROM channel_attribute_mappings WHERE channel_id = :ch AND source = :s"),
        {"ch": ROZETKA_CHANNEL_ID, "s": SOURCE_ATTR},
    )
    return {"values": a.rowcount or 0, "attributes": b.rowcount or 0}
