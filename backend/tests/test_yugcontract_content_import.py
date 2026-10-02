"""Regression contract for the YUGCONTRACT attribute data-loss defects.

Two independent defects made YUGCONTRACT products carry almost no mapped
attributes, and both are pinned here so they cannot silently return.

Defect 1 — the content feed was never applied
---------------------------------------------
YUGCONTRACT splits its data in two: ``get-price`` (commercial fields) and
``get-content-goods`` (``goods[].params[]`` — the real technical
characteristics).  ``import_content`` existed, was fully unit-tested, and
resolved parameters correctly, but NOTHING in the runtime pipeline ever called
it.  A YUG product could therefore only ever receive the six fixed price-feed
fields, so a product whose supplier page lists a dozen characteristics ended up
with one or two attributes in the catalog.

Defect 2 — the price feed resolved attributes by NAME only
-----------------------------------------------------------
The price feed has stable per-field ids (``warranty``, ``country``, ``weight``,
``volume``, ``line``, ``type``), but the importer passed only the name.  Once
the content dictionary is synced, several DISTINCT content supplier attributes
reuse those same names (numeric ids 20528/22605/23440/33908 for "Вага, кг",
46817 for "Країна-виробник", 28870/34898/41877 for "Серія").  A name owned by
more than one supplier entity is ambiguous by design, so name resolution
correctly returned UNKNOWN_NAME — and warranty/country/weight/line silently
stopped importing.  The fix is ID-first resolution, which the mapping-domain
identity rule already mandates.

These tests are DB-free: they drive the real resolver and the real importer
against small in-memory doubles, so they run in CI and pin the behaviour
rather than the current data.
"""

import os

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from app.imports.attribute_processor import (
    ATTR_UNKNOWN_NAME,
    process_attribute,
    set_db_resolver,
)
from app.imports.import_stats import ImportStats
from app.imports.importer_service import CONTENT_IMPORT_SUPPLIERS
from app.imports.mapping_resolver import MappingResolver
from app.imports.yugcontract import (
    ATTRIBUTE_FIELDS,
    YUGContractError,
    YUGContractImporter,
)
from app.imports.yugcontract_content_import import (
    SUPPLIER_ID,
    ContentImportStats,
    YugContentResolver,
    load_product_index,
    load_scope_category_ids,
    resolve_good,
    write_product_content,
)

pytestmark = pytest.mark.unit
MODULE = os.path.join(BACKEND, "app", "imports",
                      "yugcontract_content_import.py")


# --------------------------------------------------------------------------
# The DEFENDER SoundBar Z11, verbatim from supplier_products.raw_json
# (products.id = 130729, supplier_sku = 65311).  Using the real persisted
# payload anchors the expectations to real data, not an invented fixture.
# --------------------------------------------------------------------------
DEFENDER_ITEM = {
    "cat_top": "АКСЕСУАРНІ ГРУПИ", "cat_2l": "IT аксесуари",
    "cat": "Акустика", "cat_id": 252, "cat_top_id": 388,
    "brand": "DEFENDER", "id": "7191282", "artikul": "65311",
    "barcode": "4745091891446",
    "name": "IT/sp DEFENDER (65311) SoundBar Z11, 6 Вт, USB, білий",
    "name_ukr": "Комп.Акустика DEFENDER (65311) SoundBar Z11, 6 Вт, USB, білий",
    "type": "Новий", "price": 311, "price_scu": 311, "rrp": 358,
    "status_code": 1, "qty_main": 3, "status_region_1": 1, "qty_region_1": 3,
    "warranty": "6 місяців", "country": "China", "ukt": "8518220090",
    "weight": 0.472, "weight_scu": 0.472, "volume": 0.002112,
    "line": "SoundBar Z11",
    "descr": "Кількість каналів: 2.0\r\nВихідна потужність (RMS): 6 Вт",
    "photo": "https://b2b.yugcontract.ua/fileslibrary/products/1815719/3668492.jpg",
    "photo_b": "https://b2b.yugcontract.ua/fileslibrary/products/1815719/3668489.jpg",
    "exclusive": 0,
}

DEFENDER_CATEGORIES = [{"id": 252, "name": "Акустика", "parent_id": 484}]


