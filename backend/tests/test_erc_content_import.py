"""Tests for the ERC content importer: parsing, mapping and persistence safety.

The parsing and resolution tests are pure unit tests with no database and no
network.  The persistence tests use a recording cursor so the *scoping* of the
delete can be asserted without touching any real table.
"""
import pytest

from app.imports import erc_content_import as eci
from app.imports.attribute_processor import (
    ATTR_SKIP,
    ATTR_UNKNOWN_NAME,
    ATTR_UNKNOWN_VALUE,
)


# --------------------------------------------------------------- fixtures
def _set_item(item_id, title, **extra):
    base = {"id": item_id, "title": title, "primary": True}
    base.update(extra)
    return base


def _ware(groups):
    return {"id": 1, "sku": [{"code": "0-10-232"}], "groups": groups}


# ================================= parsing ==================================

def test_parse_extracts_attribute_id_name_type_and_value_ids():
    ware = _ware([{"id": 38, "title": "Основні", "items": [
        _set_item(10138, "Довжина леза", type="TYPE_SET",
                  values=[{"id": 142516, "value": "92 мм"}]),
    ]}])
    attrs = eci.parse_ware_attributes(ware)
    assert len(attrs) == 1
    attribute = attrs[0]
    assert attribute.external_id == "10138"
    assert attribute.name == "Довжина леза"
    assert attribute.type == "TYPE_SET"
    assert attribute.values[0].external_id == "142516"
    assert attribute.values[0].text == "92 мм"


def test_parse_keeps_every_value_of_a_multiple_value_set():
    ware = _ware([{"id": 38, "items": [
        _set_item(10140, "Додатково", type="TYPE_SET", values=[
            {"id": 1, "value": "a"}, {"id": 2, "value": "b"},
            {"id": 3, "value": "c"},
        ]),
    ]}])
    values = eci.parse_ware_attributes(ware)[0].values
    assert [v.external_id for v in values] == ["1", "2", "3"]
    assert [v.text for v in values] == ["a", "b", "c"]


def test_parse_float_uses_the_published_format_template():
    ware = _ware([{"id": 38, "items": [
        _set_item(186, "Радіус дії", type="TYPE_FLOAT", value=300,
                  help=None, format="%s м"),
    ]}])
    attribute = eci.parse_ware_attributes(ware)[0]
    assert attribute.values[0].text == "300 м"
    # A scalar type publishes no value id.
    assert attribute.values[0].external_id is None


def test_parse_boolean_renders_ukrainian_flag():
    on = _ware([{"id": 38, "items": [
        _set_item(194, "Підсвічування", type="TYPE_BOOLEAN", value=1)]}])
    off = _ware([{"id": 38, "items": [
        _set_item(194, "Підсвічування", type="TYPE_BOOLEAN", value=0)]}])
    assert eci.parse_ware_attributes(on)[0].values[0].text == "Так"
    assert eci.parse_ware_attributes(off)[0].values[0].text == "Ні"


def test_parse_string_is_preserved_verbatim():
    ware = _ware([{"id": 38, "items": [
        _set_item(744, "Габарити", type="TYPE_STRING", value="86x150x140 мм")]}])
    assert eci.parse_ware_attributes(ware)[0].values[0].text == "86x150x140 мм"


def test_parse_survives_malformed_format_template():
    ware = _ware([{"id": 38, "items": [
        _set_item(1, "X", type="TYPE_FLOAT", value=5, format="%d %s %s %s"),
    ]}])
    # Falls back to the raw value instead of raising.
    assert eci.parse_ware_attributes(ware)[0].values[0].text == "5"


def test_parse_skips_items_without_id_or_title():
    ware = _ware([{"id": 38, "items": [
        {"id": None, "title": "Без id", "type": "TYPE_SET", "values": []},
        {"id": 5, "title": "", "type": "TYPE_SET", "values": []},
        _set_item(7, "Газова", type="TYPE_BOOLEAN", value=1),
    ]}])
    attrs = eci.parse_ware_attributes(ware)
    assert [a.external_id for a in attrs] == ["7"]


