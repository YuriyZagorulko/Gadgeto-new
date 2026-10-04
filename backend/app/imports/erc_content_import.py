"""ERC Content API (api.erc.ua) -> ``product_attributes``.

The missing link between the two ERC feeds:

    connect.erc.ua specprice/DoExport -> dealer price, stock, EAN, warranty
    api.erc.ua      /v1/ware/...      -> technical characteristics
                                          (``groups[].items[]``)

Why the content feed is separate
--------------------------------
``specprice/DoExport`` (v1.40, InfoType=6) publishes a flat price record per SKU
and carries **no** product-characteristics dictionary and no description, so the
existing ERC importer cannot invent attributes.  The Content API publishes the
characteristics but deliberately publishes **no stock and no dealer price** —
ERC's own documentation says so, and the live responses confirm it: the only
monetary fields are ``ercRrcPrice``/``oldPrice`` (RRP, identical to the old
feed's ``RRP_UAH``) and ``amount`` is a bucket label such as ``"<500"``, not a
quantity.  Both feeds are therefore required; this module is only the content
half.

Identity (ID-first, per ``.cline/skills/mapping-domain``)
----------------------------------------------------------
* **Product join**: the SKU.  ``ware.sku[].code`` is byte-identical to the price
  feed's ``code`` and to ``supplier_products.supplier_sku`` (and therefore to
  ``products.sku`` = ``ERC-<supplier_sku>``).  60/60 sampled DB SKUs resolved.
  The Content API's own ``ware.id`` is a different namespace (e.g. 310174), and
  so are its ``categoryId`` (636) and ``vendor.id`` (2355) versus the price
  feed's dotted ``subCategoryId`` (``105.01.14.04``) and ``vendorId`` (1298);
  none of them may be used to join the two feeds.
* **Attribute identity**: ``groups[].items[].id``.  ERC states these ids are
  stable, and a 25-category sweep found 867 distinct ids with zero id reused
  across categories and zero ids carrying two different titles, so the id alone
  is a sound dictionary key.
* **Value identity**: ``values[].id`` for ``TYPE_SET``.  Scalar types
  (``TYPE_FLOAT``/``TYPE_STRING``/``TYPE_BOOLEAN``) publish no value id, so those
  resolve by value text, still strictly inside this supplier.

Nothing here creates internal attributes, values or mappings.  An unmapped ERC
attribute is reported and skipped; only an existing ``attribute_mappings`` row
of THIS supplier can target an internal attribute.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from app.imports.attribute_processor import (
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)

SUPPLIER_ID = 4
SUPPLIER_CODE = "erc"
DEFAULT_LANG = "uk"

#: ERC value types, as observed on the live catalogue.
TYPE_SET = "TYPE_SET"
TYPE_FLOAT = "TYPE_FLOAT"
TYPE_STRING = "TYPE_STRING"
TYPE_BOOLEAN = "TYPE_BOOLEAN"

_BOOL_TRUE = "Так"
_BOOL_FALSE = "Ні"
_BOOL_TRUE_VALUES = {"1", "true", "так", "yes", "та"}


def _text(value: Any) -> str:
    """Normalise supplier text: collapse whitespace, drop NBSP."""
    if value is None:
        return ""
    return " ".join(str(value).replace(" ", " ").split())


def _external_id(value: Any) -> str:
    """Keep an ERC id as a string (ids arrive as JSON integers)."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return _text(value)


def normalize_value_text(value: Any) -> str:
    """Canonical comparison form for a supplier attribute value.

    Used ONLY to compare against a stored supplier value / internal value; the
    stored text itself is never rewritten.
    """
    return _text(value).strip().casefold()
def _apply_format(value: Any, fmt: Any) -> str:
    """Render a scalar value through ERC's printf-style ``format`` template.

    ERC publishes e.g. ``value=300, format="%s м"``.  A malformed template must
    never break an import, so any formatting failure falls back to the raw
    value, and a template that would collapse to nothing keeps the raw value.
    """
    raw = _text(value)
    template = _text(fmt)
    if not template or "%" not in template:
        return raw
    try:
        rendered = _text(template % raw)
    except (TypeError, ValueError):
        return raw
    return rendered or raw


