"""Trigger and poll a Prom.ua cabinet import from the published YML feed.

Gadgeto already writes ``static/exports/prom.xml``.  Updating that file is
not enough: Prom.ua does not pull it until an import is started.  The
documented operation that matches this workflow is
``POST /products/import_url`` followed by ``GET /products/import/status/{id}``.
``POST /products/import_file`` is the upload-body alternative and is not used.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from app.channels.prom.client import (
    PromApiAuthError,
    PromApiClient,
    PromApiError,
    PromApiRateLimitError,
    PromApiTimeoutError,
    redact_secrets,
)
from app.channels.prom.feed import FEED_URL_PATH
from app.core.config import settings

logger = logging.getLogger("prom.import_job")

_SUCCESS = frozenset({
    "done", "success", "succeeded", "successful", "completed", "complete",
    "finished", "ok", "imported",
})
_FAILED = frozenset({
    "error", "failed", "fail", "canceled", "cancelled", "aborted", "rejected",
})
_RUNNING = frozenset({
    "pending", "queued", "waiting", "running", "processing", "in_progress",
    "in-progress", "started", "new",
})


def public_feed_url(public_base_url: str = "") -> str:
    """URL Prom.ua should fetch. Prefers the cabinet-configured override."""
    override = (settings.PROM_FEED_PUBLIC_URL or "").strip()
    if override:
        return override
    base = (
        (public_base_url or "").strip()
        or (settings.CATALOG_SYNC_PUBLIC_BASE_URL or "").strip()
        or (settings.FRONTEND_URL or "").strip()
    ).rstrip("/")
    if not base:
        return ""
    return base + FEED_URL_PATH


def parse_import_id(payload: Any) -> Optional[str]:
    """Extract the Prom import job id from a documented or wrapped response."""
    if isinstance(payload, (int, float)) and not isinstance(payload, bool):
        return str(int(payload))
    if isinstance(payload, str):
        value = payload.strip()
        return value or None
    if not isinstance(payload, dict):
        return None
    for key in ("id", "import_id", "job_id", "task_id"):
        raw = payload.get(key)
        if raw is None or raw == "":
            continue
        return str(raw)
    data = payload.get("data")
    if isinstance(data, dict):
        return parse_import_id(data)
    return None


def classify_import_status(payload: Any) -> str:
    """Map a Prom status payload to ``succeeded`` / ``failed`` / ``running``."""
    if not isinstance(payload, dict):
        return "running"
    raw = (
        payload.get("status")
        or payload.get("state")
        or payload.get("result")
        or ""
    )
    if isinstance(raw, dict):
        raw = raw.get("status") or raw.get("state") or ""
    key = str(raw).strip().lower().replace(" ", "_")
    if key in _SUCCESS:
        return "succeeded"
    if key in _FAILED:
        return "failed"
    if key in _RUNNING or not key:
        return "running"
    # Unknown label: treat as running so a typo cannot mark the cycle success.
    return "running"


def _error_from_status(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "Prom.ua import failed"
    for key in ("error", "message", "detail", "error_message"):
        value = payload.get(key)
        if value:
            return redact_secrets(str(value))
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        return redact_secrets(str(errors[0]))
    if isinstance(errors, dict) and errors:
        return redact_secrets(str(next(iter(errors.values()))))
    return "Prom.ua import failed"


async def trigger_and_watch_import(
    feed_url: str,
    *,
    poll_interval: Optional[int] = None,
    timeout: Optional[int] = None,
    sleep: Callable[[float], None] = time.sleep,
    on_progress: Optional[Callable[[], None]] = None,
    client: Optional[PromApiClient] = None,
) -> dict:
    """Start ``import_url`` and poll until Prom finishes or the timeout hits."""
    url = (feed_url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise PromApiError(
            "Prom.ua import_url needs a public http(s) feed URL."
        )

    interval = int(poll_interval or settings.PROM_IMPORT_POLL_INTERVAL_SEC)
    limit = int(timeout or settings.PROM_IMPORT_POLL_TIMEOUT_SEC)
    api = client or PromApiClient()

    try:
        trigger = await api.trigger_import_by_url(url)
    except PromApiAuthError:
        raise
    except PromApiRateLimitError:
        raise
    except PromApiTimeoutError:
        raise
    except PromApiError:
        raise

    import_id = parse_import_id(trigger)
    if not import_id:
        raise PromApiError(
            "Prom.ua import_url did not return an import job id."
        )

    # Some responses already carry a terminal status.
    kind = classify_import_status(trigger)
    last: Any = trigger
    if kind == "succeeded":
        return {
            "status": "SUCCEEDED",
            "import_id": import_id,
            "import_status": trigger,
        }
    if kind == "failed":
        return {
            "status": "FAILED",
            "import_id": import_id,
            "import_status": trigger,
            "error": _error_from_status(trigger),
        }

    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if on_progress:
            try:
                on_progress()
            except Exception:
                logger.debug("Prom import progress callback failed", exc_info=True)
        sleep(interval)
        last = await api.get_import_status(import_id)
        kind = classify_import_status(last)
        if kind == "succeeded":
            return {
                "status": "SUCCEEDED",
                "import_id": import_id,
                "import_status": last,
            }
        if kind == "failed":
            return {
                "status": "FAILED",
                "import_id": import_id,
                "import_status": last,
                "error": _error_from_status(last),
            }

    return {
        "status": "FAILED",
        "import_id": import_id,
        "import_status": last,
        "error": f"Prom.ua import #{import_id} timed out after {limit}s",
    }


def run_prom_cabinet_import(
    feed_url: str,
    *,
    poll_interval: Optional[int] = None,
    timeout: Optional[int] = None,
    sleep: Callable[[float], None] = time.sleep,
    on_progress: Optional[Callable[[], None]] = None,
    client: Optional[PromApiClient] = None,
) -> dict:
    """Synchronous wrapper for Celery / threadpool callers."""
    try:
        return asyncio.run(trigger_and_watch_import(
            feed_url,
            poll_interval=poll_interval,
            timeout=timeout,
            sleep=sleep,
            on_progress=on_progress,
            client=client,
        ))
    except PromApiAuthError as exc:
        return {"status": "FAILED", "error": str(exc), "error_type": "auth"}
    except PromApiRateLimitError as exc:
        return {"status": "FAILED", "error": str(exc), "error_type": "rate_limit"}
    except PromApiTimeoutError as exc:
        return {"status": "FAILED", "error": str(exc), "error_type": "timeout"}
    except PromApiError as exc:
        return {
            "status": "FAILED",
            "error": redact_secrets(str(exc)),
            "error_type": "api",
        }
    except Exception as exc:
        logger.exception("Prom.ua cabinet import failed unexpectedly")
        return {
            "status": "FAILED",
            "error": redact_secrets(f"{type(exc).__name__}: {exc}"),
            "error_type": "unexpected",
        }


__all__ = [
    "classify_import_status",
    "parse_import_id",
    "public_feed_url",
    "run_prom_cabinet_import",
    "trigger_and_watch_import",
]
