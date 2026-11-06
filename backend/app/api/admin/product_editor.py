"""WooCommerce-style product editor API.

All routes are nested under /products/{product_id}/... so they never clash
with the flat CRUD routes in products.py.
"""
import json
import logging
import os
import hashlib
import uuid
import re
from itertools import product as cartesian
from typing import Optional, List

from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Body as FBody

_Body = FBody
from pydantic import BaseModel

from app.api.admin.deps import require_admin
from app.core.db_connect import admin_cursor

logger = logging.getLogger(__name__)

router = APIRouter()


def db():
    conn = psycopg2.connect(DB)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    return conn, cur


def _get_or_404(cur, pid: int):
    cur.execute("SELECT id FROM products WHERE id=%s", (pid,))
    if not cur.fetchone():
        raise HTTPException(404, "Товар не знайдено")


def _clean(val):
    """Empty string -> NULL (for optional text/date inputs)."""
    return None if val == "" else val


PRODUCT_COLS = """id, legacy_id, supplier_id, supplier_sku, sku, name, slug, description,
    short_description, brand_id, price, old_price, currency, stock_status, stock_qty,
    is_active, is_visible, status, meta_json, seo_title, seo_description, focus_keyphrase,
    sale_start_at, sale_end_at, barcode, low_stock_threshold, manage_stock,
    allow_backorders, purchase_cost, warehouse, created_at, updated_at"""

# Protected content fields (migration 050): products.<field> is effective,
# products.<field>_manual marks a manual override,
# supplier_products.<field> is the supplier snapshot.
PROTECTED_FIELDS = (
    "name",
    "description",
    "short_description",
    "seo_title",
    "seo_description",
    "focus_keyphrase",
)
OVERRIDABLE_FIELDS = frozenset(PROTECTED_FIELDS)

_MANUAL_FLAG_COLS = ", ".join(f"{f}_manual" for f in PROTECTED_FIELDS)

_SUPPLIER_SNAPSHOT_COLS = (
    "sp.name AS supplier_name, sp.description AS supplier_description, "
    "sp.short_description AS supplier_short_description, "
    "sp.seo_title AS supplier_seo_title, "
    "sp.seo_description AS supplier_seo_description, "
    "sp.focus_keyphrase AS supplier_focus_keyphrase, "
    "sp.last_seen_at AS supplier_last_seen_at, "
    "sp.last_import_job_id AS supplier_last_import_job_id, "
    "sp.is_removed_from_feed AS supplier_is_removed_from_feed, "
    "s.code AS supplier_code, s.name AS supplier_display_name"
)

_SUPPLIER_SNAPSHOT_JOIN = (
    "LEFT JOIN supplier_products sp ON sp.product_id = p.id "
    "LEFT JOIN suppliers s ON s.id = p.supplier_id"
)


@router.get("/products/{product_id}/editor")
def get_editor(product_id: int, user: dict = Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        _get_or_404(cur, product_id)
        # Manual flags (050): selected only when the migration is applied.
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='products' AND column_name LIKE '%_manual'"
        )
        manual_cols = {r["column_name"] for r in cur.fetchall()}
        flag_select = ""
        if manual_cols:
            flag_select = ", " + ", ".join(
                f"p.{f}_manual" for f in PROTECTED_FIELDS
                if f"{f}_manual" in manual_cols
            ) if any(f"{f}_manual" in manual_cols for f in PROTECTED_FIELDS) else ""
        # Legacy SELECT preserved byte-for-byte (PRODUCT_COLS); the manual
        # flags are appended, never interleaved, so old clients keep working.
        cur.execute(
            f"SELECT {PRODUCT_COLS}{flag_select} FROM products p WHERE p.id=%s",
            (product_id,),
        )
        product = cur.fetchone()
        manual_flags = {f: bool(product.pop(f"{f}_manual", False))
                        for f in PROTECTED_FIELDS}
        meta = product.pop("meta_json", None) or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:
                meta = {}

        cur.execute(
            """SELECT id, url, alt, sort_order, is_primary, is_supplier_image,
                     is_suppressed, supplier_sort_order FROM product_images
               WHERE product_id=%s ORDER BY sort_order, id""", (product_id,))
        images = cur.fetchall()

        cur.execute(
            "SELECT category_id FROM product_categories WHERE product_id=%s",
            (product_id,))
        category_ids = [r["category_id"] for r in cur.fetchall()]

        cur.execute(
            "SELECT id, name, parent_id FROM categories ORDER BY sort_order, name")
        all_categories = cur.fetchall()

        cur.execute(
            """SELECT pa.id, pa.attribute_id, a.name AS attribute_name,
                      pa.attribute_value_id, av.value AS attribute_value,
                      pa.value_text
               FROM product_attributes pa
               LEFT JOIN attributes a ON a.id = pa.attribute_id
               LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
               WHERE pa.product_id=%s ORDER BY pa.id""", (product_id,))
        attributes = cur.fetchall()

        # Load attribute_definitions: category-scoped attributes + legacy fallback
        cur.execute(
            """
            SELECT DISTINCT a.id, a.name, a.slug, a.type,
                   (SELECT count(*) FROM attribute_values av2 WHERE av2.attribute_id = a.id AND av2.is_active = true) AS values_count
            FROM category_attributes ca
            JOIN attributes a ON a.id = ca.attribute_id
            WHERE ca.category_id = ANY(
                SELECT category_id FROM product_categories WHERE product_id = %s
            )
            ORDER BY a.name
            """, (product_id,))
        attribute_definitions = cur.fetchall()

        # Also include any attributes already used by this product that may not be
        # in the category's attribute set (legacy compatibility)
        existing_ids = {a["id"] for a in attribute_definitions}
        if existing_ids:
            cur.execute(
                """SELECT DISTINCT a.id, a.name, a.slug, a.type,
                          (SELECT count(*) FROM attribute_values av2 WHERE av2.attribute_id = a.id AND av2.is_active = true) AS values_count
                   FROM product_attributes pa
                   JOIN attributes a ON a.id = pa.attribute_id
                   WHERE pa.product_id = %s AND a.id NOT IN (SELECT unnest(ARRAY[%s]))""",
                (product_id, list(existing_ids)),
            )
            legacy_attrs = cur.fetchall()
        else:
            cur.execute(
                """SELECT DISTINCT a.id, a.name, a.slug, a.type,
                          (SELECT count(*) FROM attribute_values av2 WHERE av2.attribute_id = a.id AND av2.is_active = true) AS values_count
                   FROM product_attributes pa
                   JOIN attributes a ON a.id = pa.attribute_id
                   WHERE pa.product_id = %s""",
                (product_id,),
            )
            legacy_attrs = cur.fetchall()
        legacy_attrs = cur.fetchall()
        attribute_definitions.extend(legacy_attrs)

        # Load attribute values for all relevant attributes
        all_attr_ids = set()
        for a in attribute_definitions:
            all_attr_ids.add(a["id"])
        for pa in attributes:
            if pa["attribute_id"]:
                all_attr_ids.add(pa["attribute_id"])
        
        attribute_values_by_id = {}
        if all_attr_ids:
            cur.execute(
                """SELECT av.id, av.attribute_id, av.value
                   FROM attribute_values av
                   WHERE av.attribute_id = ANY(%s) AND av.is_active = true
                   ORDER BY av.sort, av.value""",
                (list(all_attr_ids),),
            )
            for row in cur.fetchall():
                aid = row["attribute_id"]
                if aid not in attribute_values_by_id:
                    attribute_values_by_id[aid] = []
                attribute_values_by_id[aid].append({"id": row["id"], "value": row["value"]})

        cur.execute(
            """SELECT * FROM product_reviews WHERE product_id=%s
               ORDER BY created_at DESC LIMIT 200""", (product_id,))
        reviews = cur.fetchall()

        # Supplier snapshot (050): readonly, joined when the table/columns exist.
        supplier_snapshot = None
        try:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name='supplier_products'"
            )
            sp_cols = {r["column_name"] for r in cur.fetchall()}
            if sp_cols:
                cur.execute(
                    f"""SELECT {_SUPPLIER_SNAPSHOT_COLS}
                        FROM products p {_SUPPLIER_SNAPSHOT_JOIN}
                        WHERE p.id=%s""",
                    (product_id,),
                )
                row = cur.fetchone()
                if row:
                    supplier_snapshot = {
                        "supplier_code": row.get("supplier_code"),
                        "supplier_name": row.get("supplier_display_name"),
                        "supplier_sku": product.get("supplier_sku"),
                        "name": row.get("supplier_name"),
                        "description": row.get("supplier_description"),
                        "short_description": row.get("supplier_short_description"),
                        "seo_title": row.get("supplier_seo_title"),
                        "seo_description": row.get("supplier_seo_description"),
                        "focus_keyphrase": row.get("supplier_focus_keyphrase"),
                        "last_seen_at": (str(row.get("supplier_last_seen_at"))
                                         if row.get("supplier_last_seen_at") else None),
                        "last_import_job_id": row.get("supplier_last_import_job_id"),
                        "is_removed_from_feed": row.get("supplier_is_removed_from_feed"),
                        "has_snapshot": row.get("supplier_name") is not None,
                    }
        except Exception:
            supplier_snapshot = None

        return {
            "product": product,
            "has_supplier": product.get("supplier_id") is not None,
            "manual_flags": manual_flags,
            "supplier_snapshot": supplier_snapshot,
            "images": images,
            "category_ids": category_ids,
            "categories": all_categories,
            "attributes": attributes,
            "attribute_definitions": attribute_definitions,
            "attribute_values_by_id": attribute_values_by_id,
            "reviews": reviews,
            "custom_fields": meta.get("custom_fields", []),
        }
    finally:
        conn.close()


