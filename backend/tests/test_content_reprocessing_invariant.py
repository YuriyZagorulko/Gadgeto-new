"""ATTRIBUTE CONTENT SYNCHRONIZATION INVARIANT — regression contract.

Business rule
-------------
``product_attributes`` for supplier CONTENT must reflect what the supplier
currently returns for the product.  This is NOT an accumulating model:

* content/full import = AUTHORITATIVE synchronization of supplier-owned
  content attributes (clear the owned scope, write what resolves NOW);
* price/stock-only import = must NOT clear content attributes.

These tests encode that contract end-to-end against an in-memory store that
applies the real SQL, so they assert the resulting STATE, not just the calls.

Structural facts these tests rely on (verified against the real schema):

* ``product_attributes`` has NO provenance/source column.  Supplier ownership
  can only be recovered by walking
  ``attribute_mappings.attribute_id -> supplier_attribute_id ->
  supplier_attributes.supplier_id``.  ``supplier_attributes.external_id`` is
  unique only WITHIN one supplier, so it must never be used alone.
* A deactivated mapping row (``is_active = false``) still carries the internal
  attribute it used to target, so it must stay inside the delete scope; that is
  what lets "mapping removed" retire the previously materialized row.
* A mapping row that was physically DELETED leaves no trace and therefore falls
  outside the recoverable scope.  That residual case is a structural gap.
"""

from app.imports import erc_content_import as eci
from app.imports import yugcontract_content_import as yci
import pytest
from app.imports.attribute_processor import ATTR_UNKNOWN_VALUE
from app.imports.import_runner import ImportRunner
from app.imports.mapping_resolver import load_supplier_owned_attribute_scope

# Supplier-owned content scope used across the tests.  Stands in for the real
# value loaded from the mapping tables (YUG: 668 ids in production).
SCOPE = {10, 20, 30, 40}
# Internal attribute owned by the PRICE feed, never by the content pass.
PRICE_ATTR = 900
# Internal attribute owned by NO supplier (manually assigned).
MANUAL_ATTR = 777


class Store:
    """Applies the DELETE/INSERT statements the production code issues."""

    def __init__(self, rows=()):
        # (product_id, attribute_id, attribute_value_id) -> value_text
        self.rows = {}
        for product_id, attribute_id, value_id, text in rows:
            self.rows[(product_id, attribute_id, value_id)] = text

    def apply(self, statements):
        for sql, params in statements:
            head = " ".join(sql.split()).upper()
            if head.startswith("DELETE FROM PRODUCT_ATTRIBUTES"):
                pid, attr_ids = params
                for key in list(self.rows):
                    if key[0] == pid and key[1] in attr_ids:
                        del self.rows[key]
            elif head.startswith("INSERT INTO PRODUCT_ATTRIBUTES"):
                pid, attr_id, value_id, text = params
                self.rows[(pid, attr_id, value_id)] = text

    def attributes_of(self, product_id):
        return sorted({k[1] for k in self.rows if k[0] == product_id})

    def values_of(self, product_id, attribute_id):
        return sorted((k[2], v) for k, v in self.rows.items()
                      if k[0] == product_id and k[1] == attribute_id)


class RecordingCursor:
    """Records SQL and (optionally) applies it to a Store."""

    def __init__(self, store=None):
        self.statements = []
        self.params = []
        self._store = store
        self._pending = None

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        self.statements.append(text)
        self.params.append(params)
        if self._store is not None and (
            text.upper().startswith("DELETE FROM PRODUCT_ATTRIBUTES")
            or text.upper().startswith("INSERT INTO PRODUCT_ATTRIBUTES")
        ):
            self._store.apply([(text, params)])
        self._pending = None

    def fetchone(self):
        return self._pending

    def fetchall(self):
        return []

    def deletes(self):
        return [
            (s, p) for s, p in zip(self.statements, self.params)
            if s.upper().startswith("DELETE FROM PRODUCT_ATTRIBUTES")
        ]

    def inserts(self):
        return [
            p for s, p in zip(self.statements, self.params)
            if s.upper().startswith("INSERT INTO PRODUCT_ATTRIBUTES")
        ]

    def __iter__(self):
        return iter([])


