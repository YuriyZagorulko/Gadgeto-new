"""Historical order backfill: validation, auth, concurrency, status, idempotency.

The marketplace engines are MOCKED here, so nothing touches Prom.ua or
Rozetka.  Idempotency is proven against the real database by running the real
``save_orders`` path twice over a real-shaped payload and asserting that no
duplicate order or order item appears.
"""

import psycopg2.extras
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.admin.deps import require_admin
from app.main import app

BASE = "/api/v1/admin/orders/backfill"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth():
    app.dependency_overrides[require_admin] = lambda: {
        "id": 1, "email": "admin@test.com", "role": "ADMIN",
    }
    yield
    app.dependency_overrides.pop(require_admin, None)


def _body(**over):
    body = {
        "from": "2026-01-01",
        "to": "2026-03-31",
        "channels": ["prom", "rozetka"],
    }
    body.update(over)
    return body


# ── Authentication ───────────────────────────────────────────────────────────

def test_start_requires_authentication(client):
    assert client.post(f"{BASE}", json=_body()).status_code == 401


def test_status_requires_authentication(client):
    assert client.get(f"{BASE}/status").status_code == 401


# ── Validation ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("over", [
    {"from": None}, {"to": None}, {"channels": None},
    {"from": "not-a-date"}, {"to": "2026-13-45"},
    {"from": "2026-05-01", "to": "2026-01-01"},
    {"channels": []},
    {"channels": ["website"]},
    {"channels": ["amazon"]},
])
def test_invalid_requests_are_rejected(client, auth, over):
    assert client.post(f"{BASE}", json=_body(**over)).status_code == 422


def test_range_over_the_maximum_is_rejected(client, auth):
    from app.channels.orders_run import MAX_BACKFILL_DAYS

    start = date(2020, 1, 1)
    end = start + timedelta(days=MAX_BACKFILL_DAYS)  # one day too long
    resp = client.post(f"{BASE}", json=_body(
        **{"from": start.isoformat(), "to": end.isoformat()}
    ))
    assert resp.status_code == 422
    assert str(MAX_BACKFILL_DAYS) in resp.json()["detail"]


def test_exactly_the_maximum_range_is_accepted(client, auth):
    from app.channels.orders_run import MAX_BACKFILL_DAYS

    start = date(2025, 1, 1)
    end = start + timedelta(days=MAX_BACKFILL_DAYS - 1)
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as s, \
         patch("app.api.admin.orders_sync.threading"):
        resp = client.post(f"{BASE}", json=_body(
            **{"from": start.isoformat(), "to": end.isoformat(),
               "channels": ["prom"]}
        ))
    assert resp.status_code == 200
    assert s.call_count == 1


def test_single_day_range_is_valid(client, auth):
    """from == to is a one-day window, not an error (inclusive bounds)."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as s, \
         patch("app.api.admin.orders_sync.threading"):
        resp = client.post(f"{BASE}", json=_body(
            **{"from": "2026-05-05", "to": "2026-05-05", "channels": ["prom"]}
        ))
    assert resp.status_code == 200
    assert s.call_count == 1


# ── Window conversion (inclusive, API-ready) ────────────────────────────────

def test_window_is_passed_through_unchanged_and_inclusive(client, auth):
    """The end date is NOT decremented: both APIs treat it as inclusive."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as s, \
         patch("app.api.admin.orders_sync.threading"):
        client.post(f"{BASE}", json=_body(
            **{"from": "2026-01-01", "to": "2026-03-31", "channels": ["prom"]}
        ))
    kwargs = s.call_args[1]
    assert kwargs["run_type"] == "ORDERS_BACKFILL"
    assert kwargs["date_from"] == "2026-01-01"
    assert kwargs["date_to"] == "2026-03-31"      # inclusive, not 2026-03-30


# ── Start behaviour ──────────────────────────────────────────────────────────

def test_start_dispatches_one_run_per_channel(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=9) as s, \
         patch("app.api.admin.orders_sync.threading"):
        resp = client.post(f"{BASE}", json=_body())
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert [c["channel"] for c in body["started"]] == ["prom", "rozetka"]
    assert s.call_count == 2
    assert body["date_from"] == "2026-01-01" and body["date_to"] == "2026-03-31"


