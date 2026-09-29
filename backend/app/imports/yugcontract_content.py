"""YUGCONTRACT ``get-content-goods`` → supplier attribute/value dictionary.

Builds the **supplier-side** dictionary for YUGCONTRACT from the technical
characteristics published by the content API, using the existing
``SupplierDictSync`` infrastructure.  It does NOT create internal attribute or
value mappings, and it does NOT write product attributes — those are separate,
deliberately deferred steps.

Identity (see ``.cline/skills/mapping-domain``)
----------------------------------------------
``params[].id`` is the authoritative YUGCONTRACT attribute identity, so every
row is keyed ``(supplier_id=5, external_id=str(params[].id))``.  The name is
never used as identity: the live feed carries ~1,465 parameter ids but only
~1,313 names, and names are genuinely reused — ``Тип`` alone is several distinct
parameter ids (e.g. 26713 for memory cards, 1528 for bags).  Those stay
separate supplier attributes with independent mappings.

The six legacy price-feed attributes (``warranty``, ``country``, ``weight``,
``volume``, ``line``, ``type``) live in the *same* Yug supplier but carry
word external ids, so the two external-id namespaces are disjoint and nothing is
merged.  Their mappings and values are never touched here.

Values
------
YUGCONTRACT publishes no value ids, so values are stored with
``external_id = NULL`` and are unique per ``(supplier_attribute_id,
supplier_value)`` — they are scoped to their supplier attribute and can never
collide across suppliers.

Normalization is deliberately conservative: it decodes HTML entities, fixes
line endings and whitespace, repairs a small allowlist of Latin/Cyrillic unit
typos, and collapses order-duplicated enumerations *within one attribute*.  It
never rewrites arbitrary Latin/Cyrillic text, because model numbers, brand
names and interface names legitimately contain Latin characters.

Free-text attributes (long, mostly-unique prose values) are classified from
their value distribution and are reported, but their value dictionary is NOT
manufactured.
"""

from __future__ import annotations

import html
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SUPPLIER_CODE = "yugcontract"

# --------------------------------------------------------------------------
# Normalization
# --------------------------------------------------------------------------

# Latin letters that appear as a homoglyph inside an otherwise Cyrillic
# technical unit in the YUGCONTRACT feed.  Each entry maps a WHOLE unit token to
# its canonical Cyrillic form and is applied only as a whole token, so a genuine
# Latin string ("MicroSDXC", "16GB", "USB-C") is never rewritten.
# Verified live examples: "До 15 MБ/с" vs "До 150 МБ/с".
_UNIT_TOKEN_FIXES: Dict[str, str] = {
    "MБ/с": "МБ/с",
    "Mб/с": "МБ/с",
    "Mб": "МБ",
    "MБ": "МБ",
    "Mбт": "МБт",
    "MБт": "МБт",
    "Mвт": "МВт",
    "MВт": "МВт",
}

# A unit token: Latin/Cyrillic letters and digits, optionally joined by "/", a
# superscript two, or a hyphen.
_UNIT_TOKEN_RE = re.compile("[0-9A-Za-zА-Яа-яІіЇїЄєҐґ/²-]+")

# Runs of horizontal whitespace (never newlines) that are safe to collapse.
_HSPACE_RE = re.compile("[ \\t\\u00a0\\u2007\\u202f\\u2009]+")

# Any newline, plus the CR/LF variants the feed mixes.
_NEWLINE_RE = re.compile(r"\r\n|\r|\n")

# Any newline, plus the CR/LF variants the feed mixes.


def _fix_unit_tokens(value: str) -> str:
    """Repair allowlisted Latin-for-Cyrillic unit typos, token by token.

    A token is rewritten ONLY when the whole token matches an allowlist entry,
    so "16MБ/с" becomes "16МБ/с" while "16GB", "USB-C" and "microSDXC" are left
    untouched.
    """
    def _sub(match):
        token = match.group(0)
        return _UNIT_TOKEN_FIXES.get(token, token)

    return _UNIT_TOKEN_RE.sub(_sub, value)


