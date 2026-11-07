"""DC-Link supplier importer.

Downloads the current catalog from DC-Link API (cerebro.dclink.ua),
parses it, and returns normalized products for persistence.
"""

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass, field, asdict

import requests

from app.imports.attribute_processor import (
    process_attribute,
    merge_attributes,
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)
from app.imports.pricing_service import (
    calculate_price, calculate_old_price, find_markup_multiplier, get_usd_rate,
)
from app.imports.supplier_purchase_cost import (
    draft_from_uah_feed_price,
    draft_from_usd_feed_price,
)
from app.imports.import_stats import ImportStats as SharedImportStats
from app.core.config import settings
from app.services.seo import generate_product_seo

# Brand extraction from product names (DC-Link has no brand/vendor field)
from app.imports.brand_extractor import find_brand_in_name as _find_brand_in_name

PROTECTED_CORE_FIELDS = frozenset({
    "name", "sku", "supplier_sku", "slug", "brand", "brand_id",
    "price", "old_price", "sale_price", "cost", "purchase_cost",
    "stock_qty", "stock_quantity", "stock_status",
    "barcode", "ean", "supplier_id", "category", "category_id",
    "category_path", "images", "description", "short_description",
    "seo_title", "seo_description", "focus_keyphrase",
    "manufacturer", "vendor", "model", "articul", "article",
    "available", "in_stock", "currency", "weight", "dimensions",
})


# ── DC-Link warehouse selection ─────────────────────────────────────────────
# The ONLY DC-Link warehouse that may make a product in stock.
#
# Verified against the live DC-Link stock registry
# (``GET https://cerebro.dclink.ua/stocks/{sid}``), which returns:
#    12 = Харьков_КБТ                203 = Trade In
#    67 = Харьков_Основной   ◀ ACTIVE 396 = Стрый_Основной
#   187 = Харьков_КБТ2                404 = Корса_Киев          (Kyiv)
#   526 = Хмельницкий_Основной        540 = Киев_Левый_Основной (Kyiv)
#   1000 = Ожидается (expected)       1001 = Под заказ (pre-order)
# plus the retired ``382 = Киев_Основной``, which DC-Link no longer
# publishes and which no longer appears in any product payload.
#
# Gadgeto sells from Kharkiv only. Every other warehouse is excluded: both
# Kyiv warehouses (404 Корса_Киев, 540 Киев_Левый_Основной, 382
# Киев_Основной), Khmelnytskyi, Trade In, and the "expected" (1000) /
# "pre-order" (1001) pseudo-warehouses. Stock in an excluded warehouse never
# makes a product purchasable, and a product stocked ONLY in Kyiv is out of
# stock.
#
# This is the single supplier-specific gate: every path that could turn a
# product in stock — the ``available`` dict, its list form, and the
# ``stocks`` fallback — filters through this allow-list, so no excluded
# warehouse can re-enter availability on a later import.
MAIN_STOCK_WAREHOUSE_IDS = frozenset({67})

# DC-Link marks physical availability with a star run ('*'..'*****'), NOT a
# numeric count. There is no per-warehouse quantity in the feed to sum or
# pick from: availability is boolean and ``products.stock_qty`` stays 0.
_STAR_PATTERN = re.compile(r'^\*+$')


def _feed_amount(raw) -> Optional[float]:
    """Parse a DC-Link price the same way ``_pick_price`` does.

    Empty and non-numeric values stay missing. Zero and negative numbers
    are returned as-is so the caller can refuse them.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    try:
        return float(raw)
    except (ValueError, TypeError):
        return None


def _warehouse_id(raw) -> Optional[int]:
    """Normalise a DC-Link warehouse identifier (int or numeric string)."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _is_active_warehouse(raw) -> bool:
    """True when ``raw`` names a warehouse DC-Link stock may be sold from."""
    return _warehouse_id(raw) in MAIN_STOCK_WAREHOUSE_IDS


