"""Prom.ua category mapping quality helpers for export coverage audits.

Used to measure whether an exported ``categoryId`` is a trustworthy, leaf-level
Prom category — not merely whether a ``channel_category_mappings`` row exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Any, Mapping, Optional

PROM_CHANNEL_ID = 2

# Top-level / bucket Prom groups that must not be used as product ``categoryId``.
# Prom often re-classifies offers when the feed points at these nodes (cabinet
# report: thousands of "auto-detected" categories).
ROOT_OR_PARENT_DENYLIST: frozenset[str] = frozenset({
    "144117055",
    "1011", "1012", "1001", "1002", "1003", "1004", "1005", "1006",
    "1007", "1008", "1009", "1010", "1014", "1015", "1016", "1017",
    "1018", "1019", "1020",
})

TRUSTED_SOURCES_HIGH: frozenset[str] = frozenset({
    "manual",
    "prom_map_remediation",
    "prom_cat_remediation",
    "prom_cat_rem_090",
    "prom_cat_rem_091",
    "prom_cat_rem_092",
    "prom_cat_rem_093",
    "rt079_cat",
    "rt081_cat",
    "rt083_cat",
    "rt085_cat",
    "gapfill_exact",
})

TRUSTED_SOURCES_MEDIUM: frozenset[str] = frozenset({
    "auto_matcher",
    "gapfill_alias",
})

AUTO_MATCHER_MIN_CONFIDENCE: float = 0.85
NAME_ALIGNMENT_MIN_RATIO: float = 0.62


def _normalize_name(value: str) -> str:
    return re.sub(r"[^a-zа-яіїєґ0-9]+", " ", (value or "").lower()).strip()


def name_alignment_ratio(internal_name: str, prom_name: str) -> float:
    """Similarity between internal category name and Prom external name."""
    a, b = _normalize_name(internal_name), _normalize_name(prom_name)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def build_parent_index(
    external_categories: Mapping[str, Mapping[str, Any]],
) -> frozenset[str]:
    """Return external_ids that are parents of at least one Prom category."""
    parents: set[str] = set()
    for row in external_categories.values():
        parent = row.get("parent_external_id")
        if parent:
            parents.add(str(parent))
    return frozenset(parents)


def is_denied_prom_category(external_id: str) -> bool:
    return str(external_id or "") in ROOT_OR_PARENT_DENYLIST


def is_leaf_prom_category(
    external_id: str,
    parent_index: frozenset[str],
) -> bool:
    eid = str(external_id or "")
    if not eid or is_denied_prom_category(eid):
        return False
    return eid not in parent_index


@dataclass(frozen=True)
class MappingQuality:
    tier: str
    reason: str

    @property
    def is_verified(self) -> bool:
        return self.tier in ("verified_high", "verified_medium")


def classify_prom_mapping(
    *,
    external_category_id: Optional[str],
    external_categories: Mapping[str, Mapping[str, Any]],
    parent_index: frozenset[str],
    map_status: str,
    map_source: str,
    confidence: Optional[float],
    internal_category_name: str = "",
    prom_category_name: str = "",
) -> MappingQuality:
    """Classify one product's Prom category mapping for coverage metrics."""
    eid = str(external_category_id or "")
    if not eid or eid not in external_categories:
        return MappingQuality("missing_or_unknown_prom_id", "no_taxonomy_row")
    if is_denied_prom_category(eid):
        return MappingQuality("root_or_top_bucket", "denylist_parent_bucket")
    if eid in parent_index:
        return MappingQuality("prom_parent_not_leaf", "prom_category_has_children")
    if (map_status or "").strip() != "accepted":
        return MappingQuality("not_accepted", "mapping_not_accepted")

    src = (map_source or "").strip()
    conf = float(confidence or 0.0)
    aligned = name_alignment_ratio(internal_category_name, prom_category_name)

    if src in TRUSTED_SOURCES_HIGH:
        return MappingQuality("verified_high", src)
    if src in TRUSTED_SOURCES_MEDIUM:
        if src == "auto_matcher" and conf < AUTO_MATCHER_MIN_CONFIDENCE:
            if aligned >= NAME_ALIGNMENT_MIN_RATIO:
                return MappingQuality("verified_medium", "auto_matcher_name_aligned")
            return MappingQuality("auto_low_confidence", "auto_matcher_below_threshold")
        return MappingQuality("verified_medium", src)
    if src.startswith("gapfill"):
        if aligned >= NAME_ALIGNMENT_MIN_RATIO:
            return MappingQuality("verified_medium", "gapfill_name_aligned")
        return MappingQuality("gapfill_fallback", src)
    if aligned >= NAME_ALIGNMENT_MIN_RATIO:
        return MappingQuality("verified_medium", "name_aligned_other_source")
    return MappingQuality("other_accepted", src or "unknown")


__all__ = [
    "AUTO_MATCHER_MIN_CONFIDENCE",
    "MappingQuality",
    "NAME_ALIGNMENT_MIN_RATIO",
    "PROM_CHANNEL_ID",
    "ROOT_OR_PARENT_DENYLIST",
    "TRUSTED_SOURCES_HIGH",
    "TRUSTED_SOURCES_MEDIUM",
    "build_parent_index",
    "classify_prom_mapping",
    "is_denied_prom_category",
    "is_leaf_prom_category",
    "name_alignment_ratio",
]
