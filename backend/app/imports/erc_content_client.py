"""HTTP client for the ERC **Content API** (api.erc.ua).

This is a DIFFERENT service from the price/stock feed handled by
:mod:`app.imports.erc_client` (connect.erc.ua ``specprice/DoExport``):

* connect.erc.ua  -> dealer price, stock flag, warehouse buckets, EAN, warranty
* api.erc.ua      -> technical characteristics (``groups[].items[]``),
                     descriptions, images, videos

ERC's own documentation states the content service deliberately does NOT expose
stock or dealer prices, so both feeds are required; this module covers only the
content half and never touches the price feed.

Transport concerns only: credential exchange, token injection, explicit
timeouts, pagination, throttling and retries.  It never writes to the catalogue
and never puts credentials into exceptions.

Authentication
--------------
``POST /v1/auth`` (form-encoded ``username``/``password``) returns a token that
is sent as the ``X-AUTH-TOKEN`` header on every other call.  Observed
failures and how they are handled:

===========================  ======  =========================================
situation                    status  handling
===========================  ======  =========================================
no / unknown token           403     :class:`ERCContentAuthError` (no retry)
wrong credentials on /auth   403     :class:`ERCContentAuthError` (no retry)
expired-then-refused token   500     re-authenticate once, then give up
unknown ware / sku / locale   404     :class:`ERCContentNotFound` (no retry)
server or gateway failure     5xx     retried with exponential backoff
rate limited                  429     retried, honouring ``Retry-After``
===========================  ======  =========================================
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator, Mapping, Optional
from urllib.parse import quote

import requests

from app.core.config import settings

DEFAULT_BASE_URL = "https://api.erc.ua"
DEFAULT_LANG = "uk"
# The list endpoint is slow (measured ~9 s for 3 wares, ~29 s for 500), so the
# read timeout is far above the usual default.
DEFAULT_TIMEOUT = (10.0, 180.0)
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_RETRY_BACKOFF = 2.0
DEFAULT_RATE_LIMIT_BACKOFF = 5.0
DEFAULT_REQUEST_INTERVAL = 0.35
# The service documents 500 as the hard maximum for ``limit`` and silently
# clamps anything larger, so the client clamps too.
DEFAULT_PAGE_LIMIT = 500
MAX_PAGE_LIMIT = 500
MAX_RETRY_DELAY = 120.0

_RETRY_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


class ERCContentError(RuntimeError):
    """Base error for the ERC Content API integration."""


class ERCContentConfigError(ERCContentError):
    """Required ERC Content API credentials are missing."""


class ERCContentAuthError(ERCContentError):
    """The Content API rejected the account or the session token.

    Covers both a failed ``POST /v1/auth`` (403) and a rejected token on a data
    endpoint.  Never retried: repeating a rejected credential only locks the
    account faster.
    """


class ERCContentNotFound(ERCContentError):
    """The requested ware / sku / category does not exist (HTTP 404)."""


class ERCContentAPIError(ERCContentError):
    """The Content API returned an application-level or transport failure."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class ERCContentResponseError(ERCContentError):
    """The Content API returned malformed or unexpectedly shaped JSON."""


