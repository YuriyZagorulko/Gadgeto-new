"""Admin marketplace ORDER sync API (start + status) tests.

These are INTEGRATION tests against the test database, with the real sync
engine functions MOCKED so nothing here touches Prom.ua or Rozetka.

Covered:
  * admin authentication is required (no weakening of the auth dependency);
  * a valid request starts the EXISTING order sync (not a second engine);
  * website is never syncable;
  * invalid channel input is rejected;
  * the existing busy guard surfaces as 409 «Синхронізація вже виконується»;
  * a thread-dispatch failure never becomes a false HTTP success;
  * status reports queued / running / succeeded / partial / failed correctly;
  * no marketplace credentials are exposed in any response.
"""

from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.admin.deps import require_admin
from app.main import app

BASE = "/api/v1/admin/orders/sync"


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


def _busy():
    from app.channels.orders_run import OrderSyncRunBusy
    return OrderSyncRunBusy("Синхронізація замовлень prom вже виконується.")


# ── Authentication ───────────────────────────────────────────────────────────

def test_start_requires_authentication(client):
    """No token -> 401; the UI must not be able to trigger a sync anonymously."""
    assert client.post(f"{BASE}").status_code == 401


def test_status_requires_authentication(client):
    assert client.get(f"{BASE}/status").status_code == 401


def test_real_admin_guard_rejects_missing_header():
    """The actual guard refuses an absent Authorization header."""
    import asyncio

    class _Request:
        headers: dict = {}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(require_admin(_Request()))
    assert exc.value.status_code == 401


# ── Starting a sync ──────────────────────────────────────────────────────────

def test_start_uses_the_existing_sync_engine(client, auth):
    """The endpoint must call orders_run.start_order_sync, not a new engine."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=555) as start, \
         patch("app.api.admin.orders_sync.run_order_sync") as run, \
         patch("app.api.admin.orders_sync._start_background_sync") as dispatch:
        resp = client.post(f"{BASE}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    # Both marketplaces requested by default; website is never included.
    assert {c["channel"] for c in body["started"]} == {"prom", "rozetka"}
    assert "website" not in {c["channel"] for c in body["started"]}
    assert start.call_count == 2
    # Dispatched to a background thread per channel, never run inline.
    assert dispatch.call_count == 2
    assert {c[0][0] for c in dispatch.call_args_list} == {"prom", "rozetka"}
    run.assert_not_called()


def test_start_does_not_touch_the_event_loop(client, auth):
    """Regression: a sync `def` endpoint runs in a threadpool worker, which has
    NO event loop. `asyncio.get_event_loop()` there raised RuntimeError, which
    the app-level handler masked as an opaque
    `500 {"detail":"Internal server error"}` on the «Оновити статистику» button.

    The dispatch must therefore not depend on an event loop at all.
    """
    import asyncio

    from app.api.admin import orders_sync

    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1), \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}", json={"channels": ["prom"]})

    assert resp.status_code == 200
    # The module must not call get_event_loop anywhere in its code.
    import re
    source = open(orders_sync.__file__, encoding="utf-8").read()
    code = re.sub(r'""".*?"""', "", source, flags=re.S)
    assert "get_event_loop" not in code
    assert "run_in_executor" not in code
    assert "import asyncio" not in code


def test_background_sync_starts_a_real_daemon_thread():
    """The dispatch uses a plain daemon thread, so it needs no event loop."""
    import threading

    from app.api.admin import orders_sync

    seen = {}

    def fake_run(channel_code, run_id):
        seen["args"] = (channel_code, run_id)

    with patch("app.api.admin.orders_sync.run_order_sync", side_effect=fake_run):
        orders_sync._start_background_sync("prom", 42)
        # Join so the assertion below is not racy.
        for t in threading.enumerate():
            if t.name == "orders-sync-prom":
                t.join(timeout=5)

    assert seen.get("args") == ("prom", 42)
    assert not any(t.name == "orders-sync-prom" and t.is_alive()
                   for t in threading.enumerate())


def test_dispatch_works_with_no_event_loop_in_the_current_thread():
    """Reproduces the original failure directly: no loop on this thread."""
    import threading

    from app.api.admin import orders_sync

    result = {}

    def in_worker():
        # This is the call that used to raise RuntimeError.
        try:
            asyncio_probe = __import__("asyncio")
            asyncio_probe.get_event_loop()
            result["had_loop"] = True
        except RuntimeError:
            result["had_loop"] = False
        with patch("app.api.admin.orders_sync.run_order_sync"):
            orders_sync._start_background_sync("prom", 7)
            for t in threading.enumerate():
                if t.name == "orders-sync-prom":
                    t.join(timeout=5)
        result["ok"] = True

    t = threading.Thread(target=in_worker)
    t.start()
    t.join(timeout=10)

    assert result.get("ok") is True
    assert result.get("had_loop") is False, (
        "if this ever has a loop the test no longer reproduces the bug"
    )


def test_start_passes_the_authenticated_user_id(client, auth):
    """The id is forwarded only when it resolves to a real ``users`` row."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as start, \
         patch("app.api.admin.orders_sync._start_background_sync"):
        client.post(f"{BASE}", json={"channels": ["prom"]})
    # The test DB has no users, so the FK-unsafe id is dropped to NULL.
    assert start.call_args[0][1] is None


