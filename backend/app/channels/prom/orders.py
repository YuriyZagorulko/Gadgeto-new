"""Prom.ua order import engine.

Fetches orders from Prom.ua via ``GET /orders/list`` and stores them through the
shared, channel-neutral :mod:`app.channels.order_store` primitives, so a Prom
order is indistinguishable in shape from a Rozetka or website one.

This module owns the Prom wire format, the Prom status mapping (below),
pagination over ``last_id`` and per-order transaction boundaries.

Status mapping
--------------
``orders.status`` is the PostgreSQL enum ``orderstatus`` and stores UPPERCASE
names.  The previous version of this file wrote Prom's lowercase strings
straight into that column, which raised ``invalid input value for enum
orderstatus: "pending"`` and made the import unable to persist a single order.

The table below is the COMPLETE set of Prom statuses this project has ever had
evidence for -- it is the mapping that shipped in the original implementation.
It is deliberately NOT extended with statuses nobody has verified: an
unrecognised value falls back to ``PENDING`` and is COUNTED in
``unknown_statuses`` and logged, so a future Prom status surfaces as a number in
the sync run instead of silently becoming a "sale" or silently vanishing.

    ``pending``    -> ``PENDING``     not confirmed yet
    ``received``   -> ``PROCESSING``  seller has the order, not yet paid
    ``paid``       -> ``PAID``        money received            <- SALE
    ``delivered``  -> ``DELIVERED``   delivered to the buyer    <- SALE
    ``cancelled``  -> ``CANCELLED``   not a sale
    ``canceled``   -> ``CANCELLED``   US spelling variant
    ``draft``      -> ``PENDING``     not submitted to Prom yet

Documented limitation, deliberately not guessed away: Prom also exposes
``returned`` / ``rejected`` / ``lost``.  Their official reference was not
reachable during implementation, so they are NOT mapped here rather than being
given an invented meaning; they currently land in ``unknown_statuses``.

Returns / refunds: the order-list endpoint used here exposes no per-line return
quantities and no refund amounts, and this schema has nowhere to store them.
This sync therefore does NOT claim partial-return support: a cancelled order is
``CANCELLED``, while a returned-but-not-cancelled order is indistinguishable
from a delivered one at this level of detail.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app.channels.order_store import (
    NormalizedItem,
    NormalizedOrder,
    reconcile_order_items,
    resolve_product_ids,
    to_kopiyky,
    to_naive_datetime,
    upsert_order,
)
from app.channels.prom.client import PromApiClient, PromApiError
from app.core.db_connect import managed_connection

logger = logging.getLogger("prom.orders")

CHANNEL_CODE = "prom"
#: Hard ceiling so a mis-behaving cursor can never spin forever.
MAX_PAGES = 200

#: Prom ``status`` -> internal ``orderstatus`` enum NAME.
PROM_STATUS_MAP: dict[str, str] = {
    "pending": "PENDING",
    "received": "PROCESSING",
    "paid": "PAID",
    "delivered": "DELIVERED",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
    "draft": "PENDING",
}


def map_prom_status(raw: Optional[str]) -> tuple[str, bool]:
    """Map a Prom status to an internal enum name.

    Returns ``(status, recognised)``.  An unrecognised or missing status maps to
    ``PENDING`` with ``recognised=False`` so the caller can count it.  It is
    never mapped to a sale status on a guess.
    """
    key = (raw or "").strip().lower()
    status = PROM_STATUS_MAP.get(key)
    if status is not None:
        return status, True
    return "PENDING", False


def _buyer_name(order: dict) -> str:
    parts = [
        (order.get("client_first_name") or "").strip(),
        (order.get("client_second_name") or "").strip(),
        (order.get("client_last_name") or "").strip(),
    ]
    return " ".join(p for p in parts if p)[:255]


def _item_external_id(raw: dict) -> Optional[str]:
    """The seller's own product id as Prom echoes it back on an order line.

    Prom names it ``product_id`` on order lines; ``id`` there is Prom's own
    order-line id, so ``id`` is NOT a product identifier and is never used as
    one -- doing so would map orders onto the wrong products.
    """
    for key in ("product_id", "external_id"):
        value = raw.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _item_qty(raw: dict) -> int:
    for key in ("quantity", "qty"):
        try:
            qty = int(raw.get(key))
        except (TypeError, ValueError):
            continue
        if qty > 0:
            return qty
    return 1



def normalize_prom_order(cur, order: dict) -> tuple[NormalizedOrder, list[str]]:
    """Translate one Prom payload into the channel-neutral shape.

    Returns ``(normalized, unknown_statuses)``.  Product resolution needs a
    cursor because it goes through the canonical mapping infrastructure.
    """
    external_id = order.get("id")
    status, recognised = map_prom_status(order.get("status"))
    unknown: list[str] = [] if recognised else [str(order.get("status") or "")]

    # `price` is the goods total; delivery is reported separately as
    # `delivery_price` and is NOT part of goods revenue.
    total = to_kopiyky(order.get("total_price") or order.get("price")) or 0
    shipping = to_kopiyky(order.get("delivery_price")) or 0

    items: list[NormalizedItem] = []
    raw_items = order.get("products") or []
    if isinstance(raw_items, list):
        rows = [r for r in raw_items if isinstance(r, dict)]
        external_ids = [e for e in (_item_external_id(r) for r in rows) if e]
        mapping = resolve_product_ids(cur, CHANNEL_CODE, external_ids)
        for raw in rows:
            ext = _item_external_id(raw)
            qty = _item_qty(raw)
            # A marketplace-reported line total is preferred because it already
            # accounts for any line-level discount; the unit price is the
            # HISTORICAL price of ONE unit at sale time.
            line_total = to_kopiyky(raw.get("total_price"))
            unit = to_kopiyky(raw.get("price"))
            if line_total is None and unit is not None:
                line_total = unit * qty
            if unit is None and line_total is not None:
                unit = line_total // qty if qty else line_total
            items.append(
                NormalizedItem(
                    external_product_id=ext,
                    product_id=mapping.get(ext) if ext else None,
                    name=str(raw.get("name") or ""),
                    qty=qty,
                    unit_price=unit or 0,
                    line_total=line_total or 0,
                    sku=raw.get("sku") or None,
                    external_item_id=(
                        str(raw["id"]) if raw.get("id") is not None else None
                    ),
                )
            )

    created = to_naive_datetime(
        order.get("date_created") or order.get("date_created_gmt")
    )

    normalized = NormalizedOrder(
        channel_code=CHANNEL_CODE,
        external_order_id=str(external_id),
        number=f"PROM-{external_id}",
        status=status,
        total_amount=total,
        subtotal_amount=sum(i.line_total for i in items) or total,
        shipping_amount=shipping,
        buyer_name=_buyer_name(order),
        email=(order.get("email") or "").strip()[:255],
        phone=(order.get("phone") or "").strip()[:50],
        created_at=created,
        # Prom's order list carries no payment or delivery instant, so paid_at
        # and delivered_at stay None rather than being inferred from a status.
        paid_at=None,
        delivered_at=None,
        payment_method=(order.get("payment_method") or None),
        payment_status=(order.get("payment_status") or order.get("status") or None),
        delivery_address=(order.get("delivery_address") or None),
        notes=f"Synced from Prom.ua order #{external_id}",
        items=items,
    )
    return normalized, unknown


async def fetch_all_orders(
    client: PromApiClient,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 100,
    max_pages: int = MAX_PAGES,
) -> list[dict]:
    """Page through ``GET /orders/list`` until it stops returning rows.

    Prom's list endpoint takes a ``last_id`` cursor and caps ``limit`` at 100.
    The loop stops on the FIRST of: an empty page, a page shorter than
    ``limit``, a page that yields no new id (which also protects against a
    server that ignores the cursor), or ``max_pages``.

    Every page is a separate API call, so this is genuinely async I/O -- which
    is why it belongs here and not in a worker thread.
    """
    collected: list[dict] = []
    seen: set[str] = set()
    last_id: Optional[int] = None

    for _ in range(max(1, max_pages)):
        response = await client.get_orders_list(
            status=status, limit=limit, last_id=last_id,
            date_from=date_from, date_to=date_to,
        )
        page = response.get("orders") or []
        if not page:
            break

        new_rows = 0
        for order in page:
            if not isinstance(order, dict):
                continue
            key = str(order.get("id") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            collected.append(order)
            new_rows += 1

        if new_rows == 0 or len(page) < limit:
            break
        try:
            last_id = int(page[-1].get("id"))
        except (TypeError, ValueError):
            break
    else:
        logger.warning("Prom.ua order pagination hit the %d-page ceiling", max_pages)

    return collected


def _save_one_order(cur, payload: dict) -> dict:
    """Persist ONE Prom order and its lines inside the caller's transaction.

    Must be called with autocommit OFF.  Returns a stats dict; on any exception
    the caller rolls back, so an order is never left half-written.
    """
    order, unknown_statuses = normalize_prom_order(cur, payload)
    order_id, created = upsert_order(cur, order)
    item_stats = reconcile_order_items(cur, order_id, order.items)
    return {
        "created": created,
        "items": item_stats["inserted"],
        "unmapped_items": item_stats["unmapped"],
        "items_preserved": item_stats["items_preserved"],
        "status": order.status,
        "missing_date": order.created_at is None,
        "unknown_statuses": unknown_statuses,
    }


def save_orders(payloads: list[dict]) -> dict:
    """Persist a batch of Prom orders, one transaction per order.

    Per-order transactions are deliberate: a single malformed payload must not
    roll back, or block, the orders that follow it.  Each order and its items
    commit atomically, so a failure can never leave an order without its lines.

    Returns aggregate counters plus a bounded list of per-order errors.
    """
    stats = {
        "fetched": len(payloads),
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "items": 0,
        "unmapped_items": 0,
        "orders_without_items": 0,
        "missing_dates": 0,
        "unknown_statuses": [],
        "errors": [],
    }
    if not payloads:
        return stats

    with managed_connection() as (conn, cur):
        conn.autocommit = False  # explicit per-order transaction boundary
        for payload in payloads:
            external_id = payload.get("id")
            if external_id in (None, ""):
                stats["skipped"] += 1
                stats["errors"].append("order without an id was skipped")
                continue
            try:
                result = _save_one_order(cur, payload)
                conn.commit()
            except Exception as exc:  # noqa: BLE001 - one bad order must not stop the rest
                conn.rollback()
                stats["errors"].append(f"Prom order {external_id}: {exc}")
                logger.exception("Failed to sync Prom.ua order %s", external_id)
                continue
            if result["created"]:
                stats["created"] += 1
            else:
                stats["updated"] += 1
            stats["items"] += result["items"]
            stats["unmapped_items"] += result["unmapped_items"]
            if result["items_preserved"]:
                stats["orders_without_items"] += 1
            if result["missing_date"]:
                stats["missing_dates"] += 1
            for value in result["unknown_statuses"]:
                stats["unknown_statuses"].append(str(value))
    return stats


async def import_orders(
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 100,
    token: str = "",
) -> dict:
    """Fetch every page of Prom.ua orders and persist them idempotently.

    Args:
        status: Optional Prom status filter (pending, received, ...).
        date_from / date_to: Optional Prom date window (``YYYY-MM-DD``).
        limit: Page size (Prom caps this at 100).
        token: ``PROM_TOKEN`` override; the config default is used when empty.

    Returns the aggregate stats from :func:`save_orders`.  Re-running this is
    safe: an order already stored is updated in place, never duplicated.
    """
    client = PromApiClient(token=token or None)
    payloads = await fetch_all_orders(
        client, status=status, date_from=date_from, date_to=date_to, limit=limit
    )
    # Blocking psycopg2 work is pushed off the event loop on purpose.
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, save_orders, payloads)


__all__ = [
    "CHANNEL_CODE",
    "MAX_PAGES",
    "PROM_STATUS_MAP",
    "map_prom_status",
    "normalize_prom_order",
    "fetch_all_orders",
    "save_orders",
    "import_orders",
]
