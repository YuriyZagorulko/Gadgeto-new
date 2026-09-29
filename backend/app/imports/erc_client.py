"""HTTP client for the documented ERC Web Services API.

Transport concerns only: credential injection, JSON requests, response
validation, explicit timeouts, throttling and retries. This module never
writes to the catalogue and never includes credentials in exceptions.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping, Optional, Sequence

import requests

from app.core.config import settings

DEFAULT_BASE_URL = "https://connect.erc.ua"
DEFAULT_LANG = "ua"
DEFAULT_TIMEOUT = (10.0, 90.0)
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_RETRY_BACKOFF = 1.0
DEFAULT_RATE_LIMIT_BACKOFF = 2.0
DEFAULT_REQUEST_INTERVAL = 0.35
MAX_RETRY_DELAY = 60.0

# Code 101 is explicitly documented as retryable. HTTP 408/425/429 and 5xx
# are transport-level transient states.
_RETRY_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_RETRY_API_CODES = frozenset({101})
# 103 (no email/pass) and 104 (user not found) are *credential* rejections.
_CREDENTIAL_API_CODES = frozenset({103, 104})
# 105/106/107 are *authorization* rejections: the credentials are accepted but
# the account/IP is not permitted to perform the requested operation.  The v1.40
# error list documents 106 as a bad-IP rejection and 107 as "no access to this
# operation", so these must not be reported as a wrong login.
_ACCESS_API_CODES = frozenset({105, 106, 107})
# Kept for backwards compatibility with existing importers/tests.
_AUTH_API_CODES = _CREDENTIAL_API_CODES | _ACCESS_API_CODES


class ERCError(RuntimeError):
    """Base error for the ERC integration."""


class ERCConfigError(ERCError):
    """Required ERC credentials are missing."""


class ERCAuthError(ERCError):
    """Credentials, static-IP allow-list, or account access was rejected.

    Carries the documented ERC ``ErrorCode`` so the import job/report can
    surface it (e.g. 107) without parsing the message text.
    """

    def __init__(self, message: str, error_code: Optional[int] = None):
        super().__init__(message)
        self.error_code = error_code


class ERCAccessError(ERCAuthError):
    """Credentials accepted, but the operation is not permitted for this account.

    Raised for the documented access codes 105/106/107.  It stays a subclass of
    :class:`ERCAuthError` so existing ``except ERCAuthError`` handling keeps
    working, while callers that care about the distinction can catch it.
    """


class ERCAPIError(ERCError):
    """ERC returned a documented application-level error."""

    def __init__(self, message: str, error_code: Optional[int] = None):
        super().__init__(message)
        self.error_code = error_code


class ERCResponseError(ERCError):
    """ERC returned malformed or unexpectedly shaped JSON."""


def _safe_message(value: Any, limit: int = 300) -> str:
    """Return a bounded, single-line API message without request payloads."""
    return " ".join(str(value or "").split())[:limit]


def _parse_flag(value: Any) -> Optional[bool]:
    """Parse boolean encodings used by the documented JSON examples."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "так", "та"}:
            return True
        if normalized in {"false", "0", "no", "ні", "нет"}:
            return False
    return None


