"""Supplier import Celery task.

Wraps the EXISTING tracked import pipeline (app.imports.importer_service.
run_full_import) so the full lifecycle (QUEUED → RUNNING → SUCCEEDED/FAILED,
heartbeat, stats, import_logs) is preserved.  Adds a bounded retry policy for
TRANSIENT failures only (network/timeout/5xx) with exponential backoff.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from celery.exceptions import Retry

from app.core.config import settings
from app.imports.registry import SUPPLIERS
from app.deploy.pipeline_guard import assert_pipeline_run_active, claim_import_job_for_task
from app.tasks import state
from app.tasks.celery_app import celery_app

logger = logging.getLogger("tasks.supplier_import")

#: Substrings that mark a failure as transient (retryable).  Business/data
#: errors never match — they fail fast without pointless retries.
TRANSIENT_MARKERS = (
    "timeout", "timed out", "connection", "econnrefused", "econnreset",
    "unreachable", "network", "dns", "ssl", "read timed out",
    "connect timed out", "temporarily unavailable", "internal server error",
    "bad gateway", "service unavailable", "http 500", "http 502",
    "http 503", "http 504", "status 5", "5xx", "429", "too many requests",
    "rate limit",
)


def is_transient_error(text) -> bool:
    if not text:
        return False
    lowered = str(text).lower()
    return any(marker in lowered for marker in TRANSIENT_MARKERS)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _processed_from_stats(stats) -> Optional[int]:
    if not isinstance(stats, dict) or stats.get("processed") is None:
        return None
    try:
        return int(stats["processed"])
    except (TypeError, ValueError):
        return None


def _supplier_result(run_id, supplier_code, job_id, name, status, started_at,
                     error=None, stats=None, processed=None) -> dict:
    """Terminal result for one supplier. Never raises.

    The chord callback must always run, so a failed supplier is a result,
    not an exception that would cancel the rest of the group.
    """
    finished_at = _utc_now_iso()
    if processed is None:
        processed = _processed_from_stats(stats)
    payload = {
        "status": status,
        "supplier": supplier_code,
        "job_id": job_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "error": error,
        "processed": processed,
    }
    if stats is not None:
        payload["stats"] = stats
    if status == "SKIPPED" and error:
        payload["reason"] = error
    if run_id and supplier_code:
        try:
            state.merge_supplier_import_progress(run_id, supplier_code, {
                "name": name,
                "job_id": job_id,
                "status": status,
                "started_at": started_at,
                "finished_at": finished_at,
                "error": error,
                "processed": processed,
            })
        except Exception:
            logger.warning(
                "Could not persist supplier progress for %s run %s",
                supplier_code, run_id, exc_info=True,
            )
    return payload


@celery_app.task(bind=True, name="app.tasks.supplier_import.import_supplier")
def import_supplier(self, supplier_code: str, job_id: int, supplier_id: int,
                    run_id: int = 0, import_type: str = "full") -> dict:
    """Run one supplier import (a separate job per supplier)."""
    return _execute_supplier_import(
        self, supplier_code, job_id, supplier_id, run_id, import_type,
    )


def _execute_supplier_import(task, supplier_code, job_id, supplier_id,
                             run_id, import_type="full") -> dict:
    """One supplier. Failures are results so the next supplier still runs."""
    entry = SUPPLIERS.get(supplier_code)
    name = entry["name"] if entry else supplier_code
    started_at = _utc_now_iso()
    try:
        return _execute_supplier_import_inner(
            task, supplier_code, job_id, supplier_id, run_id, import_type,
        )
    except Retry:
        raise
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        logger.exception("Supplier import failed for %s", supplier_code)
        try:
            return _supplier_result(
                run_id, supplier_code, job_id, name, "FAILED", started_at,
                error=error,
            )
        except Exception:
            return {
                "status": "FAILED", "supplier": supplier_code, "job_id": job_id,
                "error": error, "started_at": started_at,
                "finished_at": _utc_now_iso(), "processed": None,
            }


def _execute_supplier_import_inner(task, supplier_code, job_id, supplier_id,
                                   run_id, import_type="full") -> dict:
    from app.imports.importer_service import run_full_import

    entry = SUPPLIERS.get(supplier_code)
    name = entry["name"] if entry else supplier_code
    started_at = _utc_now_iso()

    if run_id:
        ok, why = assert_pipeline_run_active(run_id)
        if not ok:
            logger.warning("Import for %s skipped — pipeline inactive: %s", supplier_code, why)
            return _supplier_result(
                run_id, supplier_code, job_id, name, "SKIPPED", started_at,
                error=why,
            )

    celery_id = str(getattr(task.request, "id", "") or "")
    claim = claim_import_job_for_task(job_id, celery_id)
    if claim == "already_done":
        return _supplier_result(
            run_id, supplier_code, job_id, name, "SUCCEEDED", started_at,
            stats={}, processed=0,
        )
    if claim in ("lost", "terminal", "missing"):
        # A result, not Reject: Reject fails the Celery chord and the
        # callback never records the remaining suppliers.
        logger.warning("Import job %s not claimable (%s)", job_id, claim)
        return _supplier_result(
            run_id, supplier_code, job_id, name, "FAILED", started_at,
            error=f"import job {job_id} not claimable: {claim}",
        )

    state.append_run_log(run_id, "INFO", f"{name} import started")
    try:
        state.merge_supplier_import_progress(run_id, supplier_code, {
            "name": name, "job_id": job_id, "status": "RUNNING",
            "started_at": started_at, "error": None,
        })
    except Exception:
        logger.warning(
            "Could not mark supplier %s running on run %s",
            supplier_code, run_id, exc_info=True,
        )

    try:
        result = run_full_import(supplier_code, job_id, supplier_id, import_type,
                                 run_id=run_id or None)
    except Exception as exc:  # defensive — run_full_import normally swallows
        result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    if result.get("success"):
        stats = result.get("stats") or {}
        products = int(stats.get("processed") or 0)
        state.append_run_log(run_id, "INFO",
                             f"{name} import completed: {products:,} products")
        state.touch_catalog_run(run_id)
        return _supplier_result(
            run_id, supplier_code, job_id, name, "SUCCEEDED", started_at,
            stats=stats, processed=products,
        )

    if result.get("cancelled"):
        error = str(result.get("error") or "Import cancelled")
    else:
        error = str(result.get("error") or "Unknown import error")
    state.append_run_log(run_id, "ERROR", f"{name} import failed: {error}")

    max_retries = max(0, int(settings.CATALOG_SYNC_MAX_RETRIES or 0))
    if task.request.retries < max_retries and is_transient_error(error):
        logger.warning("Transient failure for %s (attempt %s/%s): %s",
                       supplier_code, task.request.retries + 1, max_retries, error)
        try:
            state.reset_import_job_for_retry(job_id)
        except Exception:  # pragma: no cover - best effort
            logger.warning("Could not re-arm import job %s for retry", job_id)
        backoff = int(settings.CATALOG_SYNC_RETRY_BACKOFF or 60)
        countdown = backoff * (2 ** task.request.retries)
        try:
            # Bounded by CATALOG_SYNC_MAX_RETRIES. Retry is re-raised so
            # Celery can schedule that one attempt. Any other exception
            # (retries exhausted) is this supplier's final FAILED result.
            raise task.retry(
                exc=RuntimeError(error), countdown=countdown,
                max_retries=max_retries,
            )
        except Retry:
            raise
        except Exception:
            logger.warning("Import retries exhausted for %s", supplier_code,
                           exc_info=True)

    stats = result.get("stats") if isinstance(result.get("stats"), dict) else None
    return _supplier_result(
        run_id, supplier_code, job_id, name, "FAILED", started_at,
        error=error, stats=stats,
    )