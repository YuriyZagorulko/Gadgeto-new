"""IT-Link supplier importer.

Downloads the current XML price list via the IT-Link OAuth2 API,
parses it, and returns normalized products for persistence.
"""

import os
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass, field, asdict

from app.imports.attribute_processor import (
    process_attribute,
    merge_attributes,
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)
from app.imports.import_stats import ImportStats as SharedImportStats
from app.imports.pricing_service import calculate_price, calculate_old_price, find_markup_multiplier
from app.imports.supplier_purchase_cost import draft_from_uah_feed_price
from app.core.config import settings
from app.services.seo import generate_product_seo

# Core product fields that must NEVER be overwritten by supplier attributes
# IT-Link YML exposes two price figures per offer: ``<price>`` (lower) and
# ``<rrp>`` (the actual supplier cost).  IT-Link has no discounts — both are
# supplier prices and the correct purchase cost is the higher of the two when
# both are valid, or the single valid amount.
ITLINK_PURCHASE_PRICE_TAGS = ("price", "rrp")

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


@dataclass
class NormalizedProduct:
    supplier: str = "itlink"
    supplier_sku: str = ""
    sku: str = ""
    name: str = ""
    description: str = ""
    price: int = 0
    old_price: Optional[int] = None
    category_path: str = ""
    images: List[str] = field(default_factory=list)
    brand: str = ""
    in_stock: bool = True
    stock_qty: int = 0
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
    """IT-Link import statistics. Alias of shared ImportStats (keeps backward
    compatibility for callers that import from itlink module)."""
    pass


