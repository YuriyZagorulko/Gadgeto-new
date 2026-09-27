"""Admin products API."""
import json, re, logging
import psycopg2
import psycopg2.extras
from fastapi import APIRouter, HTTPException, Query, Depends
from pydantic import BaseModel
from typing import Optional, List

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor, connect
from app.services.product_slug import (
    SlugChangeError,
    change_product_slug,
    generate_product_slug,
    unique_product_slug,
)


logger = logging.getLogger(__name__)
router = APIRouter()

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    slug: Optional[str] = None
    sku: Optional[str] = None
    price: Optional[int] = None
    old_price: Optional[int] = None
    stock_qty: Optional[int] = None
    stock_status: Optional[str] = None
    status: Optional[str] = None
    description: Optional[str] = None
    short_description: Optional[str] = None
    brand_id: Optional[int] = None
    category_ids: Optional[List[int]] = None
    seo_title: Optional[str] = None
    seo_description: Optional[str] = None
    focus_keyphrase: Optional[str] = None


class ProductCreate(ProductUpdate):
    name: str
    sku: Optional[str] = None


# Must match the DB enum productstatus: {DRAFT, PUBLISHED, HIDDEN, ARCHIVED}
PRODUCT_STATUSES = ("DRAFT", "PUBLISHED", "HIDDEN", "ARCHIVED")
STOCK_STATUSES = ("in_stock", "out_of_stock", "pre_order")

# Whitelisted sort keys -> SQL expressions (identifiers only, never user input).
# Used by the admin products table for server-side sorting.
SORT_COLUMNS = {
    "name": "p.name",
    "sku": "NULLIF(p.sku, '')",
    "category": "(SELECT MIN(c.name) FROM product_categories pc JOIN categories c ON c.id = pc.category_id WHERE pc.product_id = p.id)",
    "brand": "b.name",
    "price": "p.price",
    "stock": "p.stock_qty",
    "status": "p.status",
    "updated": "p.updated_at",
}

