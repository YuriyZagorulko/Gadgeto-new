"""Read-only sales analytics API for the admin dashboard.

Mounted under ``/api/v1/admin/analytics`` because that is the project's existing
admin router (see ``app/api/admin/__init__.py``, which is included with prefix
``/api/v1`` and the router itself declares ``prefix="/admin"``).  The admin
Next.js app rewrites ``/api/* -> /api/v1/admin/*``, so any other mount point
would be unreachable from the dashboard.

Endpoints
---------
* ``GET /analytics/summary``               headline cards + per-channel breakdown
* ``GET /analytics/sales-over-time``       chart buckets (day/week/month)
* ``GET /analytics/channels``              per-channel sales + revenue share
* ``GET /analytics/products/top-by-units``  best sellers by quantity
* ``GET /analytics/products/top-by-revenue`` best sellers by money
* ``GET /analytics/products``              full sortable/paginated product table
* ``GET /analytics/acquisition``           website-only traffic sources

Shared semantics (see :mod:`app.services.analytics` for the full rationale):

* **Sale** -- an order whose status is in ``SALE_STATUSES``
  (``PAID``/``SHIPPED``/``DELIVERED``).  ``PENDING``, ``PROCESSING``,
  ``CANCELLED`` and ``REFUNDED`` never count.
* **Revenue** -- ``SUM(order_items.total)``, the historical line total.  Never
  ``products.price`` (current catalogue price) and never shipping.
* **Date window** -- ``from`` and ``to`` are both INCLUSIVE; ``to`` as a bare
  date covers that whole day.  Omitted bounds mean the FULL available history.
* **Money** -- integer kopiyky, exactly like every other amount in the schema.

Limitations reported, not papered over:

* **Refunds/returns are not modelled.**  ``REFUNDED`` exists in the enum but
  nothing writes it, and there is no per-line return or refund-amount column, so
  every figure here is GROSS.  Net revenue is not derivable from this schema.
* **Prom ``paid_at``/``delivered_at`` and Rozetka's are always NULL** (neither
  API exposes those instants), so time-series are bucketed by
  ``orders.created_at`` -- the order's own creation time.
* **Marketplace sales are ZERO until a sync actually runs.**  The endpoints are
  complete; the data arrives only when ``ORDERS`` sync is executed.
* **Marketplace orders are never attributed to a traffic source.**  See
  ``/analytics/acquisition``.

This module performs NO writes and triggers NO synchronisation.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor
from app.services.analytics import (
    CHANNELS,
    MAX_GAP_BUCKETS,
    TIME_GROUPINGS,
    can_fill_gaps,
    gap_bucket_count,
    parse_range,
    sale_filter,
    sale_statuses,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: Bounded so a crafted limit cannot pull the whole table.
MAX_TOP_LIMIT = 100
MAX_PAGE_SIZE = 200

#: Whitelisted sort keys -> SQL expressions. Identifiers only, never user input.
#: Mirrors the convention in ``app/api/admin/products.py``.
PRODUCT_SORT_COLUMNS: dict[str, str] = {
    "name": "product_name",
    "orders": "orders",
    "units": "units",
    "revenue": "revenue",
    "website_orders": "website_orders",
    "website_units": "website_units",
    "website_revenue": "website_revenue",
    "prom_orders": "prom_orders",
    "prom_units": "prom_units",
    "prom_revenue": "prom_revenue",
    "rozetka_orders": "rozetka_orders",
    "rozetka_units": "rozetka_units",
    "rozetka_revenue": "rozetka_revenue",
}

#: Per-channel aggregate columns, generated from CHANNELS so a new source only
#: has to be added in one place.
_CHANNEL_AGG_COLUMNS: tuple[str, ...] = tuple(
    f"{c}_{metric}" for c in CHANNELS for metric in ("orders", "units", "revenue")
)


def _validated_channel(channel: Optional[str]) -> Optional[str]:
    if channel is None or channel == "":
        return None
    value = channel.strip().lower()
    if value not in CHANNELS:
        raise HTTPException(
            status_code=422,
            detail=f"Невідомий канал '{channel}'. Допустимі: {', '.join(CHANNELS)}",
        )
    return value


def _window(
    date_from: Optional[date], date_to: Optional[date], channel: Optional[str]
) -> tuple[str, list, Optional[str], Optional[datetime], Optional[datetime]]:
    """Shared parameter validation. Returns (where, params, channel, start, end)."""
    try:
        start, end = parse_range(date_from, date_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    resolved = _validated_channel(channel)
    where, params = sale_filter(start, end, resolved)
    return where, params, resolved, start, end


def _period(start: Optional[datetime], end: Optional[datetime]) -> dict:
    return {
        "from": start.isoformat() if start else None,
        "to": end.isoformat() if end else None,
        "unbounded": start is None and end is None,
    }


# ── shared aggregate ─────────────────────────────────────────────────────────

#: One query produces BOTH the totals and the per-channel split, so ``summary``
#: and ``channels`` can never disagree about revenue.  ``LEFT JOIN`` keeps a sale
#: order that has no items: it still counts as an order (correct) with zero
#: units and zero revenue (also correct -- there is nothing to attribute).
_BY_CHANNEL_SQL = """
SELECT o.channel_code,
       COUNT(DISTINCT o.id)                       AS orders,
       COALESCE(SUM(oi.qty), 0)                   AS units,
       COALESCE(SUM(oi.total), 0)                 AS revenue
