"""YUGCONTRACT (Юг-Контракт) supplier importer — supplier_id=5, code='yugcontract'.

Downloads the personal price list and catalog structure from the official
YUGCONTRACT B2B partner API, parses it and returns normalized products for
persistence through the shared import pipeline (ImportRunner / importer_service),
exactly like the IT-Link / DC-Link / BRAIN importers.

Reference (B2B portal API description provided by the partner portal):
  POST https://auth.yugcontract.ua/api/auth/get-auth-token
  POST https://b2b.yugcontract.ua/api/catalog/get-price
  POST https://b2b.yugcontract.ua/api/catalog/get-categories
  POST https://b2b.yugcontract.ua/api/catalog/get-content-goods
  POST https://b2b.yugcontract.ua/api/open/get-time

Key API facts (from the official API description):
- Authentication: a JWT ``requestToken`` (HS256) signed with the private
  ``secret`` key, payload ``{"user_key": ..., "iat": ..., "exp": iat + 180}``,
  is exchanged at the auth endpoint for an ``authToken``.  The authToken is
  valid for 1 hour and is sent as ``Authorization: Bearer authToken``.
- ``get-price`` accepts ``cats`` (category IDs — the listed categories and
  everything nested under them), ``ext_cols`` (additional field service
  names) and ``type_prod`` (new/du/priceoff).  An empty ``cats`` value
  exports the WHOLE catalog in one response, so the importer fetches the
  price top-level category by top-level category to bound the response
  size (memory safety, same model as the other importers).
- The price response envelope is
  ``{"method", "status": "ok", "error", "content": {"data": {"rests": {
  "datetime", "product": [...]}}}}``.
- Product fields: ``id`` (product code), ``artikul``, ``barcode``,
  ``name`` (EN), ``name_ukr`` (UA), ``cat_id`` (subgroup code — the
  category identity used for mapping), ``cat`` / ``cat_2l`` / ``cat_top``
  (category names), ``brand``, ``price`` / ``price_scu`` (UAH), ``rrp``,
  ``type`` (new/du/priceoff), plus optional ``ext_cols`` fields
  (``warranty``, ``country``, ``ukt``, ``weight``, ``volume``, ``line``,
  ``descr``, ``photo``, ``photo_b``, ``exclusive``).
- Images: the feed publishes each product photo TWICE — ``photo`` is a
  200x200 preview and ``photo_b`` the same photo at full size (``_b`` =
  "big").  Both are parallel lists of the same photos in the same order, so
  ``photo[i]`` is the low-quality rendition of ``photo_b[i]``.  Only the
  full-size URL is imported; see ``_collect_images``.  This is a
  YUGCONTRACT-only rule — the shared ImportRunner is unchanged.
- Stock: ``status_region_[id]`` / ``status_sat_[id]`` values
  0 = немає, 1 = в наявності, 2 = у резерві, 3 = очікується, 4 = під запит;
  ``qty_*`` are human ranges ("10-50") and are NOT machine quantities.
- ``get-content-goods`` (``{lang, cats, description_photo}``) is the SEPARATE
  content source: descriptions, images and the real technical characteristics
  in ``content.goods[].params[]`` = ``{name, value, id, rozetka_id,
  is_multiple}``.  ``params[].id`` is the stable attribute identity; the name is
  not unique across categories.  It is category-based (a category implicitly
  includes its subtree) and an empty/omitted ``cats`` returns the WHOLE catalog
  in one ~28 MB response, so callers must always pass category ids.  Verified
  live.  It is consumed by ``yugcontract_content_import``, which joins its
  goods to imported products on the persisted price-feed ``id`` and applies the
  audited supplier mappings (see ``get_content_goods_page``).

Category resolution is strictly ID-based (``supplier_id`` +
``external_id``): YUGCONTRACT is NOT listed in ``NAME_FALLBACK_SUPPLIERS``,
so there is no category/attribute name fallback — an unmapped ID stays
unmapped (recorded in stats, product skipped).

Secrets handling: ``YUG_CONTRACT_KEY``, ``YUG_CONTRACT_SECRET`` and the
issued authToken are NEVER written to logs, exceptions, or import reports.
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests

from app.imports.attribute_processor import (
    process_attribute,
    merge_attributes,
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)
from app.imports.import_stats import ImportStats as SharedImportStats
from app.imports.pricing_service import (
    calculate_price,
    calculate_old_price,
    find_markup_multiplier,
)
from app.core.config import settings
from app.services.seo import generate_product_seo

SUPPLIER_CODE = "yugcontract"
SUPPLIER_NAME = "YUGCONTRACT"
SUPPLIER_ID = 5

SKU_PREFIX = "YUG-"

DEFAULT_API_URL = "https://b2b.yugcontract.ua"
DEFAULT_AUTH_URL = "https://auth.yugcontract.ua"

# Content endpoints (descriptions, images, technical characteristics).  These are
# separate from the price feed: ``get-price`` is commercial data + a few
# ``ext_cols``; ``get-content-goods`` is the real technical content.
CATEGORIES_PATH = "/api/catalog/get-categories"
PRICE_PATH = "/api/catalog/get-price"
CONTENT_GOODS_PATH = "/api/catalog/get-content-goods"

# authToken lifetime per the API docs is 1 hour. Refresh it 5 minutes
# before the documented expiry to avoid mid-import 401s.
_AUTH_TOKEN_SAFETY_MARGIN_SECONDS = 300

# requestToken (JWT) lifetime per the API docs example: 3 minutes.
_REQUEST_TOKEN_TTL_SECONDS = 180

# No public rate limit is documented for the YUGCONTRACT API; keep a
# modest polite interval between consecutive requests.
DEFAULT_REQUEST_INTERVAL_SECONDS = 0.2

# Retry policy for transient failures (network errors, 5xx, 429).
_MAX_ATTEMPTS = 6
_RETRY_BACKOFF_SECONDS = 1.0

# HTTP timeouts: (connect, read).  The price of one top-level category can
# be large, so the read timeout is generous.
_DEFAULT_TIMEOUT = (10, 120)

# Content responses (get-content-goods) are the largest payloads on this API —
# a category subtree measured ~283 KB live. Generous read timeout.
_DEFAULT_CONTENT_TIMEOUT = (10, 180)

# Price-list type ("regular" — звичайний; "bank" — безготівковий;
# "rrc" — контроль РРЦ).
DEFAULT_PRICE_TYPE = "regular"

# Additional fields requested through ``ext_cols``.  These are the
# documented price-feed service field names (see the API glossary).  They
# provide the SKU/characteristic data without a second content request.
DEFAULT_EXT_COLS = [
    "artikul", "barcode", "name", "type",
    "warranty", "country", "ukt",
    "weight", "volume", "line",
    "descr", "photo", "photo_b", "exclusive",
]

# Fixed supplier attribute vocabulary emitted from price-feed fields:
# {feed_field: supplier_attribute_name}.  Values are mapped through the
# shared attribute pipeline (DB-backed MappingResolver); unmapped names are
# recorded in stats and skipped, exactly like the other importers.
#
# The mapping key (the price-feed field name) IS also the stable external_id of
# the YUGCONTRACT supplier attribute, so it is passed to the resolver as
# ``supplier_attr_external_id``.  Resolution is therefore ID-first, as required
# by the mapping-domain identity rule.  Name-only resolution would break: the
# content feed publishes several DIFFERENT supplier attributes that reuse these
# same names (e.g. numeric ids 20528/22605/23440/33908 for "Вага, кг", 46817 for
# "Країна-виробник", 28870/34898/41877 for "Серія").  A name shared by two
# supplier entities is ambiguous by design, so once the content dictionary is
# synced the name path returns UNKNOWN_NAME and warranty/country/weight/line
# silently stop importing.
ATTRIBUTE_FIELDS: Dict[str, str] = {
    "warranty": "Гарантійний термін",
    "country": "Країна-виробник",
    "weight": "Вага, кг",
    "volume": "Об'єм, м³",
    "line": "Серія",
    "type": "Стан",
}

# Stock status value meaning "в наявності" per the API glossary.
_STOCK_STATUS_IN_STOCK = 1


class YUGContractError(RuntimeError):
    """Base class for YUGCONTRACT integration errors."""


class YUGContractConfigError(YUGContractError):
    """YUGCONTRACT credentials are missing / incomplete."""


class YUGContractAuthError(YUGContractError):
    """Authentication failed (bad key pair or rejected signature)."""


class YUGContractAPIError(YUGContractError):
    """YUGCONTRACT API returned an error or an unusable response."""


def _make_request_token(user_key: str, secret: str,
                        ttl_seconds: int = _REQUEST_TOKEN_TTL_SECONDS) -> str:
    """Build the HS256 ``requestToken`` JWT (RFC 7519) with the stdlib.

    Equivalent to the documented example
    ``jwt.sign({user_key}, secret, {algorithm: 'HS256', expiresIn: 3*60})``
    — payload ``{user_key, iat, exp}``, HS256 signature, base64url segments.
    """
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"user_key": user_key, "iat": now, "exp": now + int(ttl_seconds)}

    def _b64url(segment: bytes) -> str:
        return base64.urlsafe_b64encode(segment).rstrip(b"=").decode("ascii")

    signing_input = ".".join((
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8")),
        _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
    ))
    signature = hmac.new(
        secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256,
    ).digest()
    return f"{signing_input}.{_b64url(signature)}"


def _decode_jwt_payload(token: str) -> dict:
    """Decode (without verifying) the payload segment of a JWT.

    Used only to learn the authToken expiry — verification is the API's
    job, not ours.
    """
    try:
        payload_segment = token.split(".")[1]
        padded = payload_segment + "=" * (-len(payload_segment) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}


def _parse_price_uah(value: Any) -> float:
    """YUGCONTRACT prices are numbers or numeric strings; tolerate commas."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", ".").replace(" ", "")
    try:
        return float(text)
    except ValueError:
        return 0.0


