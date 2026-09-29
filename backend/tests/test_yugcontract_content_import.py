"""YUGCONTRACT content -> ``product_attributes`` integration.

Covers the four things that are easy to get silently wrong:

* the join identity (content ``goods[].id`` -> the persisted price-feed ``id``,
  never ``artikul`` / name / any fuzzy match);
* supplier isolation (a parameter id resolves only through YUGCONTRACT's own
  mapping rows; no cross-supplier fallback, nothing is ever created);
* source-value identity (the feed text is matched verbatim, never normalized
  into a new supplier row);
* failure safety (a failed category fetch must not wipe existing attributes).

The resolver is driven through small in-memory doubles, so these tests need no
database and no credentials.  A real verified excerpt of a live response is used
for the product fixture, so the expectations are anchored to the real wire
format rather than an invented one.
"""

import os

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE = os.path.join(BACKEND, "app", "imports",
                      "yugcontract_content_import.py")

from app.imports.yugcontract_content_import import (
    SUPPLIER_ID,
    ContentImportStats,
    YugContentResolver,
    load_product_index,
    load_scope_category_ids,
    resolve_good,
    write_product_content,
)
from app.imports.yugcontract import YUGContractError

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
