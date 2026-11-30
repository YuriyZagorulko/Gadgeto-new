"""Catalog sync orchestration (Celery).

run_catalog_sync
    │ acquire distributed lock (single full sync at a time)
    ├── chord: import_supplier per ENABLED supplier   (separate jobs)
    │        └── after_supplier_imports               (all completed)
    │              ├── any supplier not SUCCEEDED → NO export (safe policy)
    │              │     some succeeded → PARTIAL
    │              │     none succeeded → FAILED
    │              └── all SUCCEEDED     → chord: export_channel per ENABLED
    │                                          channel (separate runs)
    │                                          └── after_channel_exports
    │                                                → SUCCEEDED / PARTIAL / FAILED
    └── release lock

One supplier's failure is recorded and does not stop the other supplier
tasks. One channel's failure does not cancel or re-run a channel that
already finished. Export still starts only after every supplier import
succeeded — a marketplace must not receive an incomplete catalog.

Stored run status (the admin UI and email already use these values):
    SUCCEEDED  — every stage succeeded
    PARTIAL    — at least one stage failed and the rest continued
    FAILED     — the pipeline cannot continue (orchestration crash, or
                 every supplier / every channel failed)

Every stage is a distinct task with its own status — the workflow is NOT one
giant task.  Beat (`catalog_sync_scheduled`) and the admin manual button both
enter through run_catalog_sync.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from celery import chord

from app.core.config import settings
from app.services.email import send_catalog_sync_failure_email
from app.tasks import state
from app.tasks.celery_app import celery_app
from app.tasks.channel_export import export_channel
from app.tasks.lock import CatalogSyncLock
from app.deploy.coordination import deployment_allows_new_pipeline
from app.deploy.pipeline_guard import (
    STAGE_EXPORT,
    assert_pipeline_run_active,
    set_pipeline_stage,
    try_claim_catalog_sync_run,
)
from app.tasks.supplier_import import import_supplier

logger = logging.getLogger("tasks.catalog_sync")


# Indirections used by tests to avoid a live broker.
def _enqueue_imports(import_sigs: list, run_id: int) -> None:
    chord(import_sigs)(after_supplier_imports.s(run_id))


def _enqueue_exports(export_sigs: list, run_id: int) -> None:
    chord(export_sigs)(after_channel_exports.s(run_id))


def reconcile_and_release_stale() -> None:
    """Mark dead RUNNING runs FAILED and release their (expired) lock tokens."""
    try:
        state.reconcile_catalog_sync_runs()
    except Exception:
        logger.warning("Could not reconcile stale catalog sync runs", exc_info=True)
    try:
        lock = CatalogSyncLock()
        for r in state.terminal_runs_with_lock_tokens(limit=50):
            token = r.get("lock_token")
            if token:
                lock.release(token)
                state.clear_lock_token(r["id"])
    except Exception:
        logger.warning("Could not release stale lock tokens", exc_info=True)


def _release_run_lock(run: Optional[dict]) -> None:
    if not run:
        return
    token = run.get("lock_token")
    if token:
        try:
            CatalogSyncLock().release(token)
            state.clear_lock_token(run["id"])
        except Exception:
            logger.warning("Could not release lock for run %s", run.get("id"),
                          exc_info=True)


def _notify_failure(run_id: int, status: str, trigger: str,
                    failures: list) -> None:
    """Best-effort admin email about a failed/partial catalog sync run.

    Email problems must never affect the run result — everything is caught.
    """
    try:
        run = state.load_catalog_run(run_id) or {}
        sent = send_catalog_sync_failure_email(
            run_id=run_id, status=status, trigger=trigger, failures=failures,
            started_at=run.get("started_at"), finished_at=run.get("finished_at"),
        )
        if sent:
            state.append_run_log(
                run_id, "INFO",
                f"Admin failure notification email sent ({status})",
            )
    except Exception:
        logger.warning("Could not send catalog sync failure email (run #%s)",
                       run_id, exc_info=True)


@celery_app.task(name="app.tasks.catalog_sync.run_catalog_sync")
def run_catalog_sync(trigger: str = "scheduler",
                     triggered_by_user_id: Optional[int] = None) -> dict:
    """Entry point used by BOTH the scheduler and the admin manual button."""
    return _start_catalog_sync(trigger, triggered_by_user_id)


@celery_app.task(name="app.tasks.catalog_sync.catalog_sync_scheduled")
def catalog_sync_scheduled() -> dict:
    """Beat entry (fires hourly) — only initiates the sync when it is due.

    Gating order:
      1. automation master switch (DB `settings.catalog_sync_enabled`);
      2. stale-run reconciliation (always, cheap);
      3. interval check (DB `settings.catalog_sync_interval_hours` vs the
         START of the previous sync) — admin interval changes apply without
         restarting Beat;
      4. the distributed-lock probe inside `_start_catalog_sync` fails
         CLOSED: if Redis is unavailable an automatic sync is never started
         (no lock → no safe overlap protection).
    """
    if not state.is_automation_enabled():
        return {"status": "skipped", "reason": "automation-disabled"}
    reconcile_and_release_stale()
    if not state.catalog_sync_due():
        return {"status": "skipped", "reason": "not-due"}
    return _start_catalog_sync("scheduler", None)


def _start_catalog_sync(trigger: str,
                        triggered_by_user_id: Optional[int]) -> dict:
    if trigger == "scheduler" and not state.is_automation_enabled():
        return {"status": "skipped", "reason": "automation-disabled"}

    reconcile_and_release_stale()
    token = uuid.uuid4().hex
    lock = CatalogSyncLock()
    timeout = int(settings.CATALOG_SYNC_LOCK_TIMEOUT or 6 * 3600)

    # Fail CLOSED when the lock backend is unreachable — without the
    # distributed lock we cannot guarantee a single concurrent sync, so
    # nothing is started and no misleading SKIPPED run is recorded.
    probe = lock.peek()
    if not probe.get("available"):
        logger.error(
            "Catalog sync lock backend unavailable — refusing to start (%s): %s",
            trigger, probe.get("error"),
        )
        return {"status": "skipped", "reason": "lock-backend-unavailable"}

    deploy_ok, deploy_reason = deployment_allows_new_pipeline()
    if not deploy_ok:
        logger.info("Catalog sync blocked during deployment (%s)", deploy_reason)
        return {"status": "skipped", "reason": "deployment-blocked",
                "detail": deploy_reason}

    if not lock.acquire(token, timeout):
        run_id = state.create_catalog_run(
            trigger, triggered_by_user_id, lock_token=None,
            status=state.RUN_SKIPPED,
            error_details={"reason": "Previous catalog sync is still running"},
        )
        state.append_run_log(
            run_id, "WARNING", "Skipped: previous catalog sync is still running",
        )
        return {"status": "skipped", "run_id": run_id,
                "reason": "previous catalog sync is still running"}

    run_id: Optional[int] = None
    supplier_refs: list = []
    try:
        run_id, claim = try_claim_catalog_sync_run(
            trigger, triggered_by_user_id, token,
        )

        if claim != "claimed" or not run_id:
            lock.release(token)
            if claim.startswith("blocked"):
                return {"status": "skipped", "reason": "deployment-blocked",
                        "detail": claim}
            skipped_id = state.create_catalog_run(
                trigger, triggered_by_user_id, lock_token=None,
                status=state.RUN_SKIPPED,
                error_details={"reason": "Previous catalog sync is still running"},
            )
            state.append_run_log(
                skipped_id, "WARNING",
                "Skipped: concurrent catalog sync claim failed",
            )
            return {"status": "skipped", "run_id": skipped_id,
                    "reason": "previous catalog sync is still running"}

        state.append_run_log(run_id, "INFO", "Starting catalog sync")

        suppliers = state.resolve_enabled_suppliers()
        if not suppliers:
            state.append_run_log(run_id, "INFO",
                                 "No enabled suppliers — nothing to sync")
            state.finish_catalog_run(run_id, state.RUN_SUCCEEDED,
                                     {"note": "no enabled suppliers"})
            _release_run_lock(state.load_catalog_run(run_id))
            return {"status": "succeeded", "run_id": run_id, "suppliers": []}

        import_sigs = []
        supplier_refs = []
        for s in suppliers:
            job_id = state.create_import_job(s["id"], "full", triggered_by_user_id)
            supplier_refs.append({"code": s["code"], "name": s["name"],
                                  "job_id": job_id, "status": "QUEUED"})
            import_sigs.append(import_supplier.s(
                supplier_code=s["code"], job_id=job_id,
                supplier_id=s["id"], run_id=run_id))

        state.update_catalog_run_progress(
            run_id, {"phase": "import", "suppliers": supplier_refs, "exports": []},
        )
        _enqueue_imports(import_sigs, run_id)
        return {"status": "started", "run_id": run_id,
                "suppliers": [s["code"] for s in suppliers]}
    except Exception as exc:
        if run_id:
            # Persist whatever jobs were created so a failed startup or a
            # lost chord does not leave them QUEUED.  finish_catalog_run
            # then closes those rows.
            if supplier_refs:
                try:
                    state.update_catalog_run_progress(
                        run_id,
                        {"phase": "import", "suppliers": supplier_refs, "exports": []},
                    )
                except Exception:
                    logger.warning(
                        "Could not record supplier jobs for failed run %s",
                        run_id, exc_info=True,
                    )
            state.finish_catalog_run(
                run_id, state.RUN_FAILED,
                {"error": str(exc), "phase": "startup"},
            )
            _release_run_lock(state.load_catalog_run(run_id))
        else:
            lock.release(token)
        raise
def _normalize_supplier_result(raw) -> dict:
    """One supplier outcome. A non-dict is a recorded failure, not a crash."""
    if not isinstance(raw, dict):
        return {
            "supplier": None,
            "job_id": None,
            "status": "FAILED",
            "error": f"{type(raw).__name__}: {raw}",
            "started_at": None,
            "finished_at": None,
            "processed": None,
        }
    status = str(raw.get("status") or "FAILED")
    processed = raw.get("processed")
    if processed is None and isinstance(raw.get("stats"), dict):
        raw_processed = raw["stats"].get("processed")
        if raw_processed is not None:
            try:
                processed = int(raw_processed)
            except (TypeError, ValueError):
                processed = None
    return {
        "supplier": raw.get("supplier"),
        "job_id": raw.get("job_id"),
        "status": status,
        "error": raw.get("error"),
        "started_at": raw.get("started_at"),
        "finished_at": raw.get("finished_at"),
        "processed": processed,
    }


def _normalize_export_result(raw) -> dict:
    """One channel outcome. A non-dict is that channel's failure only."""
    if not isinstance(raw, dict):
        return {
            "channel": None,
            "status": "FAILED",
            "error": f"{type(raw).__name__}: {raw}",
            "started_at": None,
            "finished_at": None,
            "processed": None,
            "run_id": None,
            "import_id": None,
            "merchant_processing": None,
            "feed_url": None,
        }
    processed = raw.get("processed")
    if processed is None:
        processed = raw.get("products")
    return {
        "channel": raw.get("channel"),
        "status": str(raw.get("status") or "FAILED"),
        "run_id": raw.get("run_id"),
        "error": raw.get("error"),
        "started_at": raw.get("started_at"),
        "finished_at": raw.get("finished_at"),
        "import_id": raw.get("import_id"),
        "merchant_processing": raw.get("merchant_processing"),
        "feed_url": raw.get("feed_url"),
        "processed": processed,
    }


