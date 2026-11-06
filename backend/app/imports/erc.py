"""ERC (connect.erc.ua) supplier importer.

Transport lives in :mod:`app.imports.erc_client`; this module maps the
documented ERC catalogue into the shared normalized-product contract. ERC
category resolution is supplier-scoped and ID-only. The complete source item
is retained in the shared ``supplier_products.raw_json`` snapshot by
``ImportRunner``.

Documented catalogue semantics (v1.40, InfoType=6) that this module obeys:

* ``code`` is the SKU identity; ``gname`` is the product name.
* ``subCategoryId`` is the most specific category; ``categoryId`` is the
  fallback when no subcategory is present. No name-based mapping.
* ``sprice`` is the current price, but its DENOMINATION is not uniform across the
  feed: for a fixed set of ``vendorId`` values it is a foreign-currency base
  price that must be converted to UAH *before* markup, while for every other
  ``vendorId`` it is already UAH. The vendorId-scoped contract, its evidence and
  its explicit per-SKU exceptions live in :mod:`app.imports.erc_currency`; this
  module only applies it. ``PromoRIC`` is a promo price and is NOT used as the
  current price; ``RRP_UAH`` is only an old price when it is greater than the
  current price, and - being UAH by its own documented field name - is never
  currency-converted.
* ``stock`` is the documented availability flag ("наявність залишків на
  будь-якому складі"). A missing ``stock`` value is treated as NOT available
  so an out-of-stock item can never become available by accident.
* ``whs[].q`` is graduated: up to 50 is exact, above 50 it is a range. Only
  exact buckets are written to ``products.stock_qty``; the full breakdown is
  kept in ``products.warehouse`` for review.
* The catalogue endpoint exposes no product-characteristics dictionary and no
  product description, so no attributes and no descriptions are invented HERE.
  Characteristics, descriptions and photos come from the separate ERC Content
  API (api.erc.ua) and are applied afterwards by
  :mod:`app.imports.erc_content_import`, joined to this feed on the SKU.
  ERC documents that the content service publishes neither stock nor dealer
  prices, so this feed remains the only source of commercial data.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urljoin

from app.imports.erc_client import ERCAuthError, ERCClient, ERCError
from app.imports.erc_currency import (
    PRICE_CURRENCY_FOREIGN,
    PRICE_CURRENCY_UNRESOLVED,
    convert_price_to_uah,
    resolve_price_currency,
)
from app.imports.import_stats import ImportStats as SharedImportStats
from app.imports.pricing_service import (
    calculate_old_price,
    calculate_price,
    find_markup_multiplier,
    get_usd_rate,
)
from app.services.seo import generate_product_seo

SUPPLIER_CODE = "erc"
SUPPLIER_NAME = "ERC"
SUPPLIER_ID = 4
SKU_PREFIX = "ERC-"
DEFAULT_LANG = "ua"


def _get_with_source(item: dict, *keys: str, default: Any = None) -> Tuple[Any, Optional[str]]:
    """``_get`` plus the REAL item key that actually supplied the value.

    The resolution order is byte-for-byte the one :func:`_get` uses (exact match
    first, then case-insensitive, last-wins on duplicate lowercase keys), so this
    can be used wherever the source key has to be reported without changing what
    any existing caller resolves.  The key returned is the one found in ``item``
    (not the requested one), so a casing-variant match is reported truthfully.
    """
    for key in keys:
        if key in item:
            return item[key], key
    lowered: Dict[str, Tuple[str, Any]] = {}
    for item_key, value in item.items():
        lowered[str(item_key).lower()] = (str(item_key), value)
    for key in keys:
        hit = lowered.get(key.lower())
        if hit is not None:
            return hit[1], hit[0]
    return default, None


def _get(item: dict, *keys: str, default: Any = None) -> Any:
    """Read a field using documented and common casing variants."""
    value, _source = _get_with_source(item, *keys, default=default)
    return value


#: Price fields copied verbatim into an error record when an item is rejected
#: for having no usable price.  Deliberately small and fixed: the whole raw item
#: (gname, description, pic, groups, whs ...) must never end up repeated in
#: ``stats_json.errors`` once per rejected product.
_PRICE_CONTEXT_FIELDS = (
    "sprice", "price", "Price", "RRP_UAH", "PromoRIC", "vendorId", "vendor",
)

#: Longest repr kept for an unexpected value type.
_MAX_DIAG_VALUE = 120


def _json_safe(value: Any) -> Any:
    """Return a JSON-serialisable copy of a raw feed value, without normalising it.

    ERC answers in JSON, so real values are already serialisable; this guard
    exists so one surprising type can never break ``json.dumps(stats_json)`` for
    the entire job report.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)[:_MAX_DIAG_VALUE]


