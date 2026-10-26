"""Prom.ua full marketplace taxonomy from cabinet XLS export (Alembic 089)."""
from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "prom"
PAYLOAD_NAME = "portal_categories_cabinet.json"
PROM_CHANNEL_ID = 2
SOURCE_MARKER = "cabinet_seed_089"


def _load_records() -> list[dict]:
    path = DATA_DIR / PAYLOAD_NAME
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("portal_categories") or []
    out = []
    for row in rows:
        eid = str(row.get("external_id") or "").strip()
        name = (row.get("name") or "").strip()
        if not eid or not name:
            continue
        parent = row.get("parent_external_id")
        out.append({
            "external_id": eid,
            "name": name,
            "parent_external_id": str(parent).strip() if parent else None,
            "path": row.get("path"),
            "portal_url": row.get("portal_url"),
        })
    return out


def upgrade(conn) -> dict[str, int]:
    records = _load_records()
    if not records:
        return {"seed_rows": 0, "created": 0, "updated": 0, "skipped_no_payload": 1}

    created = updated = 0
    for row in records:
        existing = conn.execute(
            sa.text(
                "SELECT id FROM channel_external_categories "
                "WHERE channel_id = :ch AND external_id = :eid"
            ),
            {"ch": PROM_CHANNEL_ID, "eid": row["external_id"]},
        ).fetchone()
        meta = {"prom_taxonomy_source": SOURCE_MARKER}
        if row.get("path"):
            meta["path"] = row["path"]
        if row.get("portal_url"):
            meta["portal_url"] = row["portal_url"]
        raw = json.dumps(meta, ensure_ascii=False)
        if existing:
            conn.execute(
                sa.text(
                    "UPDATE channel_external_categories SET name = :name, "
                    "parent_external_id = :parent, taxonomy_kind = 'marketplace', "
                    "raw_json = :raw, fetched_at = NOW(), updated_at = NOW() WHERE id = :id"
                ),
                {
                    "name": row["name"],
                    "parent": row["parent_external_id"],
                    "raw": raw,
                    "id": existing[0],
                },
            )
            updated += 1
        else:
            conn.execute(
                sa.text(
                    "INSERT INTO channel_external_categories "
                    "(channel_id, external_id, name, parent_external_id, taxonomy_kind, "
                    "raw_json, fetched_at, created_at, updated_at) "
                    "VALUES (:ch, :eid, :name, :parent, 'marketplace', :raw, NOW(), NOW(), NOW())"
                ),
                {
                    "ch": PROM_CHANNEL_ID,
                    "eid": row["external_id"],
                    "name": row["name"],
                    "parent": row["parent_external_id"],
                    "raw": raw,
                },
            )
            created += 1
    return {"seed_rows": len(records), "created": created, "updated": updated}


def downgrade(conn) -> dict[str, int]:
    result = conn.execute(
        sa.text(
            "DELETE FROM channel_external_categories "
            "WHERE channel_id = :ch AND raw_json LIKE :pat"
        ),
        {"ch": PROM_CHANNEL_ID, "pat": f"%{SOURCE_MARKER}%"},
    )
    return {"deleted": result.rowcount or 0}
