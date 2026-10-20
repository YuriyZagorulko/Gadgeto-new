"""Google Merchant exporter - reads the current Gadgeto catalogue only.

Source of truth
---------------
Every field comes from the live Gadgeto-new catalogue.  There is no dependency
on any other site, feed or identifier store, and nothing is imported to make
Google work.

Product selection (availability aligned with Prom / Rozetka)
------------------------------------------------------------
An item is eligible when ALL of these hold:

* ``products.is_active``            - admin did not deactivate it
* ``products.is_visible``           - visible on the storefront
* ``products.status = 'PUBLISHED'`` - it is a real published product
* ``products.price > 0``            - a zero price is a Google disapproval
* ``products.stock_status = 'in_stock'`` - same availability signal as the
  Prom feed and ``rozetka.payload.final_stock_quantity`` (DC-Link may keep
  ``stock_qty = 0`` while still ``in_stock``; that product remains eligible)
* it has at least one usable image  - ``is_suppressed = FALSE``, non-blank URL

Products failing any gate are EXCLUDED FROM THE FEED — not exported as
``out of stock``.  Unpublished or unavailable products must not appear in
the Merchant Center feed at all.

Unlike Prom.ua a category mapping is NOT a gate.  ``google_product_category``
is an optional Google field; requiring a mapping would produce an empty feed
until all 474 categories were mapped by hand.

No N+1
------
Five batched statements serve the whole catalogue: products, brands, images,
category paths and Google category mappings.  Nothing queries per product.
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlparse

from app.channels.prom.export_selection import IN_STOCK_STATUS
from app.channels.google.model import build_item
from app.channels.google.text import clean_xml_text
from app.channels.image_eligibility import usable_image_urls
from app.channels.google.validation import (
    has_blocking_issue,
    summarize,
    validate_item,
)
from app.core.config import settings

logger = logging.getLogger("channels.google.export")

#: Storefront product URL shape.  The default locale ``uk`` is served WITHOUT a
#: path prefix (frontend ``i18n/routing.ts`` uses
#: ``localePrefix: 'as-needed'``), so ``/product/<slug>`` is canonical.
PRODUCT_PATH_TEMPLATE = "/product/{slug}"


#: Hostnames / suffixes that can never resolve on the public internet.
#: Mirrors the storefront's own policy in ``frontend/src/lib/site.ts`` so the
#: feed and the canonical URLs agree on what counts as public.
_LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"})
_LOCAL_SUFFIXES = (
    ".localhost", ".local", ".internal", ".intranet", ".private",
    ".home", ".corp", ".lan",
)


def absolute_image_url(url: str, site_url: str = "") -> str:
    """Absolute URL for one stored ``product_images.url``, or ``""`` to skip it.

    Mirrors ``app.channels.prom.feed._absolute_image_url``: stored urls are
    usually already absolute (supplier CDN hosts) and pass through untouched.
    A root-relative value (``/media/uploads/x.jpg``) is completed with the
    public site origin — a marketplace CAN fetch it once completed, so the
    product must be kept, not discarded.

    Anything that is neither an absolute http(s) url nor a rooted path
    (protocol-relative ``//host/x``, ``data:``, bare filenames, junk) returns
    ``""``: an unusable ``<g:image_link>`` is worse than resolving the rest.
    Callers drop the ``""`` entries; only a product with zero usable images
    left is excluded (``GOOGLE_MISSING_IMAGE``).
    """
    value = (url or "").strip()
    if not value:
        return ""
    if value.startswith(("http://", "https://")):
        return value
    # Protocol-relative (//host/x), bare filenames, data: and junk are NOT
    # rooted paths — dropped, exactly like Prom's _absolute_image_url.
    if not value.startswith("/") or value.startswith("//"):
        return ""
    site = (site_url or "").strip().rstrip("/")
    if not site:
        return ""
    return site + value


def is_local_origin(url: str) -> bool:
    """True when ``url`` can only resolve on the machine running the app.

    A docker service name (``http://backend:8000``) is caught by the
    "single-label host" rule, exactly as the storefront does.
    """
    raw = (url or "").strip()
    if not raw:
        return True
    candidate = raw if "://" in raw else "http://" + raw
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return True
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    if host in _LOCAL_HOSTNAMES:
        return True
    if host.endswith(_LOCAL_SUFFIXES):
        return True
    return "." not in host


def public_site_url(public_base_url: str = "") -> str:
    """Public origin used to build ``<link>`` and to complete relative urls.

    Order of preference mirrors ``app.tasks.state.export_public_base_url()``:
    explicit override, then ``CATALOG_SYNC_PUBLIC_BASE_URL``, then
    ``FRONTEND_URL``.  In production the storefront refuses to build without a
    real ``NEXT_PUBLIC_SITE_URL``, so no localhost origin can reach a
    production feed.
    """
    for candidate in (public_base_url, settings.CATALOG_SYNC_PUBLIC_BASE_URL,
                      settings.FRONTEND_URL):
        value = (candidate or "").strip().rstrip("/")
        if value.startswith(("http://", "https://")):
            return value
    return ""


def product_url(site_url: str, slug: Optional[str]) -> str:
    slug = clean_xml_text(slug)
    if not slug or not site_url:
        return ""
    return site_url + PRODUCT_PATH_TEMPLATE.format(slug=slug)


# -- batched queries --------------------------------------------------------

#: The selection gate.  ``DISTINCT ON (p.id)`` is NOT used: a product may sit
#: in several internal categories and the primary one is picked separately
#: (see ``_load_primary_categories``) so the tie-break stays explicit.
_ELIGIBLE_SQL = f"""
    SELECT p.id, p.sku, p.name, p.slug, p.description, p.short_description,
           p.price, p.currency, p.stock_status, p.status, p.barcode, p.brand_id
      FROM products p
     WHERE p.is_active = TRUE
       AND p.is_visible = TRUE
       AND p.status = 'PUBLISHED'
       AND p.price > 0
       AND p.stock_status = '{IN_STOCK_STATUS}'
       AND EXISTS (
             SELECT 1 FROM product_images pi
              WHERE pi.product_id = p.id
                AND pi.is_suppressed = FALSE
                AND pi.url IS NOT NULL
                AND btrim(pi.url) <> ''
           )
     ORDER BY p.id
"""

#: Brand: products without one stay in the feed (Google accepts them as generic
#: listings); a placeholder brand would be a fabrication.
_BRANDS_SQL = "SELECT id, name FROM brands"

#: ``category_closure`` exists in the schema but is EMPTY in this database
#: (documented in ``app.services.category_counts``), so the canonical category
#: path is built with a recursive CTE over ``categories.parent_id`` instead.
#: The explicit ``::text`` casts are required: without them PostgreSQL rejects
#: the recursive term because the array types differ between iterations.
_CATEGORY_PATH_SQL = """
    WITH RECURSIVE cat AS (
        SELECT id, ARRAY[name::text] AS path
          FROM categories
         WHERE parent_id IS NULL
        UNION ALL
        SELECT c.id, cat.path || c.name::text
          FROM categories c
          JOIN cat ON c.parent_id = cat.id
    )
    SELECT id, path FROM cat
"""

#: Accepted internal-category -> Google Product Category mappings.  Reuses the
#: project's EXISTING channel mapping tables (no second mapping system).
_GOOGLE_CATEGORY_MAPPINGS_SQL = """
    SELECT ccm.internal_category_id, cec.external_id, cec.name, cec.path
      FROM channel_category_mappings ccm
      JOIN channel_external_categories cec
        ON cec.channel_id = ccm.channel_id
       AND cec.external_id = ccm.external_category_id
     WHERE ccm.channel_id = %s
       AND ccm.status = 'accepted'
"""

#: Same ordering convention as the storefront and the Prom feed:
#: main image first, then the rest, suppressed excluded.
_IMAGES_SQL = """
    SELECT product_id, url
      FROM product_images
     WHERE product_id = ANY(%s)
       AND is_suppressed = FALSE
       AND url IS NOT NULL
       AND btrim(url) <> ''
     ORDER BY is_primary DESC, sort_order, id
"""


def _load_images(cur, product_ids) -> dict:
    """Non-suppressed image urls per product, main image first.  ONE query."""
    if not product_ids:
        return {}
    cur.execute(_IMAGES_SQL, (list(product_ids),))
    images = {}
    for row in cur.fetchall():
        images.setdefault(row["product_id"], []).append(row["url"].strip())
    return images


def _load_category_paths(cur) -> dict:
    """``{category_id: "Root > Child > Grandchild"}`` from one recursive CTE."""
    cur.execute(_CATEGORY_PATH_SQL)
    out = {}
    for row in cur.fetchall():
        path = row["path"]
        out[row["id"]] = " > ".join(path) if isinstance(path, list) else ""
    return out


def _load_primary_categories(cur, product_ids) -> dict:
    """One deterministic internal category per product (active preferred)."""
    if not product_ids:
        return {}
    cur.execute(
        "SELECT pc.product_id, c.id AS category_id, c.is_active"
        "  FROM product_categories pc"
        "  JOIN categories c ON c.id = pc.category_id"
        " WHERE pc.product_id = ANY(%s)"
        " ORDER BY pc.product_id, c.is_active DESC, c.id",
        (list(product_ids),),
    )
    out = {}
    for row in cur.fetchall():
        out.setdefault(row["product_id"], row["category_id"])
    return out


def _load_google_categories(cur, channel_id) -> dict:
    """``{internal_category_id: google product category}`` for accepted mappings.

    Google's ``google_product_category`` accepts the numeric taxonomy id or the
    full text path; the path is emitted because it survives taxonomy id
    renumbering and is what the admin UI displays.
    """
    if not channel_id:
        return {}
    cur.execute(_GOOGLE_CATEGORY_MAPPINGS_SQL, (channel_id,))
    out = {}
    for row in cur.fetchall():
        value = (row.get("path") or "").strip() or (row.get("name") or "").strip()
        if value:
            out[row["internal_category_id"]] = value
    return out


def export_items(cur, channel_id: int, site_url: str = "") -> dict:
    """Build every eligible Google item.  Returns items + diagnostics.

    The diagnostics block is the feed's operational report: it is what the
    admin UI shows after a run and what the Celery task writes into
    ``sync_runs.progress_json``.

    :returns: ``{"items": [...], "stats": {...}, "issues": [...]}`` where stats
        carries catalog_total, eligible, exported, skipped, validation_errors,
        warnings and issues_by_code.
    """
    site = public_site_url(site_url)
    if not site:
        raise ValueError(
            "Google feed needs a public site URL: set CATALOG_SYNC_PUBLIC_BASE_URL "
            "or FRONTEND_URL to the public origin (never localhost in production)."
        )

    # -- catalogue total (diagnostics) --------------------------------------
    cur.execute("SELECT count(*) AS n FROM products")
    catalog_total = int(cur.fetchone()["n"])

    # -- the batched reads ---------------------------------------------------
    cur.execute(_ELIGIBLE_SQL)
    products = [dict(r) for r in cur.fetchall()]
    product_ids = [p["id"] for p in products]

    cur.execute(_BRANDS_SQL)
    brands = {r["id"]: r["name"] for r in cur.fetchall()}

    images = _load_images(cur, product_ids)
    category_paths = _load_category_paths(cur)
    primary_categories = _load_primary_categories(cur, product_ids)
    google_categories = _load_google_categories(cur, channel_id)

    items = []
    issues = []
    validation_errors = 0
    warnings = 0

    for row in products:
        pid = row["id"]
        # Shared availability rule (app.channels.image_eligibility): a local
        # /media/... image qualifies only when its file exists under the
        # media root; supplier http(s) urls qualify syntactically (no HTTP
        # during export).  Suppressed/blank/missing-file rows never qualify.
        # Root-relative survivors are then completed against the public
        # origin (Prom parity) BEFORE validating.
        usable_images = [
            resolved
            for resolved in (
                absolute_image_url(raw, site)
                for raw in usable_image_urls(
                    [{"url": u} for u in (images.get(pid) or [])]
                )
            )
            if resolved
        ]
        if not usable_images:
            # Explicit exclusion, not a silent skip: counted in
            # validation_errors + issues_by_code so skipped products are never
            # misreported as successfully exported.
            issue = {
                "code": "GOOGLE_MISSING_IMAGE",
                "severity": "error",
                "message": "Немає доступного зображення",
                "details": {},
                "product_id": pid,
            }
            validation_errors += 1
            issues.append(issue)
            continue

        link = product_url(site, row.get("slug"))
        primary_category = primary_categories.get(pid)
        category_path = (
            category_paths.get(primary_category) if primary_category else ""
        )

        item = build_item(
            product_id=pid,
            name=row.get("name"),
            description=row.get("description"),
            short_description=row.get("short_description"),
            link=link,
            image_url=usable_images[0],
            additional_image_urls=usable_images[1:],
            # RAW storefront price.  Google requires the feed price to equal
            # the landing-page price, so no commission/markup is applied.
            price_kopecks=row.get("price"),
            stock_status=row.get("stock_status"),
            brand=brands.get(row.get("brand_id")),
            category_path=category_path,
            google_product_category=(
                google_categories.get(primary_category) if primary_category else None
            ),
            # Only a checksum-valid barcode becomes a g:gtin.
            gtin=row.get("barcode"),
            # No MPN column exists in this catalogue, so none is invented.
            mpn=None,
        )

        item_issues = validate_item(item)
        blocking = has_blocking_issue(item_issues)
        for issue in item_issues:
            if issue["severity"] == "error":
                validation_errors += 1
            else:
                warnings += 1
            issues.append(dict(issue, product_id=pid))

        if blocking:
            continue
        items.append(item)

    skipped = len(products) - len(items)
    skipped_product_ids = sorted({i.get("product_id") for i in issues if i.get("severity") == "error"})
    stats = {
        "catalog_total": catalog_total,
        "eligible": len(products),
        "exported": len(items),
        "skipped": skipped,
        "validation_errors": validation_errors,
        "warnings": warnings,
        "issues_by_code": summarize(issues),
        # Unique skipped products (issues_by_code counts issues, so a product
        # with 2 blockers contributes 2 there but 1 here).
        "skipped_product_ids": skipped_product_ids[:5000],
        "in_stock": sum(1 for it in items if it.get("availability") == "in stock"),
        "with_brand": sum(1 for it in items if it.get("brand")),
        "with_google_category": sum(
            1 for it in items if it.get("google_product_category")
        ),
        "with_gtin": sum(1 for it in items if it.get("gtin")),
        "with_identifier_exists": sum(
            1 for it in items if it.get("identifier_exists")
        ),
    }
    logger.info(
        "Google export: eligible=%s exported=%s skipped=%s errors=%s warnings=%s",
        stats["eligible"], stats["exported"], stats["skipped"],
        validation_errors, warnings,
    )
    return {"items": items, "stats": stats, "issues": issues}


__all__ = [
    "PRODUCT_PATH_TEMPLATE",
    "absolute_image_url",
    "export_items",
    "is_local_origin",
    "product_url",
    "public_site_url",
]
