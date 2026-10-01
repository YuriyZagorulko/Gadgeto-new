"""Channel-neutral persistence + status semantics for marketplace orders.

Every marketplace sync (Prom.ua, Rozetka) funnels through this module, so all
channels share ONE definition of "write an order idempotently" and ONE
definition of "does this status mean revenue".  Channel-specific modules only
translate their wire format into :class:`NormalizedOrder` / :class:`NormalizedItem`.

Money is stored in **kopiyky** (integer), matching ``products.price``,
``orders.total_amount`` and ``order_items.price``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable, Optional

from app.models.order import (
    NON_SALE_STATUSES,
    SALE_STATUSES,
    OrderChannel,
    OrderStatus,
)

logger = logging.getLogger("channels.order_store")

_CENT = Decimal("0.01")


def to_kopiyky(value: Any) -> Optional[int]:
    """Parse a marketplace money value into kopiyky.

    Returns ``None`` for missing/unparsable input -- never 0, which would
    silently create a free order.  Tolerates "1 234,50"-style noise because the
    marketplaces are inconsistent about separators, and rounds HALF UP on the
    decimal string so a float that cannot represent 0.10 never loses a cent.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value * 100
    text = str(value).strip()
    if not text:
        return None
    text = text.replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
    if "," in text and "." in text:
        # The right-most separator is the decimal one.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return int(Decimal(text).quantize(_CENT, rounding=ROUND_HALF_UP) * 100)
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