FROM orders o
LEFT JOIN order_items oi ON oi.order_id = o.id
WHERE {where}
GROUP BY o.channel_code
"""


def _channel_rows(cur, where: str, params: list) -> dict[str, dict]:
    """Run the shared aggregate and return a row per channel, zero-filled.

    All three sources are always present, including those with no sales, so the
    dashboard can render a stable legend without inventing values.
    """
    cur.execute(_BY_CHANNEL_SQL.format(where=where), params)
    found = {row["channel_code"]: row for row in cur.fetchall()}
    result: dict[str, dict] = {}
    for code in CHANNELS:
        row = found.get(code)
        result[code] = {
            "orders": int(row["orders"]) if row else 0,
            "units": int(row["units"]) if row else 0,
            "revenue": int(row["revenue"]) if row else 0,
        }
    return result


@router.get("/analytics/summary")
def analytics_summary(
    date_from: Optional[date] = Query(None, alias="from",
                                     description="Inclusive start date (ISO). "
                                                 "Omit for full history."),
    date_to: Optional[date] = Query(None, alias="to",
                                    description="Inclusive end date (ISO). "
                                                "A bare date covers the whole day."),
    channel: Optional[str] = Query(
        None, description="Restrict to one channel: website | prom | rozetka."),
    user: dict = Depends(require_admin),
):
    """Headline sales cards plus a per-channel breakdown.

    ``average_order_value`` is ``revenue / sale_orders`` -- NOT revenue divided
    by item count -- and is ``0`` when there are no sales, so there is never a
    division by zero.  A sale order carrying no items still counts as an order
    and therefore lowers the average, which is the honest reading.

    All amounts are integer kopiyky.  Every figure is GROSS: the schema records
    no refunds or returns.
    """
    where, params, resolved, start, end = _window(date_from, date_to, channel)
    conn, cur = admin_cursor()
    try:
        per_channel = _channel_rows(cur, where, params)
    finally:
        conn.close()

    orders = sum(v["orders"] for v in per_channel.values())
    units = sum(v["units"] for v in per_channel.values())
    revenue = sum(v["revenue"] for v in per_channel.values())
    average = int(round(revenue / orders)) if orders else 0

    return {
        "orders": orders,
        "units": units,
        "revenue": revenue,
        "average_order_value": average,
        "channels": per_channel,
        "period": _period(start, end),
        "channel_filter": resolved,
        "sale_statuses": list(sale_statuses()),
    }


@router.get("/analytics/channels")
def analytics_channels(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    user: dict = Depends(require_admin),
):
    """Per-channel sales with each channel's share of total revenue.

    Factual values only: no ranking, no "best channel" verdict, and no implied
    comparison between channels -- that judgement belongs to the dashboard, and
    Rozetka/Prom fees are not modelled so a raw revenue split is not a profit
    split.

    ``revenue_share`` is a fraction in ``[0, 1]`` and is ``0.0`` for every
    channel when total revenue is ``0`` (never a division by zero).  All three
    channels are always returned, including those with no sales.
    """
    where, params, _, start, end = _window(date_from, date_to, None)
    conn, cur = admin_cursor()
    try:
        per_channel = _channel_rows(cur, where, params)
    finally:
        conn.close()

    total_revenue = sum(v["revenue"] for v in per_channel.values())
    items = [
        {
            "channel": code,
            "orders": per_channel[code]["orders"],
            "units": per_channel[code]["units"],
            "revenue": per_channel[code]["revenue"],
            "revenue_share": (
                round(per_channel[code]["revenue"] / total_revenue, 4)
                if total_revenue else 0.0
            ),
        }
        for code in CHANNELS
    ]
    return {
        "items": items,
        "total_revenue": total_revenue,
        "period": _period(start, end),
    }


# ── sales over time ──────────────────────────────────────────────────────────

#: Positional ``%s`` throughout: the unit comes first (it appears in the SELECT
#: list) and is followed by the shared sale-filter parameters, in order.
#: One row per (time bucket, channel). The per-channel ``FILTER`` aggregates mean
#: a channel with no sale in a bucket still yields ``0`` rather than being
#: absent, which is what keeps the three chart lines stable and comparable.
_TIMESERIES_SQL = """
SELECT date_trunc(%s, o.created_at)  AS bucket,
       COUNT(DISTINCT o.id)          AS orders,
       COALESCE(SUM(oi.qty), 0)      AS units,
       COALESCE(SUM(oi.total), 0)    AS revenue,
       COUNT(DISTINCT o.id) FILTER (WHERE o.channel_code = 'website')  AS website_orders,
       COUNT(DISTINCT o.id) FILTER (WHERE o.channel_code = 'rozetka') AS rozetka_orders,
       COUNT(DISTINCT o.id) FILTER (WHERE o.channel_code = 'prom')    AS prom_orders
