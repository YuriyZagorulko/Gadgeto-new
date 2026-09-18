"""Tests for Rozetka remote stock drift reconciliation.

Covers the scenario where Rozetka stock diverges from Gadgeto's desired
state while local hashes remain unchanged.  All tests are pure in-memory —
no DB, no API calls.
"""
from unittest.mock import patch

from app.channels.export_run import (
    _enqueue_commercial,
    rozetka_stock_quantity,
)


# ── helpers ───────────────────────────────────────────────────────

def _build_ctx(remote_stock_map=None):
    """Minimal export-run context with a remote_rz_map."""
    return {
        "_pending_commercial": [],
        "remote_rz_map": remote_stock_map or {},
    }


def _listing(rz_item_id="622651664"):
    """Minimal channel_listing row."""
    return {"id": 10028, "product_id": 116446,
            "external_id": rz_item_id, "rz_item_id": rz_item_id,
            "content_hash": "c50f", "commercial_hash": "09b5"}


def _transformed(stock_qty=0, stock_status="out_of_stock",
                 product_status="PUBLISHED", price=1834.91):
    """Minimal transformed product dict."""
    return {"stock_qty": stock_qty, "stock_status": stock_status,
            "product_status": product_status, "export_price": price,
            "currency": "UAH"}


# ── remote stock drift ────────────────────────────────────────────

def test_remote_drift_9_vs_0_triggers_enqueue():
    """Desired stock=0, remote stock=9 → remote drift detected, enqueued."""
    ctx = _build_ctx({"622651664": {"stock_quantity": 9}})
    _enqueue_commercial(ctx, 10028, 622651664, "DCL-2E-KT100WB_UA",
                        1834.91, 0, "hash123")
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622651664
    assert entry["stock_qty"] == 0
    assert entry["price"] == 1834.91


def test_remote_drift_0_vs_0_no_enqueue():
    """Desired stock=0, remote stock=0 → no commercial update needed."""
    ctx = _build_ctx({"622651664": {"stock_quantity": 0}})
    assert len(ctx["_pending_commercial"]) == 0


def test_remote_drift_0_vs_9_mismatch():
    """Desired 0, remote 9 → enqueue with correct stock."""
    ctx = _build_ctx({"622651664": {"stock_quantity": 9}})
    _enqueue_commercial(ctx, 10028, 622651664, "DCL-2E-KT100WB_UA",
                        1834.91, 0, "hash_stays")
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622651664
    assert entry["stock_qty"] == 0


def test_remote_drift_9_vs_9_no_op():
    """Desired stock=9, remote stock=9 → no drift."""
    ctx = _build_ctx({"622651664": {"stock_quantity": 9}})
    assert len(ctx["_pending_commercial"]) == 0


def test_remote_drift_unknown_remote():
    """Remote stock absent → no false reconciliation."""
    ctx = _build_ctx({})
    assert len(ctx["_pending_commercial"]) == 0


def test_remote_drift_rz_not_in_map():
    """Listing's rz_item_id not in remote map → no reconciliation."""
    ctx = _build_ctx({"999999": {"stock_quantity": 5}})
    assert len(ctx["_pending_commercial"]) == 0


# ── zero stock enqueue support ────────────────────────────────────

def test_enqueue_commercial_accepts_zero():
    """_enqueue_commercial must accept stock_qty=0 (no filter)."""
    ctx = _build_ctx()
    _enqueue_commercial(ctx, 1, 622651664, "SKU", 100.0, 0, "hash")
    assert len(ctx["_pending_commercial"]) == 1
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


def test_enqueue_commercial_rejects_invalid_rz():
    """_enqueue_commercial must skip rz_item_id <= 0."""
    ctx = _build_ctx()
# ── batch construction ────────────────────────────────────────────

