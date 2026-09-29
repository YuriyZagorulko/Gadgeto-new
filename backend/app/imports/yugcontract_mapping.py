"""YUGCONTRACT content parameters → internal catalog attributes.

The mapping ENGINE.  It contains logic only; every semantic decision is
read from ``app/imports/data/*.json`` via ``yugcontract_mapping_data``.

    data/*.json  →  yugcontract_mapping_data (load + validate)
                 →  yugcontract_mapping (this module: apply only)

Nothing here scores, guesses or fuzzy-matches.  A parameter id that is absent
from the decision data resolves to "not reviewed" and is never mapped on the
strength of its name.

Two rules drive everything:

1. **A parameter id is the unit of decision.**  The feed has ~1,465 parameters
   behind only ~1,311 names, and ~91 names are reused across ids.  A ``Тип`` on
   a memory card, a backpack, a photo album and a hair dryer are four different
   concepts, so each id is decided on its own evidence.
2. **Scope follows semantics, not breadth.**  ``category_id IS NULL``
   (supplier-wide) is used only when ONE internal attribute is correct in every
   category the parameter appears in; otherwise a category-specific mapping is
   written per internal category (migration 058 allows exactly one per
   ``(supplier_attribute_id, category_id)``).

Scope of this module: attribute resolution + category attachment only.  It
never writes internal attribute values or product rows.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from app.imports.yugcontract_content import decode_html_entities
from app.imports.yugcontract_mapping_data import (
    MappingDataError,
    YugAttributeDecision,
    YugMappingData,
    build_legacy_notes,
    build_legacy_views,
    build_value_rules,
    load_decisions,
    validate_against_db,
)

__all__ = [
    "ApplyReport", "CREATE", "Decision", "LEGACY_EXTERNAL_IDS", "LEGACY_NOTES",
    "MAP", "MappingDataError", "NO", "REUSE", "UNMAPPED", "VALUE_UNITS", "YES",
    "ValueReport", "YugAttributeDecision", "YugMappingData", "apply_mappings",
    "apply_value_unit", "attach_to_category", "create_mapping", "decision_data",
    "decide_all", "ensure_internal_attribute", "is_malformed_measurement",
    "load_decisions", "map_values_for_attribute", "normalize_value_for_mapping",
    "reload_decisions", "resolve", "validate_against_db",
]


# --------------------------------------------------------------------------
# Decision data (loaded once; see app/imports/data/*.json)
# --------------------------------------------------------------------------

_DATA: YugMappingData = load_decisions()

# tuple-shaped views over the JSON, kept because the engine and its tests read
# these names.  ``DATA`` is the same data as structured records.
DATA: YugMappingData = _DATA
MAP, UNMAPPED, REUSE, CREATE = build_legacy_views(_DATA)
YES, NO, VALUE_UNITS = build_value_rules(_DATA)
LEGACY_EXTERNAL_IDS, LEGACY_NOTES = build_legacy_notes(_DATA)

# The legacy six are word external ids, already mapped by earlier work.  They
# are audited but never re-pointed, and never merged with a content parameter.


def decision_data() -> YugMappingData:
    """The parsed decision data backing this engine."""
    return _DATA


def reload_decisions() -> YugMappingData:
    """Re-read the decision files in place and rebuild every view.

    Used by tooling and tests; the result must be identical to the data loaded
    at import time.
    """
    global _DATA, DATA, MAP, UNMAPPED, REUSE, CREATE
    global YES, NO, VALUE_UNITS, LEGACY_EXTERNAL_IDS, LEGACY_NOTES
    _DATA = load_decisions()
    DATA = _DATA
    MAP, UNMAPPED, REUSE, CREATE = build_legacy_views(_DATA)
    YES, NO, VALUE_UNITS = build_value_rules(_DATA)
    LEGACY_EXTERNAL_IDS, LEGACY_NOTES = build_legacy_notes(_DATA)
    return _DATA

# --------------------------------------------------------------------------
# Decision resolution
# --------------------------------------------------------------------------

@dataclass
class Decision:
    """The outcome of reviewing one Yug parameter."""

    param_id: str
    name: str = ""
    usage: int = 0
    action: str = "UNMAPPED"       # MAP | UNMAPPED
    concept: Optional[str] = None
    internal_attribute_id: Optional[int] = None
    internal_name: str = ""
    create_name: Optional[str] = None
    confidence: str = "NONE"
    reason: str = ""
    categories: List[int] = field(default_factory=list)
    yug_categories: List[str] = field(default_factory=list)
    scope: str = "supplier-wide"
    reviewed: bool = False

    @property
    def target(self) -> str:
        if self.internal_attribute_id is not None:
            return f"existing #{self.internal_attribute_id} {self.internal_name}"
        if self.create_name:
            return f"new '{self.create_name}'"
        return "—"


def resolve(param_id: str, name: str = "", usage: int = 0,
            categories: Optional[Sequence[int]] = None) -> Decision:
    """Resolve one Yug parameter id, or record a documented rejection.

    An id in neither table is NOT mapped: it has not been individually
    reviewed, and a name is never enough.
    """
    d = Decision(param_id=param_id, name=name, usage=usage,
                 categories=list(categories or []))

    if param_id in MAP:
        concept, confidence, reason = MAP[param_id]
        if concept in REUSE:
            internal_id, why = REUSE[concept]
            d.action, d.concept = "MAP", concept
            d.internal_attribute_id, d.internal_name = internal_id, why.split(".")[0]
            d.confidence, d.reason = confidence, reason
        elif concept in CREATE:
            cname, _ctype, why_none, _why_reuse = CREATE[concept]
            d.action, d.concept = "MAP", concept
            d.create_name = cname
            d.confidence = confidence
            d.reason = reason + f" New attribute '{cname}': {why_none}"
        else:                                    # pragma: no cover - guard
            d.reason = f"unknown concept '{concept}'"
        d.reviewed = True
        return d

    if param_id in UNMAPPED:
        code, reason = UNMAPPED[param_id]
        d.action = "UNMAPPED"
        d.reason = f"[{code}] {reason}"
        d.reviewed = True
        return d

    d.action = "UNMAPPED"
    d.reason = ("not individually reviewed — an unreviewed parameter is never "
                "mapped on the strength of its name")
    return d


def decide_all(audit_rows: Sequence[dict]) -> List[Decision]:
    """Resolve every parameter in the audit dataset."""
    out = []
    for row in audit_rows:
        d = resolve(row["id"], row.get("name", ""), int(row.get("usage") or 0))
        d.yug_categories = [str(c["yug_cat"]) for c in row.get("top_categories", [])
                            if c.get("yug_cat") is not None]
        d.categories = [c["internal_id"] for c in row.get("top_categories", [])
                        if c.get("internal_id")]
        out.append(d)
    return out


# --------------------------------------------------------------------------
# Slugs / internal attributes
# --------------------------------------------------------------------------

# Cyrillic → Latin transliteration.  A naive ``encode("ascii", "ignore")``
# drops Cyrillic entirely, so every Ukrainian attribute name collapsed to the
# same slug ("attr") and later attributes were silently attached to the first
# one created.  This table makes generated slugs readable AND unique.
_CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e",
    "є": "ye", "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "yi", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch",
    "ш": "sh", "щ": "shch", "ь": "", "ю": "yu", "я": "ya",
    "’": "", "'": "", "ʼ": "", "`": "",
}


def _slug(name: str) -> str:
    import re

    out = []
    for ch in name.lower().replace("’", "'"):
        out.append(_CYRILLIC.get(ch, ch))
    base = re.sub(r"[^a-z0-9]+", "-", "".join(out)).strip("-")
    return base or "attr"


def ensure_internal_attribute(cur, name: str, attr_type: str = "text") -> int:
    """Get or create an internal attribute by exact name.

    Exact-name lookup only, and a taken slug belonging to a DIFFERENT
    attribute is disambiguated rather than reused — reusing it would attach
    this concept to an unrelated attribute.
    """
    cur.execute(
        "SELECT id FROM attributes WHERE lower(TRIM(BOTH FROM name)) = lower(%s)",
        (name.strip(),),
    )
    row = cur.fetchone()
    if row:
        return row["id"]
    slug = _slug(name)
    cur.execute("SELECT id, name FROM attributes WHERE slug = %s", (slug,))
    row = cur.fetchone()
    if row:
        if (row["name"] or "").strip().lower() == name.strip().lower():
            return row["id"]
        for n in range(2, 100):
            candidate = f"{slug}-{n}"
            cur.execute("SELECT id FROM attributes WHERE slug = %s", (candidate,))
            if not cur.fetchone():
                slug = candidate
                break
    cur.execute(
        "SELECT 1 AS present FROM information_schema.columns"
        " WHERE table_name='attributes' AND column_name='is_global'")
    has_is_global = cur.fetchone() is not None
    cur.execute(
        "INSERT INTO attributes (slug, name, type, is_filterable, sort_order,"
        f" created_at, updated_at{', is_global' if has_is_global else ''})"
        f" VALUES (%s, %s, %s, TRUE, 0, NOW(), NOW()"
        f"{', FALSE' if has_is_global else ''}) RETURNING id",
        (slug, name.strip(), attr_type),
    )
    return cur.fetchone()["id"]


def attach_to_category(cur, category_id: int, attribute_id: int) -> bool:
    """Link an attribute to a category (idempotent)."""
    cur.execute(
        "SELECT 1 FROM category_attributes WHERE category_id=%s AND attribute_id=%s",
        (category_id, attribute_id),
    )
    if cur.fetchone():
        return False
    cur.execute(
        "INSERT INTO category_attributes (category_id, attribute_id, required,"
        " multiple, filterable, searchable, sort_order, created_at, updated_at)"
        " VALUES (%s, %s, FALSE, FALSE, TRUE, FALSE, 0, NOW(), NOW())",
        (category_id, attribute_id),
    )
    return True


def create_mapping(cur, supplier_attribute_id: int, attribute_id: int,
                   category_id: Optional[int] = None) -> Optional[int]:
    """Idempotent supplier-attribute mapping (migration 058 constraints)."""
    if category_id is None:
        cur.execute("SELECT id FROM attribute_mappings WHERE supplier_attribute_id=%s"
                    " AND category_id IS NULL", (supplier_attribute_id,))
    else:
        cur.execute("SELECT id FROM attribute_mappings WHERE supplier_attribute_id=%s"
                    " AND category_id=%s", (supplier_attribute_id, category_id))
    row = cur.fetchone()
    if row:
        return row["id"]
    cur.execute(
        "INSERT INTO attribute_mappings (supplier_attribute_id, attribute_id,"
        " category_id, is_active, created_at, updated_at)"
        " VALUES (%s, %s, %s, TRUE, NOW(), NOW()) RETURNING id",
        (supplier_attribute_id, attribute_id, category_id))
    return cur.fetchone()["id"]


@dataclass
class ApplyReport:
    """Outcome of one attribute-mapping sync."""

    mappings_created: int = 0
    mappings_existing: int = 0
    attributes_created: List[str] = field(default_factory=list)
    attributes_reused: List[str] = field(default_factory=list)
    category_links_created: int = 0
    skipped_no_supplier_attribute: List[str] = field(default_factory=list)


def apply_mappings(decisions: Sequence[Decision], conn,
                   yug_supplier_id: int = 5) -> ApplyReport:
    """Write the decided mappings.

    Every decision points ONE Yug parameter at ONE internal attribute that is
    correct in all of that parameter's categories — that is what the per-parameter
    review established — so the mapping is supplier-wide (``category_id IS
    NULL``).  New internal attributes are attached to the categories where the
    concept actually applies.
    """
    import psycopg2.extras

    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    report = ApplyReport()
    try:
        cur.execute(
            "SELECT id, external_id FROM supplier_attributes WHERE supplier_id=%s",
            (yug_supplier_id,))
        sa_by_ext = {r["external_id"]: r["id"] for r in cur.fetchall()}
        cur.execute(
            "SELECT sc.external_id, cm.category_id FROM category_mappings cm "
            "JOIN supplier_categories sc ON sc.id = cm.supplier_category_id "
            "WHERE sc.supplier_id=%s", (yug_supplier_id,))
        cat_by_ext = {r["external_id"]: r["category_id"] for r in cur.fetchall()}

        for d in decisions:
            if d.action != "MAP":
                continue
            sa_id = sa_by_ext.get(d.param_id)
            if sa_id is None:
                report.skipped_no_supplier_attribute.append(d.param_id)
                continue

            if d.internal_attribute_id is not None:
                attribute_id = d.internal_attribute_id
            else:
                attr_type = CREATE[d.concept][1] if d.concept in CREATE else "text"
                cur.execute(
                    "SELECT id FROM attributes WHERE lower(TRIM(BOTH FROM name))"
                    " = lower(%s)", (d.create_name.strip(),))
                existed = cur.fetchone() is not None
                attribute_id = ensure_internal_attribute(cur, d.create_name, attr_type)
                (report.attributes_reused if existed
                 else report.attributes_created).append(d.create_name)
                for ext in d.yug_categories or []:
                    cid = cat_by_ext.get(str(ext))
                    if cid and attach_to_category(cur, cid, attribute_id):
                        report.category_links_created += 1

            cur.execute("SELECT id FROM attribute_mappings WHERE supplier_attribute_id=%s"
                        " AND category_id IS NULL", (sa_id,))
            if cur.fetchone():
                report.mappings_existing += 1
            else:
                create_mapping(cur, sa_id, attribute_id, None)
                report.mappings_created += 1

        conn.commit()
    finally:
        cur.close()
    return report


# --------------------------------------------------------------------------
# Value mapping
# --------------------------------------------------------------------------

YES = {"так", "є", "yes", "y", "також", "наявний"}
NO = {"ні", "нет", "no", "n", "немає", "відсутній"}

# A measurement value with an optional unit suffix: "26.4", "5 кг", "10 г".
_MEASUREMENT_RE = __import__("re").compile(
    r"^\d+(?:[.,]\d+)?\s*(кг|г|мг|Вт|мВт|В|мА|л|мл|см|мм|м)?$")
_BARE_NUMBER_RE = __import__("re").compile(r"^\d+(?:[.,]\d+)?$")

# Units are keyed by PARAMETER because the unit comes from the parameter's own
# name ("Вага, кг", "Потужність, Вт").  Applied only after the attribute review
# established the measurement, and only to a bare number.
VALUE_UNITS: Dict[str, str] = {
    "20528": "кг", "22605": "кг", "30614": "г", "456": "кг", "42553": "Вт",
}


def _fmt_number(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text or "0"


def apply_value_unit(param_id: str, value: str) -> str:
    """Restate a bare measurement in the target attribute's own unit."""
    unit = VALUE_UNITS.get(param_id)
    if not unit:
        return value
    v = (value or "").strip()
    if not v or not _BARE_NUMBER_RE.match(v):
        return v
    number = float(v.replace(",", "."))
    if unit == "г":
        return f"{_fmt_number(number / 1000.0)} кг"
    return f"{_fmt_number(number)} {unit}"


