"""Marketplace order-sync run lifecycle tests (integration).

Covers the job architecture the future "Оновити статистику" button will drive:

* ``start_order_sync`` creates a QUEUED run and RETURNS ITS ID
  (regression guard: the return statement was once lost, which silently made
  every caller run against ``WHERE id = NULL`` and left runs stuck in QUEUED)
* the busy guard blocks a concurrent sync for the same channel
* a run that partially failed ends PARTIAL, one that blew up ends FAILED
* counters, unmapped items, unknown statuses and error details reach progress
* stale-run reconciliation unblocks an orphaned RUNNING row
* order sync is NOT scheduled by Celery Beat (skill requirement)
"""

import psycopg2
import pytest

from app.channels.orders_run import (
    SYNCABLE_ORDER_CHANNELS,
    OrderSyncRunBusy,
    get_order_sync_status,
    reconcile_stale_runs,
    run_order_sync,
    start_order_sync,
)
from app.core.db_connect import managed_connection


@pytest.fixture
def order_runs():
    """Yield a committed-clean slate for ``sync_runs`` ORDERS rows.

    These functions manage their OWN connections (they must, because they run in
    a worker thread), so the shared ``db_cursor`` fixture -- which holds an open
    transaction -- cannot be used: an uncommitted row would be invisible to
    ``start_order_sync`` AND its locks would deadlock against it.  Cleanup is
    therefore explicit rather than rollback-based.
    """
    with managed_connection() as (conn, cur):
        cur.execute("DELETE FROM sync_runs WHERE run_type='ORDERS'")
    _ensure_channel("prom")
    _ensure_channel("rozetka")
    yield
    with managed_connection() as (conn, cur):
        cur.execute("DELETE FROM sync_runs WHERE run_type='ORDERS'")


def _ensure_channel(code: str) -> None:
    """Seed a channel row; the test database is built from metadata and has none."""
    with managed_connection() as (conn, cur):
        cur.execute("SELECT id FROM channels WHERE code = %s", (code,))
        if cur.fetchone():
            return
        cur.execute(
            """INSERT INTO channels (code, name, is_enabled, created_at, updated_at)
               VALUES (%s, %s, true, NOW(), NOW())""",
            (code, code),
        )


def _run_row(run_id: int) -> dict:
    with managed_connection() as (conn, cur):
        cur.execute("SELECT * FROM sync_runs WHERE id=%s", (run_id,))
        return cur.fetchone() or {}


def _status(channel_code: str):
    with managed_connection() as (conn, cur):
        return get_order_sync_status(cur, channel_code)


@pytest.mark.unit
def test_only_marketplace_channels_can_sync_orders():
    assert SYNCABLE_ORDER_CHANNELS == frozenset({"prom", "rozetka"})
    # The storefront is not a marketplace and has no order API to pull from.
    assert "website" not in SYNCABLE_ORDER_CHANNELS
    assert "google" not in SYNCABLE_ORDER_CHANNELS


@pytest.mark.unit
def test_order_sync_is_not_scheduled_by_celery_beat():
    """A per-channel cron is forbidden: there must be one schedule source only."""
    from app.tasks.celery_app import build_beat_schedule

    schedule = build_beat_schedule()
    assert "catalog-sync-periodic" in schedule
    assert not any("order" in key.lower() for key in schedule)


@pytest.mark.integration
def test_start_order_sync_returns_a_real_run_id(order_runs):
    run_id = start_order_sync("prom")
    assert isinstance(run_id, int)
    assert run_id > 0

    row = _run_row(run_id)
    assert row["run_type"] == "ORDERS"
    assert row["status"] == "QUEUED"


@pytest.mark.integration
def test_start_order_sync_rejects_a_non_marketplace_channel():
    with pytest.raises(ValueError):
        start_order_sync("website")


@pytest.mark.integration
def test_busy_guard_blocks_a_second_concurrent_sync(order_runs):
    first = start_order_sync("prom")
    assert first > 0
    with pytest.raises(OrderSyncRunBusy):
        start_order_sync("prom")


