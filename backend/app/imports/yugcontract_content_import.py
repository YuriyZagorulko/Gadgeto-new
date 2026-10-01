"""YUGCONTRACT ``get-content-goods`` -> ``product_attributes``.

The missing link between the two YUGCONTRACT feeds:

    get-price          -> products / categories / commercial data
    get-content-goods  -> technical characteristics (``goods[].params[]``)

The semantic mapping between YUGCONTRACT parameters and the internal catalog
already exists and is authoritative (see ``yugcontract_mapping_data``).  This
module only *reads* that mapping and applies it; it never creates, renames or
otherwise edits a mapping.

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

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

SUPPLIER_ID = 5
SUPPLIER_CODE = "yugcontract"


# --------------------------------------------------------------------- results
@dataclass
class ResolvedContent:
    """Resolved characteristics for one product."""

    product_id: int
    #: (internal_attribute_id, internal_value_id, value_text) in write order
    rows: List[Tuple[int, Optional[int], str]] = field(default_factory=list)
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
        return out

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


# ------------------------------------------------------------------ persistence
def write_product_content(cur, product_id: int,
                          rows: List[Tuple[int, Optional[int], str]],
                          *, replace: bool = True) -> int:
    """Write resolved rows to ``product_attributes`` for one product.

    ``replace`` refreshes the attributes this pass is about to write, so a
    re-import converges on the current feed instead of accumulating stale
    duplicates.  The refresh is deliberately SCOPED to the attribute ids in
    ``rows`` — it never issues a blanket ``DELETE ... WHERE product_id = ...``.

    A blanket delete would be wrong here: the YUGCONTRACT price feed writes its
    own rows into the same table (``Гарантія``/``Стан`` from the ``warranty`` and
    ``type`` price fields) via ``ImportRunner._upsert_attributes``.  Wiping the
    product on every content pass would destroy those price-feed attributes for
    every product the content feed does not fully re-cover.  Scoping the delete
    keeps the two feeds additive and keeps the pass idempotent.

    A product with no resolved rows writes nothing and deletes nothing, so a
    failed or empty content response can never wipe real data.
    """
    if not rows:
        return 0
    if replace:
        attr_ids = sorted({int(attr_id) for attr_id, _, _ in rows})
        cur.execute(
            "DELETE FROM product_attributes WHERE product_id=%s"
            " AND attribute_id = ANY(%s)",
            (product_id, attr_ids),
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
                if not resolved.rows:
                    continue
                if dry_run:
                    stats.attributes_written += len(resolved.rows)
                else:
                    stats.attributes_written += write_product_content(
                        cur, product_id, resolved.rows)
                stats.products_updated += 1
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