def test_parse_keeps_attribute_with_empty_values():
    ware = _ware([{"id": 38, "items": [
        _set_item(9, "Порожній", type="TYPE_SET", values=[])]}])
    attribute = eci.parse_ware_attributes(ware)[0]
    assert attribute.external_id == "9"
    assert attribute.values == []


def test_parse_ignores_non_dict_and_missing_groups():
    assert eci.parse_ware_attributes({}) == []
    assert eci.parse_ware_attributes({"groups": "nope"}) == []
    assert eci.parse_ware_attributes({"groups": [None, {"items": "x"}]}) == []
    assert eci.parse_ware_attributes("not-a-dict") == []


def test_parse_flattens_multiple_groups_and_ignores_group_identity():
    ware = _ware([
        {"id": 38, "title": "Основні", "items": [
            _set_item(1, "A", type="TYPE_BOOLEAN", value=1)]},
        {"id": 691, "title": "Технічні", "items": [
            _set_item(2, "B", type="TYPE_BOOLEAN", value=1)]},
    ])
    assert [a.external_id for a in eci.parse_ware_attributes(ware)] == ["1", "2"]


def test_ware_skus_reads_the_sku_array():
    assert eci.ware_skus({"sku": [{"code": "A"}, {"code": "B"}, {"code": "A"}]}) \
        == ["A", "B"]
    assert eci.ware_skus({"sku": "LEGACY"}) == ["LEGACY"]
    assert eci.ware_skus({}) == []


def test_ware_images_deduplicates_and_keeps_absolute_urls():
    ware = {"image": "https://erc.ua/a.jpg",
            "images": [{"src": "https://erc.ua/b.jpg"},
                       {"src": "https://erc.ua/a.jpg"},
                       {"src": "not-a-url"}]}
    assert eci.ware_images(ware) == ["https://erc.ua/a.jpg",
                                      "https://erc.ua/b.jpg"]


def test_ware_description_returns_short_and_full():
    short, full = eci.ware_description({"description": "Короткий",
                                        "descriptionFull": "<p>Повний</p>"})
    assert short == "Короткий"
    assert full == "<p>Повний</p>"
    assert eci.ware_description({}) == ("", "")
# ================================= mapping ==================================
class StubResolver:
    """Stands in for ``MappingResolver``; records what it was asked."""

    def __init__(self, mapping=None, default=ATTR_UNKNOWN_NAME):
        self.mapping = mapping or {}
        self.default = default
        self.calls = []

    def process_attribute(self, name, value, category_id=None,
                          supplier_attr_external_id=None,
                          supplier_value_external_id=None):
        self.calls.append({
            "name": name, "value": value, "category_id": category_id,
            "attr_external_id": supplier_attr_external_id,
            "value_external_id": supplier_value_external_id,
        })
        return self.mapping.get(
            (supplier_attr_external_id, supplier_value_external_id), self.default
        )


def _index(attributes=None, values=None):
    index = eci.InternalCatalogIndex()
    index.attributes = {eci.normalize_value_text(k): v
                        for k, v in (attributes or {}).items()}
    index.values = {(k[0], eci.normalize_value_text(k[1])): v
                    for k, v in (values or {}).items()}
    return index


def _attr(external_id, name, *values):
    return eci.ERCContentAttribute(
        external_id=external_id, name=name,
        values=[eci.ERCContentValue(external_id=v[0], text=v[1]) for v in values],
    )


def test_resolve_uses_attribute_id_first_and_value_id():
    resolver = StubResolver({("10138", "142516"): ("Довжина леза", "92 мм")})
    index = _index({"Довжина леза": 55},
                   {(55, "92 мм"): 900})
    resolved = eci.resolve_ware(
        [_attr("10138", "Довжина леза", ("142516", "92 мм"))], 7, resolver, index)
    assert resolved.rows[0].attribute_id == 55
    assert resolved.rows[0].attribute_value_id == 900
    assert resolved.rows[0].value_text == "92 мм"
    # The ERC ids reached the resolver, not just the names.
    assert resolver.calls[0]["attr_external_id"] == "10138"
    assert resolver.calls[0]["value_external_id"] == "142516"


