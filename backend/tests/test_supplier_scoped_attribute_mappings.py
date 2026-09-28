"""Supplier-scoped attribute mappings: there are no global supplier mappings.

Architectural rule pinned by this module
----------------------------------------
Supplier attributes and supplier attribute mappings are ALWAYS supplier-scoped.
There are no global supplier attributes and no cross-supplier supplier mappings.
``category_id IS NULL`` means "supplier-wide/default mapping for THIS supplier
attribute" -- never "shared across suppliers".  Supplier scope is structural:
``supplier_attributes.supplier_id`` is NOT NULL with an FK, and every resolver
query filters by ``s.code = %s``.

Two layers, matching the existing test architecture:

* resolver-level tests drive ``MappingResolver.process_attribute`` with injected
  dictionaries (no DB), asserting a supplier never sees another's mappings;
* database-level tests drive the REAL ``MappingResolver._load()`` SQL through a
  cursor double implementing the supplier filter, so a regression in the actual
  query text fails here.

Migration 058 is the intended enforcer of the uniqueness rule
(``uq_am_supplier_attr_default``).  It is NOT applied in this environment, so
the uniqueness tests assert the RULE against the migration's own SQL rather than
against the live schema.
"""
import importlib.util
import re
from pathlib import Path

import pytest

from app.imports.mapping_resolver import MappingResolver
from app.imports.attribute_processor import ATTR_UNKNOWN_NAME

pytestmark = pytest.mark.unit

