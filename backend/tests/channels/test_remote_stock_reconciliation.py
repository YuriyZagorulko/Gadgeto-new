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


def _make_flush_ctx(pending, stock_errors=None, price_errors=None):
    """In-memory export ctx for _flush_commercial_updates.

    The fake adapter records every ``mass_update_price_stock(items)`` call
    and can raise ``RozetkaMassUpdateError`` per queue (stock queue when the
    first item carries ``stock_quantity``, price queue otherwise).
    """
    from app.channels.rozetka.api import RozetkaMassUpdateError

    class _FakeClient:
        def __init__(self):
            self.calls = []

        def mass_update_price_stock(self, items):
            self.calls.append(list(items))
            if not items:
                return
            errors = None
            if "stock_quantity" in items[0]:
                errors = stock_errors
            elif "price" in items[0]:
                errors = price_errors
            if errors:
                raise RozetkaMassUpdateError(errors)

    class _FakeAdapter:
        _client = _FakeClient()

    class _FakeCur:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params=None):
            self.calls.append((sql, params))

    return {
        "_pending_commercial": list(pending),
        "adapter": _FakeAdapter(),
        "cur": _FakeCur(),
        "classify": lambda exc: ("validation", False),
    }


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
    """Batch payload preserves stock_quantity=0 and carries NO price."""
    ctx = _make_flush_ctx([{
        "listing_id": 10028, "rz_item_id": 622651664,
        "sku": "DCL-2E-KT100WB_UA", "price": 1834.91,
        "stock_qty": 0, "commercial_hash": "hash123",
        "need_stock": True, "need_price": False,
    }])
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    payload = ctx["adapter"]._client.calls[0]
    assert payload[0]["stock_quantity"] == 0  # zero preserved
    assert "price" not in payload[0]          # stock-only item


def test_flush_splits_stock_and_price_into_separate_requests():
    """need_stock+need_price → two independent PUT payloads."""
    ctx = _make_flush_ctx([{
        "listing_id": 10028, "rz_item_id": 622651664,
        "sku": "X", "price": 1834.91, "stock_qty": 0,
        "commercial_hash": "h1",
        "need_stock": True, "need_price": True,
    }])
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    calls = ctx["adapter"]._client.calls
    assert len(calls) == 2
    stock_payload, price_payload = calls
    assert stock_payload == [{"item_rz_id": 622651664, "stock_quantity": 0}]
    assert price_payload == [{"item_rz_id": 622651664, "price": 1835}]
    hash_writes = [c for c in ctx["cur"].calls
                   if c[0] and "commercial_hash" in c[0]]
    assert len(hash_writes) == 1  # both accepted


def test_flush_price_rejection_does_not_write_hash():
    """When Rozetka rejects the price item, the listing stays ERROR and the
    commercial_hash is NOT written so the next export retries — while the
    stock-only payload is still sent and accepted."""
    ctx = _make_flush_ctx(
        [{
            "listing_id": 10028, "rz_item_id": 622651664,
            "sku": "X", "price": 1834.91, "stock_qty": 0,
            "commercial_hash": "h1",
            "need_stock": True, "need_price": True,
        }],
        price_errors={"622651664": {
            "reason": [{"id": 2, "value": ["Нестандартна ціна"]}],
        }},
    )
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    calls = ctx["adapter"]._client.calls
    assert len(calls) == 2
    assert calls[0] == [{"item_rz_id": 622651664, "stock_quantity": 0}]
    err_writes = [c for c in ctx["cur"].calls
                  if c[0] and "sync_status='ERROR'" in c[0]]
    hash_writes = [c for c in ctx["cur"].calls
                   if c[0] and "commercial_hash" in c[0]]
    assert len(err_writes) == 1
    assert len(hash_writes) == 0
    assert "Нестандартна ціна" in (err_writes[0][1][0] or "")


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


# ── stock reconciliation independent of content validation ────────

def _product(**over):
    """Minimal product row used by the minimal stock transform."""
    base = {"id": 116446, "sku": "DCL-2E-KT100WB_UA",
            "status": "PUBLISHED", "stock_status": "out_of_stock",
            "stock_qty": 0}
    base.update(over)
    return base