FROM orders o
LEFT JOIN order_items oi ON oi.order_id = o.id
WHERE {where}
GROUP BY 1, o.channel_code
ORDER BY 1
"""


@router.get("/analytics/sales-over-time")
def analytics_sales_over_time(
    group: str = Query(
        "day", description="Bucket size: day | week | month."),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    channel: Optional[str] = Query(
        None, description="Restrict to one channel: website | prom | rozetka."),
    user: dict = Depends(require_admin),
):
    """Sales aggregated into time buckets for a chart.

    Aggregation happens entirely in PostgreSQL (``date_trunc`` + ``GROUP BY``);
    no per-order rows are ever materialised in Python, and a single query
    returns the whole series, so there is no N+1 access pattern.

    Buckets are aligned to the calendar (``date_trunc``): weeks start Monday,
    months are calendar months.

    Zero-filling: when BOTH bounds are supplied and the span fits within
    ``MAX_GAP_BUCKETS`` ({max_gap}), days/weeks/months with no sales are
    returned as ``0`` so a line chart does not silently jump over quiet
    periods.  Otherwise only buckets that actually contain sales are returned.
    Without ``from``/``to`` the series covers the full available history and is
    not zero-filled (there is no axis to fill).

    Revenue is ``SUM(order_items.total)``; cancelled and pending orders are
    excluded because the shared sale filter is applied.

    Each point also carries a SALE-ORDER count per channel (``website``,
    ``rozetka``, ``prom``) so the dashboard can draw one line per channel. These
    count ORDERS, never items or revenue: a DELIVERED marketplace order with zero
    ``order_items`` still contributes 1 to its channel's line. Every point always
    contains all three keys, so a channel with no sales in a bucket reads ``0``
    rather than being absent.
    """.format(max_gap=MAX_GAP_BUCKETS)
    unit_key = (group or "day").strip().lower()
    if unit_key not in TIME_GROUPINGS:
        raise HTTPException(
            status_code=422,
            detail=f"Невідома групування '{group}'. "
                   f"Допустимі: {', '.join(TIME_GROUPINGS)}",
        )
    where, params, resolved, start, end = _window(date_from, date_to, channel)
    unit = TIME_GROUPINGS[unit_key]

    conn, cur = admin_cursor()
    try:
        cur.execute(
            _TIMESERIES_SQL.format(where=where),
            [unit, *params],
        )
        rows = cur.fetchall()
        # The query now returns one row per (bucket, channel). Collapse them
        # back to ONE point per bucket, summing the aggregate columns and
        # taking the per-channel counters, so the response stays one entry per
        # time bucket exactly as before.
        buckets: dict = {}
        for row in rows:
            key = row["bucket"]
            point = buckets.get(key)
            if point is None:
                point = buckets[key] = {
                    "date": row["bucket"].date().isoformat(),
                    "orders": 0,
                    "units": 0,
                    "revenue": 0,
                    "website": 0,
                    "rozetka": 0,
                    "prom": 0,
                }
            point["orders"] += int(row["orders"])
            point["units"] += int(row["units"])
            point["revenue"] += int(row["revenue"])
            point["website"] += int(row["website_orders"])
            point["rozetka"] += int(row["rozetka_orders"])
            point["prom"] += int(row["prom_orders"])
        # The gap axis must be generated on the SAME open connection.
        zero_filled = can_fill_gaps(start, end, unit_key)
        axis = _gap_rows(cur, unit, start, end, unit_key) if zero_filled else []
    finally:
        conn.close()

    # A gap bucket has no rows at all, so it must carry explicit 0 for every
    # channel -- a missing value would break the chart's three lines.
    _empty_point = {
        "date": "", "orders": 0, "units": 0, "revenue": 0,
        "website": 0, "rozetka": 0, "prom": 0,
    }
    if zero_filled:
        points = [
            buckets.get(b, {**_empty_point, "date": b.date().isoformat()})
            for b in axis
        ]
    else:
        points = [buckets[k] for k in sorted(buckets)]

    return {
        "items": points,
        "group": unit_key,
        "zero_filled": zero_filled,
        "buckets": len(points),
        "period": _period(start, end),
        "channel_filter": resolved,
    }


def _gap_rows(cur, unit: str, start: datetime, end: datetime, unit_key: str) -> list:
    """Generate the zero-filled bucket axis (a second, tiny query)."""
    step = {"day": "1 day", "week": "1 week", "month": "1 month"}[unit_key]
    cur.execute(
        """SELECT generate_series(
               date_trunc(%(unit)s, %(start)s),
               date_trunc(%(unit)s, %(end)s),
               %(step)s::interval) AS bucket""",
        {"unit": unit, "start": start, "end": end, "step": step},
    )
    return [r["bucket"] for r in cur.fetchall()]


# ── products ─────────────────────────────────────────────────────────────────

#: Product analytics are built from ``order_items`` ONLY.
#:
#: ``oi.product_id IS NOT NULL`` is required for a row to appear, because a
#: product table needs an internal product to point at.  Lines whose product
#: could not be mapped (or whose product was later deleted -- the admin product
#: delete nulls ``order_items.product_id`` on purpose so history survives) are
#: EXCLUDED from these rows but remain fully counted in ``/analytics/summary``
#: and ``/analytics/channels``, so no money silently disappears.
#:
#: ``COALESCE(p.name, MAX(oi.product_name))`` prefers the current catalogue name
#: and falls back to the historical snapshot when the product row is gone.
#: Per-channel aggregate columns, one line per metric per channel.  Joined
#: with newlines; the SQL template supplies the separating comma after the block,
#: so no line here carries one itself.
_CHANNEL_FILTER_LINES: list[str] = [
    f"    COUNT(DISTINCT o.id) FILTER (WHERE o.channel_code = '{c}') AS {c}_orders"
    for c in CHANNELS
] + [
    f"    COALESCE(SUM(oi.qty) FILTER (WHERE o.channel_code = '{c}'), 0) AS {c}_units"
    for c in CHANNELS
] + [
    f"    COALESCE(SUM(oi.total) FILTER (WHERE o.channel_code = '{c}'), 0) AS {c}_revenue"
    for c in CHANNELS
]
_CHANNEL_FILTER_AGG: str = ",\n".join(_CHANNEL_FILTER_LINES)

#: NOTE: a PLAIN string, not an f-string. ``{where}`` and ``{search}`` are
#: runtime placeholders filled by ``_run_products``; an f-string here would
#: evaluate them at import time and raise NameError.
_PRODUCT_SELECT = """
SELECT oi.product_id,
       COALESCE(p.name, MAX(oi.product_name)) AS product_name,
       MAX(p.sku)                              AS product_sku,
       COUNT(DISTINCT o.id)                    AS orders,
       COALESCE(SUM(oi.qty), 0)                AS units,
       COALESCE(SUM(oi.total), 0)              AS revenue,
