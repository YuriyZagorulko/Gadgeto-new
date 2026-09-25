"""Public homepage aggregate API.

The storefront performs one SSR request to this endpoint.  Homepage merchandising
is intentionally kept simple: admin-managed slides/recommended products plus
algorithmic new arrivals, discounts, and active brands.
"""

from fastapi import APIRouter, Depends

from app.core.db_connect import get_cursor_dep

router = APIRouter()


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

    cur.execute("""
        SELECT product_id
        FROM homepage_recommended_products
        ORDER BY sort_order, id
        LIMIT 12
    """)
    recommended_ids = [r["product_id"] for r in cur.fetchall()]

    recommended = []
    if recommended_ids:
        cur.execute("""
            SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
                   p.stock_status, p.stock_qty, p.created_at,
                   (SELECT url FROM product_images
                    WHERE product_id = p.id AND is_suppressed = FALSE
                    ORDER BY sort_order, id LIMIT 1) AS image,
                   COALESCE(b.name, '') AS brand
            FROM products p
            LEFT JOIN brands b ON b.id = p.brand_id
            WHERE p.id = ANY(%s)
              AND p.is_active = true
              AND p.is_visible = true
        """, (recommended_ids,))
        rows = {r["id"]: dict(r) for r in cur.fetchall()}
        recommended = [rows[pid] for pid in recommended_ids if pid in rows]

    cur.execute("""
        SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
               p.stock_status, p.stock_qty, p.created_at,
               (SELECT url FROM product_images
                WHERE product_id = p.id AND is_suppressed = FALSE
                ORDER BY sort_order, id LIMIT 1) AS image,
               COALESCE(b.name, '') AS brand
        FROM products p
        LEFT JOIN brands b ON b.id = p.brand_id
        WHERE p.is_active = true
          AND p.is_visible = true
          AND p.stock_status = 'in_stock'
        ORDER BY p.created_at DESC
        LIMIT 12
    """)
    new_arrivals = [dict(r) for r in cur.fetchall()]

    # Existing pricing fields are the only source of truth for this section.
    # Do not filter by stock: inventory/import data is not used as a merchandising
    # criterion, and the ProductCard handles the actual stock status.
    cur.execute("""
        SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price,
               p.stock_status, p.stock_qty, p.created_at,
               (SELECT url FROM product_images
                WHERE product_id = p.id AND is_suppressed = FALSE
                ORDER BY sort_order, id LIMIT 1) AS image,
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
        ORDER BY discount_percent DESC, p.created_at DESC
        LIMIT 12
    """)
    special_offers = [dict(r) for r in cur.fetchall()]

    # One grouped query, so adding the brand rail does not introduce N+1 work.
    cur.execute("""
        SELECT b.id, b.name, b.slug, COALESCE(NULLIF(b.logo, ''), '') AS logo,
               COUNT(p.id) AS product_count
        FROM brands b
        JOIN products p
          ON p.brand_id = b.id
         AND p.is_active = true
         AND p.is_visible = true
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
