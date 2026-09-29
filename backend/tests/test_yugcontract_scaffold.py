"""Tests for YUGCONTRACT (Юг-Контракт) supplier scaffold: client methods and importer structure.

These tests validate:
1. Importer class existence and required methods.
2. YUGContractClient creation and credential resolution.
3. JWT token generation and helper methods.
4. Attribute validation and product normalisation.
5. Price/stock parsing from raw API response shapes.

Does NOT call the real YUGCONTRACT API (no live keys needed).
"""

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from app.imports.yugcontract import (
    ATTRIBUTE_FIELDS,
    DEFAULT_EXT_COLS,
    SKU_PREFIX,
    SUPPLIER_CODE,
    YUGContractAPIError,
    YUGContractAuthError,
    YUGContractConfigError,
    YUGContractImporter,
    YUGContractClient,
    YUGContractError,
    ImportStats,
    NormalizedProduct,
    _collect_images,
    _decode_jwt_payload,
    _is_in_stock,
    _make_request_token,
    _parse_price_uah,
    _validate_attributes,
)


class TestYUGContractImporterStructure:
    def test_importer_class_exists(self):
        importer = YUGContractImporter()
        assert importer.SUPPLIER_CODE == SUPPLIER_CODE
        assert importer.SKU_PREFIX == SKU_PREFIX

    def test_importer_has_required_methods(self):
        importer = YUGContractImporter()
        assert hasattr(importer, "run")
        assert hasattr(importer, "sync_dictionaries")
        assert hasattr(importer, "download_feed")
        assert hasattr(importer, "parse_products")

    def test_importer_initialises_stats(self):
        importer = YUGContractImporter()
        assert isinstance(importer.stats, ImportStats)

    def test_importer_has_resolver_attr(self):
        importer = YUGContractImporter()
        assert hasattr(importer, "resolver")
        assert importer.resolver is None


class TestYUGContractClient:
    def test_client_creation_defaults(self):
        client = YUGContractClient()
        assert client.api_url == "https://b2b.yugcontract.ua"
        assert client.auth_url == "https://auth.yugcontract.ua"
        assert client.price_type == "regular"
        assert client.auth_token is None

    def test_client_creation_with_custom_urls(self):
        client = YUGContractClient(
            api_url="https://custom.api.ua",
            auth_url="https://custom.auth.ua",
        )
        assert client.api_url == "https://custom.api.ua"
        assert client.auth_url == "https://custom.auth.ua"

    @patch("app.imports.yugcontract.settings")
    def test_client_resolve_credentials_from_env(self, mock_settings):
        mock_settings.YUG_CONTRACT_KEY = "test-key"
        mock_settings.YUG_CONTRACT_SECRET = "test-secret"
        mock_settings.YUG_CONTRACT_API_URL = ""
        mock_settings.YUG_CONTRACT_AUTH_URL = ""
        mock_settings.YUG_CONTRACT_TYPE_PROD = ""
        client = YUGContractClient()
        user_key, secret = client._resolve_credentials()
        assert user_key == "test-key"
        assert secret == "test-secret"

    def test_client_resolve_credentials_from_args(self):
        client = YUGContractClient(user_key="arg-key", secret="arg-secret")
        user_key, secret = client._resolve_credentials()
        assert user_key == "arg-key"
        assert secret == "arg-secret"

    @patch("app.imports.yugcontract.settings")
    def test_client_resolve_credentials_missing(self, mock_settings):
        mock_settings.YUG_CONTRACT_KEY = ""
        mock_settings.YUG_CONTRACT_SECRET = ""
        client = YUGContractClient()
        with pytest.raises(YUGContractConfigError):
            client._resolve_credentials()


