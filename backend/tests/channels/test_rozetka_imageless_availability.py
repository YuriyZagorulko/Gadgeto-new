"""Rozetka availability for products with NO usable image.

A product that was already exported to Rozetka but no longer has any usable
image (blank / suppressed / local ``/media/...`` file missing on disk) cannot
be sold there and must be pushed as absent — ``stock_quantity=0`` via the
existing ``PUT /items/mass-update`` stock-only reconciliation
(``_reconcile_stock_only``).  This uses the shared ``image_eligibility``
helper, does not touch the DB, and does not change Prom.ua / Google
availability rules.

All tests are pure in-memory — no DB, no HTTP, no export run.
"""
from app.channels.export_run import _reconcile_stock_only
from app.channels.rozetka.payload import (
    ROZETKA_IN_STOCK_QUANTITY,
    final_stock_quantity,
)


def _product(**over):
    """Minimal product row as loaded by validation._load_product_data."""
    base = {"id": 116446, "sku": "DCL-2E-KT100WB_UA",
            "status": "PUBLISHED", "stock_status": "in_stock",
            "stock_qty": 0, "images": []}
    base.update(over)
    return base


def _listing(rz_item_id="622651664"):
    return {"id": 10028, "product_id": 116446,
            "external_id": rz_item_id, "rz_item_id": rz_item_id,
            "content_hash": "c50f", "commercial_hash": "09b5"}


def _ctx(remote_stock):
    return {"_pending_commercial": [],
            "remote_rz_map": {"622651664": {"stock_quantity": remote_stock}}}


# ── canonical rule: final_stock_quantity honours image eligibility ──────────

def test_no_images_forces_zero():
    """PUBLISHED + in_stock + zero image rows → 0 (absent)."""
    assert final_stock_quantity({"product_status": "PUBLISHED",
                                 "stock_status": "in_stock",
                                 "stock_qty": 5, "images": []}) == 0


def test_blank_and_suppressed_images_force_zero():
    """Images present but all blank or suppressed → 0."""
    assert final_stock_quantity({"product_status": "PUBLISHED",
                                 "stock_status": "in_stock",
                                 "stock_qty": 5,
                                 "images": [{"url": "", "is_suppressed": False},
                                            {"url": "https://x/a.jpg",
                                             "is_suppressed": True}]}) == 0


def test_missing_local_file_forces_zero():
    """Local ``/media/...`` file missing on disk → 0 (no usable image)."""
    assert final_stock_quantity({"product_status": "PUBLISHED",
                                 "stock_status": "in_stock",
                                 "stock_qty": 5,
                                 "images": [{"url": "/media/products/gone.jpg",
                                             "is_suppressed": False}]}) == 0


def test_usable_cdn_image_keeps_stock():
    """A usable supplier CDN image keeps the normal in_stock rule (10)."""
    assert final_stock_quantity(
        {"product_status": "PUBLISHED", "stock_status": "in_stock",
         "stock_qty": 0,
         "images": [{"url": "https://cdn.supplier.example/p/1.jpg",
                     "is_suppressed": False}]}) == ROZETKA_IN_STOCK_QUANTITY


def test_existing_local_file_keeps_stock(tmp_path, monkeypatch):
    """A local /media file that EXISTS on disk counts as usable → 10."""
    from app.core.config import settings
    media_root = tmp_path / "media"
    (media_root / "products").mkdir(parents=True)
    (media_root / "products" / "real.jpg").write_bytes(b"\xff\xd8\xff")
    monkeypatch.setattr(type(settings), "resolved_media_dir",
                        lambda self: str(media_root))
    assert final_stock_quantity(
        {"product_status": "PUBLISHED", "stock_status": "in_stock",
         "stock_qty": 0,
         "images": [{"url": "/media/products/real.jpg",
                     "is_suppressed": False}]}) == ROZETKA_IN_STOCK_QUANTITY


def test_minimal_dict_without_images_key_unaffected():
    """Callers that omit ``images`` (Prom, homepage, preview) are unchanged:
    an in_stock minimal dict still yields the normal positive quantity."""
    assert final_stock_quantity({"product_status": "PUBLISHED",
                                 "stock_status": "in_stock",
                                 "stock_qty": 0}) == ROZETKA_IN_STOCK_QUANTITY
    assert final_stock_quantity({"product_status": "PUBLISHED",
                                 "stock_status": "in_stock",
                                 "stock_qty": 7}) == 7


