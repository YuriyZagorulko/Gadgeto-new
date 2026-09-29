"""Tests for the channel adapter interface."""

from unittest.mock import MagicMock

import pytest

from app.channels.base import (
    ChannelAdapter,
    RozetkaAdapter,
    get_adapter,
)


class TestRozetkaAdapter:
    """Verify RozetkaAdapter is a valid ChannelAdapter subclass."""

    def test_is_channel_adapter(self):
        assert issubclass(RozetkaAdapter, ChannelAdapter)

    def test_has_channel_code(self):
        assert RozetkaAdapter.channel_code == "rozetka"

    def test_can_be_instantiated(self):
        from app.channels.rozetka.api import RozetkaApiClient
        adapter = RozetkaAdapter(api_client=MagicMock(spec=(["create_item",
                                                              "get_item_details"])))
        assert isinstance(adapter, RozetkaAdapter)

    def test_has_required_methods(self):
        """Adapter must have the 5 API-specific methods."""
        adapter = RozetkaAdapter(api_client=MagicMock())
        assert hasattr(adapter, "push_product")
        assert hasattr(adapter, "update_price_stock")
        assert hasattr(adapter, "unpublish")
        assert hasattr(adapter, "fetch_listing_status")
        assert hasattr(adapter, "classify_error")

    def test_does_not_require_generic_methods(self):
        """Adapter should NOT require methods that are generic services."""
        adapter = RozetkaAdapter(api_client=MagicMock())
        # These methods live in validation.py, transformer.py, taxonomy.py
        assert not hasattr(adapter, "validate_product")
        assert not hasattr(adapter, "transform_product")
        assert not hasattr(adapter, "refresh_taxonomy")

    def test_push_product_create(self):
        """push_product('create') calls POST /items-create/create and returns
        the marketplace item id."""
        api = MagicMock()
        api.create_item.return_value = {"item_id": 131415, "sync_source_id": 199}
        adapter = RozetkaAdapter(api_client=api)
        listing = {"operation": "create", "sku": "SKU-1", "payload": {"name": "x"}}
        result = adapter.push_product(listing)
        api.create_item.assert_called_once_with({"name": "x"})
        assert result["external_id"] == "131415"
        assert result["operation"] == "create"
        assert result["created"] is True

    def test_push_product_update(self):
        """push_product('update') calls mass-update-basic-data."""
        api = MagicMock()
        api.update_items_basic_data.return_value = {"items_updated": 1}
        adapter = RozetkaAdapter(api_client=api)
        listing = {
            "operation": "update", "sku": "SKU-1", "payload": {"name": "x"},
            "external_ref": {"item_id": 111, "rz_item_id": 222},
        }
        result = adapter.push_product(listing)
        api.update_items_basic_data.assert_called_once()
        assert result["external_id"] == "222"
        assert result["operation"] == "update"

    def test_update_price_stock(self):
        api = MagicMock()
        adapter = RozetkaAdapter(api_client=api)
        listings = {
            "sku": "SKU-1", "external_ref": {"rz_item_id": 222},
            "price": 1150.0, "stock_quantity": 7,
        }
        adapter.update_price_stock(listings)
        api.mass_update_price_stock.assert_called_once()

    def test_classify_transient_timeout(self):
        adapter = RozetkaAdapter(api_client=MagicMock())
        etype, retryable = adapter.classify_error(TimeoutError("timeout"))
        assert etype == "timeout" and retryable is True

    def test_classify_auth(self):
        adapter = RozetkaAdapter(api_client=MagicMock())
        from app.channels.rozetka.client import RozetkaAuthError
        etype, retryable = adapter.classify_error(
            RozetkaAuthError("Неправильний логін"))
        assert etype == "auth" and retryable is False

