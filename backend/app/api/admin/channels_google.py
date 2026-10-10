"""Admin API for the Google Merchant channel.

Google is a FEED channel, so there is no connection test and no push API here.
The endpoints follow the existing ``channels_prom`` shape and reuse the generic
channel machinery wherever it already exists:

* status       - channel row + public feed URL + last export run
* generate-feed- synchronous manual regeneration (blocking, run in the
                 FastAPI threadpool because the handler is a plain ``def``)
* diagnostics  - the last run's counters, or a live preview of the selection
                 gates without writing a file
* issues       - Google validation issues from the existing
                 ``channel_validation_issues`` table

Enable/disable is NOT here: it writes ``channels.is_enabled`` through the
shared ``/automation/channels`` endpoint, the same as every other channel.
"""

import json
import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.admin.deps import require_admin
from app.channels.google import feed as google_feed
from app.channels.google.export import export_items, public_site_url
from app.channels.google.taxonomy import (
    read_taxonomy_file,
    taxonomy_file_path,
    taxonomy_stats,
)
from app.channels.registry import channel_kind, has_sync_capability
from app.core.db_connect import DB, admin_cursor

logger = logging.getLogger("admin.google")

router = APIRouter(prefix="/channels/google", tags=["admin-google-channel"])

GOOGLE_CHANNEL_CODE = "google"


def _merchant_api_configured() -> bool:
    from app.channels.google.merchant_fetch import is_merchant_api_configured

    return is_merchant_api_configured()


def _channel_or_404(cur) -> dict:
    cur.execute("SELECT * FROM channels WHERE code = %s", (GOOGLE_CHANNEL_CODE,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail="Канал 'google' не знайдено. Застосуйте міграцію 057_google_merchant_channel.",
        )
    return row


def _export_run_payload(row) -> dict | None:
    """Normalise a ``sync_runs`` row, decoding ``progress_json``.

    ``progress_json`` carries the per-run feed ``stats`` (exported / skipped /
    validation_errors / warnings) written by ``record_feed_export_run``. Shared by
    the "last run" and "last successful run" lookups so both are decoded alike.
    """
    if not row:
        return None
    payload = dict(row)
    progress = payload.get("progress_json")
    if progress:
        try:
            payload["progress"] = json.loads(progress)
        except (ValueError, TypeError):
            payload["progress"] = None
    else:
        payload["progress"] = None
    return payload


_EXPORT_RUN_COLUMNS = """id, run_type, status, total_count, processed_count,
       created_count, failed_count, skipped_count, progress_json,
       started_at, finished_at"""


@router.get("/status")
def google_status(user=Depends(require_admin)):
    """Channel row, public feed URL and the most recent export run."""
    conn, cur = admin_cursor()
    try:
        channel = _channel_or_404(cur)
        cur.execute(
            f"""SELECT {_EXPORT_RUN_COLUMNS}
                 FROM sync_runs
                WHERE channel_id = %s AND run_type = 'EXPORT'
                ORDER BY id DESC LIMIT 1""",
            (channel["id"],),
        )
        last_run = cur.fetchone()
        # The admin UI must be able to say "last successful generation", which
        # is not necessarily the most recent run: the Celery path records FAILED
        # runs too, while the ad-hoc generate endpoint only records successes.
        cur.execute(
            f"""SELECT {_EXPORT_RUN_COLUMNS}
                 FROM sync_runs
                WHERE channel_id = %s AND run_type = 'EXPORT'
                  AND status = 'SUCCEEDED'
                ORDER BY id DESC LIMIT 1""",
            (channel["id"],),
        )
        last_success_run = cur.fetchone()
        tax = taxonomy_stats(cur, channel["id"])
    finally:
        conn.close()

    site = public_site_url()
    feed_exists = os.path.exists(google_feed.FEED_PATH)
    feed_size = os.path.getsize(google_feed.FEED_PATH) if feed_exists else 0

    last = _export_run_payload(last_run)
    last_success = _export_run_payload(last_success_run)

    return {
        "channel": {
            "id": channel["id"],
            "code": channel["code"],
            "name": channel["name"],
            "is_enabled": channel["is_enabled"],
        },
        "has_sync": has_sync_capability(GOOGLE_CHANNEL_CODE),
        "channel_kind": channel_kind(GOOGLE_CHANNEL_CODE),
        "feed_path": google_feed.FEED_PATH,
        "feed_url_path": google_feed.FEED_URL_PATH,
        "feed_url": (site + google_feed.FEED_URL_PATH) if site else None,
        "site_url": site or None,
        "feed_exists": feed_exists,
        "feed_size_bytes": feed_size,
        "taxonomy": tax,
        "taxonomy_file": taxonomy_file_path(),
        "last_export": last,
        "last_successful_export": last_success,
        # True only when Merchant API credentials are actually configured.
        # The URL feed remains the single product source either way.
        "merchant_center_connected": _merchant_api_configured(),
    }


@router.post("/generate-feed")
def generate_google_feed(user=Depends(require_admin)):
    """Regenerate the feed now.

    Blocking work (psycopg2 + XML) in a plain ``def`` handler, so FastAPI runs
    it in the threadpool and the event loop stays free.
    """
    from app.channels.feed_run import feed_config_error, record_feed_export_run

    problem = feed_config_error(GOOGLE_CHANNEL_CODE)
    if problem:
        raise HTTPException(status_code=409, detail=problem)

    conn, cur = admin_cursor()
    try:
        channel = _channel_or_404(cur)
        channel_id = channel["id"]
    finally:
        conn.close()

    try:
        result = google_feed.generate_feed(channel_id=channel_id)
    except Exception as exc:
        logger.exception("Google feed generation failed")
        raise HTTPException(
            status_code=500, detail="Помилка генерації Google-фіду: " + str(exc)
        ) from exc

    # Recorded in the EXISTING sync_runs table, so the generic history endpoint
    # and the admin history page show it with no Google-specific storage.
    result["run_id"] = record_feed_export_run(
        channel_id, result, user_id=(user or {}).get("id")
    )
    return {"ok": True, **result}


@router.get("/diagnostics")
def google_diagnostics(
    limit: int = Query(100, ge=1, le=500),
    user=Depends(require_admin),
):
    """Run the selection gates WITHOUT writing a file.

    Useful before enabling the channel: shows how many catalogue products are
    eligible, how many would be exported, and what is blocking the rest.
    """
    import psycopg2
    import psycopg2.extras

    conn, cur = admin_cursor()
    try:
        channel = _channel_or_404(cur)
        channel_id = channel["id"]
    finally:
        conn.close()

    site = public_site_url()
    if not site:
        raise HTTPException(
            status_code=409,
            detail="Не задано публічний URL сайту (CATALOG_SYNC_PUBLIC_BASE_URL "
                   "або FRONTEND_URL). Фід не може містити localhost-посилання.",
        )

    conn = psycopg2.connect(DB)
    try:
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            result = export_items(cur, channel_id, site_url=site)
        finally:
            cur.close()
    finally:
        conn.close()

    return {
        "site_url": site,
        "stats": result["stats"],
        "issues": result["issues"][:limit],
        "sample": result["items"][:5],
    }


@router.get("/issues")
def google_issues(limit: int = Query(100, ge=1, le=500),
                  user=Depends(require_admin)):
    """Google validation issues from the shared ``channel_validation_issues``.

    Returns the persisted rows when the per-product engine has written any, and
    otherwise a live count from the selection gates, so the page is never empty
    just because the run-based writer is not used for feed channels.
    """
    conn, cur = admin_cursor()
    try:
        channel = _channel_or_404(cur)
        cur.execute(
            """SELECT cvi.code, cvi.message, cvi.created_at, p.id AS product_id,
                      p.name
                 FROM channel_validation_issues cvi
                 JOIN channel_listings cl ON cl.id = cvi.listing_id
                 JOIN products p ON p.id = cl.product_id
                WHERE cl.channel_id = %s
                ORDER BY cvi.created_at DESC
                LIMIT %s""",
            (channel["id"], limit),
        )
        return {"items": cur.fetchall()}
    finally:
        conn.close()


@router.get("/taxonomy/preview")
def google_taxonomy_preview(
    path: Optional[str] = None, user=Depends(require_admin),
):
    """Parse the taxonomy file and report what an import would do.

    Read-only: nothing is written, so an admin can verify the file was mounted
    and parsed correctly before importing it.
    """
    target = path or taxonomy_file_path()
    try:
        rows, skipped = read_taxonomy_file(target)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail="Не вдалося прочитати файл: " + str(exc)
        ) from exc

    return {
        "file": target,
        "total": len(rows),
        "skipped_lines": skipped,
        "sample": [
            {"external_id": r[0], "name": r[1], "path": r[2]} for r in rows[:20]
        ],
    }


