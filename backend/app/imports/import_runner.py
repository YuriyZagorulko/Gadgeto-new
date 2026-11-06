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
from typing import Callable, List, Optional, Set, Tuple

import psycopg2
import psycopg2.extras

from app.core.db_connect import DB

from app.imports.brand_normalizer import normalize_brand
from app.imports.brand_resolver import BrandResolver, BrandSource, BrandConfidence
from app.utils.slugify import slugify
from app.services.product_slug import resolve_product_slug_for_import
from app.services.seo import generate_product_seo

import logging
logger = logging.getLogger("imports.import_runner")


# Canonical visible out-of-stock state for SKUs absent from a successfully
# processed price list.  Size is irrelevant: a smaller successful feed is
# still the source of truth.  Another supplier's still-live offer blocks the
# product-row change so one supplier going silent does not wipe confirmed
# stock from another.
# complete feed.  Another supplier's still-live offer blocks the product-row
# change: one supplier going silent must not wipe confirmed stock from another.
PRODUCT_ABSENCE_SQL = """
    UPDATE products
       SET stock_qty = 0,
           stock_status = 'out_of_stock',
           is_active = TRUE,
           is_visible = TRUE,
           status = 'PUBLISHED',
           updated_at = NOW()
     WHERE supplier_id = %s
       AND supplier_sku IS NOT NULL AND supplier_sku != ''
       AND supplier_sku != ALL(%s::text[])
       AND NOT EXISTS (
             SELECT 1
               FROM supplier_products other_offer
              WHERE other_offer.product_id = products.id
                AND other_offer.supplier_id <> products.supplier_id
                AND other_offer.is_removed_from_feed IS NOT TRUE
                AND COALESCE(other_offer.last_stock, 0) > 0
           )
       AND (stock_qty <> 0
            OR stock_status <> 'out_of_stock'
            OR NOT is_active
            OR NOT is_visible
            OR status <> 'PUBLISHED')
"""

# The absent supplier's own offer is marked removed.  last_seen_at stays the
# last time the SKU was actually present.  last_stock stays the last observed
# availability signal (boolean suppliers store 1/0, not a unit count).
SUPPLIER_OFFER_ABSENCE_SQL = """
    UPDATE supplier_products
       SET is_removed_from_feed = TRUE,
           updated_at = NOW()
     WHERE supplier_id = %s
       AND supplier_sku IS NOT NULL AND supplier_sku != ''
       AND supplier_sku != ALL(%s::text[])
       AND is_removed_from_feed IS NOT TRUE
"""

ProgressFn = Callable[[str, int, int, int, int, int, int, str], None]


# ── Supplier snapshot / manual-override layer (migration 050) ─────────────
# Protected content fields: products.<field> is the effective value,
# products.<field>_manual marks a manual override, supplier_products.<field>
# is the last supplier snapshot. Import always refreshes the snapshot and
# writes products.<field> only when the manual flag is FALSE.
# Scope: content fields only — categories, attributes, images, price and
# stock behavior are intentionally untouched.
PROTECTED_FIELDS = (
    "name",
    "description",
    "short_description",
    "seo_title",
    "seo_description",
    "focus_keyphrase",
)

# Allowlist for the DELETE /products/{id}/overrides/{field} endpoint.
# (Duplicated in product_editor.py to avoid an import cycle.)
OVERRIDABLE_FIELDS = frozenset(PROTECTED_FIELDS)


def _snapshot_columns(cur) -> set:
    """Return available supplier_products snapshot columns (050-safe).

    The 050 migration adds the columns; on DBs where it is not applied
    yet the import must keep working (snapshot part is skipped).
    """
    try:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='supplier_products'"
        )
        return {r["column_name"] for r in cur.fetchall()}
    except Exception:
        return set()


def _manual_flags(cur) -> set:
    """Return available products.<field>_manual flag columns (050-safe)."""
    try:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='products' AND column_name LIKE '%_manual'"
        )
        return {r["column_name"] for r in cur.fetchall()}
    except Exception:
        return set()


def _supplier_source_key(row, default=None):
    """Normalized supplier URL for matching (``path`` or ``media_files.source_url``)."""
    path = _row_get(row, "path")
    if path and str(path).strip():
        return str(path).strip()
    src = _row_get(row, "media_source_url")
    if src and str(src).strip():
        return str(src).strip()
    return default


def _is_local_image_row(row) -> bool:
    if _row_get(row, "media_id"):
        return True
    url = (_row_get(row, "url") or "").strip()
    return url.startswith("/media/")


def _would_downgrade_local_row(row, stored_url, media_id) -> bool:
    """True if applying (stored_url, media_id) would replace a working local image."""
    if not _is_local_image_row(row):
        return False
    if media_id is not None:
        return False
    su = (stored_url or "").strip()
    return su.startswith("http://") or su.startswith("https://")


def _row_get(row, key, default=None):
    """Read a column from a cursor row (dict- or sequence-cursor safe)."""
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


# ── Supplier image URL normalization ────────────────────────────────────
# ERC still publishes its catalogue images on the legacy
# ``http://www.erc.ua`` origin: it answers 301 and, on the HTTPS storefront,
# every such URL is blocked as mixed content.  ``https://service-fw.erc.ua``
# serves byte-identical files under the same ``/i/goods/...`` paths (verified
# 80/80 real catalogue URLs), so only the origin changes.
#
# The match is anchored on the exact origin plus a trailing slash, so a
# lookalike host such as ``http://www.erc.ua.evil.example/`` is never
# rewritten.  Unknown hosts, paths and query strings pass through untouched.
_IMAGE_HOST_MAP = {
    "http://www.erc.ua": "https://service-fw.erc.ua",
}


def _normalize_supplier_image_url(url: str) -> str:
    """Rewrite a known legacy supplier image origin to its current HTTPS one."""
    for legacy, current in _IMAGE_HOST_MAP.items():
        if url.startswith(legacy + "/"):
            return current + url[len(legacy):]
    return url