# ── reconcile path pushes absence for previously-exported products ──────────

def test_previously_exported_no_images_pushes_absent():
    """Scenario A: exported product now without usable images → stock-only
    update with stock_quantity=0 enqueued (absence)."""
    ctx = _ctx(remote_stock=10)
    assert _reconcile_stock_only(ctx, _listing(), _product(images=[]),
                                 ready=False) is True
    entry = ctx["_pending_commercial"][0]
    assert entry["stock_qty"] == 0
    assert entry["need_stock"] is True
    assert entry["need_price"] is False


def test_previously_exported_missing_file_pushes_absent():
    """Scenario A2: only a local image whose file is gone → absent."""
    ctx = _ctx(remote_stock=10)
    product = _product(images=[{"url": "/media/products/gone.jpg",
                                "is_suppressed": False}])
    assert _reconcile_stock_only(ctx, _listing(), product, ready=False) is True
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


def test_previously_exported_other_reason_hidden_pushes_absent():
    """Scenario B: excluded for another reason (HIDDEN) → absent."""
    ctx = _ctx(remote_stock=10)
    assert _reconcile_stock_only(
        ctx, _listing(), _product(status="HIDDEN", stock_qty=5,
                                  images=[{"url": "https://cdn/x.jpg",
                                           "is_suppressed": False}]),
        ready=False) is True
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


def test_never_exported_product_no_action():
    """Scenario C: no rz_item_id (never exported) → nothing enqueued."""
    ctx = _ctx(remote_stock=10)
    listing = _listing(rz_item_id=None)
    listing["external_id"] = None
    assert _reconcile_stock_only(ctx, listing, _product(images=[]),
                                 ready=False) is False
    assert ctx["_pending_commercial"] == []


def test_still_in_current_set_unchanged():
    """Scenario D: usable image + remote already matches → no action."""
    ctx = _ctx(remote_stock=ROZETKA_IN_STOCK_QUANTITY)
    product = _product(images=[{"url": "https://cdn/x.jpg",
                                "is_suppressed": False}])
    assert _reconcile_stock_only(ctx, _listing(), product, ready=True) is False
    assert ctx["_pending_commercial"] == []


def test_usable_image_zero_actual_stock_unchanged():
    """Usable image but genuinely out_of_stock → absent via the EXISTING
    stock rule (not the image rule)."""
    ctx = _ctx(remote_stock=7)
    product = _product(stock_status="out_of_stock", stock_qty=0,
                       images=[{"url": "https://cdn/x.jpg",
                                "is_suppressed": False}])
    assert _reconcile_stock_only(ctx, _listing(), product, ready=True) is True
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


# ── unified availability decision (any failed criterion → 0) ───────────────

def test_blocked_by_other_mandatory_check_pushes_absent():
    """PUBLISHED + in_stock + usable image, but ANOTHER mandatory criterion
    failed (e.g. MISSING_CATEGORY_MAPPING → ready=False): the previously
    listed product must still go to 0 — all reasons converge on one rule."""
    ctx = _ctx(remote_stock=10)
    product = _product(stock_status="in_stock", stock_qty=25,
                       images=[{"url": "https://cdn/x.jpg",
                                "is_suppressed": False}])
    assert _reconcile_stock_only(ctx, _listing(), product, ready=False) is True
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


def test_desired_stock_ready_branch_keeps_existing_calculation():
    """ready=True keeps the existing stock calculation; ready=False forces 0."""
    from app.channels.export_run import _desired_stock_from_product
    usable = [{"url": "https://cdn/x.jpg", "is_suppressed": False}]
    in_stock = _product(stock_status="in_stock", stock_qty=25, images=usable)
    out_stock = _product(stock_status="out_of_stock", stock_qty=0, images=usable)
    assert _desired_stock_from_product(in_stock, ready=True) == 25
    assert _desired_stock_from_product(out_stock, ready=True) == 0
    # any failed mandatory criterion → 0, regardless of the local stock
    assert _desired_stock_from_product(in_stock, ready=False) == 0


def test_rerun_after_absence_no_duplicate_request():
    """Re-run idempotency: remote already shows absence → nothing enqueued."""
    ctx = _ctx(remote_stock=0)
    assert _reconcile_stock_only(ctx, _listing(), _product(images=[]),
                                 ready=False) is False
    assert ctx["_pending_commercial"] == []


# ── no conflicting updates within one run ──────────────────────────────────

