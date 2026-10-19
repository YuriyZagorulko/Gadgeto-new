"""Public homepage aggregate API.

The storefront performs one SSR request to this endpoint.  Homepage merchandising
is intentionally kept simple: admin-managed slides/recommended products plus
algorithmic new arrivals, discounts, and active brands.

Homepage availability invariant
------------------------------
Every product returned by this endpoint, in EVERY product block, must be
currently available for purchase.  The predicate is the project's canonical
storefront availability rule ``IN_STOCK_SQL``
(``app.api.v1.catalog_new``) — ``products.stock_status = 'in_stock'`` — i.e.
exactly the condition under which
``app.channels.rozetka.payload.final_stock_quantity`` returns > 0
(PUBLISHED *and* ``stock_status = 'in_stock'``).

``stock_qty`` is deliberately NOT used: the supplier feeds supply no exact
counts, so ``stock_qty`` is 0 for a large part of an available catalogue and
would hide products that can really be bought.  ``stock_status`` is the single
source of truth, and reusing the existing constant keeps the homepage, the
catalog listing, storefront search and the marketplace feeds from drifting
apart.  Nothing here re-derives or re-implements stock calculation.

Availability is applied in SQL, inside the same statement that orders and
limits each block, so the LIMIT counts AVAILABLE products: an unavailable
product never occupies a slot, and the block keeps filling until it reaches
the limit.  It is never a Python/frontend filter applied to an already
truncated candidate list.

Homepage image invariant
------------------------
Every product returned by this endpoint carries a REAL product image.  A
product is eligible only when it has at least one non-suppressed
``product_images`` row with a non-blank ``url`` — the same rule the catalog
product API already uses.  The predicate is applied in SQL, in the same query
that orders and limits the block, so the LIMIT counts ELIGIBLE products:
eligibility is never evaluated after a candidate list has been truncated.
The eligibility predicate is ``publicly_visible_image_sql``
(``app.api.v1.catalog_new``): for suppliers whose imports run with
``image_storage_mode = local`` only local ``/media/...`` rows count — a
legacy supplier-CDN row must not occupy a merchandising slot.

Both invariants (availability and image) are scoped to homepage merchandising
only.  An unavailable or image-less product remains active, visible,
searchable and present in the catalog; it is simply not merchandised on the
homepage.  Such products are not made inactive, deleted, or noindexed here.
"""

from fastapi import APIRouter, Depends

from app.api.v1.catalog_new import IN_STOCK_SQL, publicly_visible_image_sql
from app.core.db_connect import get_cursor_dep

router = APIRouter()


def _homepage_rows_with_image(rows):
    """Drop rows whose selected primary image URL is blank (defence in depth)."""
    out = []
    for row in rows:
        item = dict(row)
        if (item.get("image") or "").strip():
            out.append(item)
    return out