def test_start_uses_a_daemon_thread_not_an_event_loop(client, auth):
    """Same reason as the normal sync: this is a sync def, so no loop exists."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1), \
         patch("app.api.admin.orders_sync.threading") as th:
        client.post(f"{BASE}", json=_body(channels=["prom"]))
    assert th.Thread.call_count == 1
    kwargs = th.Thread.call_args[1]
    assert kwargs["daemon"] is True
    assert th.Thread.call_args[1]["target"].__name__ == "_backfill_thread"


def test_website_is_never_backfilled(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync") as s:
        resp = client.post(f"{BASE}", json=_body(channels=["website"]))
    assert resp.status_code == 422
    s.assert_not_called()


def test_duplicate_channel_entries_are_collapsed(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as s, \
         patch("app.api.admin.orders_sync.threading"):
        client.post(f"{BASE}", json=_body(channels=["prom", "prom", "PROM"]))
    assert s.call_count == 1


# ── Concurrency ──────────────────────────────────────────────────────────────

def test_busy_channel_returns_409(client, auth):
    from app.channels.orders_run import OrderSyncRunBusy

    with patch("app.api.admin.orders_sync.start_order_sync",
               side_effect=OrderSyncRunBusy("вже виконується")):
        resp = client.post(f"{BASE}", json=_body())
    assert resp.status_code == 409
    assert "виконується" in resp.json()["detail"]


def test_partially_busy_reports_skipped_channels(client, auth):
    from app.channels.orders_run import OrderSyncRunBusy

    def side_effect(channel, user_id, **kw):
        if channel == "prom":
            raise OrderSyncRunBusy("вже виконується")
        return 5

    with patch("app.api.admin.orders_sync.start_order_sync", side_effect=side_effect), \
         patch("app.api.admin.orders_sync.threading"):
        resp = client.post(f"{BASE}", json=_body())
    assert resp.status_code == 200
    body = resp.json()
    assert [c["channel"] for c in body["started"]] == ["rozetka"]
    assert [c["channel"] for c in body["skipped"]] == ["prom"]


def test_engine_rejects_a_normal_sync_while_a_backfill_runs(db_connection):
    """A live ORDERS_BACKFILL row must block a normal ORDERS start (409)."""
    import psycopg2.extras

    from app.channels.orders_run import (
        OrderSyncRunBusy, RUN_TYPE_BACKFILL, start_order_sync,
    )

    conn = db_connection
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    try:
        cur.execute("SELECT id FROM channels WHERE code='prom'")
        ch = cur.fetchone()
        if not ch:
            pytest.skip("prom channel not present in the test database")
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at)
               VALUES (%s, %s, 'RUNNING', 0, 0, '{}', NOW(), NOW(), NOW(), NOW())
               RETURNING id""",
            (ch["id"], RUN_TYPE_BACKFILL),
        )
        run_id = cur.fetchone()["id"]
        try:
            with pytest.raises(OrderSyncRunBusy):
                start_order_sync("prom", None, run_type="ORDERS")
            with pytest.raises(OrderSyncRunBusy):
                start_order_sync("prom", None, run_type=RUN_TYPE_BACKFILL)
        finally:
            cur.execute("DELETE FROM sync_runs WHERE id=%s", (run_id,))
    finally:
        conn.close()