# ── resolve_external_ref lifecycle ─────────────────────────────────


    def test_resolve_external_ref_with_item_id_only(self):
        """When only item_id exists (no rz_item_id yet), returns both with
        rz_item_id=None, preventing duplicate creation."""
        api = MagicMock()
        api.get_item_details.side_effect = [
            None,  # rz_item_id=179074814 → 404
            {"item_id": 179074814, "rz_item_id": None},
        ]
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "179074814"})
        assert refs == {"item_id": 179074814, "rz_item_id": None}
        assert api.get_item_details.call_count == 2
        assert api.get_item_details.call_args_list[0] == \
            ((), {"rz_item_id": 179074814})
        assert api.get_item_details.call_args_list[1] == \
            ((), {"item_id": 179074814})

    def test_resolve_external_ref_with_both_ids(self):
        """When rz_item_id becomes available, resolve_external_ref returns both."""
        api = MagicMock()
        api.get_item_details.return_value = {
            "item_id": 179074814, "rz_item_id": 123456789,
        }
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "179074814"})
        assert refs == {"item_id": 179074814, "rz_item_id": 123456789}

    def test_resolve_external_ref_unknown_id(self):
        """When neither rz_item_id nor item_id resolves, returns empty dict."""
        api = MagicMock()
        api.get_item_details.return_value = None
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "999999999"})
        assert refs == {}

    def test_resolve_external_ref_non_digit_id(self):
        """Non-numeric external_id returns empty dict without API call."""
        api = MagicMock()
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "abc"})
        assert refs == {}
        api.get_item_details.assert_not_called()

    def test_resolve_external_ref_empty_listing(self):
        """Empty listing returns empty dict without API call."""
        api = MagicMock()
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({})
        assert refs == {}
        api.get_item_details.assert_not_called()

    def test_resolve_external_ref_rz_item_id_first(self):
        """When stored external_id is an rz_item_id, the first lookup succeeds."""
        api = MagicMock()
        api.get_item_details.return_value = {
            "item_id": 100, "rz_item_id": 200,
        }
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "200"})
        assert refs == {"item_id": 100, "rz_item_id": 200}
        api.get_item_details.assert_called_once_with(rz_item_id=200)

    def test_resolve_external_ref_rz_item_id_resolved_later(self):
        """Simulate a product that had only item_id, then rz_item_id
        becomes available after moderation. The stored external_id is
        still the item_id, but the API now returns rz_item_id."""
        api = MagicMock()
        api.get_item_details.side_effect = [
            None,  # rz_item_id=179074814 → 404 (not yet assigned)
            {"item_id": 179074814, "rz_item_id": 123456789},
        ]
        adapter = RozetkaAdapter(api_client=api)
        refs = adapter.resolve_external_ref({"external_id": "179074814"})
        assert refs == {"item_id": 179074814, "rz_item_id": 123456789}

    def test_update_price_stock_requires_rz_item_id(self):
        """update_price_stock raises ValueError when rz_item_id is missing."""
        api = MagicMock()
        adapter = RozetkaAdapter(api_client=api)
        with pytest.raises(ValueError, match="rz_item_id"):
            adapter.update_price_stock({
                "sku": "SKU-1",
                "external_ref": {"item_id": 111, "rz_item_id": None},
                "price": 1000.0, "stock_quantity": 5,
            })
        api.mass_update_price_stock.assert_not_called()

    def test_update_price_stock_sends_current_price(self):
        """update_price_stock sends the exact current price, not a stale one."""
        api = MagicMock()
        adapter = RozetkaAdapter(api_client=api)
        adapter.update_price_stock({
            "sku": "SKU-1",
            "external_ref": {"rz_item_id": 222},
            "price": 2000.0,
            "stock_quantity": 5,
        })
        api.mass_update_price_stock.assert_called_once()
        items = api.mass_update_price_stock.call_args[0][0]
        assert items[0]["item_rz_id"] == 222
        assert items[0]["price"] == 2000
        assert items[0]["stock_quantity"] == 5

class TestGetAdapter:
    """Verify the adapter registry/factory."""

    def test_rozetka_resolved(self):
        adapter = get_adapter("rozetka")
        assert isinstance(adapter, RozetkaAdapter)
        assert adapter.channel_code == "rozetka"

    def test_unknown_channel_raises(self):
        """Only codes with no registered adapter raise LookupError.

        "prom" used to be listed here because it had no adapter; it is now a
        real feed channel, so it resolves to PromAdapter and must NOT raise.
        """
        import pytest
        from app.channels.base import RozetkaAdapter
        from app.channels.prom.api import PromAdapter

        with pytest.raises(LookupError):
            get_adapter("nonexistent")
        with pytest.raises(LookupError):
            get_adapter("amazon")
        # Registered feed channels resolve instead of raising.
        assert isinstance(get_adapter("prom"), PromAdapter)
        assert isinstance(get_adapter("rozetka"), RozetkaAdapter)