def _render_scalar(item: dict) -> str:
    """Render the single value of a non-TYPE_SET item."""
    kind = _text(item.get("type"))
    value = item.get("value")
    if kind == TYPE_BOOLEAN:
        token = _text(value).casefold()
        if token in _BOOL_TRUE_VALUES:
            return _BOOL_TRUE
        if token in {"0", "false", "ні", "no", "нет"}:
            return _BOOL_FALSE
        return _text(value)
    if kind in (TYPE_FLOAT, TYPE_STRING):
        return _apply_format(value, item.get("format"))
    return _text(value)


@dataclass
class ERCContentValue:
    """One value of one characteristic.

    ``external_id`` is ``None`` for scalar types, which ERC publishes without a
    value id; that absence is the documented signal to resolve by value text.
    """

    external_id: Optional[str]
    text: str


@dataclass
class ERCContentAttribute:
    """One characteristic of one ware."""

    external_id: str
    name: str
    type: str = ""
    primary: bool = False
    values: List[ERCContentValue] = field(default_factory=list)
def _parse_values(item: dict) -> List[ERCContentValue]:
    """Extract the values of one ``groups[].items[]`` entry."""
    kind = _text(item.get("type"))
    raw_values = item.get("values")

    if isinstance(raw_values, list):
        parsed: List[ERCContentValue] = []
        for entry in raw_values:
            if isinstance(entry, dict):
                text = _text(entry.get("value"))
                vid = _external_id(entry.get("id"))
            else:
                text = _text(entry)
                vid = ""
            if text:
                parsed.append(ERCContentValue(external_id=vid or None, text=text))
        if parsed:
            return parsed
        # A TYPE_SET with an empty array carries no information; falling through
        # to the scalar rendering keeps a stray ``value`` from being lost.

    if kind == TYPE_SET:
        # TYPE_SET values always arrive in ``values[]``; an empty set is empty.
        return []

    rendered = _render_scalar(item)
    return [ERCContentValue(external_id=None, text=rendered)] if rendered else []


def parse_ware_attributes(ware: dict) -> List[ERCContentAttribute]:
    """Flatten one ware's ``groups[]`` into a flat list of characteristics.

    The group (``id``/``title``) is presentation metadata only: the group id is
    NOT part of the attribute identity, because an attribute id is unique across
    groups and categories (verified across a 25-category sweep).  An item with
    no id or no title is skipped; an item whose values are all empty is still
    kept, so the dictionary learns the attribute and the mapper reports it as
    value-unmapped rather than silently dropping the characteristic.
    """
    if not isinstance(ware, dict):
        return []
    groups = ware.get("groups")
    if not isinstance(groups, list):
        return []

    out: List[ERCContentAttribute] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        items = group.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            external_id = _external_id(item.get("id"))
            name = _text(item.get("title"))
            if not external_id or not name:
                continue
            out.append(
                ERCContentAttribute(
                    external_id=external_id,
                    name=name,
                    type=_text(item.get("type")),
                    primary=bool(item.get("primary")),
                    values=_parse_values(item),
                )
            )
    return out


def ware_skus(ware: dict) -> List[str]:
    """Return every SKU the Content API publishes for this ware.

    ``sku`` is an array of ``{"code": ...}``; a single-code ware is still
    wrapped in an array, but a bare string is tolerated.
    """
    if not isinstance(ware, dict):
        return []
    raw = ware.get("sku")
    codes: List[str] = []
    if isinstance(raw, list):
        for entry in raw:
            code = _text(entry.get("code")) if isinstance(entry, dict) else _text(entry)
            if code:
                codes.append(code)
    elif isinstance(raw, str) and raw.strip():
        codes.append(raw.strip())
    return list(dict.fromkeys(codes))


def ware_description(ware: dict) -> Tuple[str, str]:
    """Return ``(short_description, full_description)`` for one ware."""
    if not isinstance(ware, dict):
        return "", ""
    short = _text(ware.get("description"))
    full = _text(ware.get("descriptionFull")) if ware.get("descriptionFull") else ""
    return short, full


def ware_images(ware: dict) -> List[str]:
    """Collect the ware's image URLs (``image`` plus ``images[].src``)."""
    if not isinstance(ware, dict):
        return []
    urls: List[str] = []

    def _add(candidate: Any) -> None:
        url = _text(candidate)
        if url.startswith(("http://", "https://")) and url not in urls:
            urls.append(url)

    _add(ware.get("image"))
    images = ware.get("images")
    if isinstance(images, list):
        for entry in images:
            if isinstance(entry, dict):
                _add(entry.get("src") or entry.get("url"))
            else:
                _add(entry)
    return urls