def _price_diagnostics(item: dict) -> Dict[str, Any]:
    """Compact, faithful snapshot of the price fields of a rejected item.

    Values are copied through UNCHANGED so that the difference between a missing
    key, an explicit ``null``, ``""``, a non-numeric string, ``0`` and a negative
    number survives into ``stats_json``.  That distinction is precisely what
    ``_number()`` erases, and it cannot be reconstructed afterwards because a
    rejected item is never persisted to ``supplier_products`` - job #170 left 747
    price errors whose raw payload was unrecoverable for exactly this reason.

    A field ABSENT from ``item`` is absent from the returned mapping, which keeps
    "key missing" and "key present with a null value" distinguishable.

    ``price_source`` is the key the ``sprice`` -> ``price`` -> ``Price`` fallback
    actually resolved to, or ``None`` when none of them was present.
    """
    context: Dict[str, Any] = {}
    if isinstance(item, dict):
        for field in _PRICE_CONTEXT_FIELDS:
            # Resolved the same way ``_get`` resolves, so the ACTUAL key the feed
            # used is captured (ERC spells it ``promoRIC``, not ``PromoRIC``), and
            # a field that is absent under any casing is simply omitted.
            value, source_key = _get_with_source(item, field)
            if source_key is not None:
                context[source_key] = _json_safe(value)
        _value, source = _get_with_source(item, "sprice", "price", "Price")
        context["price_source"] = source
    return context


def _text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\u00a0", " ").split())


def _description(value: Any) -> str:
    """Preserve supplier description markup while trimming transport whitespace."""
    if value is None:
        return ""
    return str(value).replace("\u00a0", " ").strip()


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _text(value).replace(" ", "").replace(",", ".")
    try:
        return float(text)
    except (TypeError, ValueError):
        match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
        if not match:
            return None
        try:
            return float(match.group(0))
        except ValueError:
            return None