# ======== Editor mutation endpoints (self-contained, introspection-based) ========
import json as _json
import os as _os
import psycopg2 as _pg

from app.api.admin.deps import require_admin
from app.services.product_slug import SlugChangeError, change_product_slug


def _ed_conn():
    url = _os.environ.get("DATABASE_URL", "").replace("+asyncpg", "")
    c = _pg.connect(url)
    c.autocommit = True
    return c


def _ed_cursor(con):
    """Return a RealDictCursor for the editor connection."""
    return con.cursor(cursor_factory=_pg.extras.RealDictCursor)


def _tcols(cur, table):
    """Column names for ``table``, working with a plain *or* RealDictCursor.

    ``r[0]`` alone is not enough: a RealDictRow is a mapping, so subscripting it
    with a positional key raises ``KeyError: 0``. Several callers already pass a
    RealDictCursor (``admin_cursor()`` in reset_override / reset_to_supplier),
    so both row shapes have to be handled.
    """
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name=%s", (table,))
    return {r["column_name"] for r in cur.fetchall()}


def _pick(cands, cols):
    for c in cands:
        if c in cols:
            return c
    return None


def _rows_dict(cur):
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _set_manual_flags(cur, product_id: int, fields: set) -> None:
    """Mark protected fields as manually edited (050, additive-only).

    Only columns that exist (post-050) and fields in PROTECTED_FIELDS
    are ever set. No arbitrary column names reach the SQL.
    """
    todo = [f for f in PROTECTED_FIELDS if f in fields]
    if not todo:
        return
    cols = _tcols(cur, "products")
    todo = [f for f in todo if f"{f}_manual" in cols]
    if not todo:
        return
    cur.execute(
        f"UPDATE products SET {', '.join(f'{f}_manual=TRUE' for f in todo)}"
        " WHERE id=%s",
        (product_id,),
    )


def _apply_update(product_id: int, mapping: dict, payload: dict, con=None, cur=None):
    """Write the mapped fields. Reuses ``con``/``cur`` when given.

    Passing an existing cursor is what lets a caller wrap this in its own
    transaction; the default keeps the original standalone-connection
    behaviour for every other caller.
    """
    owned = con is None
    if owned:
        con = _ed_conn()
    if cur is None:
        cur = _ed_cursor(con)
    cols = _tcols(cur, "products")
    sets, args = [], []
    touched: set = set()
    for key, col in mapping.items():
        if col in cols and key in payload and payload[key] is not None:
            sets.append(f"{col} = %s")
            args.append(payload[key])
            touched.add(col)
    if sets:
        args.append(product_id)
        cur.execute(f"UPDATE products SET {', '.join(sets)} WHERE id = %s", args)
        # 050: manual edit of a protected field sets only ITS flag.
        _set_manual_flags(cur, product_id, touched)
    if owned:
        cur.close()
        con.close()


