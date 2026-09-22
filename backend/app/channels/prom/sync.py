"""Prom.ua bulk sync engine for price/stock updates.

Pushes every exportable product (same gates as the YML feed) to Prom.ua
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
    """Build bulk-update items for every exportable Prom.ua product.

    Reuses the feed's single source of truth
    (``app.channels.prom.feed.fetch_exportable_products``) so the API push
    and the YML feed can never disagree about export gates, stock
    availability or commission-aware pricing.  The item ``id`` is the same
    internal product id that the feed publishes as the offer id; Prom.ua
    stores it as the product's external_id on feed import.

    Returns list of dicts with ``id``, ``price``, ``presence``,
    ``quantity_in_stock`` — the exact body shape expected by
    ``POST /products/edit_by_external_id`` (price in UAH major units).
    """
    from app.channels.prom.feed import fetch_exportable_products

    products = fetch_exportable_products(cur, channel_id)
    return [
        {
            "id": str(p["id"]),
            "price": round(float(p["export_price"]), 2),
            "presence": "available" if p["available"] else "not_available",
            "quantity_in_stock": p["export_qty"] or 0,
        }
        for p in products
    ]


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
        processed_total = 0
        item_errors_total = 0
        for idx, chunk in enumerate(chunks):
            try:
                result = await client.update_products_prices_and_quantities_bulk(chunk)
                # Business-level acceptance: the API answers HTTP 200 with
                # per-item ``processed_ids`` / ``errors``.  Chunks whose items
                # are not yet imported by Prom (feed not pulled yet) return
                # {"id": "Продукт не найден"} per item — counted, not raised.
                processed = len(result.get("processed_ids") or []) if isinstance(result, dict) else 0
                item_errs = result.get("errors") if isinstance(result, dict) else None
                processed_total += processed
                if isinstance(item_errs, dict) and item_errs:
                    item_errors_total += len(item_errs)
                    logger.warning(
                        "Prom.ua bulk sync chunk %d/%d: %d processed, %d item errors (e.g. %s)",
                        idx + 1, len(chunks), processed, len(item_errs),
                        list(item_errs.items())[:1])
            except Exception as exc:
                logger.error("Prom.ua bulk sync chunk %d/%d failed: %s",
                             idx + 1, len(chunks), exc)
                errors.append({"chunk": idx, "error": str(exc)})
        return {
            "total_products": len(listings),
            "chunks_sent": len(chunks),
            "processed": processed_total,
            "item_errors": item_errors_total,
            "errors": errors,
        }
    finally:
        conn.close()


__all__ = ["sync_changed_stock", "_get_changed_listings", "_CHUNK_SIZE"]