def decode_html_entities(text: str) -> str:
    """Decode the HTML entities the YUGCONTRACT feed leaks into values.

    The feed ships numeric entities such as ``&#215;`` (``x``), ``&#8211;``
    (``-``), ``&#8230;`` (``...``) and ``&#65374;`` (``:``) inside ordinary
    text.  The internal catalog stores decoded Unicode, so every value must be
    unescaped exactly once before it is compared or persisted.

    Kept separate from :func:`normalize_content_value` on purpose: that
    function additionally collapses whitespace and repairs unit homoglyphs,
    which are correct for free-text descriptions but would change matching
    against already-stored attribute values.  Reusing only this step keeps a
    single implementation of the unescape without dragging in extra semantics.
    """
    return html.unescape(text) if text else text


def normalize_content_value(raw: object) -> str:
    """Conservative, deterministic normalization of one YUGCONTRACT value.

    Steps, in order:

    1. ``html.unescape`` — the feed leaks entities such as ``&#177;`` (→ ``±``)
       and ``&#8211;`` (→ ``–``) inside values.
    2. Line endings: ``\\r\\n`` / ``\\r`` / ``\\n`` → a single ``\\n``.
    3. Trim each line and collapse repeated horizontal whitespace, preserving
       line structure so a reviewer can still see a value was multi-line.
    4. Repair allowlisted unit-token homoglyphs (see :func:`_fix_unit_tokens`).
    5. Strip leading/trailing whitespace.

    It never lowercases, never translates between alphabets outside the unit
    allowlist, and never reorders anything.
    """
    if raw is None:
        return ""
    text = raw if isinstance(raw, str) else str(raw)
    if not text:
        return ""

    text = decode_html_entities(text)
    text = _NEWLINE_RE.sub("\n", text)
    text = "\n".join(_HSPACE_RE.sub(" ", line).strip() for line in text.split("\n"))
    text = _fix_unit_tokens(text)
    return text.strip()


# --------------------------------------------------------------------------
# Free-text classification (distribution-based, never a hardcoded id)
# --------------------------------------------------------------------------

# An attribute is treated as free text when its value distribution looks like
# prose rather than an enumeration.  Thresholds are calibrated on the live feed.
#
# Both conditions must hold: the values must look like prose (multi-line or
# long), AND the cardinality must be large enough that manufacturing an enum
# would be unmanageable.  Uniqueness alone is deliberately NOT a trigger — a
# numeric "Вага, кг" (26 distinct one-off values) or a "Штрих-код" barcode is
# high-cardinality but perfectly tidy, and suppressing its values would lose
# real data for no benefit.
FREE_TEXT_MULTILINE_RATIO = 0.5      # >=50% of values span several lines
FREE_TEXT_MEDIAN_LENGTH = 80          # median value longer than this
FREE_TEXT_UNIQUENESS_RATIO = 0.95     # reported as context, not a trigger

# ``supplier_attribute_values.supplier_value`` is ``varchar(500)``.  A handful
# of long free-text-ish values exceed it (160 of 14,235 in the live feed, the
# longest being 2,858 chars).  Such a value is SKIPPED, never truncated —
# silently cutting a characteristic would corrupt the source data — and the
# count is reported so the omission is visible.
MAX_STORED_VALUE_LENGTH = 500
# Cardinality at which manufacturing an enum stops being manageable.  Below
# this the attribute gets its full value dictionary regardless of shape.
FREE_TEXT_MIN_DISTINCT = 50


@dataclass
class AttributeProfile:
    """Value distribution of one YUGCONTRACT content parameter."""

    external_id: str
    name: str
    occurrences: int = 0
    distinct_raw: int = 0
    distinct_normalized: int = 0
    multiline_ratio: float = 0.0
    uniqueness_ratio: float = 0.0
    median_length: float = 0.0
    mean_length: float = 0.0
    max_length: int = 0
    is_free_text: bool = False
    free_text_reason: str = ""
    order_collapses: int = 0
    examples: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "external_id": self.external_id, "name": self.name,
            "occurrences": self.occurrences, "distinct_raw": self.distinct_raw,
            "distinct_normalized": self.distinct_normalized,
            "multiline_ratio": round(self.multiline_ratio, 3),
            "uniqueness_ratio": round(self.uniqueness_ratio, 3),
            "median_length": self.median_length,
            "mean_length": round(self.mean_length, 1),
            "max_length": self.max_length, "is_free_text": self.is_free_text,
            "free_text_reason": self.free_text_reason,
            "order_collapses": self.order_collapses,
        }