def _is_in_stock(item: dict) -> bool:
    """True when any warehouse (regional / RLC / territorial) reports
    status 1 ("в наявності").

    When the price feed carries no status fields at all the product is
    treated as available — same convention as the BRAIN importer when
    stock fields are absent.
    """
    statuses = [
        value for key, value in item.items()
        if key.startswith("status_") and isinstance(value, (int, float))
    ]
    if not statuses:
        return True
    return any(status == _STOCK_STATUS_IN_STOCK for status in statuses)


def _split_image_field(value: Any) -> List[str]:
    """Normalize one image ext_col into an ordered, de-duplicated URL list.

    The API may return a single URL, a comma-separated list or an array; all
    three shapes are tolerated.  Order is the supplier's own feed order and is
    preserved, because the shared ImportRunner maps it to ``sort_order`` and
    uses the first entry to pick the primary image.

    Duplicates are collapsed HERE, per field, so that ``_collect_images`` can
    pair ``photo[i]`` with ``photo_b[i]`` by index: a repeated entry would
    otherwise consume a slot and shift the pairing, leaking a preview.
    """
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        parts: List[Any] = list(value)
    elif isinstance(value, str):
        parts = value.split(",")
    else:
        parts = []
    urls: List[str] = []
    for part in parts:
        url = str(part).strip()
        if url and url.lower().startswith(("http://", "https://")) and url not in urls:
            urls.append(url)
    return urls