# --------------------------------------------------------------- statistics
@dataclass
class ERCContentStats:
    """Aggregate counters for one ERC content pass."""

    wares_received: int = 0
    wares_matched: int = 0
    wares_without_product: int = 0
    pages_fetched: int = 0
    attributes_seen: int = 0
    attributes_unmapped: int = 0
    attributes_skipped: int = 0
    values_unmapped: int = 0
    attributes_written: int = 0
    products_updated: int = 0
    duplicate_rows: int = 0
    dictionary_attributes: int = 0
    dictionary_values: int = 0
    errors: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ResolvedRow:
    """One resolved ``product_attributes`` row."""

    attribute_id: int
    attribute_value_id: Optional[int]
    value_text: str


@dataclass
class ResolvedWare:
    """Resolution result for one ware."""

    product_id: int
    rows: List[ResolvedRow] = field(default_factory=list)
    #: Internal attributes this ware TARGETED, whether or not their value
    #: resolved.  This is the refresh scope, so a value that stops resolving
    #: retires its stale row instead of living forever.
    scoped_attr_ids: Set[int] = field(default_factory=set)
    #: True when this ware's payload was successfully retrieved AND is
    #: structurally valid (``groups`` is a list, even if empty).  Separates
    #: AUTHORITATIVE EMPTY content (clear the supplier-owned scope) from a
    #: MALFORMED payload (leave everything alone).
    authoritative: bool = False
    attributes_seen: int = 0
    attributes_unmapped: int = 0
    attributes_skipped: int = 0
    values_unmapped: int = 0


# ------------------------------------------------------------------- lookup
class InternalCatalogIndex:
    """Read-only, preloaded ``attributes`` / ``attribute_values`` lookup.

    The mapping resolver returns internal *names*; this index turns them into
    ids.  Both lookups are safe because the catalog enforces uniqueness:
    ``uq_attributes_normalized_name`` and
    ``uq_attribute_values_attr_normalized_value`` (migration-verified: 963/963
    distinct attribute names, 22879/22879 distinct value pairs).

    A name with no row resolves to ``None`` — the import then SKIPS the
    attribute instead of creating it.
    """

    def __init__(self) -> None:
        self.attributes: Dict[str, int] = {}
        self.values: Dict[Tuple[int, str], int] = {}
        self.loaded = False

    @classmethod
    def load(cls, cur) -> "InternalCatalogIndex":
        import psycopg2.extras  # noqa: F401  (documents the cursor contract)

        self = cls()
        cur.execute("SELECT id, name FROM attributes")
        for row in cur.fetchall():
            key = normalize_value_text(row["name"])
            if key:
                self.attributes.setdefault(key, row["id"])
        cur.execute("SELECT id, attribute_id, value FROM attribute_values")
        for row in cur.fetchall():
            key = (row["attribute_id"], normalize_value_text(row["value"]))
            self.values.setdefault(key, row["id"])
        self.loaded = True
        return self

    def attribute_id(self, name: str) -> Optional[int]:
        return self.attributes.get(normalize_value_text(name))

    def value_id(self, attribute_id: int, value: str) -> Optional[int]:
        return self.values.get((attribute_id, normalize_value_text(value)))


# --------------------------------------------------------------- resolution
def _scoped_attr_id(
    resolver,
    index: InternalCatalogIndex,
    attribute: ERCContentAttribute,
    internal_category_id: Optional[int],
) -> Optional[int]:
    """Internal attribute id this characteristic targets, ignoring its value.

    Used when the attribute maps but its VALUE does not.  Kept for telemetry
    (``ResolvedWare.scoped_attr_ids``); the authoritative DELETE scope is the
    supplier-owned scope loaded by :func:`import_content`, not this set.

    Resolution stays on the resolver's public API — an unmapped value cannot
    name the attribute on its own, so the first published value is used purely
    as the probe.  The outcome is only used for its attribute half; the value is
    never written.

    Returns ``None`` when the attribute itself does not resolve.
    """
    if not attribute.values:
        return None
    probe = attribute.values[0]
    outcome = resolver.process_attribute(
        attribute.name,
        probe.text,
        category_id=internal_category_id,
        supplier_attr_external_id=attribute.external_id,
        supplier_value_external_id=probe.external_id,
    )
    if not isinstance(outcome, tuple) or len(outcome) != 2:
        return None
    return index.attribute_id(outcome[0])