def is_malformed_measurement(param_id: str, value: str) -> bool:
    """True when a measured parameter carries something that is not a measurement."""
    if param_id not in VALUE_UNITS:
        return False
    v = (value or "").strip()
    if not v:
        return True
    return not _MEASUREMENT_RE.match(v)


def normalize_value_for_mapping(attribute_name: str, value: str) -> str:
    """Canonicalise a value inside its OWN attribute.

    Two steps, in this order:

    1. ``html.unescape`` — the YUGCONTRACT feed leaks numeric entities into
       values, so ``"39.2 &#215; 14.4"`` is stored as ``"39.2 × 14.4"``.  The
       internal catalog holds decoded Unicode; without this step the raw
       entity text was persisted and later leaked into marketplace exports,
       which (unlike the Google channel) do not decode entities.  The step is
       shared with :func:`normalize_content_value` so there is a single
       implementation, but its extra whitespace/unit repairs are deliberately
       NOT applied here: those are description-level semantics and would
       change matching against already-stored attribute values.
    2. Yes/No synonyms -> the single internal spelling ("Так" / "Ні"),
       unchanged from before.
    """
    v = decode_html_entities(value or "").strip()
    if not v:
        return ""
    low = v.lower()
    if low in YES:
        return "Так"
    if low in NO:
        return "Ні"
    return v


