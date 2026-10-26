"""Prom.ua YML feed generator.

Generates a Yandex Market / Prom.ua flavoured XML feed with all products
that are active, available, have a mapped category, and a positive price.
Dynamic commission from PromPricingResolver is applied.

Product images
--------------
``<picture>`` is emitted from the catalogue's own ``product_images.url``
values, loaded in one batched query by ``load_exportable_images`` and rendered
by ``_build_xml``.  The main image (``is_primary``) comes first, followed by
the remaining images, and admin-suppressed rows never reach the feed.  Prom.ua
allows at most ``MAX_PICTURES_PER_OFFER`` (10) pictures per offer; additional
catalogue images are not written to XML and are not modified in the database.

It used to be ``f"{image_base}/media/products/{product_id}.jpg"`` — a path
derived from the product id, which matches no file in this catalogue
(``/app/media/products/`` holds 8 hash-named uploads, not one file per
product), so every single ``<picture>`` in the generated feed 404'd.  No image
URL is ever synthesised from a product id any more; a product without a
usable image simply gets no ``<picture>`` at all.

Prom.ua allows at most ten ``<picture>`` tags per offer.  The feed keeps the
catalogue order (main image first) and drops any further urls at render time
only — nothing is deleted from ``product_images``.
"""

import logging
import os
import os as std_os
import tempfile
from datetime import datetime
from typing import Optional
from xml.etree.ElementTree import Element, SubElement, fromstring, tostring

import psycopg2
import psycopg2.extras

from app.channels.mapping_resolver import ChannelMappingResolver
from app.channels.prom.client import PROM_API_BASE
from app.channels.prom.prom_transformer import to_prom_payload
# ``final_stock_quantity`` / ``ROZETKA_IN_STOCK_QUANTITY`` are the project-wide
# single source of truth for the exported stock value (see the module docstring
# of app.channels.rozetka.payload): ``in_stock`` is the authoritative signal and
# DC-Link does not provide exact counts, so ``products.stock_qty`` is 0 for the
# whole catalogue.  The feed reuses that rule instead of inventing a second one.
from app.channels.rozetka.payload import final_stock_quantity
from app.core.config import settings
from app.core.db_connect import DB

logger = logging.getLogger("prom.feed")

# Where the generated feed gets written (relative to backend root)
FEED_DIR = "static/exports"
FEED_FILENAME = "prom.xml"
FEED_PATH = f"{FEED_DIR}/{FEED_FILENAME}"

#: Public path the feed is served from (the ``/static`` mount in ``app.main``).
FEED_URL_PATH = "/static/exports/" + FEED_FILENAME

CHANNEL_ID = 2  # Prom.ua channel

#: Prom.ua rejects offers with more than 10 ``<picture>`` tags per product.
MAX_PICTURES_PER_OFFER = 10


def resolve_prom_image_base(public_base_url: str = "") -> str:
    """Public origin used to absolutize stored ``/media/...`` image urls.

    Callers may pass an explicit override (manual export body, tests).  When
    empty, the same source as catalog automation is used
    (``app.tasks.state.export_public_base_url``).
    """
    explicit = (public_base_url or "").strip()
    if explicit:
        return explicit.rstrip("/")
    from app.tasks.state import export_public_base_url

    resolved = export_public_base_url()
    return (resolved or "").rstrip("/")


def _require_image_base_for_local_media(products: list[dict],
                                        image_base: str) -> None:
    """Refuse to build a feed that would silently drop local ``/media/`` urls."""
    if image_base:
        return
    from app.channels.image_eligibility import is_local_media_url

    for product in products:
        for url in product.get("image_urls") or ():
            if is_local_media_url(url):
                raise ValueError(
                    "Prom.ua фід містить локальні зображення (/media/...), але "
                    "не задано публічний базовий URL (CATALOG_SYNC_PUBLIC_BASE_URL "
                    "або FRONTEND_URL). Встановіть CATALOG_SYNC_PUBLIC_BASE_URL "
                    "і повторіть експорт."
                )


def _offer_picture_urls(
    image_urls: list[str],
    image_base: str,
    max_pictures: int = MAX_PICTURES_PER_OFFER,
) -> list[str]:
    """Absolute ``<picture>`` values for one offer, in catalogue order, capped."""
    out: list[str] = []
    for image_url in image_urls or ():
        if len(out) >= max_pictures:
            break
        picture = _absolute_image_url(image_url, image_base)
        if picture:
            out.append(picture)
    return out


def _assert_local_pictures_in_xml(xml_bytes: bytes, products: list[dict],
                                  image_base: str) -> None:
    """Ensure every exported local image url became an absolute ``<picture>``."""
    if not image_base:
        return
    from app.channels.image_eligibility import is_local_media_url

    payload = xml_bytes.split(b"?>", 1)[-1]
    root = fromstring(payload)
    for product in products:
        exported = set(
            _offer_picture_urls(product.get("image_urls") or (), image_base)
        )
        if not exported:
            continue
        offer = root.find(f".//offer[@id='{product['id']}']")
        if offer is None:
            raise ValueError(
                f"Prom.ua feed validation failed: offer {product['id']} missing"
            )
        pictures = {(el.text or "").strip() for el in offer.findall("picture")}
        for url in product.get("image_urls") or ():
            if not is_local_media_url(url):
                continue
            expected = _absolute_image_url(url, image_base)
            if not expected or expected not in exported:
                continue
            if expected not in pictures:
                raise ValueError(
                    "Prom.ua feed validation failed: local image was not "
                    f"published as an absolute <picture> ({url})"
                )


def _assert_max_pictures_per_offer(
    xml_bytes: bytes,
    max_pictures: int = MAX_PICTURES_PER_OFFER,
) -> None:
    """Refuse to publish XML that violates Prom's per-offer picture limit."""
    payload = xml_bytes.split(b"?>", 1)[-1]
    root = fromstring(payload)
    for offer in root.findall(".//offer"):
        count = len(offer.findall("picture"))
        if count > max_pictures:
            oid = offer.get("id", "?")
            raise ValueError(
                f"Prom.ua feed validation failed: offer {oid} has {count} "
                f"<picture> tags (limit {max_pictures})"
            )


def _atomic_write(path: str, payload: bytes) -> None:
    """Write ``payload`` to ``path`` atomically (same pattern as Google feed)."""
    directory = std_os.path.dirname(path) or "."
    std_os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with std_os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if std_os.path.exists(tmp_path):
            std_os.unlink(tmp_path)
        raise


def generate_feed(
    channel_id: int = CHANNEL_ID,
    public_base_url: str = "",
    output_path: str = "",
) -> dict:
    """Build the YML feed and write it to ``output_path`` (or FEED_PATH).

    Returns a summary dict with product_count, categories_count and path.
    """
    target = output_path or FEED_PATH
    if not output_path:
        std_os.makedirs(FEED_DIR, exist_ok=True)

    image_base = resolve_prom_image_base(public_base_url)

    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        resolver = ChannelMappingResolver(channel_id=channel_id, channel_code="prom")
        categories, products = _fetch_feed_data(cur, channel_id, resolver)
        _require_image_base_for_local_media(products, image_base)
        xml_bytes = _build_xml(categories, products, image_base)
        _assert_local_pictures_in_xml(xml_bytes, products, image_base)
        _assert_max_pictures_per_offer(xml_bytes)
        _atomic_write(target, xml_bytes)
        logger.info("Feed written to %s (%d products, %d categories)",
                    target, len(products), len(categories))
        from app.channels.prom.import_job import public_feed_url

        feed_url = public_feed_url(image_base)
        return {
            "product_count": len(products),
            "categories_count": len(categories),
            "path": target,
            "url": feed_url or None,
            "url_path": FEED_URL_PATH,
        }
    finally:
        conn.close()


def _fetch_feed_data(cur, channel_id: int, resolver: ChannelMappingResolver):
    """Fetch categories + products eligible for Prom.ua export."""
    # Fetch mapped external categories (channel_category_mappings)
    cur.execute(
        """SELECT DISTINCT cec.external_id, cec.name
           FROM channel_category_mappings ccm
           JOIN channel_external_categories cec
             ON cec.channel_id = ccm.channel_id
            AND cec.external_id = ccm.external_category_id
           WHERE ccm.channel_id = %s AND ccm.status = 'accepted'
             AND COALESCE(cec.taxonomy_kind, 'marketplace') = 'marketplace'""",
        (channel_id,),
    )
    categories = {row["external_id"]: row["name"] for row in cur.fetchall()}

    # Persisted export selection: max product count + selected internal
    # categories. Resolved here so the feed publishes exactly the set the admin
    # preview shows. ``select_product_ids`` uses the same gates and the same
    # canonical ORDER BY p.id, so the preview cannot drift from the feed.
    from app.channels.prom.export_selection import select_product_ids
    selected_ids = set(select_product_ids(cur, channel_id))

    return categories, fetch_exportable_products(cur, channel_id, selected_ids)


# Ordering used everywhere the catalogue is asked "which image comes first?".
# ``is_primary DESC`` puts the product's main image first; ``sort_order, id``
# is the project-wide tie-breaker (app.imports.import_runner:1035,
# app.api.v1.homepage:41, app.api.v1.catalog_new:445).  Kept as one constant so
# the feed can never order images differently from the storefront.
IMAGE_ORDER_SQL = "ORDER BY is_primary DESC, sort_order, id"


def load_exportable_images(cur, product_ids: list[int]) -> dict[int, list[str]]:
    """Non-suppressed ``product_images.url`` per product, main image first.

    ONE query for the whole export batch.  This is deliberately a separate
    batched read rather than a correlated sub-select on the product query
    (``DISTINCT ON (p.id)`` would multiply a product's row by its image
    count) and rather than a per-product lookup, which would be an N+1 over
    ~5.4k exported products.

    ``is_suppressed`` marks images an admin hid from the storefront
    (migration 027), so they must not reach a marketplace feed either — the
    feed has to show exactly what the landing page shows.

    NULL / blank urls are dropped here rather than at render time, and no URL
    is ever synthesised: a product without a usable image simply ends up with
    an empty list and gets no ``<picture>``.

    Shared availability rule (``app.channels.image_eligibility``): local
    ``/media/...`` urls qualify only when the file exists under the media
    root; supplier http(s) urls qualify syntactically (no HTTP during
    export).
    """
    if not product_ids:
        return {}
    cur.execute(
        f"""SELECT product_id, url
              FROM product_images
             WHERE product_id = ANY(%s)
               AND is_suppressed = FALSE
               AND url IS NOT NULL
               AND btrim(url) <> ''
             {IMAGE_ORDER_SQL}""",
        (list(product_ids),),
    )
    from app.channels.image_eligibility import is_image_row_usable

    images: dict[int, list[str]] = {}
    for row in cur.fetchall():
        url = (row["url"] or "").strip()
        if not url:
            continue
        if not is_image_row_usable({"url": url, "is_suppressed": False}):
            continue
        images.setdefault(row["product_id"], []).append(url)
    return images


