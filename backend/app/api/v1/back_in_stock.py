"""Back-in-stock notification requests (storefront → admin API proxy)."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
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