# --------------------------------------------------------------------------
# Order-duplicate collapsing (data-driven, same attribute only)
# --------------------------------------------------------------------------

_ORDER_SEPARATOR = ","


def _order_signature(value: str) -> Optional[Tuple[str, ...]]:
    """Signature of a value's component multiset, or ``None`` if not a list.

    Returns ``None`` for values that are not genuinely comma-separated lists —
    prose that happens to contain commas must never be reordered, so a
    multi-line value (a free-text blob) or a value whose components are not
    "token-like" is excluded outright.
    """
    if "\n" in value or _ORDER_SEPARATOR not in value:
        return None
    parts = [p.strip() for p in value.split(_ORDER_SEPARATOR)]
    if len(parts) < 2 or any(not p for p in parts):
        return None
    # Token-like only: a component longer than 40 characters is prose, not an
    # enumeration entry.
    if any(len(p) > 40 for p in parts):
        return None
    if any(p.endswith((".", ":", ";")) for p in parts):
        return None
    return tuple(sorted(parts))


def collapse_order_duplicates(counts: Counter) -> Tuple[Dict[str, str], int]:
    """Map reordered duplicates of the same value onto one canonical form.

    Two values collapse ONLY when, **within the same attribute**, they are
    comma-separated lists whose components are the same multiset, e.g.
    ``"10, UHS-I (U1)"`` and ``"UHS-I (U1), 10"``.  This is data-driven, not a
    blanket "sort every comma-separated value" rule: a value with no reordered
    twin is never touched, and prose is excluded by the signature check.

    The canonical representative is the most frequent spelling, tie-broken by
    the lexicographically smallest string, so the result is deterministic and
    idempotent.

    Returns ``(mapping, collapsed_count)``; ``mapping`` sends each non-canonical
    value to its canonical form.
    """
    groups: Dict[Tuple[str, ...], List[str]] = defaultdict(list)
    for value in counts:
        sig = _order_signature(value)
        if sig is not None:
            groups[sig].append(value)

    mapping: Dict[str, str] = {}
    for members in groups.values():
        if len(members) < 2:
            continue  # no reordered twin -> leave it exactly as-is
        canonical = min(members, key=lambda v: (-counts[v], v))
        for member in members:
            if member != canonical:
                mapping[member] = canonical
    return mapping, len(mapping)



def _canonical_values(counts: Counter) -> Counter:
    """Normalize, then fold reordered duplicates. The single source of truth."""
    normalized: Counter = Counter()
    for raw, n in counts.items():
        value = normalize_content_value(raw)
        if value:
            normalized[value] += n
    order_map, _ = collapse_order_duplicates(normalized)
    if not order_map:
        return normalized
    merged: Counter = Counter()
    for value, n in normalized.items():
        merged[order_map.get(value, value)] += n
    return merged


def _classify_free_text(profile: AttributeProfile) -> Tuple[bool, str]:
    """Decide free-text from the measured distribution, not from a fixed id.

    Two conditions must hold: the values must read as prose (mostly
    multi-line, or simply long), and the attribute must carry enough distinct
    values that manufacturing an enum would be unmanageable.  A tidy,
    low-cardinality attribute — however unique its values — keeps its full
    value dictionary, because suppressing it would lose real data.
    """
    if profile.distinct_normalized < FREE_TEXT_MIN_DISTINCT:
        return False, ""
    reasons: List[str] = []
    if profile.multiline_ratio >= FREE_TEXT_MULTILINE_RATIO:
        reasons.append(f"{profile.multiline_ratio:.0%} of values are multi-line")
    if profile.median_length > FREE_TEXT_MEDIAN_LENGTH:
        reasons.append(f"median value length {profile.median_length:.0f} chars")
    if not reasons:
        return False, ""
    return True, "; ".join(reasons)