class ERCContentClient:
    """Synchronous transport-only client for the ERC Content API."""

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
            configured_url = getattr(settings, "ERC_CONTENT_API_URL", "") or ""
        self.base_url = (configured_url or DEFAULT_BASE_URL).rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = "https://" + self.base_url
        self._login = login
        self._password = password
        self.timeout = timeout or DEFAULT_TIMEOUT
        self.max_attempts = max(1, int(max_attempts or DEFAULT_MAX_ATTEMPTS))
        self.retry_backoff = max(
            0.0,
            float(DEFAULT_RETRY_BACKOFF if retry_backoff is None else retry_backoff),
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
        self._token: Optional[str] = None

    # ------------------------------------------------------------- internals
    def _resolve_credentials(self) -> tuple[str, str]:
        login = self._login
        password = self._password
        if login is None:
            login = (getattr(settings, "ERC_CONTENT_LOGIN", "") or "").strip()
        if password is None:
            password = getattr(settings, "ERC_CONTENT_PASSWORD", "") or ""
        if not login or not password:
            raise ERCContentConfigError(
                "Не налаштовані облікові дані ERC Content API. "
                "Встановіть ERC_CONTENT_LOGIN / ERC_CONTENT_PASSWORD."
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

    # ------------------------------------------------------------------ auth
    def authenticate(self, force: bool = False) -> str:
        """Exchange the configured credentials for a session token.

        The token is cached for the lifetime of the client; ``force=True``
        re-authenticates, which the request path uses once when a previously
        valid token starts being rejected.
        """
        if self._token and not force:
            return self._token
        login, password = self._resolve_credentials()
        url = f"{self.base_url}/v1/auth"
        last_error: Optional[str] = None
        for attempt in range(1, self.max_attempts + 1):
            self._throttle()
            try:
                response = self._session.post(
                    url,
                    data={"username": login, "password": password},
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    timeout=self.timeout,
                )
            except requests.Timeout:
                last_error = "timeout"
            except requests.ConnectionError:
                last_error = "connection error"
            except requests.RequestException:
                last_error = "network error"
            else:
                if response.status_code in (401, 403):
                    # Never retried, and the credential is never echoed back.
                    self._token = None
                    raise ERCContentAuthError(
                        "ERC Content API відхилила облікові дані "
                        f"(HTTP {response.status_code})"
                    )
                if response.status_code in _RETRY_HTTP_STATUSES:
                    if attempt < self.max_attempts:
                        self._sleep(self._delay_for(attempt, response))
                        continue
                    raise ERCContentAPIError(
                        f"ERC Content API HTTP {response.status_code} після "
                        f"{self.max_attempts} спроб авторизації",
                        status_code=response.status_code,
                    )
                if response.status_code >= 400:
                    raise ERCContentAPIError(
                        f"ERC Content API HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise ERCContentResponseError(
                        "ERC Content API /v1/auth: відповідь не є дійсним JSON"
                    ) from exc
                if not isinstance(payload, dict):
                    raise ERCContentResponseError(
                        "ERC Content API /v1/auth: неочікувана структура відповіді"
                    )
                token = payload.get("token")
                if not isinstance(token, str) or not token.strip():
                    raise ERCContentAuthError(
                        "ERC Content API не повернула токен авторизації"
                    )
                self._token = token.strip()
                return self._token

            if attempt < self.max_attempts:
                self._sleep(self._delay_for(attempt))

        raise ERCContentAPIError(
            "ERC Content API недоступна для авторизації після "
            f"{self.max_attempts} спроб ({last_error or 'невідома помилка'})"
        )

    # --------------------------------------------------------------- requests
    def _get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        """GET with the session token, mapping HTTP failures onto exceptions."""
        url = f"{self.base_url}/v1/{path.lstrip('/')}"
        # ERC answers a rejected/expired token on a data endpoint with 500 (a
        # Symfony BadCredentialsException leaking as internal_error), so one
        # silent re-authentication is attempted before treating it as a real
        # server failure.
        reauth_attempted = False
        last_transport_error: Optional[str] = None

        for attempt in range(1, self.max_attempts + 1):
            token = self.authenticate()
            self._throttle()
            try:
                response = self._session.get(
                    url,
                    params=dict(params or {}),
                    headers={"X-AUTH-TOKEN": token, "Accept": "application/json"},
                    timeout=self.timeout,
                )
            except requests.Timeout:
                last_transport_error = "timeout"
            except requests.ConnectionError:
                last_transport_error = "connection error"
            except requests.RequestException:
                last_transport_error = "network error"
            else:
                status = response.status_code
                if status == 404:
                    raise ERCContentNotFound(
                        f"ERC Content API {path}: об'єкт не знайдено"
                    )
                if status in (401, 403):
                    raise ERCContentAuthError(
                        f"ERC Content API {path}: доступ відхилено (HTTP {status})"
                    )
                if status == 500 and not reauth_attempted:
                    reauth_attempted = True
                    self._token = None
                    continue
                if status in _RETRY_HTTP_STATUSES:
                    if attempt < self.max_attempts:
                        self._sleep(self._delay_for(attempt, response))
                        continue
                    raise ERCContentAPIError(
                        f"ERC Content API HTTP {status} після "
                        f"{self.max_attempts} спроб",
                        status_code=status,
                    )
                if status >= 400:
                    raise ERCContentAPIError(
                        f"ERC Content API HTTP {status}", status_code=status
                    )
                try:
                    return response.json()
                except ValueError as exc:
                    raise ERCContentResponseError(
                        f"ERC Content API {path}: відповідь не є дійсним JSON"
                    ) from exc

            if attempt < self.max_attempts:
                self._sleep(self._delay_for(attempt))

        raise ERCContentAPIError(
            f"ERC Content API недоступна після {self.max_attempts} спроб "
            f"({last_transport_error or 'невідома помилка'})"
        )

    # ------------------------------------------------------------- envelopes
    @staticmethod
    def _unwrap(payload: Any, endpoint: str) -> tuple[list[dict], dict]:
        """Return ``(content, pagination)`` from a documented list envelope."""
        if not isinstance(payload, dict):
            raise ERCContentResponseError(
                f"ERC Content API {endpoint}: очікувався JSON-об'єкт"
            )
        content = payload.get("content")
        pagination = payload.get("pagination")
        if not isinstance(content, list):
            raise ERCContentResponseError(
                f"ERC Content API {endpoint}: відсутній масив content"
            )
        if any(not isinstance(item, dict) for item in content):
            raise ERCContentResponseError(
                f"ERC Content API {endpoint}: масив content містить не-об'єкт"
            )
        if not isinstance(pagination, dict):
            pagination = {}
        return content, pagination

    @staticmethod
    def _single(payload: Any, endpoint: str) -> Optional[dict]:
        """Unwrap a single-object response (``content`` list or bare object)."""
        if isinstance(payload, dict) and "content" in payload:
            payload = payload.get("content")
        if isinstance(payload, list):
            payload = payload[0] if payload else None
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise ERCContentResponseError(
                f"ERC Content API {endpoint}: неочікувана структура відповіді"
            )
        return payload

    # -------------------------------------------------------------- endpoints
    def get_wares(
        self,
        locale: str = DEFAULT_LANG,
        page: int = 1,
        limit: int = DEFAULT_PAGE_LIMIT,
        vendor_id: Optional[int] = None,
        category_id: Optional[int] = None,
        modified_after: Optional[str] = None,
        order_by_id: Optional[str] = None,
        order_by_last_update: Optional[str] = None,
    ) -> tuple[list[dict], dict]:
        """Return one page of wares **including** their ``groups``.

        This is the bulk endpoint: the characteristics travel in the same
        response, so a catalogue pass costs ``ceil(total / 500)`` requests
        instead of one request per product.  ``filters[modifiedAfter]``
        (``YYYY-MM-DDTHH:MM:SS``) provides incremental sync, and
        ``orders[id]`` keeps pagination stable between passes.
        """
        params: dict[str, Any] = {
            "page": int(page),
            "limit": max(1, min(int(limit), MAX_PAGE_LIMIT)),
        }
        if vendor_id is not None:
            params["filters[vendor]"] = vendor_id
        if category_id is not None:
            params["filters[category]"] = category_id
        if modified_after:
            params["filters[modifiedAfter]"] = modified_after
        if order_by_id:
            params["orders[id]"] = order_by_id
        if order_by_last_update:
            params["orders[lastUpdateAt]"] = order_by_last_update
        return self._unwrap(
            self._get(f"ware/{locale or DEFAULT_LANG}", params), "ware"
        )

    def iter_wares(
        self,
        locale: str = DEFAULT_LANG,
        limit: int = DEFAULT_PAGE_LIMIT,
        modified_after: Optional[str] = None,
        order_by_id: str = "ASC",
        max_pages: Optional[int] = None,
    ) -> Iterator[tuple[int, list[dict], dict]]:
        """Yield ``(page, wares, pagination)`` walking the paginated catalogue.

        Guards against a non-progressing pager: if a page returns the SAME
        identifiers as the previous page the supplier is echoing one page, and
        the walk would otherwise repeat forever.  That is treated as a
        truncated feed and raises, so the import fails cleanly instead of
        hanging.  A short or empty page also ends the walk.
        """
        page = 1
        limit = max(1, min(int(limit), MAX_PAGE_LIMIT))
        previous_ids = None
        while max_pages is None or page <= max_pages:
            wares, pagination = self.get_wares(
                locale=locale,
                page=page,
                limit=limit,
                modified_after=modified_after,
                order_by_id=order_by_id,
            )
            yield page, wares, pagination
            total = pagination.get("total")
            if not wares:
                return
            page_ids = frozenset(
                str(w.get("id")) for w in wares if isinstance(w, dict)
            )
            if previous_ids is not None and page_ids == previous_ids:
                raise ERCContentAPIError(
                    "ERC Content API повторив сторінку %d: pagination не "
                    "рухається, feed вважається неповним." % page
                )
            previous_ids = page_ids
            if isinstance(total, int) and page * limit >= total:
                return
            page += 1

    def get_ware_by_sku(self, sku: str, locale: str = DEFAULT_LANG) -> Optional[dict]:
        """Return one ware by its ERC price-list SKU, or ``None`` when absent.

        The SKU is the only identifier shared with the connect.erc.ua price
        feed, which makes it the authoritative join key between the two APIs.
        """
        if not str(sku or "").strip():
            return None
        payload = self._get(
            f"ware/{locale or DEFAULT_LANG}/sku/{quote(str(sku).strip(), safe='')}"
        )
        return self._single(payload, f"ware/sku/{sku}")

    def get_ware(self, ware_id: int, locale: str = DEFAULT_LANG) -> Optional[dict]:
        """Return one ware by its api.erc.ua numeric id, or ``None``."""
        payload = self._get(f"ware/{locale or DEFAULT_LANG}/{int(ware_id)}")
        return self._single(payload, f"ware/{ware_id}")

    def get_ware_categories(
        self,
        locale: Optional[str] = None,
        page: int = 1,
        limit: int = MAX_PAGE_LIMIT,
    ) -> tuple[list[dict], dict]:
        """Return the flat ware-category list (id/title/parent/iconPath)."""
        path = "ware/category"
        if locale:
            path = f"ware/category/{locale}"
        return self._unwrap(
            self._get(
                path,
                {
                    "page": int(page),
                    "limit": max(1, min(int(limit), MAX_PAGE_LIMIT)),
                },
            ),
            "ware/category",
        )

    def get_ware_category(
        self, category_id: int, locale: str = DEFAULT_LANG
    ) -> Optional[dict]:
        """Return a category including ``templateMap`` (its attribute template)."""
        payload = self._get(
            f"ware/category/{locale or DEFAULT_LANG}/{int(category_id)}"
        )
        return self._single(payload, f"ware/category/{category_id}")

    def get_parameter(
        self, parameter_id: int, locale: str = DEFAULT_LANG
    ) -> Optional[dict]:
        """Return the attribute dictionary entry (id/title/type/value_set)."""
        payload = self._get(
            f"ware/parameter/{locale or DEFAULT_LANG}/{int(parameter_id)}"
        )
        return self._single(payload, f"ware/parameter/{parameter_id}")

    def get_vendors(
        self, page: int = 1, limit: int = MAX_PAGE_LIMIT
    ) -> tuple[list[dict], dict]:
        """Return the vendor list (id/title/logo)."""
        return self._unwrap(
            self._get(
                "vendor",
                {
                    "page": int(page),
                    "limit": max(1, min(int(limit), MAX_PAGE_LIMIT)),
                },
            ),
            "vendor",
        )

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()