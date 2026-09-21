"""Prom.ua API client — async HTTP client for the Prom.ua Public API.

Uses ``PROM_TOKEN`` from config as a Bearer token for every request.
Base URL defaults to ``https://my.prom.ua/api/v1``.

All methods that modify prices/stock use bulk endpoints and chunk their input
into batches of at most ``_CHUNK_SIZE`` items.  No per-product HTTP requests
are ever made.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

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



def is_prom_configured() -> bool:
    """Whether Prom.ua can actually be used (PROM_TOKEN must be set)."""
    token = (settings.PROM_TOKEN or "").strip()
    return bool(token)


def is_prom_enabled() -> bool:
    """Alias: Prom.ua is considered enabled when configured."""
    return is_prom_configured()


class PromApiError(Exception):
    """Generic Prom.ua API error."""


class PromApiAuthError(PromApiError):
    """Raised when authentication fails (wrong / revoked token)."""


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
            raise PromApiError(f"Prom.ua request timed out: {e}") from e
        except httpx.RequestError as e:
            raise PromApiError(f"Prom.ua network error: {e}") from e

        if resp.status_code == 401:
            raise PromApiAuthError("Prom.ua auth failed (token rejected).")
        if resp.status_code == 403:
            raise PromApiError("Prom.ua access denied (403).")
        if resp.status_code >= 500:
            raise PromApiError(
                f"Prom.ua server error ({resp.status_code}): {resp.text[:500]}")
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise PromApiError(
                f"Prom.ua HTTP {resp.status_code}: {resp.text[:500]}") from e

        if not resp.text.strip():
            return {}
        try:
            return resp.json()
        except ValueError as e:
            raise PromApiError(f"Invalid JSON from Prom.ua: {e}") from e

    async def test_connection(self) -> dict:
        """Verify the token by calling GET /groups/list?limit=1.
        
        Returns the shop info or group data indicating a valid connection.
        """
        return await self._request("GET", "/groups/list", params={"limit": 1})

    async def trigger_import_by_url(self, file_url: str) -> dict:
        """Trigger a full catalog import from a YML/CSV file URL (POST /products/import_url)."""
        return await self._request(
            "POST", "/products/import_url",
            json_body={"url": file_url},
            timeout=_BULK_TIMEOUT,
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
    "is_prom_configured",
    "is_prom_enabled",
    "_CHUNK_SIZE",
]