@router.get("/products")
def list_products(page: int = Query(1,ge=1), per_page: int = Query(20,ge=1,le=100),
    search: Optional[str] = None, category_id: Optional[int] = None,
    brand_id: Optional[int] = None, supplier_id: Optional[int] = Query(None, ge=1),
    status: Optional[str] = None, stock: Optional[str] = None,
    no_image: bool = False, no_price: bool = False,
    sort: Optional[str] = Query(None, pattern="^(" + "|".join(SORT_COLUMNS) + ")$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        conds, params = ["1=1"], []
        if search:
            conds.append("(p.name ILIKE %s OR p.sku ILIKE %s)")
            params.extend([f"%{search}%", f"%{search}%"])
        if category_id:
            conds.append("EXISTS (SELECT 1 FROM product_categories pc WHERE pc.product_id=p.id AND pc.category_id=%s)")
            params.append(category_id)
        if brand_id:
            conds.append("p.brand_id=%s"); params.append(brand_id)
        if supplier_id is not None:
            conds.append("p.supplier_id=%s"); params.append(supplier_id)
        if status:
            conds.append("p.status=%s"); params.append(status)
        if stock == "in_stock": conds.append("p.stock_status='in_stock'")
        elif stock == "out_of_stock": conds.append("p.stock_status='out_of_stock'")
        if no_image:
            conds.append("NOT EXISTS (SELECT 1 FROM product_images pi WHERE pi.product_id=p.id)")
        if no_price:
            conds.append("(p.price IS NULL OR p.price = 0)")
        where = " AND ".join(conds)
        offset = (page - 1) * per_page
        # Server-side sorting on the full dataset (DB-level ORDER BY + LIMIT/OFFSET).
        # p.id is always appended as a stable tiebreaker so OFFSET pagination
        # never skips or repeats rows with equal sort values.
        if sort:
            direction = "ASC" if order == "asc" else "DESC"
            order_by = f"{SORT_COLUMNS[sort]} {direction} NULLS LAST, p.id {direction}"
        else:
            order_by = "p.updated_at DESC, p.id DESC"
        cur.execute(f"SELECT count(*) FROM products p WHERE {where}", params)
        total = cur.fetchone()["count"]
        cur.execute(f"""
            SELECT p.id, p.sku, p.name, p.slug, p.price, p.old_price, p.stock_status,
                   p.stock_qty, p.status, p.is_active, p.updated_at,
                   b.name as brand_name,
                   (SELECT url FROM product_images WHERE product_id=p.id AND is_primary=true AND is_suppressed=FALSE LIMIT 1) as image,
                   (SELECT string_agg(c.name, ', ') FROM product_categories pc JOIN categories c ON c.id=pc.category_id WHERE pc.product_id=p.id) as categories
            FROM products p LEFT JOIN brands b ON b.id=p.brand_id
            WHERE {where} ORDER BY {order_by} LIMIT %s OFFSET %s
        """, params + [per_page, offset])
        items = cur.fetchall()
        return {"items": items, "total": total, "page": page, "per_page": per_page,
                "total_pages": max(1, (total + per_page - 1) // per_page)}
    finally:
        conn.close()

@router.get("/products/{pid}")
def get_product(pid: int, user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute("SELECT p.*, b.name as brand_name FROM products p LEFT JOIN brands b ON b.id=p.brand_id WHERE p.id=%s", (pid,))
        p = cur.fetchone()
        if not p:
            raise HTTPException(status_code=404)
        cur.execute("SELECT c.id, c.name, c.slug FROM product_categories pc JOIN categories c ON c.id=pc.category_id WHERE pc.product_id=%s", (pid,))
        cats = cur.fetchall()
        cur.execute("""
            SELECT a.id, a.name, a.slug, av.value as attr_val, av.id as val_id
            FROM product_attributes pa JOIN attributes a ON a.id=pa.attribute_id
            LEFT JOIN attribute_values av ON av.id=pa.attribute_value_id
            WHERE pa.product_id=%s ORDER BY a.name
        """, (pid,))
        attrs = cur.fetchall()
        cur.execute("SELECT id, url, sort_order, is_primary FROM product_images WHERE product_id=%s AND is_suppressed=FALSE ORDER BY sort_order", (pid,))
        imgs = cur.fetchall()
        return {"product": p, "categories": cats, "attributes": attrs, "images": imgs}
    finally:
        conn.close()

@router.put("/products/{pid}")
def update_product(pid: int, data: ProductUpdate, user: dict = Depends(require_admin)):
    if data.status is not None and data.status not in PRODUCT_STATUSES:
        raise HTTPException(status_code=400, detail="Невірний статус товару")
    if data.stock_status is not None and data.stock_status not in STOCK_STATUSES:
        raise HTTPException(status_code=400, detail="Невірний статус залишку")
    # `slug` is removed from the generic field loop below and handled explicitly:
    # it needs normalisation, a uniqueness check and a 301 alias for the old URL,
    # which the plain "set the column" path cannot provide.
    raw_slug = data.slug
    sets, params = [], []
    for f in ["name","sku","price","old_price","stock_qty","stock_status",
              "status","description","short_description","brand_id",
              "seo_title","seo_description","focus_keyphrase",
              "barcode","low_stock_threshold","manage_stock","allow_backorders",
              "purchase_cost","warehouse","supplier_sku"]:
        v = getattr(data, f, None)
        if v is not None: sets.append(f"{f}=%s"); params.append(v)
    # Nullable text/datetime fields: empty string means "clear the value"
    for f in ["sale_start_at", "sale_end_at", "canonical_url", "og_title", "og_description", "og_image_url"]:
        v = getattr(data, f, None)
        if v is not None:
            sets.append(f"{f}=%s")
            params.append(v if v != "" else None)

    # One transaction for the slug move + its alias + the field writes, so a
    # failure anywhere leaves the product exactly as it was.
    conn = connect()
    conn.autocommit = False
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        old_slug = None
        if raw_slug is not None:
            try:
                _, old_slug = change_product_slug(cur, pid, raw_slug)
            except SlugChangeError as exc:
                conn.rollback()
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if sets:
            params.append(pid)
            cur.execute(f"UPDATE products SET {','.join(sets)}, updated_at=NOW() WHERE id=%s", params)
        if data.category_ids is not None:
            cur.execute("DELETE FROM product_categories WHERE product_id=%s", (pid,))
            for cid in data.category_ids:
                cur.execute("INSERT INTO product_categories (product_id,category_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (pid, cid))
        conn.commit()
    except psycopg2.errors.UniqueViolation as exc:
        # The ix_products_slug UNIQUE index is the real guarantee; the
        # pre-check in change_product_slug only produces a friendlier message.
        conn.rollback()
        raise HTTPException(
            status_code=400,
            detail="Slug вже використовується іншим товаром. Оберіть інший slug.",
        ) from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        if not conn.closed:
            conn.close()
    if old_slug:
        logger.info("product slug changed by admin: product_id=%s old=%s", pid, old_slug)
    return {"ok": True, "id": pid}

@router.delete("/products/{pid}")
def delete_product(pid: int, user: dict = Depends(require_admin)):
    """Permanently delete a product and its associations.

    Safety rules (no cascade-delete on business-critical data):
    - order_items.product_id is nullable → set to NULL.
    - cart_items have a hard FK → remove cart_items for this product.
    - product_images, product_categories, product_attributes,
      product_variations, product_reviews, product_related are owned by
      the product → delete those rows.
    - Physical image/media files are deleted only when no other product
      references them (handled by _cleanup_product_media).
    """
    conn, cur = admin_cursor()
    try:
        # 1. Clean up associated media (files + DB refs)
        _cleanup_product_media(cur, pid)

        # 2. Product-owned records
        cur.execute("DELETE FROM product_images WHERE product_id=%s", (pid,))
        cur.execute("DELETE FROM product_categories WHERE product_id=%s", (pid,))
        cur.execute("DELETE FROM product_attributes WHERE product_id=%s", (pid,))
        cur.execute("DELETE FROM product_variations WHERE product_id=%s", (pid,))
        cur.execute("DELETE FROM product_reviews WHERE product_id=%s", (pid,))
        cur.execute("DELETE FROM product_related WHERE product_id=%s OR related_product_id=%s", (pid, pid))

        # 3. Supplier products (no cascade — nullify the FK)
        cur.execute("UPDATE supplier_products SET product_id=NULL WHERE product_id=%s", (pid,))

        # 4. Cart items (hard FK — remove them)
        cur.execute("DELETE FROM cart_items WHERE product_id=%s", (pid,))

        # 5. Order items — set FK to NULL so historical orders remain intact
        cur.execute("UPDATE order_items SET product_id=NULL WHERE product_id=%s", (pid,))

        # 6. Delete the product itself
        #     (product_raw_attributes and product_tags have ON DELETE CASCADE,
        #      so they are cleaned up automatically)
        cur.execute("DELETE FROM products WHERE id=%s", (pid,))
        return {"ok": True}
    finally:
        conn.close()


def _cleanup_product_media(cur, pid: int):
    """For each physical file referenced by the deleted product, check whether
    any *other* product still references it. If not, delete the file + its
    media_files row.  Shared media (used by ≥2 products) is kept."""
    import os
    from app.core.config import settings

    # Collect (url, media_id, storage_path) for this product's images
    cur.execute(
        """SELECT pi.url, pi.media_id, mf.storage_path
           FROM product_images pi
           LEFT JOIN media_files mf ON mf.id = pi.media_id
           WHERE pi.product_id = %s""",
        (pid,),
    )
    images = cur.fetchall()

    for img in images:
        url = img["url"]
        media_id = img.get("media_id")
        storage_path = img.get("storage_path")

        if media_id and storage_path:
            # Check if any other product_image references the same media_file
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM product_images WHERE media_id=%s AND product_id != %s",
                (media_id, pid),
            )
            ref_count = cur.fetchone()["cnt"]
            if ref_count == 0:
                # No other reference → safe to delete both the file and the DB record
                abs_path = os.path.join(settings.MEDIA_DIR, storage_path)
                if os.path.exists(abs_path):
                    try:
                        os.remove(abs_path)
                    except OSError:
                        pass  # file may already be gone; continue
                cur.execute("DELETE FROM media_files WHERE id=%s", (media_id,))
        # The product_image row itself is deleted by the caller


class BulkDelete(BaseModel):
    ids: List[int]


@router.post("/products/bulk-delete")
def bulk_delete_products(data: BulkDelete, user: dict = Depends(require_admin)):
    """Permanently delete multiple products in a single transaction."""
    if not data.ids:
        raise HTTPException(status_code=400, detail="Список ID порожній")
    conn, cur = admin_cursor()
    try:
        for pid in data.ids:
            _cleanup_product_media(cur, pid)
            cur.execute("DELETE FROM product_images WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM product_categories WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM product_attributes WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM product_variations WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM product_reviews WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM product_related WHERE product_id=%s OR related_product_id=%s", (pid, pid))
            cur.execute("UPDATE supplier_products SET product_id=NULL WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM cart_items WHERE product_id=%s", (pid,))
            cur.execute("UPDATE order_items SET product_id=NULL WHERE product_id=%s", (pid,))
            cur.execute("DELETE FROM products WHERE id=%s", (pid,))
        return {"ok": True, "deleted": len(data.ids)}
    finally:
        conn.close()


@router.post("/products")
def create_product(data: ProductCreate, user: dict = Depends(require_admin)):
    """Create a new product (draft by default)."""
    if data.status is not None and data.status not in PRODUCT_STATUSES:
        raise HTTPException(status_code=400, detail="Невірний статус товару")
    conn, cur = admin_cursor()
    try:
        # Same mechanism as the importer: services.product_slug -> utils.slugify.
        # The old local `_slugify` here kept Cyrillic in the output
        # (`[^a-z0-9а-яіїєґё\s-]`), so an admin-created product could get a URL
        # like /product/ноутбук-lenovo — the exact corruption the central
        # transliterator exists to prevent.
        slug = data.slug.strip() if data.slug and data.slug.strip() else None
        if not slug:
            slug = generate_product_slug(
                cur,
                name=data.name,
                sku=data.sku,
                external_id=data.sku,
                stable_key=f"admin:{data.sku or data.name}",
            )
        else:
            # Explicit admin slug: still normalised and still de-duplicated.
            slug = unique_product_slug(cur, slug)
        cur.execute(
            """INSERT INTO products (name, slug, sku, price, old_price, stock_qty,
               stock_status, status, description, short_description, brand_id,
               seo_title, seo_description, focus_keyphrase)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (data.name.strip(), slug, data.sku, data.price, data.old_price,
             data.stock_qty or 0, data.stock_status or "in_stock",
             data.status or "DRAFT", data.description, data.short_description,
             data.brand_id, data.seo_title, data.seo_description, data.focus_keyphrase),
        )
        pid = cur.fetchone()["id"]
        for cid in (data.category_ids or []):
            cur.execute("INSERT INTO product_categories (product_id,category_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (pid, cid))
        return {"ok": True, "id": pid, "slug": slug}
    finally:
        conn.close()


class BulkAction(BaseModel):
    ids: List[int]
    action: str  # publish | hide | archive | activate | deactivate


@router.post("/products/bulk")
def bulk_action(data: BulkAction, user: dict = Depends(require_admin)):
    """Bulk status change for products."""
    actions = {
        "publish": ("status='PUBLISHED', is_active=true, is_visible=true",),
        "hide": ("status='HIDDEN', is_visible=false",),
        "archive": ("status='ARCHIVED', is_active=false, is_visible=false",),
        "activate": (
            "is_active=true, is_visible=true, "
            "status = CASE WHEN status='ARCHIVED' THEN 'PUBLISHED' ELSE status END",
        ),
        "deactivate": ("is_active=false, is_visible=false",),
    }
    if data.action not in actions or not data.ids:
        raise HTTPException(status_code=400, detail="Невірна дія")
    conn, cur = admin_cursor()
    try:
        cur.execute(
            f"UPDATE products SET {actions[data.action][0]}, updated_at=NOW() WHERE id = ANY(%s)",
            (data.ids,),
        )
        return {"ok": True, "updated": cur.rowcount}
    finally:
        conn.close()