def test_backfill_does_not_block_a_different_channel(db_connection):
    """Channels are independent: a prom run must not lock rozetka."""
    import psycopg2.extras

    from app.channels.orders_run import (
        RUN_TYPE_BACKFILL, start_order_sync,
    )

    conn = db_connection
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    try:
        cur.execute("SELECT id, code FROM channels WHERE code IN ('prom','rozetka')")
        rows = {r["code"]: r["id"] for r in cur.fetchall()}
        if "prom" not in rows or "rozetka" not in rows:
            pytest.skip("both channels are required for this test")
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at)
               VALUES (%s, %s, 'RUNNING', 0, 0, '{}', NOW(), NOW(), NOW(), NOW())
               RETURNING id""",
            (rows["prom"], RUN_TYPE_BACKFILL),
        )
        run_id = cur.fetchone()["id"]
        try:
            new_id = start_order_sync("rozetka", None,
                                      run_type=RUN_TYPE_BACKFILL)
            assert new_id
            cur.execute(
                "DELETE FROM sync_runs WHERE id=%s AND status='QUEUED'", (new_id,))
        finally:
            cur.execute("DELETE FROM sync_runs WHERE id=%s", (run_id,))
    finally:
        conn.close()


# ── Status endpoint ──────────────────────────────────────────────────────────

def test_status_without_any_run_reports_null_not_an_error(client, auth):
    with patch("app.api.admin.orders_sync.backfill_status") as st:
        st.return_value = {"items": [], "active": False, "max_days": 365}
        resp = client.get(f"{BASE}/status")
    assert resp.status_code == 200
    assert resp.json()["active"] is False


def test_status_rejects_unknown_channel(client, auth):
    assert client.get(f"{BASE}/status",
                      params={"channel": "amazon"}).status_code == 422


def test_status_reads_from_sync_runs_not_client_state(client, auth, db_connection):
    """Progress must survive a browser refresh, so it comes from the DB."""
    conn = db_connection
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    try:
        cur.execute("SELECT id FROM channels WHERE code='prom'")
        ch = cur.fetchone()
        if not ch:
            pytest.skip("prom channel missing")
        import json
        progress = json.dumps({
            "channel": "prom", "date_from": "2026-01-01", "date_to": "2026-03-31",
            "created": 3, "updated": 4, "skipped": 0, "errors": 0, "items": 7,
            "current_operation": "page 2",
        })
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at, finished_at)
               VALUES (%s, 'ORDERS_BACKFILL', 'RUNNING', 0, 7, %s, NOW(),
                       NOW(), NOW(), NOW(), NOW()) RETURNING id""",
            (ch["id"], progress),
        )
        run_id = cur.fetchone()["id"]
        try:
            body = client.get(f"{BASE}/status", params={"channel": "prom"}).json()
            item = body["items"][0]
            assert item["run_id"] == run_id
            assert item["status"] == "RUNNING"
            assert item["active"] is True
            assert item["processed"] == 7
            assert item["created"] == 3 and item["updated"] == 4
            assert item["date_from"] == "2026-01-01"
            assert item["date_to"] == "2026-03-31"
            assert item["current_operation"] == "page 2"
            # No invented denominator: total is None because the marketplace
            # did not report a totalCount for this run.
            assert item["total"] is None
            assert body["active"] is True
        finally:
            cur.execute("DELETE FROM sync_runs WHERE id=%s", (run_id,))
    finally:
        conn.close()