def _aggregate_stage_status(statuses: list) -> str:
    """SUCCEEDED / PARTIAL / FAILED for one phase.

    SUCCEEDED — every item succeeded.
    PARTIAL   — at least one item failed and at least one succeeded or
                completed with skips (PARTIAL).
    FAILED    — nothing succeeded and nothing completed with skips, or the
                phase produced no results.
    """
    if not statuses or not all(isinstance(s, str) for s in statuses):
        return state.RUN_FAILED
    if all(s == "SUCCEEDED" for s in statuses):
        return state.RUN_SUCCEEDED
    if any(s in ("SUCCEEDED", "PARTIAL") for s in statuses):
        return state.RUN_PARTIAL
    return state.RUN_FAILED


def _persist_supplier_results(run_id: int, results: list) -> None:
    """Best-effort. Losing a progress row must not hide the phase outcome."""
    for item in results:
        code = item.get("supplier")
        if not code:
            continue
        try:
            state.merge_supplier_import_progress(run_id, code, {
                "job_id": item.get("job_id"),
                "status": item.get("status"),
                "error": item.get("error"),
                "started_at": item.get("started_at"),
                "finished_at": item.get("finished_at"),
                "processed": item.get("processed"),
            })
        except Exception:
            logger.warning(
                "Could not record supplier %s on run %s", code, run_id,
                exc_info=True,
            )