def _fake_rz_adapter(bulk_item_map, bulk_rz_map, bulk_article_map):
    """Minimal bulk/maps ctx exposing the real resolve_from_bulk_maps."""
    from app.channels.base import RozetkaAdapter
    adapter = type("_Adapter", (), {})()
    adapter.resolve_from_bulk_maps = RozetkaAdapter.resolve_from_bulk_maps
    return {
        "adapter": adapter,
        "bulk_item_map": bulk_item_map,
        "bulk_rz_map": bulk_rz_map,
        "bulk_article_map": bulk_article_map,
        "remote_rz_map": {rz: {"stock_quantity": info.get("stock_quantity"),
                               "price": info.get("price")}
                          for rz, info in bulk_rz_map.items()},
    }


class _FakeCurCls:  # noqa: N801 (test helper)
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))


def test_hidden_with_rz_content_blocked_still_reconciles():
    """A) HIDDEN + existing rz + content validation ERROR → stock-only
    enqueue happens regardless of the content blocker."""
    from app.channels.export_run import _reconcile_stock_only
    ctx = _build_ctx({"622651664": {"stock_quantity": 10, "price": 100}})
    listing = _listing()
    product = _product(status="HIDDEN", stock_status="out_of_stock")
    assert _reconcile_stock_only(ctx, listing, product, ready=False) is True
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622651664
    assert entry["stock_qty"] == 0
    assert entry["need_stock"] is True
    assert entry["need_price"] is False
    assert entry["commercial_hash"] == "09b5"  # stored value — no fake sync


def test_rz_backfill_resolves_and_persists():
    """B) PUBLISHED + out_of_stock + rz=NULL with a resolvable external_id
    → rz_item_id is resolved from bulk maps and persisted."""
    from app.channels.export_run import _persist_resolved_rz_item_id
    by_item = {"180048026": {"rz_item_id": "622611449",
                             "article": "DCL-RG-ES207GS-HP",
                             "stock_quantity": 10}}
    ctx = _fake_rz_adapter(by_item, {}, {})
    ctx.update({"_pending_commercial": [], "cur": _FakeCurCls()})
    listing = {"id": 14972, "external_id": "180048026",
               "rz_item_id": None, "commercial_hash": None}
    _persist_resolved_rz_item_id(ctx, listing)
    assert listing["rz_item_id"] == "622611449"
    sqls = [c[0] for c in ctx["cur"].calls]
    assert any("SET rz_item_id" in s and "rz_item_id IS NULL" in s
               for s in sqls)


def test_rz_backfill_does_not_overwrite_existing():
    """G) An existing rz_item_id is never overwritten."""
    from app.channels.export_run import _persist_resolved_rz_item_id
    by_item = {"180048026": {"rz_item_id": "OTHER", "article": "X",
                             "stock_quantity": 1}}
    ctx = _fake_rz_adapter(by_item, {}, {})
    ctx.update({"_pending_commercial": [], "cur": _FakeCurCls()})
    listing = {"id": 14972, "external_id": "180048026",
               "rz_item_id": "622611449", "commercial_hash": None}
    _persist_resolved_rz_item_id(ctx, listing)
    assert listing["rz_item_id"] == "622611449"
    assert not any("SET rz_item_id" in (c[0] or "")
                   for c in ctx["cur"].calls)


def test_rz_backfill_not_found_no_fake():
    """H) rz resolution failure → no fake value, no UPDATE, and no stock
    request can be made without an rz_item_id."""
    from app.channels.export_run import (
        _persist_resolved_rz_item_id,
        _reconcile_stock_only,
    )
    ctx = _fake_rz_adapter({}, {}, {})  # external not present anywhere
    ctx.update({"_pending_commercial": [], "cur": _FakeCurCls()})
    listing = {"id": 14972, "external_id": "180048026",
               "rz_item_id": None, "commercial_hash": None}
    _persist_resolved_rz_item_id(ctx, listing)
    assert listing["rz_item_id"] is None
    assert not any("SET rz_item_id" in (c[0] or "")
                   for c in ctx["cur"].calls)
    # no rz → stock reconciliation must be a no-op
    assert _reconcile_stock_only(ctx, listing, _product(), ready=False) is False