def _resolver_double(**overrides) -> MappingResolver:
    """A MappingResolver built without touching the database."""
    r = MappingResolver.__new__(MappingResolver)
    r.supplier_code = "yugcontract"
    r.attrs = {}
    r.values = {}
    r.cats = {}
    r.attrs_by_ext = {}
    r.values_by_ext = {}
    r.cats_by_ext = {}
    r._ambiguous_attrs = set()
    r._ambiguous_values = set()
    for key, value in overrides.items():
        setattr(r, key, value)
    return r


def _content_resolver(attrs=None, values=None, by_category=None):
    """Resolver double for the content (params[].id) path.

    Uses the real ``YugContentResolver`` shape so ``resolve_good`` exercises
    the production methods rather than a hand-rolled imitation.
    """
    r = YugContentResolver.__new__(YugContentResolver)
    r.attr_by_ext = dict(attrs or {})
    r.attr_by_ext_category = dict(by_category or {})
    r.value_map = dict(values or {})
    r.loaded = True
    return r


def _defender_product(resolver):
    set_db_resolver(resolver)
    try:
        imp = YUGContractImporter.__new__(YUGContractImporter)
        imp.stats = ImportStats()
        imp.resolver = resolver
        imp._seen_skus = set()
        imp._internal_cat_cache = {}
        return imp._normalize_item(
            DEFENDER_ITEM, {252: "Акустика"}, DEFENDER_CATEGORIES)
    finally:
        set_db_resolver(None)


# Real, verified product from the live feed (memory card, category 51).
REAL_GOOD = {
    "id": "7224065",
    "categoryId": 51,
    "name": "Картка пам'ятi Kingston microSDXC 128Gb Canvas Select",
    "artikul": "SDCS3/128GB",
    "params": [
        {"name": "Тип", "value": "microSDXC", "id": 26713, "is_multiple": True},
        {"name": "Об'єм пам'яті", "value": "128 ГБ", "id": 24383,
         "is_multiple": True},
        {"name": "Клас швидкості", "value": "10, UHS-I (U1)", "id": 41181,
         "is_multiple": True},
        {"name": "Клас відеозапису", "value": "V10", "id": 43207,
         "is_multiple": True},
        {"name": "Швидкість зчитування", "value": "До 150 МБ/с", "id": 28172,
         "is_multiple": False},
        {"name": "В комплекті", "value": "Адаптер", "id": 43209,
         "is_multiple": True},
    ],
}


class FakeResolver:
    """Minimal resolver double: attr/value ids keyed exactly like production."""

    def __init__(self, attrs=None, values=None):
        self.attr_by_ext = dict(attrs or {})
        self.attr_by_ext_category = {}
        self.value_map = dict(values or {})

    def resolve_attribute(self, param_ext_id, internal_category_id=None):
        if param_ext_id is None:
            return None
        return self.attr_by_ext.get(str(param_ext_id).strip())

    def resolve_value(self, param_ext_id, supplier_value):
        if not supplier_value:
            return None
        return self.value_map.get((str(param_ext_id).strip(), supplier_value))