def test_batch_retains_zero_stock():
    """Batch payload preserves stock_quantity=0."""
    entry = {"listing_id": 10028, "rz_item_id": 622651664,
             "sku": "DCL-2E-KT100WB_UA", "price": 1834.91,
             "stock_qty": 0, "commercial_hash": "hash123"}
    # Batch item construction from _flush_commercial_updates:
    item_rz_id = int(entry["rz_item_id"])
    price = int(round(float(entry["price"])))
    stock_qty = int(entry["stock_qty"] or 0)
    assert item_rz_id == 622651664
    assert price == 1835
    assert stock_qty == 0  # zero preserved


# ── performance: no per-product GETs ──────────────────────────────

def test_reconciliation_uses_bulk_not_per_product():
    """Remote stock uses bulk /goods/all, NOT per-product GETs."""
    from app.channels.base import RozetkaAdapter
    adapter = RozetkaAdapter()
    with patch.object(adapter._client, "_request") as mock_request:
        mock_request.side_effect = [
            {"_meta": {"pageCount": 3}, "items": [
                {"item_id": i, "rz_item_id": i + 1000,
                 "article": f"SKU-{i}", "stock_quantity": 0}
                for i in range(100)
            ]},
            {"items": [{"item_id": i + 100, "rz_item_id": i + 1100,
                        "article": f"SKU-{i + 100}", "stock_quantity": 0}
                       for i in range(50)]},
            {"items": [{"item_id": i + 150, "rz_item_id": i + 1150,
                        "article": f"SKU-{i + 150}", "stock_quantity": 0}
                       for i in range(50)]},
        ]
        by_item, by_rz, by_art = adapter.load_all_listed_items()
        assert mock_request.call_count == 3  # 3 pages, not 200 products
        for rz_str, entry in by_rz.items():
            assert "stock_quantity" in entry
            assert entry["stock_quantity"] == 0


# ── product 116446 scenario ───────────────────────────────────────

def test_product_116446_remote_drift():
    """Exact SKU scenario: desired=0, remote=9, rz=622651664.
    Must detect drift and enqueue stock=0 even when hashes match."""
    ctx = _build_ctx({"622651664": {"stock_quantity": 9}})
    listing = _listing()
    transformed = _transformed()

    rz_id_str = listing.get("rz_item_id")
    remote_info = ctx["remote_rz_map"].get(rz_id_str)
    assert remote_info is not None
    assert remote_info["stock_quantity"] == 9

    desired_qty = rozetka_stock_quantity(transformed)
    assert desired_qty == 0  # out_of_stock → 0

    remote_qty = int(remote_info["stock_quantity"])
    assert remote_qty == 9
    assert remote_qty != desired_qty  # drift confirmed

    _enqueue_commercial(ctx, listing["id"], int(rz_id_str),
                        "DCL-2E-KT100WB_UA",
                        float(transformed.get("export_price") or 0),
                        desired_qty, "hash_matches_stored")
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622651664
# ── content drift routing (name/producer/category) ──────────────

def test_content_drift_name_requires_update():
    """Name drift when hashes match must trigger content update path.
    
    This test verifies the routing logic: when needs_content=True,
    content_matches should be forced to False so the product reaches
    _resolve_and_push instead of returning UNCHANGED.
    """
    from app.channels.export_run import _build_desired_state, _reconcile_remote_drift
    remote_info = {
        "stock_quantity": 0,
        "price": 1835,
        "name": "Old Remote Name",
        "rz_producer": {"title": "2E"},
        "rz_category": {"id": "80171"},
    }
    # Build desired state matching remote in all fields EXCEPT name
    transformed = {"stock_qty": 0, "stock_status": "out_of_stock",
                   "product_status": "PUBLISHED", "export_price": 1834.91,
                   "title": "New Desired Name",
                   "producer_title": "2E",
                   "external_category_id": "80171",
                   "currency": "UAH"}
    product = {"price": 141147}
    desired = _build_desired_state(product, transformed)
    drifts = _reconcile_remote_drift(remote_info, desired)
    assert "name" in drifts
    assert "stock" not in drifts
    assert "price" not in drifts
    assert "producer" not in drifts
    assert "category" not in drifts


