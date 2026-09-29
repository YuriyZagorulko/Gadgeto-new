"""Loader for the YUGCONTRACT mapping decisions (data layer, no logic).

The semantic decisions live in plain JSON under ``app/imports/data/`` so they
are diffable, reviewable and safe to edit.  This module is the *only* place
that reads those files, validates them, and exposes them to the mapping
engine.

Two rules this layer enforces:

1. **A Yug parameter id is the only identity.**  Decisions are keyed by
   ``yug_attribute_id`` (the feed's ``params[].id``).  A name is never an
   identity, so a decision can never be applied to a different concept.
2. **No cross-supplier references.**  A decision may not carry a
   ``supplier_attribute_id``/``supplier_attribute_value_id``: those are
   per-supplier row ids, and embedding one would let a Yug decision address
   another supplier's dictionary.  The file must also declare exactly one
   supplier.

The loader never infers, scores or matches anything.  A missing id resolves to
"not reviewed", exactly as before.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
ATTRIBUTE_DECISIONS_FILE = os.path.join(
    DATA_DIR, "yug_attribute_mapping_decisions.json")
VALUE_DECISIONS_FILE = os.path.join(
    DATA_DIR, "yug_value_mapping_decisions.json")

SCHEMA_VERSION = 1
DECISION_TYPES = frozenset({"MAP", "UNMAPPED"})
CONFIDENCES = frozenset({"HIGH", "MEDIUM", "LOW"})
MAPPING_SCOPES = frozenset({"supplier-wide", "category", None})

# A decision must never name a per-supplier row id: that is the only way a
# decision could address another supplier's dictionary.
FORBIDDEN_DECISION_KEYS = frozenset({
    "supplier_attribute_id",
    "supplier_attribute_value_id",
    "supplier_id",
    "supplier_code",
})


class MappingDataError(ValueError):
    """Raised when a decision file is malformed or self-contradictory."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise MappingDataError(message)


class _DuplicateKey(ValueError):
    """Raised by the strict object hook when a JSON object repeats a key."""


def _no_duplicate_keys(pairs):
    """``object_pairs_hook`` that refuses a repeated key.

    Plain ``json.load`` keeps only the LAST value for a repeated key, so a
    hand-edited file that declares the same Yug parameter twice would silently
    drop one decision.  That is exactly the accidental-duplicate case we must
    catch, so parsing is strict about it.
    """
    out = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey(key)
        out[key] = value
    return out


def _read_json(path: str) -> dict:
    _require(os.path.isfile(path), f"decision file not found: {path}")
    name = os.path.basename(path)
    with open(path, encoding="utf-8") as fh:
        try:
            doc = json.load(fh, object_pairs_hook=_no_duplicate_keys)
        except _DuplicateKey as exc:
            raise MappingDataError(
                f"{name}: duplicate key {exc.args[0]!r} — every key, including "
                f"every yug_attribute_id, must appear exactly once") from exc
        except json.JSONDecodeError as exc:
            raise MappingDataError(f"{name}: invalid JSON ({exc})") from exc
    _require(isinstance(doc, dict),
             f"{name}: top level must be an object")
    return doc


@dataclass(frozen=True)
class YugAttributeDecision:
    """One reviewed YUGCONTRACT content parameter."""

    yug_attribute_id: str
    decision: str
    concept: Optional[str] = None
    internal_attribute_id: Optional[int] = None
    internal_attribute_name: Optional[str] = None
    create: bool = False
    mapping_scope: Optional[str] = None
    confidence: str = "HIGH"
    reason: str = ""
    unmapped_code: Optional[str] = None
    # Audit metadata captured at review time.  Neither field ever changes a
    # mapping: identity is the id, and the target is internal_attribute_id /
    # create.  They exist so the data file reads as a standalone audit record.
    yug_attribute_name: str = ""
    usage: int = 0

    @property
    def is_mapped(self) -> bool:
        return self.decision == "MAP"