# ============================================================ attribute resolution
class TestAttributeResolution:
    def test_every_mapped_param_of_a_real_product_resolves(self):
        r = FakeResolver(
            attrs={"26713": 100, "24383": 200, "41181": 300,
                   "43207": 400, "28172": 500, "43209": 600},
            values={("26713", "microSDXC"): 1001,
                    ("24383", "128 ГБ"): 2001,
                    ("41181", "10, UHS-I (U1)"): 3001,
                    ("43207", "V10"): 4001,
                    ("28172", "До 150 МБ/с"): 5001,
                    ("43209", "Адаптер"): 6001},
        )
        out = resolve_good(r, REAL_GOOD, product_id=42)
        assert out.params_seen == 6
        assert out.params_unmapped == 0
        assert out.values_unmapped == 0
        assert [row[0] for row in out.rows] == [100, 200, 300, 400, 500, 600]
        assert [row[1] for row in out.rows] == [1001, 2001, 3001, 4001, 5001,
                                               6001]
        assert out.rows[1][2] == "128 ГБ"

    def test_unmapped_attribute_is_skipped_not_created(self):
        out = resolve_good(FakeResolver(), REAL_GOOD, product_id=1)
        assert out.rows == []
        assert out.params_unmapped == 6
        assert out.params_seen == 6

    def test_unmapped_value_is_skipped_but_attribute_counts(self):
        r = FakeResolver(attrs={"26713": 100}, values={})
        out = resolve_good(r, {"id": "1", "params": [
            {"name": "Тип", "value": "microSDXC", "id": 26713}]},
            product_id=1)
        assert out.rows == []
        assert out.values_unmapped == 1
        assert out.params_unmapped == 0

    def test_value_is_matched_verbatim_not_by_similarity(self):
        # A near-miss text must NOT resolve: only the exact feed value does.
        r = FakeResolver(attrs={"28172": 500},
                         values={("28172", "До 150 МБ/с"): 5001})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 28172, "value": "150 МБ/с"}]}, product_id=1)
        assert out.rows == []
        assert out.values_unmapped == 1

    def test_attribute_name_is_never_used_as_identity(self):
        # Same NAME as a mapped param but a different (unmapped) id -> skipped.
        r = FakeResolver(attrs={"26713": 100},
                         values={("26713", "microSDXC"): 1})
        out = resolve_good(r, {"id": "1", "params": [
            {"name": "Тип", "value": "microSDXC", "id": 99999}]},
            product_id=1)
        assert out.rows == []
        assert out.params_unmapped == 1

    def test_duplicate_param_value_pair_yields_one_row(self):
        r = FakeResolver(attrs={"26713": 100},
                         values={("26713", "microSDXC"): 1})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 26713, "value": "microSDXC"},
            {"id": 26713, "value": "microSDXC"}]}, product_id=1)
        assert len(out.rows) == 1
        assert out.duplicates == 1

    def test_is_multiple_does_not_split_values(self):
        r = FakeResolver(attrs={"1": 10}, values={("1", "A, B, C"): 99})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 1, "value": "A, B, C", "is_multiple": True}]}, product_id=1)
        assert len(out.rows) == 1
        assert out.rows[0][2] == "A, B, C"

    def test_missing_params_key_is_tolerated(self):
        out = resolve_good(FakeResolver(), {"id": "1"}, product_id=1)
        assert out.rows == [] and out.params_seen == 0


# ============================================================== supplier isolation
class TestSupplierIsolation:
    def test_resolver_load_is_pinned_to_the_yug_supplier(self):
        src = open(MODULE, encoding="utf-8").read()
        # The load queries must be scoped to YUGCONTRACT only.
        assert "sa.supplier_id = %s" in src
        assert "sv.supplier_attribute_id" in src
        assert "WHERE s.code" not in src          # no other-supplier loader
        assert "supplier_id <> 5" not in src     # no cross-supplier scan
        assert SUPPLIER_ID == 5

    def test_no_cross_supplier_fallback_code_path(self):
        """No other supplier may participate: check CODE, not prose.

        Docstrings legitimately name the other suppliers to state that they
        are NOT consulted, so the assertion runs over the parsed module's
        executable code only.
        """
        import ast as _ast

        tree = _ast.parse(open(MODULE, encoding="utf-8").read())
        # Collect every docstring node and exclude them: they legitimately name
        # the other suppliers to state that they are NOT consulted.
        docstrings = set()
        for n in _ast.walk(tree):
            if isinstance(n, (_ast.Module, _ast.ClassDef, _ast.FunctionDef,
                              _ast.AsyncFunctionDef)):
                body = getattr(n, "body", None)
                if (body and isinstance(body[0], _ast.Expr)
                        and isinstance(body[0].value, _ast.Constant)
                        and isinstance(body[0].value.value, str)):
                    docstrings.add(id(body[0].value))
        code = " ".join(
            n.value for n in _ast.walk(tree)
            if isinstance(n, _ast.Constant) and isinstance(n.value, str)
            and id(n) not in docstrings
        ).lower()
        for other in ("itlink", "it-link", "dclink", "dc-link", "erc",
                      "brain", "rozetka", "prom"):
            assert other not in code, other
        # And no query may join a supplier table for a supplier other than 5.
        for n in _ast.walk(tree):
            if isinstance(n, _ast.Constant) and isinstance(n.value, str):
                assert "supplier_id <> 5" not in n.value
                assert "supplier_id != 5" not in n.value

    def test_product_index_query_is_supplier_scoped(self):
        recorded = {}

        class Cur:
            def execute(self, sql, params=None):
                recorded["sql"] = sql
                recorded["params"] = params
                self.rows = []

            def fetchall(self):
                return self.rows

        load_product_index(Cur(), ["7224065"])
        assert "supplier_id = %s" in recorded["sql"]
        assert recorded["params"][0] == 5

    def test_scope_categories_query_is_supplier_scoped(self):
        recorded = {}

        class Cur:
            def execute(self, sql, params=None):
                recorded["sql"] = sql
                recorded["params"] = params
                self.rows = []

            def fetchall(self):
                return self.rows

        assert load_scope_category_ids(Cur()) == []
        assert "supplier_id = %s" in recorded["sql"]
        assert recorded["params"][0] == 5