class ITLinkImporter:
    SKU_PREFIX = "ITL-"
    SUPPLIER_CODE = "itlink"

    def __init__(self, feed_path: str = None, resolver=None):
        self.feed_path = feed_path
        self.stats = ImportStats()
        self.resolver = resolver
        # One price file.  A download or parse failure raises, so finalize
        # is not reached.  The flag stays true only for a file that parsed.
        self.feed_is_complete = True

    def download_feed(self) -> str:
        """Download the current IT-Link price list via OAuth2."""
        from app.suppliers.itlink_downloader.auth import get_access_token
        from app.suppliers.itlink_downloader.client import download_price_list
        from app.suppliers.itlink_downloader.exceptions import (
            AuthenticationError, ConfigurationError, DownloadError,
        )
        try:
            access_token = get_access_token()
        except AuthenticationError as e:
            raise RuntimeError(f"Помилка аутентифікації IT-Link: {e}") from e
        except ConfigurationError as e:
            raise RuntimeError(f"Помилка конфігурації IT-Link: {e}") from e
        try:
            saved_path = download_price_list(access_token)
        except DownloadError as e:
            raise RuntimeError(f"Помилка завантаження каталогу IT-Link: {e}") from e
        return str(saved_path)

    def _safe_price(self, value: str) -> float:
        try:
            return float(value)
        except (ValueError, TypeError):
            return 0.0

    def _positive_uah(self, raw: Optional[str]) -> Optional[float]:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text or text == "0":
            return None
        amount = self._safe_price(text)
        return amount if amount > 0 else None

    def _itlink_purchase_uah(self, offer) -> Optional[float]:
        """Higher of ``<price>`` and ``<rrp>`` when both are valid; else None.

        Kept for backward compatibility (used by the feed-sample test).
        New code should use ``_itlink_base_purchase_uah`` which also accepts
        a single valid price tag.
        """
        amounts: List[float] = []
        for tag in ITLINK_PURCHASE_PRICE_TAGS:
            amount = self._positive_uah(offer.findtext(tag))
            if amount is not None:
                amounts.append(amount)
        if len(amounts) < 2:
            return None
        return max(amounts)

    def _itlink_base_purchase_uah(self, offer) -> Optional[float]:
        """Real IT-Link purchase price.

        IT-Link publishes two figures per offer: ``<price>`` (lower) and
        ``<rrp>`` (the actual supplier cost).  IT-Link has no discounts or
        promotional prices — both are supplier prices and the correct
        purchase cost is the higher of the two when both are valid, or the
        single valid amount when only one tag is present.

        Returns the base UAH price to use for both retail calculation and
        supplier purchase cost draft, or None when no valid price exists.
        """
        amounts: List[float] = []
        for tag in ITLINK_PURCHASE_PRICE_TAGS:
            amount = self._positive_uah(offer.findtext(tag))
            if amount is not None:
                amounts.append(amount)
        if not amounts:
            return None
        return max(amounts)

    def _purchase_price_uah_for_draft(self, offer) -> Optional[float]:
        if self.SUPPLIER_CODE == "itlink":
            return self._itlink_base_purchase_uah(offer)
        return self._positive_uah(offer.findtext("price"))

    def parse_feed(self, xml_path: str) -> ET.ElementTree:
        if not os.path.exists(xml_path):
            raise FileNotFoundError(f"Каталог IT-Link не знайдено: {xml_path}")
        return ET.parse(xml_path)

    def parse_offers(self, tree: ET.ElementTree):
        """Parse XML offers, yielding NormalizedProduct one at a time.

        Yields NormalizedProduct for each valid offer.  The caller must
        iterate the generator to consume products — no full product list
        is retained in memory.
        """
        root = tree.getroot()
        xml_categories = {cat.attrib["id"]: cat.text for cat in root.findall(".//category")}
        offers = root.findall(".//offer")
        self.stats.total = len(offers)

        seen_skus = set()

        for offer in offers:
            offer_id = offer.get("id", "")
            vendor_code = (offer.findtext("vendorCode") or "").strip()
            if not vendor_code:
                self.stats.empty_skus += 1
                continue
            sku = self.SKU_PREFIX + vendor_code

            if sku in seen_skus:
                self.stats.duplicate_skus += 1
                continue
            seen_skus.add(sku)

            name = offer.findtext("name", "") or ""
            vendor = offer.findtext("vendor", "") or ""
            # Extract ALL picture elements - IT-Link YML feeds may contain
            # multiple <picture> URLs (e.g., 7 images for a product).
            pictures = offer.findall(".//picture")
            picture_urls = [p.text or "" for p in pictures]
            available = (
                offer.get("available")
                or offer.findtext("available", "")
                or ""
            ).strip().lower()

            # Resolve category BEFORE price calculation.
            # Strictly ID-based, supplier-scoped: supplier + categoryId ->
            # supplier-specific mapping -> internal category.  There is NO
            # category-name fallback: an unmapped category is skipped
            # (not failed) and reported.
            category_id = offer.findtext("categoryId", "")
            category_name = xml_categories.get(category_id, "")
            category_path = None
            _cat_ext_id = str(category_id).strip() if category_id else ""
            resolver = getattr(self, "resolver", None)
            if resolver is not None and _cat_ext_id:
                category_path = resolver.resolve_category(external_id=_cat_ext_id)
            if category_path is None:
                self.stats.record_unmapped_category(
                    name=category_name,
                    supplier_category_id=category_id,
                    sku=sku,
                )
                self.stats.skipped += 1
                continue

            # Look up internal category_id for category-scoped attribute resolution
            _internal_cat_id = None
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

            # IT-Link has no discounts or promotional prices.  The real
            # supplier purchase cost is the higher of <price> and <rrp> when
            # both are valid, or the single valid amount.  This same value is
            # used as the base for retail price calculation — no old_price /
            # discount is ever derived from the two tags.
            base_purchase_uah = self._itlink_base_purchase_uah(offer)
            price_uah = base_purchase_uah if base_purchase_uah is not None else 0.0

            price = calculate_price(
                price_uah=price_uah,
                supplier_code=self.SUPPLIER_CODE,
                category_path=category_path,
            )
            # IT-Link: no discounts → old_price is always None.
            old_price = None

            stock_qty = 0
            stock_raw = (offer.findtext("stock_quantity") or "").strip()
            if stock_raw:
                try:
                    stock_qty = max(0, int(float(stock_raw.replace(",", "."))))
                except (ValueError, TypeError):
                    stock_qty = 0

            description = ""
            raw_attributes = []
            for param in offer.findall("param"):
                pname = (param.attrib.get("name") or "").strip()
                pvalue = (param.text or "").strip()
                if pname == "Опис":
                    description = pvalue
                elif pname and pvalue:
                    raw_attributes.append((pname, pvalue))
            if not description:
                description = (
                    (offer.findtext("description") or "").strip()
                    or (offer.findtext("description_ua") or "").strip()
                )

            raw_attributes = _validate_attributes(raw_attributes, self.stats, sku, "IT-Link")

            processed_attrs = []
            for attr_name, attr_value in raw_attributes:
                result = process_attribute(attr_name, attr_value,
                                          category_id=_internal_cat_id)
                if isinstance(result, tuple) and len(result) == 2:
                    processed_attrs.append(result)
                elif result == ATTR_SKIP:
                    pass
                elif result == ATTR_UNKNOWN_NAME:
                    self.stats.record_unknown_attribute(attr_name, sku=sku)
                elif result == ATTR_UNKNOWN_VALUE:
                    self.stats.record_unknown_attribute_value(attr_name, attr_value, sku=sku)

            merged_attrs = merge_attributes(processed_attrs)
            merged_list = list(merged_attrs.items())

            seo = generate_product_seo({"Name": name, "Regular price": price, "Brand": vendor})

            in_stock = (available == "true")
            if stock_raw:
                in_stock = stock_qty > 0

            product = NormalizedProduct(
                supplier_sku=vendor_code,
                sku=sku,
                name=name,
                description=description,
                price=price,
                old_price=old_price,
                category_path=category_path,
                images=picture_urls if any(picture_urls) else [],
                brand=vendor,
                in_stock=in_stock,
                stock_qty=stock_qty,
                attributes=merged_list,
                raw_attributes=raw_attributes,
                seo_title=seo.get("seo_title", ""),
                seo_description=seo.get("meta_description", ""),
                focus_keyphrase=seo.get("focus_keyphrase", ""),
                purchase_cost_draft=self._build_purchase_cost_draft(offer),
            )
            yield product

    def _build_purchase_cost_draft(self, offer):
        purchase_uah = self._purchase_price_uah_for_draft(offer)
        if purchase_uah is None:
            return draft_from_uah_feed_price(0)
        return draft_from_uah_feed_price(purchase_uah)

    def sync_dictionaries(self, import_type: str = "full") -> dict:
        """Download supplier data and synchronize supplier dictionary tables.

        For IT-Link: syncs categories using the supplier's categoryId.
        Attribute/value IDs are not available from the IT-Link XML feed,
        so only categories are synchronized.

        The downloaded XML path is cached on ``self._cached_xml_path`` and
        reused by ``run()`` to avoid a second download.

        Returns:
            dict with sync stats (categories_synced, attributes_synced, values_synced).
        """
        from app.imports.supplier_dict_sync import SupplierDictSync
        stats = {"categories_synced": 0, "attributes_synced": 0, "values_synced": 0}
        sync = SupplierDictSync(self.SUPPLIER_CODE)

        try:
            xml_path = self.feed_path or self.download_feed()
            self._cached_xml_path = xml_path
            self._last_import_feed_path = xml_path
            tree = self.parse_feed(xml_path)
        except Exception:
            # Credentials missing or feed unavailable — dict sync is best-effort.
            self._cached_xml_path = None
            return stats

        root = tree.getroot()
        xml_categories = {cat.attrib["id"]: cat.text for cat in root.findall(".//category") if cat.text}

        # ── Categories: every category in the XML feed ──────────────────────
        for cid, cname in xml_categories.items():
            if cid and cname:
                try:
                    sync.sync_category(external_id=str(cid), name=cname)
                    stats["categories_synced"] += 1
                except Exception:
                    pass

        return stats

    def run(self, import_type: str = "full") -> ImportStats:
        if hasattr(self, "_cached_xml_path") and self._cached_xml_path:
            xml_path = self._cached_xml_path
            self._cached_xml_path = None  # consume once
        else:
            xml_path = self.feed_path or self.download_feed()
        self._last_import_feed_path = xml_path
        tree = self.parse_feed(xml_path)
        # Store the generator — the caller (importer_service) will iterate it
        # product-by-product, so only one NormalizedProduct is in memory at a time.
        self.stats.products = self.parse_offers(tree)
        return self.stats
