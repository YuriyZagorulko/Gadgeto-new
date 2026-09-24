"""Regression tests for the approved IT-Link ``Додатково`` mapping path."""
import xml.etree.ElementTree as ET

import psycopg2

from app.api.admin.mappings import _mapping_conflict_target
from app.channels.mapping_resolver import ChannelMappingResolver
from app.channels.rozetka.payload import build_create_payload
from app.channels.validation import _would_produce_empty_params
from app.imports.attribute_processor import ATTR_UNKNOWN_NAME
from app.imports.itlink import ITLinkImporter
from app.imports.mapping_resolver import MappingResolver

_INTERNAL_ATTR_ID = 614
_EXTERNAL_ATTR_ID = 233676
_EXTERNAL_CATEGORY_ID = "80073"


def _supplier_resolver():
    r = object.__new__(MappingResolver)
    r.supplier_code = "itlink"
    r.attrs = {
        ("Додатково", 43): {
            "sa_id": 14424,
            "active": True,
            "internal_name": "Додаткові дані",
            "category_id": 43,
        }
    }
    r.values = {
        ("Додатково", "алюминий"): {
            "active": True,
            "value_name": "алюминий",
            "sa_id": 14424,
        }
    }
    r.attrs_by_ext = {}
    r.values_by_ext = {}
    r.cats = {}
    r.cats_by_ext = {}
    return r


def test_dodatkovo_resolves_to_existing_internal_attribute():
    result = _supplier_resolver().process_attribute(
        "Додатково", "алюминий", category_id=43
    )
    assert result == ("Додаткові дані", "алюминий")


def test_dodatkovo_mapping_is_supplier_scoped():
    itlink = _supplier_resolver()
    other = object.__new__(MappingResolver)
    other.supplier_code = "dclink"
    other.attrs = {}
    other.values = {}
    other.attrs_by_ext = {}
    other.values_by_ext = {}
    other.cats = {}
    other.cats_by_ext = {}
    assert itlink.process_attribute("Додатково", "алюминий", category_id=43) is not None
    assert other.process_attribute("Додатково", "алюминий", category_id=43) == ATTR_UNKNOWN_NAME


def test_dodatkovo_param_reaches_normalized_product_attributes(monkeypatch):
    import app.imports.itlink as itlink_module

    monkeypatch.setattr(
        itlink_module,
        "process_attribute",
        lambda name, value, category_id=None: (
            ("Додаткові дані", value) if name == "Додатково" else (name, value)
        ),
    )
    monkeypatch.setattr(itlink_module, "calculate_price", lambda *a, **k: 100)
    monkeypatch.setattr(itlink_module, "calculate_old_price", lambda *a, **k: None)
    monkeypatch.setattr(itlink_module, "find_markup_multiplier", lambda *a, **k: 1.0)
    monkeypatch.setattr(
        itlink_module,
        "generate_product_seo",
        lambda *a, **k: {"seo_title": "", "seo_description": "", "focus_keyphrase": ""},
    )
    monkeypatch.setattr(
        psycopg2,
        "connect",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("DB access")),
    )

    class CategoryResolver:
        def resolve_category(self, external_id=None):
            return "Адаптери"

    xml = """<yml_catalog><shop><categories>
      <category id="cat">Адаптери</category>
    </categories><offers><offer available="true">
      <vendorCode>DODATKOVO-TEST</vendorCode>
      <name>Test adapter</name><vendor>STLab</vendor><price>100</price>
      <rrp>0</rrp><currencyId>UAH</currencyId><categoryId>cat</categoryId>
      <param name="Додатково">алюминий</param>
    </offer></offers></shop></yml_catalog>"""
    products = list(ITLinkImporter(
        feed_path="unused", resolver=CategoryResolver()
    ).parse_offers(ET.ElementTree(ET.fromstring(xml))))

    assert len(products) == 1
    assert dict(products[0].attributes) == {"Додаткові дані": "алюминий"}
    assert products[0].in_stock is True


def test_dodatkovo_channel_mapping_is_category_scoped():
    resolver = object.__new__(ChannelMappingResolver)
    resolver._attrs = {
        (_INTERNAL_ATTR_ID, _EXTERNAL_CATEGORY_ID): {
            "external_attribute_id": str(_EXTERNAL_ATTR_ID),
            "external_attribute_name": "Додаткові характеристики",
        }
    }
    assert resolver.resolve_attribute(
        _INTERNAL_ATTR_ID, _EXTERNAL_CATEGORY_ID
    )["external_attribute_id"] == str(_EXTERNAL_ATTR_ID)
    assert resolver.resolve_attribute(_INTERNAL_ATTR_ID, "80099") is None


