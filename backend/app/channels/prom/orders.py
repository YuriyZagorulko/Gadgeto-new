"""Prom.ua order import engine.

Fetches orders from Prom.ua via the API and stores them locally.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

import psycopg2
import psycopg2.extras

from app.channels.prom.client import PromApiClient
from app.core.db_connect import DB

logger = logging.getLogger("prom.orders")

CHANNEL_ID = 2


def _save_orders(cur, orders: list[dict]) -> int:
    """Persist Prom.ua orders into the local ``orders`` table.

    Upserts by the Prom.ua order ID stored in ``payment_id`` (used as external
    identifier).  Returns the number of inserted + updated rows.
    """
    saved = 0
    for order in orders:
        order_id = order.get("id")
        if not order_id:
            continue
        # Map Prom status to internal order status
        prom_status = (order.get("status") or "pending").lower().strip()
        status_map = {
            "pending": "pending",
            "received": "processing",
            "paid": "paid",
            "delivered": "delivered",
            "cancelled": "cancelled",
            "canceled": "cancelled",
            "draft": "pending",
        }
        internal_status = status_map.get(prom_status, "pending")

        # Build buyer name
        first = (order.get("client_first_name") or "").strip()
        last = (order.get("client_last_name") or "").strip()
        middle = (order.get("client_second_name") or "").strip()
        buyer_name = " ".join(p for p in [first, middle, last] if p)

        phone = (order.get("phone") or "").strip()[:50]
        email = (order.get("email") or "").strip()[:255]
        price_str = str(order.get("price") or "0").replace(",", ".")
        amount = int(float(price_str) * 100)  # convert UAH string to kopiyky

        delivery_address = (order.get("delivery_address") or "").strip()[:500]

        # Upsert via payment_id (Prom.ua order id)
        cur.execute(
            """INSERT INTO orders
               (number, buyer_name, email, phone, status, total_amount,
                subtotal_amount, delivery_address, payment_method, notes,
                created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
               ON CONFLICT (number) DO UPDATE SET
                 status = EXCLUDED.status,
                 total_amount = EXCLUDED.total_amount,
                 buyer_name = EXCLUDED.buyer_name,
                 phone = EXCLUDED.phone,
                 delivery_address = EXCLUDED.delivery_address,
                 updated_at = NOW()""",
            (
                f"PROM-{order_id}",  # unique order number
                buyer_name,
                email,
                phone,
                internal_status,
                amount,
                amount,
                delivery_address,
                "prom",
                f"Import from Prom.ua order #{order_id}",
            ),
        )
        saved += 1
    return saved


async def import_orders(
    status: Optional[str] = None,
    limit: int = 100,
    token: str = "",
) -> dict:
    """Fetch orders from Prom.ua and persist them locally.

    Args:
        status: Filter by Prom.ua order status (pending, received, ...)
        limit: Max orders to import (per page).
        token: PROM_TOKEN override (uses config default if empty).

    Returns:
        Summary dict with orders_fetched, orders_saved.
    """
    client = PromApiClient(token=token or None)
    response = await client.get_orders_list(status=status, limit=limit)

    orders_data = response.get("orders") or []
    if not orders_data:
        return {"orders_fetched": 0, "orders_saved": 0}

    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        saved = _save_orders(cur, orders_data)
        conn.commit()
        return {"orders_fetched": len(orders_data), "orders_saved": saved}
    finally:
        conn.close()


__all__ = ["import_orders", "_save_orders"]
