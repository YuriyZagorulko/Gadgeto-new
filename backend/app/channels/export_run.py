"""Background Rozetka product export runner (Phase 6.3).

Orchestrates the missing final stage of the pipeline in a worker thread:

    load_product -> validate (shared settings) -> transform (existing
    mapping resolver) -> apply_export_settings (shared pricing/stock) ->
    build_rozetka_payload -> RozetkaAdapter push

Progress goes into the EXISTING `sync_runs` table (run_type = EXPORT), like
the taxonomy runner; per-product state into channel_listings via the
export_listings helpers.  Only officially documented Rozetka endpoints are
used (via rozetka/api.py).

Idempotency (the official API has NO upsert):
  1. stored external_id AND unchanged content/commercial hashes -> skip;
  2. external_id present -> GET /goods/details resolves official ids;
  3. no external_id but SKU set -> documented /goods/all?article= adoption;
  4. otherwise POST /items-create/create makes ONE new item.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import traceback
from datetime import datetime
from typing import Optional

import psycopg2
import psycopg2.extras

from app.channels.availability_sync import (
    confirm_listing_stock,
    confirm_listing_stock_if_possible,
    pending_published_oos_ids,
    prepend_stock_obligations,
    release_stale_syncing,
    release_unconfirmed_if_possible,
)
from app.channels.base import RozetkaAdapter
from app.channels.export_listings import (
    finish_listing_error,
    finish_listing_ok,
    store_validation_issues,
    upsert_listing_pending,
)
from app.channels.export_settings import (
    apply_channel_export_settings,
    load_export_settings,
)
from app.channels.mapping_resolver import ChannelMappingResolver
from app.core.db_connect import DB

logger = logging.getLogger("channels.export_run")

RUN_TYPE = "EXPORT"

STALE_RUN_MINUTES = int(os.getenv("EXPORT_STALE_MINUTES", "15"))
WRITE_EVERY = 0.7
MAX_LOGS = 300
MAX_RESULTS = 1000

# ── Batch commercial (price/stock) updates ─────────────────────────────
# Rozetka PUT /items/mass-update accepts multiple items in one request.
# The API has no documented batch-size limit; 100 is a safe conservative
# default matching the mass-update-basic-data size used elsewhere.
MASS_UPDATE_BATCH_SIZE = int(os.getenv("ROZETKA_MASS_UPDATE_BATCH_SIZE", "100"))

def rozetka_stock_quantity(transformed: dict) -> int:
    """Rozetka stock_quantity from a transformed product.

    Thin compatibility wrapper around the canonical rule
    ``app.channels.rozetka.payload.final_stock_quantity`` — the SINGLE
    source of truth for the stock value that will actually be sent to
    Rozetka:

    Business rule: in_stock → 10, out_of_stock → 0.  DC-Link API does not
    provide exact stock counts, so a fixed value is used for in-stock
    products (see ROZETKA_IN_STOCK_QUANTITY in payload.py).  Any existing
    positive stock_qty from a supplier that DOES provide exact quantities
    is preserved.

    Products that are not PUBLISHED (e.g. HIDDEN) always get
    stock_quantity = 0 so their existing Rozetka listing is de-activated —
    and NO later pipeline layer may replace that 0 with the raw supplier
    stock.
    """
    from app.channels.rozetka.payload import final_stock_quantity
    return final_stock_quantity(transformed)

class ExportRunBusy(Exception):
    """An export run is already active for this channel."""

class ExportSelectionEmpty(Exception):
    """The selection resolved to zero products."""

# ── commercial-batch helpers ────────────────────────────────────────────────

def _flush_commercial_updates(ctx: dict) -> None:
    """Send accumulated price/stock updates to Rozetka in batches.

    Rozetka does not apply an item of PUT /items/mass-update at all (price
    AND stock) when its price change is considered atypical, even though the
    batch may look successful.  To keep availability independent of price
    validation, commercial changes are sent as TWO independent queues:

      * stock updates -> ``{item_rz_id, stock_quantity}`` (no ``price``);
      * price updates -> ``{item_rz_id, price}`` (no ``stock_quantity``).

    ``commercial_hash`` is persisted only when every required part was
    accepted; otherwise the listing is marked ERROR and retried on the next
    export.  ``isIgnoreCheck`` stays 0 (validation enabled).
    """
    pending = ctx.get("_pending_commercial", [])
    if not pending:
        return
    adapter: RozetkaAdapter = ctx["adapter"]
    cur = ctx["cur"]
    batch_size = MASS_UPDATE_BATCH_SIZE
    from app.channels.rozetka.api import RozetkaMassUpdateError

    stock_entries = [e for e in pending if e.get("need_stock")]
    price_entries = [e for e in pending if e.get("need_price")]

    # Per-listing acceptance tracker: one entry may require a stock-only,
    # a price-only, or both updates (two independent requests).
    track: dict = {}
    for e in pending:
        track[e["listing_id"]] = {
            "need_stock": e.get("need_stock"),
            "need_price": e.get("need_price"),
            "stock_ok": not e.get("need_stock"),
            "price_ok": not e.get("need_price"),
            "error": None,
        }

    def _send(entries, build_item):
        """Dispatch one queue (possibly chunked); return (errors_by_rz,
        fatal_error_str_or_None)."""
        if not entries:
            return {}, None
        items = [it for it in (build_item(e) for e in entries) if it is not None]
        if not items:
            return {}, None
        try:
            adapter._client.mass_update_price_stock(items)
            return {}, None
        except RozetkaMassUpdateError as exc:
            return exc.errors_by_item or {}, None
        except Exception as exc:
            etype, _retryable = ctx["classify"](exc)
            return {}, f"{etype}: {str(exc)[:2000]}"

    def _apply(entries, errors, fatal, ok_key):
        for e in entries:
            st = track[e["listing_id"]]
            rz_str = str(e["rz_item_id"])
            if fatal:
                st[ok_key] = False
                st["error"] = st["error"] or fatal
            elif rz_str in errors:
                st[ok_key] = False
                detail = errors[rz_str]
                reasons = (detail.get("reason") or []
                           if isinstance(detail, dict) else [])
                msg = "; ".join(str(r) for r in reasons)[:2000]
                st["error"] = st["error"] or (msg or "batch update rejected")
            else:
                st[ok_key] = True

    # Queue 1 — stock only (NO price).  Availability must never be blocked
    # by price validation.
    for start in range(0, len(stock_entries), batch_size):
        batch = stock_entries[start:start + batch_size]
        errors, fatal = _send(batch, lambda e: {
            "item_rz_id": int(e["rz_item_id"]),
            "stock_quantity": int(e["stock_qty"] or 0),
        })
        _apply(batch, errors, fatal, "stock_ok")

    # Queue 2 — price only (NO stock).
    for start in range(0, len(price_entries), batch_size):
        batch = price_entries[start:start + batch_size]
        errors, fatal = _send(batch, lambda e: {
            "item_rz_id": int(e["rz_item_id"]),
            "price": int(round(float(e["price"]))),
        })
        _apply(batch, errors, fatal, "price_ok")

    for e in pending:
        st = track[e["listing_id"]]
        fully_done = st["stock_ok"] and st["price_ok"] and not st["error"]
        if st["stock_ok"] and e.get("need_stock"):
            # Stock was accepted on its own request.  Record that even when
            # the separate price request failed, and do not record it when
            # the stock request itself was rejected.  A product row that
            # changed after this quantity was captured is left unconfirmed.
            confirm_listing_stock(cur, e["listing_id"], e.get("stock_as_of"))
        if fully_done:
            cur.execute(
                "UPDATE channel_listings SET commercial_hash=%s, updated_at=NOW() WHERE id=%s",
                (e["commercial_hash"], e["listing_id"]),
            )
        else:
            msg = st["error"] or "commercial update not applied"
            cur.execute(
                "UPDATE channel_listings SET sync_status='ERROR'::channelsyncstatus,"
                " last_error_type='validation', last_error_message=%s, updated_at=NOW() WHERE id=%s",
                (msg, e["listing_id"]),
            )
            logger.warning(
                "Batch commercial update failed for rz_item_id=%s sku=%s: %s",
                e["rz_item_id"], e.get("sku") or "?", msg,
            )
    ctx["_pending_commercial"] = []

def _enqueue_commercial(ctx: dict, listing_id: int, rz_item_id: int,
                        sku: str, price: float, stock_qty: int,
                        commercial_hash: str, *,
                        need_stock: bool = True,
                        need_price: bool = True,
                        stock_as_of=None) -> None:
    """Record one price/stock update for later batch dispatch.

    ``need_stock`` / ``need_price`` decide whether the flush sends this
    entry as a stock-only item (``{item_rz_id, stock_quantity}``), a
    price-only item, or both.  Stock-only items never carry ``price`` so
    Rozetka's (atypical-)price validation cannot block the stock update.

    Only enqueues if ``rz_item_id`` is a valid positive integer.
    Invalid identifiers (None, "None", empty string, etc.) are silently
    skipped — the product remains commercially unsynchronized and will
    be retried on the next export.
    """
    try:
        rz_id = int(rz_item_id)
    except (ValueError, TypeError):
        logger.warning("Invalid rz_item_id for sku=%s listing_id=%s value=%r",
                       sku, listing_id, rz_item_id)
        return
    if rz_id <= 0:
        logger.warning("Non-positive rz_item_id for sku=%s listing_id=%s value=%r",
                       sku, listing_id, rz_item_id)
        return
    pending = ctx.setdefault("_pending_commercial", [])
    # ── One entry per listing per run — no conflicting updates ─────────────
    # A product is processed at most once per run, so a duplicate here means
    # two pipeline stages disagree.  An absence push (need_stock with
    # stock_quantity=0) must NEVER be overridden by a later positive-stock
    # entry: once this run has decided the product must be delisted, no later
    # stage may resurrect it.  Absence wins; same-kind duplicates keep the
    # first entry (the stored commercial_hash keeps any leftover drift queued
    # for the next run).
    entry = {
        "listing_id": listing_id,
        "rz_item_id": rz_id,
        "sku": sku,
        "price": price,
        "stock_qty": stock_qty,
        "commercial_hash": commercial_hash,
        "need_stock": need_stock,
        "need_price": need_price,
        "stock_as_of": stock_as_of,
    }
    for idx, existing in enumerate(pending):
        if existing.get("listing_id") != listing_id:
            continue
        existing_absence = (bool(existing.get("need_stock"))
                            and int(existing.get("stock_qty") or 0) == 0)
        new_absence = bool(need_stock) and int(stock_qty or 0) == 0
        if existing_absence and not new_absence:
            logger.warning(
                "Conflicting commercial updates for listing_id=%s sku=%s: "
                "keeping the absence push (stock_quantity=0)",
                listing_id, sku)
            return
        if new_absence and not existing_absence:
            logger.warning(
                "Conflicting commercial updates for listing_id=%s sku=%s: "
                "absence push supersedes the earlier entry",
                listing_id, sku)
            pending[idx] = entry
            return
        logger.warning(
            "Duplicate commercial entry for listing_id=%s sku=%s: "
            "keeping the first one", listing_id, sku)
        return
    pending.append(entry)
def _desired_stock_from_product(product: dict, *, ready: bool) -> int:
    """Desired Rozetka stock_quantity for stock-only reconciliation.

    THE single availability decision for a previously-listed product: all
    exclusion reasons converge here through one verdict — ``ready``, the
    unified result of validation's mandatory publication criteria.

      * ``ready=False`` — the product failed at least one mandatory
        criterion (not published, missing title/price, no usable image, no
        accepted category mapping, non-leaf / empty taxonomy, required
        attribute problems, empty or duplicate params, …) → the desired
        stock is 0: the existing Rozetka listing must show absence.  The
        concrete failing reason is preserved separately in the validation
        issues (diagnostics), not here.
      * ``ready=True`` — the canonical ``rozetka_stock_quantity`` rule
        decides (publication status, availability on Gadgeto, the shared
        image-eligibility check).

    Uses a minimal stock-only transform derived straight from the product
    row, so reconciliation does NOT depend on the full content/pricing
    transform (which may be blocked by validation).
    """
    if not ready:
        return 0
    return rozetka_stock_quantity({
        "product_status": product.get("status"),
        "stock_status": product.get("stock_status"),
        "stock_qty": product.get("stock_qty"),
        # Raw ``product_images`` rows: even on the ready branch the shared
        # no-usable-image rule of ``final_stock_quantity`` applies, so an
        # imageless product can never receive a positive stock here.
        "images": product.get("images"),
    })


def _reconcile_stock_only(ctx: dict, listing: dict, product: dict,
                          *, ready: bool) -> bool:
    """Enqueue a stock-only update when the bulk remote snapshot shows a
    different Rozetka stock for this listing.

    Content validation is deliberately NOT a prerequisite: a product whose
    content cannot be synced must still be deactivated on Rozetka via
    ``stock_quantity=0``.  ``ready`` is the unified validation verdict —
    see ``_desired_stock_from_product`` for the single decision rule (any
    failed mandatory criterion → desired 0; the reason stays in the stored
    validation issues).  No request is sent:

      * when ``rz_item_id`` is unknown;
      * when the remote snapshot lacks the item (nothing to compare);
      * when the remote stock already equals the desired value.

    ``commercial_hash`` is intentionally the listing's STORED value: for a
    content-blocked product we must not claim a fresh full commercial sync —
    the stock correction is recorded, while content stays unsynchronized.

    Returns True when a stock-only operation was enqueued.
    """
    rz_str = str(listing.get("rz_item_id") or "").strip()
    if not rz_str:
        return False
    desired = _desired_stock_from_product(product, ready=ready)
    remote_info = (ctx.get("remote_rz_map") or {}).get(rz_str)
    if remote_info is None:
        return False
    remote_stock = remote_info.get("stock_quantity")
    if remote_stock is None:
        return False
    if int(remote_stock) == int(desired):
        # The marketplace already has the desired quantity.  That is a
        # confirmed sync: record it so the listing is not selected again,
        # and do not send another request.  The product version is the one
        # this desired quantity was computed from.
        confirm_listing_stock_if_possible(
            ctx, listing.get("id"), product.get("updated_at"))
        return False
    _enqueue_commercial(
        ctx, listing["id"], int(rz_str),
        product.get("sku") or "",
        0.0,  # price is NOT part of a stock-only reconciliation
        desired, listing.get("commercial_hash"),
        need_stock=True,
        need_price=False,
        stock_as_of=product.get("updated_at"),
    )
    return True


def _persist_resolved_rz_item_id(ctx: dict, listing: dict) -> None:
    """Best-effort, idempotent backfill of a legacy listing's rz_item_id.

    Legacy listings may only store the Rozetka internal ``item_id`` in
    ``external_id`` (``rz_item_id`` was added later).  Resolve
    ``external_id -> rz_item_id`` purely from the already-loaded bulk
    /goods/all maps — NO extra HTTP.  This must happen BEFORE content
    validation can skip the product, so that stock reconciliation does not
    depend on content validation.

    Never overwrites an existing ``rz_item_id``; never creates a listing;
    failures are logged so a missing identifier stays observable.
    """
    if listing.get("rz_item_id"):
        return  # existing identifier — keep it untouched
    ext = str(listing.get("external_id") or "").strip()
    if not ext:
        return
    bulk_item_map = ctx.get("bulk_item_map")
    bulk_rz_map = ctx.get("bulk_rz_map")
    bulk_article_map = ctx.get("bulk_article_map")
    # Bulk maps exist only when the paginated GET /goods/all succeeded;
    # empty maps are valid (they simply contain no matches).
    if bulk_item_map is None or bulk_rz_map is None or bulk_article_map is None:
        return
    try:
        refs = ctx["adapter"].resolve_from_bulk_maps(
            ext, "", bulk_item_map, bulk_rz_map, bulk_article_map)
    except Exception as exc:
        logger.warning(
            "rz_item_id backfill failed for listing_id=%s external_id=%s: %s",
            listing["id"], ext, exc)
        return
    new_rz = refs.get("rz_item_id")
    if new_rz is None:
        logger.info(
            "rz_item_id not found in bulk maps: listing_id=%s external_id=%s",
            listing["id"], ext)
        return
    ctx["cur"].execute(
        "UPDATE channel_listings SET rz_item_id=%s, updated_at=NOW() "
        "WHERE id=%s AND rz_item_id IS NULL",
        (str(new_rz), listing["id"]),
    )
    listing["rz_item_id"] = str(new_rz)


def apply_product_result(progress: dict, status: str) -> str:
    """Accumulate one product outcome into the run progress; returns the
    log word (uk).

    Counters: created / updated / unchanged / not_exported (validation
    skips) / failed.  `skipped` is kept as the legacy COMBINED counter
    (unchanged + not_exported) for the existing sync_runs.skipped_count
    column and list statistics.
    """
    if status == "created":
        progress["created"] += 1
        return "створено"
    if status == "updated":
        progress["updated"] += 1
        return "оновлено"
    if status == "unchanged":
        progress["unchanged"] += 1
        progress["skipped"] += 1
        return "без змін"
    if status == "skipped":
        progress["not_exported"] += 1
        progress["skipped"] += 1
        return "пропущено"
    progress["failed"] += 1
    progress["errors"] += 1
    return "ПОМИЛКА"

def final_run_status(cancelled: bool, failed: int, skipped: int) -> str:
    """Run-level status once the worker finished (or was interrupted).

    SUCCESS   — every selected product was exported (no validation skips,
                no failures); hash-identical 'unchanged' re-exports count
                as success;
    PARTIAL   — the worker completed normally but >=1 product was NOT
                exported (validation skip or per-product push failure);
    FAILED    — the worker itself crashed (set in run_export's except block;
                never returned here);
    CANCELLED — user requested cancellation (preserved existing semantics).
    """
    if cancelled:
        return "CANCELLED"
    return "SUCCEEDED" if failed == 0 and skipped == 0 else "PARTIAL"

def final_export_status(failed: int, not_exported: int) -> str:
    """Normal-completion variant used by the worker loop (never CANCELLED —
    cancellation is handled by the caller)."""
    return final_run_status(cancelled=False, failed=failed,
                            skipped=not_exported)

def compute_listing_hashes(resolver, product: dict, transformed: dict,
                           public_base_url) -> tuple[str, str]:
    """(content_hash, commercial_hash) for what WILL be sent.

    Content reuses validation.compute_content_hash; the commercial axis
    uses the SETTINGS-APPLIED price so a markup change alone triggers a
    price update on the next run.

    `stock_status` is part of the commercial hash so that a product
    flipping in_stock → out_of_stock (or back) changes the hash even when
    stock_qty stays 0 — this drives the Rozetka stock_quantity update
    (10 → 0 → 10) on subsequent exports.

    The resolved ``producer_id`` from ``transformed`` is folded into the
    content hash so that a brand change (or a producer-resolver change)
    triggers a content update in Rozetka.
    """
    from app.channels.validation import (
        _get_external_category_id,
        compute_content_hash,
    )

    ext_cat_id = _get_external_category_id(resolver, product)
    content_hash = compute_content_hash(product, resolver, ext_cat_id,
                                        public_base_url)
    # Fold the resolved producer ID into the hash so that producer changes
    # (including the fix from id=0 to a real ID) trigger a content update.
    producer_id = transformed.get("producer_id", 0)
    producer_id_str = str(producer_id) if producer_id else ""
    content_hash = hashlib.sha256(
        (content_hash + producer_id_str).encode("utf-8")
    ).hexdigest()
    # The commercial hash MUST reflect the FINAL stock value that will be
    # sent to Rozetka, not just the raw supplier fields.  A publication
    # status change (PUBLISHED ↔ HIDDEN) forces the final value to 0 even
    # when `stock_qty` / `stock_status` stay identical — if it were missing
    # from the hash, the export would report such a product as "unchanged"
    # and would never de-activate/re-activate its Rozetka listing (the root
    # cause of HIDDEN products staying "в наявності" on the marketplace).
    commercial_raw = json.dumps({
        "price": transformed.get("export_price"),
        "stock_qty": transformed.get("stock_qty"),
        "stock_status": transformed.get("stock_status"),
        "currency": transformed.get("currency"),
        "product_status": transformed.get("product_status"),
        "stock_quantity": rozetka_stock_quantity(transformed),
    }, sort_keys=True, ensure_ascii=False, default=str)
    return content_hash, hashlib.sha256(commercial_raw.encode()).hexdigest()

def _desired_export_price(product: dict, transformed: dict) -> int:
    """Desired Rozetka price as integer UAH (rounding, no decimal)."""
    raw = transformed.get("export_price")
    if raw is not None:
        return int(round(float(raw)))
    p = product.get("price") or 0
    return int(round(float(p) / 100))


def _build_desired_state(product: dict, transformed: dict) -> dict:
    """Canonical desired local state for field-level reconciliation.

    Fields available from the Rozetka bulk snapshot without per-product API
    calls.  Description, params (attributes) and SEO fields are NOT included
    — those remain hash-based only (current exporter).
    """
    return {
        "stock_quantity": rozetka_stock_quantity(transformed),
        "price": _desired_export_price(product, transformed),
        "name": (transformed.get("title") or "").strip(),
        "producer": (transformed.get("producer_title") or "").strip(),
        "category": str(transformed.get("external_category_id") or ""),
    }


def _reconcile_remote_drift(remote_info: dict, desired: dict) -> set:
    """Compare desired vs. remote state for comparably available fields.

    Returns a set of field names that differ:
      {"stock", "price", "name", "producer", "category", ...}
    Empty set means no drift.
    """
    drifts: set = set()

    r_stock = remote_info.get("stock_quantity")
    if r_stock is not None:
        if int(r_stock) != desired["stock_quantity"]:
            drifts.add("stock")

    r_price = remote_info.get("price")
    if r_price is not None:
        if int(r_price) != desired["price"]:
            drifts.add("price")

    r_name = (remote_info.get("name") or "").strip()
    d_name = desired["name"]
    if r_name and d_name and r_name != d_name:
        drifts.add("name")

    r_prod = remote_info.get("rz_producer")
    d_prod = desired["producer"]
    if isinstance(r_prod, dict):
        p_title = (r_prod.get("title") or "").strip()
        if p_title and d_prod and p_title != d_prod:
            drifts.add("producer")

    r_cat = remote_info.get("rz_category")
    d_cat = desired["category"]
    if isinstance(r_cat, dict):
        c_id = str(r_cat.get("id") or "")
        if c_id and d_cat and c_id != d_cat:
            drifts.add("category")

    return drifts
def reconcile_stale_runs(cur) -> int:
    """Mark orphaned QUEUED/RUNNING export runs as PARTIAL (restart safety)."""
    cur.execute(
        f"""UPDATE sync_runs
            SET status='PARTIAL', finished_at=NOW(), updated_at=NOW(),
                heartbeat_at=NOW()
            WHERE run_type='{RUN_TYPE}'
              AND status IN ('QUEUED','RUNNING')
              AND (heartbeat_at IS NULL
                   OR heartbeat_at < NOW()
                      - interval '{STALE_RUN_MINUTES} minutes')
            RETURNING id""")
    marked = len(cur.fetchall())
    # Listing rows are not updated here.  This function is also called from
    # history and status reads; opening those pages must not change SYNCING
    # listings.  The export worker releases them when a run actually starts.
    return marked

# Freshness predicate for a RUNNING export run — the SINGLE definition shared
# by the cancel endpoint and the stale-run reconciler.  The comparison is done
# inside PostgreSQL on purpose: heartbeat_at is written with the DB clock
# (NOW()) and the API process may run in another timezone (the backend
# container runs in UTC while PostgreSQL uses the host timezone), so a
# Python-side datetime comparison would be off by hours.
HEARTBEAT_FRESH_SQL = (
    "(heartbeat_at IS NOT NULL"
    f" AND heartbeat_at > NOW() - interval '{STALE_RUN_MINUTES} minutes')"
)

def reconcile_stale_runs_and_commit(conn, cur) -> int:
    """Best-effort stale-run reconciliation for READ endpoints.

    Marks orphaned QUEUED/RUNNING export runs as PARTIAL using the exact same
    ``reconcile_stale_runs`` rule, so status/history reads never keep showing a
    phantom RUNNING run whose worker died (e.g. the backend container was
    recreated while a manual export ran in its worker thread).

    Never raises and never leaves an open transaction: read endpoints must
    stay available even when the cleanup cannot run.
    """
    try:
        marked = reconcile_stale_runs(cur)
        if not getattr(conn, "autocommit", False):
            conn.commit()
        return marked
    except Exception:
        logger.warning("Stale export-run reconciliation failed", exc_info=True)
        try:
            conn.rollback()
        except Exception:
            pass
        return 0

def start_export_run(channel_id: int, product_ids: list[int],
                     public_base_url,
                     user_id: Optional[int] = None) -> int:
    """Create a QUEUED export run after reconciling stale ones.

    Uses a transaction-level pg_try_advisory_xact_lock to serialise the
    SELECT+INSERT so two concurrent requests cannot both create QUEUED runs.

    `product_ids` are resolved SERVER-SIDE by the API layer before this call.
    Raises ExportRunBusy when an export is already queued/running for the
    channel and ExportSelectionEmpty on an empty selection.
    """
    if not product_ids:
        raise ExportSelectionEmpty("Виберіть хоча б один товар для експорту")

    conn = psycopg2.connect(DB)
    cur = None
    try:
        # Phase 1 — reconcile stale runs (autocommit, separate transaction)
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            reconcile_stale_runs(cur)
        except Exception:
            pass

        # Phase 2 — atomic channel lock + check + insert
        conn.autocommit = False
        cur.execute("BEGIN")
        try:
            # pg_try_advisory_xact_lock returns true iff the lock was
            # acquired.  It is auto-released at COMMIT or ROLLBACK.
            cur.execute(
                "SELECT pg_try_advisory_xact_lock(%s)", (channel_id,))
            row = cur.fetchone()
            if not row or not row.get("pg_try_advisory_xact_lock"):
                raise ExportRunBusy(
                    "Експорт на Rozetka вже виконується. "
                    "Дочекайтесь завершення.")

            cur.execute(
                "SELECT count(*) AS c FROM sync_runs WHERE channel_id=%s"
                f" AND run_type='{RUN_TYPE}' AND status IN ('QUEUED','RUNNING')",
                (channel_id,),
            )
            if cur.fetchone()["c"]:
                raise ExportRunBusy(
                    "Експорт на Rozetka вже виконується. "
                    "Дочекайтесь завершення.")

            cur.execute(
                f"""INSERT INTO sync_runs
                    (channel_id, run_type, status, total_count, processed_count,
                     progress_json, heartbeat_at, triggered_by_user_id,
                     started_at, created_at, updated_at)
                    VALUES (%s, '{RUN_TYPE}', 'QUEUED', %s, 0, %s, NOW(), %s,
                            NOW(), NOW(), NOW())
                    RETURNING id""",
                (channel_id, len(product_ids),
                 json.dumps({"public_base_url": public_base_url,
                             "logs": [], "results": [], "errors": 0}),
                 user_id),
            )
            run_id = cur.fetchone()["id"]
            conn.commit()
            cur.close()
            return run_id
        except ExportRunBusy:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
    finally:
        try:
            if cur is not None:
                cur.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
def get_export_run_status(cur, channel_id: int, run_id: int) -> Optional[dict]:
    """UI-friendly status of one export run (polled by the frontend)."""
    cur.execute(
        f"SELECT * FROM sync_runs WHERE id=%s AND channel_id=%s"
        f" AND run_type='{RUN_TYPE}'",
        (run_id, channel_id),
    )
    run = cur.fetchone()
    if not run:
        return None

    progress: dict = {}
    if run.get("progress_json"):
        try:
            progress = json.loads(run["progress_json"]) or {}
        except (ValueError, TypeError):
            progress = {}
    if not isinstance(progress, dict):
        progress = {}

    results = progress.get("results") or []
    failed_results = [r for r in results if r.get("status") == "failed"]
    skipped_results = [r for r in results if r.get("status") == "skipped"]

    started_at = run.get("started_at")
    finished_at = run.get("finished_at")
    duration = None
    if started_at:
        delta = (finished_at or datetime.now()) - started_at
        duration = max(0, round(delta.total_seconds()))

    return {
        "run_id": run["id"],
        "status": run.get("status"),
        # existing SyncRunStatus values mapped onto UI states 1:1
        "ui_status": {
            "QUEUED": "queued", "RUNNING": "running",
            "SUCCEEDED": "completed", "PARTIAL": "completed_with_errors",
            "FAILED": "failed", "CANCELLED": "cancelled",
        }.get(run.get("status"), str(run.get("status")).lower()),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration,
        "progress": {
            "total": int(run.get("total_count") or 0),
            "processed": int(run.get("processed_count") or 0),
            "created": int(run.get("created_count") or 0),
            "updated": int(run.get("updated_count") or 0),
            "failed": int(run.get("failed_count") or 0),
            "skipped": int(run.get("skipped_count") or 0),
            # hash-identical re-exports (subset of skipped_count, kept
            # separate since the status fix; 0 on pre-fix runs)
            "unchanged": int(progress.get("unchanged") or 0),
            # validation-skip count (subset of skipped_count, kept
            # separate since the status fix; 0 on pre-fix runs)
            "not_exported": int(progress.get("not_exported") or 0),
        },
        "current_operation": progress.get("current_operation")
                             or run.get("current_stage"),
        "errors": [r.get("error") or "" for r in failed_results][:20],
        "skipped_sample": skipped_results[:5],
        "logs": (progress.get("logs") or [])[-50:],
    }

# ── per-product pipeline ─────────────────────────────────────────────────────

def _summarize_validation_issues(error_issues: list,
                                 external_category_id) -> dict:
    """Structured view of blocking validation issues for the history UI.

    Groups MISSING_ATTRIBUTE_MAPPING / MISSING_ATTRIBUTE_VALUE_MAPPING into
    actionable lists (attribute/value mapping navigation); everything else
    goes to `other`.  The raw `reason` string is kept alongside unchanged —
    this summary is additive, never a replacement.
    """
    from app.channels.validation import (
        ISSUE_MISSING_ATTRIBUTE_MAPPING,
        ISSUE_MISSING_ATTRIBUTE_VALUE_MAPPING,
    )
    missing_attrs: list[dict] = []
    missing_values: list[dict] = []
    other: list[dict] = []
    for issue in error_issues:
        code = issue.get("code")
        details = issue.get("details") or {}
        if code == ISSUE_MISSING_ATTRIBUTE_MAPPING:
            missing_attrs.append({
                "attribute_id": details.get("attribute_id"),
                "attribute_name": details.get("attribute_name"),
            })
        elif code == ISSUE_MISSING_ATTRIBUTE_VALUE_MAPPING:
            missing_values.append({
                "attribute_id": details.get("attribute_id"),
                "attribute_name": details.get("attribute_name"),
                "attribute_value_id": details.get("attribute_value_id"),
                "value_name": details.get("value_name"),
            })
        else:
            other.append({"code": code, "message": issue.get("message", "")})
    return {
        "total": len(error_issues),
        "missing_attribute_mappings": missing_attrs,
        "missing_value_mappings": missing_values,
        "other": other,
        "external_category_id": (str(external_category_id)
                                 if external_category_id else None),
    }

def _load_attr_specs(cur, channel_id: int, ext_cat_id,
                     external_attr_ids: list) -> dict:
    """{external_attribute_id: {name, type}} from the local taxonomy —
    required for the documented params.type of every characteristic."""
    if not external_attr_ids:
        return {}
    specs: dict = {}
    cur.execute(
        """SELECT external_id, name, param_type
           FROM channel_external_attributes
           WHERE channel_id=%s AND category_external_id=%s
             AND external_id = ANY(%s)""",
        (channel_id, str(ext_cat_id), [str(x) for x in external_attr_ids]),
    )
    for r in cur.fetchall():
        specs[str(r["external_id"])] = {"name": r["name"],
                                        "type": r["param_type"]}
    return specs

def build_payload_create(transformed: dict, attr_specs: dict,
                         producer_id: int = 0) -> dict:
    """Wrapper around rozetka.payload.build_create_payload."""
    from app.channels.rozetka.payload import build_create_payload
    payload, _warnings = build_create_payload(transformed, attr_specs,
                                              producer_id=producer_id)
    return payload

def build_payload_update(refs: dict, transformed: dict, attr_specs: dict,
                         include_category: bool = False,
                         producer_id: int = 0) -> dict:
    """One item for PUT /items-create/mass-update-basic-data."""
    from app.channels.rozetka.payload import build_basic_data_item
    item, _warnings = build_basic_data_item(
        {"item_id": refs.get("item_id"), "rz_item_id": refs.get("rz_item_id")},
        transformed, attr_specs, include_category=include_category,
        producer_id=producer_id)
    return item

def resolve_producer_for_export(ctx: dict, transformed: dict) -> None:
    """Resolve the Rozetka producer for one product into ``transformed``.

    Business rule (identical for CREATE and UPDATE operations):

    * product has no producer/brand          -> "Без бренда" (id 581286);
    * brand exists but is unknown to Rozetka -> "Без бренда" (id 581286);
    * brand is known to Rozetka              -> the real Rozetka producer id.

    ``producer_id=0`` must never result from the missing/unknown-producer
    cases: on UPDATE the Rozetka API silently ignores ``id: 0`` and the
    previous behaviour blocked the product with PRODUCER_NOT_FOUND.

    Results are cached per brand in ``ctx["_producer_map"]`` (value is a
    ``(producer_id, producer_title)`` tuple), so each brand triggers at most
    one producer-dictionary lookup per export run.

    A producer-dictionary API *failure* is an infrastructure problem, not a
    dictionary fact: it is NOT cached and leaves ``producer_id=0`` with the
    real brand title.  On CREATE that still proceeds (Rozetka creates the
    producer on the fly); on UPDATE it hits the explicit PRODUCER_NOT_FOUND
    guard, which accurately reports the failed lookup.
    """
    from app.channels.rozetka.payload import (
        ROZETKA_NO_BRAND_PRODUCER_ID,
        ROZETKA_NO_BRAND_PRODUCER_TITLE,
    )

    brand_name = (transformed.get("brand") or "").strip()
    if not brand_name:
        # Case B — missing producer/brand -> "Без бренда".
        transformed["producer_id"] = ROZETKA_NO_BRAND_PRODUCER_ID
        transformed["producer_title"] = ROZETKA_NO_BRAND_PRODUCER_TITLE
        return

    producer_map = ctx.setdefault("_producer_map", {})
    cached = producer_map.get(brand_name)
    if cached is not None:
        transformed["producer_id"] = cached[0]
        transformed["producer_title"] = cached[1]
        return

    adapter: RozetkaAdapter = ctx["adapter"]
    producer_id = 0
    producer_title = brand_name
    try:
        found = adapter._client.search_producers(title=brand_name) or []
    except Exception as exc:
        logger.info("Producer lookup failed for '%s': %s", brand_name, exc)
        found = None
    if found is None:
        # API failure — see docstring: keep id=0 + real title, not cached.
        pass
    else:
        # Prefer an exact title match among the search hits (the dictionary
        # search may return partial matches); keep the previous behaviour of
        # taking the first hit when there is no exact one.
        chosen = next(
            (p for p in found
             if (p.get("title") or "").strip().lower() == brand_name.lower()),
            found[0] if found else None,
        )
        if chosen and chosen.get("id"):
            # Case A — known producer -> real Rozetka producer ID.
            producer_id = int(chosen["id"])
        else:
            # Case C — unknown producer -> "Без бренда" (cached dictionary
            # fact, identical for CREATE and UPDATE).
            producer_title = ROZETKA_NO_BRAND_PRODUCER_TITLE
            producer_id = ROZETKA_NO_BRAND_PRODUCER_ID
        producer_map[brand_name] = (producer_id, producer_title)
    transformed["producer_id"] = producer_id
    transformed["producer_title"] = producer_title

def _validate_with_ctx(ctx: dict, product_id: int) -> dict:
    """validate_product on the caller's cursor with the shared settings.

    Uses the export-run-level resolver (loaded once, not per product)
    and the cached channel_id so neither is re-queried from the DB.
    """
    from app.channels.validation import _validate
    result = _validate(ctx["cur"], product_id, ctx["code"],
                     ctx["public_base_url"], export_settings=ctx["settings"],
                     resolver=ctx.get("resolver"),
                     channel_id=ctx.get("channel_id"))
    return result

def _process_product(ctx: dict, product_id: int) -> dict:
    """Full server-side pipeline for ONE product.  Never raises.

    Returns {product_id, sku, status, operation?, external_id?, error?}.
    Blocking validation failures -> 'skipped' with reasons; idempotent
    re-exports (hashes unchanged + external_id stored) -> 'unchanged'.
    """

    try:
        return _process_product_inner(ctx, product_id)
    finally:
        pass

def _process_product_inner(ctx: dict, product_id: int) -> dict:
    """Inner body of _process_product; returns result dict."""
    # ── 1. Upsert listing ───────────────────────────────────────────────
    listing = upsert_listing_pending(ctx["cur"], ctx["channel_id"], product_id)

    # Stock reconciliation must work even for content-validation-blocked
    # products.  Legacy item_id-only listings first need their rz_item_id
    # backfilled from the already-loaded bulk /goods/all maps — do this
    # BEFORE any 'skipped' return so resolution is never skipped.
    if listing.get("external_id") and not listing.get("rz_item_id"):
        _persist_resolved_rz_item_id(ctx, listing)

    # ── 2. Validation (includes _load_product_data) ─────────────────────
    validation = _validate_with_ctx(ctx, product_id)
    issues = validation.get("issues", [])
    error_issues = [i for i in issues if i.get("severity") == "error"]
    if not validation.get("ready"):
        store_validation_issues(ctx["cur"], listing["id"], issues)
        reason = "; ".join(i.get("message", "") for i in error_issues)[:500]
        v_sku = validation.get("sku") or ""
        v_name = validation.get("name") or ""
        v_cat = validation.get("external_category_id")

        # If the product failed validation because it is HIDDEN/not published
        # BUT it was previously exported to Rozetka, we must still sync the
        # deactivation — proceed to the UPDATE path below so the existing
        # Rozetka listing gets updated with stock=0.
        has_hidden_issue = any(
            i.get("code") == "PRODUCT_NOT_PUBLISHED" for i in error_issues
        )
        if not (listing.get("external_id") and has_hidden_issue
                and len(error_issues) == 1):
            # Content validation blocks the CONTENT sync, but stock
            # reconciliation must still run (HIDDEN / out_of_stock / actual
            # stock drift) — a locally-unavailable product must stop being
            # purchasable on Rozetka.  Content blockers (PRODUCT_NOT_PUBLISHED,
            # DUPLICATE_EXTERNAL_PARAM, invalid params, …) do not gate stock.
            # The validation verdict decides the desired stock (any failed
            # mandatory criterion → 0, see _desired_stock_from_product).
            # product_data is None only when the product row itself could not
            # be loaded (PRODUCT_NOT_FOUND / incomplete data) — that is NOT a
            # confirmed absence, so no update is enqueued in that case.
            block_product = validation.get("product_data")
            enqueued = False
            if block_product is not None:
                enqueued = _reconcile_stock_only(
                    ctx, listing, block_product,
                    ready=validation.get("ready", False))
            if not enqueued:
                # Nothing was queued and the remote was not confirmed.
                # Leave the attempt observable and keep the obligation.
                release_unconfirmed_if_possible(ctx, listing.get("id"))
            return {"product_id": product_id, "sku": v_sku, "name": v_name,
                    "status": "skipped", "reason": reason,
                    "issues": _summarize_validation_issues(error_issues, v_cat)}

    # Validation passed (ready=True) OR the product has an existing Rozetka
    # listing and is HIDDEN (proceeding to update with stock=0).
    # Clear any stale validation issues from a previous failed export attempt.
    store_validation_issues(ctx["cur"], listing["id"], [])

    # Use product data already loaded by _validate() — avoids a second
    # round of 4 SELECTs per product (the single-product persist path).
    # When validation returned early (PRODUCT_NOT_FOUND) product_data is
    # absent and we handle that below.
    product = validation.get("product_data")
    if product is None:
        finish_listing_error(ctx["cur"], listing["id"], "validation",
                             f"Товар {product_id} не знайдено")
        return {"product_id": product_id, "sku": "", "status": "skipped",
                "reason": "Товар не знайдено"}
    sku = product.get("sku") or ""

    # ── 3. Transform / category resolution / producer / pricing ────────
    from app.channels.validation import (
        _build_transform_payload,
        _get_external_category_id,
    )
    ext_cat_id = _get_external_category_id(ctx["resolver"], product)
    transformed = _build_transform_payload(product, ctx["resolver"],
                                           ext_cat_id, ctx["public_base_url"])
    transformed["stock_as_of"] = product.get("updated_at")

    # Store ext_cat_id in transformed for pricing function
    if ext_cat_id:
        transformed["external_category_id"] = str(ext_cat_id)

    # ── Resolve producer ID (Rozetka producer dictionary) ─────────────────
    # The resolved ID is stored in transformed["producer_id"] so that:
    #   a) the content hash includes it → brand changes trigger updates;
    #   b) _push_product_ops can use it directly.
    # Business rule: missing brand OR brand unknown to Rozetka resolves to
    # "Без бренда" (id 581286) — identical for CREATE and UPDATE.  See
    # resolve_producer_for_export for the full semantics.
    resolve_producer_for_export(ctx, transformed)

    # ── Apply channel-specific commission pricing ──────────────────────────
    # products.price already contains the business markup from import.
    # For the channel export we must NOT apply an additional global business
    # markup.  Instead: if a category commission rule exists (Rozetka or
    # Prom.ua rules, selected by channel code), apply commission compensation
    # only (price / (1 - commission)); otherwise fall back to the configured
    # default markup.
    pricing_resolver = ctx.get("pricing_resolver")
    brand = None
    if product.get("brand") and isinstance(product["brand"], dict):
        brand = product["brand"].get("name")
    apply_channel_export_settings(
        transformed, ctx["settings"], pricing_resolver, ctx["code"], brand)

    content_hash, commercial_hash = compute_listing_hashes(
        ctx["resolver"], product, transformed, ctx["public_base_url"])

    # ── Separate content vs commercial change detection ─────────────────
    # Products without rz_item_id cannot receive commercial updates.
    # Their content_hash alone determines whether a content push is needed.
    # The old code compared both hashes unconditionally, which meant a NULL
    # commercial_hash (set when rz_item_id is absent) caused *every* export
    # to re-push identical content — inflating the "updated" counter and
    # wasting API calls.
    content_matches = (bool(listing.get("content_hash"))
                       and listing["content_hash"] == content_hash)
    listing_has_rz = bool(listing.get("rz_item_id"))
    commercial_matches = (bool(listing.get("commercial_hash"))
                          and listing["commercial_hash"] == commercial_hash)

    if (content_matches
            and (commercial_matches or not listing_has_rz)
            and bool(listing.get("external_id"))):

        # ── Field-level desired-vs-actual reconciliation ──────────────────
        # Hashes match, but the remote Rozetka state may have diverged
        # (auto-stock override, manual price change, etc).  Compare every
        # field available from the bulk snapshot without per-product GETs.
        # Non-comparable fields (description, params) remain hash-only.
        remote_drift_fields: set = set()
        remote_stock_matches = False
        if listing_has_rz and listing.get("rz_item_id"):
            remote_rz_map: dict = ctx.get("remote_rz_map", {})
            remote_info = remote_rz_map.get(listing["rz_item_id"])
            if remote_info is not None:
                desired_state = _build_desired_state(product, transformed)
                remote_drift_fields = _reconcile_remote_drift(
                    remote_info, desired_state)
                remote_stock_matches = "stock" not in remote_drift_fields

        needs_commercial = bool(
            {"stock", "price"} & remote_drift_fields)
        needs_content = bool(
            {"name", "producer", "category"} & remote_drift_fields)

        # Content drift (name/producer/category) requires the existing
        # content-update path (PUT /items-create/mass-update-basic-data).
        # Force content_matches to False so the product reaches
        # _resolve_and_push, which performs the content API call and
        # possibly enqueues a commercial batch for stock/price too.
        if needs_content:
            content_matches = False

        # ── Re-resolve rz_item_id if external_id is still an item_id ──
        # After CREATE, Rozetka may not have assigned an rz_item_id yet.
        # Once moderation finishes, rz_item_id becomes available.  If we
        # only have item_id, try to discover rz_item_id here so that
        # subsequent stock/price updates can use the correct reference.
        # This is non-fatal: on failure we keep the existing state.
        try:
            # Bulk resolve (local dict lookup) when maps are available
            bulk_item_map = ctx.get("bulk_item_map")
            bulk_rz_map = ctx.get("bulk_rz_map")
            bulk_article_map = ctx.get("bulk_article_map")
            if bulk_item_map and bulk_rz_map is not None and bulk_article_map:
                refs = ctx["adapter"].resolve_from_bulk_maps(
                    str(listing.get("external_id") or ""),
                    listing.get("sku") or "",
                    bulk_item_map,
                    bulk_rz_map,
                    bulk_article_map,
                )

            # Fall back to HTTP when bulk maps miss or are absent
            if not refs:
                refs = ctx["adapter"].resolve_external_ref(
                    {"external_id": listing.get("external_id")})
            if refs and refs.get("rz_item_id"):
                new_rz = str(refs["rz_item_id"])
                if new_rz != listing.get("external_id"):
                    finish_listing_ok(ctx["cur"], listing, new_rz,
                                      content_hash, commercial_hash, None,
                                      rz_item_id=new_rz)
                    store_validation_issues(ctx["cur"], listing["id"], [])
                    if needs_commercial:
                        s = _build_desired_state(product, transformed)
                        _enqueue_commercial(
                            ctx, listing["id"], int(new_rz), sku,
                            float(transformed.get("export_price") or 0),
                            s["stock_quantity"],
                            commercial_hash,
                            need_stock=("stock" in remote_drift_fields),
                            need_price=("price" in remote_drift_fields),
                            stock_as_of=product.get("updated_at"),
                        )
                        return {"product_id": product_id, "sku": sku,
                                "status": "updated",
                                "operation": "reconcile_commercial"}
                    if remote_stock_matches:
                        confirm_listing_stock_if_possible(
                            ctx, listing.get("id"), product.get("updated_at"))
                    return {"product_id": product_id, "sku": sku,
                            "status": "unchanged",
                            "operation": "none",
                            "rz_item_id_updated": True}
                elif not listing.get("rz_item_id"):
                    # rz_item_id matches external_id (already correct), but
                    # the rz_item_id column is still NULL (legacy record).
                    # Persist it now to enable future stock updates.
                    ctx["cur"].execute(
                        "UPDATE channel_listings SET rz_item_id=%s, updated_at=NOW() WHERE id=%s",
                        (new_rz, listing["id"]),
                    )
                    listing["rz_item_id"] = new_rz
        except Exception as exc:
            logger.info("rz_item_id re-resolution failed for product %s: %s",
                        product_id, exc)
        finish_listing_ok(ctx["cur"], listing, listing.get("external_id"),
                          content_hash, commercial_hash, None,
                          rz_item_id=listing.get("rz_item_id"))
        store_validation_issues(ctx["cur"], listing["id"], [])
        if needs_commercial:
            rz_id_str = listing.get("rz_item_id")
            if rz_id_str:
                s = _build_desired_state(product, transformed)
                _enqueue_commercial(
                    ctx, listing["id"], int(rz_id_str), sku,
                    float(transformed.get("export_price") or 0),
                    s["stock_quantity"],
                    commercial_hash,
                    need_stock=("stock" in remote_drift_fields),
                    need_price=("price" in remote_drift_fields),
                    stock_as_of=product.get("updated_at"),
                )
                return {"product_id": product_id, "sku": sku,
                        "status": "updated",
                        "operation": "reconcile_commercial"}
        if remote_stock_matches:
            confirm_listing_stock_if_possible(
                ctx, listing.get("id"), product.get("updated_at"))
        return {"product_id": product_id, "sku": sku, "status": "unchanged",
                "operation": "none"}
        return {"product_id": product_id, "sku": sku, "status": "unchanged",
                "operation": "none"}

    # ── 4. Resolve & push (includes API calls) ─────────────────────────
    result = _resolve_and_push(ctx, listing, product_id, sku, ext_cat_id,
                             transformed, content_hash, commercial_hash)
    return result

def _resolve_and_push(ctx: dict, listing: dict, product_id: int, sku: str,
                      ext_cat_id, transformed: dict, content_hash: str,
                      commercial_hash: str) -> dict:
    """Resolve server-side ids, choose create/update, execute pushes."""
    adapter: RozetkaAdapter = ctx["adapter"]

    refs: dict = {}
    if listing.get("external_id"):
        try:
            # Bulk resolve (local dict lookup) when maps are available
            bulk_item_map = ctx.get("bulk_item_map")
            bulk_rz_map = ctx.get("bulk_rz_map")
            bulk_article_map = ctx.get("bulk_article_map")
            if bulk_item_map and bulk_rz_map is not None and bulk_article_map:
                refs = adapter.resolve_from_bulk_maps(
                    str(listing.get("external_id") or ""),
                    listing.get("sku") or "",
                    bulk_item_map,
                    bulk_rz_map,
                    bulk_article_map,
                )

            # Fall back to HTTP when bulk maps miss or are absent
            if not refs:
                refs = adapter.resolve_external_ref(
                    {"external_id": listing.get("external_id")}) or {}
        except Exception as exc:
            logger.info("details lookup failed for product %s: %s",
                        product_id, exc)
            refs = {}

    adopted = False
    if not refs and sku:
        # Documented /goods/all?article= search adopts legacy items once;
        # found official ids are then kept server-side.
        found = adapter._client.find_item_by_article(sku)
        if found:
            refs = {"item_id": found.get("item_id"),
                    "rz_item_id": found.get("rz_item_id")}
            adopted = True

    operation = "update" if refs else "create"

    attr_ids = [str(a.get("external_attribute_id"))
                for a in transformed.get("attributes") or []
                if a.get("external_attribute_id")]
    attr_specs = _load_attr_specs(ctx["cur"], ctx["channel_id"],
                                  str(ext_cat_id), attr_ids)

    result: dict = {"product_id": product_id, "sku": sku}
    price = transformed.get("export_price")
    stock_qty = rozetka_stock_quantity(transformed)

    # ── Persist newly discovered rz_item_id ───────────────────────────────
    # Even when the export later fails (content/commercial push), the
    # identifier is an independent fact about the Rozetka listing and must
    # be saved.  A returned NULL never overwrites an existing value.
    new_rz = refs.get("rz_item_id")
    old_rz = listing.get("rz_item_id")
    if new_rz is not None and str(new_rz) != str(old_rz) if old_rz else True:
        ctx["cur"].execute(
            "UPDATE channel_listings SET rz_item_id=%s, updated_at=NOW() WHERE id=%s",
            (str(new_rz), listing["id"]),
        )
        listing["rz_item_id"] = str(new_rz)

    return _push_product_ops(ctx, adapter, operation, transformed,
                             attr_specs, refs, adopted, listing,
                             content_hash, commercial_hash, price,
                             stock_qty, sku, result)

def _build_empty_params_reason(result: dict, transformed: dict,
                                operation: str) -> str:
    """Build a detailed error message explaining why `params` is empty.

    Analyses transformed attributes to identify the root cause:
    - Attributes with no accepted mapping at all
    - Mapped attributes missing value mapping (for select/list types)
    - No internal attributes on product
    """
    ext_cat_id = (transformed.get("category") or {}).get("external_id", "?")
    internal_attrs = transformed.get("attributes", [])
    mapped_attrs = [
        a for a in internal_attrs if a.get("external_attribute_id")
    ]
    reasons = []

    if not internal_attrs:
        reasons.append("товар не має внутрішніх атрибутів")
    else:
        # Attributes with accepted mapping but missing value mapping
        for attr in mapped_attrs:
            if not attr.get("external_value_id"):
                name = (attr.get("external_attribute_name")
                        or str(attr.get("external_attribute_id", "?")))
                reasons.append(f"'{name}' без відповідності значення")
        # Attributes without any accepted mapping
        unmapped_count = len(internal_attrs) - len(mapped_attrs)
        if unmapped_count > 0:
            reasons.append(f"{unmapped_count} атрибут(ів) без відповідності")

    if not reasons:
        reasons.append("невідома причина")
    return (f"Категорія Rozetka ({ext_cat_id}) вимагає характеристики, але "
            f"товар має порожні params. Причини: {'; '.join(reasons)}")
def _push_product_ops(ctx: dict, adapter: RozetkaAdapter, operation: str,
                      transformed: dict, attr_specs: dict, refs: dict,
                      adopted: bool, listing: dict, content_hash: str,
                      commercial_hash: str, price, stock_qty: int,
                      sku: str, result: dict) -> dict:
    """Documented create / content / commercial operations; persists
    listing state.  Never raises — failure goes into `result`."""
    cur = ctx["cur"]
    created_now = False
    remote_status = None
    external_id = ""

    # ── Resolve the producer ID from transformed (resolved in _process_product) ──
    # The producer ID was already looked up in _process_product and stored in
    # transformed["producer_id"] / transformed["producer_title"].
    producer_title = transformed.get("producer_title", "").strip()
    producer_id = int(transformed.get("producer_id", 0) or 0)

    # ── Pre-API guard: Real producer ID required for UPDATE ─────────────
    # For UPDATE (mass-update-basic-data), `id: 0` is silently ignored by
    # Rozetka — the producer field is not updated.  If we can't resolve a
    # real producer ID and this is an UPDATE, block the product with a
    # clear error.  CREATE accepts `id: 0` (Rozetka creates on the fly).
    if operation != "create" and producer_id == 0:
        reason = f"Producer '{producer_title}' not found in Rozetka dictionary"
        store_validation_issues(ctx["cur"], listing["id"], [{
            "code": "PRODUCER_NOT_FOUND",
            "severity": "error",
            "message": f"Не знайдено виробника '{producer_title}' у словнику "
                       f"Rozetka — оновлення producer неможливе з id=0",
            "details": {"operation": operation, "producer_title": producer_title},
        }])
        finish_listing_error(ctx["cur"], listing["id"], "validation", reason)
        return {"product_id": result["product_id"], "sku": sku,
                "status": "skipped", "reason": reason, "operation": operation}

    # ── Payload building ─────────────────────────────────────────────────────
    # The payload ALWAYS carries the `params` field (possibly `[]`); both
    # builders below guarantee that contract.
    # ─────────────────────────────────────────────────────────────────────────
    if operation == "create":
        payload = build_payload_create(transformed, attr_specs,
                                       producer_id=producer_id)
    else:
        include_category = refs.get("rz_item_id") is None
        payload = build_payload_update(refs, transformed, attr_specs,
                                       include_category,
                                       producer_id=producer_id)

    # ── Final stock enforcement ──────────────────────────────────────────
    # `stock_qty` was computed by rozetka_stock_quantity() (the canonical
    # rule: non-PUBLISHED/HIDDEN -> 0, otherwise the normal calculated
    # stock).  The CREATE payload builder already runs the SAME canonical
    # rule, but we hard-enforce it here as the last word so NO later layer
    # can ever replace the publication-status override (0 for HIDDEN) with
    # the raw supplier stock.  Basic-data (UPDATE content) payloads carry no
    # stock field — their commercial state is pushed via update_price_stock
    # which already receives `stock_qty`.
    if isinstance(payload, dict) and "stock_quantity" in payload:
        payload["stock_quantity"] = stock_qty

    # ── Pre-API guard: Producer (brand) must be present and non-empty ──────
    producer = payload.get("producer") if isinstance(payload, dict) else None
    if not producer or not (producer.get("title") or "").strip():
        store_validation_issues(ctx["cur"], listing["id"], [{
            "code": "PRODUCER_MISSING",
            "severity": "error",
            "message": "Producer (brand) is required for Rozetka export — "
                       "товар не має виробника",
            "details": {"operation": operation},
        }])
        finish_listing_error(ctx["cur"], listing["id"], "validation",
                            "PRODUCER_MISSING")
        return {"product_id": result["product_id"], "sku": sku,
                "status": "skipped",
                "reason": "PRODUCER_MISSING: producer required",
                "operation": operation}

    # ── Pre-API guard: Empty params MUST NOT reach Rozetka API ──────────────
    if not payload.get("params"):
        store_validation_issues(ctx["cur"], listing["id"], [{
            "code": "EMPTY_PARAMS",
            "severity": "error",
            "message": _build_empty_params_reason(result, transformed, operation),
            "details": {"operation": operation},
        }])
        finish_listing_error(ctx["cur"], listing["id"], "validation",
                            f"EMPTY_PARAMS: params=[]")
        return {"product_id": result["product_id"], "sku": sku,
                "status": "skipped",
                "reason": "EMPTY_PARAMS: params=[]",
                "operation": operation}

    content_error = None
    try:
        if operation == "create":
            # payload already built above
            pushed = adapter.push_product({
                "operation": "create", "sku": sku, "payload": payload,
            })
            item_id = int(pushed["external_id"])
            rz_item_id = None
            try:
                details = adapter._client.get_item_details(item_id=item_id)  # timing via _profiled_get_details
            except Exception as exc:          # non-fatal best effort
                logger.info("details lookup after create failed: %s", exc)
                details = None
            if details and details.get("rz_item_id"):
                rz_item_id = int(details["rz_item_id"])
            refs = {"item_id": item_id, "rz_item_id": rz_item_id}
            external_id = str(item_id)
            # If rz_item_id was discovered post-CREATE, store it
            # immediately as a separate fact — independent of whether the
            # subsequent get_item_details succeeds later.
            if rz_item_id is not None:
                listing["rz_item_id"] = str(rz_item_id)
            created_now = True
        else:
            # payload already built above
            pushed = adapter.push_product({
                "operation": "update", "sku": sku, "payload": payload,
                "external_ref": {
                    "item_id": refs.get("item_id"),
                    "rz_item_id": refs.get("rz_item_id"),
                },
            })
            external_id = pushed["external_id"]
            created_now = adopted       # content refresh of a legacy item
    except Exception as exc:
        # A failed CONTENT update must NOT prevent the stock-only
        # reconciliation below: the batch flush runs independently and
        # availability has to be decoupled from content validation.
        content_error = exc

    # ── Commercial state — INDEPENDENT of the content result ─────────
    # A fresh CREATE already carries price & stock_quantity in its
    # documented body.  Updates (incl. adopted items) sync commercial state
    # explicitly because mass-update-basic-data has no price fields.
    commercial_warning = None
    if not created_now:
        # Use the resolved rz_item_id from this export, falling back to
        # a previously persisted value (e.g. from a post-CREATE lookup
        # or an earlier resolve_external_ref that succeeded).
        rz_for_stock = (refs.get("rz_item_id")
                        if refs.get("rz_item_id") is not None
                        else listing.get("rz_item_id"))
        if rz_for_stock is None:
            commercial_warning = ("Ціну/залишок не оновлено: товар ще не "
                                  "отримав rz_item_id від Rozetka")
            logger.info("%s sku=%s product_id=%s", commercial_warning,
                        sku, result["product_id"])
        else:
            # Validate rz_for_stock before int() — the string "None"
            # from a corrupted DB column or any other non-integer
            # value must never reach the batch enqueue.
            try:
                rz_valid = int(rz_for_stock)
            except (ValueError, TypeError):
                commercial_warning = ("Ціну/залишок не оновлено: "
                                      f"невалідний rz_item_id ({rz_for_stock!r})")
                logger.info("%s sku=%s product_id=%s", commercial_warning,
                            sku, result["product_id"])
            else:
                # Decide whether a price update is actually needed by
                # comparing the desired price with the bulk remote
                # snapshot.  When the remote price already matches, only
                # a stock item is sent, so Rozetka's (atypical-)price
                # validation can never block the stock update.
                need_price = True
                remote_info = (ctx.get("remote_rz_map") or {}).get(
                    str(rz_valid))
                if remote_info is not None:
                    remote_price = remote_info.get("price")
                    desired_price = int(round(float(price or 0)))
                    need_price = (remote_price is None
                                  or int(remote_price) != desired_price)
                _enqueue_commercial(
                    ctx, listing["id"], rz_valid, sku,
                    float(price or 0), stock_qty, commercial_hash,
                    need_stock=True,
                    need_price=need_price,
                    stock_as_of=transformed.get("stock_as_of"),
                )

    final_external = (str(refs.get("rz_item_id"))
                      if refs.get("rz_item_id") is not None
                      else str(refs.get("item_id") or external_id))
    # When a commercial update is enqueued for the batch flush, defer
    # writing the new commercial_hash — keep the old value so the next
    # export retries if the batch later fails.
    ch_to_write = commercial_hash if (
        created_now or ctx.get("_pending_commercial") is None
    ) else None

    if content_error is not None:
        etype, _retryable = ctx["classify"](content_error)
        message = str(content_error)[:2000]
        logger.warning("Export content failed product=%s sku=%s op=%s type=%s: %s",
                       result["product_id"], sku, operation, etype, message)
        finish_listing_error(cur, listing["id"], etype, message)
        result.update({"status": "failed", "operation": operation,
                       "error_type": etype, "error": message})
        if commercial_warning:
            result["warning"] = commercial_warning
        return result

    finish_listing_ok(cur, listing, final_external, content_hash,
                      ch_to_write, remote_status,
                      rz_item_id=listing.get("rz_item_id"))
    if created_now:
        # CREATE accepted a body that already contained stock_quantity.
        # A product change during that request leaves the obligation.
        confirm_listing_stock(
            cur, listing["id"], transformed.get("stock_as_of"))
    result.update({
        "status": "created" if created_now else "updated",
        "operation": operation,
        "external_id": final_external,
    })
    if commercial_warning:
        result["warning"] = commercial_warning
    return result

# ── background entry point ───────────────────────────────────────────────────

def run_export(channel_id: int, channel_code: str, run_id: int,
               product_ids: list, public_base_url) -> dict:
    """Execute the export in the CURRENT thread (worker, never the loop).

    Persists live progress into sync_runs.  Per-product failures never stop
    the batch; fatal init errors (auth, settings) fail the whole run.

    All initialization (DB connect, advisory lock, supplier loading, status
    update, resolver, adapter) is INSIDE the single try/except so that any
    failure transitions the run to FAILED with error details rather than
    leaving it QUEUED or RUNNING without observation.

    A session-level pg_try_advisory_lock prevents concurrent exports for the
    same channel.  The lock is released in ``finally``; if the thread dies
    without reaching ``finally``, the lock is freed when PostgreSQL detects
    the dead connection (TCP keepalive, ~60 s).
    """
    conn = None
    cur = None
    progress: dict = {
        "total": len(product_ids), "processed": 0,
        "created": 0, "updated": 0, "failed": 0, "skipped": 0,
        "unchanged": 0, "not_exported": 0,
        "errors": 0, "current_operation": "Initializing...",
        "results": [], "logs": [],
    }
    last_write = [0.0]

    def _log(level: str, message: str) -> None:
        progress["logs"].append({
            "t": round(time.time(), 2),
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level, "message": message,
        })
        if len(progress["logs"]) > MAX_LOGS:
            del progress["logs"][: len(progress["logs"]) - MAX_LOGS]

    def _flush(force: bool = False) -> None:
        if cur is None:
            return
        now = time.time()
        if not force and (now - last_write[0]) < WRITE_EVERY:
            return
        last_write[0] = now
        try:
            prog = dict(progress)
            cur.execute(
                """UPDATE sync_runs
                   SET progress_json=%s, current_stage=%s,
                       heartbeat_at=NOW(), total_count=%s,
                       processed_count=%s, created_count=%s,
                       updated_count=%s, failed_count=%s,
                       skipped_count=%s, updated_at=NOW()
                   WHERE id=%s""",
                (json.dumps(prog, ensure_ascii=False),
                 progress["current_operation"],
                 progress["total"], progress["processed"],
                 progress["created"], progress["updated"],
                 progress["failed"],
                 progress["skipped"], run_id),
            )
        except Exception:
            pass

    def _cancel_requested() -> bool:
        if cur is None:
            return False
        try:
            cur.execute(
                "SELECT cancel_requested FROM sync_runs WHERE id=%s",
                (run_id,))
            row = cur.fetchone()
            return bool(row and row.get("cancel_requested"))
        except Exception:
            return False

    try:
        # B01: Database connection
        conn = psycopg2.connect(DB)
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        # B02: Session-level advisory lock for this channel
        cur.execute("SELECT pg_try_advisory_lock(%s)", (channel_id,))
        row = cur.fetchone()
        if not row or not row.get("pg_try_advisory_lock"):
            raise RuntimeError(
                f"Lock conflict for channel {channel_id}: "
                f"another export is already running here")

        # A dead worker's SYNCING listings become ERROR here, on the export
        # that will actually retry them.  History and status reads do not
        # do this.  last_synced_at is left untouched.
        try:
            release_stale_syncing(cur, STALE_RUN_MINUTES)
        except Exception:
            logger.warning("Could not recover SYNCING listings", exc_info=True)

        # B03: Supplier selection
        cur.execute(
            "SELECT value FROM channel_settings WHERE channel_id = %s AND key = %s",
            (channel_id, "export_suppliers"),
        )
        sel_row = cur.fetchone()
        selected_suppliers = []
        if sel_row and sel_row["value"]:
            try:
                selected_suppliers = json.loads(sel_row["value"])
            except (json.JSONDecodeError, TypeError):
                selected_suppliers = []

        # B04: Supplier IDs
        enabled_supplier_ids = set(selected_suppliers)

        if not enabled_supplier_ids:
            cur.execute("""
                SELECT cl.product_id, p.id as product_id, p.supplier_id
                FROM channel_listings cl
                JOIN products p ON p.id = cl.product_id
                WHERE cl.channel_id = %s
                  AND cl.external_id IS NOT NULL
                GROUP BY cl.product_id, p.supplier_id
            """, (channel_id,))
            previously_exported = cur.fetchall()

            for row in previously_exported:
                product_id = row["product_id"]
                supplier_id = row["supplier_id"]
                cur.execute(
                    "UPDATE products SET stock_qty = 0, stock_status = 'out_of_stock',"
                    " updated_at = NOW() WHERE id = %s",
                    (product_id,)
                )

            product_ids = []
        else:
            placeholders = ",".join(["%s"] * len(enabled_supplier_ids))
            cur.execute(
                f"SELECT p.id, p.supplier_id FROM products p WHERE p.supplier_id IN ({placeholders})",
                list(enabled_supplier_ids),
            )
            supplier_products = {row["id"]: row["supplier_id"] for row in cur.fetchall()}

            product_ids = [pid for pid in product_ids if pid in supplier_products]

            if product_ids:
                placeholders2 = ",".join(["%s"] * min(len(product_ids), 100))
                cur.execute(
                    f"""
                    SELECT cl.product_id, p.supplier_id
                    FROM channel_listings cl
                    JOIN products p ON p.id = cl.product_id
                    WHERE cl.channel_id = %s
                      AND cl.external_id IS NOT NULL
                      AND p.id IN ({placeholders2})
                    """,
                    [channel_id] + list(product_ids)[:100],
                )
                previously_exported_ids = {row["product_id"] for row in cur.fetchall()}

                for pid in previously_exported_ids:
                    if pid in supplier_products:
                        supplier_id = supplier_products[pid]
                        if supplier_id not in enabled_supplier_ids:
                            cur.execute(
                                "UPDATE products SET stock_qty = 0, stock_status = 'out_of_stock',"
                                " updated_at = NOW() WHERE id = %s",
                                (pid,)
                            )

        logger.info(
            "Rozetka supplier selection: %d suppliers enabled, %d products to export",
            len(selected_suppliers),
            len(product_ids) if product_ids else 0,
        )
        # Published out-of-stock listings are an obligation, not a filter.
        # They are placed first so a run that stops early still delivers
        # absence, including when the caller did not select them.
        try:
            owed = pending_published_oos_ids(cur, channel_id)
        except Exception:
            logger.warning(
                "Could not load published out-of-stock listings", exc_info=True)
            owed = []
        product_ids = prepend_stock_obligations(product_ids or [], owed)
        progress["stock_obligation_ids"] = owed
        progress["stock_obligation_count"] = len(owed)

        # B05: Set RUNNING status
        progress["total"] = len(product_ids)
        cur.execute(
            f"""UPDATE sync_runs SET status='RUNNING', heartbeat_at=NOW(),
                   updated_at=NOW() WHERE id=%s""",
            (run_id,),
        )
        _flush(force=True)
        _log("INFO", f"\u0415\u043a\u0441\u043f\u043e\u0440\u0442 \u0437\u0430\u043f\u0443\u0449\u0435\u043d\u043e: {len(product_ids)} \u0442\u043e\u0432\u0430\u0440\u0456\u0432")

        # B06: Main processing
        final_status = "FAILED"
        # Channel guard — this Rozetka-specific engine must only ever run for
        # the rozetka channel.  Prom.ua (prepared but not configured) and any
        # other channel fail the whole run with a clear application error and
        # never reach the Rozetka transport.
        if channel_code != "rozetka":
            from app.channels.prom.client import (
                PROM_NOT_CONFIGURED_MESSAGE,
                is_prom_configured,
            )
            if not is_prom_configured():
                raise RuntimeError(
                    f"Канал '{channel_code}' не готовий до експорту: "
                    f"{PROM_NOT_CONFIGURED_MESSAGE}")
            raise RuntimeError(
                f"Експорт для каналу '{channel_code}' буде реалізовано пізніше.")

        # Fatal preparation phase — any failure here fails the whole run.
        settings = load_export_settings(cur, channel_id)
        resolver = ChannelMappingResolver(channel_id=channel_id,
                                          channel_code=channel_code)
        adapter = RozetkaAdapter()
        adapter._client._ensure_token()
        from app.channels.validation import (
            _load_product_data as load_product_data,
        )
        # Channel commission pricing resolver — loaded once, shared across
        # all products in this run.  Category inheritance is resolved
        # server-side, so child categories without explicit rules receive
        # their parent's commission rate.  The resolver is channel-aware:
        # Rozetka reads its own rules, Prom.ua reads the imported commission
        # file of the currently selected mode.
        from app.channels.export_settings import get_pricing_resolver
        pricing_resolver = get_pricing_resolver(cur, channel_code, channel_id)

        ctx = {
            "channel_id": channel_id, "code": channel_code,
            "cur": cur, "resolver": resolver, "adapter": adapter,
            "settings": settings, "public_base_url": public_base_url,
            "load_product": load_product_data,
            "classify": adapter.classify_error,
            "pricing_resolver": pricing_resolver,
        }

        # Load ALL Rozetka items via paginated /goods/all for bulk resolution.
        # This replaces per-product GET /goods/details calls in resolve_external_ref.
        bulk_item_map: dict[str, dict] = {}
        bulk_rz_map: dict[str, dict] = {}
        bulk_article_map: dict[str, dict] = {}
        try:
            bulk_item_map, bulk_rz_map, bulk_article_map = adapter.load_all_listed_items()
        except Exception:
            logger.warning("Bulk load failed, falling back to per-product HTTP resolution")
        if bulk_item_map:
            ctx["bulk_item_map"] = bulk_item_map
            ctx["bulk_rz_map"] = bulk_rz_map
            ctx["bulk_article_map"] = bulk_article_map
            logger.info("Bulk loaded %d Rozetka items (rz_map=%d)",
                        len(bulk_item_map), len(bulk_rz_map))

            # Build remote state map for field-level reconciliation.
            # Fields available from GET /goods/all without N+1:
            #   stock_quantity, price, name, rz_producer, rz_category.
            # Description, params (attributes) are NOT reliably present
            # in the bulk response — those remain hash-based only.
            remote_rz_map: dict[str, dict] = {}
            for rz_str, entry in bulk_rz_map.items():
                item = {
                    "stock_quantity": entry.get("stock_quantity"),
                    "price": entry.get("price"),
                    "name": entry.get("name"),
                    "rz_producer": entry.get("rz_producer"),
                    "rz_category": entry.get("rz_category"),
                }
                remote_rz_map[rz_str] = item
            ctx["remote_rz_map"] = remote_rz_map
            logger.info("Remote state map has %d entries", len(remote_rz_map))

        # Support EXPORT_LIMIT env var for diagnostic runs — truncate product list.        # Support EXPORT_LIMIT env var for diagnostic runs — truncate product list.
        export_limit_str = os.getenv("EXPORT_LIMIT", "").strip()
        if export_limit_str:
            try:
                export_limit = int(export_limit_str)
                if export_limit > 0 and export_limit < len(product_ids):
                    logger.info("EXPORT_LIMIT=%d active: truncating %d products to %d",
                                export_limit, len(product_ids), export_limit)
                    progress["total"] = export_limit
                    product_ids = product_ids[:export_limit]
            except (ValueError, TypeError):
                logger.warning("Invalid EXPORT_LIMIT value: %r, ignoring", export_limit_str)

        for idx, product_id in enumerate(product_ids, start=1):
            if _cancel_requested():
                _log("WARNING", "Отримано запит на скасування — зупиняємо")
                final_status = "CANCELLED"
                break
            try:
                result_row = _process_product(ctx, product_id)
            except Exception as exc:
                logger.warning(
                    "Per-product exception: product_id=%s error=%s",
                    product_id, exc)
                result_row = {
                    "product_id": product_id, "sku": "",
                    "status": "skipped",
                    "reason": f"Unexpected error: {exc}",
                }
            progress["processed"] += 1
            status = result_row.get("status")
            op_word = apply_product_result(progress, status)
            progress["current_operation"] = (
                f"{idx}/{progress['total']}: {op_word} "
                f"{result_row.get('sku') or '#' + str(product_id)}")
            if idx <= MAX_RESULTS:
                result_row["n"] = idx
                progress["results"].append(result_row)
            label = "ERROR" if status == "failed" else "INFO"
            detail = (f" — {result_row['error'][:200]}"
                      if status == "failed" and result_row.get("error") else "")
            _log(label, f"[{idx}/{progress['total']}] "
                        f"{result_row.get('sku') or product_id}: "
                        f"{op_word}{detail}")
            _flush()

        # Flush accumulated price/stock updates in batches.
        # This replaces N individual PUT /items/mass-update calls with
        # ceil(N / MASS_UPDATE_BATCH_SIZE) batch calls.
        _flush_commercial_updates(ctx)

        if final_status != "CANCELLED":
            final_status = final_export_status(
                failed=progress["failed"],
                not_exported=progress["not_exported"])
            progress["current_operation"] = (
                "Completed" if final_status == "SUCCEEDED"
                else "Completed with errors")
        _log("INFO" if final_status in ("SUCCEEDED", "CANCELLED")
             else "WARNING",
             f"Завершено: створено={progress['created']} "
             f"оновлено={progress['updated']} "
             f"без змін={progress['unchanged']} "
             f"не експортовано={progress['not_exported']} "
             f"помилок={progress['failed']}")

        final_progress = dict(progress)
        cur.execute(
            """UPDATE sync_runs
               SET status=%s, finished_at=NOW(), heartbeat_at=NOW(),
                   updated_at=NOW(), created_count=%s, updated_count=%s,
                   failed_count=%s, skipped_count=%s, total_count=%s,
                   processed_count=%s, progress_json=%s, current_stage=%s
               WHERE id=%s""",
            (final_status,
             progress["created"], progress["updated"], progress["failed"],
             progress["skipped"],
             progress["total"], progress["processed"],
             json.dumps(final_progress, ensure_ascii=False),
             progress["current_operation"], run_id),
        )
        return {"success": True, "run_id": run_id, "status": final_status,
                "processed": progress.get("processed")}
    except Exception as exc:
        tb_str = traceback.format_exception(type(exc), exc, exc.__traceback__)
        exc_type = type(exc).__name__
        exc_msg = str(exc)
        # Get the last product being processed, if available
        last_product_id = None
        last_sku = None
        if progress.get("results"):
            last = progress["results"][-1]
            last_product_id = last.get("product_id")
            last_sku = last.get("sku")

        progress["errors"] = int(progress.get("errors") or 0) + 1
        progress["current_operation"] = "Failed"
        progress["error_details"] = {
            "type": exc_type,
            "message": exc_msg,
            "last_product_id": last_product_id,
            "last_sku": last_sku,
        }
        _log("ERROR", f"Експорт завершився аварійно: {exc_type}: {exc_msg}")
        _flush(force=True)
        try:
            cur.execute(
                f"""UPDATE sync_runs SET status='FAILED', finished_at=NOW(),
                       heartbeat_at=NOW(), updated_at=NOW(),
                       failed_count=%s, progress_json=%s,
                       current_stage='Failed', processed_count=%s, skipped_count=%s
                   WHERE id=%s""",
                (progress["failed"],
                 json.dumps(progress, ensure_ascii=False),
                 progress.get("processed", 0),
                 progress.get("skipped", 0),
                 run_id),
            )
        except Exception:
            pass
        logger.exception("Export run %s failed fatally", run_id)
        return {"success": False, "status": "FAILED", "error": exc_msg,
                "error_type": exc_type, "error_details": progress["error_details"],
                "processed": progress.get("processed")}
    finally:
        # Release session-level advisory lock for this channel.
        # If this thread was killed, PostgreSQL's TCP keepalive (~60 s via
        # keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
        # will detect the dead connection and release the lock automatically.
        if cur is not None:
            try:
                cur.execute("SELECT pg_advisory_unlock(%s)", (channel_id,))
            except Exception:
                pass
        try:
            if cur is not None:
                cur.close()
        except Exception:
            pass
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass