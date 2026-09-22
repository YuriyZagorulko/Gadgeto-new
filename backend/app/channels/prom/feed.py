"""Prom.ua YML feed generator.

Generates a Yandex Market / Prom.ua flavoured XML feed with all products
that are active, available, have a mapped category, and a positive price.
Dynamic commission from PromPricingResolver is applied.
"""

import logging
import os as std_os
from datetime import datetime
from xml.etree.ElementTree import Element, SubElement, tostring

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

CHANNEL_ID = 2  # Prom.ua channel

# Default feed image URL prefix when CATALOG_SYNC_PUBLIC_BASE_URL is set
_DEFAULT_IMAGE_BASE = settings.CATALOG_SYNC_PUBLIC_BASE_URL or ""


def generate_feed(
    channel_id: int = CHANNEL_ID,
    public_base_url: str = "",
    output_path: str = "",
) -> dict:
    """Build the YML feed and write it to ``output_path`` (or FEED_PATH).

    Returns a summary dict with product_count, categories_count and path.
    """
    if not output_path:
        output_path = FEED_PATH
        std_os.makedirs(FEED_DIR, exist_ok=True)

    image_base = public_base_url or _DEFAULT_IMAGE_BASE

    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        resolver = ChannelMappingResolver(channel_id=channel_id, channel_code="prom")
        categories, products = _fetch_feed_data(cur, channel_id, resolver)
        xml_bytes = _build_xml(categories, products, image_base)
        with open(output_path, "wb") as f:
            f.write(xml_bytes)
        logger.info("Feed written to %s (%d products, %d categories)",
                    output_path, len(products), len(categories))
        return {
            "product_count": len(products),
            "categories_count": len(categories),
            "path": output_path,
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
           WHERE ccm.channel_id = %s AND ccm.status = 'accepted'""",
        (channel_id,),
    )
    categories = {row["external_id"]: row["name"] for row in cur.fetchall()}

    return categories, fetch_exportable_products(cur, channel_id)


def fetch_exportable_products(cur, channel_id: int) -> list[dict]:
    """Single source of truth for Prom.ua export gates, stock and pricing.

    Shared by the YML feed builder (``_build_xml`` via ``_fetch_feed_data``)
    and the bulk price/stock API push (``app.channels.prom.sync``) so the two
    automation paths can never drift apart: identical export gates, identical
    canonical stock rule, identical commission-aware pricing.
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
    cur.execute(
        """SELECT DISTINCT ON (p.id)
                  p.id, p.sku, p.name, p.price, p.stock_qty, p.stock_status,
                  p.status AS product_status,
                  p.brand_id, b.name AS brand_name,
                  ccm.external_category_id, cec.name AS category_name
           FROM products p
           JOIN product_categories pc ON pc.product_id = p.id
           JOIN channel_category_mappings ccm
             ON ccm.internal_category_id = pc.category_id
            AND ccm.channel_id = %s
            AND ccm.status = 'accepted'
           JOIN channel_external_categories cec
             ON cec.channel_id = ccm.channel_id
            AND cec.external_id = ccm.external_category_id
           LEFT JOIN brands b ON b.id = p.brand_id
           WHERE p.is_active = TRUE
             AND p.is_visible = TRUE
             AND p.price > 0
           ORDER BY p.id""",
        (channel_id,),
    )
    products = [dict(r) for r in cur.fetchall()]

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


def _build_xml(
    categories: dict[str, str],
    products: list[dict],
    image_base: str,
) -> bytes:
    """Build the Yandex Market YML XML."""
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
        if image_base:
            SubElement(offer, "picture").text = f"{image_base}/media/products/{p['id']}.jpg"
        SubElement(offer, "quantity_in_stock").text = str(p.get("export_qty") or 0)
        SubElement(offer, "description").text = (
            f"{p['name'] or ''} - Купити в Gadgeto | Ціна "
            f"{int(round(p['export_price']))} грн"
        )

    return '<?xml version="1.0" encoding="UTF-8"?>\n'.encode("utf-8") + tostring(yml, encoding="unicode").encode("utf-8")
__all__ = ["generate_feed", "FEED_PATH", "FEED_DIR"]