def _feed_content(prod) -> dict:
    """Extract protected content fields present in a NormalizedProduct.

    Legacy importers (itlink) have no short_description attribute — the
    key is simply absent so neither snapshot nor effective value is
    touched for that field.
    """
    out = {
        "name": getattr(prod, "name", None),
        "description": getattr(prod, "description", None),
        "seo_title": getattr(prod, "seo_title", "") or None,
        "seo_description": getattr(prod, "seo_description", "") or None,
        "focus_keyphrase": getattr(prod, "focus_keyphrase", "") or None,
    }
    if hasattr(prod, "short_description"):
        out["short_description"] = prod.short_description
    return out


def _snapshot_payload(prod) -> dict:
    """Return optional source-ledger fields without changing legacy DTOs."""
    out: dict = {}
    raw_json = getattr(prod, "raw_json", None)
    if raw_json is not None:
        out["raw_json"] = json.dumps(
            raw_json, ensure_ascii=False, default=str,
        )
    return out


PURCHASE_COST_COLUMN_NAMES = (
    "purchase_cost_usd",
    "source_purchase_amount",
    "source_purchase_currency",
    "purchase_usd_rate",
    "purchase_cost_recorded_at",
    "purchase_cost_status",
    "purchase_cost_source",
    "purchase_cost_unconfirmed_reason",
)


def _purchase_cost_columns(cur) -> set:
    return _snapshot_columns(cur) & set(PURCHASE_COST_COLUMN_NAMES)


def _persist_supplier_purchase_cost(
    cur,
    supplier_id: int,
    supplier_sku: str,
    prod,
    job_id: Optional[int],
) -> None:
    """Update supplier_products purchase fields and append history when changed."""
    draft = getattr(prod, "purchase_cost_draft", None)
    if draft is None:
        return
    pc_cols = _purchase_cost_columns(cur)
    if not pc_cols:
        return

    cur.execute(
        """
        SELECT id, source_purchase_amount, source_purchase_currency,
               purchase_cost_usd, purchase_usd_rate, purchase_cost_status
        FROM supplier_products
        WHERE supplier_id = %s AND supplier_sku = %s
        """,
        (supplier_id, supplier_sku),
    )
    row = cur.fetchone()
    if not row:
        return
    sp_id = _row_get(row, "id")
    if sp_id is None:
        return

    from app.imports.supplier_purchase_cost import (
        infer_change_reason,
        purchase_cost_payload,
        should_write_history,
    )

    old_map = dict(row) if isinstance(row, dict) else None
    payload = purchase_cost_payload(draft)
    set_parts = []
    params: list = []
    for key, val in payload.items():
        if key in pc_cols:
            set_parts.append(f"{key} = %s")
            params.append(val)
    if not set_parts:
        return
    params.extend([supplier_id, supplier_sku])
    cur.execute(
        f"UPDATE supplier_products SET {', '.join(set_parts)}, updated_at = NOW() "
        f"WHERE supplier_id = %s AND supplier_sku = %s",
        params,
    )

    if not should_write_history(old_map, draft):
        return

    reason = infer_change_reason(old_map, draft)
    if reason == "unchanged":
        return

    cur.execute(
        """
        INSERT INTO supplier_product_purchase_cost_history (
            supplier_product_id, import_job_id, purchase_cost_usd,
            source_purchase_amount, source_purchase_currency, purchase_usd_rate,
            purchase_cost_status, change_reason, recorded_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
        """,
        (
            sp_id,
            job_id,
            draft.purchase_cost_usd,
            draft.source_purchase_amount,
            draft.source_purchase_currency,
            draft.purchase_usd_rate,
            draft.purchase_cost_status,
            reason,
        ),
    )


def _upsert_supplier_snapshot(cur, supplier_id: int, product_id: int,
                              prod, job_id: Optional[int] = None) -> None:
    """UPSERT the supplier snapshot row (always refreshed from the feed)."""
    cols = _snapshot_columns(cur)
    if not cols:
        return
    snap = {k: v for k, v in _feed_content(prod).items() if k in cols}
    raw_snapshot = _snapshot_payload(prod)
    snap.update({k: v for k, v in raw_snapshot.items() if k in cols})
    set_clause = ", ".join(f"{k}=EXCLUDED.{k}" for k in snap)
    if set_clause:
        set_clause += ", "
    set_clause += ("last_stock=EXCLUDED.last_stock, "
                   "product_id=EXCLUDED.product_id, last_seen_at=NOW(), "
                   "is_removed_from_feed=FALSE, updated_at=NOW()")
    if "last_import_job_id" in cols:
        set_clause += ", last_import_job_id=EXCLUDED.last_import_job_id"
    value_cols = ["supplier_id", "supplier_sku", "product_id",
                  *snap.keys(), "last_price", "last_stock",
                  "last_seen_at", "is_removed_from_feed"]
    value_sql = ", ".join(["%s"] * 3 + ["%s"] * len(snap)
                           + ["%s", "%s", "NOW()", "FALSE"])
    params: list = [supplier_id, prod.supplier_sku, product_id,
                    *snap.values(), prod.price, 1 if prod.in_stock else 0]
    if "last_import_job_id" in cols:
        value_cols.append("last_import_job_id")
        value_sql += ", %s"
        params.append(job_id)
    value_cols += ["created_at", "updated_at"]
    value_sql += ", NOW(), NOW()"
    cur.execute(
        f"INSERT INTO supplier_products ({', '.join(value_cols)}) "
        f"VALUES ({value_sql}) "
        f"ON CONFLICT (supplier_id, supplier_sku) DO UPDATE SET {set_clause}",
        params,
    )
    _persist_supplier_purchase_cost(
        cur, supplier_id, prod.supplier_sku, prod, job_id,
    )


def _effective_content_updates(cur, existing: dict, prod) -> dict:
    """Return products.* content updates honoring manual flags.

    Only fields whose <field>_manual flag is FALSE are included. On a
    pre-050 DB (no flag columns) behaves like the legacy import (all).
    """
    flags = _manual_flags(cur)
    pre050 = not flags  # no flag columns -> legacy behavior (update all)
    updates: dict = {}
    for field, value in _feed_content(prod).items():
        if pre050 or not existing.get(f"{field}_manual"):
            updates[field] = value
    return updates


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
    "erc": 100,
}