def test_status_reports_a_terminal_run_as_inactive(client, auth, db_connection):
    conn = db_connection
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    try:
        cur.execute("SELECT id FROM channels WHERE code='rozetka'")
        ch = cur.fetchone()
        if not ch:
            pytest.skip("rozetka channel missing")
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at, finished_at)
               VALUES (%s, 'ORDERS_BACKFILL', 'SUCCEEDED', 120, 120,
                       '{"created": 90, "updated": 30, "errors": 0, "items": 200}',
                       NOW(), NOW(), NOW(), NOW(), NOW()) RETURNING id""",
            (ch["id"],),
        )
        run_id = cur.fetchone()["id"]
        try:
            body = client.get(f"{BASE}/status", params={"channel": "rozetka"}).json()
            item = body["items"][0]
            assert item["status"] == "SUCCEEDED"
            assert item["active"] is False
            assert item["created"] == 90 and item["updated"] == 30
            assert item["errors"] == 0
            assert body["active"] is False
        finally:
            cur.execute("DELETE FROM sync_runs WHERE id=%s", (run_id,))
    finally:
        conn.close()


def test_status_never_exposes_credentials_or_customer_data(client, auth, db_connection):
    conn = db_connection
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    try:
        cur.execute("SELECT id FROM channels WHERE code='prom'")
        ch = cur.fetchone()
        if not ch:
            pytest.skip("prom channel missing")
        # A run whose progress contains a PII-bearing log and a secret-looking
        # string must not have either echoed back to the browser.
        import json
        progress = json.dumps({
            "created": 1, "errors": 0,
            "logs": [{"message": "buyer Ганна email@example.com phone +380"}],
        })
        cur.execute(
            """INSERT INTO sync_runs (channel_id, run_type, status, total_count,
                 processed_count, progress_json, heartbeat_at, started_at,
                 created_at, updated_at)
               VALUES (%s, 'ORDERS_BACKFILL', 'SUCCEEDED', 1, 1, %s, NOW(),
                       NOW(), NOW(), NOW()) RETURNING id""",
            (ch["id"], progress),
        )
        run_id = cur.fetchone()["id"]
        try:
            text = client.get(f"{BASE}/status", params={"channel": "prom"}).text
            for forbidden in ("Ганна", "email@example.com", "+380",
                              "api_key", "token", "password", "secret"):
                assert forbidden.lower() not in text.lower(), forbidden
        finally:
            cur.execute("DELETE FROM sync_runs WHERE id=%s", (run_id,))
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
# Idempotency + error isolation against the REAL database.
# These run the actual engine save path, so they prove repeated backfill does
# not duplicate orders or order items. No marketplace HTTP is involved.
# ══════════════════════════════════════════════════════════════════════════


def _rozetka_payload(order_id: int, item_id: int, day: int = 10) -> dict:
    """A real-shaped Rozetka order: status_group 2 == completed (a sale)."""
    return {
        "id": order_id, "status": 6, "status_group": 2,
        "created": f"2026-03-{day:02d} 10:00:00", "created_type": "m",
        "cost_with_discount": "500.00", "total_quantity": 2,
        "purchases": [{"item_id": item_id, "quantity": 2,
                       "cost_with_discount": "500.00",
                       "price_with_discount": "250.00", "status": 1}],
    }


def _snapshot(db_connection) -> dict:
    import psycopg2.extras
    cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("""SELECT count(*) AS c FROM orders
                   WHERE external_order_id IS NOT NULL""")
    orders = cur.fetchone()["c"]
    cur.execute("""SELECT count(*) AS c FROM order_items
                   WHERE order_id IN (SELECT id FROM orders
                                      WHERE external_order_id IS NOT NULL)""")
    items = cur.fetchone()["c"]
    cur.execute("""SELECT count(*) AS c FROM (
                      SELECT 1 FROM orders WHERE external_order_id IS NOT NULL
                      GROUP BY channel_code, external_order_id HAVING count(*)>1
                   ) d""")
    dupes = cur.fetchone()["c"]
    cur.close()
    return {"orders": orders, "items": items, "dupes": dupes}


def test_repeated_backfill_never_duplicates_orders_or_items(db_connection):
    """Run the same window twice; counts must be identical the second time."""
    from app.channels.rozetka.orders import save_orders

    payloads = [_rozetka_payload(770001, 900001), _rozetka_payload(770002, 900002, 11)]
    try:
        first = save_orders(payloads)
        assert first["created"] == 2
        snap1 = _snapshot(db_connection)

        second = save_orders(payloads)          # identical payload, again
        snap2 = _snapshot(db_connection)

        assert second["created"] == 0
        assert second["updated"] == 2
        # No new order rows and no new item rows from the repeat run.
        assert snap2["orders"] == snap1["orders"]
        assert snap2["items"] == snap1["items"]
        assert snap2["dupes"] == 0
    finally:
        cur = db_connection.cursor()
        cur.execute("DELETE FROM order_items WHERE order_id IN "
                    "(SELECT id FROM orders WHERE external_order_id IN "
                    "('770001','770002'))")
        cur.execute("DELETE FROM orders WHERE external_order_id IN "
                    "('770001','770002')")
        db_connection.commit()


def test_repeated_backfill_keeps_stable_order_and_external_ids(db_connection):
    """Existing local ids must survive a repeat run (update in place)."""
    import psycopg2.extras
    from app.channels.rozetka.orders import save_orders

    payload = _rozetka_payload(770003, 900003, 12)
    try:
        save_orders([payload])
        cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""SELECT id, external_order_id, total_amount FROM orders
                       WHERE channel_code='rozetka' AND external_order_id='770003'""")
        first = cur.fetchone()
        cur.close()
        assert first is not None

        save_orders([payload])
        cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""SELECT id, external_order_id, total_amount FROM orders
                       WHERE channel_code='rozetka' AND external_order_id='770003'""")
        second = cur.fetchone()
        cur.close()
        assert second["id"] == first["id"], "the local row must be updated, not replaced"
        assert second["external_order_id"] == "770003"
        assert second["total_amount"] == first["total_amount"]
    finally:
        cur = db_connection.cursor()
        cur.execute("DELETE FROM order_items WHERE order_id IN "
                    "(SELECT id FROM orders WHERE external_order_id='770003')")
        cur.execute("DELETE FROM orders WHERE external_order_id='770003'")
        db_connection.commit()


def test_order_with_no_purchases_stays_zero_items_on_repeat(db_connection):
    """Rozetka may return no lines; that must stay 0 items, never invented ones."""
    import psycopg2.extras
    from app.channels.rozetka.orders import save_orders

    no_items = {"id": 770004, "status": 4, "status_group": 1,
                "created": "2026-03-13 10:00:00", "items_photos": [],
                "cost_with_discount": "100.00", "total_quantity": 1}
    try:
        save_orders([no_items])
        save_orders([no_items])          # the important second run

        cur = db_connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""SELECT count(*) AS c FROM orders
                       WHERE external_order_id='770004'""")
        assert cur.fetchone()["c"] == 1
        cur.execute("""SELECT count(*) AS c FROM order_items WHERE order_id IN
                       (SELECT id FROM orders WHERE external_order_id='770004')""")
        assert cur.fetchone()["c"] == 0, "no lines means 0 items, never fabricated"
        cur.close()
    finally:
        cur = db_connection.cursor()
        cur.execute("DELETE FROM order_items WHERE order_id IN "
                    "(SELECT id FROM orders WHERE external_order_id='770004')")
        cur.execute("DELETE FROM orders WHERE external_order_id='770004'")
        db_connection.commit()