# =================================================================== join identity
class TestJoinIdentity:
    def test_index_matches_on_the_persisted_yug_id_not_artikul(self):
        captured = {}

        class Cur:
            def execute(self, sql, params=None):
                captured["sql"] = sql
                captured["params"] = params
                self.rows = [{"yug_id": "7224065", "product_id": 99}]

            def fetchall(self):
                return self.rows

        index = load_product_index(Cur(), ["7224065"])
        assert index == {"7224065": 99}
        sql = captured["sql"]
        assert "raw_json::jsonb->>'id'" in sql
        # The artikul / supplier_sku column must NOT drive the join.
        assert "supplier_sku" not in sql

    def test_unknown_id_yields_no_match_rather_than_a_guess(self):
        class Cur:
            def execute(self, sql, params=None):
                self.rows = []

            def fetchall(self):
                return self.rows

        assert load_product_index(Cur(), ["9999999"]) == {}


# ================================================================== failure safety
class RecordingCursor:
    """Captures writes so a destructive DELETE is observable."""

    def __init__(self):
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))

    def fetchone(self):
        return None

    def fetchall(self):
        return []


class TestFailureSafety:
    def test_written_rows_are_persisted_for_a_matched_product(self):
        cur = RecordingCursor()
        n = write_product_content(cur, 7, [(100, 1001, "128 ГБ"),
                                            (200, 2001, "V10")])
        assert n == 2
        inserts = [s for s, _ in cur.statements if s.startswith("INSERT")]
        assert len(inserts) == 2

    def test_empty_resolution_writes_nothing_and_deletes_nothing(self):
        cur = RecordingCursor()
        assert write_product_content(cur, 7, []) == 0
        # Critical: a product with no resolved content must NOT be wiped.
        assert not any("DELETE" in s for s, _ in cur.statements)

    def test_repeated_write_is_idempotent_in_shape(self):
        a, b = RecordingCursor(), RecordingCursor()
        rows = [(100, 1001, "V10")]
        write_product_content(a, 7, rows)
        write_product_content(b, 7, rows)
        assert ([s for s, _ in a.statements]
                == [s for s, _ in b.statements])
        # The replace-delete keeps the row count stable across re-imports.
        assert sum(1 for s, _ in a.statements if s.startswith("DELETE")) == 1

    def test_content_client_refuses_empty_cats(self):
        """The whole-catalog guard must hold for the import path too."""
        from app.imports.yugcontract import YUGContractClient
        client = YUGContractClient.__new__(YUGContractClient)
        with pytest.raises(YUGContractError):
            client.get_content_goods_page([])
        with pytest.raises(YUGContractError):
            client.get_content_goods_page(None)

    def test_stats_default_to_zero_and_are_serialisable(self):
        s = ContentImportStats()
        assert s.as_dict()["goods_received"] == 0
        assert s.errors == 0