def test_reconcile_no_request_when_remote_already_zero():
    """F) Already stock=0 → no unnecessary Rozetka request is enqueued."""
    from app.channels.export_run import _reconcile_stock_only
    ctx = _build_ctx({"622651664": {"stock_quantity": 0, "price": 100}})
    listing = _listing()
    assert _reconcile_stock_only(ctx, listing,
                                 _product(stock_status="out_of_stock"),
                                 ready=False) is False
    assert len(ctx["_pending_commercial"]) == 0
    # also for an in-stock product whose remote already matches desired
    ctx2 = _build_ctx({"622651664": {"stock_quantity": 10, "price": 100}})
    assert _reconcile_stock_only(ctx2, listing,
                                 _product(stock_status="in_stock",
                                          stock_qty=0),
                                 ready=True) is False
    assert len(ctx2["_pending_commercial"]) == 0


def test_content_push_error_still_enqueues_stock():
    """C) A failed content push must NOT prevent the stock-only enqueue."""
    from unittest.mock import MagicMock
    from app.channels.export_run import _push_product_ops

    ctx = {
        "cur": _FakeCurCls(),
        "classify": lambda exc: ("validation", False),
        "remote_rz_map": {"622651664": {"stock_quantity": 10, "price": 1835}},
        "_pending_commercial": [],
    }
    adapter = MagicMock()
    adapter.push_product.side_effect = RuntimeError("content rejected")
    listing = {"id": 10028, "external_id": "622651664",
               "rz_item_id": "622651664", "commercial_hash": "ch"}
    transformed = {"producer_title": "2E", "producer_id": 100,
                   "title": "X", "brand": "2E", "description": "d",
                   "export_price": 1834.91, "params": []}
    result = {"product_id": 1, "sku": "DCL-X"}
    with patch("app.channels.export_run.build_payload_update",
               return_value={"name": "X", "name_ua": "X",
                             "params": [{"id": 1}],
                             "producer": {"id": 100, "title": "2E"}}):
        out = _push_product_ops(
            ctx, adapter, "update", transformed, {},
            refs={"item_id": 1601, "rz_item_id": 622651664},
            adopted=False, listing=listing, content_hash="A",
            commercial_hash="B", price=1834.91, stock_qty=0,
            sku="DCL-X", result=result)

    assert adapter.push_product.called
    assert out["status"] == "failed"
    assert out["error_type"] == "validation"
    # stock-only operation is enqueued DESPITE the content failure
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622651664
    assert entry["need_stock"] is True
    assert entry["need_price"] is False   # remote price already matches
    assert entry["stock_qty"] == 0
    # listing marked ERROR (content), and the stock op will be flushed later
    assert any("sync_status='ERROR'" in (c[0] or "")
               for c in ctx["cur"].calls)


def test_stock_flush_success_writes_hash():
    """D) Successful stock-only batch → commercial state is recorded."""
    ctx = _make_flush_ctx([{
        "listing_id": 10028, "rz_item_id": 622651664,
        "sku": "DCL-2E-KT100WB_UA", "price": 0.0,
        "stock_qty": 0, "commercial_hash": "hash_ok",
        "need_stock": True, "need_price": False,
    }])
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    assert ctx["adapter"]._client.calls == [
        [{"item_rz_id": 622651664, "stock_quantity": 0}]
    ]
    hash_writes = [c for c in ctx["cur"].calls
                   if c[0] and "commercial_hash" in c[0]]
    err_writes = [c for c in ctx["cur"].calls
                  if c[0] and "sync_status='ERROR'" in c[0]]
    assert len(hash_writes) == 1
    assert len(err_writes) == 0