def resolve_ware(
    attributes: List[ERCContentAttribute],
    product_id: int,
    resolver,
    index: InternalCatalogIndex,
    internal_category_id: Optional[int] = None,
    ware: Optional[dict] = None,
) -> ResolvedWare:
    """Resolve one ware's characteristics into ``product_attributes`` rows.

    Mapping itself is delegated wholesale to the shared
    :class:`app.imports.mapping_resolver.MappingResolver`, loaded for
    ``supplier_code="erc"``.  That preserves the project precedence exactly:

    1. ``supplier_id + external_id`` (ERC item id) — primary
    2. category-specific mapping for THIS supplier
    3. supplier-wide default mapping for THIS supplier attribute
    4. otherwise UNMAPPED -> the attribute is skipped

    ERC is not in ``NAME_FALLBACK_SUPPLIERS``, so a published attribute id is
    never abandoned in favour of a name match: an id without a mapping stays
    unmapped, exactly as the mapping-domain rules require.

    Values carry ``values[].id`` for ``TYPE_SET``; scalar types have no value
    id and pass ``None``, which makes the resolver fall back to the value text
    inside this supplier only.

    Nothing is created here: a resolved internal name with no catalog row, or a
    value with no matching internal value, contributes no row.
    """
    out = ResolvedWare(product_id=product_id)
    seen: set = set()

    # A ware that arrived with a usable ``groups`` list is AUTHORITATIVE for
    # this product, even when that list is empty or nothing resolves.  A ware
    # without a usable ``groups`` list is malformed and must leave the stored
    # state untouched.
    if isinstance(ware, dict) and isinstance(ware.get("groups"), list):
        out.authoritative = True

    for attribute in attributes:
        out.attributes_seen += 1

        if not attribute.values:
            # The dictionary row is still created upstream; there is simply
            # nothing to write for this product.
            out.values_unmapped += 1
            continue

        for value in attribute.values:
            outcome = resolver.process_attribute(
                attribute.name,
                value.text,
                category_id=internal_category_id,
                supplier_attr_external_id=attribute.external_id,
                supplier_value_external_id=value.external_id,
            )
            if outcome in (ATTR_SKIP, ATTR_UNKNOWN_NAME):
                out.attributes_skipped += 1
                continue
            if outcome == ATTR_UNKNOWN_VALUE:
                # The attribute itself resolves; only its VALUE is unmapped.  It
                # is therefore still in refresh scope, so a value mapping that is
                # later removed retires its stale row instead of lingering.
                scoped = _scoped_attr_id(resolver, index, attribute,
                                         internal_category_id)
                if scoped is not None:
                    out.scoped_attr_ids.add(scoped)
                out.values_unmapped += 1
                continue

            internal_name, internal_value = outcome
            attribute_id = index.attribute_id(internal_name)
            if attribute_id is None:
                # The mapping points at a name the catalog does not hold. Do
                # not create it - report and skip.
                out.attributes_unmapped += 1
                continue

            # The attribute IS mapped and targets a real internal attribute, so
            # this pass owns that attribute's row on this product.  Record it
            # BEFORE value resolution so a value that stops resolving can retire
            # its stale row.
            out.scoped_attr_ids.add(int(attribute_id))

            value_id = index.value_id(attribute_id, internal_value)
            key = (attribute_id, value_id, internal_value)
            if key in seen:
                continue
            seen.add(key)
            out.rows.append(
                ResolvedRow(
                    attribute_id=attribute_id,
                    attribute_value_id=value_id,
                    value_text=internal_value,
                )
            )
    return out