def _fail_critical(run_id: int, phase: str, exc: BaseException) -> dict:
    """Orchestration itself failed. Do not start the next phase."""
    message = f"{type(exc).__name__}: {exc}"
    logger.exception("Catalog sync %s phase failed critically (run %s)",
                     phase, run_id)
    try:
        run = state.load_catalog_run(run_id)
    except Exception:
        logger.warning("Could not load catalog run %s after critical failure",
                       run_id, exc_info=True)
        run = None
    if not run or run.get("status") != state.RUN_RUNNING:
        return {
            "status": run.get("status") if run else state.RUN_FAILED,
            "run_id": run_id,
            "error": message,
        }
    error_details = {"phase": phase, "critical": True, "error": message}
    try:
        state.finish_catalog_run(run_id, state.RUN_FAILED, error_details)
    except Exception:
        logger.warning("Could not finish catalog run %s", run_id, exc_info=True)
    try:
        state.append_run_log(
            run_id, "ERROR", f"Catalog sync failed ({phase}): {message}",
        )
    except Exception:
        logger.warning("Could not log critical failure for run %s", run_id,
                       exc_info=True)
    try:
        _release_run_lock(state.load_catalog_run(run_id))
    except Exception:
        logger.warning("Could not release lock for run %s", run_id, exc_info=True)
    _notify_failure(
        run_id, state.RUN_FAILED, (run.get("trigger") or "manual"),
        [{"source": "orchestration", "name": phase, "status": state.RUN_FAILED,
          "error": message}],
    )
    return {"status": state.RUN_FAILED, "run_id": run_id, "error": message}