def analyze_values(external_id: str, name: str,
                   counts: Counter) -> AttributeProfile:
    """Build the distribution profile for one attribute's raw value counter."""
    profile = AttributeProfile(external_id=external_id, name=name)
    profile.occurrences = sum(counts.values())
    profile.distinct_raw = len(counts)

    normalized: Counter = Counter()
    for raw, n in counts.items():
        value = normalize_content_value(raw)
        if value:
            normalized[value] += n
    profile.distinct_normalized = len(normalized)
    profile.order_collapses = len(collapse_order_duplicates(normalized)[0])

    final = _canonical_values(counts)
    lengths = [len(v) for v in final]
    if lengths:
        profile.median_length = statistics.median(lengths)
        profile.mean_length = sum(lengths) / len(lengths)
        profile.max_length = max(lengths)
    multiline = sum(1 for v in final if "\n" in v)
    profile.multiline_ratio = multiline / len(final) if final else 0.0
    profile.uniqueness_ratio = (
        len(final) / profile.occurrences if profile.occurrences else 0.0
    )
    profile.examples = [v for v, _ in final.most_common(3)]

    profile.is_free_text, profile.free_text_reason = _classify_free_text(profile)
    return profile


def final_values(dictionary: "ContentDictionary",
                 external_id: str) -> List[str]:
    """The final, canonical value list for one attribute (sorted)."""
    return sorted(_canonical_values(dictionary.raw_values[external_id]))



# --------------------------------------------------------------------------
# Collection from the content feed
# --------------------------------------------------------------------------