# ==================================================== price feed persists the id
class TestPriceImportPersistsYugId:
    """The price importer must retain the id used by the content join."""

    def test_normalized_product_carries_raw_json(self):
        from app.imports.yugcontract import NormalizedProduct
        assert "raw_json" in NormalizedProduct.__dataclass_fields__

    @staticmethod
    def _parse(item):
        """Run one price item through the real normalizer."""
        from app.imports.yugcontract import ImportStats, YUGContractImporter
        class _Resolver:
            @staticmethod
            def resolve_category(external_id=None):
                return "Картки пам'яті"
        imp = YUGContractImporter.__new__(YUGContractImporter)
        imp.resolver = _Resolver()
        imp._seen_skus = set()
        imp.stats = ImportStats()
        imp._internal_cat_cache = {}
        return imp._normalize_item(item, {}, [])

    def test_parse_product_keeps_the_yug_id_and_artikul_semantics(self):
        item = {"id": 7224065, "artikul": "SDCS3/128GB", "cat_id": 51,
                "name_ukr": "Картка пам'яті", "price": 100, "status": 1}
        prod = self._parse(item)
        assert prod is not None
        # The content join key is preserved ...
        assert prod.raw_json is not None
        assert str(prod.raw_json["id"]) == "7224065"
        # ... while supplier_sku keeps its artikul meaning, unchanged.
        assert prod.supplier_sku == "SDCS3/128GB"
        assert prod.sku == "YUG-SDCS3/128GB"

    def test_artikul_is_not_used_as_the_content_join_key(self):
        """artikul and id are different values; content is keyed by id."""
        item = {"id": 7224065, "artikul": "SDCS3/128GB", "cat_id": 51,
                "name_ukr": "Картка пам'яті", "price": 100, "status": 1}
        prod = self._parse(item)
        assert prod.supplier_sku != str(prod.raw_json["id"])

    def test_raw_json_preserves_the_whole_feed_item(self):
        item = {"id": 7224065, "artikul": "SDCS3/128GB", "cat_id": 51,
                "name_ukr": "Картка пам'яті", "price": 100, "status": 1,
                "brand": "KINGSTON"}
        prod = self._parse(item)
        assert prod.raw_json["brand"] == "KINGSTON"
        assert str(prod.raw_json["cat_id"]) == "51"


# ======================================== multi-value per attribute (migration 059)
class TestMultipleValuesPerAttribute:
    """A product may hold SEVERAL distinct values for one internal attribute.

    Real case: Samsung Galaxy S25 (product 128342) carries YUGCONTRACT 43005
    "Роздільна здатність" = "200 Мп + 10 Мп + 50 Мп" AND 43008
    "Роздільна здатність" = "10 Мп"; both map to internal attribute 714
    "Роздільна здатність камери, Мп".  Collapsing to one value would be lossy,
    so the model must keep both.
    """

    def test_two_params_of_one_attribute_both_survive(self):
        r = FakeResolver(
            attrs={"43005": 714, "43008": 714},
            values={("43005", "200 Мп + 10 Мп + 50 Мп"): 9001,
                    ("43008", "10 Мп"): 9002},
        )
        good = {"id": "128342", "params": [
            {"name": "Роздільна здатність",
             "value": "200 Мп + 10 Мп + 50 Мп", "id": 43005},
            {"name": "Роздільна здатність", "value": "10 Мп", "id": 43008},
        ]}
        out = resolve_good(r, good, product_id=128342)
        assert len(out.rows) == 2
        # Same attribute, two DISTINCT values: neither is dropped or merged.
        assert {row[0] for row in out.rows} == {714}
        assert {row[1] for row in out.rows} == {9001, 9002}
        assert out.params_unmapped == 0 and out.values_unmapped == 0

    def test_identical_value_twice_is_still_deduplicated(self):
        r = FakeResolver(attrs={"1": 714}, values={("1", "10 Мп"): 9002})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 1, "value": "10 Мп"}, {"id": 1, "value": "10 Мп"}]},
            product_id=1)
        assert len(out.rows) == 1
        assert out.duplicates == 1

    def test_model_allows_multiple_values_per_attribute(self):
        from app.models.product import ProductAttribute
        names = {ix.name for ix in ProductAttribute.__table__.indexes}
        assert "uq_pa_product_attr_value" in names
        assert "uq_pa_product_attr_text" in names
        assert "uq_product_attribute" not in names

    def test_value_index_is_product_attribute_value(self):
        from app.models.product import ProductAttribute
        ix = next(i for i in ProductAttribute.__table__.indexes
                  if i.name == "uq_pa_product_attr_value")
        assert [c.name for c in ix.columns] == [
            "product_id", "attribute_id", "attribute_value_id"]

    def test_null_value_id_index_stays_per_product_attribute(self):
        from app.models.product import ProductAttribute
        ix = next(i for i in ProductAttribute.__table__.indexes
                  if i.name == "uq_pa_product_attr_text")
        assert [c.name for c in ix.columns] == ["product_id", "attribute_id"]

    def test_write_emits_one_insert_per_distinct_value(self):
        cur = RecordingCursor()
        rows = [(714, 9001, "200 Мп + 10 Мп + 50 Мп"), (714, 9002, "10 Мп")]
        assert write_product_content(cur, 128342, rows) == 2
        inserts = [p for s, p in cur.statements if s.startswith("INSERT")]
        assert len(inserts) == 2
        assert inserts[0][1] == 714 and inserts[1][1] == 714
        assert inserts[0][2] != inserts[1][2]

    def test_single_value_attribute_still_writes_one_row(self):
        cur = RecordingCursor()
        assert write_product_content(cur, 1, [(100, 1001, "V10")]) == 1
        assert sum(1 for s, _ in cur.statements
                   if s.startswith("INSERT")) == 1