def test_resolve_passes_none_value_id_for_scalar_types():
    resolver = StubResolver({("10141", None): ("Кількість", "1 шт")})
    index = _index({"Кількість": 60})
    resolved = eci.resolve_ware(
        [_attr("10141", "Кількість", (None, "1 шт"))], 7, resolver, index)
    assert resolved.rows[0].attribute_id == 60
    assert resolver.calls[0]["value_external_id"] is None


def test_resolve_forwards_category_scope_to_the_resolver():
    resolver = StubResolver({("1", "1"): ("A", "v")})
    index = _index({"A": 1}, {(1, "v"): 2})
    eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver, index,
                     internal_category_id=42)
    assert resolver.calls[0]["category_id"] == 42


def test_resolve_reports_unmapped_and_skips():
    resolver = StubResolver(default=ATTR_UNKNOWN_NAME)
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver,
                                _index())
    assert resolved.rows == []
    assert resolved.attributes_skipped == 1


def test_resolve_reports_value_unmapped():
    resolver = StubResolver(default=ATTR_UNKNOWN_VALUE)
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver,
                                _index())
    assert resolved.rows == []
    assert resolved.values_unmapped == 1


def test_resolve_skips_disabled_mapping():
    resolver = StubResolver(default=ATTR_SKIP)
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver,
                                _index())
    assert resolved.rows == []
    assert resolved.attributes_skipped == 1


def test_resolve_never_creates_a_missing_internal_attribute():
    # The mapping resolves, but the catalog has no such attribute row.
    resolver = StubResolver({("1", "1"): ("Новий атрибут", "v")})
    index = _index({"Інший": 3})
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver, index)
    assert resolved.rows == []
    assert resolved.attributes_unmapped == 1
    # Nothing was added to the index either.
    assert "новий атрибут" not in index.attributes


def test_resolve_is_deduplicated_per_product():
    resolver = StubResolver({("1", "1"): ("A", "v")})
    index = _index({"A": 1}, {(1, "v"): 2})
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v")),
                                  _attr("1", "A", ("1", "v"))],
                                 7, resolver, index)
    assert len(resolved.rows) == 1


def test_resolve_keeps_distinct_values_of_one_attribute():
    resolver = StubResolver({("1", "10"): ("A", "200 Мп"),
                             ("1", "11"): ("A", "10 Мп")})
    index = _index({"A": 1}, {(1, "200 Мп"): 20, (1, "10 Мп"): 21})
    resolved = eci.resolve_ware([_attr("1", "A", ("10", "200 Мп"),
                                        ("11", "10 Мп"))],
                                 7, resolver, index)
    assert len(resolved.rows) == 2


def test_resolve_attribute_without_values_writes_nothing():
    resolver = StubResolver()
    resolved = eci.resolve_ware(
        [eci.ERCContentAttribute(external_id="1", name="A", values=[])], 7,
        resolver, _index())
    assert resolved.rows == []
    assert resolver.calls == []


# ============================= persistence ==================================
class RecordingCursor:
    """Captures the SQL a persistence helper issues, without a database."""

    def __init__(self):
        self.statements = []
        self.params = []

    def execute(self, sql, params=None):
        self.statements.append(" ".join(sql.split()))
        self.params.append(params)

    def deleted_attribute_ids(self):
        """Return the attribute ids of every scoped DELETE, if any."""
        out = []
        for sql, params in zip(self.statements, self.params):
            if sql.startswith("DELETE FROM product_attributes"):
                out.append(params[1])
        return out


def _row(attribute_id, value_id, text):
    return eci.ResolvedRow(attribute_id=attribute_id,
                           attribute_value_id=value_id, value_text=text)


def test_write_deletes_only_the_attributes_it_owns():
    cur = RecordingCursor()
    eci.write_product_content(cur, 42, [_row(10, 100, "a"), _row(11, 101, "b")])
    deleted = cur.deleted_attribute_ids()
    assert deleted == [[10, 11]]
    # The product id is always bound alongside the attribute scope.
    assert cur.params[0][0] == 42


