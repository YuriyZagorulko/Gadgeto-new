"""ERC supplier importer (supplier_id=4, code='erc').

SCAFFOLD ONLY — the ERC API integration is NOT implemented yet.

This module reserves the platform slot for the fourth fixed system supplier,
following the exact conventions of the existing flat importer modules
(``itlink.py`` / ``dclink.py`` / ``brain.py``):

  * identity constants (``SUPPLIER_CODE`` / ``SUPPLIER_NAME`` / ``SUPPLIER_ID``);
  * the importer class registered in ``app.imports.registry``;
  * the seeded ``suppliers`` row (migration ``052_erc_supplier``).

Everything upstream of the feed itself already works for ERC: the registry
entry, the supplier-scoped dictionary tables (``supplier_categories`` /
``supplier_attributes`` / ``supplier_attribute_values``, keyed by
``(supplier_id, external_id)``) and ``MappingResolver('erc')`` isolation by
``suppliers.code``.  Only downloading, parsing and normalizing the ERC feed
are pending the real API contract.

Both pipeline methods are intentional no-ops that keep the shared pipeline
contract used by ``app.imports.importer_service.run_full_import``:

    sync_dictionaries(import_type) -> {"categories_synced": 0,
                                       "attributes_synced": 0,
                                       "values_synced": 0}
    run(import_type)               -> ImportStats with an empty ``products``

Category resolution for ERC is strictly ID-based (``supplier_id`` +
``external_id``): ERC is NOT listed in ``NAME_FALLBACK_SUPPLIERS``, so there is
no category/attribute name fallback — an unmapped ID stays unmapped.
"""

from dataclasses import dataclass

from app.imports.import_stats import ImportStats as SharedImportStats

SUPPLIER_CODE = "erc"
SUPPLIER_NAME = "ERC"
SUPPLIER_ID = 4

# Placeholder SKU prefix, matching the ITL- / DCL- / BRA- convention. It must be
# confirmed against the real ERC feed before the import is enabled.
SKU_PREFIX = "ERC-"


@dataclass
class ImportStats(SharedImportStats):
    """ERC import statistics (shared counters, no ERC-specific fields yet)."""

    pass


class ERCImporter:
    """Placeholder ERC importer (no feed download / parsing yet).

    Instantiated by the shared pipeline as ``entry["importer"]()`` with no
    arguments, then given ``importer.resolver = MappingResolver('erc')`` before
    ``run()`` is called.
    """

    SKU_PREFIX = SKU_PREFIX
    SUPPLIER_CODE = SUPPLIER_CODE
    SUPPLIER_NAME = SUPPLIER_NAME
    SUPPLIER_ID = SUPPLIER_ID

    def __init__(self, feed_path: str = None, categories_path: str = None,
                 resolver=None):
        self.feed_path = feed_path
        self.categories_path = categories_path
        self.stats = ImportStats()
        self.resolver = resolver

    # ----------------------------------------------------------- dictionaries
    def sync_dictionaries(self, import_type: str = "full") -> dict:
        """Synchronize the ERC category/attribute/value dictionary.

        NOT IMPLEMENTED — the ERC API integration is pending.  Returns the same
        result shape as the other importers with zero counters, so the
        best-effort dictionary step in ``run_full_import`` can call it
        unconditionally and writes nothing to the supplier dictionary tables.

        Future implementation: upsert ERC categories/attributes/values through
        ``SupplierDictSync('erc')`` (external IDs from the ERC feed).
        """
        return {"categories_synced": 0, "attributes_synced": 0,
                "values_synced": 0}

    # -------------------------------------------------------------------- run
    def run(self, import_type: str = "full") -> ImportStats:
        """Run the ERC import.

        NOT IMPLEMENTED — returns empty statistics (``stats.products`` is an
        empty iterable), so an import triggered manually from the admin panel
        completes without touching any catalog data.
        """
        return self.stats