def fetch_exportable_products(cur, channel_id: int,
                             restrict_to_ids: Optional[set] = None) -> list[dict]:
    """Single source of truth for Prom.ua export gates, stock and pricing.

    Shared by the YML feed builder (``_build_xml`` via ``_fetch_feed_data``)
    and the bulk price/stock API push (``app.channels.prom.sync``) so the two
    automation paths can never drift apart: identical export gates, identical
    canonical stock rule, identical commission-aware pricing.

    ``restrict_to_ids`` applies the persisted export selection (max products +
    selected internal categories) to the feed only. It is a post-query filter on
    the canonical ordering, so it can never change which product WINS the
    DISTINCT ON tie-break — only which of those canonical rows are published.
    The per-category quotas are already resolved by the caller.
    """
    # Fetch exportable products.  A product can belong to several internal
    # categories (many-to-many via product_categories); if more than one of
    # them has an accepted external mapping, DISTINCT ON (p.id) picks the
    # first one deterministically.
    #
    # ``is_active = True``, ``is_visible = True``, ``price > 0`` and an accepted
    # channel category mapping are the export gates.
    #
    # The stock gate MUST NOT use ``product.stock_qty``: DC-Link supplies no
    # exact counts, so ``stock_qty`` is 0 for every product in the catalogue
    # while ``stock_status`` carries the real availability.  Filtering on
    # ``stock_qty > 0`` silently produced an EMPTY feed.  Availability is
    # therefore expressed through ``final_stock_quantity`` (in_stock →
    # quantity, otherwise 0) exactly like the Rozetka export path.
    #
    # The gates are NOT restated here: ``ELIGIBLE_JOINS`` / ``ELIGIBLE_PREDICATE``
    # are the single canonical rule shared with ``export_selection`` (category
    # counts, preview and ``select_product_ids``), so the feed, the admin preview
    # and the category table can never disagree about what is exportable.  Prom
    # publishes only purchasable offers, so a published-but-out-of-stock product
    # is excluded here too.
    from app.channels.prom.export_selection import ELIGIBLE_JOINS, ELIGIBLE_PREDICATE
    cur.execute(
        f"""SELECT DISTINCT ON (p.id)
                  p.id, p.sku, p.name, p.price, p.stock_qty, p.stock_status,
                  p.status AS product_status,
                  p.brand_id, b.name AS brand_name,
                  ccm.external_category_id, cec.name AS category_name
           {ELIGIBLE_JOINS}
           LEFT JOIN brands b ON b.id = p.brand_id
           WHERE{ELIGIBLE_PREDICATE}
           ORDER BY p.id""",
        {"channel_id": channel_id},
    )
    products = [dict(r) for r in cur.fetchall()]

    if restrict_to_ids is not None:
        products = [p for p in products if p["id"] in restrict_to_ids]

    # Real image urls for the whole batch in ONE query (see
    # ``load_exportable_images``).  ``image_urls`` is an additive key: the
    # only other consumer of this loader (``app.channels.prom.sync``) reads
    # id / export_price / available / export_qty and is unaffected.
    # Shared image rule: products with no qualifying image (missing local
    # file, blank, suppressed) are EXCLUDED here — not exported imageless.
    # ``load_exportable_images`` already applies the file-existence check,
    # so an empty ``image_urls`` list means "no usable image".
    images_by_product = load_exportable_images(cur, [p["id"] for p in products])
    kept = []
    for p in products:
        p["image_urls"] = images_by_product.get(p["id"], [])
        if p["image_urls"]:
            kept.append(p)
    products = kept

    # Canonical stock rule → offer availability and quantity_in_stock.
    for p in products:
        qty = final_stock_quantity(p)
        p["export_qty"] = qty
        p["available"] = qty > 0

    # Apply the SAME channel pricing as the real multi-channel export path.
    # ``app.channels.export_settings.calculate_prom_export_price`` is the single
    # source of truth: a saved Prom.ua commission rule for the mapped category
    # (commission compensation), otherwise the configured default markup.
    #
    # ``products.price`` is stored in KOPECKS (see calculate_export_price
    # docstring); the pricing helpers return UAH (major units), which is what
    # YML ``<price>`` requires.  The previous version published the raw kopeck
    # value as UAH (100x overpricing).
    from app.channels.export_settings import (
        DEFAULT_EXPORT_SETTINGS,
        calculate_prom_export_price,
        load_export_settings,
    )
    from app.services.prom_pricing import PromPricingResolver

    pricing = PromPricingResolver(cur=cur, channel_id=channel_id)
    try:
        settings = load_export_settings(cur, channel_id)
    except ValueError:
        settings = dict(DEFAULT_EXPORT_SETTINGS)

    for p in products:
        cost = p["price"] or 0
        export_price = calculate_prom_export_price(
            cost, str(p["external_category_id"]), pricing, settings,
            p.get("brand_name"))
        if not export_price or export_price <= 0:
            # Defensive fallback: kopecks -> UAH without any markup.
            export_price = float(cost) / 100.0
        p["export_price"] = export_price

    return products


