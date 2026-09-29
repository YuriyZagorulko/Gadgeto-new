"""Regression tests for the Yug mapping DECISION DATA layer.

The semantic decisions live in ``app/imports/data/*.json`` and are loaded by
``yugcontract_mapping_data``; ``yugcontract_mapping`` is the engine.  These
tests pin the guarantees the split depends on:

* the real data loads and is complete;
* a malformed entry fails clearly instead of silently degrading;
* loading is deterministic;
* a decision cannot reach across a supplier boundary;
* duplicate / conflicting decisions for one Yug id are rejected;
* the engine holds no hardcoded decision table.
"""

from __future__ import annotations

import copy
import json
import os

import pytest

from app.imports import yugcontract_mapping as engine
from app.imports import yugcontract_mapping_data as datalayer

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(scope="module")
def real_doc() -> dict:
    with open(datalayer.ATTRIBUTE_DECISIONS_FILE, encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture
def value_doc() -> dict:
    with open(datalayer.VALUE_DECISIONS_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def _valid_value_doc() -> dict:
    return {
        "schema_version": 1,
        "supplier": {"code": "yugcontract", "supplier_id": 5},
        "value_rules": {
            "yes_no_synonyms": {"yes": ["так"], "no": ["ні"]},
            "measurement_units_by_yug_attribute_id": {"20528": "кг"},
        },
        "legacy_attribute_order": ["warranty"],
        "legacy_attributes": {"warranty": "note"},
    }


def _valid_attr_doc() -> dict:
    """A minimal but complete attribute decision document."""
    return {
        "schema_version": 1,
        "supplier": {"code": "yugcontract", "supplier_id": 5},
        "reuse_concepts": {"color": {"internal_attribute_id": 168,
                                     "rationale": "Existing attribute."}},
        "create_concepts": {},
        "decisions": {
            "628": {
                "yug_attribute_id": "628",
                "decision": "MAP",
                "concept": "color",
                "internal_attribute_id": 168,
                "create": False,
                "mapping_scope": "supplier-wide",
                "confidence": "HIGH",
                "reason": "Product colour.",
            },
        },
    }


def _value_decision_block() -> dict:
    """A minimal valid ``value_decisions`` block (one attribute, two values)."""
    return {
        "warranty": {
            "yug_attribute_id": "warranty",
            "yug_attribute_name": "Гарантійний термін",
            "internal_attribute_id": 643,
            "internal_attribute_name": "Гарантія",
            "values": [
                {"supplier_value": "-", "internal_value_id": 13884,
                 "internal_value": "Без гарантії", "kind": "PLACEHOLDER",
                 "reason": "Placeholder meaning no warranty stated."},
                {"supplier_value": "2 роки", "internal_value_id": 13880,
                 "internal_value": "24 місяці", "kind": "UNIT_CONVERSION",
                 "reason": "2 y = 24 months."},
            ],
        },
    }


def _with_values(vd: dict) -> dict:
    """Merge a value_decisions block into a valid value document."""
    doc = _valid_value_doc()
    doc["value_decisions"] = vd
    return doc


def _build(attr_doc: dict, val_doc: dict = None) -> datalayer.YugMappingData:
    return datalayer.YugMappingData(attr_doc, val_doc or _valid_value_doc())


# ---------------------------------------------------------------------------
# Decision loading
# ---------------------------------------------------------------------------

class TestDecisionLoading:

    def test_real_decisions_load(self):
        data = datalayer.load_decisions()
        s = data.summary()
        assert s["decisions"] == len(engine.MAP) + len(engine.UNMAPPED)
        assert s["map"] == len(engine.MAP)
        assert s["unmapped"] == len(engine.UNMAPPED)
        assert s["map"] > 0 and s["unmapped"] > 0

    def test_real_data_declares_one_supplier(self):
        data = datalayer.load_decisions()
        assert data.supplier_code == "yugcontract"
        assert data.supplier_id == 5

    def test_every_decision_carries_an_audit_trail(self):
        """Not reduced to id -> id: the semantic record must survive."""
        for d in datalayer.load_decisions().decisions.values():
            assert d.decision in {"MAP", "UNMAPPED"}
            assert d.reason and d.reason.strip(), d.yug_attribute_id
            assert d.confidence in {"HIGH", "MEDIUM", "LOW"}
            if d.decision == "MAP":
                assert d.mapping_scope == "supplier-wide"
                assert d.concept
            else:
                assert d.unmapped_code

    def test_reuse_decisions_name_an_existing_internal_id(self):
        for d in datalayer.load_decisions().mapped():
            if d.create:
                assert d.internal_attribute_name
                assert d.internal_attribute_id is None
            else:
                assert isinstance(d.internal_attribute_id, int)
                assert d.internal_attribute_id > 0



    def test_unmapped_decisions_have_no_target(self):
        for d in datalayer.load_decisions().unmapped():
            assert d.internal_attribute_id is None
            assert d.internal_attribute_name is None
            assert d.mapping_scope is None

    def test_unknown_yug_attribute_id_resolves_as_unreviewed(self):
        d = engine.resolve("999999999", "Тип", 12)
        assert d.action == "UNMAPPED"
        assert d.reviewed is False
        assert "not individually reviewed" in d.reason

    def test_unreviewed_id_is_never_mapped_by_name(self):
        """A known name with an unknown id must stay unmapped."""
        assert engine.resolve("999999999", "Колір", 500).action == "UNMAPPED"


class TestMalformedEntries:

    def test_invalid_json_fails_clearly(self, tmp_path, monkeypatch):
        p = tmp_path / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(datalayer, "ATTRIBUTE_DECISIONS_FILE", str(p))
        with pytest.raises(datalayer.MappingDataError, match="invalid JSON"):
            datalayer.load_decisions()

    def test_missing_file_fails_clearly(self, tmp_path, monkeypatch):
        monkeypatch.setattr(datalayer, "ATTRIBUTE_DECISIONS_FILE",
                            str(tmp_path / "nope.json"))
        with pytest.raises(datalayer.MappingDataError, match="not found"):
            datalayer.load_decisions()

    def test_missing_required_field_is_reported(self, real_doc):
        doc = copy.deepcopy(real_doc)
        del doc["decisions"]["628"]["reason"]
        with pytest.raises(datalayer.MappingDataError, match="missing required"):
            _build(doc)

    def test_empty_reason_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["reason"] = "   "
        with pytest.raises(datalayer.MappingDataError, match="non-empty string"):
            _build(doc)

    def test_unknown_decision_kind_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["decision"] = "MAYBE"
        with pytest.raises(datalayer.MappingDataError, match="decision must be"):
            _build(doc)

    def test_bad_confidence_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["confidence"] = "VERY"
        with pytest.raises(datalayer.MappingDataError, match="confidence must be"):
            _build(doc)

    def test_id_key_mismatch_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["yug_attribute_id"] = "629"
        with pytest.raises(datalayer.MappingDataError, match="does not match"):
            _build(doc)

    def test_non_numeric_key_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["colour"] = doc["decisions"]["628"]
        with pytest.raises(datalayer.MappingDataError, match="numeric"):
            _build(doc)

    def test_map_without_target_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["internal_attribute_id"] = None
        with pytest.raises(datalayer.MappingDataError, match="create=true"):
            _build(doc)

    def test_unknown_concept_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["concept"] = "no_such_concept"
        with pytest.raises(datalayer.MappingDataError, match="unknown concept"):
            _build(doc)

    def test_concept_target_mismatch_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["internal_attribute_id"] = 999999
        with pytest.raises(datalayer.MappingDataError, match="but the concept"):
            _build(doc)

    def test_create_with_existing_id_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        for d in doc["decisions"].values():
            if d["decision"] == "MAP" and d.get("create"):
                d["internal_attribute_id"] = 168
                with pytest.raises(
                        datalayer.MappingDataError,
                        match="must not carry an internal_attribute_id"):
                    _build(doc)
                return
        pytest.skip("no create decision in the data set")

    def test_unmapped_with_target_is_rejected(self, real_doc):
        doc = copy.deepcopy(real_doc)
        for d in doc["decisions"].values():
            if d["decision"] == "UNMAPPED":
                d["internal_attribute_id"] = 168
                with pytest.raises(datalayer.MappingDataError,
                                   match="must not name a target"):
                    _build(doc)
                return
        pytest.skip("no UNMAPPED decision in the data set")

    def test_legacy_order_must_match_legacy_attributes(self):
        v = _valid_value_doc()
        v["legacy_attribute_order"] = ["warranty", "nonexistent"]
        with pytest.raises(datalayer.MappingDataError, match="legacy_attribute_order"):
            _build({"schema_version": 1,
                    "supplier": {"code": "y", "supplier_id": 5},
                    "reuse_concepts": {}, "create_concepts": {},
                    "decisions": {}}, v)

    def test_mismatched_supplier_files_are_rejected(self, real_doc, monkeypatch,
                                                    tmp_path):
        a = _write(tmp_path / "a.json", real_doc)
        v = _valid_value_doc()
        v["supplier"] = {"code": "erc", "supplier_id": 4}
        b = _write(tmp_path / "b.json", v)
        monkeypatch.setattr(datalayer, "ATTRIBUTE_DECISIONS_FILE", str(a))
        monkeypatch.setattr(datalayer, "VALUE_DECISIONS_FILE", str(b))
        with pytest.raises(datalayer.MappingDataError, match="different suppliers"):
            datalayer.load_decisions()


# ---------------------------------------------------------------------------
# Duplicates and conflicts
# ---------------------------------------------------------------------------

class TestNoAccidentalDuplicates:

    def test_duplicate_decision_key_is_rejected(self, tmp_path, monkeypatch):
        """json.load keeps only the last; the loader must refuse it."""
        body = ('{"schema_version": 1,'
                ' "supplier": {"code": "y", "supplier_id": 5},'
                ' "reuse_concepts": {}, "create_concepts": {}, "decisions": {'
                '   "628": {"yug_attribute_id": "628", "decision": "UNMAPPED",'
                '            "unmapped_code": "x", "reason": "first"},'
                '   "628": {"yug_attribute_id": "628", "decision": "UNMAPPED",'
                '            "unmapped_code": "y", "reason": "second"}}}')
        p = tmp_path / "dup.json"
        p.write_text(body, encoding="utf-8")
        v = _write(tmp_path / "v.json", _valid_value_doc())
        monkeypatch.setattr(datalayer, "ATTRIBUTE_DECISIONS_FILE", str(p))
        monkeypatch.setattr(datalayer, "VALUE_DECISIONS_FILE", str(v))
        with pytest.raises(datalayer.MappingDataError, match="duplicate key"):
            datalayer.load_decisions()

    def test_conflicting_decisions_for_one_id_are_rejected(self):
        conflicting = {
            "schema_version": 1,
            "supplier": {"code": "yugcontract", "supplier_id": 5},
            "reuse_concepts": {"c": {"internal_attribute_id": 1,
                                     "rationale": "r"}},
            "create_concepts": {},
            "decisions": {
                "628": {"yug_attribute_id": "628", "decision": "MAP",
                        "concept": "c", "internal_attribute_id": 2,
                        "mapping_scope": "supplier-wide", "reason": "x"},
            },
        }
        with pytest.raises(datalayer.MappingDataError, match="but the concept"):
            _build(conflicting)

    def test_decision_ids_are_unique_after_load(self):
        data = datalayer.load_decisions()
        ids = [d.yug_attribute_id for d in data.decisions.values()]
        assert len(ids) == len(set(ids))

    def test_map_target_is_always_explicit_never_inferred(self):
        for d in datalayer.load_decisions().mapped():
            assert d.create or isinstance(d.internal_attribute_id, int)


# ---------------------------------------------------------------------------
# Supplier isolation
# ---------------------------------------------------------------------------

class TestSupplierIsolation:

    def test_decision_may_not_name_a_supplier_row_id(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["supplier_attribute_id"] = 1234
        with pytest.raises(datalayer.MappingDataError,
                           match="must not reference a supplier row id"):
            _build(doc)

    def test_decision_may_not_name_a_supplier_value_row_id(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["supplier_attribute_value_id"] = 99
        with pytest.raises(datalayer.MappingDataError,
                           match="must not reference a supplier row id"):
            _build(doc)

    def test_decision_may_not_declare_another_supplier(self, real_doc):
        doc = copy.deepcopy(real_doc)
        doc["decisions"]["628"]["supplier_id"] = 4
        with pytest.raises(datalayer.MappingDataError,
                           match="must not reference a supplier row id"):
            _build(doc)

    def test_value_rules_are_keyed_by_yug_id_not_value_text(self):
        """Value identity is (supplier_attribute, value), never a value string."""
        data = datalayer.load_decisions()
        _yes, _no, units = datalayer.build_value_rules(data)
        for key in units:
            assert str(key).isdigit(), key
            assert key in data.decisions, f"unit rule for undecided id {key}"

    def test_validate_against_db_is_read_only_and_supplier_scoped(self):
        class Cur:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append((sql, params))

            def fetchall(self):
                return []

            def fetchone(self):
                return None

        cur = Cur()
        problems = datalayer.validate_against_db(datalayer.load_decisions(), cur)
        assert set(problems) == {"missing_supplier_attributes",
                                 "missing_internal_attributes",
                                 "missing_value_attributes",
                                 "value_attribute_mismatch",
                                 "missing_internal_values",
                                 "internal_value_mismatch"}
        assert problems["missing_supplier_attributes"]
        # every query must be read-only and scoped to this supplier
        for sql, _params in cur.calls:
            assert sql.lstrip().upper().startswith("SELECT")
        assert any("supplier_id=%s" in sql for sql, _ in cur.calls)


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------

class TestDeterminism:

    def test_two_loads_produce_identical_decisions(self):
        a, b = datalayer.load_decisions(), datalayer.load_decisions()
        assert a.summary() == b.summary()
        assert a.decisions == b.decisions

    def test_reload_is_idempotent(self):
        before = datalayer.load_decisions().decisions
        after = engine.reload_decisions().decisions
        assert before == after
        assert datalayer.load_decisions().decisions == before

    def test_resolve_is_stable_across_reloads(self):
        ids = sorted(engine.MAP, key=int)[:25]
        first = [engine.resolve(i).target for i in ids]
        engine.reload_decisions()
        assert [engine.resolve(i).target for i in ids] == first

    def test_key_order_does_not_change_results(self, real_doc):
        original = datalayer.load_decisions()
        shuffled = _build({
            "schema_version": 1,
            "supplier": real_doc["supplier"],
            "reuse_concepts": dict(reversed(list(real_doc["reuse_concepts"].items()))),
            "create_concepts": dict(reversed(list(real_doc["create_concepts"].items()))),
            "decisions": dict(reversed(list(real_doc["decisions"].items()))),
        })
        assert set(shuffled.decisions) == set(original.decisions)
        for k, d in original.decisions.items():
            assert shuffled.decisions[k] == d


# ---------------------------------------------------------------------------
# Data / engine separation
# ---------------------------------------------------------------------------

class TestDataEngineSeparation:

    def test_engine_has_no_inline_decision_tables(self):
        """The engine must read data, not carry ~1,500 lines of decisions."""
        src = open(engine.__file__, encoding="utf-8").read()
        assert 'REUSE: Dict[str, Tuple[int, str]] = {' not in src
        assert 'CREATE: Dict[str, Tuple[str, str, str, str]] = {' not in src
        assert 'MAP: Dict[str, Tuple[str, str, str]] = {' not in src
        assert 'UNMAPPED: Dict[str, Tuple[str, str]] = {' not in src

    def test_engine_and_loader_stay_far_smaller_than_the_old_module(self):
        """Regression guard: decisions must not creep back into Python.

        The pre-refactor module was ~1,980 lines because the decision tables
        were inline.  The ENGINE holds no decisions at all, so it must stay
        small; the loader grows only with validation, so it gets a looser bound.
        """
        engine_lines = sum(1 for _ in open(engine.__file__, encoding="utf-8"))
        data_lines = sum(1 for _ in open(datalayer.__file__, encoding="utf-8"))
        assert engine_lines < 700, engine_lines
        assert data_lines < 800, data_lines
        assert engine_lines + data_lines < 1500, (engine_lines, data_lines)
        # and the decisions themselves are in the JSON, not the code
        assert len(datalayer.load_decisions().decisions) > 300

    def test_engine_imports_the_data_layer(self):
        src = open(engine.__file__, encoding="utf-8").read()
        assert "yugcontract_mapping_data" in src
        assert "load_decisions()" in src

    def test_engine_views_match_the_data_records(self):
        data = datalayer.load_decisions()
        mapped, unmapped, _reuse, _create = datalayer.build_legacy_views(data)
        assert len(mapped) == len(data.mapped())
        assert len(unmapped) == len(data.unmapped())
        for d in data.mapped():
            concept, confidence, reason = mapped[d.yug_attribute_id]
            assert concept == d.concept
            assert confidence == d.confidence
            assert reason == d.reason

    def test_value_rules_round_trip(self):
        data = datalayer.load_decisions()
        yes, no, units = datalayer.build_value_rules(data)
        assert set(yes) == set(engine.YES)
        assert set(no) == set(engine.NO)
        assert units == engine.VALUE_UNITS

    def test_legacy_notes_round_trip(self):
        ids, notes = datalayer.build_legacy_notes(datalayer.load_decisions())
        assert list(ids) == list(engine.LEGACY_EXTERNAL_IDS)
        assert notes == engine.LEGACY_NOTES

    def test_engine_exposes_the_decision_data(self):
        assert isinstance(engine.decision_data(), datalayer.YugMappingData)
        assert engine.DATA is engine.decision_data()

    def test_data_files_are_json_not_python(self):
        assert os.path.isfile(datalayer.ATTRIBUTE_DECISIONS_FILE)
        assert os.path.isfile(datalayer.VALUE_DECISIONS_FILE)
        assert datalayer.ATTRIBUTE_DECISIONS_FILE.endswith(".json")
        assert datalayer.VALUE_DECISIONS_FILE.endswith(".json")


class TestValueDecisions:
    """Value decisions are recorded by identity, never by a supplier row id."""

    def test_real_warranty_decisions_load(self):
        data = datalayer.load_decisions()
        assert "warranty" in data.value_decisions
        w = data.value_decisions["warranty"]
        assert w.internal_attribute_id == 643
        assert w.yug_attribute_name == "Гарантійний термін"
        assert len(w.values) == 12

    def test_every_value_decision_carries_its_reason(self):
        for yug_id, vd in datalayer.load_decisions().value_decisions.items():
            for v in vd.values:
                assert v["reason"].strip(), (yug_id, v)
                assert v["kind"] in datalayer.VALUE_DECISION_KINDS

    def test_target_lookup_is_by_supplier_value(self):
        w = datalayer.load_decisions().value_decisions["warranty"]
        assert w.target_for("2 роки") == (13880, "24 місяці")
        assert w.target_for("nope") is None

    def test_arithmetically_corrected_targets_are_preserved(self):
        """The audit plan flagged 1.5 y and 7 y as wrong; keep the fixes."""
        w = datalayer.load_decisions().value_decisions["warranty"]
        assert w.target_for("1.5 роки")[0] == 13986      # 18 months, not 24
        assert w.target_for("7 років")[0] == 13987       # 84 months, not 60

    def test_no_row_id_leaks_into_a_value_decision(self, value_doc):
        """Prose may mention row ids; no decision STRUCTURE may carry one."""
        blocks = {k: v for k, v in value_doc["value_decisions"].items()
                  if k not in ("notes", "schema")}
        assert blocks
        for yug_id, body in blocks.items():
            assert not datalayer.FORBIDDEN_DECISION_KEYS.intersection(body)
            for v in body["values"]:
                assert not datalayer.FORBIDDEN_DECISION_KEYS.intersection(v)

    def test_duplicate_value_identity_is_rejected(self):
        vd = _value_decision_block()
        vd["warranty"]["values"].append(dict(vd["warranty"]["values"][0],
                                              internal_value_id=99))
        with pytest.raises(datalayer.MappingDataError, match="duplicate value"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_row_id_in_a_value_decision_is_rejected(self):
        vd = _value_decision_block()
        vd["warranty"]["supplier_attribute_id"] = 14418
        with pytest.raises(datalayer.MappingDataError, match="supplier row id"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_unknown_value_kind_is_rejected(self):
        vd = _value_decision_block()
        vd["warranty"]["values"][0]["kind"] = "WHATEVER"
        with pytest.raises(datalayer.MappingDataError, match="kind must be"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_unknown_field_in_a_value_decision_is_rejected(self):
        vd = _value_decision_block()
        vd["warranty"]["values"][0]["surprise"] = 1
        with pytest.raises(datalayer.MappingDataError, match="unknown field"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_missing_internal_value_id_is_rejected(self):
        vd = _value_decision_block()
        del vd["warranty"]["values"][0]["internal_value_id"]
        with pytest.raises(datalayer.MappingDataError, match="internal_value_id"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_bad_internal_attribute_id_is_rejected(self):
        vd = _value_decision_block()
        vd["warranty"]["internal_attribute_id"] = 0
        with pytest.raises(datalayer.MappingDataError, match="internal_attribute_id"):
            _build(_valid_attr_doc(), _with_values(vd))

    def test_absent_value_decisions_are_optional(self):
        data = _build(_valid_attr_doc(), _valid_value_doc())
        assert data.value_decisions == {}


class TestAuditMetadata:
    def test_real_decisions_carry_the_attribute_name(self):
        data = datalayer.load_decisions()
        named = [d for d in data.decisions.values() if d.yug_attribute_name]
        assert len(named) >= 400, len(named)

    def test_names_never_act_as_identity(self):
        """Two ids may share a name; they stay separate decisions."""
        data = datalayer.load_decisions()
        by_name = {}
        for d in data.decisions.values():
            if d.yug_attribute_name:
                by_name.setdefault(d.yug_attribute_name, []).append(d)
        shared = {n: v for n, v in by_name.items() if len(v) > 1}
        assert shared, "expected at least one reused name"
        for group in shared.values():
            assert len({d.yug_attribute_id for d in group}) == len(group)

    def test_usage_must_be_a_non_negative_integer(self):
        doc = _valid_attr_doc()
        doc["decisions"]["628"]["usage"] = -1
        with pytest.raises(datalayer.MappingDataError, match="usage"):
            _build(doc)

    def test_attribute_name_must_be_a_string(self):
        doc = _valid_attr_doc()
        doc["decisions"]["628"]["yug_attribute_name"] = 5
        with pytest.raises(datalayer.MappingDataError, match="yug_attribute_name"):
            _build(doc)
