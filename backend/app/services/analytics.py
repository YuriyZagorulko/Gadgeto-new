"""Read-only sales-analytics query builder.

Single source of truth for WHAT COUNTS AS A SALE and HOW it is filtered, shared
by every analytics endpoint.  Endpoints only supply dimensions and grouping;
the filter itself is built here so ``summary``, ``channels`` and ``products``
can never drift apart and report inconsistent revenue.

Sale semantics
--------------
``SALE_STATUSES`` is imported from :mod:`app.models.order` and is NOT redefined
here.  Only orders in those statuses are completed sales; ``PENDING``,
``PROCESSING``, ``CANCELLED`` and ``REFUNDED`` contribute nothing.

Revenue source
--------------
Revenue is ``SUM(order_items.total)`` -- the historical line total captured at
sale time.  ``products.price`` is the CURRENT catalogue price and must never be
substituted: a supplier import changes it retroactively and would silently
rewrite past revenue.  ``orders.shipping_amount`` is deliberately excluded --
it is not product revenue.

``order_items.total`` semantics are preserved exactly as the sync layer wrote
them: for the storefront it is ``qty * cart_items.price_at_addition``; for
Rozetka it is the marketplace ``cost_with_discount``; for Prom it is the line
``total_price``.  No VAT, fee or commission adjustment is invented here.

Known data-quality caveat
-------------------------
``orders.created_at`` is ``timestamp without time zone``.  Website orders are
stamped with ``NOW()``, which PostgreSQL renders in the session TimeZone
(``Europe/Kyiv``), while marketplace orders are normalised to UTC by
``app.channels.order_store.to_naive_datetime``.  The two therefore sit up to
3 hours (2 with DST) apart, so a marketplace order near midnight can be
bucketed into a neighbouring day.  This is reported, not silently patched:
normalising existing data would mean rewriting recorded order timestamps.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Optional

from app.models.order import NON_SALE_STATUSES, SALE_STATUSES

#: The three order sources, in the order the dashboard renders them.
CHANNELS: tuple[str, ...] = ("website", "prom", "rozetka")

#: Date bucket sizes accepted by the sales-over-time endpoint.
TIME_GROUPINGS: dict[str, str] = {
    "day": "day",
    "week": "week",
    "month": "month",
}

#: Cap on generated gap-filling buckets. Beyond this a chart would return
#: thousands of empty points, so only real buckets are returned instead.
MAX_GAP_BUCKETS = 1500


def sale_statuses() -> tuple[str, ...]:
    """The canonical completed-sale statuses (re-exported for endpoint use)."""
    return SALE_STATUSES


def non_sale_statuses() -> tuple[str, ...]:
    """Statuses that positively cancel or reverse a sale."""


# ── date range ───────────────────────────────────────────────────────────────


def parse_range(
    date_from: Optional[date | datetime],
    date_to: Optional[date | datetime],
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Normalise ``from``/``to`` into a closed datetime interval.

    ``from`` is INCLUSIVE.  ``to`` is also inclusive: a bare date means "through
    the end of that day", a full datetime is an exact instant.  This is the
    least surprising behaviour for an admin date picker and is applied
    identically by every endpoint, so one window always yields one answer.

    Naive values are compared as-is against ``orders.created_at`` (itself naive);
    no server-local conversion is applied anywhere.
    """
    start = _as_datetime(date_from)
    end = _as_datetime(date_to)
    if isinstance(date_to, date) and not isinstance(date_to, datetime):
        end = datetime.combine(date_to, time.max)
    if start and end and start > end:
        raise ValueError("Початкова дата пізніша за кінцеву")
    return start, end


def _as_datetime(value: Optional[date | datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    return datetime.combine(value, time.min)


def range_clause(
    start: Optional[datetime], end: Optional[datetime], column: str = "o.created_at"
) -> tuple[list[str], list[Any]]:
    """Build the ``created_at`` window fragments. Both bounds are inclusive.

    Returns bare clauses (no ``AND`` prefix) so the caller can join them with
    :func:`sale_filter` without producing a doubled ``AND``.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if start is not None:
        clauses.append(f"{column} >= %s")
        params.append(start)
    if end is not None:
        clauses.append(f"{column} <= %s")
        params.append(end)
    return clauses, params


# ── the sale filter ──────────────────────────────────────────────────────────


def sale_filter(
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    channel: Optional[str] = None,
) -> tuple[str, list[Any]]:
    """Return the WHERE fragment and params for "completed sales in range".

    With no ``from``/``to`` the filter spans the FULL available history -- the
    project has no default analytics window and inventing a 7/30/90-day default
    would silently hide older sales.

    ``order_items`` is joined by the caller; this function never aggregates.
    """
    where = ["o.status IN ({})".format(", ".join(["%s"] * len(SALE_STATUSES)))]
    params: list[Any] = list(SALE_STATUSES)

    window_clauses, window_params = range_clause(start, end)
    where.extend(window_clauses)
    params.extend(window_params)

    if channel:
        where.append("o.channel_code = %s")
        params.append(channel)

    return " AND ".join(where), params


# ── gap filling ─────────────────────────────────────────────────────────────


def gap_bucket_count(start: datetime, end: datetime, grouping: str) -> int:
    """How many buckets a closed span covers for this grouping."""
    if grouping == "day":
        return (end.date() - start.date()).days + 1
    if grouping == "week":
        return (end.date() - start.date()).days // 7 + 2
    if grouping == "month":
        return (end.year - start.year) * 12 + (end.month - start.month) + 2
    return 0


def can_fill_gaps(start: Optional[datetime], end: Optional[datetime],
                  grouping: str) -> bool:
    """Whether a zero-filled axis is safe to generate.

    Both bounds must be known (an unbounded range has no axis to fill) and the
    span must stay inside :data:`MAX_GAP_BUCKETS`, otherwise a chart would
    receive thousands of empty points.
    """
    if start is None or end is None or start > end:
        return False
    if grouping not in TIME_GROUPINGS:
        return False
    count = gap_bucket_count(start, end, grouping)
    return 0 < count <= MAX_GAP_BUCKETS


__all__ = [
    "CHANNELS",
    "TIME_GROUPINGS",
    "MAX_GAP_BUCKETS",
    "sale_statuses",
    "non_sale_statuses",
    "parse_range",
    "range_clause",
    "sale_filter",
    "gap_bucket_count",
    "can_fill_gaps",
]