@dataclass
class ContentDictionary:
    """Aggregated content parameters keyed by ``params[].id`` (a string)."""

    raw_values: Dict[str, Counter] = field(
        default_factory=lambda: defaultdict(Counter))
    names: Dict[str, str] = field(default_factory=dict)
    # Semantic-review context: which YUG category each parameter appears under,
    # how many products use it, and the source ``is_multiple`` flag.  These are
    # the evidence used to decide what a parameter actually MEANS, so they are
    # collected (and cached) rather than inferred from the name.
    param_categories: Dict[str, Counter] = field(
        default_factory=lambda: defaultdict(Counter))
    is_multiple: Dict[str, bool] = field(default_factory=dict)
    product_counts: Dict[str, int] = field(default_factory=dict)
    goods_seen: int = 0
    goods_with_params: int = 0
    duplicate_goods: int = 0
    _seen_goods: set = field(default_factory=set, repr=False)

    def add_goods(self, goods: Iterable[dict]) -> None:
        """Accumulate a batch of ``content.goods`` entries.

        Product ids are de-duplicated so an overlapping parent/sub-category
        traversal never double-counts a product.
        """
        for good in goods or []:
            gid = good.get("id")
            if gid is not None:
                key = str(gid)
                if key in self._seen_goods:
                    self.duplicate_goods += 1
                    continue
                self._seen_goods.add(key)
            self.goods_seen += 1
            params = good.get("params")
            if not params:
                continue
            self.goods_with_params += 1
            cat_id = good.get("categoryId")
            for param in params:
                pid = param.get("id")
                if pid is None:
                    continue
                key = str(pid)
                name = str(param.get("name") or "").strip()
                # The id is authoritative, so a differing name never splits the
                # attribute: the first non-empty spelling is kept.
                if name and not self.names.get(key):
                    self.names[key] = name
                self.raw_values[key][param.get("value")] += 1
                if cat_id is not None:
                    self.param_categories[key][cat_id] += 1
                if param.get("is_multiple"):
                    self.is_multiple[key] = True
                self.product_counts[key] = self.product_counts.get(key, 0) + 1

    def to_dict(self) -> dict:
        """JSON-serializable snapshot, so a dry run and a later ``--apply``
        can share one collection instead of downloading the catalog twice."""
        return {
            "names": dict(self.names),
            "raw_values": {k: dict(v) for k, v in self.raw_values.items()},
            "param_categories": {k: dict(v)
                                 for k, v in self.param_categories.items()},
            "is_multiple": dict(self.is_multiple),
            "product_counts": dict(self.product_counts),
            "goods_seen": self.goods_seen,
            "goods_with_params": self.goods_with_params,
            "duplicate_goods": self.duplicate_goods,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "ContentDictionary":
        d = cls()
        d.names = dict(payload.get("names") or {})
        for key, counts in (payload.get("raw_values") or {}).items():
            d.raw_values[key] = Counter(counts)
        for key, counts in (payload.get("param_categories") or {}).items():
            d.param_categories[key] = Counter(counts)
        d.is_multiple = {k: bool(v)
                         for k, v in (payload.get("is_multiple") or {}).items()}
        d.product_counts = {k: int(v) for k, v
                            in (payload.get("product_counts") or {}).items()}
        d.goods_seen = int(payload.get("goods_seen") or 0)
        d.goods_with_params = int(payload.get("goods_with_params") or 0)
        d.duplicate_goods = int(payload.get("duplicate_goods") or 0)
        return d

    def profiles(self) -> Dict[str, AttributeProfile]:
        """Distribution profile per attribute id."""
        return {
            key: analyze_values(key, self.names.get(key, ""), counts)
            for key, counts in self.raw_values.items()
        }


def top_level_category_ids(categories: Sequence[dict]) -> List[int]:
    """Root category ids, matching the price importer's traversal.

    A root category response already includes its whole subtree, and root
    subtrees are disjoint, so walking the roots covers the catalog exactly once.
    """
    roots: set = set()
    for c in categories or []:
        cid = c.get("id")
        if cid is None:
            continue
        parent = c.get("parent_id")
        if parent in (0, None) or parent == cid:
            roots.add(int(cid))
    return sorted(roots)


def collect_dictionary(client, categories: Sequence[dict],
                       progress=None) -> ContentDictionary:
    """Walk the catalog by top-level category and aggregate content params.

    Never calls ``get_content_goods`` with an empty category list — that would
    silently download the entire catalog in one ~28 MB response.
    """
    dictionary = ContentDictionary()
    for root in top_level_category_ids(categories):
        for chunk in client.get_content_goods([root]):
            dictionary.add_goods(chunk)
        if progress:
            progress(root, dictionary)
    return dictionary



# --------------------------------------------------------------------------
# Sync into supplier_attributes / supplier_attribute_values
# --------------------------------------------------------------------------

@dataclass
class SyncReport:
    """Outcome of one dictionary sync — the numbers reported back to the user."""

    attributes_seen: int = 0
    attributes_created: int = 0
    attributes_reused: int = 0
    attributes_nameless: int = 0
    values_seen: int = 0
    values_created: int = 0
    values_reused: int = 0
    values_too_long: int = 0
    order_collapses: int = 0
    free_text_attributes: int = 0
    free_text_values_skipped: int = 0
    duplicate_name_groups: int = 0
    goods_seen: int = 0
    goods_with_params: int = 0
    duplicate_goods_skipped: int = 0
    profiles: List[AttributeProfile] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"goods={self.goods_seen} (with params {self.goods_with_params}, "
            f"duplicates skipped {self.duplicate_goods_skipped})\n"
            f"attributes: seen={self.attributes_seen} "
            f"created={self.attributes_created} reused={self.attributes_reused} "
            f"nameless={self.attributes_nameless}\n"
            f"  duplicate-name groups: {self.duplicate_name_groups}\n"
            f"values: seen={self.values_seen} created={self.values_created} "
            f"reused={self.values_reused} order-collapses={self.order_collapses} "
            f"too-long-skipped={self.values_too_long}\n"
            f"free-text: attributes={self.free_text_attributes} "
            f"values skipped={self.free_text_values_skipped}"
        )


