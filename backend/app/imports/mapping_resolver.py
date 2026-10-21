"""
Database-backed mapping resolution for supplier imports.

Category resolution (strictly supplier-scoped, ID-based):
    supplier + external_category_id  ->  supplier-specific category mapping
    ->  internal Gadgeto category

There are NO global category mappings and NO category-name fallback at
import time.  A supplier category either resolves through its own
supplier-specific mapping or stays UNMAPPED.

Attribute/value resolution priority (highest first) — ALL strictly within
ONE supplier, because every attribute/value mapping is loaded for a single
supplier code (see _load(): JOIN suppliers s ... WHERE s.code = %s):

    1. external-ID mapping (supplier attribute/value ID from the feed)
    2. category-specific mapping for THIS supplier
       (attribute_mappings.category_id = X)
    3. supplier-wide / default mapping for THIS supplier attribute
       (attribute_mappings.category_id IS NULL)
    4. otherwise: UNMAPPED

There is NO "global" step and never a fallback to another supplier's mapping:
`supplier_attributes.supplier_id` is NOT NULL with a foreign key, so a
supplier-less (global) supplier attribute cannot exist.  `category_id IS NULL`
means "this supplier attribute's default", never "shared across suppliers".

External-ID resolution rules (per supplier capability):
  - Brain:       supplier_id + external_id   (category, attribute, value)
  - DC-Link:     supplier_id + external_id   (category, attribute, value)
  - IT-Link:     category: supplier_id + external_id;  attr/value: name-based (no stable IDs)

DC-Link ID fallback (name-based):
  DC-Link OptionID/ValueID are per-(category, attribute-definition) numbers,
  NOT stable global IDs: one attribute name carries many OptionIDs across
  categories ("Колір" — 67 IDs) and one value string carries many ValueIDs.
  The supplier dictionary keeps one row per attribute name, so a strict
  ID-only lookup resolves only a fraction of feed occurrences.  Therefore
  for DC-Link (see NAME_FALLBACK_SUPPLIERS) an ID miss falls through to
  name-based attribute/value resolution.  Category resolution stays
  strictly ID-based for every supplier.

When an external ID is provided to the resolver, it is the primary identity.
Name-based resolution is ONLY used for supplier attributes/values of
ID-less suppliers (IT-Link attr/value) and for NAME_FALLBACK_SUPPLIERS on
ID miss — never for categories.

The resolver preloads every rule once per importer run, so resolution cost is
in-memory -- same model the legacy JSON loader used.
"""

import psycopg2
import psycopg2.extras

from typing import Iterable, Optional, Set

from app.core.db_connect import DB

# Suppliers whose attribute/value external IDs are per-category definition
# numbers rather than stable global IDs.  For these, an external-ID miss
# falls back to name-based attribute/value resolution (same model as the
# IT-Link name-based pipeline).  Category resolution is never affected.
NAME_FALLBACK_SUPPLIERS = frozenset({"dclink"})


