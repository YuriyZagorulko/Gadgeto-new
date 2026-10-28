"""Me Rozetka Excel — product attributes from export audit (Alembic 096)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_DATA = (
    Path(__file__).resolve().parents[1] / "data" / "me" / "rozetka_excel_096_attributes.json"
)
SEED_MARKER = "me_rozetka_excel_094"
ATTR_MARKER = "me_rozetka_attrs_v096"


def _load() -> dict[str, Any]:
    return json.loads(_DATA.read_text(encoding="utf-8"))


def _own_supplier_id(conn) -> int:
    row = conn.execute(sa.text("SELECT id FROM suppliers WHERE code = 'me'")).fetchone()
    if not row:
        raise RuntimeError("Supplier 'me' is missing")
    return int(row[0])


def _product_id(conn, supplier_id: int, sku: str) -> int | None:
    row = conn.execute(
        sa.text(
            "SELECT id FROM products "
            "WHERE supplier_id = :sid AND supplier_sku = :sku "
            "AND meta_json::jsonb ->> 'me_rozetka_seed' = :seed"
        ),
        {"sid": supplier_id, "sku": sku, "seed": SEED_MARKER},
    ).fetchone()
    return int(row[0]) if row else None


def _attr_exists(
    conn,
    product_id: int,
    attribute_id: int,
    *,
    value_text: str | None = None,
    attribute_value_id: int | None = None,
) -> bool:
    if attribute_value_id is not None:
        row = conn.execute(
            sa.text(
                "SELECT 1 FROM product_attributes "
                "WHERE product_id = :pid AND attribute_id = :aid "
                "AND attribute_value_id = :vid"
            ),
            {"pid": product_id, "aid": attribute_id, "vid": attribute_value_id},
        ).fetchone()
        return row is not None
    row = conn.execute(
        sa.text(
            "SELECT 1 FROM product_attributes "
            "WHERE product_id = :pid AND attribute_id = :aid "
            "AND attribute_value_id IS NULL AND value_text = :vt"
        ),
        {"pid": product_id, "aid": attribute_id, "vt": value_text},
    ).fetchone()
    return row is not None


def _upsert_attribute(
    conn,
    product_id: int,
    spec: dict[str, Any],
    stats: dict[str, int],
) -> None:
    aid = int(spec["attribute_id"])
    vid = spec.get("attribute_value_id")
    vtext = spec.get("value_text")
    if vid is not None:
        if _attr_exists(conn, product_id, aid, attribute_value_id=int(vid)):
            stats["attrs_skipped"] += 1
            return
        conn.execute(
            sa.text(
                "INSERT INTO product_attributes "
                "(product_id, attribute_id, attribute_value_id) "
                "VALUES (:pid, :aid, :vid)"
            ),
            {"pid": product_id, "aid": aid, "vid": int(vid)},
        )
        stats["attrs_inserted"] += 1
        return
    if not vtext:
        stats["attrs_skipped"] += 1
        return
    vtext = str(vtext).strip()
    existing = conn.execute(
        sa.text(
            "SELECT id, value_text FROM product_attributes "
            "WHERE product_id = :pid AND attribute_id = :aid AND attribute_value_id IS NULL"
        ),
        {"pid": product_id, "aid": aid},
    ).fetchone()
    if existing:
        if (existing[1] or "").strip() == vtext:
            stats["attrs_skipped"] += 1
            return
        conn.execute(
            sa.text("UPDATE product_attributes SET value_text = :vt WHERE id = :id"),
            {"vt": vtext, "id": int(existing[0])},
        )
        stats["attrs_updated"] += 1
        return
    conn.execute(
        sa.text(
            "INSERT INTO product_attributes (product_id, attribute_id, value_text) "
            "VALUES (:pid, :aid, :vt)"
        ),
        {"pid": product_id, "aid": aid, "vt": vtext},
    )
    stats["attrs_inserted"] += 1


def _mark_meta(conn, product_id: int) -> None:
    row = conn.execute(
        sa.text("SELECT meta_json FROM products WHERE id = :id"),
        {"id": product_id},
    ).fetchone()
    meta = json.loads(row[0]) if row and row[0] else {}
    meta[ATTR_MARKER] = True
    conn.execute(
        sa.text("UPDATE products SET meta_json = :m WHERE id = :id"),
        {"m": json.dumps(meta, ensure_ascii=False), "id": product_id},
    )


def upgrade(conn) -> dict[str, int]:
    data = _load()
    supplier_id = _own_supplier_id(conn)
    stats = {
        "products_touched": 0,
        "products_missing": 0,
        "attrs_inserted": 0,
        "attrs_updated": 0,
        "attrs_skipped": 0,
    }
    for row in data["products"]:
        sku = str(row["supplier_sku"])
        pid = _product_id(conn, supplier_id, sku)
        if pid is None:
            stats["products_missing"] += 1
            continue
        for spec in row.get("attributes", []):
            _upsert_attribute(conn, pid, spec, stats)
        _mark_meta(conn, pid)
        stats["products_touched"] += 1
    return stats


def downgrade(conn) -> dict[str, int]:
    """Remove attributes defined in payload for marked Me Rozetka products."""
    data = _load()
    supplier_id = _own_supplier_id(conn)
    attr_ids = set()
    for row in data["products"]:
        for spec in row.get("attributes", []):
            attr_ids.add(int(spec["attribute_id"]))
    if not attr_ids:
        return {"attrs_removed": 0}
    removed = 0
    for row in data["products"]:
        sku = str(row["supplier_sku"])
        pid = _product_id(conn, supplier_id, sku)
        if pid is None:
            continue
        for spec in row.get("attributes", []):
            aid = int(spec["attribute_id"])
            vid = spec.get("attribute_value_id")
            vtext = spec.get("value_text")
            if vid is not None:
                res = conn.execute(
                    sa.text(
                        "DELETE FROM product_attributes "
                        "WHERE product_id = :pid AND attribute_id = :aid "
                        "AND attribute_value_id = :vid"
                    ),
                    {"pid": pid, "aid": aid, "vid": int(vid)},
                )
            elif vtext:
                res = conn.execute(
                    sa.text(
                        "DELETE FROM product_attributes "
                        "WHERE product_id = :pid AND attribute_id = :aid "
                        "AND attribute_value_id IS NULL AND value_text = :vt"
                    ),
                    {"pid": pid, "aid": aid, "vt": str(vtext).strip()},
                )
            else:
                continue
            removed += res.rowcount or 0
        row_meta = conn.execute(
            sa.text("SELECT meta_json FROM products WHERE id = :id"),
            {"id": pid},
        ).fetchone()
        if row_meta and row_meta[0]:
            meta = json.loads(row_meta[0])
            meta.pop(ATTR_MARKER, None)
            conn.execute(
                sa.text("UPDATE products SET meta_json = :m WHERE id = :id"),
                {"m": json.dumps(meta, ensure_ascii=False), "id": pid},
            )
    return {"attrs_removed": removed}
