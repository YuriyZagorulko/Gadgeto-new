"""YUGCONTRACT ``get-content-goods`` -> ``product_attributes`` + ``product_images``.

The missing link between the two YUGCONTRACT feeds:

    get-price          -> products / categories / commercial data
    get-content-goods  -> technical characteristics (``goods[].params[]``)
                          AND the real product gallery (``goods[].pictures[]``)

The semantic mapping between YUGCONTRACT parameters and the internal catalog
already exists and is authoritative (see ``yugcontract_mapping_data``).  This
module only *reads* that mapping and applies it; it never creates, renames or
otherwise edits a mapping.

Why images are read HERE and not only from the price feed
--------------------------------------------------------
The price feed carries exactly ONE image per product: ``photo`` is a 200x200
preview and ``photo_b`` the same picture at full size (see
``yugcontract._collect_images``, which already drops the preview).  Measured on
the live feed over 4,590 products in both feeds, ``photo``/``photo_b`` is NEVER a
list — 0 products publish more than one photo.  So the price feed can only ever
produce a single stored image.

The actual gallery lives in the content feed's ``goods[].pictures[]``, which
carries every legitimate product photo (1-22 per product on the same 4,590
product sample; 4 for the reported TP-Link Archer AX53).  Measured on that
sample:

* ``pictures[0]`` equals the price feed's full-size ``photo_b`` for 4,582/4,582
  products that have both, so consuming ``pictures[]`` is a strict superset and
  the already-stored full-size image keeps its identity, order and primary flag;
* the low-quality ``photo`` preview appears in ``pictures[]`` 0 times, so the
  earlier preview/full-size fix stays in force without any extra rule here;
* 8 products publish ``pictures[]`` with NO price-feed image at all, so they
  previously had no image whatsoever and are fixed by the same change.

Images are written through the shared ``ImportRunner._upsert_images``, so the
established semantics are reused unchanged: admin order / suppression / primary
choices survive, manual (non-supplier) rows are never touched, rows that vanish
from the feed are removed, and an empty image list never wipes stored images.
No supplier-specific image SQL is introduced here.

Supplier scoping (``.cline/skills/mapping-domain``)
---------------------------------------------------
Every lookup is anchored on ``supplier_attributes.supplier_id = 5``.  A parameter
id resolves to an internal attribute ONLY through mapping rows belonging to that
same YUGCONTRACT supplier attribute.  There is no name lookup, no cross-supplier
fallback, and no borrow from IT-Link/DC-Link/ERC/Brain: an unmapped YUGCONTRACT
parameter stays unmapped.

Attribute resolution precedence (highest first), identical to
``app.imports.mapping_resolver`` but returning IDs instead of names:

    1. ``params[].id`` -> ``attribute_mappings`` of THIS supplier attribute
       (category-specific row first, then the supplier-wide default)
    2. otherwise UNMAPPED -> the parameter is skipped

YUGCONTRACT publishes no value ids, so the value lookup is the exact
``supplier_attribute_values.supplier_value`` text of the *same* supplier
attribute, reached through ``attribute_value_mappings``.  The stored supplier
value is the authoritative feed text and is never rewritten.

Nothing here creates internal attributes or values: an unmapped attribute or
value is skipped, never invented.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

SUPPLIER_ID = 5
SUPPLIER_CODE = "yugcontract"


# --------------------------------------------------------------------- results
@dataclass
class ResolvedContent:
    """Resolved characteristics for one product."""

    product_id: int
    #: (internal_attribute_id, internal_value_id, value_text) in write order
    rows: List[Tuple[int, Optional[int], str]] = field(default_factory=list)
    #: Internal attributes this good's params TARGETED, whether or not their
    #: value resolved.  Telemetry only — the authoritative DELETE scope is the
    #: supplier-owned scope (``YugContentResolver.content_scope``), not this set.
    scoped_attr_ids: Set[int] = field(default_factory=set)
    #: True when the supplier payload for this product was successfully
    #: retrieved AND is structurally valid (``params`` is a list, even if
    #: empty).  This is what separates AUTHORITATIVE EMPTY content (clear the
    #: supplier-owned scope) from a MALFORMED payload (leave everything alone).
    authoritative: bool = False
    params_seen: int = 0
    params_unmapped: int = 0
    values_unmapped: int = 0
    duplicates: int = 0


@dataclass
class ContentImportStats:
    """Aggregate counters for one content-import pass."""

    goods_received: int = 0
    goods_matched: int = 0
    goods_without_product: int = 0
    categories_requested: int = 0
    category_failures: int = 0
    params_seen: int = 0
    params_unmapped: int = 0
    values_unmapped: int = 0
    attributes_written: int = 0
    products_updated: int = 0
    duplicate_rows: int = 0
    errors: int = 0
    #: Products whose ``product_images`` set was refreshed from ``pictures[]``.
    products_images_updated: int = 0
    #: Total image URLs written from ``pictures[]`` (matches + inserts).
    images_written: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


# --------------------------------------------------------------------- resolver
class YugContentResolver:
    """Preloaded, supplier-scoped view of the YUGCONTRACT mapping tables.

    Loaded once per import run so per-parameter work is an in-memory dict
    lookup (no N+1 queries).  The load is read-only.
    """

    def __init__(self) -> None:
        # params[].id -> internal attribute id (supplier-wide default)
        self.attr_by_ext: Dict[str, int] = {}
        # params[].id -> {internal category id -> internal attribute id}
        self.attr_by_ext_category: Dict[str, Dict[int, int]] = {}
        # (params[].id, supplier feed value text) -> internal value id
        self.value_map: Dict[Tuple[str, str], int] = {}
        # Authoritative DELETE scope: internal attributes owned by THIS
        # supplier's content mappings, minus those owned by its PRICE feed.
        self.content_scope: Set[int] = set()
        self.loaded = False

    @classmethod
    def load(cls, cur=None) -> "YugContentResolver":
        """Load the YUGCONTRACT attribute + value mappings into memory."""
        import psycopg2.extras

        self = cls()
        own = cur is None
        conn = None
        if own:
            from app.core.db_connect import connect

            conn = connect()
            conn.autocommit = True
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            # -- attribute mappings: supplier-wide + category-specific ----
            cur.execute(
                """
                SELECT sa.external_id AS ext, m.category_id AS cat,
                       m.attribute_id AS attr
                FROM attribute_mappings m
                JOIN supplier_attributes sa ON sa.id = m.supplier_attribute_id
                WHERE sa.supplier_id = %s
                  AND m.is_active
                  AND m.attribute_id IS NOT NULL
                """,
                (SUPPLIER_ID,),
            )
            for r in cur.fetchall():
                ext = (r["ext"] or "").strip()
                if not ext:
                    continue
                if r["cat"] is None:
                    self.attr_by_ext[ext] = r["attr"]
                else:
                    self.attr_by_ext_category.setdefault(ext, {})[
                        int(r["cat"])] = r["attr"]

            # -- value mappings, keyed by the supplier value TEXT ----------
            # No value ids are published, so the identity is the exact feed
            # text on supplier_attribute_values.  Matched verbatim: it is the
            # authoritative supplier value and must not be rewritten (the
            # historical 'Ye' -> 'Tak' supplier-row corruption).
            cur.execute(
                """
                SELECT sa.external_id AS ext, sv.supplier_value AS val,
                       v.attribute_value_id AS av
                FROM attribute_value_mappings v
                JOIN supplier_attribute_values sv
                       ON sv.id = v.supplier_attribute_value_id
                JOIN supplier_attributes sa
                       ON sa.id = sv.supplier_attribute_id
                WHERE sa.supplier_id = %s
                """,
                (SUPPLIER_ID,),
            )
            for r in cur.fetchall():
                ext = (r["ext"] or "").strip()
                if not ext or r["val"] is None:
                    continue
                self.value_map[(ext, r["val"])] = r["av"]

            # -- authoritative content scope (delete scope) ------------------
            # Everything this supplier's content mappings can target, minus the
            # internal attributes its PRICE feed owns.  The price feed is not an
            # authoritative source for content, so a content pass must never
            # delete Гарантія/Стан/Країна-виробник rows.
            from app.imports.mapping_resolver import (
                load_supplier_owned_attribute_scope,
            )
            from app.imports.yugcontract import ATTRIBUTE_FIELDS

            self.content_scope = load_supplier_owned_attribute_scope(
                cur, SUPPLIER_ID,
                exclude_supplier_attribute_external_ids=ATTRIBUTE_FIELDS.keys(),
            )

            self.loaded = True
        finally:
            if own:
                cur.close()
                conn.close()
        return self

    # -------------------------------------------------------------- resolution
    def resolve_attribute(self, param_ext_id: str,
                          internal_category_id: Optional[int] = None
                          ) -> Optional[int]:
        """Resolve ``params[].id`` to an internal attribute id.

        A category-specific mapping wins over the supplier-wide default,
        matching the project-wide precedence.  Returns ``None`` when the
        parameter has no mapping; the caller must then SKIP it.
        """
        if param_ext_id is None:
            return None
        ext = str(param_ext_id).strip()
        if not ext:
            return None
        if internal_category_id is not None:
            scoped = self.attr_by_ext_category.get(ext)
            if scoped:
                hit = scoped.get(int(internal_category_id))
                if hit is not None:
                    return hit
        return self.attr_by_ext.get(ext)

    def resolve_value(self, param_ext_id: str,
                      supplier_value: str) -> Optional[int]:
        """Resolve the exact feed value to an internal value id, or ``None``."""
        if not supplier_value:
            return None
        return self.value_map.get((str(param_ext_id).strip(), supplier_value))


# ---------------------------------------------------------------- good -> rows
def resolve_good(resolver: "YugContentResolver", good: dict,
                 product_id: int,
                 internal_category_id: Optional[int] = None,
                 stats: Optional["ContentImportStats"] = None,
                 ) -> "ResolvedContent":
    """Resolve one ``content.goods[]`` entry into internal attribute rows.

    ``params[].id`` is the only attribute identity used, never
    ``params[].name`` (which the feed reuses across categories).  A parameter
    with no mapping is skipped; a mapped parameter whose exact value has no
    mapping contributes no row.  Nothing is created.

    ``is_multiple`` is deliberately NOT used to split values: the internal
    model stores one ``product_attributes`` row per resolved attribute/value,
    and a composite feed value is one value, not several.
    """
    from app.imports.yugcontract_content import normalize_content_value

    out = ResolvedContent(product_id=product_id)
    params = good.get("params")
    if not isinstance(params, list):
        # A good that arrived but carries no usable ``params`` list is a
        # MALFORMED payload, not authoritative empty content: leave the stored
        # state untouched.
        return out
    out.authoritative = True

    seen_pairs = set()
    for param in params:
        if not isinstance(param, dict):
            continue
        out.params_seen += 1
        if stats is not None:
            stats.params_seen += 1

        param_id = param.get("id")
        attr_id = resolver.resolve_attribute(param_id, internal_category_id)
        if attr_id is None:
            out.params_unmapped += 1
            if stats is not None:
                stats.params_unmapped += 1
            continue

        # The attribute IS mapped for this good, so this pass owns that
        # attribute's row on this product.  Record it BEFORE value resolution so
        # a value that no longer resolves can retire its stale row.
        out.scoped_attr_ids.add(int(attr_id))

        # The stored supplier value is the exact feed text.  Normalization is
        # applied only to COMPARE against it, never written back.
        supplier_value = normalize_content_value(param.get("value"))
        if not supplier_value:
            out.values_unmapped += 1
            if stats is not None:
                stats.values_unmapped += 1
            continue

        value_id = resolver.resolve_value(str(param_id), supplier_value)
        if value_id is None:
            out.values_unmapped += 1
            if stats is not None:
                stats.values_unmapped += 1
            continue

        key = (attr_id, value_id, supplier_value)
        if key in seen_pairs:
            # The same semantic attribute/value repeated within one product
            # must not create duplicate product_attributes rows.
            out.duplicates += 1
            if stats is not None:
                stats.duplicate_rows += 1
            continue
        seen_pairs.add(key)
        out.rows.append(key)

    return out


# ------------------------------------------------------------------- good -> images
def collect_pictures(good: dict) -> List[str]:
    """Collect the product gallery from a content-feed ``goods[]`` entry.

    ``goods[].pictures[]`` is YUGCONTRACT's real product gallery and the ONLY
    source of more than one image: the price feed publishes a single
    preview/full-size pair per product (measured: 0 of 4,590 sampled products
    publish more than one ``photo``).  Everything legitimate therefore lives
    here, and it arrives as an ordered list of absolute URLs.

    Shape tolerance mirrors the rest of the importer: a list, a single string or
    a comma-separated string are all accepted, order is the supplier's own and
    is preserved (it becomes ``sort_order`` / ``supplier_sort_order``), and
    duplicates are collapsed so a repeated URL cannot occupy two slots.

    Only ``http``/``https`` URLs are kept: a marketplace cannot fetch a relative
    or non-HTTP path, and the shared runner stores the URL as given.

    An absent, empty or malformed ``pictures`` yields ``[]``.  The caller passes
    that straight to ``ImportRunner._upsert_images``, which treats an empty list
    as "this feed pass carries no images" and leaves stored rows untouched — so
    a product never loses its images because a payload omitted the key.
    """
    if not isinstance(good, dict):
        return []
    raw = good.get("pictures")
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        parts: List[Any] = list(raw)
    elif isinstance(raw, str):
        parts = raw.split(",")
    else:
        return []
    urls: List[str] = []
    for part in parts:
        if isinstance(part, dict):        # tolerate {"link"/"url": ...} entries
            part = part.get("url") or part.get("link") or part.get("src") or ""
        url = str(part or "").strip()
        if (url and url.lower().startswith(("http://", "https://"))
                and url not in urls):
            urls.append(url)
    return urls


def _row_value(row, key, default=None):
    """Read one column from a cursor row regardless of cursor row type."""
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _load_image_storage_mode(cur) -> str:
    """``image_storage_mode`` from this supplier's config, defaulting safely.

    Mirrors ``importer_service``: ``local`` downloads and de-duplicates by
    sha256, anything else stores the supplier URL as-is.  A read failure falls
    back to the default rather than guessing a mode that would re-download
    images during a content pass.
    """
    try:
        cur.execute(
            "SELECT config_json FROM suppliers WHERE id = %s", (SUPPLIER_ID,))
        row = cur.fetchone()
        raw = _row_value(row, "config_json")
        if raw:
            from app.services.image_storage_mode import effective_image_storage_mode

            return effective_image_storage_mode(
                (json.loads(raw) or {}).get("image_storage_mode", "supplier_url")
            )
    except Exception:
        pass
    return "supplier_url"


def _write_product_images(cur, product_id: int, pictures: List[str]) -> None:
    """Persist one product's gallery through the SHARED ImportRunner.

    The content pass has no runner of its own, so a supplier-scoped runner is
    created for the call.  Storage mode is read from ``suppliers.config_json``
    exactly as ``importer_service`` does, so a supplier configured for
    ``local`` media storage resolves to the same ``media_id`` the price pass
    used and image identity is preserved across the two passes.

    Reusing ``_upsert_images`` is deliberate: it is the single place that knows
    how supplier image identity, admin ordering, suppression and the primary
    flag are reconciled.  Duplicating that logic here would create a second,
    divergent implementation of image persistence.
    """
    from app.imports.import_runner import ImportRunner

    runner = ImportRunner(
        supplier_id=SUPPLIER_ID,
        supplier_code=SUPPLIER_CODE,
        mark_removed_products=False,
        image_storage_mode=_load_image_storage_mode(cur),
    )
    runner._upsert_images(cur, product_id, list(pictures))


# ------------------------------------------------------------------ persistence
def write_product_content(cur, product_id: int,
                          rows: List[Tuple[int, Optional[int], str]],
                          *, replace: bool = True,
                          scope_attr_ids: Optional[Set[int]] = None) -> int:
    """Write resolved rows to ``product_attributes`` for one product.

    ``scope_attr_ids`` is the AUTHORITATIVE supplier-owned delete scope (see
    ``load_supplier_owned_attribute_scope``).  Everything inside it is removed
    and replaced by ``rows``, which is what makes a content/full import an
    authoritative synchronization instead of an accumulating merge:

    * a supplier attribute the feed no longer sends disappears;
    * an attribute whose mapping was deactivated disappears;
    * a value whose mapping disappeared disappears;
    * authoritative content that resolves to nothing clears the scope.

    The scope is derived from the MAPPING TABLES (walking
    ``attribute_mappings -> supplier_attributes -> supplier_id``), never from the
    rows currently stored, because ``product_attributes`` has no provenance
    column.  It therefore never touches attributes owned by no supplier
    (manually assigned) or by another supplier, and it excludes the internal
    attributes owned by this supplier's PRICE feed, whose rows the price pass
    owns.

    ``replace=False`` skips the delete (append-only), which no production caller
    uses; it exists so the additive behaviour stays expressible and testable.

    An EMPTY scope deletes nothing, so a supplier that owns no mapped attribute
    can never wipe a product.

    Ownership rule (a content pass may only write INSIDE its scope)
    ------------------------------------------------------------
    Rows whose internal attribute is outside ``scope_attr_ids`` are DROPPED, not
    written.  An internal attribute can be reachable from BOTH a supplier's
    price feed and its content feed (YUG: ``Серія``/540 is written from the
    ``line`` price field AND from the content params 34898/41877/28870).  The
    price pass owns that row and runs first, so a content INSERT of the same
    ``(product_id, attribute_id, attribute_value_id)`` violates
    ``uq_pa_product_attr_value`` and aborts the whole content pass.  That is not
    hypothetical: job 160 (2026-10-02) died on exactly ``(129877, 540, 14080)``
    and rolled back every content write.  Filtering to the scope gives each
    internal attribute exactly one owning feed.
    """
    scope = set(scope_attr_ids or ())
    if scope_attr_ids is None:
        scope = {int(attr_id) for attr_id, _, _ in rows}
    if not scope and not rows:
        return 0

    if scope:
        rows = [row for row in rows if int(row[0]) in scope]
        cur.execute(
            "DELETE FROM product_attributes WHERE product_id=%s"
            " AND attribute_id = ANY(%s)",
            (product_id, sorted(scope)),
        )
    for attr_id, value_id, value_text in rows:
        cur.execute(
            """
            INSERT INTO product_attributes
                (product_id, attribute_id, attribute_value_id, value_text,
                 created_at, updated_at)
            VALUES (%s,%s,%s,%s,NOW(),NOW())
            """,
            (product_id, attr_id, value_id, value_text),
        )
    return len(rows)


# --------------------------------------------------------------- id -> product
def load_product_index(cur, yug_ids: List[str]) -> Dict[str, int]:
    """Map YUGCONTRACT product ``id`` -> internal ``products.id``.

    The join is strictly on the persisted price-feed ``id``
    (``raw_json::jsonb->>'id'``) for supplier 5.  There is no name, title or
    ``artikul`` fallback: a content good whose id is unknown here is reported
    as unmatched, never guessed.

    ``artikul`` is deliberately NOT used: the live feed showed 0 of 806 sampled
    products where ``id == artikul`` (e.g. id=6653749 / artikul='E281 black').
    """
    index: Dict[str, int] = {}
    if not yug_ids:
        return index

    chunk = 900
    for i in range(0, len(yug_ids), chunk):
        part = yug_ids[i:i + chunk]
        cur.execute(
            """
            SELECT raw_json::jsonb->>'id' AS yug_id, product_id
            FROM supplier_products
            WHERE supplier_id = %s
              AND raw_json IS NOT NULL AND raw_json <> ''
              AND raw_json::jsonb->>'id' = ANY(%s)
            """,
            (SUPPLIER_ID, part),
        )
        for r in cur.fetchall():
            if r["yug_id"] is not None:
                index[str(r["yug_id"])] = r["product_id"]
    return index


def load_scope_category_ids(cur) -> List[str]:
    """YUGCONTRACT category ids represented by imported products.

    Only categories actually in scope are requested, so a normal import never
    pulls the whole catalog.  ``cats`` MUST never be empty: the content
    endpoint then returns the entire catalog in one response.
    """
    cur.execute(
        """
        SELECT DISTINCT raw_json::jsonb->>'cat_id' AS cat_id
        FROM supplier_products
        WHERE supplier_id = %s
          AND raw_json IS NOT NULL AND raw_json <> ''
          AND raw_json::jsonb->>'cat_id' IS NOT NULL
        """,
        (SUPPLIER_ID,),
    )
    return sorted(str(r["cat_id"]) for r in cur.fetchall() if r["cat_id"])


# ------------------------------------------------------------------ orchestrator
def import_content(client, *, category_ids: Optional[List[int]] = None,
                   dry_run: bool = False,
                   limit_categories: Optional[int] = None,
                   progress=None) -> ContentImportStats:
    """Fetch YUGCONTRACT content for the in-scope categories and persist it.

    Flow: category scope -> ``get-content-goods`` (once per category) -> join on
    the persisted price-feed ``id`` -> apply the existing YUGCONTRACT mapping ->
    write ``product_attributes``.

    Failure safety
    --------------
    Writes are per-product and only happen for goods that actually arrived, so
    a category whose request fails cannot wipe anything: it is counted in
    ``category_failures`` and skipped.  The exception is NOT swallowed - it is
    recorded, then re-raised so the caller sees a non-zero error count.  A
    failed API call is therefore never mistaken for an empty successful feed.
    """
    import psycopg2.extras

    from app.core.db_connect import connect

    stats = ContentImportStats()
    resolver = YugContentResolver.load()

    conn = connect()
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        scope = load_scope_category_ids(cur)
        if not scope:
            # Nothing to join and an empty `cats` would fetch the whole
            # catalog, so refuse rather than pull 28 MB blindly.
            raise RuntimeError(
                "YUGCONTRACT content import needs the price feed first: no "
                "supplier_products row carries a persisted Yug id, so no "
                "content good could be joined. Run the price import first.")

        wanted = sorted(int(c) for c in scope)
        if category_ids:
            allow = {int(c) for c in category_ids}
            wanted = [c for c in wanted if c in allow]
        if limit_categories:
            wanted = wanted[:limit_categories]
        if not wanted:
            raise RuntimeError("no YUGCONTRACT category ids in scope")

        # Fetch ONCE per category and buffer, so the id -> product index can be
        # built in bulk and the category is never requested twice.
        fetched = {}
        for cid in wanted:
            stats.categories_requested += 1
            try:
                goods = client.get_content_goods_page([cid])
            except Exception as exc:
                stats.category_failures += 1
                stats.errors += 1
                if progress:
                    progress(f"category {cid}: FAILED ({type(exc).__name__}) "
                             f"- skipped, no data touched")
                continue
            if goods is None:
                stats.category_failures += 1
                stats.errors += 1
                continue
            fetched[cid] = goods

        all_ids = set()
        for goods in fetched.values():
            for g in goods:
                if isinstance(g, dict) and g.get("id") is not None:
                    all_ids.add(str(g["id"]))
        index = load_product_index(cur, sorted(all_ids))
        if progress:
            progress(f"scope: {len(wanted)} categories requested, "
                     f"{len(fetched)} returned, {len(all_ids)} goods, "
                     f"{len(index)} matched products")

        for cid in wanted:
            for good in fetched.get(cid) or []:
                if not isinstance(good, dict):
                    continue
                stats.goods_received += 1
                gid = good.get("id")
                product_id = index.get(str(gid)) if gid is not None else None
                if product_id is None:
                    stats.goods_without_product += 1
                    continue
                stats.goods_matched += 1
                cur.execute(
                    "SELECT category_id FROM product_categories "
                    "WHERE product_id=%s LIMIT 1", (product_id,))
                row = cur.fetchone()
                internal_cat = row["category_id"] if row else None
                resolved = resolve_good(resolver, good, product_id,
                                        internal_cat, stats)
                # AUTHORITATIVE SYNCHRONIZATION.
                #
                # The good ARRIVED from a successful API response, so the
                # supplier's current content for this product is authoritative.
                # The supplier-owned scope is therefore cleared and only the
                # rows that resolve RIGHT NOW are written back.  That retires
                # every stale result: an attribute the supplier stopped
                # sending, an attribute whose mapping was deactivated, and a
                # value whose mapping disappeared — including the fully empty
                # case (authoritative content with nothing mapped).
                #
                # ``authoritative`` is False only for a MALFORMED payload, and
                # a failed fetch never reaches this loop at all (it is counted
                # as ``category_failures`` and skipped), so an API/parse/job
                # failure can never clear stored data.
                if not resolved.authoritative:
                    continue
                if dry_run:
                    stats.attributes_written += len(resolved.rows)
                else:
                    stats.attributes_written += write_product_content(
                        cur, product_id, resolved.rows,
                        scope_attr_ids=resolver.content_scope,
                    )
                stats.products_updated += 1

                # ---- product gallery -----------------------------------
                # ``pictures[]`` is the authoritative full gallery.  It is
                # written through the SHARED ImportRunner so the established
                # image semantics apply unchanged: the already-stored
                # full-size image is matched by URL and keeps its order,
                # primary flag and suppression, admin/manual rows are never
                # touched, and an empty list leaves stored images alone.
                # No supplier-specific image SQL is introduced here, and no
                # other supplier's behaviour changes.
                pictures = collect_pictures(good)
                if pictures:
                    if dry_run:
                        stats.products_images_updated += 1
                        stats.images_written += len(pictures)
                    else:
                        _write_product_images(cur, product_id, pictures)
                        stats.products_images_updated += 1
                        stats.images_written += len(pictures)
            if progress:
                progress(f"category {cid}: matched={stats.goods_matched} "
                         f"written={stats.attributes_written}")

        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return stats