def _detect_in_stock(stocks, available=None) -> bool:
    """Determine whether a DC-Link product is in stock.

    DC-Link API sends three stock-related fields:
      stocks:        list of warehouse IDs where the product is carried
      available:     {warehouseID: availability} — primary availability indicator
      stocks_expected: {warehouseID: date} — upcoming deliveries

    A product is in stock ONLY when the ACTIVE warehouse (67 =
    Харьков_Основной — see ``MAIN_STOCK_WAREHOUSE_IDS``) carries the star
    marker ('*'..'*****'). Availability reported by any other warehouse —
    Kyiv above all — is ignored outright:

      star on 67 (Харьков_Основной)                        → in stock
      star only on 382/404/540 (Kyiv), 526, 203, 1000, 1001 → out of stock
      empty list []                                        → out of stock
      absent/None                                           → stocks fallback

    A present, non-empty ``available`` dict is authoritative for the whole
    product: if the active warehouse is absent or blank inside it, the
    product is out of stock and ``stocks`` is NOT consulted (that combination
    is exactly "stock in Kyiv only"). Only an empty dict ``{}`` — which
    carries no information at all — falls through to the ``stocks`` fallback,
    and that fallback is filtered through the same allow-list so an
    unqualified warehouse list can never resurrect excluded stock.

    ``stocks`` holds warehouse IDs, not quantities.
    """
    if available is not None:
        if isinstance(available, dict):
            # Non-empty dict = authoritative. Kharkiv decides, alone.
            if available:
                for wid_raw, val in available.items():
                    if (isinstance(val, str) and _STAR_PATTERN.match(val)
                            and _is_active_warehouse(wid_raw)):
                        return True
                return False
            # Empty dict {} falls through to stocks fallback (backward compat)
        elif isinstance(available, (list, tuple)):
            return any(_is_active_warehouse(w) for w in available)

    # ── Backward-compatibility fallback ─────────────────────────────────
    # ``stocks`` values are warehouse IDs, NOT quantities. They are still
    # allow-listed, so a payload that omits ``available`` cannot promote a
    # Kyiv / pre-order / expected warehouse into availability.
    return any(_is_active_warehouse(s) for s in stocks or ())


def _validate_attributes(raw_attributes, stats, sku, logger_prefix=""):
    """Check that no attribute name collides with protected core fields.
    Logs a warning and returns only safe attributes (non-core-field names)."""
    safe = []
    for attr_name, attr_value in raw_attributes:
        key = attr_name.strip().lower().replace(" ", "_").replace("-", "_")
        if key in PROTECTED_CORE_FIELDS:
            msg = f"Supplier attribute '{attr_name}' collides with protected core field — skipping"
            if stats is not None:
                stats.warnings.append(f"{logger_prefix} SKU {sku}: {msg}")
            else:
                import logging
                logging.getLogger(__name__).warning(f"{logger_prefix} SKU {sku}: {msg}")
            safe.append((attr_name, attr_value))
        else:
            safe.append((attr_name, attr_value))
    return safe


BASE_URL = "https://cerebro.dclink.ua"

# Category IDs for the full product catalog
CATEGORY_IDS = [1379, 985, 556, 1003, 565, 1146, 1462, 152, 1455, 42, 1369, 1388, 1371, 75, 1426, 1547, 798]
PRODUCTS_LIMIT = 1000


@dataclass
class NormalizedProduct:
    supplier: str = "dclink"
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
    seo_title: str = ""
    seo_description: str = ""
    focus_keyphrase: str = ""
    purchase_cost_draft: Any = field(default=None, repr=False)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImportStats(SharedImportStats):
    """DC-Link import statistics. Alias of shared ImportStats (keeps backward
    compatibility for callers that import from dclink module)."""
    pass


