"""Public shop configuration (no auth required)."""
from fastapi import APIRouter, Depends

from app.core.db_connect import get_connection_dep
from app.services.shop_settings import min_order_amount_to_kop, read_min_order_amount_uah

router = APIRouter()


@router.get("/shop/config")
def shop_config(_db: tuple = Depends(get_connection_dep)):
    """Public storefront settings for the checkout UI.

    ``min_order_amount_kop`` — minimum order sum in kopiykas; 0 = disabled.
    """
    conn, cur = _db
    min_amount_uah = read_min_order_amount_uah(cur)
    return {"min_order_amount_kop": min_order_amount_to_kop(min_amount_uah)}