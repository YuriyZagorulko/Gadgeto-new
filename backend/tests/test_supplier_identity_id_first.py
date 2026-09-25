"""Tier-1 architectural rule: supplier entity identity is (supplier_id, external_id).

These tests pin the identity priority for EVERY supplier entity type, not for
one integration:

    1. (supplier_id, external_id)  -- primary, whenever the API exposes an ID
    2. (supplier_id, name)         -- fallback ONLY for rows with no external ID

The in-memory fake database below actually ENFORCES both uniqueness rules from
migration 056, so a regression that reintroduces a name-based merge fails here
instead of silently corrupting the supplier dictionary:

    * UNIQUE (supplier_id, external_id)                     -- identity
    * UNIQUE (supplier_id, supplier_name) WHERE external_id IS NULL

No PostgreSQL and no network: the cursor double implements the relevant subset
of the dictionary tables.
"""
import importlib.util
import inspect
from pathlib import Path

import pytest

from app.imports.mapping_resolver import MappingResolver
from app.imports.attribute_processor import ATTR_UNKNOWN_NAME, ATTR_UNKNOWN_VALUE

_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load_migration(name: str):
    spec = importlib.util.spec_from_file_location(
        name, _MIGRATIONS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeDictDB:
    """Minimal supplier_categories store honouring both unique rules."""

    def __init__(self, suppliers: dict):
        self.suppliers = suppliers
        self.rows: list = []
        self._next_id = 1

    def _check(self, supplier_id, external_id, name, exclude_id=None):
        for row in self.rows:
            if row["id"] == exclude_id:
                continue
            if (row["supplier_id"] == supplier_id
                    and external_id is not None
                    and row["external_id"] == external_id):
                raise AssertionError("uq_..._scope_external_id violated")
            if (row["supplier_id"] == supplier_id
                    and external_id is None and row["external_id"] is None
                    and row["name"] == name):
                raise AssertionError("uq_..._scope_name violated")

    def insert(self, supplier_id, external_id, name):
        self._check(supplier_id, external_id, name)
        row = {"id": self._next_id, "supplier_id": supplier_id,
               "external_id": external_id, "name": name}
        self._next_id += 1
        self.rows.append(row)
        return row["id"]

    def update_name(self, row_id, name):
        for row in self.rows:
            if row["id"] == row_id:
                row["name"] = name
                return

    def set_external_id(self, row_id, external_id):
        """Backfill an external ID onto an existing ID-less row."""
        for row in self.rows:
            if row["id"] == row_id:
                self._check(row["supplier_id"], external_id, row["name"],
                            exclude_id=row_id)
                row["external_id"] = external_id
                return


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self._pending: list = []

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        upper = text.upper()

        if upper.startswith("SELECT ID FROM SUPPLIERS"):
            code = params[0]
            self._pending = ([{"id": self.db.suppliers[code]}]
                             if code in self.db.suppliers else [])
            return

        if upper.startswith("SELECT") and "SUPPLIER_CATEGORIES" in upper:
            if "SUPPLIER_NAME=%S" in upper:
                # Faithful SQL emulation: the fake honours exactly the
                # predicates that appear in the query text.  It never adds its
                # own restriction — if the production query drops
                # "AND external_id IS NULL" the fake returns the ID-bearing row
                # and the merge-regression tests fail, as they must.
                rows = [r for r in self.db.rows
                        if r["supplier_id"] == params[0]
                        and r["name"] == params[1]]
                if "EXTERNAL_ID IS NULL" in upper:
                    rows = [r for r in rows if r["external_id"] is None]
                self._pending = [{"id": r["id"],
                                  "external_id": r["external_id"]} for r in rows]
            else:
                eid = str(params[1])
                self._pending = [{"id": r["id"], "supplier_name": r["name"]}
                                 for r in self.db.rows
                                 if r["supplier_id"] == params[0]
                                 and r["external_id"] == eid]
            return

        if upper.startswith("INSERT INTO SUPPLIER_CATEGORIES"):
            cols = [c.strip() for c in
                    text.split("(")[1].split(")")[0].split(",")]
            values_txt = text.split("VALUES", 1)[1]
            values_txt = values_txt.split("RETURNING", 1)[0]
            tokens = [t.strip() for t in values_txt.strip().strip("()").split(",")]
            # Only %s tokens consume a parameter; literals (NULL) do not.
            parsed, idx = {}, 0
            for col, token in zip(cols, tokens):
                if token == "%s":
                    parsed[col] = params[idx]
                    idx += 1
                else:
                    parsed[col] = None
            new_id = self.db.insert(
                parsed["supplier_id"],
                parsed["external_id"],
                parsed["supplier_name"],
            )
            self._pending = [{"id": new_id}]
            return

        if upper.startswith("UPDATE SUPPLIER_CATEGORIES"):
            # Generic SET parser: handles both the rename update
            # (SET supplier_name=%s ...) and the ID backfill
            # (SET external_id=%s ...), with or without extra SET columns.
            set_txt = text.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
            where_txt = text.split(" WHERE ", 1)[1]
            assignments = [a.strip() for a in set_txt.split(",")]
            where_params = int(where_txt.count("%s"))
            row_id = params[len(params) - where_params]
            pidx = 0
            for assignment in assignments:
                if "=" not in assignment:
                    continue
                col = assignment.split("=")[0].strip()
                if "%s" not in assignment:
                    continue
                value = params[pidx]
                pidx += 1
                if col == "supplier_name":
                    self.db.update_name(row_id, value)
                elif col == "external_id":
                    self.db.set_external_id(row_id, value)
            self._pending = []
            return

        self._pending = []

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def close(self):
        pass


class FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self, cursor_factory=None):
        return self._cursor

    def commit(self):
        pass

    def close(self):
        pass