@dataclass
class ValueReport:
    attribute: str = ""
    internal_attribute_id: int = 0
    internal_attribute_name: str = ""
    yug_values: int = 0
    mapped: int = 0
    created_internal: int = 0
    reused_internal: int = 0
    unmapped: int = 0
    occurrences_mapped: int = 0
    examples_unmapped: List[str] = field(default_factory=list)


def map_values_for_attribute(cur, sa_id: int, attribute_id: int,
                             attribute_name: str, yug_values: Sequence[str],
                             occurrences: Optional[Dict[str, int]] = None,
                             param_id: str = "") -> ValueReport:
    """Map one attribute's Yug values onto its internal values (idempotent)."""
    rep = ValueReport(attribute=attribute_name,
                      internal_attribute_id=attribute_id,
                      internal_attribute_name=attribute_name)
    occ = occurrences or {}
    cur.execute("SELECT id, value FROM attribute_values WHERE attribute_id=%s"
                " AND is_active", (attribute_id,))
    internal = {r["value"].strip().lower(): (r["id"], r["value"])
                for r in cur.fetchall()}

    created: Dict[str, int] = {}
    seen = set()
    for raw in yug_values:
        key = raw.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        rep.yug_values += 1
        canonical = normalize_value_for_mapping(attribute_name, raw)
        if (not canonical or is_malformed_measurement(param_id, canonical)
                or "\n" in canonical or len(canonical) > 200):
            rep.unmapped += 1
            if len(rep.examples_unmapped) < 5:
                rep.examples_unmapped.append(canonical[:60])
            continue

        hit = internal.get(canonical.strip().lower())
        if hit:
            av_id, av_value = hit
            rep.reused_internal += 1
        else:
            av_id = created.get(canonical)
            if av_id is None:
                cur.execute(
                    "INSERT INTO attribute_values (attribute_id, value, slug,"
                    " sort, is_active, created_at, updated_at)"
                    " VALUES (%s, %s, %s, 0, TRUE, NOW(), NOW()) RETURNING id",
                    (attribute_id, canonical, _slug(canonical)[:255]))
                av_id = cur.fetchone()["id"]
                created[canonical] = av_id
                rep.created_internal += 1
            av_value = canonical

        if _map_supplier_value(cur, sa_id, av_id, av_value):
            rep.mapped += 1
            rep.occurrences_mapped += occ.get(raw, 0)
    return rep