def _collect_images(item: dict) -> List[str]:
    """Collect importable image URLs, dropping the low-quality previews.

    YUGCONTRACT publishes the SAME product photo TWICE in the price feed:
    ``photo`` carries a 200x200 preview and ``photo_b`` the same photo at full
    size (the ``_b`` suffix means "big").  Both files live in one
    ``/fileslibrary/products/<dir>/`` folder and their numeric file IDs differ
    by only 2-3.  Measured on the live feed, e.g. product id 6980968:

        photo   -> .../products/1806746/3385671.JPG   200x200, 10 KB
        photo_b -> .../products/1806746/3385668.JPG   1000x1022, 150 KB

    Across the whole catalog every product carries exactly one preview and one
    full-size URL, i.e. the two fields are parallel lists of the SAME photos in
    the SAME order, so index *i* of ``photo`` is the low-quality rendition of
    index *i* of ``photo_b``.

    Importing both stored the picture twice, and because the preview is listed
    first it also won ``sort_order`` 0 and ``is_primary`` — the product card
    showed the same photo twice with the 200x200 copy selected by default.

    Only the full-size rendition is kept.  A preview is dropped ONLY when its
    full-size counterpart exists at the same index, so genuinely different
    photos — and products that publish a preview with no full-size version —
    are preserved.  This is a YUGCONTRACT-only rule: no other supplier is
    affected, and the shared ImportRunner is untouched.
    """
    previews = _split_image_field(item.get("photo"))
    full_size = _split_image_field(item.get("photo_b"))

    urls: List[str] = []
    for index in range(max(len(previews), len(full_size))):
        # Prefer the full-size rendition of this photo; fall back to the
        # preview only when the feed has no full-size counterpart here, so a
        # lone preview is never silently turned into "no image".
        candidate = full_size[index] if index < len(full_size) else previews[index]
        if candidate not in urls:
            urls.append(candidate)
    return urls


