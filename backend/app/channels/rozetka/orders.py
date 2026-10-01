"""Rozetka order import engine.

Fetches orders through the existing
:class:`~app.channels.rozetka.api.RozetkaApiClient` and stores them via the
shared, channel-neutral :mod:`app.channels.order_store` primitives, so a Rozetka
order is shaped exactly like a Prom or website one.

Endpoints used (official seller reference, group "Orders")
------------------------------------------------------------
* ``GET /orders/search``          1.3 Пошук по замовленням -- paged list of
  ``OrderModel`` rows.  VERIFIED LIVE 2026-09-30: these rows do **NOT**
  embed ``purchases`` (the payload carries ``items_photos`` only, and
  ``GET /orders/{id}`` returns the same order-level shape).  A
  ``/orders/{id}/purchases`` and a ``/purchases/search`` probe both return
  ``not_found``.  Lines are therefore imported only when the marketplace
  actually supplies them; an order with no ``purchases`` is stored with zero
  items and counted as ``orders_without_items`` rather than being dropped or
  back-filled with invented lines.  The normaliser therefore reads
  ``purchases`` defensively (it may still appear for other seller accounts /
  order types) instead of assuming it is there.
* ``GET /order-statuses/search``  2   Пошук статусів -- the documented status
  dictionary.  Note the order payload also carries ``status_group`` directly,
  and that per-order value is what this engine uses (it is authoritative and
  needs no extra request).

Status mapping
--------------
Rozetka's ``order.status`` is an INTEGER (documented range 1..51) whose meaning
is published only as the accompanying ``status_group``:

    1 - В обробці           (in progress)
    2 - Успішно завершені   (successfully completed)
    3 - Неуспішно завершені (unsuccessfully completed / cancelled)

The group -- not the raw id -- is what maps onto the internal enum, because the
id alone is meaningless without the dictionary:

    group 1 -> ``PROCESSING``  not a sale yet
    group 2 -> ``DELIVERED``   completed                 <- SALE
    group 3 -> ``CANCELLED``   not a sale

Nothing is invented: no mapping is derived from Rozetka's *display names*,
which are localised and would silently change meaning with the
``Content-Language`` header.  An order with no usable group is stored PENDING
and counted.

``paid_at`` / ``delivered_at`` are deliberately left NULL.  The documented
models expose ``payment_status`` (a name) and ``last_update_status`` (the time
of the LAST status change) but no payment or delivery instant, so any value
here would be a guess.

Returns / refunds: Rozetka's ``PurchaseModel.status`` documents
``2 - товар повернутий покупцем`` (item returned by the buyer), and
``order.refund_status`` / ``order.auto_refund`` exist.  This schema has no
per-line return or refund-amount column, so a returned line is stored as a
normal line.  Partial returns are therefore NOT represented.
"""

from __future__ import annotations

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
from app.channels.rozetka.api import RozetkaApiClient
from app.core.db_connect import managed_connection

logger = logging.getLogger("rozetka.orders")

CHANNEL_CODE = "rozetka"
#: Hard ceiling on pages, mirroring the Prom engine, so a mis-behaving API can
#: never spin the run forever.
MAX_PAGES = 200

#: Documented ``order.status_group`` -> internal ``orderstatus`` enum NAME.
ROZETKA_STATUS_GROUP_MAP: dict[int, str] = {
    1: "PROCESSING",  # В обробці
    2: "DELIVERED",   # Успішно завершені
    3: "CANCELLED",   # Неуспішно завершені
}


def map_rozetka_status(raw_status: Any, status_group: Any = None) -> tuple[str, bool]:
    """Map a Rozetka order to an internal status.

    ``status_group`` is authoritative.  The raw ``order.status`` id is NOT
    interpretable on its own, so a missing group yields ``PENDING``.

    Returns ``(status, recognised)``.
    """
    try:
        group = int(status_group)
    except (TypeError, ValueError):
        group = None
    if group is not None and group in ROZETKA_STATUS_GROUP_MAP:
        return ROZETKA_STATUS_GROUP_MAP[group], True
    return "PENDING", False