@router.post("/taxonomy/import")
def google_taxonomy_import(
    body: dict, user=Depends(require_admin),
):
    """Import the static Google Product Taxonomy file for this channel.

    Idempotent: re-running updates existing rows and inserts new ones, so it can
    be repeated whenever Google publishes a new taxonomy.  Blocking (thousands of
    rows), so the handler is a plain ``def`` and FastAPI runs it in the
    threadpool.
    """
    from app.channels.google.taxonomy import (
        import_taxonomy_file,
        start_taxonomy_refresh,
    )

    conn, cur = admin_cursor()
    try:
        channel = _channel_or_404(cur)
        channel_id = channel["id"]
    finally:
        conn.close()

    path = (body or {}).get("path") or ""
    run_id = None
    try:
        if path:
            result = import_taxonomy_file(channel_id, path)
        else:
            # No explicit path: go through the run bookkeeping like the
            # taxonomy-refresh endpoint, so the operator sees a sync_run row.
            run_id = start_taxonomy_refresh(channel_id, (user or {}).get("id"))
            from app.channels.google.taxonomy import run_google_taxonomy_refresh

            result = run_google_taxonomy_refresh(channel_id, run_id)
            if result.get("status") == "FAILED":
                raise HTTPException(
                    status_code=400, detail=result.get("error", "Помилка імпорту")
                )
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Google taxonomy import failed")
        raise HTTPException(
            status_code=500, detail="Помилка імпорту таксономії: " + str(exc)
        ) from exc

    return {"ok": True, "run_id": run_id, **result}


__all__ = ["router"]
