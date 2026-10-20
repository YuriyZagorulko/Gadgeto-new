"""Shared bookkeeping for FEED channel exports (Prom.ua, Google Merchant).

A feed export is "render a file", so the only thing an export RUN has to
record is: which channel, how many items, and the diagnostics.  Before this
module that same insert into ``sync_runs`` was copy-pasted between the Celery
task, the generic manual-export endpoint and the per-channel admin API; every
copy could drift.  All three now call :func:`record_feed_export_run`.

The run is written to the EXISTING ``sync_runs`` table, so the generic
``/export/channels/{code}/history`` endpoint, the export-run status poller and
the admin history page work for feed channels with no Google-specific storage.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

logger = logging.getLogger("channels.feed_run")

#: ``sync_runs.run_type`` value used for a feed export.
FEED_RUN_TYPE = "EXPORT"


def feed_config_error(channel_code: str) -> Optional[str]:
    """Return why this feed channel cannot run right now, or ``None``.

    Per-channel requirements only:

    * ``prom``   - needs ``PROM_TOKEN`` (the marketplace account).
    * ``google`` - needs a public site URL, because the feed must carry
      absolute landing-page and image links and must never publish a
      ``localhost`` origin.

    Kept separate from the generator so a misconfiguration is reported as a
    clear 409 instead of a 500 from deep inside the XML builder.
    """
    code = (channel_code or "").strip().lower()
    if code == "prom":
        from app.channels.prom.client import is_prom_configured

        if not is_prom_configured():
            return "Prom.ua не налаштовано: не задано PROM_TOKEN."
        return None
    if code == "google":
        from app.channels.google.export import public_site_url

        if not public_site_url():
            return (
                "Google Merchant: не задано публічний URL сайту "
                "(CATALOG_SYNC_PUBLIC_BASE_URL або FRONTEND_URL). Фід не може "
                "містити localhost-посилання."
            )
        return None
    return None


def record_feed_export_run(
    channel_id: int,
    result: dict,
    user_id: Optional[int] = None,
    duration_seconds: Optional[float] = None,
    status: Optional[str] = None,
    extra: Optional[dict] = None,
) -> Optional[int]:
    """Persist one completed feed export into ``sync_runs``.

    When ``status`` is not given explicitly, it is derived from the result:
    ``SUCCEEDED`` when nothing was skipped, otherwise ``PARTIAL`` (the
    existing convention from ``app.channels.export_run.final_run_status``).
    An explicit ``status`` (e.g. FAILED from the worker) still wins.

    Returns the new ``sync_runs.id``, or ``None`` when the row could not be
    written (the feed file itself is already on disk at that point, so a
    bookkeeping failure is logged rather than raised — losing the file would be
    worse than losing its history row).
    """
    import psycopg2
    import psycopg2.extras

    from app.core.db_connect import DB

    stats = result.get("stats") or {}
    exported = result.get("item_count", result.get("product_count", 0)) or 0
    catalog_total = stats.get("catalog_total", exported)
    skipped = stats.get("skipped", 0)

    if status is None:
        # Prefer a status already computed by the generator (Google sets
        # stats["run_status"]); otherwise derive it Prom-parity style:
        # any skip turns an unqualified SUCCEEDED into PARTIAL.
        candidate = str(
            result.get("status") or stats.get("run_status") or ""
        ).strip().upper()
        run_status = candidate if candidate else (
            "SUCCEEDED" if not skipped else "PARTIAL"
        )
    else:
        run_status = (status or "SUCCEEDED").strip().upper() or "SUCCEEDED"
    payload = {
        "feed_path": result.get("path"),
        "feed_url": result.get("url"),
        "stats": stats,
        "generated_at": result.get("generated_at"),
    }
    if extra:
        payload.update(extra)

    duration_sec = float(duration_seconds or 0.0)

    conn = psycopg2.connect(DB)
    conn.autocommit = True
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            cur.execute(
                """INSERT INTO sync_runs
                       (channel_id, run_type, status, total_count,
                        processed_count, created_count, skipped_count,
                        progress_json, current_stage, triggered_by_user_id,
                        started_at, finished_at, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                           'feed export', %s,
                           NOW() - make_interval(secs => GREATEST(%s, 0)),
                           NOW(), NOW(), NOW())
                   RETURNING id""",
                (
                    channel_id,
                    FEED_RUN_TYPE,
                    run_status,
                    catalog_total,
                    exported,
                    exported,
                    skipped,
                    json.dumps(payload, ensure_ascii=False),
                    user_id,
                    duration_sec,
                ),
            )
            return int(cur.fetchone()["id"])
        finally:
            cur.close()
    except Exception:
        logger.warning(
            "Feed export completed but the sync_runs row could not be written",
            exc_info=True,
        )
        return None
    finally:
        conn.close()


__all__ = ["FEED_RUN_TYPE", "feed_config_error", "record_feed_export_run"]