def _parse_decision(yug_id: str, raw: object) -> YugAttributeDecision:
    where = f"decisions['{yug_id}']"
    _require(isinstance(raw, dict), f"{where}: entry must be an object")

    leaked = FORBIDDEN_DECISION_KEYS.intersection(raw)
    _require(not leaked,
             f"{where}: decision must not reference a supplier row id "
             f"({sorted(leaked)}); a Yug decision may only name its own "
             f"yug_attribute_id")

    for required in ("yug_attribute_id", "decision", "reason"):
        _require(required in raw, f"{where}: missing required field '{required}'")

    _require(str(raw["yug_attribute_id"]) == str(yug_id),
             f"{where}: yug_attribute_id {raw['yug_attribute_id']!r} does not "
             f"match its key {yug_id!r}")

    kind = raw["decision"]
    _require(kind in DECISION_TYPES,
             f"{where}: decision must be one of {sorted(DECISION_TYPES)}, "
             f"got {kind!r}")

    confidence = raw.get("confidence", "HIGH")
    _require(confidence in CONFIDENCES,
             f"{where}: confidence must be one of {sorted(CONFIDENCES)}, "
             f"got {confidence!r}")

    _require(isinstance(raw["reason"], str) and raw["reason"].strip(),
             f"{where}: reason must be a non-empty string")

    scope = raw.get("mapping_scope")
    _require(scope in MAPPING_SCOPES,
             f"{where}: mapping_scope must be one of "
             f"{sorted(str(s) for s in MAPPING_SCOPES)}, got {scope!r}")

    target_id = raw.get("internal_attribute_id")
    target_name = raw.get("internal_attribute_name")
    create = bool(raw.get("create", False))

    if kind == "MAP":
        _require(scope is not None,
                 f"{where}: a MAP decision needs a mapping_scope")
        _require(bool(raw.get("concept")),
                 f"{where}: a MAP decision needs a concept")
        _require((isinstance(target_id, int) and target_id > 0) or create,
                 f"{where}: a MAP decision needs either a positive "
                 f"internal_attribute_id or create=true")
        if create:
            _require(target_id is None,
                     f"{where}: create=true must not carry an "
                     f"internal_attribute_id (it does not exist yet)")
            _require(isinstance(target_name, str) and target_name.strip(),
                     f"{where}: create=true needs an internal_attribute_name")
        else:
            _require(isinstance(target_id, int) and target_id > 0,
                     f"{where}: reuse needs a positive internal_attribute_id")
    else:
        _require(target_id is None and target_name is None,
                 f"{where}: an UNMAPPED decision must not name a target")
        _require(scope is None,
                 f"{where}: an UNMAPPED decision must not carry a mapping_scope")
        _require(isinstance(raw.get("unmapped_code"), str)
                 and raw["unmapped_code"].strip(),
                 f"{where}: an UNMAPPED decision needs an unmapped_code")

    # Audit metadata is optional, but must be well typed when present.
    name = raw.get("yug_attribute_name", "")
    _require(isinstance(name, str),
             f"{where}: yug_attribute_name must be a string")
    usage = raw.get("usage", 0)
    _require(isinstance(usage, int) and not isinstance(usage, bool)
             and usage >= 0,
             f"{where}: usage must be a non-negative integer")

    return YugAttributeDecision(
        yug_attribute_id=str(yug_id),
        decision=kind,
        concept=raw.get("concept"),
        internal_attribute_id=target_id,
        internal_attribute_name=target_name,
        create=create,
        mapping_scope=scope,
        confidence=confidence,
        reason=raw["reason"],
        unmapped_code=raw.get("unmapped_code"),
        yug_attribute_name=name,
        usage=usage,
    )


VALUE_DECISION_KINDS = frozenset({"IDENTITY", "GRAMMAR", "UNIT_CONVERSION",
                                  "PLACEHOLDER"})
VALUE_DECISION_KEYS = frozenset({"supplier_value", "internal_value_id",
                                 "internal_value", "kind", "reason"})


@dataclass(frozen=True)
class YugValueDecision:
    """One reviewed value decision for one Yug parameter."""

    yug_attribute_id: str
    yug_attribute_name: str = ""
    internal_attribute_id: Optional[int] = None
    internal_attribute_name: Optional[str] = None
    values: Tuple[dict, ...] = ()

    def target_for(self, supplier_value: str) -> Optional[Tuple[int, str]]:
        for v in self.values:
            if v["supplier_value"] == supplier_value:
                return v["internal_value_id"], v["internal_value"]
        return None


