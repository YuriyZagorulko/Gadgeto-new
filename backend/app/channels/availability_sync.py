"""Availability is not the same thing as permission to publish.

``products.stock_status`` is the only source of truth for whether a product
can be bought.  A channel may refuse to create a listing (no image, no
mapping, not published).  That decision must not be reused to hide an
already published listing that has since gone out of stock: the marketplace
keeps the last value it was sent until a later export says otherwise.

This module is the Rozetka side of that rule.  Prom.ua and Google Merchant
express the same split in their feed selectors.  No second export engine is
introduced: the existing run prepends these products and the existing
stock-only update delivers ``stock_quantity = 0``.
"""
from __future__ import annotations

from typing import Iterable, List, Optional

_INTERRUPTED_MSG = (
    "Експорт перервано до підтвердження оновлення наявності"
)


def prepend_stock_obligations(selected: Iterable[int],
                               pending: Iterable[int]) -> List[int]:
    """Pending out-of-stock listings first, then the caller's selection.

    Order is stable and a product is never listed twice.  Putting the
    obligation first means an export that dies after a few thousand products
    still reaches the listings whose marketplace stock is stale.
    """
    seen = set()
    ordered: List[int] = []
    for raw in list(pending) + list(selected):
        try:
            product_id = int(raw)
        except (TypeError, ValueError):
            continue
        if product_id in seen:
            continue
        seen.add(product_id)
        ordered.append(product_id)
    return ordered


def pending_published_oos_ids(cur, channel_id: int) -> List[int]:
    """Published listings whose current Gadgeto stock is not confirmed.

    A listing is published when Rozetka already has an id for it.  Any such
    listing stays pending until ``last_synced_at`` is at least as new as the
    product row, whatever ``stock_status`` is now.  ``in_stock`` must be
    pushed back onto the marketplace, and every other status must be pushed
    as absence.  Filters, ``exclude_ids`` and a partial selection do not
    drop these ids: callers prepend them.

    The timestamp is written only after a stock update is accepted for the
    same ``products.updated_at``, or the remote snapshot already shows that
    quantity.  A failed send does not move it.

    ``SYNCING`` / ``ERROR`` alone do not keep a confirmed listing pending.
    A product row cannot disappear while the listing exists: the foreign
    key rejects the delete, so there is no orphan listing to zero.
    """
    cur.execute(
        """
        SELECT p.id
          FROM channel_listings cl
          JOIN products p ON p.id = cl.product_id
         WHERE cl.channel_id = %s
           AND (
                 NULLIF(btrim(cl.external_id), '') IS NOT NULL
                 OR NULLIF(btrim(cl.rz_item_id), '') IS NOT NULL
               )
           AND (
                 cl.last_synced_at IS NULL
                 OR cl.last_synced_at < p.updated_at
               )
         ORDER BY p.id
        """,
        (channel_id,),
    )
    ids = []
    for row in cur.fetchall():
        ids.append(int(row["id"] if isinstance(row, dict) else row[0]))
    return ids


def confirm_listing_stock(cur, listing_id: int, stock_as_of=None) -> None:
    """Record that this listing's stock was accepted for one product version.

    ``stock_as_of`` is ``products.updated_at`` captured when the quantity was
    decided.  The timestamp moves only when the product row is still that
    version: a stock change during the request leaves the obligation in
    place, so the stale payload cannot clear it.  ``None`` skips the version
    check and is only for a caller that has no snapshot.

    A listing left ``SYNCING`` by the attempt is closed as ``SUCCESS``.
    An existing ``ERROR`` from a different part of the same attempt is left
    as ``ERROR``; the timestamp still records that stock itself was confirmed.
    """
    if not listing_id:
        return
    cur.execute(
        """
        UPDATE channel_listings cl
           SET last_synced_at = NOW(),
               sync_status = CASE
                   WHEN cl.sync_status = 'SYNCING'::channelsyncstatus
                   THEN 'SUCCESS'::channelsyncstatus
                   ELSE cl.sync_status
               END,
               updated_at = NOW()
          FROM products p
         WHERE cl.id = %s
           AND p.id = cl.product_id
           AND (%s::timestamp IS NULL OR p.updated_at <= %s::timestamp)
        """,
        (listing_id, stock_as_of, stock_as_of),
    )


def release_unconfirmed_syncing(cur, listing_id: int) -> None:
    """Close one attempt that never confirmed a stock update.

    The row becomes ``ERROR`` and ``last_synced_at`` is left untouched, so
    the product remains in the next obligation query.
    """
    if not listing_id:
        return
    cur.execute(
        """
        UPDATE channel_listings
           SET sync_status = 'ERROR'::channelsyncstatus,
               last_error_type = 'interrupted',
               last_error_message = %s,
               updated_at = NOW()
         WHERE id = %s
           AND sync_status = 'SYNCING'::channelsyncstatus
        """,
        (_INTERRUPTED_MSG, listing_id),
    )


def release_stale_syncing(cur, stale_minutes: int) -> int:
    """Recover listings left ``SYNCING`` by a dead export.

    A listing whose channel still has a fresh ``QUEUED``/``RUNNING`` export
    is in a live attempt and is not touched.  Everything else becomes
    ``ERROR`` without moving ``last_synced_at``.
    """
    minutes = max(1, int(stale_minutes))
    cur.execute(
        """
        UPDATE channel_listings cl
           SET sync_status = 'ERROR'::channelsyncstatus,
               last_error_type = 'interrupted',
               last_error_message = %s,
               updated_at = NOW()
         WHERE cl.sync_status = 'SYNCING'::channelsyncstatus
           AND (
                 cl.last_attempt_at IS NULL
                 OR cl.last_attempt_at < NOW() - make_interval(mins => %s)
               )
           AND NOT EXISTS (
                 SELECT 1 FROM sync_runs sr
                  WHERE sr.channel_id = cl.channel_id
                    AND sr.run_type = 'EXPORT'
                    AND sr.status IN ('QUEUED', 'RUNNING')
                    AND sr.heartbeat_at IS NOT NULL
                    AND sr.heartbeat_at > NOW() - make_interval(mins => %s)
               )
        RETURNING cl.id
        """,
        (_INTERRUPTED_MSG, minutes, minutes),
    )
    return len(cur.fetchall())


def confirm_listing_stock_if_possible(ctx: dict, listing_id: Optional[int],
                                     stock_as_of=None) -> None:
    cur = ctx.get("cur") if isinstance(ctx, dict) else None
    if cur is None or not listing_id:
        return
    confirm_listing_stock(cur, listing_id, stock_as_of)


def release_unconfirmed_if_possible(ctx: dict, listing_id: Optional[int]) -> None:
    cur = ctx.get("cur") if isinstance(ctx, dict) else None
    if cur is None or not listing_id:
        return
    release_unconfirmed_syncing(cur, listing_id)