class MappingResolver:
    """Preloaded view of the three mapping tables scoped to one supplier.

    All supplier attributes and values are supplier-specific (supplier_id NOT
    NULL).  There is no global/supplier-independent fallback — the resolver
    loads only rows belonging to the current supplier.
    """

    # Class-level defaults so resolver doubles built with object.__new__
    # (test helpers) keep working without these attributes being initialised.
    _ambiguous_attrs: frozenset = frozenset()
    _ambiguous_values: frozenset = frozenset()
    # (supplier_attribute_id, normalised supplier value text) -> [value entries]
    # Scoped index backing the ID-miss fallback in process_attribute.  Always
    # replaced by a fresh dict in _load(), never mutated in place.
    _values_by_sa_text: dict = {}

    def __init__(self, supplier_code: str, dbapi_conn=None):
        self.supplier_code = supplier_code
        # Name-based maps (backward compat, used by IT-Link attr/value)
        self.attrs: dict = {}          # raw_name or (name, category_id) -> entry
        self.values: dict = {}         # (holder_name, raw_value) -> entry
        self.cats: dict = {}           # raw_name -> entry
        # External-ID maps (ID-first)
        self.attrs_by_ext: dict = {}   # external_id -> entry
        self.values_by_ext: dict = {}  # (sa_id, external_id) -> entry
        self.cats_by_ext: dict = {}    # external_id -> entry
        # Name keys that match MORE THAN ONE supplier entity.  A supplier may
        # legitimately publish two attributes/values with the same name and
        # different external IDs; a name lookup cannot tell them apart, so the
        # resolver must report "unmapped" instead of silently picking one.
        # (Category resolution never uses names — see resolve_category.)
        self._ambiguous_attrs: set = set()
        self._ambiguous_values: set = set()
        if dbapi_conn is not None:
            cur = dbapi_conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            try:
                self._load_from_cursor(cur)
            finally:
                cur.close()
        else:
            self._load()

    # ------------------------------------------------------------------ load
    def _load(self) -> None:
        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            self._load_from_cursor(cur)
        finally:
            cur.close()
            conn.close()

    def _load_from_cursor(self, cur) -> None:
        # -- attributes -------------------------------------------------
        cur.execute(
            """SELECT sa.id AS sa_id, sa.supplier_name AS raw,
                      sa.external_id,
                      m.is_active, m.attribute_id,
                      a.name AS internal_name, a.slug AS internal_slug,
                      a.type AS internal_type, m.category_id
               FROM attribute_mappings m
               JOIN supplier_attributes sa ON sa.id = m.supplier_attribute_id
               JOIN suppliers s ON s.id = sa.supplier_id
               LEFT JOIN attributes a ON a.id = m.attribute_id
               WHERE s.code = %s""",
            (self.supplier_code,),
        )
        for r in cur.fetchall():
            raw_name = r["raw"].strip()
            cat_id = r["category_id"]
            if cat_id is not None:
                key = (raw_name, cat_id)
            else:
                key = raw_name
            entry = {
                "sa_id": r["sa_id"],
                "internal_name": r["internal_name"],
                "attribute_id": r["attribute_id"],
                "internal_slug": r.get("internal_slug"),
                "internal_type": r.get("internal_type"),
                "active": r["is_active"],
                "category_id": cat_id,
            }
            # Identity rule: a name shared by two different supplier
            # entities is ambiguous — remember it instead of letting the
            # last row silently win.
            if key in self.attrs and self.attrs[key]["sa_id"] != r["sa_id"]:
                self._ambiguous_attrs.add(key)
            self.attrs[key] = entry
            if cat_id is None and raw_name not in self.attrs:
                self.attrs[raw_name] = entry
            elif cat_id is None and self.attrs[raw_name]["sa_id"] != r["sa_id"]:
                self._ambiguous_attrs.add(raw_name)

            # External-ID map
            ext_id = r["external_id"]
            if ext_id is not None:
                ext_id = ext_id.strip()
                if ext_id and ext_id not in self.attrs_by_ext:
                    self.attrs_by_ext[ext_id] = entry

        # -- values -----------------------------------------------------
        self._values_by_sa_text = {}
        cur.execute(
            """SELECT ha.id AS sa_id, ha.supplier_name AS holder,
                      ha.external_id AS holder_external_id,
                      sav.id AS sav_id, sav.supplier_value AS raw_value,
                      sav.external_id,
                      m.is_active, m.attribute_value_id,
                      av.value AS value_name
               FROM attribute_value_mappings m
               JOIN supplier_attribute_values sav ON sav.id = m.supplier_attribute_value_id
               JOIN supplier_attributes ha ON ha.id = sav.supplier_attribute_id
               JOIN suppliers s ON s.id = ha.supplier_id
               LEFT JOIN attribute_values av ON av.id = m.attribute_value_id
               WHERE s.code = %s""",
            (self.supplier_code,),
        )
        for r in cur.fetchall():
            holder = r["holder"].strip()
            raw_val = r["raw_value"].strip()
            key = (holder, raw_val)
            ventry = {
                "sav_id": r["sav_id"],
                "value_name": r["value_name"],
                "active": r["is_active"],
                "sa_id": r["sa_id"],
            }
            # Same identity rule as attributes: a value name shared by two
            # different source values is ambiguous, never a silent guess.
            if key in self.values and self.values[key]["sav_id"] != r["sav_id"]:
                self._ambiguous_values.add(key)
            self.values[key] = ventry

            # External-ID map for value: (sa_id, external_id) -> entry
            val_ext = r["external_id"]
            if val_ext is not None:
                val_ext = val_ext.strip()
                if val_ext:
                    vk = (r["sa_id"], val_ext)
                    if vk not in self.values_by_ext:
                        self.values_by_ext[vk] = ventry

            # Scoped text map: (sa_id, raw_value) -> entries of THIS
            # supplier attribute only.  It is deliberately NOT keyed by
            # supplier name, so a value can never borrow a mapping that
            # belongs to a different supplier attribute (this is what keeps
            # overloaded names such as ERC "Тип" safe).
            self._values_by_sa_text.setdefault(
                (r["sa_id"], raw_val), []
            ).append(ventry)

        # -- categories ------------------------------------------------
        # Strictly supplier-scoped: only mappings that belong to this
        # supplier.  No global (supplier_id IS NULL) category rows exist.
        cur.execute(
            """SELECT sc.id AS sc_id, sc.supplier_name AS raw,
                      sc.external_id,
                      m.is_active, m.category_id,
                      c.name AS internal_name
                FROM category_mappings m
                JOIN supplier_categories sc ON sc.id = m.supplier_category_id
                JOIN suppliers s ON s.id = sc.supplier_id
                LEFT JOIN categories c ON c.id = m.category_id
                WHERE s.code = %s""",
            (self.supplier_code,),
        )
        for r in cur.fetchall():
            raw_name = r["raw"].strip()
            centry = {
                "sc_id": r["sc_id"],
                "category_id": r["category_id"],
                "internal_name": r["internal_name"],
                "active": r["is_active"],
                "specific": True,
            }
            self.cats[raw_name] = centry

            # External-ID map for category (ID-only resolution)
            ext_id = r["external_id"]
            if ext_id is not None:
                ext_id = ext_id.strip()
                if ext_id:
                    self.cats_by_ext[ext_id] = centry

        self._enum_by_attr: dict[int, dict[str, str]] = {}
        if self.supplier_code == "royaltoys":
            attr_ids = {
                int(e["attribute_id"])
                for e in self.attrs.values()
                if e.get("attribute_id") is not None
            }
            if attr_ids:
                cur.execute(
                    """SELECT attribute_id, value FROM attribute_values
                       WHERE attribute_id = ANY(%s) AND is_active IS NOT FALSE""",
                    (list(attr_ids),),
                )
                for r in cur.fetchall():
                    aid = int(r["attribute_id"])
                    val = (r["value"] or "").strip()
                    if val:
                        self._enum_by_attr.setdefault(aid, {})[val.lower()] = val

    # ------------------------------------------------------------- public API
    def has_rules(self) -> bool:
        """False => caller should fall back to the legacy JSON pipeline."""
        return bool(self.attrs or self.values or self.cats)

    def resolve_category(self, external_id: str | None = None) -> str | None:
        """Resolve a supplier category by its external ID (ID-only).

        The resolution is supplier-scoped: only this supplier's own
        category mappings participate.  There is deliberately NO
        category-name fallback — an unknown/disabled/NULL-target mapping
        yields None (UNMAPPED), never a name-based guess.

        Args:
            external_id: Supplier's stable category ID.

        Returns:
            Internal category name, or None if the source category is
            unmapped / the mapping is disabled / the target is pending.
        """
        if external_id is None or not str(external_id).strip():
            return None
        eid = str(external_id).strip()
        entry = self.cats_by_ext.get(eid)
        if entry is not None and entry["active"] and entry["internal_name"]:
            return entry["internal_name"]
        return None  # ID expected but no (active, resolved) mapping -> unmapped

    def _scoped_value_entry(self, sa_id, value):
        """Look up a value mapping INSIDE one supplier attribute.

        Scope is ``(supplier_attribute_id, normalised supplier value text)``
        and the text comparison is the same strip-only rule the name path
        uses - no case folding, no unit/punctuation removal, no fuzzy or
        substring matching.

        Returns ``(entry, ambiguous)``:
          * ``(entry, False)``  exactly one internal target -> use it
          * ``(None,  False)``  nothing mapped in this scope
          * ``(None,  True)``   two or more distinct targets -> never guess
        """
        if not sa_id:
            return None, False
        candidates = self._values_by_sa_text.get((sa_id, value)) or []
        targets = {c["value_name"] for c in candidates}
        if len(targets) == 1:
            return candidates[0], False
        if len(targets) > 1:
            return None, True
        return None, False

    def process_attribute(self, supplier_name: str, supplier_value: str,
                          category_id: int | None = None,
                          supplier_attr_external_id: str | None = None,
                          supplier_value_external_id: str | None = None):
        """Resolve a supplier attribute to an internal attribute name.

        External-ID resolution (Brain/DC-Link):
          - supplier_attr_external_id provided -> resolve by ID first.
          - ID miss -> ATTR_UNKNOWN_NAME, except for NAME_FALLBACK_SUPPLIERS
            (e.g. DC-Link) where resolution falls back to names.

        Name-based resolution (IT-Link attr/value, DC-Link on ID miss):
          - supplier_attr_external_id is None -> existing name-based logic.

        Returns:
            (internal_name, internal_value)  -- successful mapping.
            ATTR_SKIP                        -- skip this attribute.
            ATTR_UNKNOWN_NAME                -- attribute name not mapped.
            ATTR_UNKNOWN_VALUE               -- attribute known but value not mapped.
        """
        from app.imports.attribute_processor import (
            ATTR_SKIP, ATTR_UNKNOWN_NAME, ATTR_UNKNOWN_VALUE,
        )
        name = (supplier_name or "").strip()
        value = str(supplier_value or "").strip()
        if not name or not value:
            return ATTR_SKIP

        # -- Attribute resolution ------------------------------------------
        entry = None

        # Priority 1: external-ID resolution (when ID provided)
        if supplier_attr_external_id is not None and str(supplier_attr_external_id).strip():
            eid = str(supplier_attr_external_id).strip()
            entry = self.attrs_by_ext.get(eid)
            if entry is not None and entry.get("category_id") not in (None, category_id):
                # ID belongs to a mapping scoped to a different internal
                # category — treat as a miss so category-scoped mappings
                # resolve deterministically via the name path below.
                entry = None
            if entry is None and self.supplier_code not in NAME_FALLBACK_SUPPLIERS:
                return ATTR_UNKNOWN_NAME  # ID expected but no mapping -> unmapped
            # For NAME_FALLBACK_SUPPLIERS an ID miss falls through to the
            # name-based priorities below: DC-Link OptionIDs are per-category
            # definition numbers, one attribute name carries many of them.

        # Priority 2: category-specific mapping (name-based)
        if entry is None and category_id is not None:
            key = (name, category_id)
            if key in self._ambiguous_attrs:
                return ATTR_UNKNOWN_NAME
            entry = self.attrs.get(key)

        # Priority 3: global name-based mapping
        if entry is None:
            if name in self._ambiguous_attrs:
                return ATTR_UNKNOWN_NAME
            entry = self.attrs.get(name)

        if entry is None:
            return ATTR_UNKNOWN_NAME
        if not entry["active"] or entry["internal_name"] is None:
            return ATTR_SKIP
        internal = entry["internal_name"]

        # -- Value resolution ------------------------------------------------
        ventry = None

        # Priority 1: value external-ID resolution
        if supplier_value_external_id is not None and str(supplier_value_external_id).strip():
            veid = str(supplier_value_external_id).strip()
            sa_id = entry.get("sa_id")
            if sa_id:
                ventry = self.values_by_ext.get((sa_id, veid))
            if ventry is None and sa_id:
                # Scoped text fallback, still INSIDE this supplier attribute.
                # A supplier value ID can be re-issued for the same meaning
                # across categories (ERC publishes several value ids for one
                # value text), so an ID miss must not discard a mapping that
                # already exists for this exact supplier attribute.
                ventry, ambiguous = self._scoped_value_entry(sa_id, value)
                if ambiguous:
                    return ATTR_UNKNOWN_VALUE
            if ventry is None and self.supplier_code not in NAME_FALLBACK_SUPPLIERS:
                return ATTR_UNKNOWN_VALUE  # ID expected but no value mapping
            # NAME_FALLBACK_SUPPLIERS: an ID miss falls through to name-based
            # value resolution (DC-Link ValueIDs are unstable across categories).

        # Priority 2: name-based value resolution
        if ventry is None:
            key = (name, value)
            if key in self._ambiguous_values:
                ventry = None
                ambiguous_name = True
            else:
                ventry = self.values.get(key)
                ambiguous_name = False
        else:
            ambiguous_name = False

        # Priority 2b: scoped text fallback for suppliers that publish no value
        # id at all (ERC TYPE_FLOAT/STRING/BOOLEAN), and for values whose
        # supplier_name key is ambiguous.  Those could previously only use the
        # supplier_name index, which is ambiguous whenever several same-named
        # supplier attributes share the value text.  This runs even when the
        # name key was ambiguous, because it is strictly narrower (one
        # supplier_attribute_id) and re-checks ambiguity inside that scope, so
        # it can never cross into a different attribute (ERC "Тип" targets 7
        # internal attributes and stays safe).
        if ventry is None:
            ventry, ambiguous = self._scoped_value_entry(entry.get("sa_id"), value)
            if ambiguous:
                return ATTR_UNKNOWN_VALUE

        if ventry is not None:
            if not ventry["active"]:
                return ATTR_SKIP
            return (internal, ventry["value_name"] or value)

        if self.supplier_code == "royaltoys":
            from app.imports.royaltoys_value_passthrough import try_value_passthrough

            pt = try_value_passthrough(
                internal_name=internal,
                attribute_id=entry.get("attribute_id"),
                internal_type=entry.get("internal_type"),
                param_name=name,
                supplier_value=value,
                enum_by_attr=getattr(self, "_enum_by_attr", {}),
            )
            if pt is not None:
                return pt

        return ATTR_UNKNOWN_VALUE