def _absolute_image_url(url: str, image_base: str) -> str:
    """Absolute URL for one stored ``product_images.url``, or ``""`` to skip it.

    Stored urls are already absolute (supplier CDN hosts), so they pass
    through untouched — that is the whole point: the feed publishes the real
    asset instead of a path invented from the product id, and no absolute
    url is ever rewritten back into a relative one.

    A root-relative value is completed with ``image_base`` when one is
    configured, mirroring ``app.channels.validation._build_transform_payload``.
    Without a base the value is dropped rather than emitted relative, because
    a marketplace cannot fetch a relative path.

    Anything that is neither an absolute http(s) url nor a rooted path
    (protocol-relative ``//host/x``, ``data:``, junk) is dropped: an unusable
    ``<picture>`` is worse than no ``<picture>`` at all.
    """
    value = (url or "").strip()
    if not value:
        return ""
    if value.startswith(("http://", "https://")):
        return value
    if not value.startswith("/"):
        return ""
    if not image_base:
        return ""
    return image_base.rstrip("/") + value


def _build_xml(
    categories: dict[str, str],
    products: list[dict],
    image_base: str,
) -> bytes:
    """Build the Yandex Market YML XML.

    ``image_base`` is only a fallback used to complete genuinely
    root-relative stored urls (see ``_absolute_image_url``).  It is NOT a
    prefix for generated filenames and is not required for the feed to carry
    images.
    """
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M")
    yml = Element("yml_catalog", attrib={"date": now})
    shop = SubElement(yml, "shop")
    SubElement(shop, "name").text = "Gadgeto"
    SubElement(shop, "company").text = "Gadgeto"
    SubElement(shop, "url").text = settings.FRONTEND_URL

    # Categories
    cats_el = SubElement(shop, "categories")
    for ext_id, name in sorted(categories.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 0):
        cat_el = SubElement(cats_el, "category", attrib={"id": str(ext_id)})
        cat_el.text = name

    # Offers (products)
    offers_el = SubElement(shop, "offers")
    for p in products:
        offer = SubElement(offers_el, "offer", attrib={
            "id": str(p["id"]),
            "available": "true" if p.get("available") else "false",
        })
        price_el = SubElement(offer, "price")
        price_el.text = str(int(round(p["export_price"])))
        SubElement(offer, "currencyId").text = "UAH"
        SubElement(offer, "categoryId").text = str(p["external_category_id"])
        SubElement(offer, "name").text = (p["name"] or "")[:110]
        if p.get("brand_name"):
            SubElement(offer, "vendor").text = p["brand_name"]
        # Real image urls from ``product_images`` (main image first, admin
        # suppressed rows already filtered out by the loader).  Prom allows at
        # most MAX_PICTURES_PER_OFFER tags; additional catalogue images stay in
        # the DB only.  A product with no usable image gets NO <picture>.
        for picture in _offer_picture_urls(p.get("image_urls") or (), image_base):
            SubElement(offer, "picture").text = picture
        SubElement(offer, "quantity_in_stock").text = str(p.get("export_qty") or 0)
        SubElement(offer, "description").text = (
            f"{p['name'] or ''} - Купити в Gadgeto | Ціна "
            f"{int(round(p['export_price']))} грн"
        )

    return '<?xml version="1.0" encoding="UTF-8"?>\n'.encode("utf-8") + tostring(yml, encoding="unicode").encode("utf-8")


__all__ = [
    "FEED_DIR",
    "FEED_FILENAME",
    "FEED_PATH",
    "FEED_URL_PATH",
    "MAX_PICTURES_PER_OFFER",
    "generate_feed",
    "resolve_prom_image_base",
    "fetch_exportable_products",
    "load_exportable_images",
    "_offer_picture_urls",
    "IMAGE_ORDER_SQL",
]
