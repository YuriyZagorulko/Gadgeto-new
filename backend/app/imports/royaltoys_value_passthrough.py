"""Royal Toys Tier-1 value passthrough (no attribute_value_mappings row).

Approved manifest rows marked ``approved_passthrough`` rely on:
  1. attribute mapping (supplier param -> internal attribute);
  2. optional normalization (``royaltoys_value_normalization.json``);
  3. for ``select`` internals — exact enum match on the target attribute;
  4. for ``text`` / ``number`` / ``boolean`` — store normalized supplier text.

Does not auto-create new enum values for ``select`` (unknown -> unmapped).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

_RULES_PATH = Path(__file__).resolve().parent / "data" / "royaltoys_value_normalization.json"

_TEXT_LIKE = frozenset({"text", "number", "boolean"})


@lru_cache(maxsize=1)
def load_normalization_rules() -> tuple[dict[tuple[str, str], str], frozenset[tuple[str, str]]]:
    """(param_name, source_value) -> target_value; blocked pairs."""
    if not _RULES_PATH.is_file():
        return {}, frozenset()
    rows = json.loads(_RULES_PATH.read_text(encoding="utf-8"))
    forward: dict[tuple[str, str], str] = {}
    blocked: set[tuple[str, str]] = set()
    for row in rows:
        param = (row.get("attribute") or "").strip()
        src = (row.get("source_value") or "").strip()
        if not param or not src:
            continue
        key = (param, src)
        if (row.get("approval_status") or "").strip() == "blocked":
            blocked.add(key)
            continue
        if (row.get("approval_status") or "").strip() != "approved":
            continue
        tgt = (row.get("target_value") or "").strip()
        if tgt:
            forward[key] = tgt
    return forward, frozenset(blocked)


def normalize_supplier_value(param_name: str, supplier_value: str) -> str:
    value = str(supplier_value or "").strip()
    rules, blocked = load_normalization_rules()
    key = (param_name.strip(), value)
    if key in blocked:
        return ""
    return rules.get(key, value)


def try_value_passthrough(
    *,
    internal_name: str,
    attribute_id: int | None,
    internal_type: str | None,
    param_name: str,
    supplier_value: str,
    enum_by_attr: dict[int, dict[str, str]],
) -> Optional[tuple[str, str]]:
    """Return (internal_name, canonical_value) or None if passthrough does not apply."""
    normalized = normalize_supplier_value(param_name, supplier_value)
    if not normalized:
        return None
    typ = (internal_type or "text").strip().lower()
    if typ in _TEXT_LIKE:
        return internal_name, normalized
    if typ == "select" and attribute_id:
        canon = enum_by_attr.get(attribute_id, {}).get(normalized.strip().lower())
        if canon:
            return internal_name, canon
    return None