def get_persist_batch_size(supplier_code: str) -> int:
    """Return the DB persist batch size for a supplier code.

    Falls back to PERSIST_BATCH_SIZE_DEFAULT for unknown codes.
    """
    if not supplier_code:
        return PERSIST_BATCH_SIZE_DEFAULT
    return PERSIST_BATCH_SIZES.get(supplier_code.lower(), PERSIST_BATCH_SIZE_DEFAULT)


def _slugify(text: str) -> str:
    """Slug for **attributes and attribute values** only.

    NOT for products. Product slugs go through
    ``services.product_slug`` → ``utils.slugify`` (see the module docstring
    there for the ``-N`` suffix bug this replaces).

    This table is deliberately left untouched because attribute slugs are
    already stored and are matched against on every import: ``ї→i``/``й→i``
    differ from the central ``ї→yi``/``й→y``, so consolidating it would orphan
    existing attribute rows. Attribute slug normalisation is its own task.
    """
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


def _slugify_category(name: str) -> str:
    """Category slug from a supplier category name.

    Uses the single central transliterator (``app.utils.slugify``) so that
    categories created by an import follow exactly the same convention as the
    ones migrated in Phase 2. Products and categories deliberately keep separate
    entry points: products have an extra 120-char cap, a SKU fallback and a
    preserve-on-update rule (see ``services.product_slug``), while a category
    slug is only ever generated once.
    """
    return slugify(name, fallback='category')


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
                 persist_batch_size: int = None,
                 job_id: Optional[int] = None):
        self.supplier_id = supplier_id
        self.supplier_code = supplier_code
        self.progress_cb = progress_cb
        self.mark_removed = mark_removed_products
        self.image_storage_mode = image_storage_mode  # "supplier_url" or "local"
        self.job_id = job_id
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
        # SKUs actually observed in the current feed, recorded before persistence
        # so a product that is skipped or fails to persist is still recognised as
        # PRESENT at the supplier.  Availability synchronization uses this set,
        # never the set of rows we managed to write.
        self.seen_feed_skus: set = set()
        # How many SKUs this run actually observed.  Recorded for the job
        # report.  It is not a gate: a successful import syncs absence
        # regardless of this number.
        self.seen_feed_count = 0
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
        # One transaction for every catalog write of this run (offers, stock,
        # absence flags).  Committed only after the price list is fully
        # processed.  None means persist_* keeps the legacy per-batch commit,
        # which direct callers and the batch tests rely on.
        self._catalog_conn = None
        self._catalog_owns_conn = False

    def begin_catalog_transaction(self, conn=None):
        """Open the run-level catalog transaction.

        Product writes and the absence update share this transaction.  Nothing
        is visible to other sessions until ``commit_catalog_transaction``.
        A connection passed in is not closed here: rollback returns to the
        savepoint taken now, so work that session already did stays.
        """
        if self._catalog_conn is not None:
            return
        owns = conn is None
        opened = psycopg2.connect(DB) if owns else conn
        if owns:
            opened.autocommit = False
        cur = opened.cursor()
        try:
            cur.execute("SAVEPOINT gadgeto_import_catalog")
        except Exception:
            cur.close()
            if owns:
                opened.close()
            raise
        cur.close()
        self._catalog_conn = opened
        self._catalog_owns_conn = owns

    def commit_catalog_transaction(self):
        """Make this run's catalog writes durable.  Job status is not on this connection."""
        conn = self._catalog_conn
        owns = self._catalog_owns_conn
        self._catalog_conn = None
        self._catalog_owns_conn = False
        if conn is None:
            return
        try:
            conn.commit()
        finally:
            if owns:
                try:
                    conn.close()
                except Exception:
                    pass

    def rollback_catalog_transaction(self):
        """Drop every catalog write of this run.  Other sessions are untouched."""
        conn = self._catalog_conn
        owns = self._catalog_owns_conn
        self._catalog_conn = None
        self._catalog_owns_conn = False
        if conn is None:
            return
        try:
            if owns:
                conn.rollback()
            else:
                cur = conn.cursor()
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT gadgeto_import_catalog")
                finally:
                    cur.close()
        except Exception:
            if owns:
                try:
                    conn.rollback()
                except Exception:
                    pass
        finally:
            if owns:
                try:
                    conn.close()
                except Exception:
                    pass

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

    def finalize(self, feed_complete: bool = True):
        """Availability synchronization for products absent from the feed.

        The invariant
        -------------
        After a SUCCESSFUL, COMPLETE supplier price import, EVERY product of
        this supplier whose ``supplier_sku`` is not in that feed is OUT OF
        STOCK — as PUBLISHED + active + visible:

            stock_qty    = 0
            stock_status = 'out_of_stock'
            is_active    = TRUE
            is_visible   = TRUE
            status       = 'PUBLISHED'

        This holds regardless of the row's previous state.  It makes no
        difference whether the product was PUBLISHED, was HIDDEN, was inactive
        or invisible, or when it was last updated: absent from the authoritative
        feed means the supplier does not offer it, and the site must present it
        as "out of stock", not as a missing card.

        Why the status fields are restored
        ----------------------------------
        The previous implementation hid missing products
        (``status='HIDDEN', is_visible=FALSE, is_active=FALSE``), which removed
        them from every catalog listing (``catalog_new`` filters on
        ``is_active AND is_visible``).  Those rows stayed hidden forever,
        because nothing ever restored them.  ``HIDDEN`` therefore became a
        permanent tombstone rather than a temporary state, and the products could
        not come back even after the supplier relisted them in a feed that the
        truncation guard rejected, or after this fix shipped.  Setting the
        canonical visible out-of-stock state in the same UPDATE repairs both
        cases: newly missing products and already-tombstoned ones.

        What is never touched
        ---------------------
        price, categories, images, ``product_attributes``, manual content flags
        and every mapping table.  The product row is never deleted.
        ``supplier_products`` for this supplier is updated only to set
        ``is_removed_from_feed`` and ``updated_at``; ``last_seen_at`` stays the
        last time the SKU was present.  Another supplier's offer is not written.

        Failure safety
        --------------
        ``feed_complete`` is True only for an import that obtained and processed
        the whole price list.  Download, parse and page errors raise before
        this method runs, and the job is FAILED.  ``feed_complete=False``
        (cancellation, persist failures, or a price list the adapter did not
        finish) performs no absence update.  There is no size threshold and no
        comparison with a previous import: a successfully processed list is
        the source of truth even when it is much smaller than the last one.

        When a catalog transaction is open, this method does not commit.
        The caller commits once, after this update, or rolls the whole run
        back — including offer and stock writes made while products were
        processed.  Job status lives on another connection and is not part
        of that rollback.
        """
        if not self.mark_removed:
            self._progress('finalizing', '\u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u043d\u044f')
            return
        if not feed_complete:
            msg = ("\u041f\u043e\u0432\u043d\u0438\u0439 \u0444\u0456\u0434 "
                   "\u043d\u0435 \u043e\u0442\u0440\u0438\u043c\u0430\u043d\u043e \u2014 "
                   "\u043d\u0430\u044f\u0432\u043d\u0456\u0441\u0442\u044c "
                   "\u0442\u043e\u0432\u0430\u0440\u0456\u0432, \u044f\u043a\u0438\u0445 "
                   "\u043d\u0435\u043c\u0430\u0454 \u0443 \u0444\u0456\u0434\u0456, "
                   "\u043d\u0435 \u0437\u043c\u0456\u043d\u044e\u0432\u0430\u043b\u0430\u0441\u044f.")
            self.warnings.append(msg)
            self._progress('finalizing', msg)
            return
        owned = self._catalog_conn is None
        conn = psycopg2.connect(DB) if owned else self._catalog_conn
        if owned:
            conn.autocommit = False
        cur = conn.cursor()
        out_of_stock = 0
        try:
            # The ABSENCE set must be derived from what the FEED published, not
            # from what we managed to write.  ``seen_feed_skus`` is populated for
            # every product yielded by the importer — including products that are
            # later skipped (e.g. empty name) or fail to persist — so a supplier
            # product the feed still carries is never mistaken for a delisted
            # one.  ``new_skus`` remains the fallback for callers that do not
            # populate the feed-observed set (direct/legacy invocations).
            seen = self.seen_feed_skus if self.seen_feed_skus else self.new_skus
            skus = list(seen)
            self.seen_feed_count = len(skus)
            # An empty successful price list is still the source of truth:
            # ``!= ALL('{}')`` matches every SKU of this supplier.  A download
            # or parse failure never reaches this point with feed_complete.
            # ── Canonical visible out-of-stock state ─────────────────────────
            # A product absent from a COMPLETE feed is unavailable at the
            # supplier, so it is represented as PUBLISHED + visible + out of
            # stock.  stock_qty is written as 0 here because the product is
            # absent from the feed, not because every supplier reports a
            # numeric quantity.  Suppliers that only send a boolean (DC-Link)
            # still map that boolean onto in_stock for products that ARE in
            # the feed; this statement only covers SKUs the feed no longer
            # contains.
            #
            # Another supplier's live offer (is_removed_from_feed false and
            # last_stock > 0) keeps the product row available.  Manual content
            # flags are not columns of this UPDATE.
            cur.execute(PRODUCT_ABSENCE_SQL, (self.supplier_id, skus))
            out_of_stock = cur.rowcount
            cur.execute(SUPPLIER_OFFER_ABSENCE_SQL, (self.supplier_id, skus))
            # A catalog transaction commits once, together with the offer
            # updates from this run.  Committing here would publish the
            # absence change before that commit and could not be undone
            # with it.
            if owned:
                conn.commit()
        except Exception:
            if owned:
                try:
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            if owned:
                try:
                    conn.close()
                except Exception:
                    pass
            else:
                try:
                    cur.close()
                except Exception:
                    pass
        if out_of_stock:
            self.warnings.append(
                f"{out_of_stock} \u0442\u043e\u0432\u0430\u0440\u0456\u0432 "
                f"\u043f\u043e\u0437\u043d\u0430\u0447\u0435\u043d\u043e "
                f"\u044f\u043a \u00ab\u043d\u0435\u043c\u0430\u0454 "
                f"\u0443 \u043d\u0430\u044f\u0432\u043d\u043e\u0441\u0442\u0456\u00bb "
                f"(\u043f\u043e\u0441\u0442\u0430\u0447\u0430\u043b\u044c\u043d\u0438\u043a "
                f"\u0431\u0456\u043b\u044c\u0448\u0435 \u0456\u0445 "
                f"\u043d\u0435 \u043f\u0443\u0431\u043b\u0456\u043a\u0443\u0454)"
            )
        self._progress(
            'finalizing',
            f'{out_of_stock} \u0442\u043e\u0432\u0430\u0440\u0456\u0432 '
            f'\u043f\u043e\u0437\u043d\u0430\u0447\u0435\u043d\u043e '
            f'\u044f\u043a \u00ab\u043d\u0435\u043c\u0430\u0454 '
            f'\u0443 \u043d\u0430\u044f\u0432\u043d\u043e\u0441\u0442\u0456\u00bb',
        )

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
        slug = _unique_slug(cur, _slugify_category(name), 'categories')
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
        Failed product -> ROLLBACK TO SAVEPOINT, rest of the batch unaffected.

        Inside a catalog transaction the batch does not commit.  The run
        commits once after the price list is fully processed, or rolls
        every batch of this run back together.
        """
        items = [p for p in (products or []) if p is not None]
        if not items:
            return []
        out = []
        shared = self._catalog_conn is not None
        conn = self._catalog_conn if shared else psycopg2.connect(DB)
        try:
            if not shared:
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
                if not shared and done >= (self.persist_batch_size or 1000):
                    conn.commit()
                    done = 0
            if not shared and done:
                conn.commit()
            return out
        except Exception:
            if not shared:
                try:
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            try:
                cur.close()
            except Exception:
                pass
            if not shared:
                try:
                    conn.close()
                except Exception:
                    pass

    def persist_product(self, prod):
        """Persist one NormalizedProduct. Returns ('created'|'updated'|'error', id)."""
        shared = self._catalog_conn is not None
        conn = self._catalog_conn if shared else psycopg2.connect(DB)
        try:
            if not shared:
                conn.autocommit = False
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            if shared:
                cur.execute("SAVEPOINT catalog_one_product")
            try:
                res = self._persist_product_tx(cur, prod)
            except Exception as e:
                if shared:
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT catalog_one_product")
                        cur.execute("RELEASE SAVEPOINT catalog_one_product")
                    except Exception:
                        pass
                else:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                self.failed += 1
                self.errors.append(f'{prod.sku or prod.supplier_sku}: {e}')
                return ('error', 0)
            if shared:
                cur.execute("RELEASE SAVEPOINT catalog_one_product")
            else:
                conn.commit()
            return res
        finally:
            try:
                cur.close()
            except Exception:
                pass
            if not shared:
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

        # ── SEO metadata with full context ─────────────────────────────────
        # Each importer calls generate_product_seo() when it builds the
        # NormalizedProduct, which is before the category is resolved, so at
        # that point only the name and brand are known. The category and the
        # product's attributes ARE known here, so the metadata is regenerated
        # once — the generator is a pure function, so the importers' earlier
        # call is simply superseded rather than duplicated.
        #
        # This keeps an imported product byte-identical to a backfilled one
        # (scripts/backfill_product_seo.py), which a re-import would otherwise
        # undo by rewriting the description without its category and specs.
        #
        # Manual-override protection is unchanged: the values are written onto
        # `prod` and still flow through _effective_content_updates(), which
        # drops any field whose *_manual flag is TRUE.
        self._refresh_seo_metadata(cur, prod, category_ids)

        # Check for existing product and its current brand + manual flags.
        # Pre-050 DBs have no *_manual columns: fall back to the legacy
        # SELECT so the import keeps working before the migration.
        existing_brand_id = None
        existing_id = None
        existing_flags: dict = {}
        if prod.supplier_sku:
            row = None
            try:
                cur.execute(
                    'SELECT id, brand_id, slug, name_manual, description_manual, '
                    'short_description_manual, seo_title_manual, '
                    'seo_description_manual, focus_keyphrase_manual '
                    'FROM products WHERE supplier_id=%s AND supplier_sku=%s',
                    (self.supplier_id, prod.supplier_sku),
                )
                row = cur.fetchone()
            except Exception:
                cur.execute(
                    'SELECT id, brand_id, slug FROM products '
                    'WHERE supplier_id=%s AND supplier_sku=%s',
                    (self.supplier_id, prod.supplier_sku),
                )
                row = cur.fetchone()
            if row:
                try:
                    existing_flags = dict(row)
                except Exception:
                    existing_flags = {"id": _row_id(row)}
                existing_id = existing_flags.get("id")
                existing_brand_id = existing_flags.get("brand_id")

        # Resolve brand using BrandResolver (preserves existing if needed)
        brand_id = self._resolve_brand(cur, prod, existing_brand_id)

        # Slug policy (single implementation, see services/product_slug.py):
        #   CREATE -> generate from the name
        #   UPDATE -> PRESERVE the stored slug
        # The old code always regenerated and then let the product's own row
        # block its new base, which is what produced the 14,651 `-N` suffixes
        # and 13,772 url_aliases rows. `existing_flags` is None for a new
        # product, so this one call covers both branches.
        slug = resolve_product_slug_for_import(
            cur,
            existing_flags or None,
            name=prod.name,
            sku=prod.sku,
            external_id=getattr(prod, 'external_id', None) or getattr(prod, 'article', None),
            stable_key=f"{self.supplier_id}:{prod.supplier_sku or prod.sku or prod.name}",
        )

        stock_status = 'in_stock' if prod.in_stock else 'out_of_stock'
        short_desc = getattr(prod, 'short_description', '') or ''

        if existing_id:
            self._update_product(cur, prod, existing_id, slug, brand_id,
                                 stock_status, short_desc, category_ids,
                                 existing_flags)
            self.updated += 1
            self.new_skus.add(prod.supplier_sku)
            return ('updated', existing_id)

        return self._insert_product(cur, prod, slug, brand_id, stock_status,
                                    short_desc, category_ids)

    def _refresh_seo_metadata(self, cur, prod, category_ids: list) -> None:
        """Regenerate ``prod``'s SEO fields with the category and attributes.

        See the call site for why this is needed. Nothing is written to the
        database here: the values are set on the ``NormalizedProduct`` and reach
        the row through the existing ``_effective_content_updates()`` path, so
        the ``*_manual`` protection keeps working unchanged.
        """
        name = getattr(prod, "name", None) or ""
        if not name:
            return

        # Brand: prefer the resolved brands row, fall back to the feed's string
        # so a product whose brand could not be created still gets metadata.
        brand_name = ""
        brand_id = getattr(prod, "brand_id", None)
        if brand_id:
            cur.execute("SELECT name FROM brands WHERE id=%s", (brand_id,))
            row = cur.fetchone()
            if row:
                brand_name = row["name"] if isinstance(row, dict) else row[0]
        if not brand_name:
            brand_name = getattr(prod, "brand", None) or ""

        # Category path, deepest-last, from the ids just resolved.
        category_path = ""
        if category_ids:
            cur.execute(
                "SELECT name FROM categories WHERE id = ANY(%s) "
                "ORDER BY id",
                (list(category_ids),),
            )
            names = [r["name"] if isinstance(r, dict) else r[0] for r in cur.fetchall()]
            if names:
                category_path = " / ".join(n for n in names if n)

        attributes = tuple(getattr(prod, "attributes", None) or ())
        in_stock = bool(getattr(prod, "in_stock", False))

        seo = generate_product_seo(
            {
                "Name": name,
                "Brand": brand_name,
                "Category": category_path,
                "Attributes": attributes,
                "InStock": in_stock,
            }
        )
        prod.seo_title = seo.get("seo_title", "")
        prod.seo_description = seo.get("meta_description", "")
        prod.focus_keyphrase = seo.get("focus_keyphrase", "")

    def _update_product(self, cur, prod, existing_id, slug, brand_id,
                        stock_status, short_desc, category_ids,
                        existing_flags: Optional[dict] = None):
        # 050: supplier snapshot is ALWAYS refreshed from the feed;
        # products.* content fields update only when manual flag is FALSE.
        # Price/stock/categories/attributes/images behavior is unchanged.
        _upsert_supplier_snapshot(cur, self.supplier_id, existing_id, prod,
                                  job_id=self.job_id)

        # SEO: when a re-import changes the product slug, remember the old
        # URL so the storefront can serve a 301 instead of a 404 (url_aliases
        # is read by GET /api/v1/resolve-alias). Mapping format is the
        # storefront path without locale prefix. Only recorded when the
        # mapping is new — first change wins, later renames of the same
        # product chain through the stored target.
        #
        # Since the slug policy preserves an existing slug, `old_slug != slug`
        # is now only reachable for a product that had no slug at all (so
        # there is no old URL to alias) — the branch is kept as a safety net so
        # a future slug change can never lose its redirect.
        old_slug = (existing_flags or {}).get("slug")
        if old_slug and old_slug != slug:
            old_url = f"product/{old_slug}"
            cur.execute('SELECT 1 FROM url_aliases WHERE old_url = %s', (old_url,))
            if not cur.fetchone():
                cur.execute(
                    "INSERT INTO url_aliases (old_url, new_url, http_status, created_at, updated_at) "
                    "VALUES (%s, %s, 301, NOW(), NOW())",
                    (old_url, f"product/{slug}"),
                )

        content = _effective_content_updates(cur, existing_flags or {}, prod)
        if ("short_description" in content
                and content["short_description"] is None and short_desc):
            # Legacy feed (itlink) without short_description: keep the
            # derived short_desc so the legacy effective value is preserved.
            content["short_description"] = short_desc
        sets = ["slug=%s"]
        params: list = [slug]
        # Content fields: only non-manual ones reach the UPDATE.
        for field in PROTECTED_FIELDS:
            if field in content:
                sets.append(f"{field}=%s")
                params.append(content[field])
        sets.extend(["price=%s", "old_price=%s", "stock_status=%s"])
        params.extend([prod.price, prod.old_price, stock_status])
        if hasattr(prod, "stock_qty"):
            sets.append("stock_qty=%s")
            params.append(max(0, int(getattr(prod, "stock_qty", 0) or 0)))
        sets.extend([
            "is_active=TRUE", "is_visible=TRUE", "status='PUBLISHED'",
            "brand_id=%s", "imported_at=NOW()", "updated_at=NOW()",
        ])
        params.append(brand_id)
        if hasattr(prod, "barcode"):
            sets.append("barcode=%s")
            params.append(getattr(prod, "barcode", None))
        if hasattr(prod, "warehouse"):
            sets.append("warehouse=%s")
            params.append(getattr(prod, "warehouse", None))
        params.append(existing_id)
        cur.execute(
            f"UPDATE products SET {', '.join(sets)} WHERE id=%s",
            params,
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
        columns = [
            "supplier_id", "supplier_sku", "sku", "name", "slug",
            "description", "short_description", "brand_id",
            "price", "old_price", "currency", "stock_status", "stock_qty",
            "is_active", "is_visible", "status", "seo_title",
            "seo_description", "focus_keyphrase",
        ]
        values = [
            self.supplier_id, prod.supplier_sku, prod.sku or '', prod.name, slug,
            prod.description, short_desc, brand_id, prod.price, prod.old_price,
            'UAH', stock_status, max(0, int(getattr(prod, "stock_qty", 0) or 0)),
            True, True, 'PUBLISHED', prod.seo_title, prod.seo_description,
            prod.focus_keyphrase,
        ]
        if hasattr(prod, "barcode"):
            columns.append("barcode")
            values.append(getattr(prod, "barcode", None))
        if hasattr(prod, "warehouse"):
            columns.append("warehouse")
            values.append(getattr(prod, "warehouse", None))
        columns.extend(["imported_at", "created_at", "updated_at"])
        value_sql = ", ".join(["%s"] * len(values) + ["NOW()", "NOW()", "NOW()"])
        cur.execute(
            f"INSERT INTO products ({', '.join(columns)}) "
            f"VALUES ({value_sql}) RETURNING id",
            values,
        )
        row = cur.fetchone()
        new_id = row['id']
        # 050: new products get a supplier snapshot immediately.
        _upsert_supplier_snapshot(cur, self.supplier_id, new_id, prod,
                                  job_id=self.job_id)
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
        """Materialize this pass's resolved price-feed attributes.

        Reprocessing contract (see the supplier-import skill): this runs for
        EVERY product of EVERY import, new and existing alike, so an attribute
        or value mapping created after a product's first import becomes
        effective on the next import without any manual step.

        The refresh is SCOPED to the internal attributes this pass resolves,
        never ``DELETE ... WHERE product_id = ...``.  A blanket delete used to
        wipe rows written by the SEPARATE content feeds (see
        ``CONTENT_IMPORT_SUPPLIERS`` in ``importer_service``) as well as
        manually assigned attributes, because the price pass runs first and the
        content pass only restores what it still covers.  Any product the
        content feed did not re-cover therefore silently lost its enrichment on
        the next price import.  Scoping keeps the two feeds additive and makes
        the price refresh idempotent, exactly like ``write_product_content``.

        An empty ``attributes`` list is a no-op: a feed row that resolves to
        nothing must not erase whatever is already stored.
        """
        if not attributes:
            return

        # Resolve ids BEFORE deleting, so the delete scope is exactly the set
        # of attributes this pass is about to rewrite.
        resolved: List[Tuple[int, Optional[int], str]] = []
        seen: Set[int] = set()
        for attr_name, attr_value in attributes:
            a_id = self.create_attribute(attr_name, cur)
            if not a_id or a_id in seen:
                continue
            seen.add(a_id)
            av_id = self.create_attribute_value(a_id, attr_value, cur)
            resolved.append((a_id, av_id, attr_value))

        if not resolved:
            return

        cur.execute(
            'DELETE FROM product_attributes WHERE product_id=%s'
            ' AND attribute_id = ANY(%s)',
            (product_id, sorted(seen)),
        )
        for a_id, av_id, attr_value in resolved:
            cur.execute(
                """INSERT INTO product_attributes
                   (product_id, attribute_id, attribute_value_id, value_text, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,NOW(),NOW())""",
                (product_id, a_id, av_id, attr_value),
            )

    def _resolve_supplier_image(self, cur, feed_url, existing_row=None, product_id=None):
        """Resolve one feed image URL to (stored_url, media_id).

        The feed URL is first run through ``_normalize_supplier_image_url`` so a
        supplier that still publishes its images on a legacy origin stores the
        current HTTPS origin instead (ERC -> service-fw.erc.ua).

        In "local" storage mode the image is downloaded and deduplicated by
        sha256, so re-importing the same picture yields the SAME media_id —
        that is the stable identity used to keep image rows across imports.
        In "supplier_url" mode the feed URL is stored as-is (media_id None).

        When local download fails transiently, an existing local row (matched
        supplier image with ``media_id``) is preserved instead of reverting to
        the supplier URL or clearing the gallery entry.

        In "local" mode a FAILED download never falls back to the supplier URL:
        ``None`` is returned and ``_upsert_images`` keeps/creates no public URL
        for this feed entry (the source URL stays available for the retry via
        ``product_images.path`` on matched rows and ``product_image_fetch_failures``).
        """
        feed_url = _normalize_supplier_image_url(feed_url)
        if self.image_storage_mode == "local" and (
            feed_url.startswith("http://") or feed_url.startswith("https://")
        ):
            from app.imports.image_helper import download_supplier_image
            from app.services.product_image_storage import (
                local_public_url_exists,
                lookup_by_source_url,
                stored_image_from_media_id,
            )

            # Re-import: product already linked to a usable local file → no HTTP.
            if existing_row:
                mid = _row_get(existing_row, "media_id")
                if mid:
                    reused = stored_image_from_media_id(cur, mid)
                    if reused:
                        return reused.url, reused.media_id
                elif _is_local_image_row(existing_row):
                    url = _row_get(existing_row, "url")
                    if local_public_url_exists(url):
                        return url, None

            cached = lookup_by_source_url(cur, feed_url)
            if cached:
                return cached.url, cached.media_id

            result = None
            try:
                result = download_supplier_image(
                    feed_url, cur, product_id=product_id,
                    supplier_code=self.supplier_code,
                )
            except Exception as exc:  # timeout / disk / DB — still no hot-link
                logger.warning(
                    "Image download raised (%s: %s): %s",
                    self.supplier_code, product_id, exc, exc_info=True,
                )
                result = None
            if result:
                return result["url"], result["media_id"]
            if existing_row and _is_local_image_row(existing_row):
                mid = _row_get(existing_row, "media_id")
                if mid and stored_image_from_media_id(cur, mid):
                    self.warnings.append(
                        f"Не вдалося оновити зображення, залишаю локальну копію: {feed_url}"
                    )
                    return (
                        _row_get(existing_row, "url"),
                        mid,
                    )
                url = _row_get(existing_row, "url")
                if local_public_url_exists(url):
                    self.warnings.append(
                        f"Не вдалося оновити зображення, залишаю локальну копію: {feed_url}"
                    )
                    return url, mid
            self.warnings.append(
                f"Не вдалося завантажити зображення "
                f"(постачальник: {self.supplier_code}, товар: {product_id}): {feed_url}"
            )
            # "local" mode must NEVER hot-link the supplier CDN: without a
            # usable local copy this feed entry simply has no public image.
            # The source URL is kept for the retry (product_images.path on a
            # matched row; product_image_fetch_failures for the journal).
            return None, None
        return feed_url, None

    def _upsert_images(self, cur, product_id, images):
        """Upsert supplier images WITHOUT destroying identity or manual order.

        ``is_supplier_image`` answers "where is it from?", ``is_suppressed``
        answers "show it or not?" and ``sort_order`` answers "in what order?".
        Those are three independent concerns: a supplier import must refresh the
        supplier set and must never reset the admin's order, suppression or
        primary choice.

        Algorithm:
          1. resolve every feed URL to its stored url/media_id;
          2. match against existing supplier rows by media_id, then by URL;
          3. matched rows keep sort_order / is_suppressed / is_primary;
          4. supplier rows that vanished from the feed are removed;
          5. new feed images are appended after the current last position.
        """
        if not images:
            # No images in the feed -> leave the product's images untouched.
            return

        # Collect URLs to import (strip whitespace, filter empty) before any
        # DB operation.
        urls_to_import = []
        for img_url in images:
            if img_url and img_url.strip():
                urls_to_import.append(_normalize_supplier_image_url(img_url.strip()))

        if not urls_to_import:
            return

        # Step 1: load current rows once (needed to preserve local copies on
        # transient download failures).
        cur.execute(
            """SELECT pi.id, pi.url, pi.path, pi.media_id, pi.sort_order,
                      pi.is_supplier_image, pi.is_suppressed,
                      mf.source_url AS media_source_url
               FROM product_images pi
               LEFT JOIN media_files mf ON mf.id = pi.media_id
               WHERE pi.product_id = %s
               ORDER BY pi.sort_order, pi.id""",
            (product_id,),
        )
        existing = cur.fetchall()

        by_media = {}
        by_url = {}
        by_source = {}
        for row in existing:
            if _row_get(row, "is_supplier_image"):
                media_id = _row_get(row, "media_id")
                if media_id is not None:
                    by_media.setdefault(media_id, row)
                by_url.setdefault(_row_get(row, "url"), row)
                src = _supplier_source_key(row)
                if src:
                    by_source.setdefault(src, row)

        # Step 2: resolve feed URLs -> (stored_url, media_id).
        resolved = []
        for feed_url in urls_to_import:
            existing_row = (
                by_source.get(feed_url)
                or by_url.get(feed_url)
            )
            stored_url, media_id = self._resolve_supplier_image(
                cur, feed_url, existing_row=existing_row, product_id=product_id
            )
            resolved.append((feed_url, stored_url, media_id))

        by_media = {}
        by_url = {}
        by_source = {}
        max_sort = -1
        for row in existing:
            sort_order = _row_get(row, "sort_order")
            if isinstance(sort_order, int) and sort_order > max_sort:
                max_sort = sort_order
            if not _row_get(row, "is_supplier_image"):
                continue
            media_id = _row_get(row, "media_id")
            if media_id is not None:
                by_media.setdefault(media_id, row)
            by_url.setdefault(_row_get(row, "url"), row)
            src = _supplier_source_key(row)
            if src:
                by_source.setdefault(src, row)

        feed_url_set = set(urls_to_import)
        matched_ids = set()
        to_insert = []
        # Track feed position for each matched supplier row so we can write
        # supplier_sort_order without a second O(n²) loop.
        supplier_positions: dict[int, int] = {}
        for feed_idx, (feed_url, stored_url, media_id) in enumerate(resolved):
            row = None
            if media_id is not None:
                row = by_media.get(media_id)
            if row is None and stored_url:
                row = by_url.get(stored_url)
            if row is None:
                row = by_url.get(feed_url)
            if row is None:
                row = by_source.get(feed_url)
            if row is not None and _row_get(row, "id") in matched_ids:
                row = None  # duplicate feed entry -> reuse one matched row

            if row is not None:
                rid = _row_get(row, "id")
                matched_ids.add(rid)
                supplier_positions[rid] = feed_idx
                # sort_order / is_suppressed / is_primary stay untouched:
                # they belong to the admin's manual edits.
                if stored_url is None:
                    # "local" mode download failed for this feed entry.
                    # A working local row (file still on disk) is preserved
                    # as-is; a legacy row that still exposes the supplier URL
                    # is neutralized to a blank url so the storefront never
                    # hot-links the supplier CDN. `path` keeps the source URL
                    # so the next import can match and retry it.
                    if not _is_local_image_row(row) and _row_get(row, "url"):
                        cur.execute(
                            "UPDATE product_images SET url='', media_id=NULL, "
                            "path=%s, updated_at=NOW() WHERE id=%s",
                            (feed_url, rid),
                        )
                    elif _row_get(row, "path") != feed_url:
                        cur.execute(
                            "UPDATE product_images SET path=%s, updated_at=NOW() "
                            "WHERE id=%s",
                            (feed_url, rid),
                        )
                    continue
                if _would_downgrade_local_row(row, stored_url, media_id):
                    if _row_get(row, "path") != feed_url:
                        cur.execute(
                            "UPDATE product_images SET path=%s, updated_at=NOW() "
                            "WHERE id=%s",
                            (feed_url, rid),
                        )
                    continue
                if (_row_get(row, "url") != stored_url
                        or _row_get(row, "media_id") != media_id
                        or _row_get(row, "path") != feed_url):
                    cur.execute(
                        "UPDATE product_images SET url=%s, media_id=%s, path=%s, "
                        "updated_at=NOW() WHERE id=%s",
                        (stored_url, media_id, feed_url, rid),
                    )
            else:
                if stored_url is None:
                    # "local" mode download failed and no image row exists yet:
                    # create nothing. The supplier URL must never become the
                    # public URL; product_image_fetch_failures keeps the retry
                    # journal and the next import retries the download.
                    continue
                to_insert.append((stored_url, media_id, feed_url))

        # Step 3: remove ONLY the supplier images that vanished from the feed
        # (existing removal semantics). Manual rows are never touched and the
        # surviving rows keep their sort_order, so nothing gets reshuffled.
        vanished_ids = []
        for row in existing:
            if not _row_get(row, "is_supplier_image"):
                continue
            if _row_get(row, "id") in matched_ids:
                continue
            src = _supplier_source_key(row)
            if src and src in feed_url_set:
                # Still listed in the feed (e.g. legacy row without path) — keep.
                continue
            vanished_ids.append(_row_get(row, "id"))
        if vanished_ids:
            cur.execute(
                "DELETE FROM product_images WHERE id = ANY(%s)",
                (vanished_ids,),
            )

        # Step 4: append the new feed images after the current last position.
        next_sort = max_sort + 1
        # supplier_sort_order: position in the current feed (0‑based) for the
        # "Reset to supplier" action, set only for supplier images.
        for pos, (stored_url, media_id, source_url) in enumerate(to_insert):
            cur.execute(
                """INSERT INTO product_images (product_id, url, path, media_id, is_primary,
                                               sort_order, is_supplier_image, is_suppressed,
                                               supplier_sort_order, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,FALSE,%s,TRUE,FALSE,%s,NOW(),NOW())""",
                (product_id, stored_url, source_url, media_id, next_sort, pos),
            )
            next_sort += 1

        # Step 4b: write supplier_sort_order for every matched supplier row
        # (feed position, used by "Reset to supplier" to restore original order).
        for row_id, feed_pos in supplier_positions.items():
            cur.execute(
                "UPDATE product_images SET supplier_sort_order=%s "
                "WHERE id=%s",
                (feed_pos, row_id),
            )

        # Step 5: guarantee a visible primary image, without overriding an
        # explicit admin choice.
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM product_images "
            "WHERE product_id=%s AND is_primary=TRUE AND is_suppressed=FALSE",
            (product_id,),
        )
        try:
            cnt = int(_row_get(cur.fetchone(), "cnt") or 0)
        except (TypeError, ValueError):
            cnt = 0
        if not cnt:
            cur.execute(
                "UPDATE product_images SET is_primary=FALSE "
                "WHERE product_id=%s AND is_primary=TRUE",
                (product_id,),
            )
            cur.execute(
                "UPDATE product_images SET is_primary=TRUE WHERE id = ("
                "SELECT id FROM product_images WHERE product_id=%s "
                "AND is_suppressed=FALSE ORDER BY sort_order, id LIMIT 1)",
                (product_id,),
            )