__CHANNEL_AGG__
FROM orders o
JOIN order_items oi ON oi.order_id = o.id
LEFT JOIN products p ON p.id = oi.product_id
WHERE {where}
  AND oi.product_id IS NOT NULL
{search}
GROUP BY oi.product_id, p.name
""".replace("__CHANNEL_AGG__", _CHANNEL_FILTER_AGG)


def _search_clause(search: Optional[str], params: list) -> str:
    """Search the product table by current name, snapshot name or SKU."""
    if not search or not search.strip():
        return ""
    params.extend([f"%{search.strip()}%", f"%{search.strip()}%", f"%{search.strip()}%"])
    return ("\n  AND (p.name ILIKE %s OR oi.product_name ILIKE %s"
            " OR COALESCE(p.sku, '') ILIKE %s)")


def _run_products(cur, where: str, params: list, search: Optional[str],
                  order_by: str, limit: Optional[int] = None,
                  offset: Optional[int] = None) -> tuple[list, int]:
    """Shared product aggregation: count + page, sorting in PostgreSQL."""
    search_params: list = []
    search_sql = _search_clause(search, search_params)
    base_where = where + search_sql

    cur.execute(
        f"""SELECT COUNT(*) AS c FROM (
                SELECT oi.product_id
                FROM orders o
                JOIN order_items oi ON oi.order_id = o.id
                LEFT JOIN products p ON p.id = oi.product_id
                WHERE {base_where} AND oi.product_id IS NOT NULL
                GROUP BY oi.product_id) t""",
        params + search_params,
    )
    total = int(cur.fetchone()["c"])

    sql = _PRODUCT_SELECT.format(where=where, search=search_sql)
    tail = f" ORDER BY {order_by}"
    if limit is not None:
        tail += " LIMIT %s"
    if offset is not None:
        tail += " OFFSET %s"
    extra = []
    if limit is not None:
        extra.append(limit)
    if offset is not None:
        extra.append(offset)
    cur.execute(sql + tail, params + search_params + extra)
    return cur.fetchall(), total


def _normalize_rows(rows) -> list[dict]:
    """Cast the numeric aggregates to plain ints for a stable JSON contract."""
    numeric = ("orders", "units", "revenue", *_CHANNEL_AGG_COLUMNS)
    out = []
    for row in rows:
        item = dict(row)
        for key in numeric:
            if key in item:
                item[key] = int(item[key] or 0)
        out.append(item)
    return out


@router.get("/analytics/products/top-by-units")
def analytics_top_products_by_units(
    limit: int = Query(20, ge=1, le=MAX_TOP_LIMIT,
                       description="How many products to return (max "
                                   f"{MAX_TOP_LIMIT})."),
    search: Optional[str] = Query(None, description="Filter by name, snapshot name or SKU."),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    channel: Optional[str] = Query(None, description="website | prom | rozetka"),
    user: dict = Depends(require_admin),
):
    """Best sellers by quantity sold, highest first.

    ``units`` is ``SUM(order_items.qty)`` and ``revenue`` is
    ``SUM(order_items.total)`` -- both historical, neither derived from the
    current catalogue price.  ``product_id`` asc is appended as a stable
    tiebreaker so equal unit counts never reorder between requests.

    Only lines with a resolvable internal ``product_id`` appear; unmapped lines
    stay in the ``/summary`` and ``/channels`` totals.
    """
    where, params, resolved, start, end = _window(date_from, date_to, channel)
    conn, cur = admin_cursor()
    try:
        rows, total = _run_products(
            cur, where, params, search, "units DESC, product_id ASC", limit=limit
        )
    finally:
        conn.close()
    return {
        "items": _normalize_rows(rows),
        "total": total,
        "limit": limit,
        "period": _period(start, end),
        "channel_filter": resolved,
    }


@router.get("/analytics/products/top-by-revenue")
def analytics_top_products_by_revenue(
    limit: int = Query(20, ge=1, le=MAX_TOP_LIMIT),
    search: Optional[str] = Query(None, description="Filter by name, snapshot name or SKU."),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    channel: Optional[str] = Query(None, description="website | prom | rozetka"),
    user: dict = Depends(require_admin),
):
    """Best sellers by historical revenue, highest first.

    Revenue is ``SUM(order_items.total)``.  ``products.price`` is deliberately
    NOT used: it is the current catalogue price and would retroactively rewrite
    past revenue after any supplier import.  Figures are GROSS -- the schema
    records no refunds.
    """
    where, params, resolved, start, end = _window(date_from, date_to, channel)
    conn, cur = admin_cursor()
    try:
        rows, total = _run_products(
            cur, where, params, search, "revenue DESC, product_id ASC", limit=limit
        )
    finally:
        conn.close()
    return {
        "items": _normalize_rows(rows),
        "total": total,
        "limit": limit,
        "period": _period(start, end),
        "channel_filter": resolved,
    }



@router.get("/analytics/products")
def analytics_products(
    search: Optional[str] = Query(None, description="Filter by name, snapshot name or SKU."),
    sort: Optional[str] = Query(
        None,
        pattern="^(" + "|".join(PRODUCT_SORT_COLUMNS) + ")$",
        description="Sort key: " + ", ".join(PRODUCT_SORT_COLUMNS),
    ),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    channel: Optional[str] = Query(None, description="website | prom | rozetka"),
    user: dict = Depends(require_admin),
):
    """Full product sales table for the admin grid: sort, search and paginate.

    Sorting happens in PostgreSQL BEFORE ``LIMIT``/``OFFSET``, and
    ``product_id`` is always appended as a secondary key so equal values can
    never skip or repeat a row between pages.  ``sort`` is validated against a
    whitelist, so no user input reaches the SQL text.

    Each row carries the overall figures plus a per-channel breakdown
    (``website_*``, ``prom_*``, ``rozetka_*``), computed with ``FILTER``
    aggregates in the same pass -- one query for the page plus one for the
    total, never one per row.

    Response uses the project list convention:
    ``{items, total, page, page_size, total_pages}``.

    When ``channel`` is set the other channels' columns are ``0`` by
    construction, not by omission.
    """
    where, params, resolved, start, end = _window(date_from, date_to, channel)
    if sort:
        direction = "ASC" if order == "asc" else "DESC"
        order_by = (f"{PRODUCT_SORT_COLUMNS[sort]} {direction} NULLS LAST, "
                    f"product_id {direction}")
    else:
        order_by = "revenue DESC, product_id ASC"

    offset = (page - 1) * page_size
    conn, cur = admin_cursor()
    try:
        rows, total = _run_products(
            cur, where, params, search, order_by,
            limit=page_size, offset=offset,
        )
    finally:
        conn.close()

    return {
        "items": _normalize_rows(rows),
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "sort": sort or "revenue",
        "order": order,
        "period": _period(start, end),
        "channel_filter": resolved,
    }



# ── acquisition ──────────────────────────────────────────────────────────────

#: Canonical acquisition buckets, in dashboard order.
ACQUISITION_SOURCES: tuple[str, ...] = (
    "Google Ads", "Google Organic", "Direct", "Referral", "Social", "Other", "Unknown",
)

_SOCIAL_SOURCES = frozenset({
    "facebook", "instagram", "tiktok", "youtube", "linkedin",
    "twitter", "x.com", "pinterest", "t.me", "telegram",
})

#: Grouped in SQL by the raw (source, medium) pair -- a small bounded set -- then
#: classified here.  A CASE expression in SQL would be far harder to read and
#: impossible to unit test; this mapping mirrors
#: ``frontend/src/lib/attribution.ts`` ``classify()`` so the API and the
#: storefront agree on what "Google Ads" means.
_ACQUISITION_SQL = """
SELECT COALESCE(NULLIF(TRIM(o.first_source), ''), '') AS source,
       COALESCE(NULLIF(TRIM(o.first_medium), ''), '') AS medium,
       (o.first_gclid IS NOT NULL AND TRIM(o.first_gclid) <> '') AS has_gclid,
       COUNT(DISTINCT o.id)        AS orders,
       COALESCE(SUM(oi.total), 0)  AS revenue