def _parse_error_code(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _unwrap_jsonp(data: Any) -> Any:
    """Unwrap the optional ``d`` property shown in the documentation."""
    seen = 0
    while isinstance(data, dict) and "d" in data and len(data) == 1 and seen < 2:
        data = data.get("d")
        seen += 1
    return data


def _envelope_error(data: Any) -> Optional[tuple[Optional[int], str]]:
    """Return ``(code, message)`` for a documented error envelope."""
    data = _unwrap_jsonp(data)
    if not isinstance(data, dict):
        return None
    if not any(key in data for key in ("IsError", "ErrorCode", "ResultMessages")):
        return None
    code = _parse_error_code(data.get("ErrorCode"))
    is_error = _parse_flag(data.get("IsError"))
    if is_error is not True and (code is None or code == 0):
        return None
    message = _safe_message(data.get("ResultMessages") or "ERC API error")
    return code, message


def _success_data(data: Any) -> Any:
    """Return endpoint data from a plain value or an API envelope."""
    data = _unwrap_jsonp(data)
    if isinstance(data, dict) and any(
        key in data for key in ("IsError", "ErrorCode", "ResultMessages")
    ):
        return data.get("Data")
    return data


def _require_list(data: Any, endpoint: str) -> list[dict]:
    if not isinstance(data, list):
        raise ERCResponseError(f"ERC {endpoint}: очікувався JSON-масив")
    if any(not isinstance(item, dict) for item in data):
        raise ERCResponseError(f"ERC {endpoint}: масив містить не-об'єкт")
    return data


class ERCClient:
    """Synchronous transport-only client for ERC catalog read endpoints."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        login: Optional[str] = None,
        password: Optional[str] = None,
        timeout: Optional[tuple[float, float]] = None,
        max_attempts: Optional[int] = None,
        retry_backoff: Optional[float] = None,
        rate_limit_backoff: Optional[float] = None,
        request_interval: Optional[float] = None,
        session: Optional[requests.Session] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ):
        configured_url = base_url
        if configured_url is None:
            configured_url = getattr(settings, "ERC_API_URL", "")
        self.base_url = (configured_url or DEFAULT_BASE_URL).rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = "https://" + self.base_url
        self._login = login
        self._password = password
        self.timeout = timeout or DEFAULT_TIMEOUT
        self.max_attempts = max(1, int(max_attempts or DEFAULT_MAX_ATTEMPTS))
        self.retry_backoff = max(
            0.0, float(DEFAULT_RETRY_BACKOFF if retry_backoff is None else retry_backoff)
        )
        self.rate_limit_backoff = max(
            0.0,
            float(
                DEFAULT_RATE_LIMIT_BACKOFF
                if rate_limit_backoff is None
                else rate_limit_backoff
            ),
        )
        self.request_interval = max(
            0.0,
            float(
                DEFAULT_REQUEST_INTERVAL
                if request_interval is None
                else request_interval
            ),
        )
        self._session = session or requests.Session()
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._last_request_at = 0.0

    def _resolve_credentials(self) -> tuple[str, str]:
        login = self._login
        password = self._password
        if login is None:
            login = (getattr(settings, "ERC_LOGIN", "") or "").strip()
        if password is None:
            password = getattr(settings, "ERC_PASSWORD", "") or ""
        if not login or not password:
            raise ERCConfigError(
                "Не налаштовані облікові дані ERC. "
                "Встановіть ERC_LOGIN / ERC_PASSWORD."
            )
        return login, password

    def _throttle(self) -> None:
        if self.request_interval <= 0:
            return
        elapsed = self._monotonic() - self._last_request_at
        wait = self.request_interval - elapsed
        if wait > 0:
            self._sleep(wait)
        self._last_request_at = self._monotonic()

    @staticmethod
    def _retry_after_seconds(response: requests.Response) -> Optional[float]:
        raw = response.headers.get("Retry-After")
        if not raw:
            return None
        try:
            return max(0.0, min(MAX_RETRY_DELAY, float(raw)))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(raw)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
                return max(0.0, min(MAX_RETRY_DELAY, delay))
            except (TypeError, ValueError, OverflowError):
                return None

    def _delay_for(
        self, attempt: int, response: Optional[requests.Response] = None
    ) -> float:
        if response is not None:
            retry_after = self._retry_after_seconds(response)
            if retry_after is not None:
                return retry_after
            if response.status_code == 429:
                return min(
                    MAX_RETRY_DELAY,
                    self.rate_limit_backoff * (2 ** (attempt - 1)),
                )
        return min(MAX_RETRY_DELAY, self.retry_backoff * (2 ** (attempt - 1)))

    def _post(self, path: str, payload: Mapping[str, Any]) -> Any:
        email, password = self._resolve_credentials()
        request_payload = {"Email": email, "Pass": password, **dict(payload)}
        url = f"{self.base_url}/connectservice/api/{path.lstrip('/')}"
        last_transport_error: Optional[str] = None

        for attempt in range(1, self.max_attempts + 1):
            self._throttle()
            try:
                response = self._session.post(
                    url,
                    json=request_payload,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    timeout=self.timeout,
                )
            except requests.Timeout:
                last_transport_error = "timeout"
            except requests.ConnectionError:
                last_transport_error = "connection error"
            except requests.RequestException:
                last_transport_error = "network error"
            else:
                if response.status_code in _RETRY_HTTP_STATUSES:
                    if attempt < self.max_attempts:
                        self._sleep(self._delay_for(attempt, response))
                        continue
                    raise ERCAPIError(
                        f"ERC HTTP {response.status_code} після {attempt} спроб",
                        error_code=response.status_code,
                    )
                if response.status_code >= 400:
                    raise ERCAPIError(
                        f"ERC HTTP {response.status_code}",
                        error_code=response.status_code,
                    )
                try:
                    parsed = response.json()
                except ValueError as exc:
                    raise ERCResponseError(
                        f"ERC {path}: відповідь не є дійсним JSON"
                    ) from exc

                envelope_error = _envelope_error(parsed)
                if envelope_error is not None:
                    code, message = envelope_error
                    if code in _RETRY_API_CODES and attempt < self.max_attempts:
                        self._sleep(self._delay_for(attempt))
                        continue
                    if code in _ACCESS_API_CODES:
                        raise ERCAccessError(
                            f"ERC API: немає доступу до операції "
                            f"(код {code}): {message}",
                            error_code=code,
                        )
                    if code in _CREDENTIAL_API_CODES:
                        raise ERCAuthError(
                            f"ERC API відхилила авторизацію "
                            f"(код {code}): {message}",
                            error_code=code,
                        )
                    raise ERCAPIError(
                        f"ERC API помилка {code}: {message}", error_code=code
                    )
                return _success_data(parsed)

            if attempt < self.max_attempts:
                self._sleep(self._delay_for(attempt))

        raise ERCAPIError(
            f"ERC API недоступна після {self.max_attempts} спроб "
            f"({last_transport_error or 'невідома помилка'})"
        )

    # ------------------------------------------------------------- endpoints
    def get_categories(
        self,
        parent_id: Optional[str | Sequence[str]] = None,
        lang: str = DEFAULT_LANG,
    ) -> list[dict]:
        """Return the category list/tree (the endpoint has no pages)."""
        payload: dict[str, Any] = {"Lang": lang or DEFAULT_LANG}
        if parent_id not in (None, ""):
            payload["CategoryId"] = (
                [str(value) for value in parent_id]
                if isinstance(parent_id, (list, tuple))
                else str(parent_id)
            )
        return _require_list(
            self._post("SpecPrice/GetCategories", payload), "GetCategories"
        )

    def get_vendors(self, lang: str = DEFAULT_LANG) -> list[dict]:
        """Return all vendor IDs/names (the endpoint has no pages)."""
        payload = {"Lang": lang or DEFAULT_LANG}
        return _require_list(
            self._post("SpecPrice/GetVendors", payload), "GetVendors"
        )

    def get_products(
        self,
        ware: Optional[str] = None,
        category_ids: Optional[str | Sequence[str]] = None,
        vendor_ids: Optional[str | Sequence[str]] = None,
        only_free: Optional[bool] = None,
        is_new: Optional[bool] = None,
        is_action: Optional[bool] = None,
        lang: str = DEFAULT_LANG,
    ) -> list[dict]:
        """Return the InfoType=6 catalogue snapshot.

        ERC exposes no pagination and no modified-since cursor. Optional
        filters are sent only when explicitly requested by the caller.
        """
        payload: dict[str, Any] = {
            "InfoType": 6,
            "IsJson": True,
            "Lang": lang or DEFAULT_LANG,
        }
        if ware not in (None, ""):
            payload["Ware"] = str(ware)
        if category_ids not in (None, "", []):
            payload["CategoryId"] = (
                [str(value) for value in category_ids]
                if isinstance(category_ids, (list, tuple))
                else str(category_ids)
            )
        if vendor_ids not in (None, "", []):
            payload["VendorId"] = (
                [str(value) for value in vendor_ids]
                if isinstance(vendor_ids, (list, tuple))
                else str(vendor_ids)
            )
        if only_free is not None:
            payload["OnlyFree"] = 1 if only_free else 0
        if is_new is not None:
            payload["IsNew"] = 1 if is_new else 0
        if is_action is not None:
            payload["IsAction"] = 1 if is_action else 0
        return _require_list(
            self._post("specprice/DoExport", payload), "DoExport"
        )

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()