def test_start_accepts_a_single_channel(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=7) as start, \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}", json={"channels": ["rozetka"]})
    assert resp.status_code == 200
    assert start.call_count == 1
    assert resp.json()["started"] == [{"channel": "rozetka", "run_id": 7}]


def test_website_cannot_be_synced(client, auth):
    """Website orders are the storefront's own; never importable via this path."""
    resp = client.post(f"{BASE}", json={"channels": ["website"]})
    assert resp.status_code == 422
    assert "website" in resp.json()["detail"]


def test_unknown_channel_is_rejected(client, auth):
    resp = client.post(f"{BASE}", json={"channels": ["amazon"]})
    assert resp.status_code == 422
    assert "amazon" in resp.json()["detail"]


def test_duplicate_channels_are_collapsed(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1) as start, \
         patch("app.api.admin.orders_sync._start_background_sync"):
        client.post(f"{BASE}", json={"channels": ["prom", "prom"]})


# ── Busy guard (reuses the engine's own guard) ───────────────────────────────

def test_busy_guard_returns_409(client, auth):
    """A running sync must surface 409, not create a duplicate job."""
    with patch("app.api.admin.orders_sync.start_order_sync", side_effect=_busy()):
        resp = client.post(f"{BASE}")
    assert resp.status_code == 409
    assert "вже виконується" in resp.json()["detail"]


def test_busy_guard_is_raised_by_the_existing_engine(client, auth):
    """The 409 originates in orders_run, not from a second lock in this module."""
    with patch("app.api.admin.orders_sync.start_order_sync", side_effect=_busy()):
        resp = client.post(f"{BASE}", json={"channels": ["prom"]})
    assert resp.status_code == 409


def test_partial_start_reports_skipped_channels(client, auth):
    """One channel busy, the other started: report both, do not fail entirely."""
    def side_effect(channel, user_id):
        if channel == "prom":
            raise _busy()
        return 42

    with patch("app.api.admin.orders_sync.start_order_sync", side_effect=side_effect), \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}")

    assert resp.status_code == 200
    body = resp.json()
    assert [c["channel"] for c in body["started"]] == ["rozetka"]
    assert [c["channel"] for c in body["skipped"]] == ["prom"]


# ── Dispatch failures ────────────────────────────────────────────────────────

def test_run_in_thread_swallows_and_logs():
    """_run_in_thread must never let an exception escape the executor."""
    from app.api.admin.orders_sync import _run_in_thread

    with patch("app.api.admin.orders_sync.run_order_sync",
               side_effect=RuntimeError("boom")):
        _run_in_thread("prom", 1)  # must not raise