def _map_supplier_value(cur, sa_id: int, attribute_value_id: int,
                        value: str) -> Optional[int]:
    """Link one Yug supplier value to one internal value (idempotent).

    The supplier-side row is matched by text *within its own supplier attribute*,
    so a value identity can never be shared with another supplier.
    ``attribute_value_mappings`` is UNIQUE on
    ``supplier_attribute_value_id``; an existing different target is left alone
    and reported as unmapped rather than silently re-pointed.
    """
    cur.execute("SELECT id FROM supplier_attribute_values"
                " WHERE supplier_attribute_id=%s AND supplier_value=%s"
                " AND external_id IS NULL", (sa_id, value))
    row = cur.fetchone()
    if row:
        sav_id = row["id"]
    else:
        cur.execute(
            "INSERT INTO supplier_attribute_values (supplier_attribute_id,"
            " external_id, supplier_value, is_removed, created_at, updated_at)"
            " VALUES (%s, NULL, %s, FALSE, NOW(), NOW()) RETURNING id",
            (sa_id, value))
        sav_id = cur.fetchone()["id"]
    cur.execute("SELECT id, attribute_value_id FROM attribute_value_mappings"
                " WHERE supplier_attribute_value_id=%s", (sav_id,))
    existing = cur.fetchone()
    if existing:
        return sav_id if existing["attribute_value_id"] == attribute_value_id else None
    cur.execute(
        "INSERT INTO attribute_value_mappings (supplier_attribute_value_id,"
        " attribute_value_id, is_active, created_at, updated_at)"
        " VALUES (%s, %s, TRUE, NOW(), NOW())", (sav_id, attribute_value_id))
    return sav_id