def _purchase_external_id(raw: dict) -> Optional[str]:
    """Rozetka's own item id for a purchasable line.

    ``PurchaseModel.item_id`` is the identifier Rozetka uses for the seller's
    item and is what ``channel_listings`` stores (as ``external_id``, with
    ``rz_item_id`` holding the newer marketplace-side form).  ``purchase.id`` is
    the order-LINE id and is deliberately not used as a product identifier.
    """
    for key in ("item_id", "rz_item_id"):
        value = raw.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _purchase_qty(raw: dict) -> int:
    """Purchased quantity, defaulting to 1 for a missing/zero/unparsable value."""
    try:
        qty = int(raw.get("quantity"))
    except (TypeError, ValueError):
        return 1
    return qty if qty > 0 else 1


def normalize_rozetka_order(cur, order: dict) -> tuple[NormalizedOrder, list[str]]:
    """Translate one Rozetka payload into the channel-neutral shape."""
    external_id = order.get("id")
    status, recognised = map_rozetka_status(
        order.get("status"), order.get("status_group")
    )
    unknown: list[str] = [] if recognised else [str(order.get("status_group") or "")]

    items: list[NormalizedItem] = []
    raw_purchases = order.get("purchases") or order.get("active_purchases") or []
    if isinstance(raw_purchases, list):
        rows = [r for r in raw_purchases if isinstance(r, dict)]
        external_ids = [e for e in (_purchase_external_id(r) for r in rows) if e]
        mapping = resolve_product_ids(cur, CHANNEL_CODE, external_ids)
        for raw in rows:
            ext = _purchase_external_id(raw)
            qty = _purchase_qty(raw)
            # `*_with_discount` is what the buyer actually paid, so it is the
            # historical sale price.  The undiscounted value is only a fallback.
            line_total = to_kopiyky(raw.get("cost_with_discount")) or to_kopiyky(
                raw.get("cost")
            )
            unit = to_kopiyky(raw.get("price_with_discount")) or to_kopiyky(
                raw.get("price")
            )
            if line_total is None and unit is not None:
                line_total = unit * qty
            if unit is None and line_total is not None:
                unit = line_total // qty if qty else line_total
            items.append(
                NormalizedItem(
                    external_product_id=ext,
                    product_id=mapping.get(ext) if ext else None,
                    name=str(raw.get("item_name") or ""),
                    qty=qty,
                    unit_price=unit or 0,
                    line_total=line_total or 0,
                    sku=None,
                    external_item_id=(
                        str(raw["id"]) if raw.get("id") is not None else None
                    ),
                )
            )

    # `order.created` is documented as "YYYY-MM-DD H:i:s".
    created = to_naive_datetime(order.get("created") or order.get("mk_created"))
    # `amount` is goods only; `cost` is the total INCLUDING delivery.
    goods = to_kopiyky(order.get("amount_with_discount")) or to_kopiyky(
        order.get("amount")
    )
    total_all = to_kopiyky(order.get("cost_with_discount")) or to_kopiyky(
        order.get("cost")
    )
    goods_value = goods if goods is not None else (total_all or 0)
    shipping = 0
    if total_all is not None and goods is not None:
        shipping = max(0, total_all - goods)

    title = order.get("user_title") or order.get("recipient_title") or {}
    buyer_name = ""
    if isinstance(title, dict):
        buyer_name = str(title.get("full_name") or "").strip() or " ".join(
            str(title.get(k) or "").strip()
            for k in ("first_name", "second_name", "last_name")
            if str(title.get(k) or "").strip()
        )

    normalized = NormalizedOrder(
        channel_code=CHANNEL_CODE,
        external_order_id=str(external_id),
        number=f"RZ-{external_id}",
        status=status,
        total_amount=total_all if total_all is not None else goods_value,
        subtotal_amount=sum(i.line_total for i in items) or goods_value,
        shipping_amount=shipping,
        buyer_name=buyer_name[:255],
        # Rozetka order rows expose the buyer's PHONE, not an email; the column
        # is NOT NULL, so an empty string keeps the row insertable and makes it
        # obvious the address came from the marketplace, not from the site.
        email="",
        phone=str(order.get("user_phone") or order.get("recipient_phone") or "")[:50],
        created_at=created,
        paid_at=None,
        delivered_at=None,
        payment_method=(order.get("payment_type_name") or None),
        payment_status=(order.get("payment_status") or None),
        delivery_address=(order.get("ttn") or None),
        notes=f"Synced from Rozetka order #{external_id}",
        items=items,
    )
    return normalized, unknown