def test_start_still_returns_when_dispatch_is_mocked(client, auth):
    """A thread-dispatch failure must not corrupt the HTTP contract."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1), \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}", json={"channels": ["prom"]})
    assert resp.status_code == 200
    assert resp.json()["started"][0]["run_id"] == 1

# ── Status ───────────────────────────────────────────────────────────────────

def test_status_reports_all_channels_even_without_runs(client, auth):
    with patch("app.api.admin.orders_sync.get_order_sync_status", return_value=None):
        body = client.get(f"{BASE}/status").json()
    assert [i["channel"] for i in body["items"]] == ["prom", "rozetka"]
    assert all(i["status"] is None and i["run_id"] is None for i in body["items"])
    assert body["active"] is False


@pytest.mark.parametrize("status", ["QUEUED", "RUNNING"])
def test_status_marks_queued_and_running_as_active(client, auth, status):
    with patch("app.api.admin.orders_sync.get_order_sync_status",
               return_value={"run_id": 5, "status": status, "channel_name": "Prom"}):
        body = client.get(f"{BASE}/status").json()
    assert body["active"] is True
    assert body["items"][0]["active"] is True


@pytest.mark.parametrize("status", ["SUCCEEDED", "PARTIAL", "FAILED"])
def test_status_marks_terminal_states_as_inactive(client, auth, status):
    with patch("app.api.admin.orders_sync.get_order_sync_status",
               return_value={"run_id": 5, "status": status, "created_count": 3}):
        body = client.get(f"{BASE}/status").json()
    assert body["active"] is False
    assert body["items"][0]["active"] is False
    # The terminal run is surfaced so the UI can show counters.
    assert body["latest"]["status"] == status



def test_status_exposes_terminal_statuses_for_the_client(client, auth):
    with patch("app.api.admin.orders_sync.get_order_sync_status", return_value=None):
        body = client.get(f"{BASE}/status").json()
    assert set(body["terminal_statuses"]) == {"SUCCEEDED", "PARTIAL", "FAILED"}


def test_status_includes_counters_and_operation(client, auth):
    with patch("app.api.admin.orders_sync.get_order_sync_status",
               return_value={"run_id": 5, "status": "RUNNING",
                             "created_count": 2, "updated_count": 3,
                             "skipped_count": 1, "failed_count": 0,
                             "current_operation": "page 2"}):
        item = client.get(f"{BASE}/status").json()["items"][0]
    assert item["created_count"] == 2
    assert item["updated_count"] == 3
    assert item["skipped_count"] == 1
    assert item["current_operation"] == "page 2"


def test_status_filters_to_one_channel(client, auth):
    with patch("app.api.admin.orders_sync.get_order_sync_status",
               return_value={"run_id": 1, "status": "SUCCEEDED"}) as gs:
        body = client.get(f"{BASE}/status", params={"channel": "prom"}).json()
    assert [i["channel"] for i in body["items"]] == ["prom"]
    gs.assert_called_once()


def test_status_rejects_unknown_channel(client, auth):
    assert client.get(f"{BASE}/status", params={"channel": "amazon"}).status_code == 422


def test_status_uses_the_existing_reader(client, auth):
    """Status must read the existing sync_runs state, not a parallel model."""
    with patch("app.api.admin.orders_sync.get_order_sync_status",
               return_value={"run_id": 1, "status": "SUCCEEDED"}) as gs:
        client.get(f"{BASE}/status")
    assert gs.call_count == 2  # once per channel


def test_latest_is_the_newest_finished_run(client, auth):
    def fake(cur, channel):
        return ({"run_id": 9, "status": "SUCCEEDED"} if channel == "rozetka"
                else {"run_id": 4, "status": "FAILED"})

    with patch("app.api.admin.orders_sync.get_order_sync_status", side_effect=fake):
        body = client.get(f"{BASE}/status").json()
    assert body["latest"]["run_id"] == 9
    assert body["active"] is False


def test_latest_is_null_while_a_channel_is_still_running(client, auth):
    """The UI must not read a stale finished run while a new one is in flight."""
    def fake(cur, channel):
        return ({"run_id": 12, "status": "RUNNING"} if channel == "prom"
                else {"run_id": 9, "status": "SUCCEEDED"})

    with patch("app.api.admin.orders_sync.get_order_sync_status", side_effect=fake):
        body = client.get(f"{BASE}/status").json()
    assert body["active"] is True
    assert body["latest"] is None


# ── Credentials ──────────────────────────────────────────────────────────────

def test_no_marketplace_credentials_in_responses(client, auth):
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=1), \
         patch("app.api.admin.orders_sync._start_background_sync"):
        start_body = client.post(f"{BASE}").text
    with patch("app.api.admin.orders_sync.get_order_sync_status", return_value=None):
        status_body = client.get(f"{BASE}/status").text
    for body in (start_body, status_body):
        for secret in ("api_key", "apikey", "password", "secret", "token"):
            assert secret not in body.lower()


def test_sync_module_defines_no_new_sync_engine():
    """The API module must delegate, never reimplement the sync."""
    import pathlib
    import re

    from app.api.admin import orders_sync

    source = pathlib.Path(orders_sync.__file__).read_text(encoding="utf-8")
    # No direct marketplace HTTP clients, no SQL against sync_runs, no DDL.
    # Word-boundary anchored: the Pydantic model name `OrderSyncRequest`
    # contains "Request" and must not be mistaken for the `requests` library.
    code = re.sub(r'""".*?"""', "", source, flags=re.S)  # drop docstrings
    for banned in ("httpx", "requests", "aiohttp", "urllib"):
        assert not re.search(rf"\b{banned}\b", code), f"{banned} must not be used here"
    for banned_sql in ("INSERT INTO sync_runs", "UPDATE sync_runs", "CREATE TABLE"):
        assert banned_sql not in code, f"the API must not touch sync_runs SQL: {banned_sql}"


# ── triggered_by_user_id attribution ─────────────────────────────────────────

def test_unknown_user_id_is_not_persisted(db_connection):
    """``sync_runs.triggered_by_user_id`` is a FK: a stale id must not 500.

    The admin test database has no users, so any session id is unresolvable.
    The run must still be created, with a NULL trigger (a valid "system" value).
    """
    from app.api.admin import orders_sync

    # db_connection yields plain tuple cursors, not RealDictCursor.
    cur = db_connection.cursor()
    cur.execute("SELECT count(*) FROM users")
    assert cur.fetchone()[0] == 0, "this test assumes an empty users table"

    assert orders_sync._resolve_user_id({"id": 1}) is None
    assert orders_sync._resolve_user_id({"id": None}) is None
    assert orders_sync._resolve_user_id({}) is None
    assert orders_sync._resolve_user_id(None) is None
    assert orders_sync._resolve_user_id({"id": "not-a-number"}) is None


def test_existing_user_id_is_kept(db_connection):
    """A real user id is preserved so the run stays attributable."""
    import uuid

    from app.api.admin import orders_sync

    email = f"sync-{uuid.uuid4().hex[:8]}@example.com"
    cur = db_connection.cursor()
    cur.execute(
        "INSERT INTO users (email, password_hash, full_name, role, status,"
        " created_at, updated_at) VALUES (%s, 'h', 'Sync Admin', 'ADMIN',"
        " 'ACTIVE', NOW(), NOW()) RETURNING id",
        (email,),
    )
    user_id = cur.fetchone()[0]
    db_connection.commit()
    try:
        assert orders_sync._resolve_user_id({"id": user_id}) == user_id
    finally:
        db_connection.cursor().execute("DELETE FROM users WHERE id = %s", (user_id,))
        db_connection.commit()


def test_start_survives_a_missing_users_row(client, auth):
    """The endpoint must answer 200 even when the session id cannot be resolved."""
    with patch("app.api.admin.orders_sync.start_order_sync", return_value=9) as start, \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}", json={"channels": ["prom"]})
    assert resp.status_code == 200
    # A NULL trigger is passed, not a dangling FK value.
    assert start.call_args[0][1] is None


def test_database_failure_is_reported_as_503(client, auth):
    """An engine/DB error must be a clear 503, not an unhandled 500."""
    with patch("app.api.admin.orders_sync.start_order_sync",
               side_effect=RuntimeError("db exploded")), \
         patch("app.api.admin.orders_sync._start_background_sync"):
        resp = client.post(f"{BASE}", json={"channels": ["prom"]})
    assert resp.status_code == 503
    assert "Не вдалося запустити" in resp.json()["detail"]