class TestJWTHelpers:
    def test_make_request_token_produces_three_segments(self):
        token = _make_request_token("test-key", "test-secret")
        parts = token.split(".")
        assert len(parts) == 3

    def test_make_request_token_contains_user_key(self):
        token = _make_request_token("my-user-key", "my-secret")
        payload_segment = token.split(".")[1]
        import base64
        padded = payload_segment + "=" * (-len(payload_segment) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        assert payload["user_key"] == "my-user-key"

    def test_decode_jwt_payload(self):
        token = _make_request_token("k", "s")
        payload = _decode_jwt_payload(token)
        assert "user_key" in payload
        assert "exp" in payload
        assert "iat" in payload

    def test_decode_jwt_payload_empty_on_garbage(self):
        payload = _decode_jwt_payload("garbage.not-a-token.xyz")
        assert payload == {}

    def test_request_token_expiry(self):
        before = int(time.time())
        token = _make_request_token("k", "s", ttl_seconds=180)
        payload = _decode_jwt_payload(token)
        assert payload["exp"] - payload["iat"] == 180
        assert payload["iat"] >= before - 1


class TestHelpers:
    def test_parse_price_uah_none(self):
        assert _parse_price_uah(None) == 0.0

    def test_parse_price_uah_int(self):
        assert _parse_price_uah(150) == 150.0

    def test_parse_price_uah_string(self):
        assert _parse_price_uah("199.99") == 199.99

    def test_parse_price_uah_comma(self):
        assert _parse_price_uah("199,99") == 199.99

    def test_parse_price_uah_garbage(self):
        assert _parse_price_uah("не число") == 0.0

    def test_is_in_stock_no_status(self):
        assert _is_in_stock({}) is True

    def test_is_in_stock_all_zeros(self):
        item = {"status_region_1": 0, "status_region_2": 0}
        assert _is_in_stock(item) is False

    def test_is_in_stock_one_positive(self):
        item = {"status_region_1": 0, "status_region_10": 1}
        assert _is_in_stock(item) is True

    def test_collect_images_empty(self):
        assert _collect_images({}) == []

    def test_collect_images_photo_url(self):
        item = {"photo": "https://example.com/img.jpg"}
        imgs = _collect_images(item)
        assert "https://example.com/img.jpg" in imgs

    def test_collect_images_no_duplicates(self):
        item = {"photo": "https://example.com/a.jpg,https://example.com/a.jpg"}
        imgs = _collect_images(item)
        assert len(imgs) == 1

    def test_validate_attributes_removes_empty(self):
        stats = ImportStats()
        result = _validate_attributes([("", "val"), ("name", "")], stats, "SKU-1")
        assert len(result) == 0

    def test_validate_attributes_passes_valid(self):
        stats = ImportStats()
        result = _validate_attributes([("Країна-виробник", "Україна")], stats, "SKU-1")
        assert len(result) == 1


class TestNormalizedProduct:
    def test_dataclass_defaults(self):
        p = NormalizedProduct()
        assert p.supplier == SUPPLIER_CODE
        assert p.price == 0
        assert p.in_stock is True
        assert p.images == []
        assert p.attributes == []

    def test_to_dict_roundtrip(self):
        p = NormalizedProduct(
            supplier_sku="TEST-1",
            sku="YUG-TEST-1",
            name="Тестовий товар",
            price=10000,
            in_stock=True,
        )
        d = p.to_dict()
        assert d["sku"] == "YUG-TEST-1"
        assert d["price"] == 10000
        assert d["in_stock"] is True


class TestResponseParsing:
    def test_unknown_attribute_recorded(self):
        from app.imports.attribute_processor import process_attribute, ATTR_UNKNOWN_NAME
        with patch("app.imports.attribute_processor._db_resolver", None):
            result = process_attribute("НевідомийАтрибут", "значення")
            assert result == ATTR_UNKNOWN_NAME

    def test_importer_accepts_import_type(self):
        # This exercised the LIVE YUGCONTRACT API, so it failed without
        # credentials in the environment. import_type is a pipeline-compatibility
        # argument that YUGCONTRACT ignores (it always imports everything), so
        # the contract is verified against a stubbed feed instead.
        importer = YUGContractImporter()
        importer.download_feed = lambda: {"products": [], "categories": []}
        stats = importer.run("full")
        assert stats is not None
        assert stats.status in ("COMPLETED", "COMPLETED_WITH_WARNINGS")


class TestImportStats:
    def test_has_unmapped_on_recording(self):
        stats = ImportStats()
        assert stats.has_unmapped is False
        stats.record_unmapped_category(name="Cat1", supplier_category_id="123", sku="S1")
        assert stats.has_unmapped is True

    def test_status_completed_without_errors(self):
        # ImportStats.status is the IMPORT status (COMPLETED /
        # COMPLETED_WITH_WARNINGS / FAILED). "SUCCEEDED" is a channel-run
        # status, not an import status; the assertion conflated the two.
        stats = ImportStats()
        stats.processed = 10
        assert stats.status == "COMPLETED"