FROM orders o
LEFT JOIN order_items oi ON oi.order_id = o.id
WHERE {where}
  AND o.channel_code = 'website'
GROUP BY 1, 2, 3
"""


def classify_source(source: str, medium: str, has_gclid: bool) -> str:
    """Map a raw first-touch pair onto a canonical acquisition bucket."""
    if not source:
        return "Unknown"
    src = source.lower()
    med = (medium or "").lower()
    if has_gclid or (src == "google" and med == "cpc"):
        return "Google Ads"
    if src == "google" and med in ("organic", "none", ""):
        return "Google Organic"
    if src == "google":
        return "Other"
    if med == "social" or src in _SOCIAL_SOURCES:
        return "Social"
    if med == "referral":
        return "Referral"
    if src == "direct" or med == "none":
        return "Direct"
    return "Other"



@router.get("/analytics/acquisition")
def analytics_acquisition(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    user: dict = Depends(require_admin),
):
    """Where website-originated orders came from (first-touch attribution).

    **Website orders ONLY.**  A Rozetka or Prom.ua buyer never passed through
    Gadgeto, so attributing their order to "Google Ads" or "Direct" would be a
    fabrication.  Those orders are reported separately under ``marketplace``,
    attributed to their own channel, and are structurally excluded from
    ``items`` by the ``channel_code = 'website'`` predicate.

    First-touch is used (how the customer originally arrived), not last-touch:
    last-touch would re-attribute an existing customer to whatever internal link
    they last clicked.  The ``last_*`` columns still exist on ``orders``.

    Attribution is first-party, captured by ``frontend/src/lib/attribution.ts``
    into the 14 ``first_*``/``last_*`` columns.  A NULL/blank ``first_source``
    is reported as ``Unknown`` -- it is NOT treated as direct.

    Only completed sales are counted.  No GA4 call is made and no visitor/session
    data is involved: a "customer" here is an ORDER, because the schema has no
    reliable guest identity (``user_id`` is NULL for guest checkout).
    """
    where, params, _, start, end = _window(date_from, date_to, None)
    conn, cur = admin_cursor()
    try:
        cur.execute(_ACQUISITION_SQL.format(where=where), params)
        rows = cur.fetchall()
        # Marketplace sales for the SAME window, so the numbers reconcile with
        # /summary without ever entering the traffic-source buckets.
        cur.execute(
            """SELECT o.channel_code,
                      COUNT(DISTINCT o.id)       AS orders,
                      COALESCE(SUM(oi.total), 0) AS revenue
               FROM orders o
               LEFT JOIN order_items oi ON oi.order_id = o.id
               WHERE {where} AND o.channel_code <> 'website'
               GROUP BY o.channel_code""".format(where=where),
            params,
        )
        marketplace = {r["channel_code"]: {"orders": int(r["orders"]),
                                           "revenue": int(r["revenue"])}
                       for r in cur.fetchall()}
    finally:
        conn.close()

    buckets: dict[str, dict] = {
        name: {"orders": 0, "revenue": 0} for name in ACQUISITION_SOURCES
    }
    for row in rows:
        name = classify_source(row["source"], row["medium"], bool(row["has_gclid"]))
        buckets[name]["orders"] += int(row["orders"])
        buckets[name]["revenue"] += int(row["revenue"])

    total_orders = sum(b["orders"] for b in buckets.values())
    total_revenue = sum(b["revenue"] for b in buckets.values())
    items = [
        {
            "source": name,
            "orders": buckets[name]["orders"],
            "revenue": buckets[name]["revenue"],
            "orders_share": (
                round(buckets[name]["orders"] / total_orders, 4) if total_orders else 0.0
            ),
            "revenue_share": (
                round(buckets[name]["revenue"] / total_revenue, 4) if total_revenue else 0.0
            ),
        }
        for name in ACQUISITION_SOURCES
    ]
    return {
        "items": items,
        "attribution": "first_touch",
        "scope": "website_only",
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "marketplace": [
            {"channel": c, **marketplace.get(c, {"orders": 0, "revenue": 0})}
            for c in CHANNELS if c != "website"
        ],
        "period": _period(start, end),
    }


