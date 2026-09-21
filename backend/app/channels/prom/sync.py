"""Prom.ua bulk sync engine for price/stock updates.

Extracts changed products from the DB and pushes them to Prom.ua
via the bulk ``/products/edit_by_external_id`` endpoint in chunks.
"""

import logging

import psycopg2
import psycopg2.extras

from app.channels.prom.client import PromApiClient, _CHUNK_SIZE
from app.core.db_connect import DB

logger = logging.getLogger("prom.sync")

CHANNEL_ID = 2


def _get_changed_listings(cur, channel_id: int) -> list[dict]:
    """Fetch products that have changed since their last sync.

    Returns list of dicts with ``external_id``, ``price``, ``stock_qty``.
    Only exported products (have ``channel_listings.external_id``) that
    are active and available are included.
    """
    cur.execute(
        """SELECT cl.external_id, p.price, p.stock_qty, p.is_active, p.is_available
           FROM channel_listings cl
           JOIN products p ON p.id = cl.product_id
           WHERE cl.channel_id = %s
             AND cl.external_id IS NOT NULL
             AND cl.external_id != ''
             AND p.price > 0""",
        (channel_id,),
    )
    results = []
    for r in cur.fetchall():
        presence = "available"
        qty = r.get("stock_qty") or 0
        if not r["is_active"] or not r["is_available"] or qty <= 0:
            presence = "not_available"
            qty = 0
        results.append({
            "id": r["external_id"],
            "price": float(r["price"]) / 100.0,  # store in UAH, Prom expects in UAH
            "presence": presence,
            "quantity_in_stock": qty,
        })
    return results


async def sync_changed_stock(to_token: str = "", channel_id: int = CHANNEL_ID) -> dict:
    """Push changed stock/price for all exported Prom.ua products.

    Returns a summary: total_products, chunks_sent, errors.
    """
    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        listings = _get_changed_listings(cur, channel_id)
        if not listings:
            logger.info("No changed listings to sync for Prom.ua")
            return {"total_products": 0, "chunks_sent": 0, "errors": []}

        client = PromApiClient(token=to_token)
        chunks = list(client.chunk_items(listings))
        errors = []
        for idx, chunk in enumerate(chunks):
            try:
                result = await client.update_products_prices_and_quantities_bulk(chunk)
                logger.info("Prom.ua bulk sync chunk %d/%d: %s",
                            idx + 1, len(chunks), result)
            except Exception as exc:
                logger.error("Prom.ua bulk sync chunk %d/%d failed: %s",
                             idx + 1, len(chunks), exc)
                errors.append({"chunk": idx, "error": str(exc)})
        return {
            "total_products": len(listings),
            "chunks_sent": len(chunks),
            "errors": errors,
        }
    finally:
        conn.close()


__all__ = ["sync_changed_stock", "_get_changed_listings", "_CHUNK_SIZE"]