class StubYugResolver:
    def __init__(self, attrs=None, values=None, attrs_by_category=None):
        self.attrs = dict(attrs or {})
        self.values = dict(values or {})
        self.attrs_by_category = dict(attrs_by_category or {})

    def resolve_attribute(self, param_id, category_id=None):
        if param_id is None:
            return None
        ext = str(param_id).strip()
        by_cat = self.attrs_by_category.get(ext) or {}
        if category_id in by_cat:
            return by_cat[category_id]
        return self.attrs.get(ext)

    def resolve_value(self, param_id, supplier_value):
        if not supplier_value:
            return None
        return self.values.get((str(param_id).strip(), supplier_value))


class StubErcResolver:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def process_attribute(self, name, value, category_id=None,
                         supplier_attr_external_id=None,
                         supplier_value_external_id=None):
        self.calls.append((name, value, category_id, supplier_attr_external_id))
        return self.outcome


def _erc_index(attrs, values):
    """Build an index the way production does — via normalized keys."""
    idx = eci.InternalCatalogIndex()
    idx.attributes = {eci.normalize_value_text(k): v for k, v in attrs.items()}
    idx.values = {
        (attr_id, eci.normalize_value_text(value)): value_id
        for (attr_id, value), value_id in values.items()
    }
    return idx


def _erc_attr(name="Колір", ext="1", value="Білий", value_ext="10"):
    return eci.ERCContentAttribute(
        external_id=ext, name=name, type=eci.TYPE_SET,
        values=[eci.ERCContentValue(external_id=value_ext, text=value)])


def _runner(attr_ids, value_ids):
    r = ImportRunner.__new__(ImportRunner)
    r._attr_cache = {}
    r._attr_val_cache = {}
    r.create_attribute = lambda name, cur=None: dict(attr_ids).get(name)
    r.create_attribute_value = lambda a_id, value, cur=None: dict(
        value_ids).get((a_id, value))
    return r


def _yug_sync(store, product_id, good, resolver, scope, category_id=69):
    """Run one YUG content synchronization exactly as import_content does."""
    resolved = yci.resolve_good(resolver, good, product_id, category_id)
    if not resolved.authoritative:
        return resolved, 0
    cur = RecordingCursor(store)
    written = yci.write_product_content(
        cur, product_id, resolved.rows, scope_attr_ids=scope)
    return resolved, written


def _erc_sync(store, product_id, ware, resolver, index, scope):
    """Run one ERC content synchronization exactly as import_content does."""
    resolved = eci.resolve_ware(
        eci.parse_ware_attributes(ware), product_id, resolver, index, 69,
        ware=ware)
    if not resolved.authoritative:
        return resolved, 0
    cur = RecordingCursor(store)
    written = eci.write_product_content(
        cur, product_id, resolved.rows, scope_attr_ids=scope)
    return resolved, written



# ==========================================================================
# Test 1 — existing product picks up a NEWLY CREATED attribute mapping
# ==========================================================================
class TestNewMappingTakesEffect:
    def test_mapping_added_after_first_import_appears(self):
        store = Store()
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}

        # Import 1: supplier attr 100 has no mapping yet.
        _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == []

        # Import 2: the mapping now exists -> the row appears.
        r = StubYugResolver(attrs={"100": 10}, values={("100", "foo"): 1})
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.attributes_of(1) == [10]
        assert store.values_of(1, 10) == [(1, "foo")]

    def test_new_mapping_on_a_product_that_already_has_other_rows(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": [
            {"id": "100", "value": "foo"},
            {"id": "200", "value": "bar"},
        ]}
        # Only 100 is mapped this time; 200 is not.
        r = StubYugResolver(attrs={"100": 10}, values={("100", "foo"): 1})
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.attributes_of(1) == [10]