def test_dodatkovo_payload_uses_233676_textarea():
    transformed = {
        "title": "Test adapter",
        "description": "Description",
        "price": 100,
        "images": [{"url": "https://example.test/image.jpg"}],
        "category": {"external_id": 80073},
        "product_status": "PUBLISHED",
        "stock_status": "in_stock",
        "stock_qty": 0,
        "brand": "STLab",
        "producer_title": "STLab",
        "attributes": [{
            "external_attribute_id": str(_EXTERNAL_ATTR_ID),
            "external_attribute_name": "Додаткові характеристики",
            "value": "алюминий",
        }],
    }
    specs = {
        str(_EXTERNAL_ATTR_ID): {
            "type": "TextArea",
            "name": "Додаткові характеристики",
        }
    }
    payload, _warnings = build_create_payload(transformed, specs)
    assert payload["params"] == [{
        "id": _EXTERNAL_ATTR_ID,
        "title": "Додаткові характеристики",
        "type": "TextArea",
        "value": "алюминий",
    }]
    assert all("stock_quantity" not in param for param in payload["params"])
    assert payload["producer"]["title"] == "STLab"
    assert payload["stock_quantity"] == 10


class _EmptyCursor:
    def execute(self, *args, **kwargs):
        pass

    def fetchall(self):
        return []


def test_bt50_without_dodatkovo_remains_empty_params():
    class Resolver:
        def resolve_attribute(self, attribute_id, external_category_id=None):
            return None

        def resolve_value(self, value_id, external_category_id=None):
            return None

        def resolve_value_by_text(self, attribute_id, value_text, external_category_id=None):
            return None

    assert _would_produce_empty_params(
        _EmptyCursor(), 1, _EXTERNAL_CATEGORY_ID, Resolver(),
        {"attributes": [{"attribute_id": 353, "value_text": "STLab"}]},
    )


def test_attribute_mapping_crud_uses_real_category_scoped_conflict_key():
    assert _mapping_conflict_target("attributes", "supplier_attribute_id") == (
        "supplier_attribute_id, category_id"
    )
    assert _mapping_conflict_target("values", "supplier_attribute_value_id") == (
        "supplier_attribute_value_id"
    )



# ---------------------------------------------------------------------------
# Individually approved IT-Link mappings created through the admin CRUD path.
# These tests document the exact category/value contracts; they do not touch
# the live catalog or import/export jobs.
# ---------------------------------------------------------------------------

_APPROVED = {
    "Типорозмір": {
        "source_category": 25, "source_value": "FullTower",
        "internal_attribute": "Форм-фактор корпусу", "internal_value": "Full Tower",
        "external_category": "80090", "external_attribute": "21393",
        "param_type": "ComboBox", "external_value_id": "4506", "external_value": "Fulltower",
    },
    "Матеріал радіатора": {
        "source_category": 26, "source_value": "алюм.",
        "internal_attribute": "Матеріал радіатора", "internal_value": "алюм.",
        "external_category": "80099", "external_attribute": "21445",
        "param_type": "TextInput",
    },
    "Габариты": {
        "source_category": 11, "source_value": "140*150*85",
        "internal_attribute": "Розміри", "internal_value": "140*150*85",
        "external_category": "80086", "external_attribute": "20926",
        "param_type": "TextInput",
    },
    "Габарити (Д*Ш*В)": {
        "source_category": 25, "source_value": "323*135*190",
        "internal_attribute": "Розміри", "internal_value": "323*135*190",
        "external_category": "80090", "external_attribute": "21403",
        "param_type": "TextInput",
    },
    "Тип": {
        "source_category": 22, "source_value": "док-станция",
        "internal_attribute": "Тип пристрою", "internal_value": "док-станція",
        "external_category": "4670711", "external_attribute": "236471",
        "param_type": "ComboBox", "external_value_id": "3611341", "external_value": "Док-станції",
    },
    "Живлення": {
        "source_category": 22, "source_value": "живиться від USB",
        "internal_attribute": "Тип живлення", "internal_value": "від USB",
        "external_category": "4670711", "external_attribute": "236406",
        "param_type": "TextArea",
    },
}

