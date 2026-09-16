"""
Product persistence layer for supplier importers.

Takes NormalizedProduct objects from IT-Link or DC-Link importers and
persists them to PostgreSQL (categories, attributes, values, products,
images). This replaces the old CSV->WooCommerce bridge.

Progress is reported via the job callback so the Admin UI can poll it.
"""

import json
import re
from datetime import datetime
from typing import Callable, List, Optional, Tuple

import psycopg2
import psycopg2.extras

from app.core.db_connect import DB

from app.imports.brand_normalizer import normalize_brand
from app.imports.brand_resolver import BrandResolver, BrandSource, BrandConfidence

import logging
logger = logging.getLogger("imports.import_runner")


# Safety threshold: if the current feed contains fewer products than this
# fraction of the previously active product count, skip missing-product
# reconciliation.  This prevents a truncated/incomplete feed from hiding
# thousands of valid products.
MINIMUM_FEED_RATIO = 0.5

ProgressFn = Callable[[str, int, int, int, int, int, int, str], None]


# ── Persist batch size (DB transaction batch, NOT progress cadence) ─────────
# Semantic: how many products share one DB connection/transaction before
# COMMIT.  Error isolation is per-product via SAVEPOINT (see persist_batch),
# so one bad product rolls back only itself, never the whole batch.
#
# DC-Link historically runs safely with 1000 (API list pagination
# PRODUCTS_LIMIT=1000 in dclink.py; content batches of 500).  Other suppliers
# keep smaller batches until measured — do NOT assume 1000 is safe for all.
PERSIST_BATCH_SIZE_DEFAULT = 1000
PERSIST_BATCH_SIZES = {
    "dclink": 1000,
    "itlink": 200,
    "brain": 100,
}


def get_persist_batch_size(supplier_code: str) -> int:
    """Return the DB persist batch size for a supplier code.

    Falls back to PERSIST_BATCH_SIZE_DEFAULT for unknown codes.
    """
    if not supplier_code:
        return PERSIST_BATCH_SIZE_DEFAULT
    return PERSIST_BATCH_SIZES.get(supplier_code.lower(), PERSIST_BATCH_SIZE_DEFAULT)


def _slugify(text: str) -> str:
    _T = str.maketrans({
        '\u0430': 'a', '\u0431': 'b', '\u0432': 'v', '\u0433': 'h', '\u0491': 'g',
        '\u0434': 'd', '\u0435': 'e', '\u0454': 'ie', '\u0436': 'zh', '\u0437': 'z',
        '\u0438': 'y', '\u0456': 'i', '\u0457': 'i', '\u0439': 'i', '\u043a': 'k',
        '\u043b': 'l', '\u043c': 'm', '\u043d': 'n', '\u043e': 'o', '\u043f': 'p',
        '\u0440': 'r', '\u0441': 's', '\u0442': 't', '\u0443': 'u', '\u0444': 'f',
        '\u0445': 'kh', '\u0446': 'ts', '\u0447': 'ch', '\u0448': 'sh', '\u0449': 'shch',
        '\u044c': '', '\u044e': 'iu', '\u044f': 'ia', "'": '', '\u2019': '',
        '\u044b': 'y', '\u044d': 'e', '\u044a': '', '\u0451': 'e',
    })
    s = text.strip().lower().translate(_T)
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return s[:120] or 'product'


def _row_id(row):
    """Extract ``id`` from a fetched row regardless of cursor type.

    The batch persist path uses ``RealDictCursor`` (dict rows), while
    legacy standalone helpers use a plain tuple cursor.  Indexing a
    ``RealDictRow`` with ``row[0]`` raises ``KeyError(0)`` — this helper
    keeps both paths working with identical business SQL.
    """
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get("id")
    return row[0]


def _normalize_category_name(name: str) -> str:
    """Normalize a category name for duplicate-safe lookup."""
    import unicodedata
    return unicodedata.normalize('NFKC', name.strip()).lower()


def _unique_slug(cur, base: str, table: str, column: str = 'slug') -> str:
    slug = base
    i = 2
    while True:
        cur.execute(f'SELECT 1 FROM {table} WHERE {column} = %s', (slug,))
        if not cur.fetchone():
            return slug
        slug = f'{base}-{i}'
        i += 1