def fetch_all_orders(
    client: RozetkaApiClient,
    created_from: str | None = None,
    created_to: str | None = None,
    max_pages: int = MAX_PAGES,
) -> list[dict]:
    """Page through ``GET /orders/search`` using the documented ``_meta`` block.

    The endpoint reports ``pageCount``; this loop honours it and additionally
    stops on a short or empty page, on a page that repeats ids (which also
    protects against an API that ignores ``page``), and at ``max_pages``.

    Nothing is ever deleted: an order missing from a later window simply is not
    in the returned list, and the previously stored row stays untouched.
    """
    collected: list[dict] = []
    seen: set[str] = set()
    page = 1
    page_count: Optional[int] = None

    for _ in range(max(1, max_pages)):
        rows, meta = client.search_orders(
            page=page, created_from=created_from, created_to=created_to
        )
        if not rows:
            break
        new_rows = 0
        for order in rows:
            key = str(order.get("id") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            collected.append(order)
            new_rows += 1

        if page_count is None:
            try:
                page_count = int(meta.get("pageCount") or 0) or None
            except (TypeError, ValueError):
                page_count = None
        # A page that yields no new id means the API is repeating itself (or
        # ignoring `page`); stop instead of hammering it to the page ceiling.
        if new_rows == 0:
            break
        if page_count is not None and page >= page_count:
            break
        if len(rows) < _per_page(meta):
            break
        page += 1
    else:
        logger.warning("Rozetka order pagination hit the %d-page ceiling", max_pages)

    return collected


def _per_page(meta: dict) -> int:
    try:
        value = int(meta.get("perPage") or 0)
    except (TypeError, ValueError):
        return 0
    # A short page with a sane page size means "last page".
    return value if value > 0 else 10 ** 9


def _save_one_order(cur, payload: dict) -> dict:
    """Persist ONE Rozetka order + lines inside the caller's transaction."""
    order, unknown_statuses = normalize_rozetka_order(cur, payload)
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
    """Persist a batch of Rozetka orders, one transaction per order.

    Per-order transactions are deliberate: a single malformed payload must not
    roll back or block the orders that follow.  Each order and its lines commit
    atomically, so an order is never left half-written.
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
        conn.autocommit = False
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
                stats["errors"].append(f"Rozetka order {external_id}: {exc}")
                logger.exception("Failed to sync Rozetka order %s", external_id)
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


def import_orders(
    created_from: str | None = None,
    created_to: str | None = None,
    client: Optional[RozetkaApiClient] = None,
) -> dict:
    """Fetch every page of Rozetka orders and persist them idempotently.

    The blocking Rozetka HTTP client and psycopg2 writes are both synchronous,
    so the whole call is meant to be dispatched through
    ``run_in_executor`` (see :mod:`app.channels.orders_run`) rather than run on
    an event loop.
    """
    api = client or RozetkaApiClient()
    try:
        payloads = fetch_all_orders(
            api, created_from=created_from, created_to=created_to
        )
        return save_orders(payloads)
    finally:
        if client is None:
            api.close()


__all__ = [
    "CHANNEL_CODE",
    "MAX_PAGES",
    "ROZETKA_STATUS_GROUP_MAP",
    "map_rozetka_status",
    "normalize_rozetka_order",
    "fetch_all_orders",
    "save_orders",
    "import_orders",
]