@router.put("/products/{product_id}/pricing")
def ed_pricing(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    _apply_update(product_id, {
        "price": "price", "regularPrice": "price",
        "old_price": "old_price", "oldPrice": "old_price",
        "sale_price": "sale_price", "salePrice": "sale_price",
        "sale_starts_at": "sale_starts_at", "saleStartsAt": "sale_starts_at",
        "sale_ends_at": "sale_ends_at", "saleEndsAt": "sale_ends_at",
    }, payload)
    return {"ok": True}


@router.put("/products/{product_id}/inventory")
def ed_inventory(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    _apply_update(product_id, {
        "stock": "stock", "quantity": "stock",
        "stock_status": "stock_status", "stockStatus": "stock_status",
        "manage_stock": "manage_stock", "manageStock": "manage_stock",
        "allow_backorders": "allow_backorders", "allowBackorders": "allow_backorders",
        "low_stock_threshold": "low_stock_threshold", "lowStockThreshold": "low_stock_threshold",
        "barcode": "barcode", "warehouse_location": "warehouse_location", "warehouseLocation": "warehouse_location",
        "purchase_cost": "purchase_cost", "purchaseCost": "purchase_cost",
        "supplier_id": "supplier_id", "supplierId": "supplier_id",
        "supplier_sku": "supplier_sku", "supplierSku": "supplier_sku",
    }, payload)
    return {"ok": True}


@router.put("/products/{product_id}/seo")
def ed_seo(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    _apply_update(product_id, {
        "seo_title": "seo_title", "seoTitle": "seo_title",
        "seo_description": "seo_description", "seoDescription": "seo_description",
        "focus_keyphrase": "focus_keyphrase", "focusKeyphrase": "focus_keyphrase",
        "canonical_url": "canonical_url", "canonicalUrl": "canonical_url",
        "og_title": "og_title", "ogTitle": "og_title",
        "og_description": "og_description", "ogDescription": "og_description",
        "og_image": "og_image", "ogImage": "og_image",
    }, payload)
    return {"ok": True}


def _log_slug_change(product_id: int, old_slug: str) -> None:
    """One info line per intentional slug move.

    A URL change is rare, deliberate and SEO-relevant, so it is worth being able
    to answer "who moved this product's URL and when" from the logs without
    querying the database. Only the product id and the old slug are logged; the
    new one is recoverable from ``products``.
    """
    logger.info("product slug changed by admin: product_id=%s old=%s", product_id, old_slug)


GENERAL_MAPPING = {
    "name": "name", "sku": "sku",
    "brand_id": "brand_id", "brandId": "brand_id",
    "status": "status", "product_type": "product_type", "productType": "product_type",
    "catalog_visibility": "catalog_visibility", "catalogVisibility": "catalog_visibility",
    "short_description": "short_description", "shortDescription": "short_description",
    "description": "description",
}


@router.put("/products/{product_id}/general")
def ed_general(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    """Update the "My card" general section, including an optional slug change.

    ``slug`` is deliberately **not** in :data:`GENERAL_MAPPING`: writing it
    straight through would move a product's URL while leaving its old one
    returning 404. It is handled here instead, through
    :func:`app.services.product_slug.change_product_slug`, which validates it,
    moves it, and records the 301 alias.

    An omitted ``slug`` preserves the stored one; a ``slug`` equal to the stored
    one is a no-op that writes nothing at all.
    """
    body = dict(payload or {})
    has_slug = "slug" in body
    raw_slug = body.pop("slug", None)

    con = _ed_conn()
    # The slug move and its alias must land together or not at all, so this
    # endpoint runs in an explicit transaction rather than the autocommit default.
    con.autocommit = False
    try:
        cur = _ed_cursor(con)
        old_slug = None
        if has_slug:
            try:
                _, old_slug = change_product_slug(cur, product_id, raw_slug)
            except SlugChangeError as exc:
                con.rollback()
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        _apply_update(product_id, GENERAL_MAPPING, body, con=con, cur=cur)
        con.commit()
    except _pg.errors.UniqueViolation as exc:
        # Lost a race against a concurrent writer. The friendly pre-check in
        # change_product_slug cannot see an uncommitted row, but the
        # ix_products_slug UNIQUE index can — this is the real guarantee.
        con.rollback()
        raise HTTPException(
            status_code=400,
            detail="Slug вже використовується іншим товаром. Оберіть інший slug.",
        ) from exc
    except _pg.errors.ForeignKeyViolation as exc:
        con.rollback()
        cname = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
        if "brand" in cname:
            detail = "Обраний бренд не існує. Оновіть поле «Бренд»."
        else:
            detail = "Некоректне посилання на пов'язаний запис (перевірте бренд та інші поля)."
        raise HTTPException(status_code=400, detail=detail) from exc
    except HTTPException:
        con.rollback()
        raise
    except Exception:
        con.rollback()
        raise
    finally:
        if not con.closed:
            con.close()

    if old_slug:
        _log_slug_change(product_id, old_slug)
    return {"ok": True}


@router.get("/products/{product_id}/supplier-snapshot")
def get_supplier_snapshot(product_id: int, user: dict = Depends(require_admin)):
    """Readonly supplier snapshot for the Supplier tab (050)."""
    conn, cur = admin_cursor()
    try:
        _get_or_404(cur, product_id)
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='supplier_products'"
        )
        sp_cols = {r["column_name"] for r in cur.fetchall()}
        if not sp_cols:
            return {"has_snapshot": False, "snapshot": None}
        cur.execute(
            f"""SELECT {_SUPPLIER_SNAPSHOT_COLS}, p.supplier_sku
                FROM products p {_SUPPLIER_SNAPSHOT_JOIN}
                WHERE p.id=%s""",
            (product_id,),
        )
        row = cur.fetchone()
        if not row or row.get("supplier_name") is None:
            return {"has_snapshot": False, "snapshot": None}
        return {
            "has_snapshot": True,
            "snapshot": {
                "supplier_code": row.get("supplier_code"),
                "supplier_name": row.get("supplier_display_name"),
                "supplier_sku": row.get("supplier_sku"),
                "name": row.get("supplier_name"),
                "description": row.get("supplier_description"),
                "short_description": row.get("supplier_short_description"),
                "seo_title": row.get("supplier_seo_title"),
                "seo_description": row.get("supplier_seo_description"),
                "focus_keyphrase": row.get("supplier_focus_keyphrase"),
                "last_seen_at": (str(row.get("supplier_last_seen_at"))
                                 if row.get("supplier_last_seen_at") else None),
                "last_import_job_id": row.get("supplier_last_import_job_id"),
                "is_removed_from_feed": row.get("supplier_is_removed_from_feed"),
            },
        }
    finally:
        conn.close()


@router.delete("/products/{product_id}/overrides/{field}")
def reset_override(product_id: int, field: str,
                   user: dict = Depends(require_admin)):
    """Reset one manual override to the latest supplier snapshot (050).

    field is validated against an allowlist — no arbitrary column names.
    Copies supplier_products.<field> -> products.<field> and clears the
    <field>_manual flag so the next import can update it again.
    """
    if field not in OVERRIDABLE_FIELDS:
        raise HTTPException(status_code=400, detail="Невідоме поле")
    conn, cur = admin_cursor()
    try:
        _get_or_404(cur, product_id)
        cols = _tcols(cur, "products")
        if f"{field}_manual" not in cols:
            raise HTTPException(status_code=409,
                                detail="Manual flags недоступні (migration 050)")
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='supplier_products'"
        )
        sp_cols = {r["column_name"] for r in cur.fetchall()}
        if field not in sp_cols:
            raise HTTPException(status_code=409,
                                detail="Supplier snapshot недоступний")
        cur.execute(
            f"SELECT {field} FROM supplier_products WHERE product_id=%s",
            (product_id,),
        )
        snap = cur.fetchone()
        if not snap or snap[field] is None:
            # No supplier value to copy — still clear the manual flag so the
            # next import can populate this field again.
            cur.execute(
                f"UPDATE products SET {field}_manual=FALSE WHERE id=%s",
                (product_id,),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    "У знімку постачальника (supplier_products) немає значення "
                    f"для «{field}». Позначку ручного редагування знято — після "
                    "наступного імпорту поле оновиться з фіду, якщо постачальник "
                    "надсилає це значення."
                ),
            )
        cur.execute(
            f"UPDATE products SET {field}=%s, {field}_manual=FALSE WHERE id=%s",
            (snap[field], product_id),
        )
        return {"ok": True, "field": field, "value": snap[field]}
    finally:
        conn.close()


@router.post("/products/{product_id}/reset-to-supplier")
def reset_to_supplier(product_id: int,
                      user: dict = Depends(require_admin)):
    """Full product reset: restore all protected text fields, images and
    ordering from the latest supplier snapshot.  Only meaningful when
    products.supplier_id is not null.  Atomic — either everything resets
    or nothing changes."""
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT supplier_id FROM products WHERE id=%s", (product_id,))
        prod = cur.fetchone()
        if not prod:
            raise HTTPException(status_code=404, detail="Товар не знайдено")
        if not prod["supplier_id"]:
            raise HTTPException(
                status_code=409,
                detail="Товар не прив'язано до постачальника. "
                       "Він не має supplier snapshot для відновлення.",
            )

        cols = _tcols(cur, "products")
        sp_cols = _tcols(cur, "supplier_products")

        # 1. Restore protected text fields from supplier snapshot.
        for field in PROTECTED_FIELDS:
            manual_col = f"{field}_manual"
            if manual_col in cols and field in sp_cols:
                cur.execute(
                    f"SELECT {field} FROM supplier_products "
                    f"WHERE product_id=%s", (product_id,))
                snap = cur.fetchone()
                if snap is not None and snap[field] is not None:
                    cur.execute(
                        f"UPDATE products SET {field}=%s, "
                        f"{manual_col}=FALSE WHERE id=%s",
                        (snap[field], product_id,),
                    )

        # 2. Images: delete manual images, restore supplier images.
        cur.execute(
            "DELETE FROM product_images "
            "WHERE product_id=%s AND is_supplier_image=FALSE",
            (product_id,),
        )
        # Unsuppress all supplier images and restore supplier_sort_order
        # for the effective display order (safe fallback when NULL).
        cur.execute(
            "UPDATE product_images SET is_suppressed=FALSE, "
            "sort_order = COALESCE(supplier_sort_order, "
            "                      sort_order, 0) "
            "WHERE product_id=%s AND is_supplier_image=TRUE",
            (product_id,),
        )

        # 3. Rebuild primary image.
        cur.execute(
            "UPDATE product_images SET is_primary=FALSE "
            "WHERE product_id=%s", (product_id,),
        )
        cur.execute(
            "UPDATE product_images SET is_primary=TRUE WHERE id = ("
            "SELECT id FROM product_images WHERE product_id=%s "
            "AND is_supplier_image=TRUE AND is_suppressed=FALSE "
            "ORDER BY sort_order, id LIMIT 1)",
            (product_id,),
        )

        return {
            "ok": True,
            "message": "Товар відновлено до даних постачальника.",
        }
    finally:
        conn.close()


@router.put("/products/{product_id}/categories")
def ed_categories(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    ids = payload.get("category_ids") or payload.get("ids") or []
    con = _ed_conn()
    cur = con.cursor()
    cur.execute("SELECT to_regclass('public.product_categories'), to_regclass('public.category_products')")
    a, b = cur.fetchone()
    tbl = "product_categories" if a else ("category_products" if b else None)
    if tbl:
        cur.execute(f"DELETE FROM {tbl} WHERE product_id=%s", (product_id,))
        for cid in ids:
            cur.execute(
                f"INSERT INTO {tbl} (product_id, category_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (product_id, int(cid)),
            )
    cur.close()
    con.close()
    return {"ok": True, "count": len(ids)}


@router.put("/products/{product_id}/attributes")
def ed_attributes(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    rows = payload.get("rows") or []
    con = _ed_conn()
    cur = con.cursor()
    cols = _tcols(cur, "product_attributes")
    fk = _pick(["attribute_value_id", "value_id"], cols)
    txt = _pick(["value", "value_text", "value_custom", "raw_value"], cols)
    cur.execute("DELETE FROM product_attributes WHERE product_id=%s", (product_id,))
    n = 0
    for r in rows:
        aid = r.get("attribute_id") or r.get("attributeId")
        if not aid:
            continue
        collist = ["product_id", "attribute_id"]
        vals = [product_id, int(aid)]
        # Handle both snake_case (backend) and camelCase (frontend) value IDs
        vid = r.get("attribute_value_id") or r.get("value_id") or r.get("valueId")
        if fk and vid:
            collist.append(fk)
            vals.append(int(vid))
        val = r.get("value_text") or r.get("value") or r.get("valueText")
        if txt and val:
            collist.append(txt)
            vals.append(str(val))
        ph = ",".join(["%s"] * len(collist))
        cur.execute(f"INSERT INTO product_attributes ({','.join(collist)}) VALUES ({ph})", vals)
        n += 1
    cur.close()
    con.close()
    return {"ok": True, "count": n}


@router.put("/products/{product_id}/images")
def ed_images(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    rows = payload.get("images") or []
    con = _ed_conn()
    cur = _ed_cursor(con)

    # Fetch existing images with their type flags
    cur.execute(
        "SELECT id, url, is_supplier_image, is_suppressed FROM product_images WHERE product_id=%s",
        (product_id,),
    )
    existing_rows = cur.fetchall()
    existing_by_url = {}
    for r in existing_rows:
        existing_by_url[r["url"]] = {
            "id": r["id"],
            "is_supplier_image": r["is_supplier_image"],
            "is_suppressed": r["is_suppressed"],
        }

    keep_urls = []
    order = 0

    for r in rows:
        url = (r.get("url") or "").strip()
        if not url:
            continue
        keep_urls.append(url)

        existing = existing_by_url.get(url)
        is_payload_suppressed = r.get("is_suppressed", False)
        if existing:
            # Existing image — update sort_order
            cur.execute(
                "UPDATE product_images SET sort_order=%s WHERE id=%s",
                (order, existing["id"]),
            )
            # Handle suppress/restore based on payload intent
            if existing["is_suppressed"] and not is_payload_suppressed:
                # Was suppressed, now included as active → unsuppress
                cur.execute(
                    "UPDATE product_images SET is_suppressed=FALSE WHERE id=%s",
                    (existing["id"],),
                )
            elif not existing["is_suppressed"] and is_payload_suppressed:
                # Was active, now marked as suppressed → suppress
                cur.execute(
                    "UPDATE product_images SET is_suppressed=TRUE WHERE id=%s",
                    (existing["id"],),
                )
        else:
            # New image (manual addition) — insert as manual, active
            cur.execute(
                "INSERT INTO product_images (product_id, url, sort_order, is_primary, is_supplier_image, is_suppressed) VALUES (%s,%s,%s,FALSE,FALSE,FALSE)",
                (product_id, url, order),
            )
        order += 1

    cur.execute("UPDATE product_images SET is_primary=FALSE WHERE product_id=%s", (product_id,))
    prim = next((r.get("url").strip() for r in rows if r.get("is_primary") and r.get("url")), None)
    if prim:
        cur.execute("UPDATE product_images SET is_primary=TRUE WHERE product_id=%s AND url=%s", (product_id, prim))
    elif order:
        cur.execute("SELECT id FROM product_images WHERE product_id=%s AND is_suppressed=FALSE ORDER BY sort_order, id LIMIT 1", (product_id,))
        first = cur.fetchone()
        if first:
            cur.execute("UPDATE product_images SET is_primary=TRUE WHERE id=%s", (first["id"],))

    # Process images NOT in the desired list:
    #   - Supplier images → mark as suppressed (not deleted)
    #   - Manual images  → delete
    suppressed_ids = []
    delete_ids = []
    for url, existing in existing_by_url.items():
        if url not in keep_urls:
            if existing["is_supplier_image"] and not existing["is_suppressed"]:
                suppressed_ids.append(existing["id"])
            elif not existing["is_supplier_image"]:
                delete_ids.append(existing["id"])
            # If already suppressed and not in keep → keep suppressed

    if suppressed_ids:
        cur.execute(
            "UPDATE product_images SET is_suppressed=TRUE WHERE id = ANY(%s)",
            (suppressed_ids,),
        )
    if delete_ids:
        cur.execute(
            "DELETE FROM product_images WHERE id = ANY(%s)",
            (delete_ids,),
        )

    cur.close()
    con.close()
    return {"ok": True}


# Image drag-and-drop order is expressed by IDs (stable identity), not by URL:
# a local-storage re-download or a manually edited URL must not break ordering.
@router.put("/products/{product_id}/images/order")
def ed_images_order(product_id: int, payload: dict = _Body(...),
                    _u=Depends(require_admin)):
    """Persist the display order of a product's images (sort_order).

    ``image_ids`` must be a non-empty list of unique ids that all belong to
    this product (no arbitrary ids). Images of the product that are not listed
    keep their relative order and are placed after the listed ones, so the
    caller can send either the full set or a subset.

    sort_order is written inside ONE transaction: either the whole new order
    is stored or nothing changes.
    """
    raw_ids = payload.get("image_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(400, "image_ids має бути непорожнім масивом")
    ids = []
    for value in raw_ids:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            raise HTTPException(400, "Некоректний image id")
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "image_ids містить дублікати")

    con = _ed_conn()
    cur = _ed_cursor(con)
    try:
        cur.execute(
            "SELECT id FROM product_images WHERE product_id=%s "
            "ORDER BY sort_order, id",
            (product_id,),
        )
        owned = [r["id"] for r in cur.fetchall()]
        if not owned:
            raise HTTPException(404, "У товару немає зображень")
        owned_set = set(owned)
        unknown = [i for i in ids if i not in owned_set]
        if unknown:
            raise HTTPException(400, "Зображення не належить цьому товару")

        ordered = list(ids) + [i for i in owned if i not in set(ids)]

        # Single transaction: autocommit off, commit once, rollback on error.
        con.autocommit = False
        try:
            for position, image_id in enumerate(ordered):
                cur.execute(
                    "UPDATE product_images SET sort_order=%s, updated_at=NOW() "
                    "WHERE id=%s AND product_id=%s",
                    (position, image_id, product_id),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {"ok": True, "order": ordered}
    finally:
        cur.close()
        con.close()


@router.get("/products/{product_id}/custom-fields")
def cf_get(product_id: int, _u=Depends(require_admin)):
    con = _ed_conn()
    cur = con.cursor()
    cols = _tcols(cur, "products")
    out = []
    if "meta_json" in cols:
        cur.execute("SELECT meta_json FROM products WHERE id=%s", (product_id,))
        row = cur.fetchone()
        if row and row[0]:
            try:
                out = (_json.loads(row[0]) or {}).get("custom_fields", [])
            except Exception:
                out = []
    cur.close()
    con.close()
    return {"items": out}


@router.put("/products/{product_id}/custom-fields")
def cf_put(product_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    fields = payload.get("fields") or []
    clean = [{"name": str(f.get("name", "")).strip(), "value": str(f.get("value", ""))} for f in fields if str(f.get("name", "")).strip()]
    con = _ed_conn()
    cur = con.cursor()
    cur.execute("SELECT meta_json FROM products WHERE id=%s", (product_id,))
    row = cur.fetchone()
    try:
        meta = (_json.loads(row[0]) if row and row[0] else {}) or {}
    except Exception:
        meta = {}
    meta["custom_fields"] = clean
    cur.execute("UPDATE products SET meta_json=%s WHERE id=%s", (_json.dumps(meta, ensure_ascii=False), product_id))
    cur.close()
    con.close()
    return {"ok": True, "count": len(clean)}


_RV_NAME = ["author_name", "reviewer_name", "name"]
_RV_EMAIL = ["author_email", "email"]
_RV_TEXT = ["content", "body", "review_text", "text"]
_VR_SKU = ["sku"]
_VR_PRICE = ["price"]
_VR_SALE = ["sale_price"]
_VR_STOCK = ["stock", "qty", "stock_quantity"]
_VR_IMG = ["image_url", "image", "img"]
_VR_ATTRS = ["attributes_json", "attrs_json", "attributes"]


def _rv_norm(cols, r):
    nc = _pick(_RV_NAME, cols)
    ec = _pick(_RV_EMAIL, cols)
    tc = _pick(_RV_TEXT, cols)
    return {
        "id": r["id"],
        "author": r.get(nc) if nc else None,
        "email": r.get(ec) if ec else None,
        "rating": r.get("rating"),
        "text": r.get(tc) if tc else None,
        "status": r.get("status"),
        "createdAt": str(r.get("created_at")) if r.get("created_at") else None,
    }


# ---- Review CRUD (see below for moderation endpoints) ----


def _vr_norm(cols, r):
    sc = _pick(_VR_STOCK, cols)
    ic = _pick(_VR_IMG, cols)
    ac = _pick(_VR_ATTRS, cols)
    attrs = {}
    if ac and r.get(ac):
        try:
            attrs = _json.loads(r[ac]) if isinstance(r[ac], str) else r[ac]
        except Exception:
            attrs = {}
    return {
        "id": r["id"],
        "sku": r.get(_pick(_VR_SKU, cols)) if _pick(_VR_SKU, cols) else None,
        "price": r.get(_pick(_VR_PRICE, cols)) if _pick(_VR_PRICE, cols) else None,
        "salePrice": r.get(_pick(_VR_SALE, cols)) if _pick(_VR_SALE, cols) else None,
        "stock": r.get(sc) if sc else None,
        "imageUrl": r.get(ic) if ic else None,
        "attributes": attrs,
    }


# ---- Image upload ----

# ----- Product grouping routes (backend product variation model) -----------------
_GROUP_ROUTER = APIRouter(prefix="/products/{product_id}/grouping", tags=["Product grouping"])

router.include_router(_GROUP_ROUTER)


def _admin_cursor():
    conn, cur = admin_cursor()
    try:
        yield conn, cur
    finally:
        conn.close()


def _products_ids(ids):
    if not ids:
        return set()
    conn, cur = admin_cursor()
    try:
        placeholders = ",".join(["%s"] * len(ids))
        cur.execute(
            f"SELECT id FROM products WHERE id IN ({placeholders})",
            ids,
        )
        return {r["id"] for r in cur.fetchall()}
    finally:
        conn.close()


def _validate_product_ids(ids):
    if not ids:
        raise HTTPException(status_code=400, detail="Не вибрано жодного товару")
    existing = _products_ids(ids)
    missing = [pid for pid in ids if pid not in existing]
    if missing:
        raise HTTPException(status_code=400, detail="Не знайдено однієї або кількох товарів")
    return existing


def _group_memberships(product_id: int):
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT g.id, g.group_name, g.main_variant_id, "
            "m.product_id, m.sort_order "
            "FROM product_variation_groups g "
            "JOIN product_variation_group_members m ON m.group_id = g.id "
            "WHERE m.product_id=%s "
            "ORDER BY g.id, m.sort_order",
            (product_id,),
        )
        return cur.fetchall()
    finally:
        conn.close()


def _ordered_member_sort_order(product_id: int, group_id: int, requested: int | None):
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT sort_order FROM product_variation_group_members "
            "WHERE group_id=%s AND product_id=%s",
            (group_id, product_id),
        )
        row = cur.fetchone()
        if not row:
            return requested if requested is not None else 0
        return max(0, min(requested or 0, (row["sort_order"] or 0) + 1))
    finally:
        conn.close()


def _set_main_variant(conn, cur, group_id: int, product_id: int) -> bool:
    cur.execute(
        "UPDATE product_variation_groups SET main_variant_id=%s WHERE id=%s",
        (product_id, group_id),
    )
    return cur.rowcount > 0


def _remove_main_variant(conn, cur, group_id: int) -> bool:
    cur.execute(
        "UPDATE product_variation_groups SET main_variant_id=NULL WHERE id=%s",
        (group_id,),
    )
    return cur.rowcount > 0


def _delete_group_members(conn, cur, group_id: int) -> list[int]:
    cur.execute(
        "DELETE FROM product_variation_group_members WHERE group_id=%s RETURNING product_id",
        (group_id,),
    )
    return [r["product_id"] for r in cur.fetchall()]


def _delete_group(group_id: int) -> bool:
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "DELETE FROM product_variation_groups WHERE id=%s RETURNING id",
            (group_id,),
        )
        return cur.fetchone() is not None
    finally:
        conn.close()


@_GROUP_ROUTER.get("/status")
def get_group_status(product_id: int, _u=Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id, option_attribute_id, created_at, updated_at "
            "FROM product_variation_groups WHERE id=("
            "  SELECT group_id FROM product_variation_group_members "
            "  WHERE product_id=%s LIMIT 1"
            ")",
            (product_id,),
        )
        row = cur.fetchone()
        if not row:
            return {
                "group_id": None,
                "group_name": None,
                "main_variant_id": None,
                "option_attribute_id": None,
            }
        return {
            "group_id": row["id"],
            "group_name": row["group_name"],
            "main_variant_id": row["main_variant_id"],
            "option_attribute_id": row.get("option_attribute_id"),
        }
    finally:
        conn.close()


def _validate_option_attribute_id(cur, raw) -> int | None:
    """Return attribute id to store on group, or None for legacy default."""
    if raw is None or raw == "":
        return None
    aid = int(raw)
    cur.execute("SELECT id FROM attributes WHERE id=%s", (aid,))
    if not cur.fetchone():
        raise HTTPException(status_code=404, detail="Характеристику не знайдено")
    return aid


@_GROUP_ROUTER.post("/groups")
def create_group(product_id: int, payload: dict, _u=Depends(require_admin)):
    group_name = str(payload.get("group_name") or "").strip()
    member_ids = [int(x) for x in payload.get("member_ids") or []]
    main_variant_id = payload.get("main_variant_id")
    option_attribute_id_raw = payload.get("option_attribute_id")

    if not group_name:
        raise HTTPException(status_code=400, detail="Не задана назва групи")
    if not member_ids:
        raise HTTPException(status_code=400, detail="Не вибрано жодного товару")
    if not isinstance(main_variant_id, int) or main_variant_id not in member_ids:
        raise HTTPException(
            status_code=400,
            detail="Головний товар має бути одним з вибраних",
        )

    existing = _validate_product_ids(member_ids)
    if len(existing) != len(member_ids):
        raise HTTPException(status_code=400, detail="Товари повинні бути унікальними")

    conn, cur = admin_cursor()
    try:
        # Перевірка: жоден член не може належити до іншої групи
        if member_ids:
            cur.execute(
                "SELECT product_id, group_id FROM product_variation_group_members "
                "WHERE product_id = ANY(%s)",
                (list(member_ids),),
            )
            already_in_group = cur.fetchall()
            if already_in_group:
                conn.rollback()
                conflicting = already_in_group[0]
                raise HTTPException(
                    status_code=400,
                    detail=f"Товар {conflicting['product_id']} вже належить до групи {conflicting['group_id']}",
                )

        cur.execute(
            "INSERT INTO product_variation_groups (group_name, main_variant_id, option_attribute_id) "
            "VALUES (%s,%s,%s) RETURNING id",
            (group_name, main_variant_id, _validate_option_attribute_id(cur, option_attribute_id_raw)),
        )
        group_id = cur.fetchone()["id"]
        ordered = [main_variant_id] + [p for p in member_ids if p != main_variant_id]
        for idx, pid in enumerate(ordered):
            cur.execute(
                "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
                "VALUES (%s,%s,%s)",
                (group_id, pid, idx),
            )
        conn.commit()
        return {"group_id": group_id}
    except _pg.errors.UniqueViolation:
        conn.rollback()
        raise HTTPException(
            status_code=400,
            detail="Один із товарів вже належить до іншої групи",
        )
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@_GROUP_ROUTER.get("/groups")
def list_groups(product_id: int, _u=Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        memberships = _group_memberships(product_id)
        grouped = {}
        for m in memberships:
            rec = grouped.setdefault(m["id"], {
                "group_id": m["id"],
                "group_name": m["group_name"],
                "main_variant_id": m["main_variant_id"],
                "products": [],
                "order": [],
            })
            rec["products"].append(m["product_id"])
            rec["order"].append({
                "product_id": m["product_id"],
                "sort_order": m["sort_order"],
                "is_main": m["product_id"] == m["main_variant_id"],
            })
        return {"items": list(grouped.values())}
    finally:
        conn.close()


@_GROUP_ROUTER.get("/groups/{group_id}")
def get_group(product_id: int, group_id: int, _u=Depends(require_admin)):
    from app.services.product_variations import (
        effective_option_attribute_id,
        get_attribute_label,
        get_attribute_name,
        validate_group_option_attribute,
    )

    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id, option_attribute_id, created_at, updated_at "
            "FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        cur.execute(
            "SELECT product_id, sort_order FROM product_variation_group_members "
            "WHERE group_id=%s ORDER BY sort_order",
            (group_id,),
        )
        main_variant_id = row["main_variant_id"]
        effective_attr = effective_option_attribute_id(row.get("option_attribute_id"))
        members = []
        for r in cur.fetchall():
            pid = r["product_id"]
            members.append(
                {
                    "product_id": pid,
                    "sort_order": r["sort_order"],
                    "is_main": pid == main_variant_id,
                    "variant_label": get_attribute_label(cur, pid, effective_attr),
                }
            )
        option_attribute = None
        if row.get("option_attribute_id") is not None:
            option_attribute = {
                "id": row["option_attribute_id"],
                "name": get_attribute_name(cur, row["option_attribute_id"]),
            }
        return {
            "group": row,
            "members": members,
            "option_attribute": option_attribute,
            "effective_option_attribute_id": effective_attr,
            "effective_option_attribute_name": get_attribute_name(cur, effective_attr),
            "option_validation": validate_group_option_attribute(cur, group_id, effective_attr),
        }
    finally:
        conn.close()


@_GROUP_ROUTER.put("/groups/{group_id}/option-attribute")
def set_group_option_attribute(
    product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)
):
    from app.services.product_variations import (
        effective_option_attribute_id,
        validate_group_option_attribute,
    )

    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Група не знайдено")
        stored = _validate_option_attribute_id(cur, payload.get("attribute_id"))
        cur.execute(
            "UPDATE product_variation_groups SET option_attribute_id=%s, updated_at=NOW() "
            "WHERE id=%s",
            (stored, group_id),
        )
        conn.commit()
        effective = effective_option_attribute_id(stored)
        return {
            "ok": True,
            "option_attribute_id": stored,
            "option_validation": validate_group_option_attribute(cur, group_id, effective),
        }
    finally:
        conn.close()


@_GROUP_ROUTER.put("/groups/{group_id}/name")
def rename_group(product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)):
    new_name = str(payload.get("group_name") or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Нова назва групи не може бути порожньою")
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        cur.execute(
            "UPDATE product_variation_groups SET group_name=%s, updated_at=NOW() WHERE id=%s",
            (new_name, group_id),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@_GROUP_ROUTER.post("/groups/{group_id}/add-product")
def add_product_to_group(product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)):
    target_id = int(payload.get("product_id"))
    sort_order = int(payload.get("sort_order", 0))
    if target_id == product_id:
        raise HTTPException(
            status_code=400,
            detail="Неможливо додати поточний товар до своєї групи",
        )
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        cur.execute(
            "SELECT 1 FROM product_variation_group_members WHERE group_id=%s AND product_id=%s",
            (group_id, target_id),
        )
        if cur.fetchone():
            raise HTTPException(status_code=400, detail="Товар вже додано до групи")
        # Перевірка: товар не може належати до іншої групи
        cur.execute(
            "SELECT group_id FROM product_variation_group_members WHERE product_id=%s",
            (target_id,),
        )
        existing_member = cur.fetchone()
        if existing_member:
            raise HTTPException(
                status_code=400,
                detail=f"Товар {target_id} вже належить до групи {existing_member['group_id']}",
            )
        existing = _products_ids([target_id])
        if target_id not in existing:
            raise HTTPException(status_code=404, detail="Товар не знайдено")
        sort_order = _ordered_member_sort_order(product_id, group_id, sort_order)
        cur.execute(
            "INSERT INTO product_variation_group_members (group_id, product_id, sort_order) "
            "VALUES (%s,%s,%s)",
            (group_id, target_id, sort_order),
        )
        conn.commit()
        return {"ok": True}
    except _pg.errors.UniqueViolation:
        conn.rollback()
        raise HTTPException(
            status_code=400,
            detail=f"Товар {target_id} вже належить до іншої групи",
        )
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@_GROUP_ROUTER.delete("/groups/{group_id}/remove-product")
def remove_product_from_group(product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)):
    target_id = int(payload.get("product_id"))
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        cur.execute(
            "SELECT 1 FROM product_variation_group_members WHERE group_id=%s AND product_id=%s",
            (group_id, target_id),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=400, detail="Товар не входить до групи")
        cur.execute(
            "DELETE FROM product_variation_group_members WHERE group_id=%s AND product_id=%s",
            (group_id, target_id),
        )
        if row["main_variant_id"] == target_id:
            _remove_main_variant(conn, cur, group_id)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@_GROUP_ROUTER.delete("/groups/{group_id}")
def delete_group(product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        removed = _delete_group_members(conn, cur, group_id)
        if row["main_variant_id"] in removed:
            _remove_main_variant(conn, cur, group_id)
        cur.execute(
            "DELETE FROM product_variation_groups WHERE id=%s RETURNING id",
            (group_id,),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@_GROUP_ROUTER.put("/groups/{group_id}/main")
def set_main_variant(product_id: int, group_id: int, _u=Depends(require_admin)):
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        cur.execute(
            "SELECT 1 FROM product_variation_group_members WHERE group_id=%s AND product_id=%s",
            (group_id, product_id),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=400, detail="Товар не входить до групи")
        if _set_main_variant(conn, cur, group_id, product_id):
            conn.commit()
            return {"ok": True, "main_variant_id": product_id}
        raise HTTPException(status_code=400, detail="Головний товар не змінено")
    finally:
        conn.close()


@_GROUP_ROUTER.put("/groups/{group_id}/members/order")
def update_member_order(product_id: int, group_id: int, payload: dict, _u=Depends(require_admin)):
    member_id = int(payload.get("product_id"))
    sort_order = int(payload.get("sort_order"))
    conn, cur = admin_cursor()
    try:
        cur.execute(
            "SELECT id, group_name, main_variant_id FROM product_variation_groups WHERE id=%s",
            (group_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Група не знайдено")
        # Deterministic reindex: read the full ordered member list, move the
        # requested member to the target position and rewrite contiguous
        # sort_order values (0..n-1). This avoids duplicate positions that a
        # single-row update would produce, keeping list ordering stable for
        # clients.
        cur.execute(
            "SELECT product_id FROM product_variation_group_members "
            "WHERE group_id=%s ORDER BY sort_order, product_id",
            (group_id,),
        )
        ordered = [r["product_id"] for r in cur.fetchall()]
        if member_id not in ordered:
            raise HTTPException(status_code=400, detail="Товар не входить до групи")
        ordered.remove(member_id)
        target = max(0, min(sort_order, len(ordered)))
        ordered.insert(target, member_id)
        for idx, pid in enumerate(ordered):
            cur.execute(
                "UPDATE product_variation_group_members "
                "SET sort_order=%s, updated_at=NOW() WHERE group_id=%s AND product_id=%s",
                (idx, group_id, pid),
            )
        cur.execute(
            "UPDATE product_variation_groups SET updated_at=NOW() WHERE id=%s",
            (group_id,),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()








@router.post("/products/{product_id}/images/upload")
async def upload_image(
    product_id: int,
    file: UploadFile = File(...),
    user: dict = Depends(require_admin),
):
    """Upload an image, register it in the Media Library and attach to product."""
    from app.api.admin.media import detect_mime, save_upload

    body = await file.read()
    if len(body) > 10 * 1024 * 1024:
        raise HTTPException(400, "Файл завеликий (макс. 10 MB)")
    mime = detect_mime(body)
    if not mime:
        raise HTTPException(400, "Дозволено лише JPG, PNG, WEBP або GIF зображення")

    # Creates media_files record + physical file (shared Media Library entry)
    media = save_upload(body, mime)

    conn, cur = admin_cursor()
    try:
        _get_or_404(cur, product_id)
        cur.execute("SELECT MAX(sort_order) FROM product_images WHERE product_id=%s", (product_id,))
        max_order = (cur.fetchone()["max"] or 0)
        cur.execute("SELECT COUNT(*) AS cnt FROM product_images WHERE product_id=%s AND is_primary=true", (product_id,))
        has_primary = cur.fetchone()["cnt"] > 0
        cur.execute(
            "INSERT INTO product_images (product_id, url, sort_order, is_primary, media_id) "
            "VALUES (%s,%s,%s,%s,%s) RETURNING id",
            (product_id, media["url"], max_order + 1, not has_primary, media["id"]),
        )
        img_id = cur.fetchone()["id"]
        return {"ok": True, "id": img_id, "media_id": media["id"], "url": media["url"]}
    finally:
        conn.close()


# ---- Review moderation ----


@router.get("/products/{product_id}/reviews")
def rv_list(product_id: int, _u=Depends(require_admin)):
    con = _ed_conn(); cur = con.cursor()
    cur.execute(
        "SELECT id, product_id, user_id, author_name, author_email, rating, content, status, created_at, updated_at "
        "FROM product_reviews WHERE product_id=%s ORDER BY created_at DESC LIMIT 500", (product_id,))
    items = _rows_dict(cur); cur.close(); con.close()
    return {"items": items}


@router.put("/products/{product_id}/reviews/{review_id}/moderate")
def rv_moderate(product_id: int, review_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    status = payload.get("status", "").strip()
    if status not in ("published", "pending", "hidden"):
        raise HTTPException(400, "Невірний статус")
    con = _ed_conn(); cur = con.cursor()
    cur.execute("UPDATE product_reviews SET status=%s, updated_at=NOW() WHERE id=%s AND product_id=%s", (status, review_id, product_id))
    cur.close(); con.close()
    return {"ok": True}


@router.put("/products/{product_id}/reviews/{review_id}")
def rv_update(product_id: int, review_id: int, payload: dict = _Body(...), _u=Depends(require_admin)):
    allowed = {"author_name", "author_email", "rating", "content", "status"}
    sets, params = [], []
    for key in allowed:
        val = payload.get(key)
        if val is not None:
            sets.append(f"{key}=%s"); params.append(val)
    if not sets:
        return {"ok": True}
    params.extend([review_id, product_id])
    con = _ed_conn(); cur = con.cursor()
    cur.execute(f"UPDATE product_reviews SET {', '.join(sets)}, updated_at=NOW() WHERE id=%s AND product_id=%s", params)
    cur.close(); con.close()
    return {"ok": True}


# ---- Storefront reviews API (no auth required) ----


@router.post("/products/{product_id}/storefront-reviews")
def storefront_create_review(product_id: int, payload: dict = FBody(...)):
    rating = payload.get("rating")
    text = (payload.get("content") or payload.get("text") or "").strip()
    user_id = payload.get("user_id")
    if not rating or not isinstance(rating, int) or rating < 1 or rating > 5:
        raise HTTPException(400, "Оцінка має бути від 1 до 5")
    if not text:
        raise HTTPException(400, "Текст відгуку обов'язковий")
    if not user_id:
        raise HTTPException(400, "Необхідна автентифікація")
    con = _ed_conn(); cur = con.cursor()
    _get_or_404(cur, product_id)
    cur.execute("SELECT full_name, email FROM users WHERE id=%s", (user_id,))
    u = cur.fetchone()
    if not u:
        raise HTTPException(400, "Користувача не знайдено")
    cur.execute(
        "INSERT INTO product_reviews (product_id, user_id, author_name, author_email, rating, content, status, created_at, updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,'pending',NOW(),NOW()) RETURNING id",
        (product_id, user_id, u["full_name"], u["email"] or "", rating, text))
    rid = cur.fetchone()[0]
    cur.close(); con.close()
    return {"ok": True, "id": rid, "status": "pending"}


@router.get("/products/{product_id}/storefront-reviews")
def storefront_list_reviews(product_id: int):
    con = _ed_conn(); cur = con.cursor()
    cur.execute(
        "SELECT id, author_name, rating, content, created_at FROM product_reviews "
        "WHERE product_id=%s AND status='published' ORDER BY created_at DESC LIMIT 200", (product_id,))
    items = _rows_dict(cur); cur.close(); con.close()
    return {"items": items, "count": len(items)}
    cur.close()
    con.close()
    return {"ok": True, "count": len(rows)}