@pytest.mark.integration
def test_a_successful_run_finishes_succeeded(order_runs, monkeypatch):
    import app.channels.orders_run as mod

    run_id = start_order_sync("prom")

    monkeypatch.setattr(mod, "_dispatch", lambda code, log, **_kw: {
        "fetched": 3, "created": 2, "updated": 1, "skipped": 0, "items": 5,
        "unmapped_items": 0, "orders_without_items": 0, "missing_dates": 0,
        "unknown_statuses": [], "errors": [],
    })
    result = mod.run_order_sync("prom", run_id)
    assert result["status"] == "SUCCEEDED"
    assert result["created"] == 2
    assert result["updated"] == 1

    row = _run_row(run_id)
    assert row["status"] == "SUCCEEDED"
    assert row["created_count"] == 2
    assert row["updated_count"] == 1


@pytest.mark.integration
def test_a_run_with_per_order_errors_finishes_partial(order_runs, monkeypatch):
    """One bad order must not discard the orders that did sync."""
    import app.channels.orders_run as mod

    run_id = start_order_sync("rozetka")

    monkeypatch.setattr(mod, "_dispatch", lambda code, log, **_kw: {
        "fetched": 4, "created": 3, "updated": 0, "skipped": 0, "items": 6,
        "unmapped_items": 2, "orders_without_items": 0, "missing_dates": 0,
        "unknown_statuses": ["99"], "errors": ["Rozetka order 7: boom"],
    })
    result = mod.run_order_sync("rozetka", run_id)
    assert result["status"] == "PARTIAL"
    assert result["unmapped_items"] == 2
    assert result["unknown_statuses"] == ["99"]
    assert result["errors"] == 1

    status = _status("rozetka")
    assert status["status"] == "PARTIAL"
    assert status["failed_count"] == 1


@pytest.mark.integration
def test_a_whole_run_failure_is_recorded_as_failed(order_runs, monkeypatch):
    import app.channels.orders_run as mod

    run_id = start_order_sync("prom")

    def _boom(code, log, **_kw):
        raise RuntimeError("credentials rejected")

    monkeypatch.setattr(mod, "_dispatch", _boom)
    result = mod.run_order_sync("prom", run_id)
    assert result["status"] == "FAILED"

    row = _run_row(run_id)
    assert row["status"] == "FAILED"
    assert row["current_stage"] == "Failed"



@pytest.mark.integration
def test_stale_run_reconciliation_unblocks_the_channel(order_runs):
    """A run whose worker died must not block every later sync forever."""
    with managed_connection() as (conn, cur):
        cur.execute("SELECT id FROM channels WHERE code='prom'")
        channel_id = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at)
               VALUES (%s, 'ORDERS', 'RUNNING', 0, 0, '{}',
                       NOW() - interval '2 hours', NOW(), NOW(), NOW())""",
            (channel_id,),
        )
        cur.execute(
            """SELECT count(*) AS c FROM sync_runs
               WHERE channel_id=%s AND run_type='ORDERS'
                 AND status IN ('QUEUED','RUNNING')""",
            (channel_id,),
        )
        assert cur.fetchone()["c"] == 1

    with managed_connection() as (conn, cur):
        assert reconcile_stale_runs(cur, "prom") >= 1

    # And a fresh sync can now start.
    assert start_order_sync("prom") > 0


@pytest.mark.integration
def test_run_progress_is_readable_for_the_future_ui(order_runs, monkeypatch):
    import json

    import app.channels.orders_run as mod

    run_id = start_order_sync("prom")
    monkeypatch.setattr(mod, "_dispatch", lambda code, log, **_kw: {
        "fetched": 1, "created": 1, "updated": 0, "skipped": 0, "items": 1,
        "unmapped_items": 0, "orders_without_items": 0, "missing_dates": 0,
        "unknown_statuses": [], "errors": [],
    })
    mod.run_order_sync("prom", run_id)

    status = _status("prom")
    assert status["run_id"] == run_id
    assert status["channel"] == "prom"
    assert status["finished_at"] is not None
    progress = status["progress"]
    assert progress["fetched"] == 1
    assert progress["created"] == 1
    # A rolling log is what the future button will render line by line.
    assert isinstance(progress["logs"], list) and progress["logs"]
    assert json.dumps(progress, ensure_ascii=False)


@pytest.mark.integration
def test_status_is_none_before_any_run(order_runs):
    assert _status("prom") is None