def _close_supplier_phase(run: dict, run_id: int, final: str,
                          normalized: list) -> dict:
    """Record supplier failures and stop before export.

    Export stays gated on a fully successful import phase (safe policy).
    Successful imports are already committed by their own jobs and are not
    rolled back here.
    """
    failed = [item for item in normalized if item.get("status") != "SUCCEEDED"]
    error_details = {
        "failed_suppliers": [
            {"supplier": item.get("supplier"), "status": item.get("status"),
             "error": item.get("error"), "processed": item.get("processed"),
             "started_at": item.get("started_at"),
             "finished_at": item.get("finished_at")}
            for item in failed
        ],
        "succeeded_suppliers": [
            item.get("supplier") for item in normalized
            if item.get("status") == "SUCCEEDED"
        ],
        "policy": "export skipped because a supplier import failed",
    }
    state.finish_catalog_run(run_id, final, error_details)
    if final == state.RUN_PARTIAL:
        message = ("Catalog sync partial — marketplace export skipped"
                   " (supplier import failed)")
    else:
        message = ("Catalog sync failed — marketplace export skipped"
                   " (supplier import failed)")
    state.append_run_log(run_id, "ERROR", message)
    _release_run_lock(state.load_catalog_run(run_id))
    _notify_failure(
        run_id, final, run.get("trigger") or "manual",
        [{"source": "supplier", "name": item.get("supplier"),
          "status": item.get("status"), "error": item.get("error")}
         for item in failed],
    )
    return {
        "status": final, "run_id": run_id,
        "failed_suppliers": [item.get("supplier") for item in failed],
        "suppliers": normalized,
    }


@celery_app.task(name="app.tasks.catalog_sync.after_supplier_imports")
def after_supplier_imports(results: list, run_id: int) -> dict:
    """Runs once all supplier import tasks finished (success or fail).

    Exports start ONLY when every enabled supplier import succeeded — an
    incomplete catalog must never be pushed to a marketplace (safe policy).
    A failed supplier does not undo suppliers that already succeeded.
    """
    try:
        return _after_supplier_imports(results, run_id)
    except Exception as exc:
        return _fail_critical(run_id, "import", exc)


