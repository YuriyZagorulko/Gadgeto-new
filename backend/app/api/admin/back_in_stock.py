"""Back-in-stock notification requests — admin listing + subscribe."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor

router = APIRouter()


class BackInStockRequest(BaseModel):
    product_id: int
    email: str
    name: str = ""


@router.post("/back-in-stock")
def subscribe_back_in_stock(data: BackInStockRequest):
    """Save a back-in-stock notification request (public, no auth needed)."""
    conn, cur = admin_cursor()
    try:
        cur.execute(
            """INSERT INTO back_in_stock_subscriptions
               (product_id, email, product_name, created_at, updated_at)
               VALUES (%s, %s, %s, NOW(), NOW())""",
            (data.product_id, data.email.strip(), data.name.strip() or None),
        )
        conn.commit()
        return {"ok": True, "detail": "Підписку збережено"}
    except Exception as exc:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        conn.close()


@router.get("/back-in-stock")
def list_subscriptions(
    page: int = Query(1, ge=1),
    per_page: int = Query(15, ge=1, le=100),
    status: Optional[str] = None,
    q: Optional[str] = None,
    sort: Optional[str] = Query("created_at", regex="^(created_at|email|product_name|notified_at)$"),
    order: Optional[str] = Query("desc", regex="^(asc|desc)$"),
    user: dict = Depends(require_admin),
):
    """List back-in-stock subscriptions with search, filter, pagination, sorting."""
    conn, cur = admin_cursor()
    try:
        conds = ["1=1"]
        params = []

        if q and q.strip():
            like = f"%{q.strip()}%"
            conds.append(
                "(s.email ILIKE %s OR s.product_name ILIKE %s OR EXISTS ("
                "SELECT 1 FROM products p WHERE p.id = s.product_id AND p.sku ILIKE %s))"
            )
            params.extend([like, like, like])

        if status == "pending":
            conds.append("s.notified_at IS NULL")
        elif status == "notified":
            conds.append("s.notified_at IS NOT NULL")
        elif status == "cancelled":
            conds.append("s.notified_at IS NOT NULL")  # placeholder for cancelled

        where = " AND ".join(conds)

        # Count
        cur.execute(
            f"SELECT COUNT(*) AS c FROM back_in_stock_subscriptions s WHERE {where}",
            params,
        )
        total = cur.fetchone()["c"]

        # Active subscriptions count (not yet notified)
        cur.execute(
            "SELECT COUNT(*) AS c FROM back_in_stock_subscriptions WHERE notified_at IS NULL"
        )
        active_total = cur.fetchone()["c"]

        # Sort
        sort_col = sort or "created_at"
        sort_dir = "DESC" if (order or "desc") == "desc" else "ASC"
        order_sql = f"{sort_col} {sort_dir}"

        offset = (page - 1) * per_page
        cur.execute(
            f"""SELECT s.id, s.product_id, s.email, s.product_name,
                      s.notified_at, s.created_at, s.updated_at,
                      p.name AS product_name_full, p.slug AS product_slug,
                      p.sku AS product_sku,
                      (SELECT url FROM product_images WHERE product_id = p.id
                       AND is_suppressed = FALSE ORDER BY sort_order, id LIMIT 1) AS product_image
               FROM back_in_stock_subscriptions s
               LEFT JOIN products p ON p.id = s.product_id
               WHERE {where}
               ORDER BY {order_sql}
               LIMIT %s OFFSET %s""",
            params + [per_page, offset],
        )
        items = cur.fetchall()

        return {
            "items": [
                {
                    "id": r["id"],
                    "product_id": r["product_id"],
                    "email": r["email"],
                    "product_name": r["product_name_full"] or r["product_name"],
                    "product_slug": r["product_slug"],
                    "product_sku": r["product_sku"],
                    "product_image": r["product_image"] or "",
                    "status": "notified" if r["notified_at"] else "pending",
                    "notified_at": r["notified_at"],
                    "created_at": r["created_at"],
                }
                for r in items
            ],
            "total": total,
            "active_total": active_total,
            "page": page,
            "per_page": per_page,
        }
    finally:
        conn.close()


@router.delete("/back-in-stock/{sid}")
def delete_subscription(
    sid: int,
    user: dict = Depends(require_admin),
):
    """Delete a back-in-stock subscription."""
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT id FROM back_in_stock_subscriptions WHERE id = %s", (sid,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Підписку не знайдено")
        cur.execute("DELETE FROM back_in_stock_subscriptions WHERE id = %s", (sid,))
        conn.commit()
        return {"ok": True, "detail": "Підписку видалено"}
    finally:
        conn.close()