# ======================================================================
# Defect 1 — the content pass must be part of the runtime pipeline
# ======================================================================
class TestContentImportIsWired:
    """`import_content` existed and passed every unit test while no runtime
    code path ever reached it.  These pin the wiring itself."""

    def test_yugcontract_is_registered_for_a_content_pass(self):
        assert "yugcontract" in CONTENT_IMPORT_SUPPLIERS

    def test_registered_target_is_a_callable_orchestrator(self):
        module_path, func_name = CONTENT_IMPORT_SUPPLIERS[
            "yugcontract"].split(":")
        module = __import__(f"app.imports.{module_path}", fromlist=[func_name])
        assert callable(getattr(module, func_name))

    def test_the_pipeline_actually_invokes_the_content_pass(self):
        service = open(
            os.path.join(BACKEND, "app", "imports", "importer_service.py"),
            encoding="utf-8").read()
        assert "content_stats = _run_content_import(" in service, \
            "run_full_import must call the content pass"
        # ...and only AFTER the price products are persisted, because the
        # content join needs supplier_products.product_id to exist.
        assert service.index("runner.finalize(feed_complete=feed_complete)") < \
            service.index("content_stats = _run_content_import(")

    def test_content_failure_cannot_fail_the_price_import(self):
        """A content error is reported to import_logs, never raised."""
        service = open(
            os.path.join(BACKEND, "app", "imports", "importer_service.py"),
            encoding="utf-8").read()
        body = service.split("def _run_content_import", 1)[1]
        body = body.split("\ndef ", 1)[0]
        assert "except Exception" in body
        assert "return None" in body


# ======================================================================
# Defect 2 — price-feed attributes must resolve ID-first
# ======================================================================
def _ambiguous_price_resolver(**attrs_by_ext):
    """Reproduces the real post-content-sync resolver state.

    'Вага, кг' is owned by four distinct content supplier attributes
    (20528/22605/23440/33908) and 'Країна-виробник' by one (46817), so a name
    lookup cannot pick one and MappingResolver marks the shared names
    ambiguous — exactly as the live database does.
    """
    base = {
        "warranty": {"internal_name": "Гарантія", "active": True,
                     "sa_id": 1, "category_id": None},
        "country": {"internal_name": "Країна-виробник", "active": True,
                    "sa_id": 2, "category_id": None},
    }
    base.update(attrs_by_ext)
    return _resolver_double(
        attrs_by_ext=base,
        # Internal category 69 "Комп'ютерні колонки" is the resolved target of
        # supplier category 252 "Акустика" for this product in the live DB.
        cats_by_ext={"252": {"internal_name": "Комп'ютерні колонки",
                             "active": True, "category_id": 69}},
        values={
            ("Гарантійний термін", "6 місяців"): {
                "value_name": "6 місяців", "active": True,
                "sa_id": 1, "sav_id": 11},
            # The live DB maps every country value (id 13954 = "China").
            ("Країна-виробник", "China"): {
                "value_name": "China", "active": True,
                "sa_id": 2, "sav_id": 12},
        },
        _ambiguous_attrs={"Вага, кг", "Країна-виробник", "Серія"},
    )