def _parse_value_decisions(raw: object) -> Dict[str, YugValueDecision]:
    """Parse the optional ``value_decisions`` block.

    Enforces the same supplier-isolation rule as attribute decisions: a value
    decision may NOT carry a per-supplier row id, because that is the only way
    a Yug decision could address another supplier's value dictionary.  Identity
    is ``(yug_attribute_id, supplier_value)`` throughout.
    """
    if raw is None:
        return {}
    _require(isinstance(raw, dict), "value_decisions: must be an object")
    blocks = {k: v for k, v in raw.items() if k not in ("notes", "schema")}
    out: Dict[str, YugValueDecision] = {}
    for yug_id, body in blocks.items():
        where = f"value_decisions['{yug_id}']"
        _require(isinstance(body, dict), f"{where}: must be an object")

        leaked = FORBIDDEN_DECISION_KEYS.intersection(body)
        _require(not leaked,
                 f"{where}: a value decision must not reference a supplier row "
                 f"id ({sorted(leaked)}); identity is "
                 f"(yug_attribute_id, supplier_value)")
        _require(body.get("yug_attribute_id") == yug_id,
                 f"{where}: yug_attribute_id does not match its key")

        attr_id = body.get("internal_attribute_id")
        _require(isinstance(attr_id, int) and not isinstance(attr_id, bool)
                 and attr_id > 0,
                 f"{where}: internal_attribute_id must be a positive integer")

        values = body.get("values")
        _require(isinstance(values, list) and values,
                 f"{where}: values must be a non-empty list")

        seen: Dict[str, int] = {}
        parsed = []
        for i, v in enumerate(values):
            vwhere = f"{where}.values[{i}]"
            _require(isinstance(v, dict), f"{vwhere}: must be an object")
            unknown = set(v) - VALUE_DECISION_KEYS
            _require(not unknown,
                     f"{vwhere}: unknown field(s) {sorted(unknown)}")
            for f in VALUE_DECISION_KEYS - {"reason"}:
                _require(f in v, f"{vwhere}: missing required field '{f}'")
            _require(isinstance(v["supplier_value"], str)
                     and v["supplier_value"].strip(),
                     f"{vwhere}: supplier_value must be a non-empty string")
            _require(isinstance(v["internal_value"], str)
                     and v["internal_value"].strip(),
                     f"{vwhere}: internal_value must be a non-empty string")
            _require(isinstance(v["internal_value_id"], int)
                     and not isinstance(v["internal_value_id"], bool)
                     and v["internal_value_id"] > 0,
                     f"{vwhere}: internal_value_id must be a positive integer")
            _require(v["kind"] in VALUE_DECISION_KINDS,
                     f"{vwhere}: kind must be one of "
                     f"{sorted(VALUE_DECISION_KINDS)}, got {v['kind']!r}")
            _require(isinstance(v["reason"], str) and v["reason"].strip(),
                     f"{vwhere}: reason must be a non-empty string")

            # Duplicate identity inside one attribute: the JSON parser cannot
            # see this because the two entries differ in some other field.
            sv = v["supplier_value"]
            if sv in seen:
                raise MappingDataError(
                    f"{vwhere}: duplicate value identity {sv!r} for "
                    f"{yug_id!r} (first seen at index {seen[sv]}); a Yug value "
                    f"must resolve to exactly one internal target")
            seen[sv] = i
            parsed.append(dict(v))

        out[yug_id] = YugValueDecision(
            yug_attribute_id=yug_id,
            yug_attribute_name=body.get("yug_attribute_name", "") or "",
            internal_attribute_id=attr_id,
            internal_attribute_name=body.get("internal_attribute_name"),
            values=tuple(parsed),
        )
    return out


def _parse_concepts(name: str, raw: object, create: bool) -> Dict[str, dict]:
    _require(isinstance(raw, dict), f"{name}: must be an object")
    out: Dict[str, dict] = {}
    for concept, body in raw.items():
        where = f"{name}['{concept}']"
        _require(isinstance(body, dict), f"{where}: must be an object")
        if create:
            _require(isinstance(body.get("internal_attribute_name"), str)
                     and body["internal_attribute_name"].strip(),
                     f"{where}: needs an internal_attribute_name")
        else:
            _require(isinstance(body.get("internal_attribute_id"), int)
                     and body["internal_attribute_id"] > 0,
                     f"{where}: needs a positive internal_attribute_id")
        out[concept] = body
    return out




