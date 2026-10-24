import json
from typing import Optional, List
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Query, Depends

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor
from app.imports.registry import SUPPLIERS as SYSTEM_SUPPLIERS
from app.services.own_supplier import OWN_SUPPLIER_CODE

router = APIRouter()

SYSTEM_SUPPLIER_CODES: tuple[str, ...] = tuple(SYSTEM_SUPPLIERS.keys())


@router.get("/suppliers/system-integrations")
def list_system_integrations(user: dict = Depends(require_admin)):
    """Fixed integrations from ``app.imports.registry`` merged with DB rows."""
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, code, name, enabled FROM suppliers WHERE code = ANY(%s)",
            (list(SYSTEM_SUPPLIER_CODES),),
        )
        by_code = {r["code"]: r for r in cur.fetchall()}
        items = []
        for code in SYSTEM_SUPPLIER_CODES:
            meta = SYSTEM_SUPPLIERS[code]
            row = by_code.get(code)
            items.append(
                {
                    "code": code,
                    "name": meta["name"],
                    "id": row["id"] if row else None,
                    "enabled": bool(row["enabled"]) if row else False,
                    "present_in_db": row is not None,
                    "is_system": True,
                }
            )
        return {"items": items}
    finally:
        conn.close()


@router.get("/suppliers")
def list_suppliers(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    q: Optional[str] = None,
    user: dict = Depends(require_admin),
):
    conn, cur = admin_cursor()
    try:
        conds, params = ["1=1"], []
        if q:
            conds.append("(s.code ILIKE %s OR s.name ILIKE %s)")
            params += [f"%{q}%", f"%{q}%"]
        where = " AND ".join(conds)

        cur.execute(f"SELECT COUNT(*) AS c FROM suppliers s WHERE {where}", params)
        total = cur.fetchone()["c"]

        cur.execute(f"""
            SELECT s.id, s.code, s.name, s.enabled, s.config_json,
                   (SELECT COUNT(*) FROM products p WHERE p.supplier_id = s.id) AS products_count,
                   (SELECT COUNT(*) FROM supplier_categories sc
                      WHERE sc.supplier_id = s.id AND NOT sc.is_removed) AS categories_count,
                   (SELECT COUNT(*) FROM supplier_attributes sa
                      WHERE sa.supplier_id = s.id AND NOT sa.is_removed) AS attributes_count,
                   (SELECT COUNT(*) FROM import_jobs j WHERE j.supplier_id = s.id) AS imports_count,
                   (SELECT MAX(j.finished_at) FROM import_jobs j WHERE j.supplier_id = s.id) AS last_import_at
            FROM suppliers s
            WHERE {where}
            ORDER BY s.name
            LIMIT %s OFFSET %s
        """, params + [per_page, (page - 1) * per_page])
        items = cur.fetchall()
        # Parse config_json for each item
        for item in items:
            try:
                item["config"] = json.loads(item.pop("config_json")) if item.get("config_json") else {}
            except (ValueError, TypeError):
                item["config"] = {}
            item["is_system"] = item.get("code") in SYSTEM_SUPPLIERS
            item["is_own_catalogue"] = item.get("code") == OWN_SUPPLIER_CODE
        return {"items": items, "total": total, "page": page, "per_page": per_page}
    finally:
        conn.close()


@router.get("/suppliers/{sid}")
def get_supplier(sid: int, user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT * FROM suppliers WHERE id = %s", (sid,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Постачальника не знайдено")
        try:
            row["config"] = json.loads(row.pop("config_json") or "null")
        except (ValueError, TypeError):
            row["config"] = None
        cur.execute("""
            SELECT status, COUNT(*) AS c FROM import_jobs
            WHERE supplier_id = %s GROUP BY status
        """, (sid,))
        row["imports_by_status"] = {r["status"]: r["c"] for r in cur.fetchall()}
        row["is_system"] = row["code"] in SYSTEM_SUPPLIERS
        row["is_own_catalogue"] = row["code"] == OWN_SUPPLIER_CODE
        return row
    finally:
        conn.close()


class SupplierConfigUpdate(BaseModel):
    config: dict


@router.put("/suppliers/{sid}/config")
def update_supplier_config(sid: int, body: SupplierConfigUpdate, user: dict = Depends(require_admin)):
    """Update supplier config_json (e.g. image storage settings)."""
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT id FROM suppliers WHERE id = %s", (sid,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Постачальника не знайдено")
        cur.execute(
            "UPDATE suppliers SET config_json = %s WHERE id = %s",
            (json.dumps(body.config, ensure_ascii=False), sid),
        )
        return {"ok": True, "config": body.config}
    finally:
        conn.close()


class SupplierEnabledUpdate(BaseModel):
    enabled: bool


@router.put("/suppliers/{sid}/enabled")
def update_supplier_enabled(sid: int, body: SupplierEnabledUpdate, user: dict = Depends(require_admin)):
    """Toggle supplier enabled/disabled status.

    When a supplier is disabled, all its products are immediately marked
    as out of stock (both existing and future imports).
    """
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT id, code FROM suppliers WHERE id = %s", (sid,))
        supplier = cur.fetchone()
        if not supplier:
            raise HTTPException(status_code=404, detail="Постачальника не знайдено")
        cur.execute(
            "UPDATE suppliers SET enabled = %s, updated_at = NOW() WHERE id = %s",
            (body.enabled, sid),
        )
        if not body.enabled:
            # Immediately mark ALL existing products as out of stock
            cur.execute(
                "UPDATE products SET stock_status = 'out_of_stock', updated_at = NOW()"
                " WHERE supplier_id = %s AND stock_status = 'in_stock'",
                (sid,),
            )
            affected = cur.rowcount
        else:
            affected = 0
        status_label = "Увімкнено" if body.enabled else "Вимкнено"
        detail = f"Постачальника {status_label}"
        if not body.enabled and affected:
            detail += f". Оновлено товарів: {affected}"
        return {"ok": True, "enabled": body.enabled, "detail": detail,
                "products_updated": affected}
    finally:
        conn.close()