class TestPriceFeedResolvesIdFirst:
    def test_name_only_resolution_stays_unmapped(self):
        """Pins WHY the bug happened: the name path is ambiguous by design."""
        r = _ambiguous_price_resolver()
        set_db_resolver(r)
        try:
            assert process_attribute("Країна-виробник", "China") is \
                ATTR_UNKNOWN_NAME
        finally:
            set_db_resolver(None)

    def test_external_id_resolves_despite_the_ambiguous_name(self):
        r = _ambiguous_price_resolver()
        set_db_resolver(r)
        try:
            assert process_attribute(
                "Країна-виробник", "China",
                supplier_attr_external_id="country",
            ) == ("Країна-виробник", "China")
        finally:
            set_db_resolver(None)

    def test_every_price_feed_field_carries_its_own_external_id(self):
        """The feed field key IS the external_id — that identity must be used."""
        assert set(ATTRIBUTE_FIELDS) == {
            "warranty", "country", "weight", "volume", "line", "type"}


class TestDefenderPriceAttributes:
    def test_warranty_and_country_survive_the_ambiguous_names(self):
        """End-to-end through the real importer on the real DEFENDER item.

        'Країна-виробник' is exactly the attribute that silently broke: the
        content feed publishes its own id 46817 under the same name.
        """
        mapped = dict(_defender_product(_ambiguous_price_resolver()).attributes)
        assert mapped.get("Країна-виробник") == "China"
        assert mapped.get("Гарантія") == "6 місяців"

    def test_a_missing_mapping_does_not_break_the_other_attributes(self):
        """One unmapped field must not discard its siblings."""
        r = _ambiguous_price_resolver()
        r.attrs_by_ext.pop("country")
        mapped = dict(_defender_product(r).attributes)
        assert mapped.get("Гарантія") == "6 місяців"
        assert "Країна-виробник" not in mapped
        assert "Вага" not in mapped


# ======================================================================
# Content resolution — the layer that already worked, kept honest
# ======================================================================
class TestContentAttributeResolution:
    """A row needs BOTH a mapped attribute and a mapped value, so these use
    'Колір'/'Чорний' — mapped in the live DB (param 628 -> internal 168)."""

    def test_supplier_attribute_resolves_by_param_id(self):
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]}, product_id=9)
        assert out.rows[0][0] == 168
        assert out.params_unmapped == 0

    def test_existing_internal_attribute_is_reused_not_duplicated(self):
        """The resolver returns the existing id; it never creates one."""
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]}, product_id=9)
        assert [row[0] for row in out.rows] == [168]

    def test_category_specific_mapping_wins_over_supplier_wide(self):
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001},
                              by_category={"628": {69: 999}})
        scoped = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]},
            product_id=9, internal_category_id=69)
        default = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]},
            product_id=9, internal_category_id=1234)
        assert scoped.rows[0][0] == 999
        assert default.rows[0][0] == 168

    def test_category_specific_mapping_wins_even_over_the_default_value(self):
        """Scoped attribute id and the value map stay independent."""
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001},
                              by_category={"628": {69: 999}})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]},
            product_id=9, internal_category_id=69)
        assert out.rows == [(999, 5001, "Чорний")]

    def test_mapped_value_is_persisted_with_its_internal_id(self):
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 628, "name": "Колір", "value": "Чорний"}]}, product_id=9)
        assert out.rows[0][1] == 5001
        assert out.rows[0][2] == "Чорний"

    def test_multi_value_attribute_is_kept_as_one_value(self):
        """'mini Jack 3.5 mm, USB' is ONE value, not two rows."""
        r = _content_resolver(attrs={"37685": 173},
                              values={("37685", "mini Jack 3.5 mm, USB"): 7})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 37685, "name": "Інтерфейс",
             "value": "mini Jack 3.5 mm, USB", "is_multiple": True}]},
            product_id=9)
        assert len(out.rows) == 1
        assert out.rows[0][2] == "mini Jack 3.5 mm, USB"

    def test_one_unmapped_param_does_not_break_the_others(self):
        r = _content_resolver(attrs={"628": 168},
                              values={("628", "Чорний"): 5001})
        out = resolve_good(r, {"id": "1", "params": [
            {"id": 33591, "name": "Кількість каналів", "value": "2.0"},
            {"id": 628, "name": "Колір", "value": "Чорний"},
            {"id": 42736, "name": "Зовнішній підсилювач", "value": "Немає"},
        ]}, product_id=9)
        assert [row[0] for row in out.rows] == [168]
        assert out.params_unmapped == 2


