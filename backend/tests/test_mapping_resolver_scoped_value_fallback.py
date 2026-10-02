"""Scoped value-text fallback in MappingResolver (ERC P0 audit).

A value external-ID that does not resolve used to return ATTR_UNKNOWN_VALUE
immediately, even when a correct mapping already existed for the SAME supplier
attribute under the same (normalised) value text.  The fallback added here is
deliberately narrow:

  * ID-first is unchanged - a resolved ID mapping always wins;
  * the fallback is scoped to ONE supplier_attribute_id, so a value can never
    borrow a mapping belonging to a different supplier attribute (this is what
    keeps the overloaded ERC names "Тип"/"Живлення"/"Висота" safe);
  * the comparison uses the project's existing normalisation for supplier value
    text (strip only) - no case folding, no unit/punctuation removal, no fuzzy
    or substring matching;
  * an ambiguous scope (more than one distinct target) stays UNKNOWN_VALUE.
"""
from app.imports.attribute_processor import (
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)
from app.imports.mapping_resolver import MappingResolver


def _resolver(**inject) -> MappingResolver:
    r = object.__new__(MappingResolver)
    r.supplier_code = inject.get("supplier_code", "erc")
    r.attrs = inject.get("attrs", {})
    r.values = inject.get("values", {})
    r.cats = inject.get("cats", {})
    r.attrs_by_ext = inject.get("attrs_by_ext", {})
    r.values_by_ext = inject.get("values_by_ext", {})
    r.cats_by_ext = inject.get("cats_by_ext", {})
    r._values_by_sa_text = inject.get("values_by_sa_text", {})
    r._ambiguous_attrs = frozenset()
    r._ambiguous_values = inject.get("ambiguous_values", frozenset())
    return r


# ===================== 1. ID-first must be untouched ========================

def test_id_mapping_is_used_and_wins_over_any_text_entry():
    """A resolved value ID must never be overridden by a text entry."""
    r = _resolver(
        attrs_by_ext={"456": {"sa_id": 1, "active": True, "internal_name": "Колір"}},
        values_by_ext={(1, "789"): {"active": True, "value_name": "Чорний"}},
        values_by_sa_text={(1, "black"): [{"active": True, "value_name": "Білий"}]},
    )
    assert r.process_attribute(
        "Колір", "black",
        supplier_attr_external_id="456", supplier_value_external_id="789",
    ) == ("Колір", "Чорний")


# ===================== 2. Scoped fallback on ID miss =======================

def test_id_miss_falls_back_to_text_within_the_same_supplier_attribute():
    """The defect: a correct mapping already exists under the same sa_id."""
    r = _resolver(
        attrs_by_ext={"12304": {"sa_id": 77, "active": True, "internal_name": "Колір"}},
        values_by_ext={},
        values_by_sa_text={(77, "білий"): [{"active": True, "value_name": "Білий"}]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="12304",
        supplier_value_external_id="119923",  # different ERC value id, same text
    ) == ("Колір", "Білий")


def test_fallback_normalisation_is_strip_only():
    """Whitespace is stripped; case is NOT folded."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Матеріал"}},
        values_by_sa_text={(5, "пластик"): [{"active": True, "value_name": "Пластик"}]},
    )
    assert r.process_attribute(
        "Матеріал", "  пластик  ",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ("Матеріал", "Пластик")
    assert r.process_attribute(
        "Матеріал", "Пластик",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_VALUE


def test_fallback_does_not_strip_units_or_punctuation():
    """No unit/punctuation normalisation: '1.3 кг' != '1.3'."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Вага"}},
        values_by_sa_text={(5, "1.3"): [{"active": True, "value_name": "1.3"}]},
    )
    assert r.process_attribute(
        "Вага", "1.3 кг",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_VALUE
# ===================== 3. Cross-attribute isolation ========================

def test_text_mapping_from_another_supplier_attribute_is_not_used():
    """Same text, different sa_id -> must NOT be borrowed."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_ext={},
        values_by_sa_text={(9, "білий"): [{"active": True, "value_name": "Білий"}]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_VALUE


def test_unsafe_name_type_gets_no_cross_attribute_fallback():
    """ERC "Тип" maps to 7 different internal attributes.

    Two distinct Тип supplier attributes share the value text "кабель" but
    target different internal attributes; neither may borrow from the other.
    """
    r = _resolver(
        attrs_by_ext={
            "10015": {"sa_id": 10, "active": True, "internal_name": "Тип пристрою"},
            "10023": {"sa_id": 20, "active": True, "internal_name": "Тип посуду"},
        },
        values_by_ext={},
        values_by_sa_text={(20, "кабель"): [{"active": True, "value_name": "Каструля"}]},
    )
    assert r.process_attribute(
        "Тип", "кабель",
        supplier_attr_external_id="10015", supplier_value_external_id="555",
    ) == ATTR_UNKNOWN_VALUE
    assert r.process_attribute(
        "Тип", "кабель",
        supplier_attr_external_id="10023", supplier_value_external_id="555",
    ) == ("Тип посуду", "Каструля")


# ===================== 4. Ambiguity protection ============================

def test_ambiguous_text_inside_one_supplier_attribute_is_not_used():
    """Two distinct targets under the same sa_id+text -> never guess."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_sa_text={(5, "білий"): [
            {"active": True, "value_name": "Білий"},
            {"active": True, "value_name": "Білий (RAL 9003)"},
        ]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_VALUE