@router.get("/home")
def get_homepage(cur=Depends(get_cursor_dep)):
    """Return all datasets needed by the storefront homepage."""

    cur.execute("""
        SELECT id, image, title, subtitle, button_text, url, sort_order
        FROM homepage_slides
        WHERE is_active = true
        ORDER BY sort_order, id
    """)
    slides = [dict(r) for r in cur.fetchall()]

    # The admin order is preserved, but availability and image eligibility are
    # decided HERE, before the LIMIT: an ineligible pick must not consume one of
    # the 12 slots, and the block must keep pulling the next admin pick until
    # it is full.
    cur.execute(f"""
        SELECT hrp.product_id
        FROM homepage_recommended_products hrp
        JOIN products p ON p.id = hrp.product_id
        WHERE p.is_active = true
          AND p.is_visible = true
          AND {IN_STOCK_SQL}
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id
                  AND i.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("i", "p.supplier_id")}
          )
        ORDER BY hrp.sort_order, hrp.id
        LIMIT 12
    """)
    recommended_ids = [r["product_id"] for r in cur.fetchall()]

    recommended = []
    if recommended_ids:
        cur.execute(f"""
            SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
                   p.stock_status, p.stock_qty, p.created_at,
                   (SELECT pi.url FROM product_images pi
                    WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                      AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                    ORDER BY pi.sort_order, pi.id LIMIT 1) AS image,
                   COALESCE(b.name, '') AS brand
            FROM products p
            LEFT JOIN brands b ON b.id = p.brand_id
            WHERE p.id = ANY(%s)
              AND p.is_active = true
              AND p.is_visible = true
              AND {IN_STOCK_SQL}
              AND EXISTS (
                    SELECT 1 FROM product_images i
                    WHERE i.product_id = p.id
                      AND i.is_suppressed = FALSE
                      AND {publicly_visible_image_sql("i", "p.supplier_id")}
              )
        """, (recommended_ids,))
        rows = {r["id"]: dict(r) for r in cur.fetchall()}
        recommended = _homepage_rows_with_image(
            [rows[pid] for pid in recommended_ids if pid in rows]
        )

    cur.execute(f"""
        SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
               p.stock_status, p.stock_qty, p.created_at,
               (SELECT pi.url FROM product_images pi
                WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                ORDER BY pi.sort_order, pi.id LIMIT 1) AS image,
               COALESCE(b.name, '') AS brand
        FROM products p
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE p.is_active = true
          AND p.is_visible = true
          AND {IN_STOCK_SQL}
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id
                  AND i.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("i", "p.supplier_id")}
          )
        ORDER BY p.created_at DESC
        LIMIT 12
    """)
    new_arrivals = _homepage_rows_with_image(cur.fetchall())

    # Discount eligibility (existing pricing fields) AND availability. A
    # discontinued product is never advertised as a deal, so the canonical
    # predicate is part of the WHERE and therefore precedes the ORDER BY /
    # LIMIT: the 12 slots are filled with discounted products that can
    # actually be bought.
    cur.execute(f"""
        SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
               p.stock_status, p.stock_qty, p.created_at,
               (SELECT pi.url FROM product_images pi
                WHERE pi.product_id = p.id AND pi.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("pi", "p.supplier_id")}
                ORDER BY pi.sort_order, pi.id LIMIT 1) AS image,
               COALESCE(b.name, '') AS brand,
               ROUND(
                   100.0 * (p.old_price - p.price) / p.old_price
               )::int AS discount_percent
        FROM products p
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE p.is_active = true
          AND p.is_visible = true
          AND p.price > 0
          AND p.old_price > p.price
          AND {IN_STOCK_SQL}
          AND EXISTS (
                SELECT 1 FROM product_images i
                WHERE i.product_id = p.id
                  AND i.is_suppressed = FALSE
                  AND {publicly_visible_image_sql("i", "p.supplier_id")}
          )
        ORDER BY discount_percent DESC, p.created_at DESC
        LIMIT 12
    """)
    special_offers = _homepage_rows_with_image(cur.fetchall())

    # One grouped query, so adding the brand rail does not introduce N+1 work.
    # The joined products are subject to the same availability + image rules as
    # the product blocks: the rail must not promote a brand whose inventory is
    # entirely unavailable, and ``product_count`` must describe products a
    # shopper can actually buy.
    cur.execute(f"""
        SELECT b.id, b.name, b.slug, COALESCE(NULLIF(b.logo, ''), '') AS logo,
               COUNT(p.id) AS product_count
        FROM brands b
        JOIN products p
          ON p.brand_id = b.id
         AND p.is_active = true
         AND p.is_visible = true
         AND {IN_STOCK_SQL}
         AND EXISTS (
               SELECT 1 FROM product_images i
               WHERE i.product_id = p.id
                 AND i.is_suppressed = FALSE
                 AND {publicly_visible_image_sql("i", "p.supplier_id")}
         )
        WHERE b.is_active = true
        GROUP BY b.id, b.name, b.slug, b.logo
        HAVING COUNT(p.id) > 0
        ORDER BY product_count DESC, b.name ASC
        LIMIT 12
    """)
    popular_brands = [dict(r) for r in cur.fetchall()]

    return {
        "slides": slides,
        "recommended": recommended,
        "new_arrivals": new_arrivals,
        "special_offers": special_offers,
        "popular_brands": popular_brands,
    }