def test_a_malformed_order_does_not_abort_the_run(db_connection):
    """Error isolation: healthy orders are stored even beside a broken one.

    The engine defends on two levels, and BOTH are acceptable outcomes as long
    as a single bad order never takes the healthy ones down:

      * a structurally broken payload (purchases not a list) is tolerated and
        stored as an order with zero items -- the `isinstance` guards degrade
        safely rather than raising;
      * a payload that genuinely raises is caught per-order, rolled back on its
        own, recorded in `errors`, and the run continues.

    What must never happen is losing the good orders or a half-written order.
    """
    from app.channels.rozetka.orders import save_orders

    good_a = _rozetka_payload(770010, 900010, 14)
    good_b = _rozetka_payload(770012, 900012, 15)
    malformed = {"id": 770011, "status": 6, "status_group": 2,
                 "created": "2026-03-14 10:00:00",
                 "purchases": {"not": "a list"}}
    try:
        stats = save_orders([good_a, malformed, good_b])
        assert stats["created"] == 3, "every order in the batch is stored"

        cur = db_connection.cursor()
        cur.execute("""SELECT external_order_id, count(*) AS c FROM orders
                       WHERE external_order_id IN ('770010','770011','770012')
                       GROUP BY 1""")
        rows = {r[0]: r[1] for r in cur.fetchall()}
        db_connection.commit()
        # The two healthy orders definitely exist, exactly once each.
        assert rows.get("770010") == 1
        assert rows.get("770012") == 1
        # And the broken one, whether tolerated or rejected, is never duplicated.
        assert rows.get("770011", 1) == 1
    finally:
        cur = db_connection.cursor()
        cur.execute("DELETE FROM order_items WHERE order_id IN "
                    "(SELECT id FROM orders WHERE external_order_id IN "
                    "('770010','770011','770012'))")
        cur.execute("DELETE FROM orders WHERE external_order_id IN "
                    "('770010','770011','770012')")
        db_connection.commit()