def test_duplicate_rows_pointing_at_the_same_target_are_not_ambiguous():
    """Two source rows -> one internal target is unambiguous."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_sa_text={(5, "білий"): [
            {"active": True, "value_name": "Білий"},
            {"active": True, "value_name": "Білий"},
        ]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ("Колір", "Білий")


# ===================== 5. No ID and no text ===============================

def test_no_id_and_no_text_returns_unknown_value():
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_ext={}, values_by_sa_text={},
    )
    assert r.process_attribute(
        "Колір", "фіолетовий",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_VALUE

# ===================== 6. No regressions =================================

def test_resolved_id_set_values_are_unchanged():
    """The already-mapped ID path keeps producing identical results."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_ext={(5, "v1"): {"active": True, "value_name": "Білий"},
                       (5, "v2"): {"active": True, "value_name": "Чорний"}},
        values_by_sa_text={(5, "v1-текст"): [{"active": True, "value_name": "НЕ ЦЬОГО"}]},
    )
    assert r.process_attribute(
        "Колір", "x", supplier_attr_external_id="1", supplier_value_external_id="v1",
    ) == ("Колір", "Білий")
    assert r.process_attribute(
        "Колір", "y", supplier_attr_external_id="1", supplier_value_external_id="v2",
    ) == ("Колір", "Чорний")


def test_name_based_path_without_any_external_id_is_unchanged():
    """IT-Link style (no IDs) keeps using the supplier_name + value index."""
    r = _resolver(
        supplier_code="itlink",
        attrs={"Колір": {"sa_id": 3, "active": True, "internal_name": "Колір"}},
        values={("Колір", "серебр."): {"active": True, "value_name": "Сріблястий"}},
    )
    assert r.process_attribute("Колір", "серебр.") == ("Колір", "Сріблястий")


def test_ambiguous_name_key_still_blocks_the_global_name_path():
    """The pre-existing ambiguity guard is untouched."""
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values={("Колір", "білий"): {"active": True, "value_name": "Білий"}},
        ambiguous_values=frozenset({("Колір", "білий")}),
    )
    assert r.process_attribute(
        "Колір", "білий", supplier_attr_external_id="1",
    ) == ATTR_UNKNOWN_VALUE


def test_attribute_id_miss_still_reports_unknown_name():
    """The value fallback must not mask an unmapped ATTRIBUTE."""
    r = _resolver(
        attrs_by_ext={},
        values_by_sa_text={(5, "білий"): [{"active": True, "value_name": "Білий"}]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="404", supplier_value_external_id="999",
    ) == ATTR_UNKNOWN_NAME

def test_scoped_fallback_respects_inactive_mappings():
    r = _resolver(
        attrs_by_ext={"1": {"sa_id": 5, "active": True, "internal_name": "Колір"}},
        values_by_sa_text={(5, "білий"): [{"active": False, "value_name": "Білий"}]},
    )
    assert r.process_attribute(
        "Колір", "білий",
        supplier_attr_external_id="1", supplier_value_external_id="999",
    ) == ATTR_SKIP