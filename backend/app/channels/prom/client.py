"""Prom.ua API client — async HTTP client for the Prom.ua Public API.

Uses ``PROM_TOKEN`` from config as a Bearer token for every request.
Base URL defaults to ``https://my.prom.ua/api/v1``.

All methods that modify prices/stock use bulk endpoints and chunk their input
into batches of at most ``_CHUNK_SIZE`` items.  No per-product HTTP requests
are ever made.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from app.channels.prom.errors import (
    PromApiAuthError,
    PromApiError,
    PromApiRateLimitError,
    PromApiTimeoutError,
)
from app.core.config import settings

logger = logging.getLogger("prom.client")

# The base URL for the Prom.ua Public API v1
PROM_API_BASE = "https://my.prom.ua/api/v1"

# Max items per bulk request (Prom.ua recommends up to 100)
_CHUNK_SIZE = 100

# Default request timeout for non-bulk operations
_DEFAULT_TIMEOUT = 30.0

# Bulk operation timeout (larger because of payload size)
_BULK_TIMEOUT = 60.0

# Never log tokens / Authorization values if they leak into an exception.
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+=/]+")


def redact_secrets(text: str) -> str:
    """Strip bearer tokens from a string that may be logged or stored."""
    return _BEARER_RE.sub("Bearer [redacted]", text or "")



def is_prom_configured() -> bool:
    """Whether Prom.ua can actually be used (PROM_TOKEN must be set)."""
    token = (settings.PROM_TOKEN or "").strip()
    return bool(token)


def is_prom_enabled() -> bool:
    """Alias: Prom.ua is considered enabled when configured."""
    return is_prom_configured()


class PromApiClient:
    """Async HTTP client for the Prom.ua Public API v1.
    """

    def __init__(
        self,
        base_url: str = PROM_API_BASE,
        token: Optional[str] = None,
    ) -> None:
        token = token or (settings.PROM_TOKEN or "").strip()
        if not token:
            raise PromApiAuthError(
                "Prom.ua is not configured: PROM_TOKEN is empty."
            )
        self._base_url = base_url.rstrip("/")
        self._token = token

    async def __aenter__(self) -> "PromApiClient":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Optional[dict] = None,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> Any:
        """Make an authenticated HTTP request."""
        url = f"{self._base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.request(
                    method, url, headers=headers,
                    json=json_body, params=params,
                )
        except httpx.TimeoutException as e:
            raise PromApiTimeoutError(
                f"Prom.ua request timed out: {redact_secrets(str(e))}"
            ) from e
        except httpx.RequestError as e:
            raise PromApiError(
                f"Prom.ua network error: {redact_secrets(str(e))}"
            ) from e

        body = redact_secrets((resp.text or "")[:500])
        if resp.status_code == 401:
            raise PromApiAuthError("Prom.ua auth failed (token rejected).")
        if resp.status_code == 403:
            raise PromApiError("Prom.ua access denied (403).")
        if resp.status_code == 429:
            raise PromApiRateLimitError(
                f"Prom.ua rate limited (429): {body}")
        if resp.status_code >= 500:
            raise PromApiError(
                f"Prom.ua server error ({resp.status_code}): {body}")
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise PromApiError(
                f"Prom.ua HTTP {resp.status_code}: {body}") from e

        if not resp.text.strip():
            return {}
        try:
            return resp.json()
        except ValueError as e:
            raise PromApiError(
                f"Invalid JSON from Prom.ua: {redact_secrets(str(e))}"
            ) from e

    async def test_connection(self) -> dict:
        """Verify the token by calling GET /groups/list?limit=1.
        
        Returns the shop info or group data indicating a valid connection.
        """
        return await self._request("GET", "/groups/list", params={"limit": 1})

    async def trigger_import_by_url(self, file_url: str) -> dict:
        """Trigger a full catalog import from a YML/CSV file URL.

        Official Prom.ua Public API: ``POST /products/import_url``.
        Prom fetches the already-published Gadgeto YML feed; this is the
        operation that matches the cabinet "import from URL" action.
        ``POST /products/import_file`` would upload a file body instead and
        is not used — the public feed URL is the existing source of truth.
        """
        return await self._request(
            "POST", "/products/import_url",
            json_body={"url": file_url},
            timeout=_BULK_TIMEOUT,
        )

    async def get_import_status(self, import_id: str) -> dict:
        """Poll a previously started import (GET /products/import/status/{id})."""
        import_id = str(import_id or "").strip()
        if not import_id:
            raise PromApiError("Prom.ua import status requires an import id.")
        return await self._request(
            "GET", f"/products/import/status/{import_id}",
        )

    async def update_products_prices_and_quantities_bulk(
        self, products_chunk: list[dict]
    ) -> dict:
        """Bulk update prices/stock/availability (POST /products/edit_by_external_id)."""
        return await self._request(
            "POST", "/products/edit_by_external_id",
            json_body=products_chunk,
            timeout=_BULK_TIMEOUT,
        )

    async def get_orders_list(
        self,
        status: Optional[str] = None,
        limit: int = 100,
        last_id: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> dict:
        """Fetch orders from Prom.ua (GET /orders/list)."""
        params: dict[str, Any] = {"limit": min(limit, 100)}
        if status:
            params["status"] = status
        if last_id is not None:
            params["last_id"] = last_id
        if date_from:
            params["date_from"] = date_from
        if date_to:
            params["date_to"] = date_to
        return await self._request("GET", "/orders/list", params=params)

    async def set_order_status_bulk(
        self,
        order_ids: list[int],
        status: str,
        cancellation_reason: Optional[str] = None,
        cancellation_text: Optional[str] = None,
    ) -> dict:
        """Bulk update order statuses (POST /orders/set_status)."""
        body: dict[str, Any] = {"ids": order_ids, "status": status}
        if cancellation_reason:
            body["cancellation_reason"] = cancellation_reason
        if cancellation_text:
            body["cancellation_text"] = cancellation_text
        return await self._request(
            "POST", "/orders/set_status",
            json_body=body,
            timeout=_BULK_TIMEOUT,
        )

    @staticmethod
    def chunk_items(items: list[dict], chunk_size: int = _CHUNK_SIZE):
        """Yield successive chunks of chunk_size items."""
        for i in range(0, len(items), chunk_size):
            yield items[i : i + chunk_size]


__all__ = [
    "PromApiClient",
    "PromApiError",
    "PromApiAuthError",
    "PromApiRateLimitError",
    "PromApiTimeoutError",
    "is_prom_configured",
    "is_prom_enabled",
    "redact_secrets",
    "_CHUNK_SIZE",
]
