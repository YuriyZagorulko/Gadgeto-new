"""Channel export Celery task.

Wraps the EXISTING export engine for ONE marketplace/channel.  Only enabled
channels are scheduled by the orchestrator; a disabled channel is simply
never enqueued.

Rozetka runs the full per-product export engine (app.channels.export_run).
Prom.ua is feed-based: its "export" is a YML feed regeneration
(app.channels.prom.feed.generate_feed → static/exports/prom.xml) executed
through the SAME channel-export entry point, so the common catalog-sync
pipeline drives both channels identically.
"""
from __future__ import annotations

import logging

from app.core.config import settings
from app.tasks import state
from app.tasks.celery_app import celery_app
from app.tasks.supplier_import import is_transient_error

logger = logging.getLogger("tasks.channel_export")

EXPORT_RUN_TYPE = "EXPORT"

# Channels whose export is a feed regeneration (no per-product API calls).
FEED_CHANNEL_CODES = frozenset({"prom"})


@celery_app.task(bind=True, name="app.tasks.channel_export.export_channel")
def export_channel(self, channel_code: str, run_id: int = 0,
                   triggered_by_user_id: int = 0) -> dict:
    """Export the catalog to one channel (a separate run per channel)."""
    return _execute_channel_export(channel_code, run_id, triggered_by_user_id)


def _execute_feed_export(channel_code: str, run_id: int) -> dict:
    """Feed-based channel export (Prom.ua): regenerate the YML feed.

    Runs the blocking XML generation in the current worker thread (a Celery
    task — never the event loop).  The feed itself re-resolves all export
    gates/stock/prices from the DB, so product pre-selection is unnecessary.
    """
    from app.channels.prom.feed import generate_feed

    channel = state.get_channel_by_code(channel_code) or {}
    name = channel.get("name") or channel_code
    if run_id:
        state.append_run_log(run_id, "INFO", f"{name} export started (feed regeneration)")
    try:
        base_url = state.export_public_base_url() or ""
        result = generate_feed(public_base_url=base_url)
        if run_id:
            state.append_run_log(
                run_id, "INFO",
                f"{name} export completed (feed: {result['product_count']} products, "
                f"{result['categories_count']} categories → {result['path']})",
            )
            state.touch_catalog_run(run_id)
        return {"channel": channel_code, "status": "SUCCEEDED",
                "products": result["product_count"],
                "feed_path": result["path"]}
    except Exception as exc:
        if run_id:
            state.append_run_log(
                run_id, "ERROR",
                f"{name} export failed: {type(exc).__name__}: {exc}")
        return {"channel": channel_code, "status": "FAILED", "error": str(exc)}


def _execute_channel_export(channel_code: str, run_id: int,
                            triggered_by_user_id: int = 0) -> dict:
    from app.channels.export_run import (
        ExportRunBusy,
        ExportSelectionEmpty,
        run_export,
        start_export_run,
    )

    channel = state.get_channel_by_code(channel_code)
    base_result = {"channel": channel_code, "status": "FAILED"}
    if not channel:
        state.append_run_log(run_id, "ERROR", f"Канал '{channel_code}' не знайдено")
        return base_result

    # Feed-based channels (Prom.ua) never enter the Rozetka per-product engine.
    if channel_code in FEED_CHANNEL_CODES:
        return _execute_feed_export(channel_code, run_id)

    name = channel["name"]
    state.append_run_log(run_id, "INFO", f"{name} export started")

    try:
        product_ids = state.resolve_auto_export_product_ids(channel["id"])
    except Exception as exc:
        state.append_run_log(run_id, "ERROR",
                             f"{name} export failed: cannot resolve products: {exc}")
        return base_result

    if not product_ids:
        state.append_run_log(run_id, "INFO", f"{name} export skipped: no products")
        state.touch_catalog_run(run_id)
        return {"channel": channel_code, "status": "SUCCEEDED", "products": 0}

    public_base_url = state.export_public_base_url()
    try:
        export_run_id = start_export_run(
            channel["id"], product_ids, public_base_url,
            user_id=triggered_by_user_id or None,
        )
    except ExportRunBusy as exc:
        state.append_run_log(run_id, "ERROR", f"{name} export skipped: {exc}")
        return {**base_result, "run_id": 0, "error": str(exc)}
    except ExportSelectionEmpty as exc:
        state.append_run_log(run_id, "INFO", f"{name} export skipped: {exc}")
        return {"channel": channel_code, "status": "SUCCEEDED", "products": 0}
    except Exception as exc:
        state.append_run_log(run_id, "ERROR",
                             f"{name} export failed to start: {type(exc).__name__}: {exc}")
        return {**base_result, "error": str(exc)}

    try:
        outcome = run_export(channel["id"], channel_code, export_run_id,
                             product_ids, public_base_url)
    except Exception as exc:
        state.append_run_log(run_id, "ERROR",
                             f"{name} export failed: {type(exc).__name__}: {exc}")
        return {**base_result, "run_id": export_run_id, "error": str(exc)}

    status = str(outcome.get("status") or "FAILED")
    state.append_run_log(run_id, "INFO", f"{name} export completed ({status})")
    state.touch_catalog_run(run_id)
    return {"channel": channel_code, "status": status,
            "run_id": export_run_id, "error": outcome.get("error")}