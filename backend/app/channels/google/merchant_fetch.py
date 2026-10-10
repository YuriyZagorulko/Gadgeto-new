"""Optional Google Merchant API fetch of the EXISTING URL data source.

Gadgeto's product source in Merchant Center is the public RSS feed at
``/static/exports/google-merchant.xml``.  This module never creates a second
data source.  When Merchant API credentials are absent the caller still
rewrites that file; Google then picks it up on Merchant Center's own
schedule.  File generation alone is not treated as proof that Google
processed the products — callers must persist ``merchant_processing``.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("channels.google.merchant_fetch")

MERCHANT_API_BASE = "https://merchantapi.googleapis.com/datasources/v1"
_FETCH_TIMEOUT = 30.0
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+=/]+")


def _redact(text: str) -> str:
    return _BEARER_RE.sub("Bearer [redacted]", text or "")


def is_merchant_api_configured() -> bool:
    return bool(
        (settings.GOOGLE_MERCHANT_ACCOUNT_ID or "").strip()
        and (settings.GOOGLE_MERCHANT_DATASOURCE_ID or "").strip()
        and (settings.GOOGLE_MERCHANT_ACCESS_TOKEN or "").strip()
    )


def _fetch_url(account_id: str, datasource_id: str) -> str:
    return (
        f"{MERCHANT_API_BASE}/accounts/{account_id}"
        f"/dataSources/{datasource_id}:fetch"
    )


def fetch_merchant_datasource(
    *,
    account_id: Optional[str] = None,
    datasource_id: Optional[str] = None,
    access_token: Optional[str] = None,
    http_post: Optional[Any] = None,
) -> dict:
    """Ask Merchant Center to fetch the already-configured URL feed.

    Returns a result dict with ``status``:

    * ``not_configured`` — no Merchant API credentials; feed file is the
      integration.  Caller must not claim Google processed products.
    * ``fetch_accepted`` — Merchant API accepted the fetch request.
    * ``fetch_failed`` — auth / timeout / HTTP / invalid response.
    """
    account = (account_id or settings.GOOGLE_MERCHANT_ACCOUNT_ID or "").strip()
    datasource = (
        datasource_id or settings.GOOGLE_MERCHANT_DATASOURCE_ID or ""
    ).strip()
    token = (access_token or settings.GOOGLE_MERCHANT_ACCESS_TOKEN or "").strip()
    if not (account and datasource and token):
        return {
            "status": "not_configured",
            "merchant_processing": "unverified",
            "note": (
                "Google Merchant API is not configured. The feed file was "
                "updated; Merchant Center will fetch it on its own schedule. "
                "Product processing by Google was not verified."
            ),
        }

    url = _fetch_url(account, datasource)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    poster = http_post or _http_post
    try:
        status_code, payload, raw = poster(url, headers)
    except httpx.TimeoutException as exc:
        return {
            "status": "fetch_failed",
            "merchant_processing": "fetch_failed",
            "error_type": "timeout",
            "error": _redact(f"Google Merchant fetch timed out: {exc}"),
        }
    except httpx.RequestError as exc:
        return {
            "status": "fetch_failed",
            "merchant_processing": "fetch_failed",
            "error_type": "network",
            "error": _redact(f"Google Merchant network error: {exc}"),
        }
    except Exception as exc:
        logger.exception("Google Merchant fetch failed unexpectedly")
        return {
            "status": "fetch_failed",
            "merchant_processing": "fetch_failed",
            "error_type": "unexpected",
            "error": _redact(f"{type(exc).__name__}: {exc}"),
        }

    if status_code in (200, 201, 202, 204):
        return {
            "status": "fetch_accepted",
            "merchant_processing": "fetch_accepted",
            "http_status": status_code,
            "response": payload if isinstance(payload, dict) else None,
        }
    # A fetch already in flight is success for our purpose — do not start another.
    if status_code == 409:
        return {
            "status": "fetch_accepted",
            "merchant_processing": "fetch_accepted",
            "http_status": status_code,
            "note": "Merchant Center is already fetching this data source.",
        }
    error_type = "api"
    if status_code in (401, 403):
        error_type = "auth"
    elif status_code == 429:
        error_type = "rate_limit"
    elif status_code >= 500:
        error_type = "server"
    return {
        "status": "fetch_failed",
        "merchant_processing": "fetch_failed",
        "error_type": error_type,
        "http_status": status_code,
        "error": _redact(
            f"Google Merchant fetch HTTP {status_code}: {(raw or '')[:300]}"
        ),
    }


def _http_post(url: str, headers: dict) -> tuple[int, Any, str]:
    with httpx.Client(timeout=_FETCH_TIMEOUT) as client:
        resp = client.post(url, headers=headers, json={})
    raw = resp.text or ""
    payload: Any = None
    if raw.strip():
        try:
            payload = resp.json()
        except ValueError:
            payload = None
    return resp.status_code, payload, raw


__all__ = [
    "MERCHANT_API_BASE",
    "fetch_merchant_datasource",
    "is_merchant_api_configured",
]