class DCLinkImporter:
    SKU_PREFIX = "DCL-"
    SUPPLIER_CODE = "dclink"

    def __init__(self, feed_path: str = None, categories_path: str = None,
                 resolver=None):
        self.feed_path = feed_path
        self.categories_path = categories_path
        self.stats = ImportStats()
        self.resolver = resolver
        # False when a category or page was skipped.  A successful job is not
        # a complete price list in that case, so absence sync must not run.
        self.feed_is_complete = True

    def _login(self) -> str:
        """Authenticate with DC-Link API and return session ID."""
        login = settings.SUPPLIER_DCLINK_LOGIN or ""
        password = settings.SUPPLIER_DCLINK_PASSWORD or ""
        if not login or not password:
            raise RuntimeError(
                "Не налаштовані облікові дані DC-Link. "
                "Встановіть SUPPLIER_DCLINK_LOGIN / SUPPLIER_DCLINK_PASSWORD."
            )
        password_md5 = hashlib.md5(password.encode("utf-8")).hexdigest()
        response = requests.post(
            f"{BASE_URL}/auth",
            json={"login": login, "password": password_md5},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("status") != 1:
            raise RuntimeError(f"Помилка аутентифікації DC-Link: {data}")
        if "result" not in data:
            raise RuntimeError(
                f"DC-Link auth API: 'result' key missing. "
                f"status={data.get('status')}, keys={list(data.keys())}"
            )
        return data["result"]

    def _reauthenticate(self) -> str:
        """Re-authenticate and return a fresh session ID."""
        return self._login()

    def _get_categories(self, sid: str) -> List[dict]:
        """Download supplier categories from DC-Link API."""
        response = requests.get(
            f"{BASE_URL}/categories/{sid}",
            params={"lang": "ua"},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        if "result" not in data:
            raise RuntimeError(
                f"DC-Link categories API: 'result' key missing. "
                f"status={data.get('status')}, keys={list(data.keys())}, "
                f"body={str(data)[:200]}"
            )
        return data["result"]

    def _get_products(self, sid: str, category_id: int) -> list:
        """Download products for a category with pagination."""
        products = []
        offset = 0
        reauthed = False
        while True:
            try:
                response = requests.get(
                    f"{BASE_URL}/products/{category_id}/{sid}",
                    params={"lang": "ua", "limit": PRODUCTS_LIMIT, "offset": offset},
                    timeout=60,
                )
                response.raise_for_status()
                data = response.json()
            except Exception as e:
                if not reauthed:
                    sid = self._reauthenticate()
                    reauthed = True
                    continue
                raise
            if "result" not in data or not isinstance(data["result"], dict):
                if data.get("status") == 0:
                    # A skipped category would be a partial price list.  Fail
                    # the import instead of returning success without those SKUs.
                    raise RuntimeError(
                        f"DC-Link products API повернув помилку для категорії {category_id}: "
                        f"error_code={data.get('error_code')}, {data.get('error_message', '')}"
                    )
                if not reauthed:
                    sid = self._reauthenticate()
                    reauthed = True
                    continue
                raise RuntimeError(
                    f"DC-Link products API: unexpected response for category {category_id}. "
                    f"status={data.get('status')}, result_type={type(data.get('result')).__name__}, "
                    f"body={str(data)[:200]}"
                )
            result = data["result"]
            chunk = result.get("list")
            if chunk is None:
                if not reauthed:
                    sid = self._reauthenticate()
                    reauthed = True
                    continue
                raise RuntimeError(
                    f"DC-Link products API: 'list' key missing for category {category_id}. "
                    f"result_keys={list(result.keys())}, body={str(data)[:200]}"
                )
            if not chunk:
                break
            products.extend(chunk)
            if len(chunk) < PRODUCTS_LIMIT:
                break
            offset += PRODUCTS_LIMIT
            time.sleep(0.2)
        return products

    def _get_products_content(self, sid: str, product_ids: list) -> list:
        """Download full product details (attributes, images, descriptions)."""
        all_content = []
        batch_size = 500
        total = len(product_ids)
        reauthed = False

        for i in range(0, total, batch_size):
            batch = product_ids[i:i + batch_size]
            ids_str = ",".join(map(str, batch))

            while True:
                try:
                    response = requests.post(
                        f"{BASE_URL}/products/content/{sid}",
                        json={"lang": "ua", "productIDs": ids_str},
                        headers={"Content-Type": "application/json"},
                        timeout=120,
                    )
                    if response.status_code == 200:
                        data = response.json()
                        if data.get("status") == 1:
                            fetched = data.get("result")
                            if isinstance(fetched, list):
                                all_content.extend(fetched)
                                break
                            # result is not a list — try once more
                    if not reauthed:
                        sid = self._reauthenticate()
                        reauthed = True
                        continue
                    # Log warning for non-retryable failure
                    code = response.status_code if 'response' in dir() else 0
                    self.stats.warnings.append(
                        f"Не вдалося отримати деталі товарів: HTTP {code} для {len(batch)} продуктів"
                    )
                    break
                except requests.RequestException as e:
                    if not reauthed:
                        sid = self._reauthenticate()
                        reauthed = True
                        continue
                    self.stats.warnings.append(
                        f"Не вдалося отримати деталі товарів: {e} для {len(batch)} продуктів"
                    )
                    break

            time.sleep(0.2)

        return all_content, sid

    def download_feed(self) -> Tuple[list, dict]:
        """Download full catalog via DC-Link API.

        Merges data from two endpoints:
        1. List endpoint: /products/{category_id}/{sid} — provides base product
           data (prices, stocks, names, full_image, etc.)
        2. Content endpoint: /products/content/{sid} — provides enriched data
           (options/attributes, description, additional images, name_ua/name_ru)

        Returns:
            (merged_products_list, dc_cat_map) where each product dict has
            fields from both the list and content endpoints.
        """
        sid = self._login()
        dc_categories = self._get_categories(sid)
        dc_cat_map = {}
        for c in dc_categories:
            cid = c.get("categoryID") or c.get("id")
            cname = c.get("name") or ""
            if cid:
                dc_cat_map[str(cid)] = cname

        # Step 1: Collect all products from the list endpoint (has prices, stock)
        all_product_ids = []
        base_products = {}  # productID -> product dict from list endpoint
        for cat_id in CATEGORY_IDS:
            chunk = self._get_products(sid, cat_id)
            for item in chunk:
                item_id = item.get("productID") or item.get("id")
                if item_id:
                    all_product_ids.append(item_id)
                    base_products[str(item_id)] = item

        # Record how many products the feed listed
        self.stats.feed_count = len(all_product_ids)

        # Step 2: Fetch enriched content from content endpoint (has options, description, images)
        content_list = self._get_products_content(sid, all_product_ids)
        if isinstance(content_list, tuple):
            content_list, sid = content_list

        # Step 3: Merge content into base products
        for enriched in content_list:
            pid = enriched.get("productID")
            if pid is None:
                continue
            base = base_products.get(str(pid))
            if base is None:
                # Enriched product not in base list — use as-is
                base_products[str(pid)] = enriched
                continue

            # Merge enriched fields into base product
            # Description from content endpoint
            if enriched.get("description"):
                base["description"] = enriched["description"]
            # Options/attributes from content endpoint
            if enriched.get("options") is not None:
                base["options"] = enriched["options"]
            # Additional images from content endpoint (structured format)
            if enriched.get("images"):
                base["content_images"] = enriched["images"]
            # Name fallback: use name_ua if name is empty
            if not base.get("name") or base.get("name") is None:
                base["name"] = enriched.get("name_ua") or enriched.get("name_ru") or ""
            # Brief description fallback
            if not base.get("brief_description") and enriched.get("brief_description"):
                base["brief_description"] = enriched["brief_description"]

        return list(base_products.values()), dc_cat_map

    def _pick_price(self, item: dict, category_path: str = None) -> int:
        """Pick and calculate the final price in kopecks.

        Priority: price_uah -> price_usd -> 0.
        """
        price_uah = None
        uah_val = item.get("price_uah") or item.get("PriceUAH")
        if uah_val:
            try:
                price_uah = float(uah_val)
            except (ValueError, TypeError):
                pass

        price_usd = None
        if price_uah is None:
            usd_val = item.get("price") or item.get("Price")
            if usd_val:
                try:
                    price_usd = float(usd_val)
                except (ValueError, TypeError):
                    pass

        return calculate_price(
            price_uah=price_uah,
            price_usd=price_usd,
            supplier_code=self.SUPPLIER_CODE,
            category_path=category_path,
        )

    def _purchase_cost_draft(self, item: dict):
        """Dealer price for supplier_products, separate from retail.

        A positive ``price_uah`` wins. Otherwise a positive ``price`` is the
        USD fallback. Missing, zero, and negative amounts produce no draft,
        so a later import cannot replace a stored cost with an empty one.
        """
        price_uah = _feed_amount(item.get("price_uah") or item.get("PriceUAH"))
        price_usd = _feed_amount(item.get("price") or item.get("Price"))
        if price_uah is not None and price_uah > 0:
            return draft_from_uah_feed_price(price_uah)
        if price_usd is not None and price_usd > 0:
            return draft_from_usd_feed_price(price_usd)
        return None

    def parse_products(self, feed: list, dc_cat_map: dict):
        """Parse downloaded products, yielding NormalizedProduct one at a time.

        Yields a NormalizedProduct for each valid product.  No full product
        list is retained in memory — the caller must iterate the generator
        to consume products.
        """
        self.stats.total = len(feed)
        seen_skus = set()

        for item in feed:
            articul = str(item.get("articul") or item.get("artikul") or item.get("article") or item.get("sku") or "").strip()
            if not articul:
                self.stats.empty_skus += 1
                continue
            sku = self.SKU_PREFIX + articul

            if sku in seen_skus:
                self.stats.duplicate_skus += 1
                continue
            seen_skus.add(sku)

            name = item.get("name") or item.get("Name") or ""
            category_id = str(item.get("category_id") or item.get("categoryID") or item.get("CategoryId") or "")
            category_name = dc_cat_map.get(category_id, "")

            # Resolve category BEFORE price calculation.
            # Strictly ID-based, supplier-scoped: supplier + category_id ->
            # supplier-specific mapping -> internal category.  There is NO
            # category-name fallback: an unmapped category is skipped
            # (not failed) and reported.
            category_path = None
            resolver = getattr(self, "resolver", None)
            if resolver is not None and category_id:
                category_path = resolver.resolve_category(external_id=category_id)
            if category_path is None:
                self.stats.record_unmapped_category(
                    name=category_name,
                    supplier_category_id=category_id,
                    sku=sku,
                )
                self.stats.skipped += 1
                continue

            # Look up internal category_id for category-scoped attribute resolution
            try:
                import psycopg2
                from app.core.db_connect import DB
                _conn = psycopg2.connect(DB)
                _cur = _conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
                _cur.execute("SELECT id FROM categories WHERE name = %s", (category_path,))
                _cat_row = _cur.fetchone()
                _internal_cat_id = _cat_row["id"] if _cat_row else None
                _conn.close()
            except Exception:
                _internal_cat_id = None

            price = self._pick_price(item, category_path=category_path)
            purchase_cost_draft = self._purchase_cost_draft(item)
            images = []
            full_image = item.get("full_image")
            if full_image:
                images.append(str(full_image))
            # Also check for additional images from the content endpoint
            # (structured array of {full_image, small_image, ...} dicts)
            content_images = item.get("content_images") or []
            for im in content_images:
                url = str(im.get("full_image") or im.get("url") or "")
                if url and url not in images:
                    images.append(url)
            other_images = item.get("other_images") or item.get("images") or []
            for im in other_images:
                if isinstance(im, dict):
                    url = str(im.get("url") or im.get("path") or im.get("full_image") or "")
                else:
                    url = str(im)
                if url and url not in images:
                    images.append(url)

            stocks = item.get("stocks") or []
            stock_available = item.get("available") or {}
            in_stock = _detect_in_stock(stocks, stock_available)

            raw_options = item.get("options") or []
            raw_attrs_with_ids = []
            for opt in raw_options:
                opt_name = (opt.get("OptionName") or opt.get("name") or "").strip()
                opt_value = (opt.get("ValueName") or opt.get("value") or "").strip()
                opt_filter_id = str(opt.get("OptionID") or opt.get("FilterID") or "").strip()
                opt_value_id = str(opt.get("ValueID") or "").strip()
                if opt_name and opt_value:
                    raw_attrs_with_ids.append((opt_name, opt_value, opt_filter_id, opt_value_id))
            raw_attributes = [(n, v) for n, v, _, _ in raw_attrs_with_ids]
            raw_attributes = _validate_attributes(raw_attributes, self.stats, sku, "DC-Link")

            processed, unknown_names, unknown_values = self._process_attributes(
                raw_attrs_with_ids, sku=sku, category_id=_internal_cat_id)

            merged_list = list(merge_attributes(processed).items())

            brief = item.get("brief") or item.get("brief_description") or item.get("short_description") or item.get("ShortDescription") or ""
            description = item.get("description") or item.get("Description") or brief or ""

            # Extract brand from product name (DC-Link API has no brand/vendor field)
            brand = _find_brand_in_name(name)

            seo = generate_product_seo({"Name": name, "Regular price": price, "Brand": brand})

            product = NormalizedProduct(
                brand=brand,
                supplier_sku=articul,
                sku=sku,
                name=name,
                description=description,
                short_description=brief,
                price=price,
                purchase_cost_draft=purchase_cost_draft,
                category_path=category_path,
                images=images,
                in_stock=in_stock,
                attributes=merged_list,
                raw_attributes=raw_attributes,
                seo_title=seo.get("seo_title", ""),
                seo_description=seo.get("meta_description", ""),
                focus_keyphrase=seo.get("focus_keyphrase", ""),
            )
            yield product

    def _process_attributes(self, raw_attrs, sku: str = "",
                              category_id: int | None = None):
        processed = []
        for item in raw_attrs:
            # Support both 4-tuples (name, value, filter_id, value_id) and 2-tuples
            if isinstance(item, tuple) and len(item) >= 4:
                attr_name, attr_value, attr_ext_id, val_ext_id = item[:4]
            else:
                attr_name, attr_value = item
                attr_ext_id = val_ext_id = None
            result = process_attribute(
                attr_name, attr_value,
                category_id=category_id,
                supplier_attr_external_id=attr_ext_id or None,
                supplier_value_external_id=val_ext_id or None,
            )
            if isinstance(result, tuple) and len(result) == 2:
                processed.append(result)
            elif result == ATTR_SKIP:
                pass
            elif result == ATTR_UNKNOWN_NAME:
                self.stats.record_unknown_attribute(attr_name, sku=sku)
            elif result == ATTR_UNKNOWN_VALUE:
                self.stats.record_unknown_attribute_value(attr_name, attr_value, sku=sku)
        return processed, [], []

    def sync_dictionaries(self, import_type: str = "full") -> dict:
        """Download supplier data and synchronize supplier dictionary tables.

        Called by importer_service BEFORE the MappingResolver is built so that
        dictionary rows (categories, attributes, attribute values) with their
        external IDs exist in the database before products are resolved.

        The downloaded feed is cached on ``self._cached_feed`` and reused by
        ``run()`` to avoid a second full download.

        Returns:
            dict with sync stats (categories_synced, attributes_synced, values_synced).
        """
        from app.imports.supplier_dict_sync import SupplierDictSync
        stats = {"categories_synced": 0, "attributes_synced": 0, "values_synced": 0}
        sync = SupplierDictSync(self.SUPPLIER_CODE)

        try:
            feed, dc_cat_map = self.download_feed()
            self._cached_feed = (feed, dc_cat_map)
        except Exception:
            # Credentials missing or API unreachable — dictionary sync is best-effort.
            self._cached_feed = None
            return stats

        # ── Categories: every category in the API response ─────────────────
        for cid, cname in dc_cat_map.items():
            if cid and cname:
                try:
                    sync.sync_category(external_id=str(cid), name=cname)
                    stats["categories_synced"] += 1
                except Exception:
                    pass

        # ── Attributes + values: extract unique (name, FilterID/OptionID,
        #    value, ValueID) tuples from the product feed options.  This does
        #    NOT create mappings — it only populates the source dictionary. ──
        seen_attrs = set()
        for item in (feed or []):
            options = item.get("options") or []
            for opt in options:
                opt_name = (opt.get("OptionName") or opt.get("name") or "").strip()
                opt_value = (opt.get("ValueName") or opt.get("value") or "").strip()
                opt_filter_id = str(opt.get("OptionID") or opt.get("FilterID") or "").strip()
                opt_value_id = str(opt.get("ValueID") or "").strip()
                if not opt_name:
                    continue
                attr_key = (opt_filter_id or opt_name)  # dedupe by ID when present
                if attr_key in seen_attrs:
                    continue
                seen_attrs.add(attr_key)
                sa_id = sync.sync_attribute(
                    external_id=opt_filter_id or None,
                    name=opt_name,
                )
                if sa_id is not None:
                    stats["attributes_synced"] += 1
                if sa_id is not None and opt_value:
                    sync.sync_value(
                        supplier_attribute_id=sa_id,
                        external_id=opt_value_id or None,
                        value=opt_value,
                    )
                    stats["values_synced"] += 1

        return stats

    def run(self, import_type: str = "full") -> ImportStats:
        if hasattr(self, "_cached_feed") and self._cached_feed is not None:
            feed, dc_cat_map = self._cached_feed
            self._cached_feed = None  # consume once
        else:
            feed, dc_cat_map = self.download_feed()
        # Store the generator — the caller (importer_service) will iterate it
        # product-by-product, so only one NormalizedProduct is in memory at a time.
        self.stats.products = self.parse_products(feed, dc_cat_map)
        return self.stats
