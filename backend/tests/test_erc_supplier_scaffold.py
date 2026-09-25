"""ERC supplier scaffold tests (supplier_id=4, code='erc').

Covers the platform skeleton added for the new ERC supplier:

* registry / identity-constant contract (fixed system supplier wiring);
* ERCImporter scaffold behaviour (no-op dictionary sync + run);
* strict, supplier-scoped resolver semantics for ERC (no name fallback);
* the seed migration identity + idempotency (integration, test database);
* supplier-scoped dictionary isolation for supplier_id = 4 (integration).

No ERC API call is made — the ERC API integration is not implemented yet.
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.imports import ERCImporter
from app.imports.attribute_processor import ATTR_UNKNOWN_NAME
from app.imports.mapping_resolver import NAME_FALLBACK_SUPPLIERS, MappingResolver
from app.imports.registry import SUPPLIERS

_MIGRATION_RELATIVE = ("migrations", "versions", "052_erc_supplier.py")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_migration_module():
    """Import the ERC seed migration by path (it lives outside the package).

    Searched upwards from this test file so the test runs both from the
    repository root layout and from the backend container (where the
    repository ``migrations/`` directory is mounted at ``/app``).
    """
    for parent in Path(__file__).resolve().parents:
        candidate = parent.joinpath(*_MIGRATION_RELATIVE)
        if candidate.is_file():
            return _load_module("erc_seed_migration_052", candidate)
    pytest.skip("052_erc_supplier migration file not found")


def _make_resolver(**inject) -> MappingResolver:
    """MappingResolver with injected maps, bypassing the DB load.

    Same helper style as tests/test_mapping_resolver_id.py: ERC has no
    dictionary rows or mappings yet, so resolution semantics are verified on
    ``supplier_code='erc'`` instances with explicit content.
    """
    r = object.__new__(MappingResolver)
    r.supplier_code = inject.get("supplier_code", "erc")
    r.attrs = inject.get("attrs", {})
    r.values = inject.get("values", {})
    r.cats = inject.get("cats", {})
    r.attrs_by_ext = inject.get("attrs_by_ext", {})
    r.values_by_ext = inject.get("values_by_ext", {})
    r.cats_by_ext = inject.get("cats_by_ext", {})
    return r


# ===================== registry / identity constants ========================


def test_erc_registered_as_fixed_system_supplier():
    assert "erc" in SUPPLIERS
    assert SUPPLIERS["erc"]["name"] == "ERC"
    assert SUPPLIERS["erc"]["importer"] is ERCImporter


def test_erc_identity_constants():
    assert ERCImporter.SUPPLIER_CODE == "erc"
    assert ERCImporter.SUPPLIER_NAME == "ERC"
    assert ERCImporter.SUPPLIER_ID == 4
    assert ERCImporter.SKU_PREFIX == "ERC-"


def test_existing_suppliers_unchanged_by_erc_registration():
    """Registering ERC must not disturb the existing supplier importers."""
    from app.imports.brain import BrainImporter
    from app.imports.dclink import DCLinkImporter
    from app.imports.itlink import ITLinkImporter

    expected = {
        "itlink": ("IT-Link", ITLinkImporter),
        "dclink": ("DC-Link", DCLinkImporter),
        "brain": ("BRAIN", BrainImporter),
    }
    for code, (name, importer) in expected.items():
        assert SUPPLIERS[code]["name"] == name
        assert SUPPLIERS[code]["importer"] is importer
        assert importer.SUPPLIER_CODE == code


# ===================== importer construction ==============================


class _OfflineClient:
    """Client double: the scaffold tests must never reach connect.erc.ua."""

    base_url = "https://erc.test"

    def __init__(self):
        self.categories = []
        self.vendors = []
        self.products = []

    def get_categories(self, lang="ua", **kwargs):
        return list(self.categories)

    def get_vendors(self, lang="ua", **kwargs):
        return list(self.vendors)

    def get_products(self, **kwargs):
        return list(self.products)


def test_erc_sync_dictionaries_returns_the_shared_shape():
    """ERC has no characteristics endpoint: attributes/values stay at zero."""
    importer = ERCImporter(client=_OfflineClient())
    for import_type in ("full", "prices", "stock"):
        assert importer.sync_dictionaries(import_type) == {
            "categories_synced": 0,
            "attributes_synced": 0,
            "values_synced": 0,
        }


def test_erc_run_returns_empty_stats_for_an_empty_snapshot():
    importer = ERCImporter(client=_OfflineClient())
    # The pipeline assigns the supplier resolver before run().
    importer.resolver = _make_resolver()
    stats = importer.run("full")

    # importer_service iterates stats.products — it must be an empty iterable.
    assert hasattr(stats, "products")
    assert list(stats.products) == []
    assert stats.total == 0
    assert stats.processed == 0
    assert stats.failed == 0
    assert stats.errors == []
    assert importer.stats is stats


def test_erc_stats_survive_pipeline_summary_serialisation():
    """An ERC run must still serialise through the shared pipeline summary.

    ``run_full_import`` ends with ``stats.merge_runner_stats(runner)``.
    """
    importer = ERCImporter(client=_OfflineClient())
    stats = importer.run()
    runner = SimpleNamespace(created=0, updated=0, processed=0, skipped=0,
                             failed=0, warnings=[], errors=[])
    summary = stats.merge_runner_stats(runner)
    assert summary["created"] == 0
    assert summary["processed"] == 0
    assert summary["status"] == "COMPLETED"


# ===================== resolver semantics ===================================


def test_erc_is_not_a_name_fallback_supplier():
    """ERC resolution is strictly ID-based (like Brain), never name-based."""
    assert "erc" not in NAME_FALLBACK_SUPPLIERS


def test_erc_category_resolution_is_id_only():
    r = _make_resolver(
        cats={"Ноутбуки": {"active": True, "internal_name": "Ноутбуки"}},
        cats_by_ext={"10": {"active": True, "internal_name": "Ноутбуки"}},
    )
    assert r.resolve_category(external_id="10") == "Ноутбуки"
    assert r.resolve_category(external_id="999") is None  # no name fallback
    assert r.resolve_category() is None


def test_erc_attribute_id_miss_has_no_name_fallback():
    r = _make_resolver(
        attrs={"Колір": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
        attrs_by_ext={},
    )
    assert r.process_attribute(
        "Колір", "Чорний", supplier_attr_external_id="777",
    ) == ATTR_UNKNOWN_NAME


def test_erc_empty_resolver_has_no_rules():
    """Before any ERC dictionary import the resolver resolves nothing."""
    r = _make_resolver()
    assert r.has_rules() is False
    assert r.resolve_category(external_id="1") is None


# ===================== integration (test database) ==========================


@pytest.mark.integration
def test_erc_seed_migration_creates_supplier_id_4(db_cursor, test_settings):
    """The seed migration yields exactly (id=4, code='erc', name='ERC')."""
    migration = _seed_migration_module()
    cur = db_cursor
    cur.execute("DELETE FROM suppliers WHERE code = 'erc' OR id = 4")
    cur.execute(migration.UPGRADE_SQL)
    cur.execute(
        "SELECT id, code, name, enabled FROM suppliers WHERE code = 'erc'"
    )
    rows = [tuple(r.values()) for r in cur.fetchall()]
    assert rows == [(4, "erc", "ERC", False)]

    # Idempotent: a second run changes nothing and does not raise.
    cur.execute(migration.UPGRADE_SQL)
    cur.execute("SELECT COUNT(*) AS c FROM suppliers WHERE code = 'erc'")
    assert cur.fetchone()["c"] == 1
    cur.execute("DELETE FROM suppliers WHERE code = 'erc'")


@pytest.mark.integration
def test_erc_supplier_dictionary_isolation(db_cursor, test_settings):
    """supplier_categories identity is (supplier_id, external_id).

    The same external ID may exist for ERC (supplier_id=4) and for another
    supplier independently — the ERC dictionary scope is its own supplier_id.
    """
    cur = db_cursor
    cur.execute(
        "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at)"
        " VALUES (1,'itlink','IT-Link',TRUE,NOW(),NOW()),"
        " (4,'erc','ERC',FALSE,NOW(),NOW()) ON CONFLICT DO NOTHING"
    )
    cur.execute(
        "DELETE FROM supplier_categories WHERE external_id = 'ERC-TEST-1'"
    )
    cur.execute(
        "INSERT INTO supplier_categories"
        " (supplier_id, external_id, supplier_name, is_removed, created_at, updated_at)"
        " VALUES (4,'ERC-TEST-1','ERC Test Cat',FALSE,NOW(),NOW()),"
        " (1,'ERC-TEST-1','IT-Link Test Cat',FALSE,NOW(),NOW())"
    )
    cur.execute(
        "SELECT supplier_id, supplier_name FROM supplier_categories"
        " WHERE external_id = 'ERC-TEST-1' ORDER BY supplier_id"
    )
    assert [(r["supplier_id"], r["supplier_name"]) for r in cur.fetchall()] == [
        (1, "IT-Link Test Cat"),
        (4, "ERC Test Cat"),
    ]

    # A supplier-scoped read (what the ERC importer will do) sees only ERC.
    cur.execute(
        "SELECT supplier_name FROM supplier_categories"
        " WHERE supplier_id = 4 AND external_id = 'ERC-TEST-1'"
    )
    assert [r["supplier_name"] for r in cur.fetchall()] == ["ERC Test Cat"]
    cur.execute(
        "DELETE FROM supplier_categories WHERE external_id = 'ERC-TEST-1'"
    )


@pytest.mark.unit
def test_erc_resolver_load_is_supplier_scoped(monkeypatch):
    """MappingResolver('erc') loads its mapping tables scoped to the supplier.

    The resolver's three preload queries must be scoped by ``suppliers.code``
    — that is the Tier-1 isolation guarantee for supplier_id = 4.  The DB is
    faked so this contract is verified without a live PostgreSQL.
    """
    from app.imports import mapping_resolver as mr

    executed: list[tuple[str, tuple]] = []

    class _FakeCursor:
        def execute(self, sql, params=None):
            executed.append((" ".join(sql.split()), params))

        def fetchall(self):
            return []

        def close(self):
            pass

    class _FakeConnection:
        def cursor(self, cursor_factory=None):
            return _FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(mr.psycopg2, "connect", lambda dsn: _FakeConnection())

    resolver = MappingResolver("erc")
    assert resolver.supplier_code == "erc"
    assert resolver.has_rules() is False
    assert resolver.resolve_category(external_id="1") is None
    assert resolver.process_attribute("Колір", "Чорний") == ATTR_UNKNOWN_NAME

    # attributes, values, categories — every query scoped to code = 'erc'.
    assert len(executed) == 3
    for sql, params in executed:
        assert "s.code = %s" in sql
        assert params == ("erc",)