# --------------------------------------------------------------- persistence
def write_product_content(cur, product_id: int, rows: List[ResolvedRow],
                          *, scope_attr_ids: Optional[Set[int]] = None) -> int:
    """Write resolved rows to ``product_attributes`` for one product.

    ``scope_attr_ids`` is the AUTHORITATIVE supplier-owned delete scope (see
    ``load_supplier_owned_attribute_scope``).  Everything inside it is removed
    and replaced by ``rows``, making a content/full import an authoritative
    synchronization rather than an accumulating merge: an attribute the supplier
    no longer sends, an attribute whose mapping was deactivated and a value
    whose mapping disappeared all disappear, including the fully empty case.

    The scope comes from the MAPPING TABLES (walking
    ``attribute_mappings -> supplier_attributes -> supplier_id``), never from the
    rows currently stored, because ``product_attributes`` has no provenance
    column.  It therefore never touches attributes owned by no supplier
    (manually assigned) or by another supplier.

    An EMPTY scope deletes nothing, so a supplier that owns no mapped attribute
    can never wipe a product.

    Ownership rule (a content pass may only write INSIDE its scope)
    ------------------------------------------------------------
    Rows whose internal attribute is outside ``scope_attr_ids`` are DROPPED, not
    written.  An internal attribute can be reachable from BOTH a supplier's price
    feed and its content feed; the price pass owns that row and runs first, so a
    content INSERT of the same ``(product_id, attribute_id, attribute_value_id)``
    violates ``uq_pa_product_attr_value`` and aborts the whole content pass.
    Filtering to the scope gives each internal attribute exactly one owning feed.
    """
    scope = set(scope_attr_ids or ())
    if scope_attr_ids is None:
        scope = {int(row.attribute_id) for row in rows}
    if not scope and not rows:
        return 0

    if scope:
        rows = [row for row in rows if int(row.attribute_id) in scope]
        cur.execute(
            "DELETE FROM product_attributes WHERE product_id=%s"
            " AND attribute_id = ANY(%s)",
            (product_id, sorted(scope)),
        )
    for row in rows:
        cur.execute(
            """INSERT INTO product_attributes
                (product_id, attribute_id, attribute_value_id, value_text,
                 created_at, updated_at)
               VALUES (%s,%s,%s,%s,NOW(),NOW())
               ON CONFLICT DO NOTHING""",
            (product_id, row.attribute_id, row.attribute_value_id, row.value_text),
        )
    return len(rows)


def load_product_index(cur, skus: List[str]) -> Dict[str, int]:
    """Map ERC SKU -> internal ``products.id`` for supplier 4.

    The join is strictly on ``supplier_products.supplier_sku``, i.e. the very
    field the price feed wrote and the very field that produced
    ``products.sku = 'ERC-' || supplier_sku``.  There is no name, title or EAN
    fallback: a ware whose SKU is unknown here is reported as unmatched, never
    guessed.  Rows without a linked product are skipped.
    """
    index: Dict[str, int] = {}
    if not skus:
        return index
    chunk = 900
    for i in range(0, len(skus), chunk):
        part = skus[i:i + chunk]
        cur.execute(
            """SELECT supplier_sku, product_id
               FROM supplier_products
               WHERE supplier_id = %s
                 AND supplier_sku = ANY(%s)
                 AND product_id IS NOT NULL""",
            (SUPPLIER_ID, part),
        )
        for row in cur.fetchall():
            if row["supplier_sku"]:
                index[str(row["supplier_sku"])] = row["product_id"]
    return index


def load_product_categories(cur, product_ids: List[int]) -> Dict[int, Optional[int]]:
    """Return one internal category id per product (the first link wins)."""
    mapping: Dict[int, Optional[int]] = {}
    if not product_ids:
        return mapping
    chunk = 900
    for i in range(0, len(product_ids), chunk):
        part = product_ids[i:i + chunk]
        cur.execute(
            """SELECT product_id, category_id FROM product_categories
               WHERE product_id = ANY(%s)""",
            (part,),
        )
        for row in cur.fetchall():
            mapping.setdefault(row["product_id"], row["category_id"])
    return mapping