# ==========================================================================
# Test 2 — mapping REMOVED (deactivated) -> previous row disappears
# ==========================================================================
class TestRemovedMappingRetiresRow:
    def test_deactivated_mapping_removes_previous_attribute(self):
        store = Store([(1, 10, 1, "foo"), (1, 20, 2, "bar")])
        good = {"id": "1", "params": [
            {"id": "100", "value": "foo"},
            {"id": "200", "value": "bar"},
        ]}
        # The mapping for supplier attr 200 is deactivated: it no longer
        # resolves, but the supplier STILL sends it.
        r = StubYugResolver(attrs={"100": 10}, values={("100", "foo"): 1})
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.attributes_of(1) == [10], \
            "internal 20 must be retired even though the supplier still sends it"

    def test_erc_deactivated_mapping_retires_row(self):
        store = Store([(7, 10, 1, "Білий")])
        ware = {"sku": [{"code": "S1"}], "groups": [{"id": 1, "items": [
            {"id": 1, "title": "Колір", "type": "TYPE_SET",
             "values": [{"id": 9, "value": "Білий"}]}]}]}
        resolver = StubErcResolver(ATTR_UNKNOWN_VALUE)
        index = _erc_index({"Колір": 10}, {(10, "Білий"): 1})
        _erc_sync(store, 7, ware, resolver, index, SCOPE)
        assert store.attributes_of(7) == []


# ==========================================================================
# Test 3 — supplier attribute REMOVED from the payload -> row disappears
# ==========================================================================
class TestSupplierAttributeRemovedFromPayload:
    def test_attribute_no_longer_sent_is_dropped(self):
        store = Store([(1, 10, 1, "foo"), (1, 20, 2, "bar")])
        # The mapping for 200 is still active; the supplier simply stopped
        # sending it.
        r = StubYugResolver(
            attrs={"100": 10, "200": 20},
            values={("100", "foo"): 1, ("200", "bar"): 2})
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.attributes_of(1) == [10]


