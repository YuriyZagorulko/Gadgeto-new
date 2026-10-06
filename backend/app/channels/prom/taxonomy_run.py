"""Prom.ua taxonomy refresh runner (background job).

Mirrors the Rozetka taxonomy_run.py pattern with PromTaxonomyService.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Optional

import psycopg2
import psycopg2.extras

from app.channels.prom.taxonomy import PromTaxonomyService, PromTaxonomyError
from app.channels.rozetka.taxonomy_run import (
    TaxonomyRunBusy,
    reconcile_stale_runs,
    start_taxonomy_refresh,
    run_taxonomy_refresh as _rz_run,
    get_taxonomy_run_status,
)
from app.core.db_connect import DB

logger = logging.getLogger("prom.taxonomy_run")


PROM_CHANNEL_ID = 2


def start_prom_taxonomy_refresh(channel_id: int, user_id: Optional[int] = None) -> int:
    """Create a QUEUED Prom taxonomy run for the channel.

    Mirrors ``rozetka.taxonomy_run.start_taxonomy_refresh``: same table
    (``sync_runs``, ``run_type='TAXONOMY'``), same stale-run reconciliation,
    same per-channel busy guard.  Returns the new run id.  Raises
    ``TaxonomyRunBusy`` if a taxonomy run is already QUEUED/RUNNING for this
    channel.
    """
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            reconcile_stale_runs(cur)
        except Exception:
            pass

        cur.execute(
            "SELECT count(*) AS c FROM sync_runs WHERE channel_id=%s"
            " AND run_type='TAXONOMY' AND status IN ('QUEUED','RUNNING')",
            (channel_id,),
        )
        if cur.fetchone()["c"]:
            raise TaxonomyRunBusy(
                "Таксономія Prom вже оновлюється. Дочекайтесь завершення поточного оновлення."
            )

        cur.execute(
            """INSERT INTO sync_runs
               (channel_id, run_type, status, total_count, processed_count,
                progress_json, heartbeat_at, triggered_by_user_id,
                started_at, created_at, updated_at)
               VALUES (%s, 'TAXONOMY', 'QUEUED', 0, 0, %s, NOW(), %s,
                       NOW(), NOW(), NOW())
               RETURNING id""",
            (channel_id, json.dumps({"logs": [], "errors": 0}), user_id),
        )
        run_id = cur.fetchone()["id"]
        cur.close()
        return run_id
    finally:
        conn.close()


def run_prom_taxonomy_refresh(channel_id: int, run_id: int) -> dict:
    """Run a full Prom.ua taxonomy refresh for the channel, updates sync_runs.

    Follows the exact same pattern as rozetka.taxonomy_run.run_taxonomy_refresh
    but uses PromTaxonomyService instead of RozetkaTaxonomyService.
    """
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    progress: dict = {
        "logs": [],
        "errors": 0,
        "categories": {"total": 0, "processed": 0, "created": 0, "updated": 0},
        "current_operation": "Prom.ua taxonomy refresh starting...",
    }
    _MAX_LOGS = 300

    def _log(level: str, msg: str) -> None:
        if len(progress["logs"]) >= _MAX_LOGS:
            progress["logs"].pop(0)
        progress["logs"].append(
            f"{datetime.now().isoformat()} [{level}] {msg}"
        )

    _last_write: list[float] = [0.0]
    _WRITE_EVERY = 0.7

    def _flush(force: bool = False) -> None:
        now = time.time()
        if not force and (now - _last_write[0]) < _WRITE_EVERY:
            return
        _last_write[0] = now
        try:
            cur.execute(
                """UPDATE sync_runs
                   SET progress_json=%s, current_stage=%s, heartbeat_at=NOW(),
                       total_count=%s, processed_count=%s, updated_at=NOW()
                   WHERE id=%s""",
                (json.dumps(progress, ensure_ascii=False),
                 progress["current_operation"],
                 progress["categories"]["total"],
                 progress["categories"]["processed"],
                 run_id),
            )
        except Exception:
            pass

    def _progress_cb(stage: str, processed: int, total: int, message: str) -> None:
        stage = stage or "run"
        if stage == "categories":
            progress["categories"]["total"] = total or progress["categories"]["total"]
            progress["categories"]["processed"] = processed
            progress["current_operation"] = message or "Категорії"
            _log("INFO", message)
        elif stage == "init":
            progress["current_operation"] = message or "Таксономія Prom.ua оновлюється"
            _log("INFO", message or "Taxonomy refresh started")
        elif stage == "fetch":
            progress["current_operation"] = message or "Завантаження категорій"
            _log("INFO", message)
        else:
            _log("INFO", message)
        _flush(force=(stage in ("init", "fetch")))

    # Mark RUNNING
    cur.execute(
        "UPDATE sync_runs SET status='RUNNING', heartbeat_at=NOW(), updated_at=NOW() WHERE id=%s",
        (run_id,),
    )
    _flush(force=True)

    try:
        service = PromTaxonomyService()
        stats = service.refresh(channel_id, "prom", progress_cb=_progress_cb)

        progress["categories"]["created"] = stats.get("categories_created", 0)
        progress["categories"]["updated"] = stats.get("categories_updated", 0)
        progress["errors"] = stats.get("errors", 0)

        final_status = "SUCCEEDED" if progress["errors"] == 0 else "PARTIAL"
        progress["current_operation"] = "Completed" if final_status == "SUCCEEDED" else "Completed with warnings"
        _log("INFO",
             f"Prom.ua taxonomy refresh completed "
             f"(categories={progress['categories']['total']}, "
             f"created={progress['categories']['created']}, "
             f"updated={progress['categories']['updated']}, "
             f"errors={progress['errors']})")

        cur.execute(
            """UPDATE sync_runs
               SET status=%s, finished_at=NOW(), heartbeat_at=NOW(), updated_at=NOW(),
                   created_count=%s, updated_count=%s, failed_count=%s,
                   total_count=%s, processed_count=%s,
                   progress_json=%s, current_stage=%s
               WHERE id=%s""",
            (final_status,
             progress["categories"]["created"], progress["categories"]["updated"],
             progress["errors"],
             progress["categories"]["total"], progress["categories"]["processed"],
             json.dumps(progress, ensure_ascii=False),
             progress["current_operation"],
             run_id),
        )
        return {"success": True, "run_id": run_id, "status": final_status}
    except Exception as exc:
        progress["errors"] = int(progress.get("errors") or 0) + 1
        progress["current_operation"] = "Failed"
        _log("ERROR", f"Prom.ua taxonomy refresh failed: {exc}")
        _flush(force=True)
        try:
            cur.execute(
                "UPDATE sync_runs SET status='FAILED', finished_at=NOW(), updated_at=NOW(), "
                "failed_count=%s, progress_json=%s, current_stage='Failed' WHERE id=%s",
                (progress["errors"], json.dumps(progress, ensure_ascii=False), run_id),
            )
        except Exception:
            pass
        return {"success": False, "status": "FAILED", "error": str(exc)}
    finally:
        try:
            cur.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


__all__ = ["start_prom_taxonomy_refresh", "run_prom_taxonomy_refresh"]
