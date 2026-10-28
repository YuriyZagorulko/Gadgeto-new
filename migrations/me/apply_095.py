"""Me Rozetka Excel — price correction (minor units) and variation visibility (094)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_DATA = Path(__file__).resolve().parents[1] / "data" / "me" / "rozetka_excel_094.json"
SOURCE_MARKER = "me_rozetka_excel_094"
PRICE_FIX_MARKER = "me_rozetka_price_fixed_v095"
# Excel prices are whole UAH; ``products.price`` is kopecks (÷100 in UI).
# Stored values equal Excel UAH integers → multiply once by 100 for correct display.
# (Task text mentions ×45; targets like 110/139 грн require ×100 to kopecks.)
UAH_TO_MINOR_UNITS = 100


def _load() -> dict[str, Any]:
    return json.loads(_DATA.read_text(encoding="utf-8"))


def _own_supplier_id(conn) -> int:
    row = conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = 'me'"),
    ).fetchone()
    if not row:
        raise RuntimeError("Supplier 'me' is missing")
    return int(row[0])


def _target_products(conn, supplier_id: int) -> list[tuple[int, str, str | None]]:
    rows = conn.execute(
        sa.text(
            "SELECT id, supplier_sku, meta_json FROM products "
            "WHERE supplier_id = :sid "
            "AND meta_json IS NOT NULL "
            "AND meta_json::jsonb ->> 'me_rozetka_seed' = :src"
        ),
        {"sid": supplier_id, "src": SOURCE_MARKER},
    ).fetchall()
    return [(int(r[0]), str(r[1]), r[2]) for r in rows]


def _catalog_price_uah(sku: str, data: dict[str, Any]) -> int | None:
    for row in data["products"]:
        if row["supplier_sku"] == sku:
            return int(row["price"])
    return None


def _fix_prices(conn, supplier_id: int, data: dict[str, Any]) -> dict[str, int]:
    stats = {"prices_updated": 0, "prices_skipped": 0}
    for pid, sku, meta_raw in _target_products(conn, supplier_id):
        meta = json.loads(meta_raw) if meta_raw else {}
        if meta.get(PRICE_FIX_MARKER):
            stats["prices_skipped"] += 1
            continue
        catalog_uah = _catalog_price_uah(sku, data)
        if catalog_uah is None:
            stats["prices_skipped"] += 1
            continue
        row = conn.execute(
            sa.text("SELECT price FROM products WHERE id = :id"),
            {"id": pid},
        ).fetchone()
        old_price = int(row[0]) if row else 0
        new_price = catalog_uah * UAH_TO_MINOR_UNITS
        if old_price == new_price and meta.get("catalog_price_uah") == catalog_uah:
            meta[PRICE_FIX_MARKER] = UAH_TO_MINOR_UNITS
            conn.execute(
                sa.text("UPDATE products SET meta_json = :m WHERE id = :id"),
                {"m": json.dumps(meta, ensure_ascii=False), "id": pid},
            )
            stats["prices_skipped"] += 1
            continue
        if "price_before_v095" not in meta:
            meta["price_before_v095"] = old_price
        meta["catalog_price_uah"] = catalog_uah
        meta[PRICE_FIX_MARKER] = UAH_TO_MINOR_UNITS
        conn.execute(
            sa.text(
                "UPDATE products SET price = :p, meta_json = :m, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {"p": new_price, "m": json.dumps(meta, ensure_ascii=False), "id": pid},
        )
        stats["prices_updated"] += 1
    return stats


def _sync_variation_visibility(conn, supplier_id: int) -> dict[str, int]:
    """Keep only main variant visible in catalog listings per group."""
    stats = {"visible_main": 0, "hidden_variants": 0}
    groups = conn.execute(
        sa.text(
            """
            SELECT DISTINCT g.id, g.main_variant_id
            FROM product_variation_groups g
            JOIN product_variation_group_members m ON m.group_id = g.id
            JOIN products p ON p.id = m.product_id
            WHERE p.supplier_id = :sid
              AND p.meta_json::jsonb ->> 'me_rozetka_seed' = :src
            """
        ),
        {"sid": supplier_id, "src": SOURCE_MARKER},
    ).fetchall()
    for gid, main_id in groups:
        main_id = int(main_id) if main_id else None
        members = conn.execute(
            sa.text(
                "SELECT product_id FROM product_variation_group_members WHERE group_id = :g"
            ),
            {"g": gid},
        ).fetchall()
        for (member_id,) in members:
            member_id = int(member_id)
            visible = member_id == main_id
            conn.execute(
                sa.text(
                    "UPDATE products SET is_visible = :v, updated_at = NOW() "
                    "WHERE id = :pid AND supplier_id = :sid"
                ),
                {"v": visible, "pid": member_id, "sid": supplier_id},
            )
            if visible:
                stats["visible_main"] += 1
            else:
                stats["hidden_variants"] += 1
    return stats


def upgrade(conn) -> dict[str, Any]:
    data = _load()
    supplier_id = _own_supplier_id(conn)
    stats = _fix_prices(conn, supplier_id, data)
    stats.update(_sync_variation_visibility(conn, supplier_id))
    return stats


def downgrade(conn) -> dict[str, Any]:
    supplier_id = _own_supplier_id(conn)
    stats = {"prices_reverted": 0, "visibility_restored": 0}
    for pid, _sku, meta_raw in _target_products(conn, supplier_id):
        meta = json.loads(meta_raw) if meta_raw else {}
        if not meta.get(PRICE_FIX_MARKER):
            continue
        old = meta.get("price_before_v095")
        if old is not None:
            conn.execute(
                sa.text("UPDATE products SET price = :p, updated_at = NOW() WHERE id = :id"),
                {"p": int(old), "id": pid},
            )
            stats["prices_reverted"] += 1
        meta.pop(PRICE_FIX_MARKER, None)
        meta.pop("price_before_v095", None)
        conn.execute(
            sa.text("UPDATE products SET meta_json = :m WHERE id = :id"),
            {"m": json.dumps(meta, ensure_ascii=False), "id": pid},
        )
        conn.execute(
            sa.text(
                "UPDATE products SET is_visible = TRUE, updated_at = NOW() "
                "WHERE id = :id AND supplier_id = :sid"
            ),
            {"id": pid, "sid": supplier_id},
        )
        stats["visibility_restored"] += 1
    return stats