_SKIPPED = {
    "Тип підшипника": "HB has no exact Rozetka enum; historical supplier mapping is ambiguous",
    "Призначення вентилятора": "Rozetka 21439 is absent from source category 80180",
    "Колір": "hubs/category-readers use the distinct source name Цвет, not Колір",
    "Інтерфейс підключення": "compound USB generation + Type-C values cannot map 1:1 to one List value",
}


def _approved_supplier_resolver(name, spec):
    resolver = object.__new__(MappingResolver)
    resolver.supplier_code = "itlink"
    resolver.attrs = {
        (name, spec["source_category"]): {
            "sa_id": 1, "active": True,
            "internal_name": spec["internal_attribute"],
            "category_id": spec["source_category"],
        }
    }
    resolver.values = {
        (name, spec["source_value"]): {
            "active": True, "value_name": spec["internal_value"], "sa_id": 1,
        }
    }
    resolver.attrs_by_ext = {}
    resolver.values_by_ext = {}
    resolver.cats = {}
    resolver.cats_by_ext = {}
    return resolver


def _assert_approved_mapping(name):
    spec = _APPROVED[name]
    resolver = _approved_supplier_resolver(name, spec)
    assert resolver.process_attribute(
        name, spec["source_value"], category_id=spec["source_category"]
    ) == (spec["internal_attribute"], spec["internal_value"])

    channel = object.__new__(ChannelMappingResolver)
    channel._attrs = {
        (1, spec["external_category"]): {
            "external_attribute_id": spec["external_attribute"],
            "external_attribute_name": name,
        }
    }
    assert channel.resolve_attribute(1, spec["external_category"])[
        "external_attribute_id"
    ] == spec["external_attribute"]
    assert channel.resolve_attribute(1, "999999") is None

    transformed = {
        "title": "Test product", "description": "Description", "price": 100,
        "images": [{"url": "https://example.test/image.jpg"}],
        "category": {"external_id": int(spec["external_category"])},
        "product_status": "PUBLISHED", "stock_status": "in_stock", "stock_qty": 0,
        "brand": "Test Brand", "producer_title": "Test Brand",
        "attributes": [{
            "external_attribute_id": spec["external_attribute"],
            "external_attribute_name": name,
            "value": spec.get("external_value", spec["internal_value"]),
            **({"external_value_id": spec["external_value_id"]}
               if spec.get("external_value_id") else {}),
        }],
    }
    payload, _warnings = build_create_payload(
        transformed,
        {spec["external_attribute"]: {"type": spec["param_type"], "name": name}},
    )
    expected_value = spec["internal_value"]
    if spec.get("external_value_id"):
        expected_value = [{
            "id": int(spec["external_value_id"]),
            "value": spec.get("external_value", spec["internal_value"]),
        }]
    assert payload["params"] == [{
        "id": int(spec["external_attribute"]),
        "title": name,
        "type": spec["param_type"],
        "value": expected_value,
    }]
    assert all("stock_quantity" not in param for param in payload["params"])
    assert payload["producer"]["title"] == "Test Brand"


def test_approved_itlink_tip_rozmiru_mapping():
    _assert_approved_mapping("Типорозмір")


def test_approved_itlink_radiator_material_mapping():
    _assert_approved_mapping("Матеріал радіатора")


def test_approved_itlink_psu_dimensions_mapping():
    _assert_approved_mapping("Габариты")


def test_approved_itlink_case_dimensions_mapping():
    _assert_approved_mapping("Габарити (Д*Ш*В)")


def test_approved_itlink_drive_case_type_mapping():
    _assert_approved_mapping("Тип")


def test_approved_itlink_drive_case_power_mapping():
    _assert_approved_mapping("Живлення")


def test_one_approved_mapping_does_not_resolve_similar_skipped_attributes():
    resolver = _approved_supplier_resolver("Типорозмір", _APPROVED["Типорозмір"])
    for name in _SKIPPED:
        assert name not in resolver.attrs


def test_skipped_candidates_are_documented_without_fallback_mapping():
    assert set(_SKIPPED) == {
        "Тип підшипника", "Призначення вентилятора", "Колір",
        "Інтерфейс підключення",
    }
    assert all(reason for reason in _SKIPPED.values())