@pytest.fixture
def dict_db(monkeypatch):
    """Install the in-memory dictionary store into SupplierDictSync."""
    import app.imports.supplier_dict_sync as module
    db = FakeDictDB({"itlink": 1, "dclink": 2, "brain": 3, "erc": 4})
    cursor = FakeCursor(db)
    monkeypatch.setattr(module, "psycopg2", type("P", (), {
        "connect": staticmethod(lambda dsn: FakeConn(cursor)),
        "extras": type("E", (), {"RealDictCursor": object}),
    }))
    return db


def _sync(code, external_id, name, **kwargs):
    from app.imports.supplier_dict_sync import SupplierDictSync
    return SupplierDictSync(code).sync_category(external_id, name, **kwargs)


# ============ 1. same name + different external IDs ========================


def test_same_name_with_different_external_ids_stays_two_entities(dict_db):
    """ID=100 and ID=200 both named «Кабелі» must be two dictionary rows."""
    id_100 = _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    id_200 = _sync("erc", "200", "Кабелі", allow_name_backfill=False)

    assert id_100 != id_200
    assert len(dict_db.rows) == 2
    assert {r["external_id"] for r in dict_db.rows} == {"100", "200"}
    # Identity is the external ID, not the shared name.
    assert all(r["name"] == "Кабелі" for r in dict_db.rows)


def test_duplicate_names_never_fall_back_to_each_other(dict_db):
    """The second row must not be adopted through the name fallback."""
    _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    _sync("erc", "200", "Кабелі", allow_name_backfill=True)
    assert len(dict_db.rows) == 2


# ============ 2. same external ID + same supplier ==========================


def test_same_external_id_in_one_supplier_is_idempotent(dict_db):
    """Re-syncing the same source row must upsert, never duplicate."""
    first = _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    second = _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    assert first == second
    assert len(dict_db.rows) == 1


def test_external_id_stays_unique_per_supplier(dict_db):
    """The fake enforces uq_supplier_categories_scope_external_id."""
    _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    with pytest.raises(AssertionError, match="scope_external_id"):
        dict_db.insert(4, "100", "Інша назва")


# ============ 3. different suppliers + same external ID ===================


def test_same_external_id_in_two_suppliers_is_isolated(dict_db):
    """external_id is scoped by supplier: 100/ERC != 100/DC-Link."""
    erc_id = _sync("erc", "100", "Кабелі", allow_name_backfill=False)
    dcl_id = _sync("dclink", "100", "Кабелі", allow_name_backfill=False)
    assert erc_id != dcl_id
    assert {r["supplier_id"] for r in dict_db.rows} == {2, 4}


# ============ 4. entity without external ID -> name fallback ==============


def test_name_fallback_still_adopts_an_id_less_row(dict_db):
    """Legacy/admin rows have no external ID: the name fallback still works."""
    legacy = _sync("itlink", None, "Ноутбуки")
    assert legacy is not None
    # A later ID-bearing sync adopts that same ID-less row (backfill).
    adopted = _sync("itlink", "1001", "Ноутбуки")
    assert adopted == legacy
    assert len(dict_db.rows) == 1
    assert dict_db.rows[0]["external_id"] == "1001"


def test_name_fallback_refuses_a_row_owned_by_another_external_id(dict_db):
    """A name match must NEVER hijack a row that already has a different ID."""
    first = _sync("dclink", "500", "Колір", allow_name_backfill=False)
    second = _sync("dclink", "600", "Колір", allow_name_backfill=True)
    assert second != first          # new row, no merge
    assert len(dict_db.rows) == 2


def test_two_id_less_rows_cannot_share_a_name(dict_db):
    """Without external IDs the name IS the identity and stays unique."""
    first = _sync("itlink", None, "Ноутбуки")
    second = _sync("itlink", None, "Ноутбуки")
    assert first == second
    assert len(dict_db.rows) == 1