# ---------------------------------------------------------------- dictionary
def sync_supplier_dictionary(sync, wares: List[dict]) -> Tuple[int, int]:
    """Register ERC characteristics in ``supplier_attributes`` (+ values).

    Uses the shared :class:`app.imports.supplier_dict_sync.SupplierDictSync`, so
    the ID-first identity rule applies unchanged: a row is keyed by
    ``(supplier_id, external_id)`` and the name is only ever used to adopt a row
    that has no external id yet.

    This creates SUPPLIER dictionary rows only.  It creates no internal
    attribute, no internal value and no mapping — an admin creates mappings in
    the existing UI.  Running it is therefore a prerequisite for the mapping to
    become usable, and is idempotent.
    """
    attributes = 0
    values = 0
    seen_attrs: set = set()
    for ware in wares:
        for attribute in parse_ware_attributes(ware):
            if attribute.external_id in seen_attrs:
                continue
            seen_attrs.add(attribute.external_id)
            supplier_attribute_id = sync.sync_attribute(
                external_id=attribute.external_id, name=attribute.name,
            )
            if not supplier_attribute_id:
                continue
            attributes += 1
            for value in attribute.values:
                # Scalar types publish no value id; SupplierDictSync stores a
                # text-only row for them, which is exactly what the text-based
                # value lookup needs.
                sync.sync_value(
                    supplier_attribute_id=supplier_attribute_id,
                    external_id=value.external_id,
                    value=value.text,
                )
                values += 1
    return attributes, values
# ---------------------------------------------------------------- scope
def load_scope_skus(cur, limit: Optional[int] = None) -> List[str]:
    """Return the ERC SKUs currently represented in our catalogue.

    Only products the price feed already wrote are in scope, so the content
    pass never pulls characteristics for wares we do not sell, and a ware can
    only be matched once its ``supplier_products`` row exists.
    """
    sql = """SELECT supplier_sku FROM supplier_products
             WHERE supplier_id = %s AND product_id IS NOT NULL
             ORDER BY supplier_sku"""
    params: tuple = (SUPPLIER_ID,)
    if limit is not None:
        sql += " LIMIT %s"
        params = (SUPPLIER_ID, int(limit))
    cur.execute(sql, params)
    return [str(r["supplier_sku"]) for r in cur.fetchall() if r["supplier_sku"]]


# --------------------------------------------------------------- orchestrator
def _content_progress_info(stats: ERCContentStats, page: Optional[int] = None) -> dict:
    """Structured, machine-readable snapshot of the content pass.

    The human-readable marker ("сторінка 42: збігів 19763, записано 15135")
    is still emitted for the logs and as ``current_item``, but the admin UI
    must never have to parse it, and it must never fall back to the PRICE
    counters while the content pass runs.  These are the real content numbers
    for the current state of the pass.

    There is deliberately no ``total``: the supplier publishes characteristics
    as a cursor over the whole catalogue and never reports how many pages that
    is, so a percentage would be a fabrication.  The UI shows page/matched/
    written instead.
    """
    return {
        "page": page,
        "pages_fetched": stats.pages_fetched,
        "wares_received": stats.wares_received,
        "wares_matched": stats.wares_matched,
        "wares_without_product": stats.wares_without_product,
        "attributes_written": stats.attributes_written,
        "products_updated": stats.products_updated,
    }


