"""Own-catalogue products from Rozetka Excel export (Alembic 094)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_DATA = Path(__file__).resolve().parents[1] / "data" / "me" / "rozetka_excel_094.json"
SOURCE_MARKER = "me_rozetka_excel_094"
OWN_SUPPLIER_CODE = "me"
LENGTH_ATTRIBUTE_ID = 179

# Rozetka marketplace category id -> Gadgeto internal category id (channel 1 mappings).
ROZETKA_CATEGORY_TO_INTERNAL: dict[str, int] = {
    "4670696": 41,
    "80171": 66,
    "80172": 73,
    "4673278": 1414,
    "80073": 62,
}

_BRAND_CANONICAL: dict[str, str] = {
    "biojee": "BIOJEE",
    "bajeal": "BAJEAL",
}


def _load() -> dict[str, Any]:
    return json.loads(_DATA.read_text(encoding="utf-8"))


def _backend_on_path() -> None:
    backend = Path(__file__).resolve().parents[2] / "backend"
    if backend.is_dir() and str(backend) not in sys.path:
        sys.path.insert(0, str(backend))


def _slug_taken(conn, slug: str, exclude_product_id: int | None = None) -> bool:
    if exclude_product_id is None:
        row = conn.execute(
            sa.text("SELECT 1 FROM products WHERE slug = :s"),
            {"s": slug},
        ).fetchone()
    else:
        row = conn.execute(
            sa.text("SELECT 1 FROM products WHERE slug = :s AND id <> :pid"),
            {"s": slug, "pid": exclude_product_id},
        ).fetchone()
    return row is not None


def _unique_slug(conn, base: str, exclude_product_id: int | None = None) -> str:
    if not _slug_taken(conn, base, exclude_product_id):
        return base
    for index in range(2, 10_002):
        candidate = f"{base}-{index}"
        if not _slug_taken(conn, candidate, exclude_product_id):
            return candidate
    raise RuntimeError(f"no free slug for base {base!r}")


def _generate_slug(conn, name: str, supplier_sku: str) -> str:
    _backend_on_path()
    from app.services.product_slug import (  # noqa: WPS433
        product_slug_base,
        stable_fallback_slug,
    )

    base = product_slug_base(name, sku=supplier_sku, external_id=supplier_sku)
    if not base:
        base = stable_fallback_slug(f"me:{supplier_sku}")
    return _unique_slug(conn, base)


def _own_supplier_id(conn) -> int:
    row = conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = :c"),
        {"c": OWN_SUPPLIER_CODE},
    ).fetchone()
    if not row:
        raise RuntimeError(
            "Supplier 'me' is missing — apply migration 078_me_supplier first."
        )
    return int(row[0])


def _resolve_brand_id(conn, brand_raw: str | None) -> int | None:
    if not brand_raw or str(brand_raw).strip().lower() in (
        "без бренда",
        "без бренду",
        "",
    ):
        return None
    key = str(brand_raw).strip().lower()
    display = _BRAND_CANONICAL.get(key, str(brand_raw).strip())
    row = conn.execute(
        sa.text("SELECT id FROM brands WHERE lower(name) = lower(:n)"),
        {"n": display},
    ).fetchone()
    if row:
        return int(row[0])
    _backend_on_path()
    from app.utils.slugify import slugify  # noqa: WPS433

    slug = slugify(display, fallback="brand")
    conn.execute(
        sa.text(
            "INSERT INTO brands (name, slug, is_active, created_at, updated_at) "
            "VALUES (:n, :s, TRUE, NOW(), NOW()) "
            "ON CONFLICT (name) DO NOTHING"
        ),
        {"n": display, "s": slug},
    )
    row = conn.execute(
        sa.text("SELECT id FROM brands WHERE lower(name) = lower(:n)"),
        {"n": display},
    ).fetchone()
    return int(row[0]) if row else None


def _category_id(rozetka_category_id: str) -> int:
    cid = ROZETKA_CATEGORY_TO_INTERNAL.get(str(rozetka_category_id))
    if cid is None:
        raise RuntimeError(f"No internal category mapping for Rozetka id {rozetka_category_id}")
    return cid


def _meta(row: dict[str, Any]) -> str:
    payload = {
        "me_rozetka_seed": SOURCE_MARKER,
        "seller_price_id": row["seller_price_id"],
        "rozetka_id": row["rozetka_id"],
        "rozetka_group_id": row.get("rozetka_group_id"),
        "rozetka_category_id": row.get("rozetka_category_id"),
    }
    return json.dumps(payload, ensure_ascii=False)


def _find_product(conn, supplier_id: int, supplier_sku: str) -> int | None:
    row = conn.execute(
        sa.text(
            "SELECT id FROM products "
            "WHERE supplier_id = :sid AND supplier_sku = :sku"
        ),
        {"sid": supplier_id, "sku": supplier_sku},
    ).fetchone()
    return int(row[0]) if row else None


def _upsert_product(conn, supplier_id: int, row: dict[str, Any]) -> tuple[int, str]:
    """Return (product_id, action). action: inserted | skipped | updated."""
    sku = str(row["supplier_sku"])
    existing_id = _find_product(conn, supplier_id, sku)
    if existing_id:
        return existing_id, "skipped"

    slug = _generate_slug(conn, str(row["name"]), sku)
    brand_id = _resolve_brand_id(conn, row.get("brand"))
    meta = _meta(row)
    result = conn.execute(
        sa.text(
            "INSERT INTO products ("
            "supplier_id, supplier_sku, sku, name, slug, brand_id, "
            "price, currency, stock_status, stock_qty, "
            "is_active, is_visible, status, meta_json, created_at, updated_at"
            ") VALUES ("
            ":sid, :ssku, :sku, :name, :slug, :bid, "
            ":price, 'UAH', 'in_stock', :qty, "
            "TRUE, TRUE, 'PUBLISHED', :meta, NOW(), NOW()"
            ") RETURNING id"
        ),
        {
            "sid": supplier_id,
            "ssku": sku,
            "sku": sku,
            "name": row["name"],
            "slug": slug,
            "bid": brand_id,
            "price": int(row["price"]),
            "qty": int(row["stock_qty"]),
            "meta": meta,
        },
    )
    pid = int(result.fetchone()[0])
    cat_id = _category_id(str(row["rozetka_category_id"]))
    conn.execute(
        sa.text(
            "INSERT INTO product_categories (product_id, category_id) "
            "VALUES (:pid, :cid) ON CONFLICT DO NOTHING"
        ),
        {"pid": pid, "cid": cat_id},
    )
    length = row.get("cable_length")
    if length:
        conn.execute(
            sa.text(
                "INSERT INTO product_attributes (product_id, attribute_id, value_text) "
                "VALUES (:pid, :aid, :val) "
                "ON CONFLICT DO NOTHING"
            ),
            {"pid": pid, "aid": LENGTH_ATTRIBUTE_ID, "val": length},
        )
    return pid, "inserted"


def _ensure_variation_group(
    conn,
    group_def: dict[str, Any],
    product_ids: dict[str, int],
    stats: dict[str, int],
) -> None:
    members = [
        product_ids[sid]
        for sid in group_def["member_seller_price_ids"]
        if sid in product_ids
    ]
    if len(members) < 2:
        stats["groups_skipped"] += 1
        return
    main_pid = product_ids.get(group_def["main_seller_price_id"])
    if not main_pid or main_pid not in members:
        main_pid = members[0]

    existing = conn.execute(
        sa.text(
            "SELECT g.id FROM product_variation_groups g "
            "JOIN product_variation_group_members m ON m.group_id = g.id "
            "WHERE m.product_id = :pid AND g.group_name = :gn"
        ),
        {"pid": main_pid, "gn": group_def["group_name"]},
    ).fetchone()
    if existing:
        stats["groups_skipped"] += 1
        return

    gid = conn.execute(
        sa.text(
            "INSERT INTO product_variation_groups (group_name, main_variant_id, created_at, updated_at) "
            "VALUES (:gn, :main, NOW(), NOW()) RETURNING id"
        ),
        {"gn": group_def["group_name"], "main": main_pid},
    ).fetchone()[0]
    stats["groups_created"] += 1
    order = 0
    for sid in group_def["member_seller_price_ids"]:
        pid = product_ids.get(sid)
        if pid is None:
            continue
        conn.execute(
            sa.text(
                "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
                "VALUES (:gid, :pid, :ord) ON CONFLICT (product_id) DO NOTHING"
            ),
            {"gid": gid, "pid": pid, "ord": order},
        )
        order += 1
        stats["group_members"] += 1


def upgrade(conn) -> dict[str, int]:
    data = _load()
    supplier_id = _own_supplier_id(conn)
    stats = {
        "products_inserted": 0,
        "products_skipped": 0,
        "groups_created": 0,
        "groups_skipped": 0,
        "group_members": 0,
    }
    product_ids: dict[str, int] = {}
    for row in data["products"]:
        pid, action = _upsert_product(conn, supplier_id, row)
        product_ids[row["seller_price_id"]] = pid
        if action == "inserted":
            stats["products_inserted"] += 1
        else:
            stats["products_skipped"] += 1

    for group_def in data.get("variation_groups", []):
        _ensure_variation_group(conn, group_def, product_ids, stats)
    return stats


def downgrade(conn) -> dict[str, int]:
    supplier_id = _own_supplier_id(conn)
    rows = conn.execute(
        sa.text(
            "SELECT id FROM products "
            "WHERE supplier_id = :sid "
            "AND meta_json IS NOT NULL "
            "AND meta_json::jsonb ->> 'me_rozetka_seed' = :src"
        ),
        {"sid": supplier_id, "src": SOURCE_MARKER},
    ).fetchall()
    pids = [int(r[0]) for r in rows]
    if not pids:
        return {"products_deleted": 0, "groups_deleted": 0}

    for pid in pids:
        conn.execute(
            sa.text(
                "DELETE FROM product_variation_group_members WHERE product_id = :pid"
            ),
            {"pid": pid},
        )
    conn.execute(
        sa.text(
            "DELETE FROM product_variation_groups g "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM product_variation_group_members m WHERE m.group_id = g.id"
            ")"
        ),
    )
    for pid in pids:
        conn.execute(
            sa.text("DELETE FROM product_attributes WHERE product_id = :pid"),
            {"pid": pid},
        )
        conn.execute(
            sa.text("DELETE FROM product_categories WHERE product_id = :pid"),
            {"pid": pid},
        )
        conn.execute(sa.text("DELETE FROM products WHERE id = :pid"), {"pid": pid})
    return {"products_deleted": len(pids), "groups_deleted": 0}