class YugMappingData:
    """Parsed, validated decision data for one supplier."""

    def __init__(self, attribute_doc: dict, value_doc: dict) -> None:
        self.attribute_doc = attribute_doc
        self.value_doc = value_doc
        self.supplier = attribute_doc.get("supplier", {})
        self.schema_version = attribute_doc.get("schema_version")

        self.reuse_concepts = _parse_concepts(
            "reuse_concepts", attribute_doc.get("reuse_concepts", {}), False)
        self.create_concepts = _parse_concepts(
            "create_concepts", attribute_doc.get("create_concepts", {}), True)

        raw_decisions = attribute_doc.get("decisions")
        _require(isinstance(raw_decisions, dict), "decisions: must be an object")

        self.decisions: Dict[str, YugAttributeDecision] = {}
        for yug_id, raw in raw_decisions.items():
            _require(str(yug_id).isdigit(),
                     f"decisions['{yug_id}']: key must be a numeric "
                     f"params[].id, got {yug_id!r}")
            self.decisions[str(yug_id)] = _parse_decision(str(yug_id), raw)

        self._check_references()
        self._check_legacy(value_doc)
        self.value_decisions = _parse_value_decisions(
            value_doc.get("value_decisions"))

    def _check_legacy(self, value_doc: dict) -> None:
        """The legacy attributes are the six word-id attributes from the price feed."""
        legacy = value_doc.get("legacy_attributes")
        _require(isinstance(legacy, dict), "legacy_attributes: must be an object")
        order = value_doc.get("legacy_attribute_order")
        _require(isinstance(order, list) and sorted(order) == sorted(legacy),
                 "legacy_attribute_order must list exactly the keys of "
                 "legacy_attributes")

    def _check_references(self) -> None:
        for yug_id, d in self.decisions.items():
            if d.decision != "MAP":
                continue
            concept = d.concept
            if concept in self.reuse_concepts:
                declared = self.reuse_concepts[concept]["internal_attribute_id"]
                _require(d.create is False and d.internal_attribute_id == declared,
                         f"decisions['{yug_id}']: reuse concept {concept!r} points "
                         f"at {d.internal_attribute_id} but the concept declares "
                         f"{declared}")
            elif concept in self.create_concepts:
                declared = self.create_concepts[concept]["internal_attribute_name"]
                _require(d.create is True
                         and d.internal_attribute_name == declared,
                         f"decisions['{yug_id}']: create concept {concept!r} points "
                         f"at {d.internal_attribute_name!r} but the concept declares "
                         f"{declared!r}")
            else:
                raise MappingDataError(
                    f"decisions['{yug_id}']: unknown concept {concept!r} — it is "
                    f"in neither reuse_concepts nor create_concepts")

    @property
    def supplier_id(self) -> int:
        return int(self.supplier["supplier_id"])

    @property
    def supplier_code(self) -> str:
        return str(self.supplier["code"])

    def mapped(self) -> List[YugAttributeDecision]:
        return [d for d in self.decisions.values() if d.is_mapped]

    def unmapped(self) -> List[YugAttributeDecision]:
        return [d for d in self.decisions.values() if not d.is_mapped]

    def summary(self) -> Dict[str, int]:
        return {
            "decisions": len(self.decisions),
            "map": len(self.mapped()),
            "unmapped": len(self.unmapped()),
            "reuse_concepts": len(self.reuse_concepts),
            "create_concepts": len(self.create_concepts),
        }


def load_decisions() -> YugMappingData:
    """Load and validate both decision files."""
    attribute_doc = _read_json(ATTRIBUTE_DECISIONS_FILE)
    value_doc = _read_json(VALUE_DECISIONS_FILE)
    data = YugMappingData(attribute_doc, value_doc)
    _require(data.schema_version == SCHEMA_VERSION,
             f"unsupported schema_version {data.schema_version!r}, "
             f"expected {SCHEMA_VERSION}")
    _require(data.value_doc.get("supplier", {}).get("supplier_id")
             == data.supplier.get("supplier_id"),
             "the attribute and value decision files declare different "
             "suppliers")
    return data



def build_legacy_views(data: YugMappingData) -> Tuple[dict, dict, dict, dict]:
    """Return ``(MAP, UNMAPPED, REUSE, CREATE)`` in the historical shape.

    The engine and its tests read these names, so they are rebuilt from the
    JSON and the on-disk data stays the single source of truth.
    """
    reuse = {c: (int(b["internal_attribute_id"]), b["rationale"])
             for c, b in data.reuse_concepts.items()}
    create = {c: (b["internal_attribute_name"], b["type"],
                  b["why_no_existing_attribute"], b["why_reusable"])
              for c, b in data.create_concepts.items()}
    mapped = {d.yug_attribute_id: (d.concept, d.confidence, d.reason)
              for d in data.mapped()}
    unmapped = {d.yug_attribute_id: (d.unmapped_code, d.reason)
                for d in data.unmapped()}
    return mapped, unmapped, reuse, create