def import_content(
    client,
    *,
    dry_run: bool = False,
    limit: Optional[int] = None,
    max_pages: Optional[int] = None,
    modified_after: Optional[str] = None,
    sync_dictionary: bool = True,
    progress=None,
) -> ERCContentStats:
    """Fetch ERC content and persist resolved characteristics.

    Flow: walk ``GET /v1/ware/{locale}`` (500 wares per request, the
    characteristics included in the same response) -> filter to the SKUs we
    already sell -> resolve through the shared ERC mapping -> write
    ``product_attributes``.

    Failure safety
    --------------
    A page that fails is counted and skipped; the remaining pages still run, so
    a partial outage degrades to a partial import instead of a total loss.  The
    final exception is NOT swallowed, and ``dry_run`` rolls the transaction
    back, so no dry run can leave a write behind.

    ``dry_run`` additionally DISABLES the supplier-dictionary sync.
    :class:`app.imports.supplier_dict_sync.SupplierDictSync` opens its own
    connection and commits per row, so it is not covered by this pass's
    rollback; running it during a dry run would leave real rows behind.
    """
    import psycopg2.extras

    from app.core.db_connect import connect
    from app.imports.mapping_resolver import (
        MappingResolver,
        load_supplier_owned_attribute_scope,
    )
    from app.imports.supplier_dict_sync import SupplierDictSync

    stats = ERCContentStats()

    # Load mappings BEFORE the network work so a missing mapping table fails
    # fast instead of after a long download.
    resolver = MappingResolver(SUPPLIER_CODE)
    sync = SupplierDictSync(SUPPLIER_CODE) if (sync_dictionary and not dry_run) \
        else None

    conn = connect()
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        scope = load_scope_skus(cur, limit=limit)
        if not scope:
            raise RuntimeError(
                "ERC content import: немає товарів ERC у supplier_products. "
                "Спершу запустіть імпорт цін (connect.erc.ua)."
            )
        index = InternalCatalogIndex.load(cur)
        # Authoritative delete scope: internal attributes owned by THIS
        # supplier's mappings, resolved through supplier_attributes.supplier_id
        # (never by external_id alone — it is unique only within a supplier).
        # The ERC price feed publishes no characteristics (``attributes=[]`` in
        # ``erc.py``), so nothing has to be excluded for it.
        content_scope = load_supplier_owned_attribute_scope(cur, SUPPLIER_ID)
        wanted = set(scope)
        if progress:
            progress(f"scope: {len(scope)} SKU ERC у каталозі",
                     _content_progress_info(stats))

        for page, wares, _pagination in client.iter_wares(
            limit=500, modified_after=modified_after, max_pages=max_pages
        ):
            # COMMIT THE PREVIOUS PAGE (one page == one transaction)
            # ---------------------------------------------------------
            # This pass walks the whole supplier catalogue (500 wares per
            # request) and can run for hours.  Holding every page in ONE
            # transaction made the job look frozen - nothing became visible
            # until the very end, `processed`/`total` never moved, and any
            # exception after hours of work rolled the entire run back.  A page
            # is the natural unit: each ware's authoritative delete+write is
            # self-contained, and the module already treats a failed page as
            # skippable ("a partial outage degrades to a partial import"), so
            # one transaction per page keeps that intent and bounds both the
            # transaction size and the work a crash can discard.
            #
            # It is issued at the TOP of the body, not at the bottom, so it
            # also runs when a page short-circuits through `continue`.
            if not dry_run:
                conn.commit()

            stats.pages_fetched += 1
            stats.wares_received += len(wares)

            # Keep only wares we actually sell, then index them by SKU.
            relevant = [w for w in wares if wanted & set(ware_skus(w))]
            if not relevant:
                if progress:
                    progress(f"сторінка {page}: збігів 0",
                             _content_progress_info(stats, page))
                continue

            if sync is not None:
                attrs, values = sync_supplier_dictionary(sync, relevant)
                stats.dictionary_attributes += attrs
                stats.dictionary_values += values

            skus = [s for w in relevant for s in ware_skus(w)]
            product_index = load_product_index(cur, list(dict.fromkeys(skus)))
            product_ids = list(dict.fromkeys(product_index.values()))
            categories = load_product_categories(cur, product_ids)

            for ware in relevant:
                product_id = None
                for sku in ware_skus(ware):
                    if sku in product_index:
                        product_id = product_index[sku]
                        break
                if product_id is None:
                    stats.wares_without_product += len(ware_skus(ware))
                    continue
                stats.wares_matched += 1

                resolved = resolve_ware(
                    parse_ware_attributes(ware),
                    product_id,
                    resolver,
                    index,
                    categories.get(product_id),
                    ware=ware,
                )
                stats.attributes_seen += resolved.attributes_seen
                stats.attributes_unmapped += resolved.attributes_unmapped
                stats.attributes_skipped += resolved.attributes_skipped
                stats.values_unmapped += resolved.values_unmapped

                # AUTHORITATIVE SYNCHRONIZATION: the ware arrived in a
                # successful API response, so its current content is
                # authoritative.  Clear the supplier-owned scope and write back
                # only what resolves NOW, which retires every stale result
                # (attribute no longer sent, mapping deactivated, value mapping
                # gone) including the authoritative-empty case.
                #
                # A failed page never reaches this loop (it is counted and
                # skipped) and ``authoritative`` is False only for a malformed
                # payload, so a failure can never clear stored data.
                if not resolved.authoritative:
                    continue
                if dry_run:
                    stats.attributes_written += len(resolved.rows)
                else:
                    stats.attributes_written += write_product_content(
                        cur, product_id, resolved.rows,
                        scope_attr_ids=content_scope,
                    )
                stats.products_updated += 1

            if progress:
                progress(
                    f"сторінка {page}: збігів {stats.wares_matched}, "
                    f"записано {stats.attributes_written}",
                    _content_progress_info(stats, page),
                )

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