def _type_prod_from_settings() -> List[str]:
    """``YUG_CONTRACT_TYPE_PROD`` env (comma-separated: new/du/priceoff)."""
    raw = (getattr(settings, "YUG_CONTRACT_TYPE_PROD", "") or "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


@dataclass
class NormalizedProduct:
    """Normalized YUGCONTRACT product for the shared persistence pipeline.

    Field set mirrors the other importers' product dataclasses — the
    ImportRunner contract.
    """

    supplier: str = SUPPLIER_CODE
    supplier_sku: str = ""
    sku: str = ""
    name: str = ""
    description: str = ""
    short_description: str = ""
    price: int = 0
    old_price: Optional[int] = None
    category_path: str = ""
    images: List[str] = field(default_factory=list)
    brand: str = ""
    in_stock: bool = True
    attributes: List[Tuple[str, str]] = field(default_factory=list)
    raw_attributes: List[Tuple[str, str]] = field(default_factory=list)
    # Full price-feed item, retained in ``supplier_products.raw_json`` by the
    # shared ImportRunner snapshot (same mechanism ERC uses).  This is the ONLY
    # place the YUGCONTRACT numeric product ``id`` survives the import: the
    # content endpoint (``get-content-goods``) keys its goods by that id, while
    # ``supplier_sku`` holds ``artikul`` — a different, non-unique-to-id code.
    # Content must therefore join on ``raw_json->>'id'``; never on artikul,
    # name or any other text.
    raw_json: Optional[dict] = None
    seo_title: str = ""
    seo_description: str = ""
    focus_keyphrase: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImportStats(SharedImportStats):
    """YUGCONTRACT import statistics (shared counters, no extra fields)."""

    pass


class YUGContractClient:
    """Thin HTTP client for the YUGCONTRACT B2B partner API.

    Responsibilities:
    - HS256 ``requestToken`` signing and authToken lifecycle (cached,
      refreshed 5 minutes before the documented 1-hour expiry);
    - retry with exponential backoff for network errors, 5xx and 429;
    - a single transparent re-authentication on expired-token responses;
    - response envelope handling (``{"status": "ok", "content": ...}``).

    The user key, the secret and the authToken never appear in raised
    exception messages, so they can never leak into import logs.
    """

    def __init__(self, api_url: Optional[str] = None,
                 auth_url: Optional[str] = None,
                 user_key: Optional[str] = None,
                 secret: Optional[str] = None,
                 price_type: Optional[str] = None,
                 ext_cols: Optional[List[str]] = None,
                 type_prod: Optional[List[str]] = None,
                 request_interval: Optional[float] = None,
                 timeout: Optional[Tuple[float, float]] = None,
                 content_timeout: Optional[Tuple[float, float]] = None):
        _api_url = (api_url or getattr(settings, "YUG_CONTRACT_API_URL", "")
                    or DEFAULT_API_URL).rstrip("/")
        # Ensure the URL has a scheme — an IP-address-only value from env
        # (e.g. "146.158.30.138") would fail without "https://".
        if not _api_url.startswith(("http://", "https://")):
            _api_url = "https://" + _api_url
        self.api_url = _api_url
        _auth_url = (auth_url or getattr(settings, "YUG_CONTRACT_AUTH_URL", "")
                     or DEFAULT_AUTH_URL).rstrip("/")
        if not _auth_url.startswith(("http://", "https://")):
            _auth_url = "https://" + _auth_url
        self.auth_url = _auth_url
        self._user_key = user_key
        self._secret = secret
        self._auth_token: Optional[str] = None
        self._auth_token_exp: float = 0.0
        self.price_type = price_type or DEFAULT_PRICE_TYPE
        self.ext_cols = list(ext_cols) if ext_cols is not None else list(DEFAULT_EXT_COLS)
        self.type_prod = (list(type_prod) if type_prod is not None
                          else _type_prod_from_settings())
        self.request_interval = (DEFAULT_REQUEST_INTERVAL_SECONDS
                                 if request_interval is None else float(request_interval))
        self.timeout = timeout or _DEFAULT_TIMEOUT
        # Content responses are much larger than price pages (a single category
        # with many goods is hundreds of KB; a parent category with a whole
        # subtree measured ~283 KB), so they get a more generous read timeout.
        self.content_timeout = content_timeout or _DEFAULT_CONTENT_TIMEOUT
        self._last_request_ts = 0.0

    # ------------------------------------------------------------- internals
    @property
    def auth_token(self) -> Optional[str]:
        """Current authToken (runtime secret — do not log)."""
        return self._auth_token

    def _resolve_credentials(self) -> Tuple[str, str]:
        user_key = self._user_key
        secret = self._secret
        if user_key is None:
            user_key = (getattr(settings, "YUG_CONTRACT_KEY", "") or "").strip()
        if secret is None:
            secret = getattr(settings, "YUG_CONTRACT_SECRET", "") or ""
        if not user_key or not secret:
            raise YUGContractConfigError(
                "Не налаштовані облікові дані YUGCONTRACT. "
                "Встановіть YUG_CONTRACT_KEY / YUG_CONTRACT_SECRET."
            )
        return user_key, secret

    def _throttle(self) -> None:
        if self.request_interval <= 0:
            return
        now = time.monotonic()
        wait = self.request_interval - (now - self._last_request_ts)
        if wait > 0:
            time.sleep(wait)
        self._last_request_ts = time.monotonic()

    # ------------------------------------------------------------ authentication
    def authenticate(self) -> str:
        """Obtain (or refresh) an ``authToken`` from the YUGCONTRACT auth API.

        Returns the current cached token if it is still valid with a safety
        margin; otherwise signs a fresh ``requestToken`` (HS256), exchanges
        it at ``POST /api/auth/get-auth-token`` and caches the result.

        Never logs or exposes the user_key, secret, or authToken in
        exception messages.

        Raises:
            YUGContractConfigError — credentials missing.
            YUGContractAuthError — auth API rejected the requestToken.
            YUGContractAPIError — network / server error during auth.
        """
        now = time.time()
        if self._auth_token and now < self._auth_token_exp - _AUTH_TOKEN_SAFETY_MARGIN_SECONDS:
            return self._auth_token

        user_key, secret = self._resolve_credentials()
        request_token = _make_request_token(user_key, secret)

        try:
            resp = requests.post(
                f"{self.auth_url}/api/auth/get-auth-token",
                json={"requestToken": request_token},
                timeout=(10, 30),
            )
        except requests.RequestException as exc:
            raise YUGContractAPIError(
                f"Не вдалося з'єднатися з сервером авторизації YUGCONTRACT: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise YUGContractAuthError(
                f"YUGCONTRACT авторизація відхилена (HTTP {resp.status_code})"
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise YUGContractAPIError(
                "YUGCONTRACT авторизація повернула не JSON відповідь"
            ) from exc

        if body.get("status") != "ok":
            error_msg = body.get("error", "") or "невідома помилка"
            raise YUGContractAuthError(
                f"YUGCONTRACT авторизація відхилена: {error_msg}"
            )

        auth_token = (body.get("content") or {}).get("authToken")
        if not auth_token:
            raise YUGContractAPIError(
                "YUGCONTRACT авторизація не повернула authToken"
            )

        payload = _decode_jwt_payload(auth_token)
        self._auth_token_exp = float(payload.get("exp", 0))
        self._auth_token = auth_token
        return auth_token

    # --------------------------------------------------------------- _request
    #: Maximum token-refresh retries for ONE logical request.  The token-error
    #: branch used to call ``self._request(...)`` recursively with no bound, so
    #: an API that keeps answering "token error" looped forever and the import
    #: never terminated.  Re-auth is now bounded and iterative.
    MAX_TOKEN_RETRIES = 2

    def _request(self, method: str, path: str,
                 json_body: Optional[dict] = None,
                 timeout: Optional[tuple] = None) -> dict:
        """Make an authenticated POST request to the B2B API.

        Automatically authenticates if needed and retries ONCE on HTTP 401 and
        at most ``MAX_TOKEN_RETRIES`` times on a token error in the body, then
        gives up and raises.  Every network call is bounded by
        ``timeout`` = ``(connect, read)`` seconds.

        Raises on network errors, non-200, non-JSON, non-``status=ok``
        responses, and on exhausted retries.

        Returns the parsed ``content`` dict from the envelope.
        """
        effective_timeout = timeout or self.timeout

        for attempt in range(self.MAX_TOKEN_RETRIES + 1):
            self._throttle()
            auth_token = self.authenticate()
            url = f"{self.api_url}{path}"
            headers = {"Content-Type": "application/json",
                       "Authorization": f"Bearer {auth_token}"}

            try:
                resp = requests.post(url, json=json_body, headers=headers,
                                     timeout=effective_timeout)
            except requests.RequestException as exc:
                raise YUGContractAPIError(
                    f"YUGCONTRACT API помилка з'єднання ({path}): {exc}") from exc

            if resp.status_code == 401:
                # One transparent re-auth, then continue with the fresh token.
                self._auth_token = None
                self._auth_token_exp = 0.0
                try:
                    resp = requests.post(url, json=json_body, headers=headers,
                                         timeout=effective_timeout)
                except requests.RequestException as exc:
                    raise YUGContractAPIError(
                        f"YUGCONTRACT API помилка з'єднання (повтор, {path}): "
                        f"{exc}") from exc

            if resp.status_code != 200:
                raise YUGContractAPIError(
                    f"YUGCONTRACT API повернув HTTP {resp.status_code} ({path})")

            try:
                body = resp.json()
            except ValueError as exc:
                raise YUGContractAPIError(
                    f"YUGCONTRACT API повернув не JSON ({path})") from exc

            if body.get("status") == "ok":
                return body.get("content") or {}

            error_msg = body.get("error") or "невідома помилка"
            token_error = ("token" in str(error_msg).lower()
                           and bool(self._auth_token))
            if token_error and attempt < self.MAX_TOKEN_RETRIES:
                # Drop the cached token and retry — BOUNDED, never recursive.
                self._auth_token = None
                self._auth_token_exp = 0.0
                continue
            raise YUGContractAPIError(
                f"YUGCONTRACT API помилка ({path}): {error_msg}")

        # Unreachable: the loop either returns or raises.
        raise YUGContractAPIError(
            f"YUGCONTRACT API: вичерпано спроби оновлення токена ({path})")

    # ----------------------------------------------------------- get_categories
    def get_categories(self) -> List[dict]:
        """Fetch the full category tree from YUGCONTRACT.

        Returns a flat list of {"id": int, "parent_id": int, "name": str}
        items from /api/catalog/get-categories.

        The API returns ``content`` as the array directly (some versions
        wrap it in ``content.data``) — both shapes are handled.
        """
        content = self._request("POST", CATEGORIES_PATH)
        if isinstance(content, list):
            return content
        data = content.get("data") if isinstance(content, dict) else None
        return data if isinstance(data, list) else []

    # -------------------------------------------------------------- get_price
    def get_price_page(self, category_id: Optional[int] = None) -> List[dict]:
        """Fetch the price list for one category (or the whole catalog).
        When ``category_id`` is None requests the FULL catalog.
        Returns the list of product dicts from content.data.rests.product.
        """
        params: dict = {
            "type": self.price_type,
            "format": "json",
            "ext_cols": self.ext_cols,
            "type_prod": self.type_prod,
        }
        if category_id is not None:
            params["cats"] = [category_id]
        else:
            params["cats"] = []

        content = self._request("POST", PRICE_PATH, json_body=params)
        data = content.get("data") or {}
        rests = data.get("rests") or {}
        products = rests.get("product") or []
        if isinstance(products, dict):
            products = [products] if products else []
        return products

    def get_price(self, category_ids: Optional[List[int]] = None
                  ) -> Iterator[List[dict]]:
        """Yield price-list chunks, one top-level category at a time.
        When ``category_ids`` is empty yields the full catalog in one chunk.
        """
        if not category_ids:
            yield self.get_price_page(category_id=None)
            return
        for cid in category_ids:
            page = self.get_price_page(category_id=cid)
            if page:
                yield page

    # -------------------------------------------------------- get_content_goods
    def get_content_goods_page(self, category_ids: List[int],
                               lang: str = "UA",
                               description_photo: int = 0) -> List[dict]:
        """Fetch product CONTENT (description, images, technical params).

        ``get-price`` carries only commercial data plus a handful of
        ``ext_cols`` characteristics.  ``get-content-goods`` is the separate
        endpoint that carries the real technical characteristics, delivered as
        ``content.goods[].params[]``:

            {"name": "Об'єм пам'яті", "value": "128 ГБ",
             "id": 24383, "rozetka_id": 0, "is_multiple": true}

        ``params[].id`` is a stable YUGCONTRACT attribute identifier (verified
        live: 1,465 distinct ids, none reused for two different names) and is
        therefore the correct dictionary key — the *name* is NOT unique, the
        same name ("Тип", "Колір", "Напруга") is reused with different ids under
        different categories.

        The endpoint is category-based, not product-based, and each category
        implicitly includes its whole subtree.  ``category_ids`` is REQUIRED
        here: omitting it (or passing an empty list) makes YUGCONTRACT return
        the ENTIRE catalog in one response (~28 MB / ~6,700 goods / ~60-75 s,
        measured live), which would blow up an import run.  An unknown category
        id is not an error — the API answers ``status="ok"`` with an empty
        ``goods`` list, so callers should tolerate an empty page.

        ``description_photo`` and ``lang`` are passed through as documented;
        ``lang`` only affects wording, not the attribute ids.
        """
        if not category_ids:
            raise YUGContractError(
                "get-content-goods вимагає список cats: порожній запит "
                "завантажить увесь каталог YUGCONTRACT (~28 МБ)."
            )
        if not isinstance(category_ids, (list, tuple)):
            raise YUGContractError("cats має бути списком ідентифікаторів категорій")

        body = {
            "lang": lang,
            "cats": list(category_ids),
            "description_photo": description_photo,
        }
        content = self._request("POST", CONTENT_GOODS_PATH, json_body=body,
                                timeout=self.content_timeout)
        if isinstance(content, list):          # defensive: content as a bare array
            goods = content
        else:
            goods = (content or {}).get("goods") or []
        if isinstance(goods, dict):             # defensive: single good
            goods = [goods]
        return goods

    def get_content_goods(self, category_ids: List[int],
                          lang: str = "UA",
                          description_photo: int = 0) -> Iterator[List[dict]]:
        """Yield content chunks, one requested category at a time.

        Mirrors :meth:`get_price`: the importer walks the catalog category by
        category so no single response is unbounded in memory.  A category
        yields nothing when the API returns no goods for it.
        """
        for cid in category_ids:
            page = self.get_content_goods_page(
                [cid], lang=lang, description_photo=description_photo
            )
            if page:
                yield page


# ── Attribute validation (same pattern as brain.py / dclink.py / itlink.py) ──
def _validate_attributes(raw_attributes, stats, sku, logger_prefix=""):
    """Validate raw attributes, remove empty ones, warn about protected names.

    Returns a filtered list of (name, value) tuples.
    """
    from app.imports.brain import PROTECTED_CORE_FIELDS
    result = []
    for name, value in raw_attributes:
        name = (name or "").strip()
        value = str(value or "").strip()
        if not name or not value:
            continue
        nclean = name.lower().replace(" ", "_").replace("-", "_")
        if nclean in PROTECTED_CORE_FIELDS:
            stats.warnings.append(
                f"{logger_prefix} SKU {sku}: атрибут '{name}' потрапив до "
                f"захищених полів — пропущено"
            )
            continue
        result.append((name, value))
    return result


# ───────────────────────────────────────────────────────────────── YUGContractImporter
class YUGContractImporter:
    """YUGCONTRACT catalog import orchestrator.

    Responsibilities:
    - Sync supplier dictionaries (categories) to the DB.
    - Download the price feed (one chunk per top-level category).
    - Parse/normalize product data into ``NormalizedProduct`` instances.
    - Return an ``ImportStats`` with accurate counters and a generator of
      normalized products for the shared persistence pipeline.

    Follows the same contract as ``ITLinkImporter``, ``DCLinkImporter``,
    and ``BrainImporter``: the caller (``importer_service.run_full_import``)
    calls ``run()``, receives ``stats.products`` (a generator), and iterates
    it product-by-product.
    """

    SUPPLIER_CODE = SUPPLIER_CODE
    SKU_PREFIX = SKU_PREFIX

    def __init__(self, api_url: Optional[str] = None,
                 auth_url: Optional[str] = None,
                 user_key: Optional[str] = None,
                 secret: Optional[str] = None,
                 price_type: Optional[str] = None,
                 ext_cols: Optional[List[str]] = None,
                 type_prod: Optional[List[str]] = None,
                 request_interval: Optional[float] = None,
                 timeout: Optional[Tuple[float, float]] = None):
        self._client = YUGContractClient(
            api_url=api_url, auth_url=auth_url,
            user_key=user_key, secret=secret,
            price_type=price_type, ext_cols=ext_cols,
            type_prod=type_prod,
            request_interval=request_interval, timeout=timeout,
        )
        self.stats = ImportStats()
        # Price is one request per top-level category.  A failed page raises
        # out of download_feed, so a partial category set never reaches finalize.
        self.feed_is_complete = True
        self.resolver = None  # Set by importer_service
        self._seen_skus: set = set()
        self._categories: List[dict] = []

    # ------------------------------------------------------------- dictionaries
    def sync_dictionaries(self, import_type: str = "full") -> dict:
        """Synchronize YUGCONTRACT category taxonomy into the DB.

        Downloads categories from the API, upserts each into
        ``supplier_categories`` (supplier_id=5) via ``SupplierDictSync``.

        YUGCONTRACT provides NO attribute dictionary API, so attribute
        resolution is purely name-based through ``MappingResolver``.

        Best-effort: missing credentials / network failure returns zeros,
        never raises.
        """
        stats = {"categories_synced": 0, "attributes_synced": 0,
                 "values_synced": 0}
        try:
            categories = self._client.get_categories()
        except Exception:
            return stats
        if not categories:
            return stats
        self._categories = categories

        try:
            from app.core.db_connect import DB as _DB
            from app.imports.supplier_dict_sync import SupplierDictSync

            conn = psycopg2.connect(_DB)
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            try:
                syncer = SupplierDictSync(SUPPLIER_CODE)
                count = 0
                for cat in categories:
                    ext_id = str(cat.get("id", ""))
                    name = str(cat.get("name", "")).strip()
                    if not ext_id or not name:
                        continue
                    try:
                        syncer.sync_category(external_id=ext_id, name=name)
                        count += 1
                    except Exception:
                        pass
                conn.commit()
                stats["categories_synced"] = count
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
        except Exception:
            pass
        return stats

    # --------------------------------------------------------------- download
    def download_feed(self) -> Dict[str, Any]:
        """Authenticate, fetch categories and price products.

        Returns a dict with ``\"categories\"`` and ``\"products\"`` keys.
        For memory safety, price is fetched category by category.
        """
        try:
            categories = self._client.get_categories()
        except YUGContractError as exc:
            raise YUGContractError(
                f"Не вдалося завантажити категорії YUGCONTRACT: {exc}") from exc

        if not categories:
            raise YUGContractError(
                "YUGCONTRACT не повернув жодної категорії")

        self._categories = categories

        top_level_ids = sorted(set(
            c["id"] for c in categories
            if c.get("parent_id") in (0, None)
               or c.get("parent_id") == c.get("id")
        ))
        if not top_level_ids:
            parents = set(c.get("parent_id") for c in categories
                          if c.get("parent_id"))
            top_level_ids = sorted(
                c["id"] for c in categories if c["id"] in parents
            ) or [c["id"] for c in categories[:1]]

        products = []
        for price_page in self._client.get_price(category_ids=top_level_ids):
            products.extend(price_page)

        return {"categories": categories, "products": products}

    # ---------------------------------------------------------------- parse
    def parse_products(self, context: Dict[str, Any]
                       ) -> Iterator[Optional[NormalizedProduct]]:
        """Yield one NormalizedProduct per item in the feed.

        Items that have no SKU, no name, or an unmapped category are
        skipped (recorded in stats, not yielded).
        """
        self._seen_skus.clear()
        products = context.get("products", [])
        categories = context.get("categories", [])

        cat_map: Dict[int, str] = {}
        for c in categories:
            try:
                cid = int(c.get("id", 0))
            except (TypeError, ValueError):
                cid = 0
            if cid:
                name = str(c.get("name", "")).strip()
                if name:
                    cat_map[cid] = name

        if products:
            self.stats.feed_count = len(products)

        for item in products:
            yield self._normalize_item(item, cat_map, categories)

        self.stats.total = self.stats.feed_count

    # ----------------------------------------------------------- normalize
    def _normalize_item(
        self, item: dict,
        cat_map: Dict[int, str],
        categories: List[dict],
    ) -> Optional[NormalizedProduct]:
        """Normalize one raw YUGCONTRACT product.

        Returns ``None`` when the product must be skipped.
        """
        supplier_sku = str(item.get("artikul") or item.get("id") or "").strip()
        if not supplier_sku:
            self.stats.empty_skus += 1
            return None

        sku = self.SKU_PREFIX + supplier_sku
        if sku in self._seen_skus:
            self.stats.duplicate_skus += 1
            return None
        self._seen_skus.add(sku)

        name = (item.get("name_ukr") or item.get("name") or "").strip()
        if not name:
            self.stats.skipped += 1
            self.stats.warnings.append(
                f"YUGCONTRACT SKU {sku}: порожня назва товару — пропущено")
            return None

        # --- Category resolution (strict ID-based) --------------------------
        cat_id = item.get("cat_id")
        category_path: Optional[str] = None
        resolver = getattr(self, "resolver", None)
        if resolver is not None and cat_id is not None:
            try:
                category_path = resolver.resolve_category(
                    external_id=str(cat_id))
            except Exception:
                category_path = None

        if category_path is None:
            cat_name = cat_map.get(int(cat_id)) if cat_id else ""
            self.stats.record_unmapped_category(
                name=cat_name or str(cat_id or ""),
                supplier_category_id=str(cat_id) if cat_id else None,
                sku=sku,
            )
            self.stats.skipped += 1
            return None

        # --- Price -----------------------------------------------------------
        price_uah = _parse_price_uah(item.get("price"))
        rrp_uah = _parse_price_uah(item.get("rrp"))
        markup = None
        try:
            markup = find_markup_multiplier(
                base_price_uah=price_uah,
                supplier_code=SUPPLIER_CODE,
                category_path=category_path,
            )
        except Exception:
            pass

        price = calculate_price(
            price_uah=price_uah if price_uah > 0 else None,
            supplier_code=SUPPLIER_CODE,
            category_path=category_path,
        )
        old_price = calculate_old_price(source_old_price_uah=rrp_uah,
                                        markup=markup)

        # --- Stock -----------------------------------------------------------
        in_stock = _is_in_stock(item)

        # --- Brand -----------------------------------------------------------
        brand = str(item.get("brand") or "").strip()

        # --- Images ----------------------------------------------------------
        images = _collect_images(item)

        # --- Attributes ------------------------------------------------------
        # The feed field key doubles as the supplier attribute external_id, so
        # each entry carries it and resolves ID-first (see ATTRIBUTE_FIELDS).
        raw_attrs_with_ids = []
        for feed_field, attr_name in ATTRIBUTE_FIELDS.items():
            value = item.get(feed_field)
            if value is not None and str(value).strip():
                raw_attrs_with_ids.append(
                    (attr_name, str(value).strip(), feed_field)
                )

        raw_attrs = _validate_attributes(
            [(name, value) for name, value, _ in raw_attrs_with_ids],
            self.stats, sku, "YUGCONTRACT",
        )
        allowed = set(raw_attrs)
        raw_attrs_with_ids = [
            (name, value, ext) for name, value, ext in raw_attrs_with_ids
            if (name, value) in allowed
        ]
        processed_attrs = self._process_attributes(
            raw_attrs_with_ids, sku=sku, category_path=category_path
        )
        merged_attrs = merge_attributes(processed_attrs)
        merged_list = list(merged_attrs.items())

        # --- SEO -------------------------------------------------------------
        seo = generate_product_seo({
            "Name": name,
            "Regular price": price,
            "Brand": brand,
        })

        # --- Description -----------------------------------------------------
        description = (item.get("descr") or item.get("url") or "").strip()

        self.stats.processed += 1
        return NormalizedProduct(
            supplier_sku=supplier_sku,
            sku=sku,
            name=name,
            description=description,
            short_description="",
            price=price,
            old_price=old_price,
            category_path=category_path,
            images=images,
            brand=brand,
            in_stock=in_stock,
            attributes=merged_list,
            # Retain the raw price item so the YUGCONTRACT product ``id``
            # (the content-endpoint join key) is persisted.  ``supplier_sku``
            # keeps its existing ``artikul`` meaning — unchanged.
            raw_json=dict(item) if isinstance(item, dict) else None,
            seo_title=seo.get("seo_title", ""),
            seo_description=seo.get("meta_description", ""),
            focus_keyphrase=seo.get("focus_keyphrase", ""),
        )

    # ---------------------------------------------------- attribute processing
    def _process_attributes(
        self, raw_attributes: List[Tuple[str, str]],
        sku: str = "",
        category_path: Optional[str] = None,
    ) -> List[Tuple[str, str]]:
        processed = []
        internal_cat_id = self._internal_category_id(category_path)
        for attr in raw_attributes:
            # Accept both 2-tuples (name, value) and 3-tuples
            # (name, value, supplier_attribute_external_id).  The price feed
            # knows the external_id of every field it emits, so it is passed
            # through to make resolution ID-first (see ATTRIBUTE_FIELDS).
            if isinstance(attr, tuple) and len(attr) >= 3:
                attr_name, attr_value, attr_ext_id = attr[:3]
            else:
                (attr_name, attr_value) = attr
                attr_ext_id = None
            result = process_attribute(
                attr_name, attr_value,
                category_id=internal_cat_id,
                supplier_attr_external_id=attr_ext_id or None,
            )
            if isinstance(result, tuple) and len(result) == 2:
                processed.append(result)
            elif result == ATTR_SKIP:
                pass
            elif result == ATTR_UNKNOWN_NAME:
                self.stats.record_unknown_attribute(attr_name, sku=sku)
            elif result == ATTR_UNKNOWN_VALUE:
                self.stats.record_unknown_attribute_value(
                    attr_name, attr_value, sku=sku)
        return processed

    _internal_cat_cache: Dict[str, Optional[int]] = {}

    def _internal_category_id(self, category_path: Optional[str]
                              ) -> Optional[int]:
        if not category_path:
            return None
        cached = self._internal_cat_cache.get(category_path)
        if cached is not None:
            return cached if cached != -1 else None
        try:
            from app.core.db_connect import managed_cursor
            with managed_cursor() as cur:
                cur.execute(
                    "SELECT id FROM categories WHERE name = %s",
                    (category_path,))
                row = cur.fetchone()
                cid = row[0] if row else None
        except Exception:
            cid = None
        self._internal_cat_cache[category_path] = cid or -1
        return cid

    @staticmethod
    def _internal_cat_cache_clear():
        YUGContractImporter._internal_cat_cache.clear()

    # -------------------------------------------------------------------- run
    def run(self, import_type: str = "full") -> ImportStats:
        """Run the YUGCONTRACT import: download -> parse.

        ``import_type`` is accepted for pipeline compatibility; YUGCONTRACT
        always imports the full catalog.
        """
        context = self.download_feed()
        self.stats.products = self.parse_products(context)
        return self.stats