def build_value_rules(data: YugMappingData) -> Tuple[frozenset, frozenset, dict]:
    """Return ``(YES, NO, VALUE_UNITS)`` from the value decision file."""
    rules = data.value_doc["value_rules"]
    yes = frozenset(rules["yes_no_synonyms"]["yes"])
    no = frozenset(rules["yes_no_synonyms"]["no"])
    units = dict(rules["measurement_units_by_yug_attribute_id"])
    return yes, no, units


def build_legacy_notes(data: YugMappingData) -> Tuple[Tuple[str, ...], Dict[str, str]]:
    """Return ``(LEGACY_EXTERNAL_IDS, LEGACY_NOTES)``."""
    legacy = data.value_doc["legacy_attributes"]
    return tuple(data.value_doc["legacy_attribute_order"]), dict(legacy)


def validate_against_db(data: YugMappingData, cur,
                        supplier_id: Optional[int] = None) -> Dict[str, List[str]]:
    """Check every referenced id exists for THIS supplier.

    Returns a report of problems; an empty report means the data agrees with
    the database.  Nothing is written.
    """
    sid = data.supplier_id if supplier_id is None else supplier_id
    problems: Dict[str, List[str]] = {"missing_supplier_attributes": [],
                                      "missing_internal_attributes": [],
                                      "missing_value_attributes": [],
                                      "value_attribute_mismatch": [],
                                      "missing_internal_values": [],
                                      "internal_value_mismatch": []}

    cur.execute("SELECT id, external_id FROM supplier_attributes"
                " WHERE supplier_id=%s", (sid,))
    known = {str(r["external_id"]) for r in cur.fetchall()}
    for yug_id in sorted(data.decisions, key=int):
        if yug_id not in known:
            problems["missing_supplier_attributes"].append(yug_id)

    wanted = sorted({d.internal_attribute_id for d in data.mapped()
                     if d.internal_attribute_id is not None})
    if wanted:
        cur.execute("SELECT id FROM attributes WHERE id = ANY(%s)", (wanted,))
        found = {r["id"] for r in cur.fetchall()}
        problems["missing_internal_attributes"] = [i for i in wanted
                                                   if i not in found]

    # Value decisions: every one must belong to THIS supplier, point at an
    # existing internal attribute, and at exactly one internal value that
    # really belongs to that attribute.
    for yug_id, vd in sorted(data.value_decisions.items()):
        if yug_id not in known:
            problems["missing_supplier_attributes"].append(yug_id)
        cur.execute("SELECT id, name FROM attributes WHERE id=%s",
                    (vd.internal_attribute_id,))
        row = cur.fetchone()
        if row is None:
            problems["missing_value_attributes"].append(
                f"{yug_id} -> attribute {vd.internal_attribute_id}")
            continue
        if vd.internal_attribute_name and row["name"] != vd.internal_attribute_name:
            problems["value_attribute_mismatch"].append(
                f"{yug_id}: {vd.internal_attribute_name!r} != "
                f"{row['name']!r}")
        for v in vd.values:
            cur.execute("SELECT id, value, attribute_id FROM attribute_values"
                        " WHERE id=%s", (v["internal_value_id"],))
            av = cur.fetchone()
            if av is None:
                problems["missing_internal_values"].append(
                    f"{yug_id}/{v['supplier_value']} -> value "
                    f"{v['internal_value_id']}")
                continue
            if av["attribute_id"] != vd.internal_attribute_id:
                problems["internal_value_mismatch"].append(
                    f"{yug_id}/{v['supplier_value']}: value "
                    f"{v['internal_value_id']} belongs to attribute "
                    f"{av['attribute_id']}, not {vd.internal_attribute_id}")
            if av["value"] != v["internal_value"]:
                problems["internal_value_mismatch"].append(
                    f"{yug_id}/{v['supplier_value']}: {v['internal_value']!r} "
                    f"!= {av['value']!r}")
    return problems