def to_naive_datetime(value: Any) -> Optional[datetime]:
    """Parse a marketplace timestamp into a naive UTC datetime.

    Handles ISO-8601 with ``Z``/offset (``2024-01-15T13:45:00+02:00``), a space
    separator, and bare ``YYYY-MM-DD HH:MM:SS`` strings -- the exact shapes
    Rozetka (``order.created`` is documented as "YYYY-MM-DD H:i:s") and Prom
    use.  Aware values are converted to UTC; naive values are assumed already
    UTC.

    Every ``timestamp without time zone`` column in this schema is written with
    ``NOW()``, which PostgreSQL renders in the session TimeZone, so UTC is the
    common wall clock a synced order shares with a website order.

    Returns ``None`` when the value cannot be parsed, so the caller can fall
    back to "now" and FLAG the row instead of storing a wrong date silently.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        dt = value
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "T" not in text and " " in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ── status semantics ─────────────────────────────────────────────────────────

#: Every value the ``orderstatus`` PostgreSQL enum accepts.  Used to fail fast on
#: a bad mapping instead of letting the database raise mid-transaction.
VALID_ORDER_STATUSES: frozenset[str] = frozenset(s.name for s in OrderStatus)


def is_sale_status(status: Optional[str]) -> bool:
    """True when ``status`` counts as a completed, countable sale."""
    return (status or "").upper() in SALE_STATUSES


def is_non_sale_status(status: Optional[str]) -> bool:
    """True when ``status`` positively cancels or reverses a sale."""
    return (status or "").upper() in NON_SALE_STATUSES


def validate_status(status: str) -> str:
    upper = (status or "").upper()
    if upper not in VALID_ORDER_STATUSES:
        raise ValueError(f"Unknown internal order status: {status!r}")
    return upper


# ── normalized shapes ────────────────────────────────────────────────────────


@dataclass
class NormalizedItem:
    """One marketplace order line, already in local units.

    ``unit_price`` / ``line_total`` are HISTORICAL values taken from the
    marketplace payload (discount-inclusive where the marketplace reports one).
    They are the only legitimate revenue basis -- ``products.price`` is the
    *current* catalog price and must never be substituted.
    """

    external_product_id: Optional[str]
    product_id: Optional[int]
    name: str
    qty: int
    unit_price: int
    line_total: int
    sku: Optional[str] = None
    external_item_id: Optional[str] = None


@dataclass
class NormalizedOrder:
    """A marketplace order, already normalised to local units."""

    channel_code: str
    external_order_id: str
    number: str
    status: str
    total_amount: int
    subtotal_amount: int
    shipping_amount: int
    buyer_name: str
    email: str
    phone: str
    created_at: Optional[datetime] = None
    paid_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    payment_method: Optional[str] = None
    payment_status: Optional[str] = None
    delivery_address: Optional[str] = None
    notes: Optional[str] = None
    items: list[NormalizedItem] = field(default_factory=list)


# ── persistence ──────────────────────────────────────────────────────────────

_UPSERT_SQL = """
INSERT INTO orders
    (number, channel_code, external_order_id, status, total_amount,
     subtotal_amount, shipping_amount, buyer_name, email, phone,
     created_at, paid_at, delivered_at, payment_method, payment_status,
     delivery_address, notes, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
        COALESCE(%s, NOW()), %s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (channel_code, external_order_id) WHERE external_order_id IS NOT NULL
DO UPDATE SET
    number           = EXCLUDED.number,
    status           = EXCLUDED.status,
    total_amount     = EXCLUDED.total_amount,
    subtotal_amount  = EXCLUDED.subtotal_amount,
    shipping_amount  = EXCLUDED.shipping_amount,
    buyer_name       = EXCLUDED.buyer_name,
    email            = EXCLUDED.email,
    phone            = EXCLUDED.phone,
    created_at       = EXCLUDED.created_at,
    paid_at          = EXCLUDED.paid_at,
    delivered_at     = EXCLUDED.delivered_at,
    payment_method   = EXCLUDED.payment_method,
    payment_status   = EXCLUDED.payment_status,
    delivery_address = EXCLUDED.delivery_address,
    notes            = EXCLUDED.notes,
    updated_at       = NOW()
RETURNING id, (xmax = 0) AS inserted
"""


def upsert_order(cur, order: NormalizedOrder) -> tuple[int, bool]:
    """Insert or update one marketplace order.  Returns ``(order_id, created)``.

    Idempotency is enforced by the DATABASE: the conflict target is the partial
    unique index ``uq_orders_channel_external``.  A website order can never be
    hit, because it has ``external_order_id IS NULL`` and the index excludes
    NULLs -- so this can never overwrite a website order.

    ``created_at`` comes from the marketplace; when the payload carried no
    usable date the column falls back to ``NOW()`` so the row is never NULL.
    ``paid_at``/``delivered_at`` are written verbatim -- ``None`` stays ``None``,
    because "the API did not say" must not become "it did not happen".
    """
    status = validate_status(order.status)
    cur.execute(
        _UPSERT_SQL,
        (
            order.number,
            order.channel_code,
            str(order.external_order_id),
            status,
            order.total_amount,
            order.subtotal_amount,
            order.shipping_amount,
            order.buyer_name,
            order.email,
            order.phone,
            order.created_at,
            order.paid_at,
            order.delivered_at,
            order.payment_method,
            order.payment_status,
            order.delivery_address,
            order.notes,
        ),
    )
    row = cur.fetchone()
    return int(row["id"]), bool(row["inserted"])


def reconcile_order_items(cur, order_id: int, items: Iterable[NormalizedItem]) -> dict:
    """Replace an order's lines with the marketplace's current truth.

    Reconciliation (delete + re-insert) rather than a keyed update is
    deliberate: the marketplace payload is authoritative for its own order, and
    lines can be removed or re-priced there, which a keyed update would leave
    stale forever.

    An EMPTY item list is a no-op: a payload that merely omits its products is
    not evidence that the order lost all of its lines, and wiping them would
    destroy revenue history.  The caller is told, so it can count the skip.
    """
    item_list = list(items)
    if not item_list:
        return {"inserted": 0, "unmapped": 0, "items_preserved": True}

    cur.execute("DELETE FROM order_items WHERE order_id = %s", (order_id,))
    inserted = 0
    unmapped = 0
    for item in item_list:
        if item.product_id is None:
            # Never guess a product. Keep the line and the marketplace id so it
            # stays auditable and can be re-mapped later without re-syncing.
            unmapped += 1
        # order_items.qty/price/total are NOT NULL. A marketplace line can
        # legitimately arrive without a price (a fully discounted line reports
        # 0, a malformed one reports nothing at all), and that must degrade to
        # 0 rather than abort the whole order with a TypeError.
        qty = item.qty if item.qty and item.qty > 0 else 1
        unit_price = item.unit_price or 0
        line_total = item.line_total or 0
        if line_total == 0 and unit_price:
            line_total = unit_price * qty
        cur.execute(
            """INSERT INTO order_items
                 (order_id, product_id, product_name, product_sku,
                  qty, price, total, external_product_id, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())""",
            (
                order_id,
                item.product_id,
                (item.name or "")[:500],
                (str(item.sku)[:255] if item.sku else None),
                int(qty),
                int(unit_price),
                int(line_total),
                (str(item.external_product_id)[:255] if item.external_product_id else None),
            ),
        )
        inserted += 1
    return {"inserted": inserted, "unmapped": unmapped, "items_preserved": False}



def resolve_product_ids(cur, channel_code: str, external_ids: Iterable[str]) -> dict[str, int]:
    """Map marketplace product/listing ids to internal ``products.id``.

    The primary path is the canonical ``channel_listings`` mapping -- the same
    infrastructure the export pipeline writes and reads, so "what did we publish
    under which id" has exactly one answer.

    ``channel_listings`` is only populated for PUSH channels (Rozetka).  Prom.ua
    is a FEED channel that publishes ``<offer id=str(products.id)>``
    (``app/channels/prom/feed.py``) and Prom stores that as the product's
    ``external_id`` (``app/channels/prom/sync.py``).  Under that documented
    contract the external id IS the internal id, so a plain integer is resolved
    directly -- but only AFTER the listings table has been consulted, so a real
    listing always wins if one ever exists.

    Anything unresolvable is simply absent from the result.  Callers must treat a
    missing key as "unmapped", never as licence to substitute another product.
    """
    ids = [str(e).strip() for e in external_ids if e is not None and str(e).strip()]
    if not ids:
        return {}
    result: dict[str, int] = {}

    cur.execute(
        """SELECT external_id, product_id FROM channel_listings
           WHERE channel_id = (SELECT id FROM channels WHERE code = %s)
             AND external_id = ANY(%s) AND product_id IS NOT NULL""",
        (channel_code, ids),
    )
    for row in cur.fetchall():
        result[str(row["external_id"])] = int(row["product_id"])

    numeric: list[tuple[str, int]] = []
    for ext in ids:
        if ext in result:
            continue
        try:
            numeric.append((ext, int(ext)))
        except (TypeError, ValueError):
            continue
    if numeric:
        # NOTE: the list MUST be wrapped in a tuple. Passing a bare list as
        # `vars` makes psycopg2 unpack it into separate parameters, so `ANY(%s)`
        # receives a scalar and PostgreSQL raises
        # "op ANY/ALL (array) requires array on right side".
        cur.execute(
            "SELECT id FROM products WHERE id = ANY(%s)",
            ([n for _, n in numeric],),
        )
        found = {int(r["id"]) for r in cur.fetchall()}
        for ext, pid in numeric:
            if pid in found:
                result[ext] = pid

    for ext in ids:
        if ext not in result:
            logger.warning(
                "Unmapped %s order item: external product id %r resolved to no "
                "internal product; the line is stored unmapped.",
                channel_code, ext,
            )
    return result


__all__ = [
    "NormalizedItem",
    "NormalizedOrder",
    "OrderChannel",
    "SALE_STATUSES",
    "NON_SALE_STATUSES",
    "VALID_ORDER_STATUSES",
    "is_sale_status",
    "is_non_sale_status",
    "validate_status",
    "to_kopiyky",
    "to_naive_datetime",
    "upsert_order",
    "reconcile_order_items",
    "resolve_product_ids",
]