# ============ 5. ID mapping has priority over name mapping ================


def _resolver(**inject) -> MappingResolver:
    r = object.__new__(MappingResolver)
    r.supplier_code = inject.get("supplier_code", "erc")
    r.attrs = inject.get("attrs", {})
    r.values = inject.get("values", {})
    r.cats = inject.get("cats", {})
    r.attrs_by_ext = inject.get("attrs_by_ext", {})
    r.values_by_ext = inject.get("values_by_ext", {})
    r.cats_by_ext = inject.get("cats_by_ext", {})
    r._ambiguous_attrs = set(inject.get("ambiguous_attrs", ()))
    r._ambiguous_values = set(inject.get("ambiguous_values", ()))
    return r


def test_category_resolution_uses_external_id_not_name():
    """Only the external ID may decide which internal category is used."""
    r = _resolver(cats_by_ext={
        "12345": {"active": True, "internal_name": "Кабель"}})
    assert r.resolve_category(external_id="12345") == "Кабель"
    # An ID that only "sounds" like the mapped one stays unmapped.
    assert r.resolve_category(external_id="999") is None


def test_attribute_resolution_prefers_id_over_name():
    """When both an ID mapping and a name mapping exist, the ID wins."""
    r = _resolver(
        attrs={"Колір": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
        values={("Колір", "Чорний"): {"active": True, "value_name": "Чорний"}},
        attrs_by_ext={"700": {"sa_id": 7, "active": True,
                              "internal_name": "Кольори",
                              "category_id": None}},
    )
    # The ID path picks the attribute mapped by external ID...
    assert r.process_attribute(
        "Колір", "Чорний", supplier_attr_external_id="700") == (
        "Кольори", "Чорний")
    # ...while the name path is only used when the feed provides no ID.
    assert r.process_attribute("Колір", "Чорний") == ("Колір", "Чорний")


def test_ambiguous_name_is_reported_unmapped_not_guessed():
    """Two entities share a name -> a name lookup must not pick one."""
    r = _resolver(
        attrs={"Колір": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
        ambiguous_attrs={"Колір"},
    )
    assert r.process_attribute("Колір", "Чорний") == ATTR_UNKNOWN_NAME


def test_ambiguous_value_is_reported_unmapped_not_guessed():
    r = _resolver(
        attrs={"Колір": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
        values={("Колір", "Чорний"): {"active": True, "value_name": "Чорний"}},
        ambiguous_values={("Колір", "Чорний")},
    )
    assert r.process_attribute("Колір", "Чорний") == ATTR_UNKNOWN_VALUE


def test_same_external_id_in_two_suppliers_does_not_collide():
    """Resolver is supplier-scoped, so identical IDs never cross over."""
    r = _resolver(cats_by_ext={
        "12345": {"active": True, "internal_name": "Кабель"}})
    assert r.resolve_category(external_id="12345") == "Кабель"
    other = _resolver(
        supplier_code="dclink",
        cats_by_ext={"12345": {"active": True, "internal_name": "Друга"}})
    assert other.resolve_category(external_id="12345") == "Друга"


# ============ migration 056 contract ======================================


def test_migration_056_scopes_name_uniqueness_to_id_less_rows():
    mod = _load_migration("056_supplier_identity_id_first")
    sql = mod.UPGRADE_SQL
    for index in ("uq_supplier_categories_scope_name",
                  "uq_supplier_attributes_scope_name",
                  "uq_supplier_attr_values_scope"):
        assert f"DROP INDEX IF EXISTS {index}" in sql
    # Every replacement is partial: WHERE external_id IS NULL
    assert sql.count("WHERE external_id IS NULL") == 3
    # The real identity stays untouched.
    assert "uq_supplier_categories_scope_external_id" not in sql


def test_migration_056_refuses_to_downgrade_onto_duplicates():
    """Downgrade must fail loudly rather than merge real entities."""
    mod = _load_migration("056_supplier_identity_id_first")
    source = inspect.getsource(mod.downgrade)
    # The duplicate probe is factored into module-level checks; both the probe
    # and the refusal must exist.
    assert all("HAVING count(*) > 1" in sql
               for _label, sql in mod._DUPLICATE_CHECKS)
    assert "raise RuntimeError" in source
    assert "_DUPLICATE_CHECKS" in source


def test_migration_056_upgrade_does_not_touch_rows():
    """upgrade() is DDL only — it must not insert/update/delete data."""
    mod = _load_migration("056_supplier_identity_id_first")
    upper = mod.UPGRADE_SQL.upper()
    for forbidden in ("INSERT", "DELETE", "UPDATE", "DROP TABLE", "TRUNCATE"):
        assert forbidden not in upper


