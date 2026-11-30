"""Channel export Celery task.

Wraps the EXISTING export engine for ONE marketplace/channel.  Only enabled
channels are scheduled by the orchestrator; a disabled channel is simply
never enqueued.

Two channel kinds share this single entry point (see ``app.channels.registry``):

* Rozetka runs the full per-product export engine
  (``app.channels.export_run``) against the Seller API.
* Prom.ua and Google Merchant are FEED channels: regenerate the public
  XML, then publish it through the marketplace's documented API when one
  exists (Prom ``import_url``; optional Google Merchant ``datasources.fetch``).
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from app.channels.registry import FEED_CHANNEL_CODES, get_feed_generator
from app.tasks import state
from app.tasks.celery_app import celery_app
from app.tasks.lock import ChannelExportLock

logger = logging.getLogger("tasks.channel_export")

EXPORT_RUN_TYPE = "EXPORT"
_CHANNEL_LOCK_TIMEOUT = 2 * 3600


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _mark_export(catalog_run_id: int, channel_code: str, **fields) -> None:
    if not catalog_run_id:
        return
    try:
        state.merge_channel_export_progress(catalog_run_id, channel_code, fields)
        state.touch_catalog_run(catalog_run_id)
    except Exception:
        logger.warning(
            "Could not persist export progress for %s run %s",
            channel_code, run_id, exc_info=True,
        )


def _record_feed_run(*args, **kwargs):
    from app.channels.feed_run import record_feed_export_run

    return record_feed_export_run(*args, **kwargs)


def _publish_feed_channel(
    channel_code: str, feed_result: dict, run_id: int = 0,
) -> dict:
    """Marketplace-side publish after the local feed file is written.

    Tests patch this seam.  Feed generation alone is never treated as a
    Prom cabinet update or as Google product processing.
    """
    if channel_code == "prom":
        from app.channels.prom.import_job import (
            public_feed_url,
            run_prom_cabinet_import,
        )

        feed_url = (feed_result.get("url") or "").strip() or public_feed_url(
            state.export_public_base_url() or ""
        )
        return run_prom_cabinet_import(
            feed_url,
            on_progress=(lambda: state.touch_catalog_run(run_id)) if run_id else None,
        )
    if channel_code == "google":
        from app.channels.google.merchant_fetch import fetch_merchant_datasource

        return fetch_merchant_datasource()
    return {"status": "SUCCEEDED"}


@celery_app.task(bind=True, name="app.tasks.channel_export.export_channel")
def export_channel(self, channel_code: str, run_id: int = 0,
                   triggered_by_user_id: int = 0) -> dict:
    """Export the catalog to one channel (a separate run per channel)."""
    return _execute_channel_export(channel_code, run_id, triggered_by_user_id)


def _execute_feed_export(channel_code: str, run_id: int) -> dict:
    """Feed-based channel export (Prom.ua, Google Merchant).

    1. Acquire a per-channel lock (no duplicate Prom import / Google fetch).
    2. Regenerate the public feed from the ready catalog.
    3. Trigger the marketplace update and record its own status.
    """
    from app.deploy.pipeline_guard import assert_pipeline_run_active

    started_at = _utc_now_iso()
    if run_id:
        ok, why = assert_pipeline_run_active(run_id)
        if not ok:
            return {"channel": channel_code, "status": "SKIPPED",
                    "reason": why, "started_at": started_at,
                    "finished_at": _utc_now_iso()}

    generate = get_feed_generator(channel_code)
    if generate is None:
        result = {
            "channel": channel_code, "status": "FAILED",
            "error": f"Немає генератора фіду для каналу '{channel_code}'",
            "started_at": started_at, "finished_at": _utc_now_iso(),
        }
        _mark_export(run_id, channel_code, **result)
        return result

    channel = state.get_channel_by_code(channel_code) or {}
    name = channel.get("name") or channel_code
    lock = ChannelExportLock(channel_code)
    token = uuid.uuid4().hex
    if not lock.acquire(token, _CHANNEL_LOCK_TIMEOUT):
        result = {
            "channel": channel_code, "status": "FAILED",
            "error": f"{name}: експорт уже виконується",
            "started_at": started_at, "finished_at": _utc_now_iso(),
        }
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result

    _mark_export(run_id, channel_code, status="RUNNING", name=name,
                 started_at=started_at)
    if run_id:
        state.append_run_log(run_id, "INFO",
                             f"{name} export started (feed + marketplace update)")
    try:
        base_url = state.export_public_base_url() or ""
        feed = generate(channel_id=channel.get("id") or 0,
                        public_base_url=base_url)
        stats = feed.get("stats") or {}
        exported = feed.get("item_count", feed.get("product_count", 0))
        feed_url = feed.get("url")
        publish = _publish_feed_channel(channel_code, feed, run_id)
        publish_status = str(publish.get("status") or "FAILED")
        # Prom: cabinet import is the real export. Google: file publish is
        # required; a configured Merchant fetch must also succeed. An
        # unconfigured Merchant API stays SUCCEEDED for the Gadgeto-side
        # work but records merchant_processing=unverified.
        if channel_code == "prom":
            status = "SUCCEEDED" if publish_status == "SUCCEEDED" else "FAILED"
            error = publish.get("error") if status == "FAILED" else None
        elif channel_code == "google":
            merchant = publish.get("merchant_processing") or publish_status
            if publish_status == "fetch_failed":
                status = "FAILED"
                error = publish.get("error") or "Google Merchant fetch failed"
            elif stats.get("skipped", 0):
                # Feed written but >=1 eligible product excluded: completed
                # with skips, not an unqualified full success (same PARTIAL
                # convention as app.channels.export_run.final_run_status).
                status = "PARTIAL"
                error = None
            else:
                status = "SUCCEEDED"
                error = None
        else:
            status = "SUCCEEDED" if publish_status == "SUCCEEDED" else "FAILED"
            error = publish.get("error") if status != "SUCCEEDED" else None

        extra = {
            "publish": {
                k: v for k, v in publish.items()
                if k != "response" or not isinstance(v, dict)
            },
            "import_id": publish.get("import_id"),
            "merchant_processing": publish.get("merchant_processing"),
        }
        sync_run_id = _record_feed_run(
            channel.get("id") or 0, feed,
            status=status, extra=extra,
        )
        finished_at = _utc_now_iso()
        if run_id:
            if status == "SUCCEEDED":
                state.append_run_log(
                    run_id, "INFO",
                    f"{name} export completed (feed: {exported} products → "
                    f"{feed.get('path') or feed_url})",
                )
            elif status == "PARTIAL":
                # Feed written and recorded PARTIAL: completed with skipped
                # products — an operational warning, NOT a failed export.
                skipped_n = stats.get("skipped", 0)
                state.append_run_log(
                    run_id, "INFO",
                    f"{name} export completed with skips ({skipped_n} skipped, "
                    f"feed: {exported} products → {feed.get('path') or feed_url})",
                )
            else:
                state.append_run_log(
                    run_id, "ERROR",
                    f"{name} export failed: {error}",
                )
            state.touch_catalog_run(run_id)
        result = {
            "channel": channel_code,
            "status": status,
            "products": exported,
            "processed": exported,
            "feed_path": feed.get("path"),
            "feed_url": feed_url,
            "stats": stats,
            "run_id": sync_run_id,
            "import_id": publish.get("import_id"),
            "merchant_processing": publish.get("merchant_processing"),
            "started_at": started_at,
            "finished_at": finished_at,
            "error": error,
        }
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result
    except Exception as exc:
        logger.exception("Feed export failed for %s", channel_code)
        finished_at = _utc_now_iso()
        error = f"{type(exc).__name__}: {exc}"
        if run_id:
            state.append_run_log(
                run_id, "ERROR",
                f"{name} export failed: {error}")
        result = {
            "channel": channel_code, "status": "FAILED", "error": error,
            "started_at": started_at, "finished_at": finished_at,
        }
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result
    finally:
        lock.release(token)


def _execute_channel_export(channel_code: str, run_id: int,
                            triggered_by_user_id: int = 0) -> dict:
    """One channel. An unexpected error is a FAILED result, not a raise.

    A raise would fail the Celery chord: the callback would not record the
    other channels, and a redelivered header must not be the reason a
    channel that already succeeded runs again. Callers keep going.
    """
    try:
        return _execute_channel_export_inner(
            channel_code, run_id, triggered_by_user_id,
        )
    except Exception as exc:
        logger.exception("Channel export failed for %s", channel_code)
        started_at = _utc_now_iso()
        finished_at = _utc_now_iso()
        error = f"{type(exc).__name__}: {exc}"
        result = {
            "channel": channel_code, "status": "FAILED", "error": error,
            "started_at": started_at, "finished_at": finished_at,
        }
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        if run_id:
            try:
                state.append_run_log(
                    run_id, "ERROR", f"{channel_code} export failed: {error}",
                )
            except Exception:
                logger.warning(
                    "Could not log export failure for %s", channel_code,
                    exc_info=True,
                )
        return result


def _execute_channel_export_inner(channel_code: str, run_id: int,
                                  triggered_by_user_id: int = 0) -> dict:
    from app.deploy.pipeline_guard import assert_pipeline_run_active

    started_at = _utc_now_iso()
    if run_id:
        ok, why = assert_pipeline_run_active(run_id)
        if not ok:
            return {"channel": channel_code, "status": "SKIPPED", "reason": why,
                    "started_at": started_at, "finished_at": _utc_now_iso()}

    from app.channels.export_run import (
        ExportRunBusy,
        ExportSelectionEmpty,
        run_export,
        start_export_run,
    )

    channel = state.get_channel_by_code(channel_code)
    base_result = {"channel": channel_code, "status": "FAILED",
                   "started_at": started_at}
    if not channel:
        state.append_run_log(run_id, "ERROR", f"Канал '{channel_code}' не знайдено")
        result = {**base_result, "finished_at": _utc_now_iso(),
                  "error": f"Канал '{channel_code}' не знайдено"}
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result

    # Feed-based channels (Prom.ua, Google) never enter the Rozetka engine.
    if channel_code in FEED_CHANNEL_CODES:
        return _execute_feed_export(channel_code, run_id)

    name = channel["name"]
    lock = ChannelExportLock(channel_code)
    token = uuid.uuid4().hex
    if not lock.acquire(token, _CHANNEL_LOCK_TIMEOUT):
        result = {
            **base_result, "status": "FAILED",
            "error": f"{name}: експорт уже виконується",
            "finished_at": _utc_now_iso(),
        }
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result

    state.append_run_log(run_id, "INFO", f"{name} export started")
    _mark_export(run_id, channel_code, status="RUNNING", name=name,
                 started_at=started_at)
    try:
        try:
            product_ids = state.resolve_auto_export_product_ids(channel["id"])
        except Exception as exc:
            state.append_run_log(run_id, "ERROR",
                                 f"{name} export failed: cannot resolve products: {exc}")
            result = {**base_result, "error": str(exc),
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result

        if not product_ids:
            state.append_run_log(run_id, "INFO", f"{name} export skipped: no products")
            state.touch_catalog_run(run_id)
            result = {"channel": channel_code, "status": "SUCCEEDED",
                      "products": 0, "started_at": started_at,
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result

        public_base_url = state.export_public_base_url()
        try:
            export_run_id = start_export_run(
                channel["id"], product_ids, public_base_url,
                user_id=triggered_by_user_id or None,
            )
        except ExportRunBusy as exc:
            state.append_run_log(run_id, "ERROR", f"{name} export skipped: {exc}")
            result = {**base_result, "run_id": 0, "error": str(exc),
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result
        except ExportSelectionEmpty as exc:
            state.append_run_log(run_id, "INFO", f"{name} export skipped: {exc}")
            result = {"channel": channel_code, "status": "SUCCEEDED",
                      "products": 0, "started_at": started_at,
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result
        except Exception as exc:
            state.append_run_log(run_id, "ERROR",
                                 f"{name} export failed to start: {type(exc).__name__}: {exc}")
            result = {**base_result, "error": str(exc),
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result

        try:
            outcome = run_export(channel["id"], channel_code, export_run_id,
                                 product_ids, public_base_url)
        except Exception as exc:
            state.append_run_log(run_id, "ERROR",
                                 f"{name} export failed: {type(exc).__name__}: {exc}")
            result = {**base_result, "run_id": export_run_id, "error": str(exc),
                      "finished_at": _utc_now_iso()}
            _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                                  if k != "channel"})
            return result

        status = str(outcome.get("status") or "FAILED")
        state.append_run_log(run_id, "INFO", f"{name} export completed ({status})")
        state.touch_catalog_run(run_id)
        result = {"channel": channel_code, "status": status,
                  "run_id": export_run_id, "error": outcome.get("error"),
                  "processed": outcome.get("processed"),
                  "started_at": started_at, "finished_at": _utc_now_iso()}
        _mark_export(run_id, channel_code, **{k: v for k, v in result.items()
                                              if k != "channel"})
        return result
    finally:
        lock.release(token)