def _existing_state(syncer, external_ids: Sequence[str]
                    ) -> Tuple[set, Dict[str, set]]:
    """Pre-read what already exists, so created/reused counts are exact.

    One query per batch instead of a round-trip per attribute.  Returns
    ``(attribute_ids, {attribute_external_id: {existing values}})``, scoped to
    the YUGCONTRACT supplier only.
    """
    import psycopg2
    import psycopg2.extras

    from app.core.db_connect import DB

    if not external_ids:
        return set(), {}
    conn = psycopg2.connect(DB)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        sid = syncer._get_supplier_id(conn, cur)
        attr_ids: set = set()
        values: Dict[str, set] = defaultdict(set)
        ids = list(external_ids)
        for i in range(0, len(ids), 500):   # batch to stay under the param limit
            chunk = ids[i:i + 500]
            cur.execute(
                "SELECT external_id FROM supplier_attributes "
                "WHERE supplier_id=%s AND external_id = ANY(%s)",
                (sid, chunk),
            )
            attr_ids |= {r["external_id"] for r in cur.fetchall()}
            cur.execute(
                "SELECT sa.external_id AS ext, v.supplier_value AS val "
                "FROM supplier_attribute_values v "
                "JOIN supplier_attributes sa ON sa.id = v.supplier_attribute_id "
                "WHERE sa.supplier_id=%s AND sa.external_id = ANY(%s)",
                (sid, chunk),
            )
            for r in cur.fetchall():
                values[r["ext"]].add(r["val"])
        return attr_ids, dict(values)
    finally:
        conn.close()



def _sort_key(item):
    ext = item[0]
    return (0, int(ext)) if ext.isdigit() else (1, 0)


def sync_dictionary(dictionary: ContentDictionary,
                    include_values: bool = True,
                    progress=None) -> SyncReport:
    """Upsert Yug supplier attributes and (by default) their values.

    Attributes are keyed by ``params[].id``.  Values carry no external id
    because YUGCONTRACT publishes none, and are scoped to their own supplier
    attribute through ``supplier_attribute_id`` — a value of one Yug attribute
    can never be shared with, or collide against, another supplier.

    Free-text attributes are still created, but their value dictionary is not
    manufactured: the profile is reported and left for a later modelling
    decision.
    """
    from app.imports.supplier_dict_sync import SupplierDictSync

    report = SyncReport(
        goods_seen=dictionary.goods_seen,
        goods_with_params=dictionary.goods_with_params,
        duplicate_goods_skipped=dictionary.duplicate_goods,
    )
    profiles = dictionary.profiles()
    report.attributes_seen = len(profiles)

    syncer = SupplierDictSync(SUPPLIER_CODE)
    known_attrs, known_values = _existing_state(syncer, list(profiles))

    by_name: Dict[str, List[str]] = defaultdict(list)
    for external_id, profile in profiles.items():
        if profile.name:
            by_name[profile.name].append(external_id)
    report.duplicate_name_groups = sum(
        1 for ids in by_name.values() if len(ids) > 1)

    for external_id, profile in sorted(profiles.items(), key=_sort_key):
        if not profile.name:
            # Never create a nameless row: the admin UI and mapping screens are
            # name-driven, so an empty name is not a dictionary entry.  It is
            # counted so the omission is never silent.
            report.attributes_nameless += 1
            continue

        sa_id = syncer.sync_attribute(external_id=external_id, name=profile.name)
        if external_id in known_attrs:
            report.attributes_reused += 1
        else:
            report.attributes_created += 1
        report.profiles.append(profile)
        report.order_collapses += profile.order_collapses

        if profile.is_free_text:
            report.free_text_attributes += 1
            report.free_text_values_skipped += profile.distinct_normalized
            if progress:
                progress(profile, report)
            continue

        report.values_seen += profile.distinct_normalized
        if include_values and sa_id:
            existing = known_values.get(external_id, set())
            for value in final_values(dictionary, external_id):
                if len(value) > MAX_STORED_VALUE_LENGTH:
                    # Skipped, never truncated — see MAX_STORED_VALUE_LENGTH.
                    report.values_too_long += 1
                    continue
                if value in existing:
                    report.values_reused += 1
                else:
                    report.values_created += 1
                syncer.sync_value(sa_id, None, value)
        if progress:
            progress(profile, report)

    return report