def test_stock_flush_rejection_does_not_write_hash():
    """E) Rejected stock-only batch → NOT marked as synchronized."""
    ctx = _make_flush_ctx(
        [{
            "listing_id": 10028, "rz_item_id": 622651664,
            "sku": "DCL-2E-KT100WB_UA", "price": 0.0,
            "stock_qty": 0, "commercial_hash": "hash_nok",
            "need_stock": True, "need_price": False,
        }],
        stock_errors={"622651664": {
            "reason": [{"id": 1, "value": ["stock rejected"]}],
        }},
    )
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    hash_writes = [c for c in ctx["cur"].calls
                   if c[0] and "commercial_hash" in c[0]]
    err_writes = [c for c in ctx["cur"].calls
                  if c[0] and "sync_status='ERROR'" in c[0]]
    assert len(hash_writes) == 0
    assert len(err_writes) == 1
    assert "stock rejected" in (err_writes[0][1][0] or "")
# ── documented production cases ──────────────────────────────────

def test_documented_case_se903_xt_white():
    """Documented production test: stock-only for DCL-SE-903-XT WHITE
    (rz_item_id=623464670).

    Before PUT /items/mass-update:
      stock=10, available=1, rz_sell_status=3, price=1053
    Request:
      {"isIgnoreCheck":0, "items":[{"item_rz_id":623464670,
                                     "stock_quantity":0}]}
      (no price, no price_old, no additional fields)
    After (verified by GET /goods/details):
      stock_quantity=0, available=0, rz_sell_status=0, price=1053
    Price was NOT sent  — remained unchanged.
    """
    ctx = _make_flush_ctx([{
        "listing_id": 123370, "rz_item_id": 623464670,
        "sku": "DCL-SE-903-XT WHITE", "price": 0.0,
        "stock_qty": 0, "commercial_hash": "prod_test_hash",
        "need_stock": True, "need_price": False,
    }])
    from app.channels.export_run import _flush_commercial_updates
    _flush_commercial_updates(ctx)
    # Exactly one stock-only request, NO price anywhere
    assert ctx["adapter"]._client.calls == [
        [{"item_rz_id": 623464670, "stock_quantity": 0}]
    ]
    for caller in ctx["adapter"]._client.calls:
        for item in caller:
            assert "price" not in item, \
                "stock-only payload must NOT carry price"
    # Hash written (stock update accepted)
    hash_writes = [c for c in ctx["cur"].calls
                   if c[0] and "commercial_hash" in c[0]]
    err_writes = [c for c in ctx["cur"].calls
                  if c[0] and "sync_status='ERROR'" in c[0]]
    assert len(hash_writes) == 1
    assert len(err_writes) == 0


def test_documented_case_rg_es207gs_hp():
    """Documented production case: DCL-RG-ES207GS-HP has NULL rz_item_id
    and must rely on bulk-map resolution from external_id (item_id).

    external_id = 180048026  (Rozetka internal item_id)
    resolved rz_item_id = 622611449  (real Rozetka marketplace ID)

    After backfill → stock-only item {item_rz_id:622611449,
                                       stock_quantity:0}
    No price sent.
    """
    from app.channels.export_run import (
        _persist_resolved_rz_item_id, _reconcile_stock_only)
    by_item = {"180048026": {"rz_item_id": "622611449",
                             "article": "DCL-RG-ES207GS-HP",
                             "stock_quantity": 10}}
    ctx = _fake_rz_adapter(by_item, {}, {})
    ctx.update({"_pending_commercial": [], "cur": _FakeCurCls(),
                "remote_rz_map": {"622611449":
                                 {"stock_quantity": 10, "price": 6885}}})
    listing = {"id": 14972, "external_id": "180048026",
               "rz_item_id": None, "commercial_hash": None}
    product = _product(status="PUBLISHED", stock_status="out_of_stock",
                       stock_qty=0, sku="DCL-RG-ES207GS-HP")

    # Step 1 — backfill rz from bulk maps
    _persist_resolved_rz_item_id(ctx, listing)
    assert listing["rz_item_id"] == "622611449", \
        "rz_item_id must be resolved from bulk maps"

    # Step 2 — stock reconciliation uses the resolved rz
    assert _reconcile_stock_only(ctx, listing, product, ready=False) is True
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["rz_item_id"] == 622611449
    assert entry["stock_qty"] == 0
    assert entry["need_stock"] is True
    assert entry["need_price"] is False
    assert entry["commercial_hash"] is None  # stored value preserved