def _enqueue(ctx, stock_qty, *, need_price=False):
    from app.channels.export_run import _enqueue_commercial
    _enqueue_commercial(ctx, 10028, 622651664, "SKU",
                        100.0 if need_price else 0.0, stock_qty, "09b5",
                        need_stock=True, need_price=need_price)


def test_later_positive_entry_cannot_resurrect_delisted_product():
    """A positive-stock entry arriving after an absence push must NOT
    override it — no later stage revives a product being delisted."""
    ctx = {"_pending_commercial": []}
    _enqueue(ctx, 0)
    _enqueue(ctx, 10, need_price=True)
    assert len(ctx["_pending_commercial"]) == 1
    assert ctx["_pending_commercial"][0]["stock_qty"] == 0


def test_absence_supersedes_earlier_positive_entry():
    """An absence push replaces an earlier positive entry for the same listing."""
    ctx = {"_pending_commercial": []}
    _enqueue(ctx, 10, need_price=True)
    _enqueue(ctx, 0)
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["stock_qty"] == 0
    assert entry["need_stock"] is True
    assert entry["need_price"] is False


def test_duplicate_same_kind_keeps_single_entry():
    """Two same-kind entries for one listing collapse to the first one."""
    ctx = {"_pending_commercial": []}
    _enqueue(ctx, 10)
    _enqueue(ctx, 10, need_price=True)
    assert len(ctx["_pending_commercial"]) == 1
    assert ctx["_pending_commercial"][0]["stock_qty"] == 10


def test_guard_does_not_touch_different_listings():
    from app.channels.export_run import _enqueue_commercial
    ctx = {"_pending_commercial": []}
    _enqueue_commercial(ctx, 10028, 622651664, "A", 0.0, 0, "h",
                        need_stock=True, need_price=False)
    _enqueue_commercial(ctx, 10029, 622651665, "B", 0.0, 0, "h",
                        need_stock=True, need_price=False)
    assert len(ctx["_pending_commercial"]) == 2


# ── _process_product_inner: incomplete data is not a confirmed absence ─────

class _FakeCur:
    def __init__(self, listing):
        self.calls = []
        self._listing = listing

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

    def fetchone(self):
        return dict(self._listing)


def _inner_ctx(listing):
    return {"cur": _FakeCur(listing), "channel_id": 1,
            "_pending_commercial": [],
            "remote_rz_map": {"622651664": {"stock_quantity": 10}}}


def test_product_not_found_not_treated_as_absence():
    """Incomplete data (PRODUCT_NOT_FOUND → product_data=None) must NOT be
    pushed as a confirmed absence: the listing is only marked as error."""
    from unittest.mock import patch

    from app.channels.export_run import _process_product_inner

    listing = {"id": 10028, "external_id": None, "rz_item_id": "622651664",
               "content_hash": None, "commercial_hash": "09b5"}
    ctx = _inner_ctx(listing)
    validation = {"ready": False,
                  "issues": [{"code": "PRODUCT_NOT_FOUND",
                              "severity": "error",
                              "message": "Товар не знайдено",
                              "details": {}}],
                  "sku": "", "name": "", "external_category_id": None}
    with patch("app.channels.export_run._validate_with_ctx",
               return_value=validation):
        result = _process_product_inner(ctx, 116446)

    assert result["status"] == "skipped"
    assert ctx["_pending_commercial"] == []
    # the concrete reason is persisted as a validation issue (diagnostics),
    # while no absence update is enqueued for the incomplete data
    issue_sql = [s for s, _ in ctx["cur"].calls
                 if "channel_validation_issues" in s and "INSERT" in s]
    assert issue_sql