class ImportRunner:
    """
    Orchestrates persistence of a parsed supplier feed into PostgreSQL.
    """

    def __init__(self, supplier_id: int, supplier_code: str,
                 progress_cb=None, mark_removed_products: bool = True,
                 image_storage_mode: str = "supplier_url",
                 persist_batch_size: int = None):
        self.supplier_id = supplier_id
        self.supplier_code = supplier_code
        self.progress_cb = progress_cb
        self.mark_removed = mark_removed_products
        self.image_storage_mode = image_storage_mode  # "supplier_url" or "local"
        self.persist_batch_size = (
            persist_batch_size
            if persist_batch_size is not None
            else get_persist_batch_size(supplier_code)
        )
        self.total = 0
        self.processed = 0
        self.created = 0
        self.updated = 0
        self.skipped = 0
        self.failed = 0
        self.new_skus: set = set()
        self.warnings: list = []
        self.errors: list = []
        # Brand resolution tracking
        self.brands_resolved = 0
        self.brands_preserved = 0
        self.brands_unresolved = 0
        self.unresolved_brands: dict = {}  # brand_name -> count
        # Reusable brand resolver (loads cache once)
        self._brand_resolver = None
        # ── Per-run in-memory caches (valid only inside one import run:
        # same supplier, same transaction visibility — never shared across
        # suppliers or runs).  They only avoid re-SELECTing rows this run
        # has already seen; business SQL is unchanged.
        self._cat_cache: dict = {}    # normalized name -> category id
        self._attr_cache: dict = {}   # lower name -> attribute id
        self._attr_val_cache: dict = {}  # (attr_id, lower value) -> value id
        self._product_slug_cache: set = set()  # slugs minted this run

    def _progress(self, stage: str, message: str = ''):
        if self.progress_cb:
            self.progress_cb(stage, self.total, self.processed,
                             self.created, self.updated, self.skipped,
                             self.failed, message)


    @property
    def brand_resolver(self) -> BrandResolver:
        """Lazy-load brand resolver."""
        if self._brand_resolver is None:
            self._brand_resolver = BrandResolver(auto_create_brands=False)
        return self._brand_resolver

    def initialize(self):
        self._progress('initializing', '\u0406\u043d\u0456\u0446\u0456\u0430\u043b\u0456\u0437\u0430\u0446\u0456\u044f \u0456\u043c\u043f\u043e\u0440\u0442\u0443')

    def finalize(self):
        if not self.mark_removed:
            self._progress('finalizing', '\u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u043d\u044f')
            return
        conn = psycopg2.connect(DB)
        cur = conn.cursor()
        hidden = 0
        try:
            skus = list(self.new_skus)
            if not skus:
                return

            # Safety check: detect suspiciously small feeds
            cur.execute(
                "SELECT count(*) FROM products "
                "WHERE supplier_id=%s AND status='PUBLISHED' "
                "AND supplier_sku IS NOT NULL AND supplier_sku!=''",
                (self.supplier_id,),
            )
            previous_active = cur.fetchone()[0]
            feed_count = len(skus)
            if previous_active > 0 and feed_count < previous_active * MINIMUM_FEED_RATIO:
                msg = (
                    f"\u041f\u0440\u043e\u043f\u0443\u0449\u0435\u043d\u043e \u043f\u0440\u0438\u0445\u043e\u0432\u0443\u0432\u0430\u043d\u043d\u044f \u0442\u043e\u0432\u0430\u0440\u0456\u0432, \u0432\u0456\u0434\u0441\u0443\u0442\u043d\u0456\u0445 \u0443 \u0444\u0456\u0434\u0456: "
                    f"\u043f\u043e\u0442\u043e\u0447\u043d\u0438\u0439 \u0444\u0456\u0434 \u043c\u0456\u0441\u0442\u0438\u0442\u044c {feed_count} \u0442\u043e\u0432\u0430\u0440\u0456\u0432, "
                    f"\u043f\u043e\u043f\u0435\u0440\u0435\u0434\u043d\u0456\u0439 \u0443\u0441\u043f\u0456\u0448\u043d\u0438\u0439 \u0456\u043c\u043f\u043e\u0440\u0442 \u043c\u0430\u0432 {previous_active}. "
                    f"\u041f\u043e\u0440\u0456\u0433: {MINIMUM_FEED_RATIO*100:.0f}%. \u0422\u043e\u0432\u0430\u0440\u0438 \u043d\u0435 \u043f\u0440\u0438\u0445\u043e\u0432\u0430\u043d\u043e."
                )
                self.warnings.append(msg)
                self._progress('finalizing', msg)
                return

            self._progress('finalizing', '\u041f\u0440\u0438\u0445\u043e\u0432\u0443\u0432\u0430\u043d\u043d\u044f \u0442\u043e\u0432\u0430\u0440\u0456\u0432, \u0432\u0456\u0434\u0441\u0443\u0442\u043d\u0456\u0445 \u0443 \u0444\u0456\u0434\u0456')
            cur.execute(
                """UPDATE products SET status='HIDDEN', is_visible=FALSE, is_active=FALSE,
                           updated_at=NOW()
                   WHERE supplier_id=%s AND status!='HIDDEN'
                     AND supplier_sku IS NOT NULL AND supplier_sku!=''
                     AND supplier_sku != ALL(%s::text[])""",
                (self.supplier_id, skus),
            )
            hidden = cur.rowcount
            conn.commit()
        finally:
            conn.close()
        if hidden:
            self.warnings.append(f"{hidden} \u0442\u043e\u0432\u0430\u0440\u0456\u0432 \u043f\u0440\u0438\u0445\u043e\u0432\u0430\u043d\u043e, \u0432\u0456\u0434\u0441\u0443\u0442\u043d\u0456 \u0443 \u0444\u0456\u0434\u0456")
        self._progress('finalizing', f'{hidden} \u0442\u043e\u0432\u0430\u0440\u0456\u0432 \u043f\u0440\u0438\u0445\u043e\u0432\u0430\u043d\u043e')

    def create_category(self, name: str, cur=None):
        """Resolve-or-create a catalog category by name.

        When ``cur`` is provided the operation runs inside the caller's
        (ImportRunner batch) transaction: NO connect/commit/close here.
        Without ``cur`` (legacy/external callers, tests) it opens its own
        short-lived connection, preserving the old behaviour exactly.
        Per-run in-memory cache avoids re-SELECTing names seen this run.
        """
        if cur is None:
            conn = psycopg2.connect(DB)
            try:
                cur = conn.cursor()
                result = self._create_category_tx(cur, name)
                conn.commit()
                return result
            finally:
                conn.close()
        return self._create_category_tx(cur, name)

    def _create_category_tx(self, cur, name: str):
        # Normalized exact match to prevent Unicode-variant duplicates
        normalized = _normalize_category_name(name)
        cached = self._cat_cache.get(normalized)
        if cached is not None:
            return cached
        cur.execute('SELECT id FROM categories WHERE LOWER(TRIM(name)) = %s ORDER BY id',
                    (normalized,))
        row = cur.fetchone()
        if row:
            self._cat_cache[normalized] = _row_id(row)
            return _row_id(row)
        slug = _unique_slug(cur, _slugify(name), 'categories')
        cur.execute(
            """INSERT INTO categories (name, slug, is_active, sort_order,
                                      created_at, updated_at)
               VALUES (%s, %s, TRUE, 0, NOW(), NOW())
               ON CONFLICT (slug) DO NOTHING RETURNING id""",
            (name, slug),
        )
        row = cur.fetchone()
        if row:
            self._cat_cache[normalized] = _row_id(row)
            return _row_id(row)
        cur.execute('SELECT id FROM categories WHERE slug = %s', (slug,))
        row = cur.fetchone()
        result = _row_id(row) if row else None
        if result is not None:
            self._cat_cache[normalized] = result
        return result

    def create_attribute(self, name: str, cur=None):
        """Resolve-or-create a catalog attribute.

        Same transaction contract as create_category(): with ``cur`` it runs
        inside the runner batch transaction (no connect/commit/close);
        without ``cur`` it keeps the legacy standalone behaviour.
        """
        if cur is None:
            conn = psycopg2.connect(DB)
            try:
                cur = conn.cursor()
                result = self._create_attribute_tx(cur, name)
                conn.commit()
                return result
            finally:
                conn.close()
        return self._create_attribute_tx(cur, name)

    def _create_attribute_tx(self, cur, name: str):
        # Case-insensitive lookup to avoid duplicates with different casing
        key = name.strip().lower()
        cached = self._attr_cache.get(key)
        if cached is not None:
            return cached
        cur.execute('SELECT id FROM attributes WHERE LOWER(TRIM(name)) = %s',
                    (key,))
        row = cur.fetchone()
        if row:
            self._attr_cache[key] = _row_id(row)
            return _row_id(row)
        slug = _unique_slug(cur, _slugify(name), 'attributes')
        cur.execute(
            """INSERT INTO attributes (name, slug, is_filterable,
                                      sort_order, created_at, updated_at)
               VALUES (%s, %s, FALSE, 0, NOW(), NOW())
               ON CONFLICT (slug) DO NOTHING RETURNING id""",
            (name, slug),
        )
        row = cur.fetchone()
        if row:
            self._attr_cache[key] = _row_id(row)
            return _row_id(row)
        cur.execute('SELECT id FROM attributes WHERE slug = %s', (slug,))
        row = cur.fetchone()
        result = _row_id(row) if row else None
        if result is not None:
            self._attr_cache[key] = result
        return result

    def create_attribute_value(self, attr_id: int, value: str, cur=None):
        """Resolve-or-create an attribute value.

        Same transaction contract as create_category()/create_attribute().
        """
        if cur is None:
            conn = psycopg2.connect(DB)
            try:
                cur = conn.cursor()
                result = self._create_attribute_value_tx(cur, attr_id, value)
                conn.commit()
                return result
            finally:
                conn.close()
        return self._create_attribute_value_tx(cur, attr_id, value)

    def _create_attribute_value_tx(self, cur, attr_id: int, value: str):
        # Case-insensitive lookup to avoid duplicates with different casing
        key = (attr_id, value.strip().lower())
        cached = self._attr_val_cache.get(key)
        if cached is not None:
            return cached
        cur.execute(
            'SELECT id FROM attribute_values WHERE attribute_id=%s AND LOWER(TRIM(value)) = %s',
            (attr_id, key[1]),
        )
        row = cur.fetchone()
        if row:
            self._attr_val_cache[key] = _row_id(row)
            return _row_id(row)
        slug = _unique_slug(cur, _slugify(value), 'attribute_values')
        cur.execute(
            """INSERT INTO attribute_values (attribute_id, value, slug, sort,
                                            is_active, created_at, updated_at)
               VALUES (%s, %s, %s, 0, TRUE, NOW(), NOW()) RETURNING id""",
            (attr_id, value, slug),
        )
        row = cur.fetchone()
        if row:
            self._attr_val_cache[key] = _row_id(row)
            return _row_id(row)
        return None

    # ----------------------------------------------------------------
    # Brand resolution helpers
    # ----------------------------------------------------------------

    def _resolve_brand(self, cur, prod, existing_brand_id: int = None) -> int:
        """Resolve brand for a product using BrandResolver.
        
        Logic:
        1. If prod.brand exists -> resolve via normalizer + resolver
        2. If resolved successfully -> use resolved brand_id
        3. If resolution fails but existing_brand_id exists -> PRESERVE existing
        4. If no brand and no existing -> NULL
        
        Returns: brand_id (int) or None
        """
        raw_brand = prod.brand.strip() if prod.brand else ''
        
        if raw_brand:
            # Normalize the brand name first
            normalized = normalize_brand(raw_brand)
            if normalized:
                # Use BrandResolver to find the canonical brand.
                # Pass the batch cursor so brand reads stay inside the
                # shared transaction (no extra connection per product).
                resolved = self.brand_resolver.resolve(
                    raw_brand=normalized,
                    source=BrandSource.VENDOR_FIELD,
                    confidence=BrandConfidence.HIGH,
                    cur=cur,
                )
                if resolved:
                    self.brands_resolved += 1
                    return resolved.id
                else:
                    # Brand normalized but not in brands table
                    self.brands_unresolved += 1
                    if normalized not in self.unresolved_brands:
                        self.unresolved_brands[normalized] = 0
                    self.unresolved_brands[normalized] += 1
                    logger.debug(
                        f"Brand '{raw_brand}' normalized to '{normalized}' "
                        f"but not found in brands table"
                    )
            else:
                # Brand normalized to None (generic term, too short, etc.)
                self.brands_unresolved += 1
                if raw_brand not in self.unresolved_brands:
                    self.unresolved_brands[raw_brand] = 0
                self.unresolved_brands[raw_brand] += 1
                logger.debug(f"Brand '{raw_brand}' was rejected by normalizer")
        
        # Fallback: preserve existing brand if available
        if existing_brand_id:
            self.brands_preserved += 1
            return existing_brand_id
        
        return None

    def get_brand_stats(self) -> dict:
        """Return brand resolution statistics."""
        return {
            'resolved': self.brands_resolved,
            'preserved': self.brands_preserved,
            'unresolved': self.brands_unresolved,
            'unresolved_brands': dict(self.unresolved_brands),
        }

    def persist_batch(self, products) -> list:
        """Persist products sharing ONE connection/transaction.

        Shape: BEGIN; SAVEPOINT per product; COMMIT at batch end.
        Failed product -> ROLLBACK TO SAVEPOINT, rest unaffected.
        """
        items = [p for p in (products or []) if p is not None]
        if not items:
            return []
        out = []
        conn = psycopg2.connect(DB)
        try:
            conn.autocommit = False
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            try:
                self.brand_resolver._load_brand_cache(cur)
            except Exception:
                pass
            done = 0
            for idx, prod in enumerate(items):
                sp = f'batch_product_{idx}'
                cur.execute(f'SAVEPOINT {sp}')
                try:
                    res = self._persist_product_tx(cur, prod)
                    cur.execute(f'RELEASE SAVEPOINT {sp}')
                    out.append(res)
                except Exception as e:
                    try:
                        cur.execute(f'ROLLBACK TO SAVEPOINT {sp}')
                        cur.execute(f'RELEASE SAVEPOINT {sp}')
                    except Exception:
                        pass
                    self.failed += 1
                    try:
                        self.errors.append(f'{prod.sku or prod.supplier_sku}: {e}')
                    except Exception:
                        self.errors.append(f'product #{idx}: {e}')
                    out.append(('error', 0))
                done += 1
                if done >= (self.persist_batch_size or 1000):
                    conn.commit()
                    done = 0
            if done:
                conn.commit()
            return out
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def persist_product(self, prod):
        """Persist one NormalizedProduct. Returns ('created'|'updated'|'error', id)."""
        conn = psycopg2.connect(DB)
        try:
            conn.autocommit = False
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            try:
                res = self._persist_product_tx(cur, prod)
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    pass
                self.failed += 1
                self.errors.append(f'{prod.sku or prod.supplier_sku}: {e}')
                return ('error', 0)
            conn.commit()
            return res
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _persist_product_tx(self, cur, prod):
        """Core persist logic inside caller-owned transaction (no commit here)."""
        # Validate product name — guard against attribute name leaking into product name
        prod_name = (prod.name or "").strip()
        if not prod_name:
            self.warnings.append(f"Empty product name for SKU {prod.sku or prod.supplier_sku} — skipping")
            self.skipped += 1
            return ('skipped', 0)
        if len(prod_name) < 3:
            self.warnings.append(f"Unusually short product name '{prod_name}' for SKU {prod.sku or prod.supplier_sku}")

        # Resolve category path
        category_ids = []
        if prod.category_path:
            for part in ([c.strip() for c in prod.category_path.split('>')]):
                cid = self.create_category(part, cur)
                if cid:
                    category_ids.append(cid)

        # Check for existing product and its current brand
        existing_brand_id = None
        existing_id = None
        if prod.supplier_sku:
            cur.execute(
                'SELECT id, brand_id FROM products WHERE supplier_id=%s AND supplier_sku=%s',
                (self.supplier_id, prod.supplier_sku),
            )
            row = cur.fetchone()
            if row:
                existing_id = row['id']
                existing_brand_id = row['brand_id']

        # Resolve brand using BrandResolver (preserves existing if needed)
        brand_id = self._resolve_brand(cur, prod, existing_brand_id)

        slug = _unique_slug(cur, _slugify(prod.name or 'product'), 'products')

        stock_status = 'in_stock' if prod.in_stock else 'out_of_stock'
        short_desc = getattr(prod, 'short_description', '') or ''

        if existing_id:
            self._update_product(cur, prod, existing_id, slug, brand_id,
                                 stock_status, short_desc, category_ids)
            self.updated += 1
            self.new_skus.add(prod.supplier_sku)
            return ('updated', existing_id)

        return self._insert_product(cur, prod, slug, brand_id, stock_status,
                                    short_desc, category_ids)

    def _update_product(self, cur, prod, existing_id, slug, brand_id,
                        stock_status, short_desc, category_ids):
        cur.execute(
            """UPDATE products SET name=%s, slug=%s, description=%s,
                      short_description=%s, price=%s, old_price=%s,
                      stock_status=%s, is_active=TRUE, is_visible=TRUE,
                      status='PUBLISHED', brand_id=%s,
                      seo_title=%s, seo_description=%s, focus_keyphrase=%s,
                      imported_at=NOW(), updated_at=NOW()
               WHERE id=%s""",
            (prod.name, slug, prod.description, short_desc,
             prod.price, prod.old_price, stock_status,
             brand_id, prod.seo_title, prod.seo_description,
             prod.focus_keyphrase, existing_id),
        )
        if category_ids:
            cur.execute('DELETE FROM product_categories WHERE product_id=%s', (existing_id,))
            for cid in category_ids:
                cur.execute(
                    'INSERT INTO product_categories (product_id, category_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                    (existing_id, cid),
                )
        self._upsert_attributes(cur, existing_id, prod.attributes)
        self._upsert_images(cur, existing_id, prod.images)

    def _insert_product(self, cur, prod, slug, brand_id, stock_status,
                        short_desc, category_ids):
        cur.execute(
            """INSERT INTO products
               (supplier_id, supplier_sku, sku, name, slug,
                description, short_description, brand_id,
                price, old_price, currency, stock_status, stock_qty,
                is_active, is_visible,
                status, seo_title, seo_description, focus_keyphrase,
                imported_at, created_at, updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'UAH',%s,0,TRUE,TRUE,
                       'PUBLISHED',%s,%s,%s,NOW(),NOW(),NOW())
               RETURNING id""",
            (self.supplier_id, prod.supplier_sku, prod.sku or '', prod.name, slug,
             prod.description, short_desc, brand_id,
             prod.price, prod.old_price, stock_status,
             prod.seo_title, prod.seo_description, prod.focus_keyphrase),
        )
        row = cur.fetchone()
        new_id = row['id']
        for cid in category_ids:
            cur.execute(
                'INSERT INTO product_categories (product_id, category_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                (new_id, cid),
            )
        self._upsert_attributes(cur, new_id, prod.attributes)
        self._upsert_images(cur, new_id, prod.images)
        self.created += 1
        self.new_skus.add(prod.supplier_sku)
        return ('created', new_id)

    def _upsert_attributes(self, cur, product_id, attributes):
        if not attributes:
            return
        cur.execute('DELETE FROM product_attributes WHERE product_id=%s', (product_id,))
        for attr_name, attr_value in attributes:
            a_id = self.create_attribute(attr_name, cur)
            if a_id:
                av_id = self.create_attribute_value(a_id, attr_value, cur)
                cur.execute(
                    """INSERT INTO product_attributes
                       (product_id, attribute_id, attribute_value_id, value_text, created_at, updated_at)
                       VALUES (%s,%s,%s,%s,NOW(),NOW())""",
                    (product_id, a_id, av_id, attr_value),
                )

    def _upsert_images(self, cur, product_id, images):
        if not images:
            return

        # Collect URLs to import (strip whitespace, filter empty)
        urls_to_import = []
        for img_url in images:
            if img_url and img_url.strip():
                urls_to_import.append(img_url.strip())

        if not urls_to_import:
            return

        # Step 1: DELETE all existing supplier images for this product.
        # This removes old URLs so INSERT can safely add the new set.
        # Manual images (is_supplier_image=FALSE) are NEVER deleted.
        cur.execute(
            "DELETE FROM product_images WHERE product_id = %s AND is_supplier_image = TRUE",
            (product_id,),
        )

        # Step 2: For each URL in the feed, INSERT a new image row.
        for i, url in enumerate(urls_to_import):
            media_id = None
            if self.image_storage_mode == "local" and (url.startswith("http://") or url.startswith("https://")):
                from app.imports.image_helper import download_supplier_image
                result = download_supplier_image(url, cur)
                if result:
                    url = result["url"]
                    media_id = result["media_id"]
                else:
                    self.warnings.append(f"Не вдалося завантажити зображення: {url}")
                    # Fall back to storing the supplier URL so the product
                    # still has an image reference

            cur.execute(
                """INSERT INTO product_images (product_id, url, media_id, is_primary,
                                               sort_order, is_supplier_image, is_suppressed,
                                               created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,TRUE,FALSE,NOW(),NOW())""",
                (product_id, url, media_id, i == 0, i),
            )