# ======================================================================
# Persistence safety — the content pass must not wipe the price feed
# ======================================================================
class TestContentPersistenceIsNonDestructive:
    def test_write_never_deletes_the_whole_product(self):
        """The content pass must not wipe the price-feed attributes.

        A blanket DELETE would destroy 'Гарантія'/'Стан' — written by the price
        feed into the same table — for every product the content feed does not
        fully re-cover.
        """
        cur = RecordingCursor()
        write_product_content(cur, 7, [(100, 1001, "Чорний"),
                                       (200, 2001, "6 місяців")])
        deletes = [s for s, _ in cur.statements if s.startswith("DELETE")]
        assert len(deletes) == 1
        assert "attribute_id = ANY" in deletes[0], \
            "the refresh must be scoped to the attributes being written"

    def test_scoped_refresh_targets_exactly_the_written_attributes(self):
        cur = RecordingCursor()
        write_product_content(cur, 7, [(100, 1001, "Чорний"),
                                       (200, 2001, "6 місяців")])
        _, params = [x for x in cur.statements if x[0].startswith("DELETE")][0]
        assert params == (7, [100, 200])

    def test_duplicate_attribute_ids_are_collapsed_in_the_refresh(self):
        cur = RecordingCursor()
        write_product_content(cur, 7, [(100, 1, "A"), (100, 2, "B")])
        _, params = [x for x in cur.statements if x[0].startswith("DELETE")][0]
        assert params[1] == [100]

    def test_empty_resolution_deletes_nothing(self):
        cur = RecordingCursor()
        assert write_product_content(cur, 7, []) == 0
        assert not any("DELETE" in s for s, _ in cur.statements)

    def test_repeated_write_stays_idempotent_in_shape(self):
        a, b = RecordingCursor(), RecordingCursor()
        rows = [(100, 1001, "Чорний")]
        write_product_content(a, 7, rows)
        write_product_content(b, 7, rows)
        assert [s for s, _ in a.statements] == [s for s, _ in b.statements]


# ======================================================================
# Other suppliers must be unaffected
# ======================================================================
class TestOtherSuppliersUnaffected:
    def test_content_pass_is_opt_in_per_supplier(self):
        """The pass is opt-in: only suppliers that genuinely need a SECOND
        content feed are listed; the rest of the importers stay untouched.

        YUGCONTRACT (get-price + get-content-goods) and ERC
        (connect.erc.ua price/stock + api.erc.ua characteristics) both publish
        characteristics on a service separate from their price feed. Every other
        supplier gets its characteristics from the same feed it imports prices
        from, so it must NOT be registered here.
        """
        assert set(CONTENT_IMPORT_SUPPLIERS) == {"yugcontract", "erc"}

    @pytest.mark.parametrize("code", ["itlink", "dclink", "brain"])
    def test_single_feed_suppliers_have_no_content_pass(self, code):
        assert code not in CONTENT_IMPORT_SUPPLIERS

    def test_shared_resolver_is_untouched(self):
        """The fix is importer-side; MappingResolver itself is unchanged."""
        resolver_src = open(
            os.path.join(BACKEND, "app", "imports", "mapping_resolver.py"),
            encoding="utf-8").read()
        assert 'NAME_FALLBACK_SUPPLIERS = frozenset({"dclink"})' in resolver_src

    def test_dclink_and_itlink_still_resolve_by_name(self):
        """Name-based resolution for ID-less suppliers must keep working."""
        r = _resolver_double(
            attrs={"Країна": {"internal_name": "Країна-виробник",
                              "active": True, "sa_id": 1, "category_id": None}},
            values={("Країна", "Україна"): {"value_name": "Україна",
                                           "active": True, "sa_id": 1,
                                           "sav_id": 1}},
        )
        set_db_resolver(r)
        try:
            assert process_attribute("Країна", "Україна") == \
                ("Країна-виробник", "Україна")
        finally:
            set_db_resolver(None)