def test_blocked_product_inner_passes_unified_verdict():
    """The blocked branch wires validation.ready into reconcile: a
    content-blocked product gets exactly one absence push (stock=0, no price)
    while the concrete reason stays in the stored validation issues."""
    from unittest.mock import patch

    from app.channels.export_run import _process_product_inner

    listing = {"id": 10028, "external_id": "180048026",
               "rz_item_id": "622651664",
               "content_hash": None, "commercial_hash": "09b5"}
    ctx = _inner_ctx(listing)
    product = _product(stock_status="in_stock", stock_qty=25,
                       images=[{"url": "https://cdn/x.jpg",
                                "is_suppressed": False}])
    validation = {"ready": False,
                  "issues": [{"code": "MISSING_CATEGORY_MAPPING",
                              "severity": "error",
                              "message": "Не знайдено відповідності категорії",
                              "details": {}}],
                  "sku": product["sku"], "name": "X",
                  "external_category_id": None,
                  "product_data": product}
    with patch("app.channels.export_run._validate_with_ctx",
               return_value=validation):
        result = _process_product_inner(ctx, 116446)

    assert result["status"] == "skipped"
    assert len(ctx["_pending_commercial"]) == 1
    entry = ctx["_pending_commercial"][0]
    assert entry["stock_qty"] == 0
    assert entry["need_stock"] is True
    assert entry["need_price"] is False
    # the concrete reason was stored, not the unified verdict
    issue_sql = [s for s, _ in ctx["cur"].calls
                 if "channel_validation_issues" in s and "INSERT" in s]
    assert issue_sql, "validation issues must be persisted for diagnostics"


# ── run level: contract payload sent / failed run sends nothing ────────────

def _run_mocks():
    from unittest.mock import MagicMock
    mock_conn = MagicMock()
    mock_cur = MagicMock()

    def fetchone(*args):
        calls = mock_cur.execute.call_args_list
        if calls:
            last_sql = str(calls[-1][0][0]) if calls[-1][0] else ""
            if "pg_try_advisory_lock" in last_sql:
                return {"pg_try_advisory_lock": True}
            # B03 supplier selection passes the key as a parameter, so the
            # SQL text only identifies the channel_settings table here.
            if "channel_settings" in last_sql:
                return {"value": "[2]"}
        return None

    def fetchall(*args):
        calls = mock_cur.execute.call_args_list
        if calls:
            last_sql = str(calls[-1][0][0]) if calls[-1][0] else ""
            if "supplier_id IN" in last_sql:
                return [{"id": 10, "supplier_id": 2}]
        return []

    mock_cur.fetchone.side_effect = fetchone
    mock_cur.fetchall.side_effect = fetchall
    mock_conn.cursor.return_value = mock_cur
    return mock_conn, mock_cur


def _fake_absence_process(ctx, product_id):
    """Stand-in for a blocked product: enqueues exactly one absence push."""
    from app.channels.export_run import _enqueue_commercial
    _enqueue_commercial(ctx, 10028, 622651664, "SKU", 0.0, 0, "09b5",
                        need_stock=True, need_price=False)
    return {"product_id": product_id, "sku": "SKU", "status": "skipped"}


def test_normal_run_flushes_absence_payload():
    """A completed run flushes the contract payload:
    PUT /items/mass-update stock-only item {item_rz_id, stock_quantity: 0}."""
    from unittest.mock import patch

    from app.channels.export_run import run_export

    mock_conn, _cur = _run_mocks()
    with patch("app.channels.export_run.psycopg2.connect",
               return_value=mock_conn), \
         patch("app.channels.export_run.DB", "mock_db"), \
         patch("app.channels.export_run.RozetkaAdapter") as adapter_cls, \
         patch("app.channels.export_run._process_product",
               side_effect=_fake_absence_process):
        result = run_export(channel_id=1, channel_code="rozetka", run_id=99,
                            product_ids=[10], public_base_url="example.com")

    adapter = adapter_cls.return_value
    adapter._client.mass_update_price_stock.assert_called_once()
    items = adapter._client.mass_update_price_stock.call_args[0][0]
    assert items == [{"item_rz_id": 622651664, "stock_quantity": 0}]
    assert result["status"] == "PARTIAL"  # the product was skipped (blocked)


def test_failed_run_sends_no_updates():
    """A run that crashes mid-way must NOT flush pending absence updates —
    an incomplete/failed run cannot act on its partial work."""
    from unittest.mock import patch

    from app.channels.export_run import run_export

    mock_conn, _cur = _run_mocks()
    with patch("app.channels.export_run.psycopg2.connect",
               return_value=mock_conn), \
         patch("app.channels.export_run.DB", "mock_db"), \
         patch("app.channels.export_run.RozetkaAdapter") as adapter_cls, \
         patch("app.channels.export_run._process_product",
               side_effect=_fake_absence_process), \
         patch("app.channels.export_run.apply_product_result",
               side_effect=RuntimeError("db down")):
        result = run_export(channel_id=1, channel_code="rozetka", run_id=99,
                            product_ids=[10], public_base_url="example.com")

    assert result["status"] == "FAILED"
    adapter_cls.return_value._client.mass_update_price_stock \
        .assert_not_called()