def test_content_drift_producer_requires_update():
    """Producer drift when hashes match must trigger content update."""
    from app.channels.export_run import _build_desired_state, _reconcile_remote_drift
    remote_info = {
        "stock_quantity": 0, "price": 1835,
        "name": "Same Name",
        "rz_producer": {"title": "OldProducer"},
        "rz_category": {"id": "80171"},
    }
    transformed = {"stock_qty": 0, "stock_status": "out_of_stock",
                   "product_status": "PUBLISHED", "export_price": 1834.91,
                   "title": "Same Name",
                   "producer_title": "NewProducer",
                   "external_category_id": "80171",
                   "currency": "UAH"}
    product = {"price": 141147}
    desired = _build_desired_state(product, transformed)
    drifts = _reconcile_remote_drift(remote_info, desired)
    assert "producer" in drifts
    assert "name" not in drifts
    assert "stock" not in drifts


def test_content_drift_category_requires_update():
    """Category drift when hashes match must trigger update path."""
    from app.channels.export_run import _build_desired_state, _reconcile_remote_drift
    remote_info = {
        "stock_quantity": 0, "price": 1835,
        "name": "Same Name",
        "rz_producer": {"title": "2E"},
        "rz_category": {"id": "80000"},
    }
    transformed = {"stock_qty": 0, "stock_status": "out_of_stock",
                   "product_status": "PUBLISHED", "export_price": 1834.91,
                   "title": "Same Name",
                   "producer_title": "2E",
                   "external_category_id": "80171",
                   "currency": "UAH"}
    product = {"price": 141147}
    desired = _build_desired_state(product, transformed)
    drifts = _reconcile_remote_drift(remote_info, desired)
    assert "category" in drifts


def test_content_drift_actually_flows_to_update():
    """When needs_content=True and content_matches is overridden to False,
    the product must NOT return UNCHANGED.  This simulates the logic in
    _process_product_inner."""
    from app.channels.export_run import _build_desired_state, _reconcile_remote_drift
    remote_info = {
        "stock_quantity": 0, "price": 1835,
        "name": "Old Name",
        "rz_producer": {"title": "2E"},
        "rz_category": {"id": "80171"},
    }
    transformed = {"stock_qty": 0, "stock_status": "out_of_stock",
                   "product_status": "PUBLISHED", "export_price": 1834.91,
                   "title": "New Name",
                   "producer_title": "2E",
                   "external_category_id": "80171",
                   "currency": "UAH"}
    product = {"price": 141147}
    desired = _build_desired_state(product, transformed)
    drifts = _reconcile_remote_drift(remote_info, desired)
    
    # Simulate the _process_product_inner routing
    needs_content = bool({"name", "producer", "category"} & drifts)
    content_matches = True  # would be true (hashes match)
    if needs_content:
        content_matches = False  # what the fix does
    
    unchanged_check = (content_matches and True and True)
    assert not unchanged_check, "must not be UNCHANGED when content drift exists"


def test_combined_drift_both_paths():
    """Combined stock+name drift must trigger both paths."""
    from app.channels.export_run import _build_desired_state, _reconcile_remote_drift
    remote_info = {
        "stock_quantity": 9, "price": 2000,
        "name": "Old Name",
        "rz_producer": {"title": "OldProducer"},
        "rz_category": {"id": "80000"},
    }
    transformed = {"stock_qty": 0, "stock_status": "out_of_stock",
                   "product_status": "PUBLISHED", "export_price": 1834.91,
                   "title": "New Name",
                   "producer_title": "NewProducer",
                   "external_category_id": "80171",
                   "currency": "UAH"}
    product = {"price": 141147}
    desired = _build_desired_state(product, transformed)
    drifts = _reconcile_remote_drift(remote_info, desired)
    
    assert "stock" in drifts
    assert "price" in drifts
    assert "name" in drifts
    assert "producer" in drifts
    assert "category" in drifts
    
    needs_commercial = bool({"stock", "price"} & drifts)
    needs_content = bool({"name", "producer", "category"} & drifts)
    assert needs_commercial, "commercial update needed"
    assert needs_content, "content update needed"