# --------------------------------------------------------------------------
# CLI — a repeatable, safe way to build the dictionary
# --------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    """Build the YUGCONTRACT supplier attribute/value dictionary.

    ``--dry-run`` (the default) only collects and reports, so the numbers can
    be reviewed before anything is written.  ``--apply`` performs the idempotent
    upsert.  Re-running is safe: rows are keyed by
    ``(supplier_id, external_id)`` and values by
    ``(supplier_attribute_id, supplier_value)``.
    """
    import argparse
    import json
    import os
    import sys

    parser = argparse.ArgumentParser(
        description="Sync YUGCONTRACT supplier attributes/values from get-content-goods")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true",
                       help="write to the database (default: dry run)")
    group.add_argument("--dry-run", action="store_true",
                       help="collect and report only (default)")
    parser.add_argument("--no-values", action="store_true",
                        help="sync attributes only, skip supplier values")
    parser.add_argument("--free-text-report", type=int, default=25,
                        help="how many free-text candidates to list")
    parser.add_argument("--json-out", help="write the full report as JSON")
    parser.add_argument("--cache",
                        help="reuse/store the collected feed as JSON so a dry run "
                             "and a later --apply do not re-download the catalog")
    args = parser.parse_args(argv)

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    from app.imports.yugcontract import YUGContractClient

    client = YUGContractClient()
    categories = client.get_categories()
    roots = top_level_category_ids(categories)
    print(f"categories={len(categories)} top-level={len(roots)} "
          f"({', '.join(map(str, roots))})", flush=True)

    def _progress(root, dictionary):
        print(f"  root {root:>5}: goods={dictionary.goods_seen} "
              f"params={len(dictionary.raw_values)}", flush=True)

    if args.cache and os.path.exists(args.cache):
        with open(args.cache, encoding="utf-8") as fh:
            dictionary = ContentDictionary.from_dict(json.load(fh))
        print(f"reusing cache {args.cache} — no API call "
              f"({dictionary.goods_seen} goods, "
              f"{len(dictionary.raw_values)} params)", flush=True)
    else:
        dictionary = collect_dictionary(client, categories, progress=_progress)
        if args.cache:
            with open(args.cache, "w", encoding="utf-8") as fh:
                json.dump(dictionary.to_dict(), fh, ensure_ascii=False)
            print(f"cache written to {args.cache}", flush=True)

    profiles = dictionary.profiles()
    print(f"\ngoods={dictionary.goods_seen} "
          f"with params={dictionary.goods_with_params} "
          f"duplicates skipped={dictionary.duplicate_goods}")
    print(f"attribute ids={len(profiles)}")

    free_text = [p for p in profiles.values() if p.is_free_text]
    total_values = sum(p.distinct_normalized for p in profiles.values())
    non_free_values = sum(p.distinct_normalized for p in profiles.values()
                          if not p.is_free_text)
    print(f"distinct normalized values (all)     = {total_values}")
    print(f"distinct normalized values (non-fts) = {non_free_values}")
    print(f"free-text candidates                 = {len(free_text)}")
    print("\n-- free-text candidates (largest first) --")
    for p in sorted(free_text, key=lambda x: -x.distinct_normalized)[:args.free_text_report]:
        print(f"  id={p.external_id:<7} {p.name[:28]:28} distinct={p.distinct_normalized:<5} "
              f"multiline={p.multiline_ratio:.0%} median={p.median_length:.0f} "
              f"uniq={p.uniqueness_ratio:.0%}")
        print(f"          reason: {p.free_text_reason}")

    if args.dry_run or not args.apply:
        print("\nDRY RUN — nothing was written. Re-run with --apply to sync.")
        return 0

    report = sync_dictionary(dictionary, include_values=not args.no_values)
    print("\n== SYNC ==")
    print(report.summary())

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(
                {"summary": report.summary(),
                 "attributes": [p.as_dict() for p in report.profiles]},
                fh, ensure_ascii=False, indent=2)
        print(f"report written to {args.json_out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