def _flag(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    normalized = _text(value).lower()
    if normalized in {"true", "1", "yes", "так", "та"}:
        return True
    if normalized in {"false", "0", "no", "ні", "нет"}:
        return False
    return None


def _external_id(value: Any) -> str:
    """Keep IDs as strings, including documented leading zeroes."""
    return _text(value)


def _category_record(item: dict) -> Tuple[str, str, Optional[str]]:
    category_id = _external_id(_get(item, "ID", "id", "categoryId", "categoryID"))
    name = _text(_get(item, "Name", "name", "title"))
    parent = _external_id(_get(
        item, "parentId", "parentID", "ParentId", "ParentID",
        "parent_id", "parentCategoryId",
    ))
    return category_id, name, parent or None


def _product_category(item: dict) -> Tuple[str, str]:
    """Return the documented product category ID and display name.

    ``subCategoryId`` is the most specific identity when present. If it is
    absent, ``categoryId`` is used. The product name is never used as a
    mapping fallback.
    """
    sub_id = _external_id(_get(item, "subCategoryId", "subcategoryId", "SubCategoryId"))
    if sub_id:
        return sub_id, _text(_get(item, "subcategory", "subCategory", "Subcategory"))
    category_id = _external_id(_get(item, "categoryId", "categoryID", "CategoryId"))
    return category_id, _text(_get(item, "category", "Category"))


def _vendor_name(item: dict, vendors: Dict[str, str]) -> str:
    direct = _text(_get(item, "vendor", "Vendor", "vendorName"))
    if direct:
        return direct
    vendor_id = _external_id(_get(item, "vendorId", "vendorID", "VendorId"))
    return vendors.get(vendor_id, "")


def _barcode(item: dict) -> Optional[str]:
    for key in ("ean", "EAN", "bar", "BAR", "upc", "UPC", "gtin", "GTIN"):
        value = _text(_get(item, key))
        if value:
            return value
    return None


def _images(item: dict, base_url: str) -> List[str]:
    """Collect absolute/relative image URLs without duplicates."""
    candidates: List[Any] = []
    for key in ("pic", "image", "images", "pictures", "photo"):
        value = _get(item, key)
        if isinstance(value, list):
            candidates.extend(value)
        elif value not in (None, ""):
            candidates.append(value)
    result: List[str] = []
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate = _get(candidate, "url", "URL", "src", default="")
        value = _text(candidate).strip("<>")
        if not value:
            continue
        values = [part for part in re.split(r"[,;]+", value) if part.strip()] \
            if ("," in value or ";" in value) and "://" not in value else [value]
        for image_url in values:
            image_url = image_url.strip()
            if image_url.startswith("/"):
                image_url = urljoin(base_url.rstrip("/") + "/", image_url.lstrip("/"))
            if image_url.startswith(("http://", "https://")) and image_url not in result:
                result.append(image_url)
    return result


def _warehouse_text(item: dict) -> Optional[str]:
    warehouses = _get(item, "whs", "warehouses", default=[])
    if isinstance(warehouses, dict):
        warehouses = [{"id": key, "q": value} for key, value in warehouses.items()]
    if not isinstance(warehouses, list) or not warehouses:
        return None
    values: List[str] = []
    for warehouse in warehouses:
        if not isinstance(warehouse, dict):
            continue
        wid = _external_id(_get(warehouse, "id", "ID", "warehouseId"))
        qty = _number(_get(warehouse, "q", "quantity", "count"))
        if wid:
            values.append(f"{wid}:{int(qty or 0)}")
    return ";".join(values) or None


def _stock(item: dict) -> Tuple[bool, int]:
    """Use documented ``stock``; missing stock is never treated as available.

    ``whs.q`` is graduated by the API: values above 50 are ranges, not exact
    quantities. Preserve availability from ``stock``/positive buckets, but do
    not write an inexact number into products.stock_qty.
    """
    quantities: List[float] = []
    exact_quantities = True
    warehouses = _get(item, "whs", "warehouses", default=[])
    if isinstance(warehouses, dict):
        warehouses = list(warehouses.values())
    if isinstance(warehouses, list):
        for warehouse in warehouses:
            if isinstance(warehouse, dict):
                quantity = _number(_get(warehouse, "q", "quantity", "count"))
                if quantity is not None and quantity > 0:
                    quantities.append(quantity)
                    if quantity > 50:
                        exact_quantities = False
    marker = _flag(_get(item, "stock")) if "stock" in item else None
    # ``stock`` is the documented availability contract. A missing marker is
    # deliberately not inferred from graduated warehouse buckets.
    in_stock = marker is True
    quantity = int(sum(quantities)) if in_stock and exact_quantities else 0
    return in_stock, quantity


@dataclass
class NormalizedProduct:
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
    in_stock: bool = False
    stock_qty: int = 0
    barcode: Optional[str] = None
    warehouse: Optional[str] = None
    attributes: List[Tuple[str, str]] = field(default_factory=list)
    raw_attributes: List[Tuple[str, str]] = field(default_factory=list)
    raw_json: Optional[dict] = None
    seo_title: str = ""
    seo_description: str = ""
    focus_keyphrase: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class ImportStats(SharedImportStats):
    """Shared structured statistics for the ERC importer."""


class ERCImporter:
    """Download and normalize the documented ERC catalogue."""

    SKU_PREFIX = SKU_PREFIX
    SUPPLIER_CODE = SUPPLIER_CODE
    SUPPLIER_NAME = SUPPLIER_NAME
    SUPPLIER_ID = SUPPLIER_ID

    def __init__(self, client: Optional[ERCClient] = None, resolver=None):
        self.client = client
        self.resolver = resolver
        self.stats = ImportStats()
        # Single InfoType=6 snapshot.  Pagination does not exist; a transport
        # or API error raises out of download_feed before finalize.
        self.feed_is_complete = True
        self._cached_feed: Optional[dict] = None
        self._categories: List[dict] = []
        self._vendors: Dict[str, str] = {}
        self._seen_skus: set[str] = set()
        # Lazily resolved once per run; see _foreign_rate().
        self._foreign_rate_cached: Optional[float] = None

    def _get_client(self) -> ERCClient:
        if self.client is None:
            self.client = ERCClient()
        return self.client

    def _load_reference(self, client: ERCClient) -> tuple[list[dict], dict[str, str]]:
        """Fetch the reference dictionaries both endpoints need.

        Authorization failures (documented codes 105/106/107 — e.g. "no access
        for this operation") are NOT degradable: they mean the account may not
        read the catalogue at all, so they must propagate to the job layer and
        fail the import instead of silently degrading to a warning.  Ordinary
        endpoint failures for the optional vendor dictionary still degrade.
        """
        categories = client.get_categories(lang=DEFAULT_LANG)
        try:
            vendors = client.get_vendors(lang=DEFAULT_LANG)
        except ERCAuthError:
            # An access/auth rejection is not degradable: the account may not
            # read the catalogue, so it must abort the run (like get_categories).
            raise
        except ERCError as exc:
            self.stats.warnings.append(f"Не вдалося отримати список вендорів ERC: {exc}")
            vendors = []
        vendor_map: Dict[str, str] = {}
        for vendor in vendors:
            vendor_id = _external_id(_get(vendor, "ID", "id", "vendorId"))
            name = _text(_get(vendor, "Name", "name", "vendorName"))
            if vendor_id and name:
                vendor_map[vendor_id] = name
        self._categories = categories
        self._vendors = vendor_map
        return categories, vendor_map

    def download_feed(self) -> dict:
        """Fetch categories, vendors and the complete InfoType=6 snapshot."""
        if self._cached_feed is not None:
            return self._cached_feed
        client = self._get_client()
        categories, vendors = self._load_reference(client)
        products = client.get_products(lang=DEFAULT_LANG)
        self._cached_feed = {
            "categories": categories,
            "vendors": vendors,
            "products": products,
        }
        return self._cached_feed

    def _category_sync_stats(self, categories: list[dict]) -> int:
        from app.imports.supplier_dict_sync import SupplierDictSync

        sync = SupplierDictSync(self.SUPPLIER_CODE)
        count = 0
        for item in categories:
            category_id, name, parent_id = _category_record(item)
            if not category_id or not name:
                continue
            try:
                sync.sync_category(
                    external_id=category_id,
                    name=name,
                    parent_external_id=parent_id,
                    allow_name_backfill=False,
                )
                count += 1
            except Exception as exc:
                self.stats.errors.append({
                    "stage": "dictionary",
                    "external_id": category_id,
                    "error": str(exc),
                })
        return count

    def sync_dictionaries(self, import_type: str = "full") -> dict:
        """Synchronize supplier-scoped categories before resolver creation.

        ERC v1.40 exposes no product-characteristics dictionary. Therefore
        attributes and values remain untouched and are never fabricated.
        """
        try:
            context = self.download_feed()
        except ERCError as exc:
            self.stats.errors.append({"stage": "dictionary", "error": str(exc)})
            return {
                "categories_synced": 0,
                "attributes_synced": 0,
                "values_synced": 0,
            }
        return {
            "categories_synced": self._category_sync_stats(context["categories"]),
            "attributes_synced": 0,
            "values_synced": 0,
        }

    def _foreign_rate(self) -> float:
        """Project-configured foreign→UAH conversion rate, read once per run.

        ``settings.import_usd_rate`` is the project's existing conversion factor
        (44.78 at the time of writing). It is deliberately cached per import run:
        resolving it per product would add one extra database round-trip for each
        of ~36k items on top of the one ``find_markup_multiplier`` already makes.

        ``getattr`` is used because some tests build the importer through
        ``__new__``, which bypasses ``__init__``.
        """
        cached = getattr(self, "_foreign_rate_cached", None)
        if cached is None:
            try:
                cached = float(get_usd_rate())
            except Exception:
                cached = 0.0
            self._foreign_rate_cached = cached
        return cached

    def _price_pair(self, item: dict, category_path: str) -> tuple[int, Optional[int]]:
        code = _external_id(_get(item, "code", "Code", "sku", "SKU"))
        vendor_id = _external_id(_get(item, "vendorId", "vendorID", "VendorId"))
        currency = resolve_price_currency(vendor_id, code)
        raw = _number(_get(item, "sprice", "price", "Price"))
        if raw is not None and currency == PRICE_CURRENCY_UNRESOLVED:
            # Report, never guess: the raw value is kept so the item is priced
            # exactly as before the currency contract existed, and the record is
            # surfaced for manual review instead of being silently converted.
            self.stats.warnings.append(
                f"ERC {code or vendor_id}: невизначена валюта sprice "
                f"(vendorId={vendor_id or '?'}, sprice={raw}); ціну не конвертовано"
            )
        source = convert_price_to_uah(raw, currency, self._foreign_rate())
        if source is None or source <= 0:
            return 0, None
        price = calculate_price(
            price_uah=source,
            supplier_code=self.SUPPLIER_CODE,
            category_path=category_path,
        )
        # RRP_UAH is UAH by its own documented field name and is therefore never
        # currency-converted; the old_price policy below is unchanged.
        rrp = _number(_get(item, "RRP_UAH", "rrp", "RRP"))
        old_price = None
        if rrp is not None and rrp > source:
            multiplier = find_markup_multiplier(
                base_price_uah=source,
                supplier_code=self.SUPPLIER_CODE,
                category_path=category_path,
            )
            old_price = calculate_old_price(
                source_old_price_uah=rrp,
                markup=multiplier,
            )
        return price, old_price

    def _normalize_item(self, item: dict) -> Optional[NormalizedProduct]:
        if not isinstance(item, dict):
            self.stats.failed += 1
            self.stats.errors.append({"error": "ERC product item is not an object"})
            return None
        code = _external_id(_get(item, "code", "Code", "sku", "SKU"))
        if not code:
            self.stats.empty_skus += 1
            return None
        if code in self._seen_skus:
            self.stats.duplicate_skus += 1
            return None
        self._seen_skus.add(code)

        name = _text(_get(item, "gname", "name", "Name"))
        if not name:
            self.stats.failed += 1
            self.stats.errors.append({"sku": code, "error": "Empty product name"})
            return None

        category_id, category_name = _product_category(item)
        resolver = self.resolver
        category_path = None
        if resolver is not None and category_id:
            try:
                category_path = resolver.resolve_category(external_id=category_id)
            except Exception as exc:
                self.stats.errors.append({
                    "sku": code,
                    "stage": "mapping",
                    "error": str(exc),
                })
        if not category_path:
            self.stats.record_unmapped_category(
                name=category_name or category_id or "( ERC category )",
                supplier_category_id=category_id or None,
                sku=code,
            )
            self.stats.skipped += 1
            return None

        price, old_price = self._price_pair(item, category_path)
        if price <= 0:
            # SUPPLIER DATA, NOT AN IMPORTER FAILURE.
            #
            # ERC publishes these items with a selling price of 0 (738 of the
            # 747 records in job #171 also carry RRP_UAH = 0). We refuse to
            # import a product we cannot price, which is correct - but counting
            # it as a hard error failed the ENTIRE 108-minute import in which
            # 36 002 products had already been committed, and the content pass
            # had completed with 0 errors (jobs #170 and #171, identical 747
            # SKUs both times).
            #
            # The price rule is UNCHANGED: nothing is substituted, RRP_UAH is
            # still only diagnostic, and the item is still not imported. Only
            # the classification moved from "hard failure" to "skip + warning".
            self.stats.record_data_skip(
                code,
                "Missing or invalid ERC price",
                price_context=_price_diagnostics(item),
            )
            return None

        in_stock, stock_qty = _stock(item)
        brand = _vendor_name(item, self._vendors)
        images = _images(item, self._get_client().base_url)
        warehouse = _warehouse_text(item)
        seo = generate_product_seo({
            "Name": name,
            "Regular price": price,
            "Brand": brand,
        })
        self.stats.processed += 1
        return NormalizedProduct(
            supplier_sku=code,
            sku=f"{self.SKU_PREFIX}{code}",
            name=name,
            description=_description(_get(item, "description", "Description")),
            price=price,
            old_price=old_price,
            category_path=category_path,
            images=images,
            brand=brand,
            in_stock=in_stock,
            stock_qty=stock_qty,
            barcode=_barcode(item),
            warehouse=(warehouse[:255] if warehouse else None),
            attributes=[],
            raw_attributes=[],
            raw_json=dict(item),
            seo_title=seo.get("seo_title", ""),
            seo_description=seo.get("meta_description", ""),
            focus_keyphrase=seo.get("focus_keyphrase", ""),
        )

    def parse_products(self, products: list[dict]) -> Iterator[NormalizedProduct]:
        self._seen_skus.clear()
        self.stats.total = len(products)
        self.stats.feed_count = len(products)
        for item in products:
            try:
                product = self._normalize_item(item)
            except Exception as exc:
                self.stats.failed += 1
                code = _external_id(_get(item, "code", "Code")) if isinstance(item, dict) else ""
                self.stats.errors.append({
                    "sku": code,
                    "stage": "normalize",
                    "error": str(exc),
                })
                continue
            if product is not None:
                yield product

    def run(self, import_type: str = "full") -> ImportStats:
        """Run a full snapshot; ERC exposes no incremental cursor."""
        if import_type != "full":
            self.stats.warnings.append(
                "ERC API v1.40 не має incremental endpoint; для "
                f"{import_type} виконано повний snapshot."
            )
        context = self.download_feed()
        self._cached_feed = None
        self.stats.total = len(context["products"])
        self.stats.feed_count = len(context["products"])
        self.stats.products = self.parse_products(context["products"])
        return self.stats