def test_write_never_issues_a_blanket_product_delete():
    cur = RecordingCursor()
    eci.write_product_content(cur, 42, [_row(10, 100, "a")])
    for sql in cur.statements:
        if sql.startswith("DELETE"):
            assert "attribute_id = ANY" in sql, sql
            assert "product_id=%s AND" in sql.replace("product_id = %s AND",
                                                      "product_id=%s AND"), sql


def test_write_with_no_rows_deletes_nothing():
    cur = RecordingCursor()
    assert eci.write_product_content(cur, 42, []) == 0
    assert cur.statements == []


def test_write_is_idempotent_for_repeated_rows():
    cur = RecordingCursor()
    rows = [_row(10, 100, "a")]
    eci.write_product_content(cur, 42, rows)
    eci.write_product_content(cur, 42, rows)
    # Both passes delete then re-insert the same scoped set.
    assert cur.deleted_attribute_ids() == [[10], [10]]
    assert sum(1 for sql in cur.statements if sql.startswith("INSERT")) == 2


def test_write_deduplicates_attribute_ids_in_the_delete():
    cur = RecordingCursor()
    eci.write_product_content(cur, 42, [_row(10, 100, "a"), _row(10, 101, "b")])
    assert cur.deleted_attribute_ids() == [[10]]


def test_write_uses_on_conflict_to_survive_the_partial_unique_indexes():
    cur = RecordingCursor()
    eci.write_product_content(cur, 42, [_row(10, 100, "a")])
    inserts = [sql for sql in cur.statements if sql.startswith("INSERT")]
    assert len(inserts) == 1
    assert "ON CONFLICT DO NOTHING" in inserts[0]


# ============================== dictionary ==================================
class StubSync:
    def __init__(self):
        self.attributes = []
        self.values = []

    def sync_attribute(self, external_id, name):
        self.attributes.append((external_id, name))
        return 1000 + int(external_id)

    def sync_value(self, supplier_attribute_id, external_id, value):
        self.values.append((supplier_attribute_id, external_id, value))
        return len(self.values)


def test_dictionary_sync_registers_attribute_and_value_ids():
    sync = StubSync()
    ware = _ware([{"id": 38, "items": [
        _set_item(10138, "Довжина леза", type="TYPE_SET",
                  values=[{"id": 142516, "value": "92 мм"}]),
        _set_item(10141, "Кількість", type="TYPE_FLOAT", value=1,
                  format="%s шт"),
    ]}])
    attributes, values = eci.sync_supplier_dictionary(sync, [ware])
    assert attributes == 2
    assert ("10138", "Довжина леза") in sync.attributes
    # A scalar value carries no id and is stored as text only.
    assert (1000 + 10141, None, "1 шт") in sync.values
    assert (1000 + 10138, "142516", "92 мм") in sync.values
    assert values == 2


def test_dictionary_sync_registers_each_attribute_once_per_pass():
    sync = StubSync()
    ware = _ware([{"id": 38, "items": [
        _set_item(1, "A", type="TYPE_BOOLEAN", value=1),
        _set_item(1, "A", type="TYPE_BOOLEAN", value=1),
    ]}])
    attributes, _values = eci.sync_supplier_dictionary(sync, [ware])
    assert attributes == 1
    assert sync.attributes == [("1", "A")]
def test_dry_run_never_touches_the_supplier_dictionary():
    """SupplierDictSync commits on its OWN connection.

    It is therefore not covered by ``import_content``'s rollback, so a dry run
    must skip it entirely or it would leave real ``supplier_attributes`` rows
    behind while reporting that nothing was written.
    """
    import inspect

    source = inspect.getsource(eci.import_content)
    assert "sync_dictionary and not dry_run" in source


def test_resolve_falls_back_to_value_text_when_internal_value_absent():
    resolver = StubResolver({("1", "1"): ("A", "v")})
    index = _index({"A": 1})  # no matching attribute_values row
    resolved = eci.resolve_ware([_attr("1", "A", ("1", "v"))], 7, resolver, index)
    assert resolved.rows[0].attribute_id == 1
    assert resolved.rows[0].attribute_value_id is None
    assert resolved.rows[0].value_text == "v"


def test_normalize_value_text_is_case_and_space_insensitive():
    assert eci.normalize_value_text("  92 ММ ") == "92 мм"