def _attr_id_of(row) -> int:
    """Read ``attribute_id`` from a row regardless of cursor row factory.

    The scope loader is called with both a plain tuple cursor and a
    ``RealDictCursor``, so it must not assume dict access.
    """
    if isinstance(row, dict):
        return int(row["attribute_id"])
    return int(row[0])


# ---------------------------------------------------------------- scope loader
def load_supplier_owned_attribute_scope(
    cur,
    supplier_id: int,
    *,
    exclude_supplier_attribute_external_ids: Optional[Iterable[str]] = None,
) -> Set[int]:
    """Internal attribute ids owned by ONE supplier's mappings.

    This is the authoritative delete scope for a supplier content/full import.
    A ``product_attributes`` row carries only an INTERNAL ``attribute_id`` — the
    table has no provenance/source column — so ownership can only be recovered
    by walking back through the mapping chain:

        product_attributes.attribute_id
            -> attribute_mappings.attribute_id
            -> attribute_mappings.supplier_attribute_id
            -> supplier_attributes.supplier_id  == THIS supplier

    Ownership therefore ALWAYS resolves through ``supplier_attributes.supplier_id``.
    ``supplier_attributes.external_id`` is unique only *within* one supplier
    (partial unique index ``uq_supplier_attributes_scope_external_id``), so two
    suppliers may legitimately publish the same external id.  Never scope by
    external id alone.

    Every mapping row is considered, INCLUDING ``is_active = false`` ones: a
    deactivated mapping still carries the internal attribute it used to target,
    and its previously materialized rows must be retired.  (A mapping row that
    was physically DELETED leaves no trace — that residual case is a documented
    structural gap.)

    ``exclude_supplier_attribute_external_ids`` removes internal attributes
    owned by the same supplier's PRICE feed (its ``warranty``/``country``/...).
    The price feed is not an authoritative source for content, so a content pass
    must never delete those rows.

    Returns a set of internal attribute ids, empty when the supplier owns none.
    """
    cur.execute(
        """
        SELECT DISTINCT am.attribute_id
        FROM attribute_mappings am
        JOIN supplier_attributes sa ON sa.id = am.supplier_attribute_id
        WHERE sa.supplier_id = %s AND am.attribute_id IS NOT NULL
        """,
        (supplier_id,),
    )
    scope: Set[int] = {_attr_id_of(row) for row in cur.fetchall()}

    excluded = [str(x).strip()
                for x in (exclude_supplier_attribute_external_ids or ())
                if str(x or "").strip()]
    if excluded:
        cur.execute(
            """
            SELECT DISTINCT am.attribute_id
            FROM attribute_mappings am
            JOIN supplier_attributes sa ON sa.id = am.supplier_attribute_id
            WHERE sa.supplier_id = %s
              AND am.attribute_id IS NOT NULL
              AND sa.external_id = ANY(%s)
            """,
            (supplier_id, excluded),
        )
        scope -= {_attr_id_of(row) for row in cur.fetchall()}
    return scope