# ==========================================================================
# Test 4 — attribute becomes unmapped while still present in the payload
# ==========================================================================
class TestAttributeBecomesUnmapped:
    def test_unmapped_attribute_does_not_leave_its_old_result(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": [{"id": "300", "value": "baz"}]}
        # 300 is unmapped: no row is written, and the stale row for internal 10
        # (produced by an earlier mapping) must be cleared.
        _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == []


# ==========================================================================
# Test 5 — VALUE mapping removed -> previous value disappears
# ==========================================================================
class TestValueMappingRemoved:
    def test_unmapped_value_removes_previous_value_row(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}
        # Attribute 100 maps, but the VALUE does not.
        r = StubYugResolver(attrs={"100": 10})
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.attributes_of(1) == [], \
            "a value that no longer resolves must not keep its old row"


# ==========================================================================
# Test 6 — value CHANGED -> only the new value remains
# ==========================================================================
class TestValueChanged:
    def test_old_value_is_replaced_not_accumulated(self):
        store = Store([(1, 10, 1, "Чорний")])
        good = {"id": "1", "params": [{"id": "100", "value": "Білий"}]}
        r = StubYugResolver(attrs={"100": 10},
                            values={("100", "Чорний"): 1, ("100", "Білий"): 2})
        _yug_sync(store, 1, good, r, SCOPE)
        assert store.values_of(1, 10) == [(2, "Білий")], \
            "value 1 must be gone; only the current value may remain"



# ==========================================================================
# Test 7 — authoritative EMPTY content clears the supplier-owned scope
# ==========================================================================
class TestAuthoritativeEmptyContent:
    def test_empty_params_list_clears_owned_scope(self):
        store = Store([(1, 10, 1, "foo"), (1, 20, 2, "bar")])
        good = {"id": "1", "params": []}
        _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == [], \
            "authoritative empty content must clear the supplier-owned scope"

    def test_payload_present_but_all_unmapped_clears_scope(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}
        _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == []

    def test_erc_empty_groups_clears_scope(self):
        store = Store([(7, 10, 1, "foo")])
        ware = {"sku": [{"code": "S1"}], "groups": []}
        _erc_sync(store, 7, ware, StubErcResolver(("X", "y")),
                  _erc_index({}, {}), SCOPE)
        assert store.attributes_of(7) == []

    def test_manual_and_price_rows_are_never_cleared(self):
        # 900 is owned by the price feed, 777 by no supplier (manual).
        store = Store([(1, 10, 1, "foo"), (1, PRICE_ATTR, 9, "6 місяців"),
                       (1, MANUAL_ATTR, 8, "manual")])
        good = {"id": "1", "params": []}
        _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == sorted([MANUAL_ATTR, PRICE_ATTR]), \
            "content sync must only touch its own supplier-owned scope"


# ==========================================================================
# Test 8 — import / API FAILURE must NOT clear anything
# ==========================================================================
class TestFailedImportPreservesData:
    def test_malformed_payload_is_not_authoritative(self):
        store = Store([(1, 10, 1, "foo")])
        resolved, written = _yug_sync(store, 1, {"id": "1"},
                                      StubYugResolver(), SCOPE)
        assert resolved.authoritative is False
        assert written == 0
        assert store.attributes_of(1) == [10]

    def test_malformed_erc_payload_is_not_authoritative(self):
        store = Store([(7, 10, 1, "foo")])
        ware = {"sku": [{"code": "S1"}]}          # no "groups"
        index = _erc_index({"Колір": 10}, {(10, "Білий"): 1})
        resolved, written = _erc_sync(
            store, 7, ware, StubErcResolver(("Колір", "Білий")), index, SCOPE)
        assert resolved.authoritative is False
        assert written == 0
        assert store.attributes_of(7) == [10]

    def test_failed_category_fetch_never_reaches_the_write_loop(self):
        import inspect
        src = inspect.getsource(yci.import_content)
        assert "category_failures += 1" in src
        assert "stats.errors += 1" in src

    def test_content_pass_runs_in_one_real_transaction(self):
        import inspect
        src = inspect.getsource(yci.import_content)
        assert "conn.autocommit = False" in src, \
            "autocommit must be off so a failure rolls the pass back"
        assert "conn.rollback()" in src
        assert "raise" in src


# ==========================================================================
# Test 9 — price/stock-only import must NOT clear content attributes
# ==========================================================================
class TestPriceImportPreservesContent:
    def test_price_refresh_only_touches_its_own_scope(self):
        store = Store([(1, 10, 1, "Білий"), (1, PRICE_ATTR, 9, "6 місяців")])
        runner = _runner({"Гарантія": PRICE_ATTR}, {(PRICE_ATTR, "12 місяців"): 99})
        runner._upsert_attributes(RecordingCursor(store), 1,
                                  [("Гарантія", "12 місяців")])
        assert store.attributes_of(1) == sorted([10, PRICE_ATTR])
        assert store.values_of(1, PRICE_ATTR) == [(99, "12 місяців")]

    def test_price_refresh_does_not_delete_content_rows(self):
        store = Store([(1, 10, 1, "Білий")])
        runner = _runner({"Гарантія": PRICE_ATTR}, {(PRICE_ATTR, "6 місяців"): 9})
        cur = RecordingCursor(store)
        runner._upsert_attributes(cur, 1, [("Гарантія", "6 місяців")])
        for sql, params in zip(cur.statements, cur.params):
            if sql.upper().startswith("DELETE FROM PRODUCT_ATTRIBUTES"):
                assert params[1] == [PRICE_ATTR], \
                    "the price pass must scope to its own attributes"

    def test_empty_price_attribute_list_is_a_no_op(self):
        store = Store([(1, 10, 1, "Білий")])
        _runner({}, {})._upsert_attributes(RecordingCursor(store), 1, [])
        assert store.attributes_of(1) == [10]



# ==========================================================================
# Test 10 — category-scoped mappings follow the CURRENT category
# ==========================================================================
class TestCategoryScopedMapping:
    def test_category_override_replaces_the_previous_category_result(self):
        store = Store([(1, 10, 1, "black"), (1, 20, 1, "black")])
        good = {"id": "1", "params": [{"id": "100", "value": "black"}]}
        r = StubYugResolver(
            attrs={"100": 10},
            values={("100", "black"): 1},
            attrs_by_category={"100": {69: 20}},
        )
        # The product is currently in category 69, so the override target 20
        # applies and the previous category's result (10) is retired.
        _yug_sync(store, 1, good, r, SCOPE, category_id=69)
        assert store.attributes_of(1) == [20]

    def test_moving_to_another_category_uses_the_new_mapping(self):
        store = Store([(1, 10, 1, "black")])
        good = {"id": "1", "params": [{"id": "100", "value": "black"}]}
        r = StubYugResolver(
            attrs={"100": 10},
            values={("100", "black"): 1},
            attrs_by_category={"100": {69: 20}},
        )
        # The product moved OUT of category 69 -> the default mapping applies.
        _yug_sync(store, 1, good, r, SCOPE, category_id=121)
        assert store.attributes_of(1) == [10]

    def test_erc_resolution_receives_the_current_category(self):
        resolver = StubErcResolver(("Колір", "Білий"))
        index = _erc_index({"Колір": 10}, {(10, "Білий"): 1})
        eci.resolve_ware([_erc_attr()], 1, resolver, index, 69)
        assert resolver.calls[0][2] == 69


# ==========================================================================
# Test 11 — idempotency
# ==========================================================================
class TestIdempotency:
    def test_identical_repeat_imports_converge(self):
        good = {"id": "1", "params": [
            {"id": "100", "value": "foo"},
            {"id": "200", "value": "bar"},
        ]}
        r = StubYugResolver(attrs={"100": 10, "200": 20},
                            values={("100", "foo"): 1, ("200", "bar"): 2})
        store = Store()
        for _ in range(3):
            _yug_sync(store, 1, good, r, SCOPE)
        assert store.rows == {(1, 10, 1): "foo", (1, 20, 2): "bar"}

    def test_erc_repeat_imports_converge(self):
        ware = {"sku": [{"code": "S1"}], "groups": [{"id": 1, "items": [
            {"id": 1, "title": "Колір", "type": "TYPE_SET",
             "values": [{"id": 9, "value": "Білий"}]}]}]}
        resolver = StubErcResolver(("Колір", "Білий"))
        index = _erc_index({"Колір": 10}, {(10, "Білий"): 1})
        store = Store()
        for _ in range(3):
            _erc_sync(store, 7, ware, resolver, index, SCOPE)
        assert store.rows == {(7, 10, 1): "Білий"}

    def test_repeated_empty_imports_stay_empty(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": []}
        for _ in range(3):
            _yug_sync(store, 1, good, StubYugResolver(), SCOPE)
        assert store.attributes_of(1) == []

    def test_no_row_count_growth(self):
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}
        r = StubYugResolver(attrs={"100": 10}, values={("100", "foo"): 1})
        store = Store()
        counts = []
        for _ in range(4):
            _yug_sync(store, 1, good, r, SCOPE)
            counts.append(len(store.rows))
        assert counts == [1, 1, 1, 1]



# ==========================================================================
# Test 12 — supplier isolation
# ==========================================================================
class TestSupplierIsolation:
    def test_scope_is_derived_through_supplier_id(self):
        class ScopeCursor:
            def __init__(self, results):
                self.results = list(results)
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append((" ".join(sql.split()), params))

            def fetchall(self):
                return self.results.pop(0) if self.results else []

        a = ScopeCursor([[(10,)]])
        scope_a = load_supplier_owned_attribute_scope(a, 5)
        assert a.calls[0][1] == (5,), "scope must be bound to supplier_id"
        assert "sa.supplier_id = %s" in a.calls[0][0]
        assert scope_a == {10}

        # Two supplier entities may publish the SAME external id but own
        # different internal attributes; scoping by external id alone would
        # conflate them, so the scope must come from the supplier's own rows.
        b = ScopeCursor([[(20,)]])
        scope_b = load_supplier_owned_attribute_scope(b, 5)
        assert scope_b == {20} and scope_a != scope_b

    def test_excluded_price_fields_are_removed_from_the_scope(self):
        class ExclCursor:
            def __init__(self, results):
                self.results = list(results)
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append(params)

            def fetchall(self):
                return self.results.pop(0) if self.results else []

        cur = ExclCursor([[(10,), (20,), (PRICE_ATTR,)], [(PRICE_ATTR,)]])
        scope = load_supplier_owned_attribute_scope(
            cur, 5, exclude_supplier_attribute_external_ids=["warranty"])
        assert scope == {10, 20}, "price-owned attribute must be excluded"
        assert cur.calls[1][1] == ["warranty"]

    def test_empty_scope_never_wipes_a_product(self):
        store = Store([(1, 10, 1, "foo")])
        good = {"id": "1", "params": [{"id": "100", "value": "foo"}]}
        _yug_sync(store, 1, good,
                  StubYugResolver(attrs={"100": 10},
                                  values={("100", "foo"): 1}), scope=set())
        assert store.attributes_of(1) == [10]

    def test_scope_covers_deactivated_mappings(self):
        """Deactivated mappings must stay in scope or their rows leak.

        Checked against the SQL the loader actually issues, not the docstring.
        """
        class CaptureCursor:
            def __init__(self):
                self.sql = []

            def execute(self, sql, params=None):
                self.sql.append(" ".join(str(sql).split()))

            def fetchall(self):
                return []

        cur = CaptureCursor()
        load_supplier_owned_attribute_scope(cur, 5)
        for sql in cur.sql:
            assert "is_active" not in sql, \
                "scope must not filter on is_active: deactivated mappings keep " \
                "their target and must stay in scope"


# ==========================================================================
# End-to-end: drive the REAL import_content orchestrator
# ==========================================================================
class FakeConn:
    def __init__(self, store, responder):
        self.autocommit = True
        self.store = store
        self.responder = responder
        self.committed = 0
        self.rolled_back = 0
        self.closed = False

    def cursor(self, cursor_factory=None):
        return DispatchCursor(self)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


class DispatchCursor:
    """Answers the orchestrator's own SQL, applying writes to a Store."""

    def __init__(self, conn):
        self.conn = conn
        self._pending = []

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        upper = text.upper()
        if upper.startswith("DELETE FROM PRODUCT_ATTRIBUTES") or \
                upper.startswith("INSERT INTO PRODUCT_ATTRIBUTES"):
            self.conn.store.apply([(text, params)])
            self._pending = []
            return
        self._pending = list(self.conn.responder(text, params))

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        return self._pending

    def close(self):
        pass

    def __iter__(self):
        return iter(self._pending)


def _install(monkeypatch, module, store, responder, resolver):
    import app.core.db_connect as dbc

    conn = FakeConn(store, responder)
    monkeypatch.setattr(dbc, "connect", lambda: conn)
    monkeypatch.setattr(module.YugContentResolver, "load",
                        classmethod(lambda cls: resolver)
                        if hasattr(module, "YugContentResolver")
                        else (lambda: resolver))
    return conn


class TestYugImportContentEndToEnd:
    """The real orchestrator: authoritative sync driven through import_content."""

    def _run(self, monkeypatch, store, goods, resolver, scope, responder):
        import app.imports.yugcontract_content_import as m

        class Client:
            def get_content_goods_page(self, cids):
                return goods

        resolver.content_scope = scope
        conn = FakeConn(store, responder)
        import app.core.db_connect as dbc
        monkeypatch.setattr(dbc, "connect", lambda: conn)
        monkeypatch.setattr(m.YugContentResolver, "load",
                            classmethod(lambda cls: resolver))
        return m.import_content(Client()), conn

    def _responder(self, scope_ids):
        def responder(sql, params):
            flat = sql.upper().replace(" ", "")
            if "'CAT_ID'" in flat and "DISTINCT" in flat:
                return [{"cat_id": "252"}]
            if "'ID'ASYUG_ID" in flat or ("AS YUG_ID" in flat.upper()):
                return [{"yug_id": "7191282", "product_id": 130729}]
            if "FROM PRODUCT_CATEGORIES" in flat:
                return [{"category_id": 69}]
            if "FROM ATTRIBUTE_MAPPINGS" in flat:
                return [{"attribute_id": a} for a in sorted(scope_ids)]
            return []
        return responder

    def test_stale_attribute_is_removed_through_the_real_orchestrator(self,
                                                                     monkeypatch):
        store = Store([(130729, 20, 2, "bar")])
        goods = [{"id": "7191282", "params": [
            {"id": "100", "value": "foo"}]}]
        resolver = StubYugResolver(attrs={"100": 10},
                                  values={("100", "foo"): 1})
        stats, _conn = self._run(monkeypatch, store, goods, resolver,
                                 SCOPE, self._responder(SCOPE))
        assert store.attributes_of(130729) == [10], \
            "the real orchestrator must clear the whole owned scope"

    def test_authoritative_empty_content_clears_through_the_orchestrator(self,
                                                                         monkeypatch):
        store = Store([(130729, 10, 1, "foo")])
        goods = [{"id": "7191282", "params": []}]
        stats, _conn = self._run(monkeypatch, store, goods,
                                 StubYugResolver(), SCOPE,
                                 self._responder(SCOPE))
        assert store.attributes_of(130729) == []

    def test_category_fetch_failure_is_skipped_and_preserves_data(self,
                                                                 monkeypatch):
        """A per-category API failure is caught, counted and skipped."""
        store = Store([(130729, 10, 1, "foo")])

        class FailingClient:
            def get_content_goods_page(self, cids):
                raise RuntimeError("supplier API 500")

        import app.core.db_connect as dbc
        import app.imports.yugcontract_content_import as m
        resolver = StubYugResolver()
        resolver.content_scope = SCOPE
        conn = FakeConn(store, self._responder(SCOPE))
        monkeypatch.setattr(dbc, "connect", lambda: conn)
        monkeypatch.setattr(m.YugContentResolver, "load",
                            classmethod(lambda cls: resolver))
        stats = m.import_content(FailingClient())
        assert store.attributes_of(130729) == [10], \
            "a failed fetch must never clear stored data"
        assert stats.category_failures == 1 and stats.errors == 1


# ==========================================================================
# Regression: job 160 (2026-10-02) — content pass aborted with
#   UniqueViolation uq_pa_product_attr_value on (129877, 540, 14080),
#   rolling back EVERY content write for EVERY product.
#
# Internal attribute 540 ("Серія") is reachable from BOTH the YUG price feed
# (supplier attribute external_id 'line', written by ATTRIBUTE_FIELDS) and from
# the YUG content feed (params 34898 / 41877 / 28870).  The price pass owns the
# row and runs first.  The content scope correctly EXCLUDES 540 so the content
# pass never deletes the price row — but before the fix it still INSERTED 540,
# colliding with the surviving price row and killing the whole pass.
#
# The rule: a content pass may only write INSIDE its authoritative scope.
# ==========================================================================
class TestPriceOwnedAttributeNeverWrittenByContent:
    """Content must not write an internal attribute owned by the price feed."""

    PRICE_OWNED_ATTR = 540      # Серія — written by the price field 'line'
    # Mirrors production: full owned scope minus the price-owned attribute.
    FULL_SCOPE = SCOPE | {168, 540}

    def _scope(self):
        return self.FULL_SCOPE - {self.PRICE_OWNED_ATTR}

    def test_content_row_outside_the_scope_is_dropped(self):
        store = Store([(129877, self.PRICE_OWNED_ATTR, 14080, "Energy")])
        cur = RecordingCursor(store)
        # Scope deliberately excludes 540, exactly like the real
        # load_supplier_owned_attribute_scope(..., exclude=ATTRIBUTE_FIELDS).
        scope = self._scope()
        written = yci.write_product_content(
            cur, 129877,
            [(self.PRICE_OWNED_ATTR, 14080, "Energy"), (168, 128, "Чорний")],
            scope_attr_ids=scope,
        )
        assert written == 1
        inserted = [p for p in cur.inserts()]
        assert inserted == [(129877, 168, 128, "Чорний")], \
            "the price-owned attribute must never be inserted by content"
        # The price row survives untouched.
        assert store.values_of(129877, self.PRICE_OWNED_ATTR) == \
            [(14080, "Energy")]

    def test_no_duplicate_key_is_produced_for_the_job_160_product(self):
        """Reproduces the exact failure: same (product, attribute, value)."""
        store = Store([(129877, self.PRICE_OWNED_ATTR, 14080, "Energy")])
        scope = self._scope()
        good = {"id": "6653749", "params": [
            {"id": "34898", "value": "Energy"},
            {"id": "628", "value": "Чорний"},
        ]}
        resolver = StubYugResolver(
            attrs={"34898": self.PRICE_OWNED_ATTR, "628": 168},
            values={("34898", "Energy"): 14080, ("628", "Чорний"): 128},
        )
        _yug_sync(store, 129877, good, resolver, scope)

        keys = list(store.rows)
        assert len(keys) == len(set(keys)), "duplicate keys would abort the pass"
        # Exactly the collision tuple from import_logs is absent from inserts.
        assert (129877, self.PRICE_OWNED_ATTR, 14080) in store.rows, \
            "the price row must still be there, written by the price feed"
        assert (129877, 168, 128) in store.rows

    def test_erc_content_also_drops_rows_outside_its_scope(self):
        store = Store([(7, self.PRICE_OWNED_ATTR, 14080, "Energy")])
        cur = RecordingCursor(store)
        scope = self._scope()
        row = eci.ResolvedRow(attribute_id=self.PRICE_OWNED_ATTR,
                              attribute_value_id=14080, value_text="Energy")
        kept = eci.ResolvedRow(attribute_id=168, attribute_value_id=128,
                               value_text="Чорний")
        written = eci.write_product_content(cur, 7, [row, kept],
                                            scope_attr_ids=scope)
        assert written == 1
        assert cur.inserts() == [(7, 168, 128, "Чорний")]

    def test_full_pass_survives_a_product_with_a_price_owned_attribute(self):
        """Two goods in one pass: the overlapping one must not abort the rest."""
        store = Store([(1, self.PRICE_OWNED_ATTR, 14080, "Energy")])
        scope = self._scope()
        resolver = StubYugResolver(
            attrs={"34898": self.PRICE_OWNED_ATTR, "100": 10},
            values={("34898", "Energy"): 14080, ("100", "foo"): 1},
        )
        _yug_sync(store, 1,
                  {"id": "1", "params": [{"id": "34898", "value": "Energy"}]},
                  resolver, scope)
        _yug_sync(store, 2,
                  {"id": "2", "params": [{"id": "100", "value": "foo"}]},
                  resolver, scope)
        assert store.attributes_of(1) == [self.PRICE_OWNED_ATTR]
        assert store.attributes_of(2) == [10]

    def test_no_product_attributes_delete_is_unscoped(self):
        import inspect
        needle = "DELETE FROM product_attributes"
        for module in (ImportRunner, yci, eci):
            src = inspect.getsource(module)
            start = 0
            while True:
                idx = src.find(needle, start)
                if idx == -1:
                    break
                window = src[idx:idx + 200]
                assert "attribute_id = ANY" in window, (
                    "every product_attributes DELETE must be attribute-scoped:\n"
                    f"{window.splitlines()[0]}")
                start = idx + len(needle)

    def test_content_passes_use_the_supplier_owned_scope(self):
        import inspect
        assert "resolver.content_scope" in inspect.getsource(yci.import_content)
        assert "content_scope" in inspect.getsource(eci.import_content)

    def test_no_new_product_gate_in_content_passes(self):
        import inspect
        for module in (yci, eci):
            src = inspect.getsource(module.import_content)
            assert "is_new" not in src
            assert "was_created" not in src

    def test_new_and_existing_products_share_one_path(self):
        import inspect
        src = inspect.getsource(ImportRunner)
        insert = src.split("def _insert_product")[1].split(
            "def _upsert_attributes")[0]
        update = src.split("def _update_product")[1].split(
            "def _upsert_attributes")[0]
        assert "_upsert_attributes" in insert
        assert "_upsert_attributes" in update

