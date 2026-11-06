"""Shared structured import statistics for supplier importers.

Replaces the ad-hoc per-importer ImportStats dataclasses with a single
class that:

- Uses deduplicated counters (dictionaries) for unmapped categories,
  attributes, and attribute values -- avoiding thousands of duplicate
  string entries.
- Tracks occurrence counts and a bounded list of affected SKUs.
- Computes an import status (COMPLETED / COMPLETED_WITH_WARNINGS / FAILED)
  based on the presence of real errors vs. merely unmapped data.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Maximum number of SKUs to retain per unmapped entry (for admin report brevity).
_MAX_SKUS = 100

# Import status constants
COMPLETED = "COMPLETED"
COMPLETED_WITH_WARNINGS = "COMPLETED_WITH_WARNINGS"
FAILED = "FAILED"

# Backward-compatible alias for the old success status.
SUCCEEDED = "SUCCEEDED"


@dataclass
class _UnmappedInfo:
    """Lightweight container for deduplicated unmapped-item tracking."""

    count: int = 0
    supplier_item_id: Optional[str] = None
    skus: List[str] = field(default_factory=list)

    def add(self, sku: Optional[str] = None,
            supplier_item_id: Optional[str] = None):
        self.count += 1
        if supplier_item_id and not self.supplier_item_id:
            self.supplier_item_id = supplier_item_id
        if sku and len(self.skus) < _MAX_SKUS:
            self.skus.append(sku)


@dataclass
class ImportStats:
    """Structured import statistics shared by IT-Link and DC-Link importers.

    Fields:
        total: Total number of items/offers in the supplier feed.
        processed: Number of products that passed parsing and were normalised.
        created / updated: Set externally by ImportRunner after persistence.
        skipped: Products skipped because their supplier category had no
            active mapping (NOT counted as ``failed``).
        failed: Products / items that failed due to real parsing/runtime
            errors (NOT unmapped-category skips).
        duplicate_skus: Duplicate SKU occurrences.
        empty_skus: Items with empty / missing SKU.
        unmapped_categories: {supplier_cat_name: _UnmappedInfo}
        unmapped_attributes: {supplier_attr_name: _UnmappedInfo}
        unmapped_attribute_values: {attr_name: {supplier_value: _UnmappedInfo}}
        warnings: Free-text warnings (e.g. protected-field collisions).
        errors: Structured error dicts with item refs.
        products: Normalised products ready for persistence.
        skipped_unpriced: Items the SUPPLIER published without a usable price.
        data_errors: Structured records for those supplier-data rejections.

    Two classes of problem are tracked separately, because they mean very
    different things:

    * ``errors`` / ``failed`` - the IMPORTER or its infrastructure went wrong
      (database, transaction, API/network, parser, persistence). These fail the
      whole job.
    * ``skipped_unpriced`` / ``data_errors`` - the SUPPLIER published a record
      we cannot use (most commonly a zero/missing selling price). The importer
      worked correctly and the rest of the catalogue imported fine, so these
      are counted and reported but must NOT fail the job.
    """

    total: int = 0
    processed: int = 0
    created: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    # Items rejected because the SUPPLIER published no usable selling price.
    skipped_unpriced: int = 0
    duplicate_skus: int = 0
    empty_skus: int = 0
    # Count of items in the raw feed before parsing, used to detect
    # imports that appear to succeed but actually processed nothing.
    feed_count: int = 0

    unmapped_categories: Dict[str, _UnmappedInfo] = field(default_factory=dict)
    unmapped_attributes: Dict[str, _UnmappedInfo] = field(default_factory=dict)
    unmapped_attribute_values: Dict[str, Dict[str, _UnmappedInfo]] = field(
        default_factory=dict
    )

    warnings: List[str] = field(default_factory=list)
    errors: List[dict] = field(default_factory=list)
    # Supplier-data rejections: items the supplier published that we cannot
    # import (e.g. selling price <= 0).  Deliberately NOT in ``errors``: these
    # are not importer failures and must not fail the job.
    data_errors: List[dict] = field(default_factory=list)
    products: list = field(default_factory=list)

    # ------------------------------------------------------------------ helpers

    @property
    def has_unmapped(self) -> bool:
        """True if any unmapped categories, attributes, or values were found."""
        return (
            bool(self.unmapped_categories)
            or bool(self.unmapped_attributes)
            or bool(self.unmapped_attribute_values)
        )

    @property
    def has_errors(self) -> bool:
        """True if any real (non-unmapped, non-supplier-data) error occurred.

        Only IMPORTER/infrastructure failures count: database, transaction,
        API/network, parser and persistence errors. A supplier record we cannot
        use is reported through ``data_errors`` and must NOT fail the job.
        """
        return self.failed > 0 or len(self.errors) > 0

    @property
    def has_data_skips(self) -> bool:
        """True if the supplier published records we had to skip (e.g. no price)."""
        return self.skipped_unpriced > 0 or len(self.data_errors) > 0

    def record_data_skip(self, sku: Optional[str], reason: str, **context) -> None:
        """Record an item the SUPPLIER published that we cannot import.

        This is a supplier-data problem, not an importer failure: the job keeps
        running and the rest of the catalogue imports normally. The item is
        counted in both ``skipped`` (so processed + skipped + failed still adds
        up to total) and the dedicated ``skipped_unpriced`` counter, and the
        full diagnostic context is kept in ``data_errors`` so the rejection
        stays auditable after the run.

        No price is ever invented here; the caller has already rejected the
        item rather than substituting a fallback.
        """
        self.skipped += 1
        self.skipped_unpriced += 1
        entry: Dict[str, object] = {"sku": sku, "reason": reason}
        entry.update(context)
        self.data_errors.append(entry)

    @property
    def status(self) -> str:
        """Compute the import status from collected stats.

        - FAILED if any IMPORTER/infrastructure error occurred (DB, transaction,
          API/network, parser, persistence).
        - FAILED if the feed had products (feed_count > 0) but none were
          successfully created or updated (e.g., downstream API failure).
        - COMPLETED_WITH_WARNINGS if the import finished but the supplier
          published unmappable/unusable data, or items had to be skipped
          (e.g. a zero selling price).
        - COMPLETED if everything finished cleanly.
        """
        if self.has_errors:
            return FAILED
        # If the supplier feed had products but zero were persisted,
        # something went wrong (e.g., info endpoint failure).
        if self.feed_count > 0 and self.created == 0 and self.updated == 0:
            return FAILED
        if self.has_unmapped or self.has_data_skips:
            return COMPLETED_WITH_WARNINGS
        return COMPLETED

    # -------------------------------------------------------- recording methods

    def record_unmapped_category(
        self,
        name: str,
        supplier_category_id: Optional[str] = None,
        sku: Optional[str] = None,
    ):
        """Record a supplier category that had no active mapping."""
        info = self.unmapped_categories.get(name)
        if info is None:
            info = _UnmappedInfo(supplier_item_id=supplier_category_id)
            self.unmapped_categories[name] = info
        info.add(sku=sku, supplier_item_id=supplier_category_id)

    def record_unknown_attribute(self, name: str, sku: Optional[str] = None):
        """Record a supplier attribute name with no mapping."""
        info = self.unmapped_attributes.get(name)
        if info is None:
            info = _UnmappedInfo()
            self.unmapped_attributes[name] = info
        info.add(sku=sku)

    def record_unknown_attribute_value(
        self,
        attr_name: str,
        value: str,
        sku: Optional[str] = None,
    ):
        """Record a supplier attribute value with no active value mapping."""
        inner = self.unmapped_attribute_values.setdefault(attr_name, {})
        info = inner.get(value)
        if info is None:
            info = _UnmappedInfo()
            inner[value] = info
        info.add(sku=sku)

    # ----------------------------------------------------------- serialisation

    def to_summary_dict(self) -> dict:
        """Return a JSON-serialisable summary of the stats and unmapped data."""
        def _cat(d: Dict[str, _UnmappedInfo]) -> dict:
            return {
                k: {"count": v.count, "id": v.supplier_item_id, "skus": v.skus}
                for k, v in d.items()
            }

        def _val(d: Dict[str, Dict[str, _UnmappedInfo]]) -> dict:
            return {
                k: {vv: {"count": vi.count, "skus": vi.skus}
                    for vv, vi in inner.items()}
                for k, inner in d.items()
            }

        warnings = list(self.warnings)
        if self.skipped_unpriced:
            # One aggregate line instead of one per item, so a supplier with
            # hundreds of unpriced records does not bloat the report.
            warnings.append(
                f"Пропущено товарів без ціни (supplier sprice <= 0): "
                f"{self.skipped_unpriced}"
            )

        return {
            "total": self.total,
            "feed_count": self.feed_count,
            "processed": self.processed,
            "created": self.created,
            "updated": self.updated,
            "skipped": self.skipped,
            "skipped_unpriced": self.skipped_unpriced,
            "failed": self.failed,
            "duplicate_skus": self.duplicate_skus,
            "empty_skus": self.empty_skus,
            "unmapped_categories": _cat(self.unmapped_categories),
            "unmapped_attributes": _cat(self.unmapped_attributes),
            "unmapped_attribute_values": _val(self.unmapped_attribute_values),
            "warnings": warnings,
            "errors": self.errors,
            "data_errors": self.data_errors,
            "has_unmapped": self.has_unmapped,
            "has_errors": self.has_errors,
            "has_data_skips": self.has_data_skips,
            "status": self.status,
        }

    def merge_runner_stats(self, runner) -> dict:
        """Merge ImportRunner persistence stats into a final summary dict.

        Called by ``importer_service.run_full_import`` after the persistence
        loop completes.  The runner provides ``created``, ``updated``,
        ``skipped``, ``failed``, ``warnings``, and ``errors`` for the
        persistence phase.
        """
        summary = self.to_summary_dict()
        summary["created"] = getattr(runner, "created", 0)
        summary["updated"] = getattr(runner, "updated", 0)
        summary["processed"] = getattr(runner, "processed", 0) or self.processed
        summary["skipped"] = self.skipped + getattr(runner, "skipped", 0)
        summary["failed"] = self.failed + getattr(runner, "failed", 0)
        summary["warnings"] = list(self.warnings) + list(
            getattr(runner, "warnings", [])
        )
        summary["errors"] = list(self.errors) + list(getattr(runner, "errors", []))
        summary["data_errors"] = list(self.data_errors)
        if summary.get("skipped_unpriced"):
            summary["warnings"].append(
                f"Пропущено товарів без ціни (supplier sprice <= 0): "
                f"{summary['skipped_unpriced']}"
            )
        brand_stats = getattr(runner, "get_brand_stats", None)
        if callable(brand_stats):
            summary["brands"] = brand_stats()
        seen = getattr(runner, "seen_feed_count", 0) or 0
        if not seen:
            seen = len(getattr(runner, "seen_feed_skus", ()) or ())
        summary["seen_feed_count"] = int(seen)
        # Recompute status after merging persistence errors. Only importer or
        # infrastructure failures produce FAILED; supplier-data skips and
        # unmapped data yield COMPLETED_WITH_WARNINGS.
        has_errors = summary["failed"] > 0 or len(summary["errors"]) > 0
        if has_errors:
            summary["status"] = FAILED
        elif summary["feed_count"] > 0 and summary["created"] == 0 and summary["updated"] == 0:
            summary["status"] = FAILED
        elif summary["has_unmapped"] or summary.get("has_data_skips"):
            summary["status"] = COMPLETED_WITH_WARNINGS
        else:
            summary["status"] = COMPLETED
        return summary