def _after_supplier_imports(results: list, run_id: int) -> dict:
    run = state.load_catalog_run(run_id)
    if not run or run["status"] != state.RUN_RUNNING:
        return {"status": run["status"] if run else "unknown", "run_id": run_id}

    ok, why = assert_pipeline_run_active(run_id)
    if not ok:
        state.append_run_log(run_id, "WARNING",
                             f"Supplier phase callback ignored: {why}")
        return {"status": "ignored", "run_id": run_id, "reason": why}

    if not isinstance(results, list):
        raise RuntimeError(
            f"supplier phase returned {type(results).__name__}, not a list",
        )

    state.append_run_log(run_id, "INFO", "All suppliers completed")
    normalized = [_normalize_supplier_result(raw) for raw in results]
    _persist_supplier_results(run_id, normalized)
    final = _aggregate_stage_status([item.get("status") for item in normalized])

    if final != state.RUN_SUCCEEDED:
        return _close_supplier_phase(run, run_id, final, normalized)

    channels = state.resolve_enabled_channels()
    if not channels:
        state.append_run_log(run_id, "INFO",
                             "Catalog sync completed (no enabled channels)")
        state.finish_catalog_run(run_id, state.RUN_SUCCEEDED,
                                 {"note": "no enabled channels"})
        _release_run_lock(state.load_catalog_run(run_id))
        return {"status": "SUCCEEDED", "run_id": run_id, "exports": [],
                "suppliers": normalized}

    state.append_run_log(run_id, "INFO", "Export phase started")
    set_pipeline_stage(run_id, STAGE_EXPORT)
    export_refs = [
        {"channel": c["code"], "name": c.get("name") or c["code"],
         "status": "QUEUED", "started_at": None, "finished_at": None,
         "error": None, "processed": None, "run_id": None}
        for c in channels
    ]
    export_sigs = [
        export_channel.s(channel_code=c["code"], run_id=run_id,
                         triggered_by_user_id=run.get("triggered_by_user_id"))
        for c in channels
    ]
    # Merge keeps the supplier records written above. Replacing the whole
    # progress document would drop them once export starts.
    state.merge_catalog_run_progress(
        run_id, {"phase": "export", "exports": export_refs},
    )
    _enqueue_exports(export_sigs, run_id)
    return {"status": "EXPORT_PHASE", "run_id": run_id,
            "channels": [c["code"] for c in channels]}


@celery_app.task(name="app.tasks.catalog_sync.after_channel_exports")
def after_channel_exports(results: list, run_id: int) -> dict:
    """Runs once all channel export tasks finished. Finalizes the run and
    releases the distributed lock.

    Does not enqueue anything. A channel that already returned SUCCEEDED
    stays succeeded when a sibling channel failed.
    """
    try:
        return _after_channel_exports(results, run_id)
    except Exception as exc:
        return _fail_critical(run_id, "export", exc)


def _after_channel_exports(results: list, run_id: int) -> dict:
    run = state.load_catalog_run(run_id)
    if not run or run["status"] != state.RUN_RUNNING:
        return {"status": run["status"] if run else "unknown", "run_id": run_id}

    ok, why = assert_pipeline_run_active(run_id)
    if not ok:
        state.append_run_log(run_id, "WARNING",
                             f"Export phase callback ignored: {why}")
        return {"status": "ignored", "run_id": run_id, "reason": why}

    if not isinstance(results, list):
        raise RuntimeError(
            f"export phase returned {type(results).__name__}, not a list",
        )

    state.append_run_log(run_id, "INFO", "All exports completed")
    export_info = [_normalize_export_result(raw) for raw in results]
    state.merge_catalog_run_progress(
        run_id, {"exports": export_info, "phase": "done"},
    )

    final = _aggregate_stage_status([item.get("status") for item in export_info])

    state.finish_catalog_run(run_id, final)
    state.append_run_log(run_id, "INFO", f"Catalog sync completed ({final})")
    _release_run_lock(state.load_catalog_run(run_id))
    if final in (state.RUN_FAILED, state.RUN_PARTIAL):
        _notify_failure(
            run_id, final, run.get("trigger") or "manual",
            [{"source": "channel", "name": item.get("channel"),
              "status": item.get("status"), "error": item.get("error")}
             for item in export_info
             if item.get("status") in ("FAILED", "PARTIAL")],
        )
    return {"status": final, "run_id": run_id, "exports": export_info}