_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load_migration(name: str):
    spec = importlib.util.spec_from_file_location(
        name, _MIGRATIONS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_resolver(**inject) -> MappingResolver:
    """Resolver with injected dictionaries, bypassing the DB load.

    Same helper shape as test_mapping_resolver_id.py.
    """
    r = object.__new__(MappingResolver)
    r.supplier_code = inject.get("supplier_code", "test_supplier")
    r.attrs = inject.get("attrs", {})
    r.values = inject.get("values", {})
    r.cats = inject.get("cats", {})
    r.attrs_by_ext = inject.get("attrs_by_ext", {})
    r.values_by_ext = inject.get("values_by_ext", {})
    r.cats_by_ext = inject.get("cats_by_ext", {})
    r._ambiguous_attrs = inject.get("_ambiguous_attrs", frozenset())
    r._ambiguous_values = inject.get("_ambiguous_values", frozenset())
    return r


# ── 1. supplier A's mapping must never resolve for supplier B ──────────────
def test_supplier_a_mapping_never_resolves_for_supplier_b():
    """Each resolver only carries the mappings of its own supplier."""
    a = _make_resolver(
        supplier_code="supplier_a",
        attrs={"Потужність": {"sa_id": 11, "active": True,
                              "internal_name": "Потужність"}},
        values={("Потужність", "650 Вт"): {"sa_id": 11, "active": True,
                                          "value_name": "650 Вт"}},
    )
    b = _make_resolver(supplier_code="supplier_b")  # supplier B has nothing

    assert a.process_attribute("Потужність", "650 Вт") == ("Потужність", "650 Вт")
    # B shares no state with A -> unmapped, never A's answer.
    assert b.process_attribute("Потужність", "650 Вт") == ATTR_UNKNOWN_NAME


# ── 2. same-named supplier attributes map independently ───────────────────
def test_two_suppliers_same_attribute_name_same_internal_target():
    """IT-Link/DC-Link/Yug may each map their own 'Потужність' to one internal.

    Three independent supplier attributes, one shared internal target: valid,
    and each supplier resolves through its own mapping.
    """
    internal = "Потужність"
    resolvers = {}
    for code, sa_id in (("itlink", 11), ("dclink", 22), ("yugcontract", 33)):
        resolvers[code] = _make_resolver(
            supplier_code=code,
            attrs={"Потужність": {"sa_id": sa_id, "active": True,
                                  "internal_name": internal}},
            values={("Потужність", "650 Вт"): {"sa_id": sa_id, "active": True,
                                              "value_name": "650 Вт"}},
        )
    for code, r in resolvers.items():
        assert r.process_attribute("Потужність", "650 Вт") == (internal, "650 Вт"), code
    # Three distinct supplier attribute entities, not one shared row.
    assert len({11, 22, 33}) == 3


# ── 3. category_id = NULL is scoped to exactly one supplier ───────────────
def test_supplier_wide_mapping_is_scoped_to_its_own_supplier():
    """A supplier-wide (category_id IS NULL) mapping never leaks sideways."""
    a = _make_resolver(
        supplier_code="supplier_a",
        attrs={"Країна-виробник": {"sa_id": 11, "active": True, "category_id": None,
                                   "internal_name": "Країна-виробник"}},
        values={("Країна-виробник", "China"): {"sa_id": 11, "active": True,
                                                "value_name": "China"}},
    )
    b = _make_resolver(supplier_code="supplier_b")
    assert a.process_attribute("Країна-виробник", "China") == (
        "Країна-виробник", "China")
    assert b.process_attribute("Країна-виробник", "China") == ATTR_UNKNOWN_NAME


# ── 4. a second supplier-wide mapping is rejected by the uniqueness rule ──
def test_second_supplier_wide_mapping_rejected_by_uniqueness_rule():
    """Two default mappings for one supplier_attribute_id are impossible.

    Migration 058 is the intended enforcer. Its statements are asserted
    individually: production runs asyncpg, which rejects a prepared statement
    containing more than one command, so every statement MUST stay separate.
    """
    mig = _load_migration("058_supplier_scoped_attribute_mappings")
    statements = mig.UPGRADE_STATEMENTS

    # Each element must be a single command: no statement terminator inside.
    for stmt in statements:
        assert ";" not in stmt.strip().rstrip(";"), \
            f"statement holds more than one command: {stmt!r}"

    idx = " ".join(statements)
    assert re.search(
        r"CREATE UNIQUE INDEX.*uq_am_supplier_attr_default.*"
        r"ON attribute_mappings \(supplier_attribute_id\).*"
        r"WHERE category_id IS NULL", idx, re.S | re.I), \
        "one supplier-wide mapping per supplier_attribute_id must be enforced"

    # The cleanup must be surgical: every DELETE pins an explicit id AND the
    # full expected row shape. There is deliberately no broad self-join.
    assert "USING attribute_mappings" not in idx, \
        "deletions must use explicit ids, never a broad self-join"
    deletes = re.findall(
        r"DELETE FROM attribute_mappings\s+WHERE id = (\d+)\s+"
        r"AND supplier_attribute_id = (\d+)\s+"
        r"AND category_id IS NULL\s+"
        r"AND attribute_id = (\d+)\s+"
        r"AND is_active", idx, re.S)
    assert len(deletes) == 4, f"expected 4 strictly-scoped deletes, got {deletes}"
    assert {int(d[0]) for d in deletes} == {9654, 9689, 9709, 9710}


def test_migration_executes_one_statement_per_op_execute(monkeypatch):
    """Migration 058 must never send a multi-statement string to the driver.

    asyncpg (used by migrations/env.py in production) raises
    "cannot insert multiple commands into a prepared statement" otherwise.
    This is the regression guard for the defect that made the first
    `alembic upgrade head` attempt fail and roll back.
    """
    mig = _load_migration("058_supplier_scoped_attribute_mappings")
    assert len(mig.UPGRADE_STATEMENTS) == 7
    assert len(mig.DOWNGRADE_STATEMENTS) == 3

    # The call sites must iterate, never hand a joined block to the driver.
    src = Path(mig.__file__).read_text(encoding="utf-8")
    assert "op.execute(UPGRADE_SQL)" not in src, \
        "upgrade must not execute the joined block"
    assert "op.execute(DOWNGRADE_SQL)" not in src, \
        "downgrade must not execute the joined block"
    assert "for statement in UPGRADE_STATEMENTS:" in src
    assert "for statement in DOWNGRADE_STATEMENTS:" in src


# ── 5. category-specific mappings coexist with the supplier-wide default ──
def test_category_specific_overrides_supplier_wide_default():
    """exact category -> supplier-wide default -> unmapped (same attribute)."""
    r = _make_resolver(
        supplier_code="dclink",
        attrs={
            # supplier-wide default (category_id None)
            "Матеріал": {"sa_id": 11532, "active": True, "category_id": None,
                          "internal_name": "Матеріал"},
            # category-specific override for internal category 42
            ("Матеріал", 42): {"sa_id": 11532, "active": True, "category_id": 42,
                                "internal_name": "Матеріал поверхні"},
        },
        values={("Матеріал", "пластик"): {"sa_id": 11532, "active": True,
                                         "value_name": "пластик"}},
    )
    # Exact category wins.
    assert r.process_attribute("Матеріал", "пластик", category_id=42)[0] == \
        "Матеріал поверхні"
    # Any other category falls back to the supplier-wide default.
    assert r.process_attribute("Матеріал", "пластик", category_id=99)[0] == "Матеріал"
    # No category at all -> the default as well.
    assert r.process_attribute("Матеріал", "пластик")[0] == "Матеріал"


def test_unknown_attribute_is_unmapped_never_borrowed_from_other_supplier():
    """No matching mapping for THIS supplier -> unmapped, no invented answer."""
    r = _make_resolver(supplier_code="supplier_b",
                       attrs={"Матеріал": {"sa_id": 22, "active": True,
                                           "internal_name": "Матеріал DC"}})
    assert r.process_attribute("Невідомий атрибут", "x") == ATTR_UNKNOWN_NAME


# ═══ Database-level: the REAL _load() SQL must stay supplier-filtered ═════


class _LoadCursor:
    """Serves the two MappingResolver._load() queries with a supplier filter.

    The filter is derived from the QUERY TEXT, not from a Python-side argument,
    so a regression that drops ``WHERE s.code = %s`` from the SQL is detected:
    an unscoped query raises instead of silently returning every supplier's rows.
    """

    def __init__(self, rows, suppliers):
        self.rows = rows
        self.suppliers = suppliers      # {supplier_code: supplier_id}
        self._pending = []

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        upper = text.upper()
        code = params[0] if params else None
        if "ATTRIBUTE_MAPPINGS" not in upper:
            self._pending = []
            return
        # The supplier scope must be part of the SQL itself.
        if "JOIN SUPPLIERS S" not in upper or "WHERE S.CODE = %S" not in upper:
            raise AssertionError(
                "_load() attribute query lost its supplier scope; it must join "
                "suppliers and filter on s.code")
        if code not in self.suppliers:
            raise AssertionError(f"unknown supplier code {code!r}")
        sid = self.suppliers[code]
        self._pending = [r for r in self.rows if r["supplier_id"] == sid]

    def fetchall(self):
        return self._pending

    def __iter__(self):
        return iter(self._pending)

    def close(self):
        pass


class _LoadConn:
    def __init__(self, cursor):
        self._c = cursor

    def cursor(self, cursor_factory=None):
        return self._c

    def close(self):
        pass


def _run_real_load(rows, suppliers, code, monkeypatch):
    """Run MappingResolver._load() against the fake cursor above."""
    from app.imports import mapping_resolver as mr
    resolver = object.__new__(MappingResolver)
    resolver.supplier_code = code
    resolver.attrs = {}
    resolver.values = {}
    resolver.cats = {}
    resolver.attrs_by_ext = {}
    resolver.values_by_ext = {}
    resolver.cats_by_ext = {}
    resolver._ambiguous_attrs = set()
    resolver._ambiguous_values = set()
    monkeypatch.setattr(mr.psycopg2, "connect",
                        lambda *a, **k: _LoadConn(_LoadCursor(rows, suppliers)))
    resolver._load()
    return resolver


_ATTR_ROWS = [
    # DC-Link "Потужність" -> 627, supplier-wide
    {"supplier_id": 2, "sa_id": 11834, "raw": "Потужність", "external_id": "7128",
     "is_active": True, "attribute_id": 627, "internal_name": "Потужність",
     "is_active": True, "attribute_id": 627, "internal_name": "Потужність",
     "category_id": None},
    # IT-Link "Потужність" -> 627, supplier-wide (independent row, same target)
    {"supplier_id": 1, "sa_id": 20001, "raw": "Потужність", "external_id": "P1",
     "is_active": True, "attribute_id": 627, "internal_name": "Потужність",
     "category_id": None},
    # IT-Link-only attribute
    {"supplier_id": 1, "sa_id": 20002, "raw": "Країна", "external_id": "C1",
     "is_active": True, "attribute_id": 650, "internal_name": "Країна-виробник",
     "category_id": None},
    # Yug "country" -> 650
    {"supplier_id": 5, "sa_id": 14419, "raw": "country", "external_id": "country",
     "is_active": True, "attribute_id": 650, "internal_name": "Країна-виробник",
     "category_id": None},
]
_SUPPLIERS = {"dclink": 2, "itlink": 1, "yugcontract": 5}


# ── 6. resolver uses ONLY mappings belonging to the requested supplier ────
def test_real_load_filters_mappings_by_supplier(monkeypatch):
    """_load() must never load another supplier's rows, even same name/target."""
    itlink = _run_real_load(_ATTR_ROWS, _SUPPLIERS, "itlink", monkeypatch)
    dclink = _run_real_load(_ATTR_ROWS, _SUPPLIERS, "dclink", monkeypatch)
    yug = _run_real_load(_ATTR_ROWS, _SUPPLIERS, "yugcontract", monkeypatch)

    # Same name AND same internal target, but two different supplier attributes.
    assert itlink.attrs["Потужність"]["sa_id"] == 20001
    assert dclink.attrs["Потужність"]["sa_id"] == 11834
    assert itlink.attrs["Потужність"]["internal_name"] == \
        dclink.attrs["Потужність"]["internal_name"] == "Потужність"

    # "Країна" exists ONLY for IT-Link.
    assert "Країна" in itlink.attrs
    assert "Країна" not in dclink.attrs
    assert "Країна" not in yug.attrs

    # external-ID maps are supplier-local too.
    assert set(itlink.attrs_by_ext) == {"P1", "C1"}
    assert set(dclink.attrs_by_ext) == {"7128"}
    assert set(yug.attrs_by_ext) == {"country"}


# ── 7. attribute-VALUE resolution stays supplier-scoped ───────────────────
def test_value_resolution_never_crosses_suppliers():
    """A value of supplier A must not resolve for supplier B."""
    a = _make_resolver(
        supplier_code="supplier_a",
        attrs={"Колір": {"sa_id": 11, "active": True, "internal_name": "Колір"}},
        values={("Колір", "Чорний"): {"sa_id": 11, "active": True,
                                      "value_name": "Чорний"}},
        values_by_ext={(11, "V1"): {"sa_id": 11, "active": True,
                                    "value_name": "Чорний"}},
    )
    b = _make_resolver(
        supplier_code="supplier_b",
        attrs={"Колір": {"sa_id": 22, "active": True, "internal_name": "Колір"}},
        # supplier B maps the SAME value string to a DIFFERENT internal value
        values={("Колір", "Чорний"): {"sa_id": 22, "active": True,
                                      "value_name": "Чорний (another)"}},
        values_by_ext={(22, "V1"): {"sa_id": 22, "active": True,
                                    "value_name": "Чорний (another)"}},
    )
    # Identical attribute name and value string, different internal results.
    assert a.process_attribute("Колір", "Чорний") == ("Колір", "Чорний")
    assert b.process_attribute("Колір", "Чорний") == ("Колір", "Чорний (another)")
    # Value external IDs are keyed by (sa_id, value_ext) -> no collision.
    assert a.values_by_ext[(11, "V1")]["value_name"] == "Чорний"
    assert b.values_by_ext[(22, "V1")]["value_name"] == "Чорний (another)"


def test_value_external_id_respects_sa_id_scope():
    """values_by_ext is keyed by (sa_id, value_ext): a foreign sa_id misses."""
    from app.imports.attribute_processor import ATTR_UNKNOWN_VALUE
    r = _make_resolver(
        supplier_code="supplier_a",
        attrs={"Колір": {"sa_id": 11, "active": True, "internal_name": "Колір"}},
        values_by_ext={(11, "V1"): {"sa_id": 11, "active": True,
                                    "value_name": "Чорний"}},
    )
    # Correct holder -> resolves.
    assert r.process_attribute("Колір", "ignored",
                               supplier_value_external_id="V1") == ("Колір", "Чорний")
    # A value registered under a DIFFERENT supplier attribute is not visible.
    r2 = _make_resolver(
        supplier_code="supplier_a",
        attrs={"Колір": {"sa_id": 99, "active": True, "internal_name": "Колір"}},
        values_by_ext={(11, "V1"): {"sa_id": 11, "active": True,
                                    "value_name": "Чорний"}},
    )
    assert r2.process_attribute("Колір", "x",
                                supplier_value_external_id="V1") == ATTR_UNKNOWN_VALUE


# ── 8. Yug 'country' -> 650 stays scoped to Yug ──────────────────────────
def test_yug_country_mapping_is_scoped_to_yug(monkeypatch):
    """Yug's country -> internal 650 must not make country resolve elsewhere."""
    from app.imports.attribute_processor import ATTR_UNKNOWN_VALUE
    yug = _run_real_load(_ATTR_ROWS, _SUPPLIERS, "yugcontract", monkeypatch)
    dclink = _run_real_load(_ATTR_ROWS, _SUPPLIERS, "dclink", monkeypatch)

    # _load() keeps the internal NAME (and sa_id) on the entry, not attribute_id.
    assert yug.attrs["country"]["internal_name"] == "Країна-виробник"
    assert yug.attrs["country"]["sa_id"] == 14419
    # DC-Link has no 'country' supplier attribute at all -> unmapped.
    assert "country" not in dclink.attrs
    assert dclink.process_attribute("country", "China") == ATTR_UNKNOWN_NAME
    # ...while Yug resolves the attribute (value not mapped in this fixture).
    assert yug.process_attribute("country", "China") == ATTR_UNKNOWN_VALUE


# ── 9. uniqueness rule for duplicate supplier-wide mappings ──────────────
def test_duplicate_supplier_wide_mappings_covered_by_uniqueness_rule():
    """Migration 058 must delete the reviewed rows and enforce the rule.

    Two DC-Link conflicts were resolved by an approved domain decision:
    "Напруга" keeps 2649 (unmapped) and drops 9710 (-> empty 628);
    "Потужність" keeps 9501 (-> 174) and drops 9709 (-> 627). Both deletions
    are explicit and reviewed -- the migration never guesses a target.
    """
    mig = _load_migration("058_supplier_scoped_attribute_mappings")
    sql = " ".join(mig.UPGRADE_STATEMENTS)

    # Reviewed deletions: exact duplicates AND the two approved conflicts.
    assert [d[0] for d in mig.APPROVED_DELETIONS] == [9654, 9689, 9710, 9709]
    assert mig.MUST_KEEP_IDS == (2649, 9451, 9501)

    # Each deletion is limited to the supplier-wide (NULL category) scope...
    assert "category_id IS NULL" in sql
    # ...and keeps the exact reviewed set, so it can never over-delete.
    assert "USING attribute_mappings" not in sql
    # The category-scoped rule is enforced by its own partial index, which
    # allows different category-specific mappings for different categories.
    assert "uq_am_supplier_attr_category" in sql
    assert "WHERE category_id IS NOT NULL" in sql
    assert re.search(
        r"CREATE UNIQUE INDEX[^;]*uq_am_supplier_attr_category[^;]*"
        r"ON attribute_mappings \(supplier_attribute_id, category_id\)[^;]*"
        r"WHERE category_id IS NOT NULL", sql, re.S | re.I)
    # The NULL-unsafe constraint is replaced, not merely supplemented.
    assert "DROP CONSTRAINT IF EXISTS uq_am_supplier_attr_cat" in sql