class TestBulkResolveMaps:
    """Tests for RozetkaAdapter.resolve_from_bulk_maps() — pure dict lookup, no HTTP."""

    def _make_maps(self):
        by_item_id = {
            "1001": {"rz_item_id": "50001", "article": "SKU-001"},
            "1002": {"rz_item_id": None, "article": "SKU-002"},
            "50001": {"rz_item_id": "50001", "article": "SKU-001"},
        }
        by_rz_item_id = {
            "50001": {"item_id": "1001", "article": "SKU-001"},
        }
        by_article = {
            "SKU-001": {"item_id": "1001", "rz_item_id": "50001"},
            "SKU-002": {"item_id": "1002", "rz_item_id": None},
            "SKU-DUP": {"item_id": "2001", "rz_item_id": None},
            "SKU-DUP-RZ": {"item_id": "2002", "rz_item_id": "70001"},
        }
        return by_item_id, by_rz_item_id, by_article

    def test_item_id_found_has_rz(self):
        """external_id matches item_id, rz_item_id present."""
        by_item_id, by_rz, by_article = self._make_maps()
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "1001", "", by_item_id, by_rz, by_article)
        assert refs.get("item_id") == "1001"
        assert refs.get("rz_item_id") == "50001"

    def test_item_id_found_no_rz(self):
        """external_id matches item_id, rz_item_id is None (under moderation)."""
        by_item_id, by_rz, by_article = self._make_maps()
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "1002", "", by_item_id, by_rz, by_article)
        assert refs.get("item_id") == "1002"
        assert refs.get("rz_item_id") is None

    def test_rz_item_id_as_external_id(self):
        """external_id IS the rz_item_id — matches via rz_item_id map."""
        by_item_id, by_rz, by_article = self._make_maps()
        # Remove 50001 from by_item_id to simulate real-world separation
        del by_item_id["50001"]
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "50001", "", by_item_id, by_rz, by_article)
        assert refs.get("item_id") == "1001"
        assert refs.get("rz_item_id") == "50001"

    def test_item_id_not_found_article_found(self):
        """external_id not in maps, falls back to SKU/article lookup."""
        by_item_id, by_rz, by_article = self._make_maps()
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "9999", "SKU-001", by_item_id, by_rz, by_article)
        assert refs.get("item_id") == "1001"
        assert refs.get("rz_item_id") == "50001"

    def test_both_not_found_returns_empty(self):
        """Neither external_id nor article found → empty dict."""
        by_item_id, by_rz, by_article = self._make_maps()
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "9999", "UNKNOWN", by_item_id, by_rz, by_article)
        assert refs == {}

    def test_empty_external_id_article_only(self):
        """Empty external_id string falls back to article lookup."""
        by_item_id, by_rz, by_article = self._make_maps()
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "", "SKU-002", by_item_id, by_rz, by_article)
        assert refs.get("item_id") == "1002"
        assert refs.get("rz_item_id") is None

    def test_duplicate_article_prefers_entry_with_rz(self):
        """When same article appears twice, prefer the one with rz_item_id."""
        by_item_id = {
            "2001": {"rz_item_id": None, "article": "SKU-DUP"},
            "2002": {"rz_item_id": "70001", "article": "SKU-DUP"},
        }
        by_rz_item_id = {
            "70001": {"item_id": "2002", "article": "SKU-DUP"},
        }
        by_article = {
            "SKU-DUP": {"item_id": "2002", "rz_item_id": "70001"},
        }
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "9999", "SKU-DUP", by_item_id, by_rz_item_id, by_article)
        assert refs.get("item_id") == "2002"
        assert refs.get("rz_item_id") == "70001"

    def test_item_id_update_rz_over_time(self):
        """After bulk refresh, previously null rz_item_id becomes available."""
        by_item_id = {
            "3001": {"rz_item_id": None, "article": "SKU-XXX"},
        }
        by_rz_item_id: dict[str, dict] = {}
        by_article = {
            "SKU-XXX": {"item_id": "3001", "rz_item_id": None},
        }
        # First lookup — no rz (new item, under moderation)
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "3001", "", by_item_id, by_rz_item_id, by_article)
        assert refs.get("rz_item_id") is None
        # Simulate a later page/refresh where rz_item_id appeared
        by_item_id["3001"]["rz_item_id"] = "80001"
        by_rz_item_id["80001"] = {"item_id": "3001", "article": "SKU-XXX"}
        by_article["SKU-XXX"]["rz_item_id"] = "80001"
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "3001", "", by_item_id, by_rz_item_id, by_article)
        assert refs.get("rz_item_id") == "80001"

    def test_rz_item_id_hit(self):
        """external_id is an rz_item_id — found via by_rz_item_id map."""
        by_item_id = {}
        by_rz_item_id = {"618944864": {"item_id": "179202016", "article": "SKU-RZTST"}}
        by_article = {}
        refs = RozetkaAdapter.resolve_from_bulk_maps(
            "618944864", "", by_item_id, by_rz_item_id, by_article)
        assert refs.get("item_id") == "179202016"
        assert refs.get("rz_item_id") == "618944864"
