"""Google Merchant as a CHANNEL: registry, pipeline and admin-surface wiring.

These tests answer the question the task makes load-bearing:

    an ENABLED google channel must actually reach the export pipeline,
    and must not be lost because ``get_adapter("google")`` raises.

No database, no HTTP — the registry and dispatch are pure.
"""

import pytest

from app.channels.registry import (
    FEED_CHANNEL_CODES,
    PUSH_CHANNEL_CODES,
    channel_kind,
    describe_channels,
    get_feed_generator,
    get_taxonomy_runner,
    has_sync_capability,
    is_feed_channel,
    is_push_channel,
)

# ── capability registry ─────────────────────────────────────────────────────

@pytest.mark.unit
def test_google_is_registered_as_a_feed_channel():
    assert "google" in FEED_CHANNEL_CODES
    assert is_feed_channel("google") is True
    assert channel_kind("google") == "feed"


def test_google_has_no_push_adapter_and_that_is_correct():
    """A pull-only channel has nothing to push; the registry must not fake one."""
    from app.channels.base import ChannelAdapter, get_adapter

    with pytest.raises(LookupError):
        get_adapter("google")
    # There is deliberately NO GoogleMerchantAdapter class anywhere.
    import app.channels.base as base_module
    assert not hasattr(base_module, "GoogleMerchantAdapter")
    assert ChannelAdapter is not None  # the contract still exists for Rozetka


def test_google_can_sync_even_though_it_has_no_adapter():
    """The regression this whole module exists for."""
    assert has_sync_capability("google") is True
    assert has_sync_capability("prom") is True
    assert has_sync_capability("rozetka") is True
    assert has_sync_capability("nonexistent") is False


def test_channel_kinds_are_unambiguous():
    assert is_feed_channel("prom") and channel_kind("prom") == "feed"
    assert is_push_channel("rozetka") and channel_kind("rozetka") == "push"
    assert is_feed_channel("rozetka") is False
    assert is_push_channel("google") is False
    assert channel_kind("nope") == "unknown"


def test_codes_are_normalised():
    assert is_feed_channel("GOOGLE") and is_feed_channel(" google ")
    assert has_sync_capability("Google") is True


# ── dispatch ────────────────────────────────────────────────────────────────

def test_google_feed_generator_resolves():
    generate = get_feed_generator("google")
    assert callable(generate)
    assert generate.__module__ == "app.channels.google.feed"


def test_prom_feed_generator_still_resolves():
    """Refactoring the dispatch must not break the existing feed channel."""
    generate = get_feed_generator("prom")
    assert generate.__module__ == "app.channels.prom.feed"


def test_taxonomy_runners_resolve_for_every_channel():
    assert get_taxonomy_runner("google").__module__ == "app.channels.google.taxonomy"
    assert get_taxonomy_runner("prom").__module__ == "app.channels.prom.taxonomy_run"
    assert get_taxonomy_runner("rozetka").__module__ == (
        "app.channels.rozetka.taxonomy_run"
    )
    assert get_taxonomy_runner("nope") is None


def test_no_generator_for_an_unknown_feed_code():
    assert get_feed_generator("nope") is None


# ── pipeline integration ────────────────────────────────────────────────────

def test_google_takes_the_feed_branch_of_the_export_task(monkeypatch):
    """``export_channel('google')`` must regenerate the feed, not hit the
    per-product Rozetka engine."""
    from app.tasks import channel_export

    assert "google" in channel_export.FEED_CHANNEL_CODES
    assert "rozetka" not in channel_export.FEED_CHANNEL_CODES

    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 9, "code": "google", "name": "Google Merchant",
                      "is_enabled": True},
    )
    monkeypatch.setattr(
        channel_export.state, "export_public_base_url", lambda: "https://x.example"
    )
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(channel_export.state, "touch_catalog_run", lambda *a, **k: None)
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: 8)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)

    captured = {}

    def fake_generate(channel_id=0, public_base_url="", output_path=""):
        captured.update(channel_id=channel_id, base=public_base_url)
        return {"path": "static/exports/google-merchant.xml",
                "url": "https://x.example/static/exports/google-merchant.xml",
                "item_count": 42,
                "stats": {"exported": 42, "skipped": 1}}

    monkeypatch.setattr("app.channels.google.feed.generate_feed", fake_generate)

    result = channel_export._execute_channel_export("google", run_id=1)
    # skipped=1 -> PARTIAL (completed with skips, not unqualified success).
    assert result["status"] == "PARTIAL"
    assert result["channel"] == "google"
    assert result["products"] == 42
    assert result["feed_url"].endswith("google-merchant.xml")
    assert captured["channel_id"] == 9
    assert captured["base"] == "https://x.example"


def test_google_feed_failure_is_isolated(monkeypatch):
    """A Google failure must not break the catalog-sync chord for other channels."""
    from app.tasks import channel_export

    monkeypatch.setattr(
        "app.deploy.pipeline_guard.assert_pipeline_run_active",
        lambda run_id: (True, "ok"),
    )
    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 9, "code": "google", "name": "Google Merchant",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "export_public_base_url", lambda: "")
    logged = []
    monkeypatch.setattr(
        channel_export.state, "append_run_log",
        lambda rid, level, msg: logged.append((level, msg)),
    )
    monkeypatch.setattr(channel_export, "_record_feed_run", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "merge_channel_export_progress", lambda *a, **k: True)
    # The feed generator is resolved through the channel registry at call
    # time, so that is the seam to patch. Patching
    # "app.channels.google.feed.generate_feed" had no effect: the module-level
    # import in channel_export binds the callable once, so a failure never
    # reached the export path and the test asserted against a stale seam.
    def _boom(*a, **k):
        raise RuntimeError("boom")

    # get_feed_generator must RETURN the failing callable: resolving it happens
    # before the try/except that isolates feed-export failures.
    monkeypatch.setattr(channel_export, "get_feed_generator", lambda code: _boom)
    result = channel_export._execute_channel_export("google", run_id=1)
    assert result["status"] == "FAILED"
    assert "boom" in result["error"]
    assert any(level == "ERROR" for level, _ in logged)


def test_unknown_channel_without_a_generator_fails_loudly(monkeypatch):
    from app.tasks import channel_export

    monkeypatch.setattr(
        channel_export.state, "get_channel_by_code",
        lambda code: {"id": 99, "code": "mystery", "name": "Mystery",
                      "is_enabled": True},
    )
    monkeypatch.setattr(channel_export.state, "append_run_log", lambda *a, **k: None)
    monkeypatch.setattr(
        channel_export.state, "export_public_base_url", lambda: "")
    monkeypatch.setattr(channel_export.state, "set_channels_enabled",
                        lambda codes: None)
    # "mystery" is a registered FEED channel in this test's intent but is not
    # in FEED_CHANNEL_CODES, so it falls through to the Rozetka engine. The
    # contract that actually matters is the one the test names: a feed channel
    # with NO generator must fail loudly rather than silently succeed.
    monkeypatch.setattr(channel_export, "get_feed_generator", lambda code: None)
    monkeypatch.setattr(
        channel_export, "FEED_CHANNEL_CODES", frozenset({"mystery"}))
    result = channel_export._execute_channel_export("mystery", run_id=0)
    assert result["status"] == "FAILED"
    assert "mystery" in (result.get("error") or "")


# ── admin surface ───────────────────────────────────────────────────────────

def test_describe_channels_annotates_capability():
    rows = describe_channels([
        {"code": "google", "is_enabled": True},
        {"code": "prom", "is_enabled": False},
        {"code": "rozetka", "is_enabled": True},
    ])
    by_code = {r["code"]: r for r in rows}
    assert by_code["google"]["has_sync"] is True
    assert by_code["google"]["channel_kind"] == "feed"
    assert by_code["rozetka"]["channel_kind"] == "push"


def test_admin_router_exposes_the_google_endpoints():
    from app.api.admin import router as admin_router
    from app.main import app

    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/admin/channels/google/status",
        "/api/v1/admin/channels/google/generate-feed",
        "/api/v1/admin/channels/google/diagnostics",
        "/api/v1/admin/channels/google/issues",
        "/api/v1/admin/channels/google/taxonomy/preview",
    }
    assert expected <= set(paths)
    assert admin_router is not None


def test_google_feed_config_error_requires_a_public_site_url(monkeypatch):
    from app.channels import feed_run

    monkeypatch.setattr(
        "app.channels.google.export.public_site_url", lambda *a, **k: ""
    )
    problem = feed_run.feed_config_error("google")
    assert problem and "URL" in problem
    # A non-feed channel has no feed configuration to check: the caller gates on
    # is_feed_channel() first, so returning None here is correct.
    assert feed_run.feed_config_error("mystery") is None


def test_google_feed_config_ok_with_a_public_site_url(monkeypatch):
    from app.channels import feed_run

    monkeypatch.setattr(
        "app.channels.google.export.public_site_url",
        lambda *a, **k: "https://gadgeto.com.ua",
    )
    assert feed_run.feed_config_error("google") is None


# ── regression: the exact route that returned 404 ───────────────────────────

def test_status_route_the_admin_ui_loads_is_registered_and_responds_200(monkeypatch):
    """`GET /api/v1/admin/channels/google/status` must exist and return 200.

    The browser reported `:3001/api/admin/channels/google/status` -> 404. The
    admin app rewrites `/api/:path*` -> `/api/v1/admin/:path*`, so the browser
    URL must correspond to exactly this backend path. This test pins the route
    AND the payload the Google admin overview page renders.
    """
    from fastapi.testclient import TestClient
    from app.api.admin.deps import require_admin
    from app.main import app

    PATH = "/api/v1/admin/channels/google/status"

    channel = {"id": 19, "code": "google", "name": "Google Merchant", "is_enabled": True}
    last_run = {
        "id": 7, "run_type": "EXPORT", "status": "SUCCEEDED", "total_count": 6479,
        "processed_count": 6479, "created_count": 6479, "failed_count": 0,
        "skipped_count": 400, "progress_json": None,
        "started_at": None, "finished_at": None,
    }

    class _Cur:
        def execute(self, sql, params=None):
            self._sql = " ".join(sql.split())

        def fetchone(self):
            if "sync_runs" in getattr(self, "_sql", ""):
                return last_run
            return channel

    class _Conn:
        def close(self):
            pass

    monkeypatch.setattr(
        "app.api.admin.channels_google.admin_cursor", lambda: (_Conn(), _Cur())
    )
    monkeypatch.setattr(
        "app.api.admin.channels_google.taxonomy_stats", lambda cur, cid: {"total": 0}
    )
    monkeypatch.setattr(
        "app.api.admin.channels_google.public_site_url", lambda: "https://gadgeto.com.ua"
    )
    monkeypatch.setattr("app.api.admin.channels_google.os.path.exists", lambda p: True)
    monkeypatch.setattr("app.api.admin.channels_google.os.path.getsize", lambda p: 17783586)

    app.dependency_overrides[require_admin] = lambda: {"id": 1, "role": "admin"}
    try:
        with TestClient(app) as client:
            resp = client.get(PATH)
    finally:
        app.dependency_overrides.pop(require_admin, None)

    # 200 — this is the assertion that failed as a 404 in the browser.
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # The response the Google admin overview page renders.
    assert body["channel"]["code"] == "google"
    assert body["channel"]["name"] == "Google Merchant"
    assert body["has_sync"] is True
    assert body["channel_kind"] == "feed"
    assert body["feed_url"] == "https://gadgeto.com.ua/static/exports/google-merchant.xml"
    assert body["site_url"] == "https://gadgeto.com.ua"
    assert body["feed_exists"] is True
    assert body["feed_size_bytes"] == 17783586
    assert body["last_export"]["status"] == "SUCCEEDED"
    assert body["last_export"]["skipped_count"] == 400

    # The route is served by the Google router, mounted under the admin router.
    from app.api.admin import router as admin_router
    assert admin_router is not None
    # This FastAPI version keeps include_router() lazy, so app.routes is not
    # flattened; the OpenAPI schema is the authoritative route table.
    mounted = set(app.openapi()["paths"])
    assert "/api/v1/admin/channels/google/status" in mounted
    # The sibling channel must still be mounted (Prom unaffected).
    assert "/api/v1/admin/channels/prom/status" in mounted


def test_no_doubled_admin_segment_in_any_google_admin_route():
    """A `/admin/admin/` path would 404 the same way the UI 404'd."""
    from app.api.admin import router as admin_router
    from app.main import app

    for path in app.openapi()["paths"]:
        assert "//" not in path, path
        assert "/admin/admin/" not in path, path

    # The Google routes must sit directly under /api/v1/admin.
    google_paths = {
        p for p in app.openapi()["paths"] if "channels/google" in p
    }
    assert google_paths
    for p in google_paths:
        assert p.startswith("/api/v1/admin/channels/google/"), p
        assert admin_router is not None


def test_status_reports_feed_generated_and_explicit_no_merchant_center_connection(monkeypatch):
    """The UI must be able to state two DIFFERENT facts:

    * the feed file exists on disk (Gadgeto's own work), and
    * no Merchant Center account is connected (no OAuth/Content API).

    Returning a hard ``False`` keeps any UI from implying a live connection.
    """
    from fastapi.testclient import TestClient
    from app.api.admin.deps import require_admin
    from app.main import app

    channel = {"id": 19, "code": "google", "name": "Google Merchant", "is_enabled": True}
    failed_run = {
        "id": 9, "run_type": "EXPORT", "status": "FAILED", "total_count": 7000,
        "processed_count": 0, "created_count": 0, "failed_count": 7000,
        "skipped_count": 0, "progress_json": None,
        "started_at": "2026-09-20 10:00:00", "finished_at": "2026-09-20 10:00:05",
    }
    ok_run = {
        "id": 8, "run_type": "EXPORT", "status": "SUCCEEDED", "total_count": 6900,
        "processed_count": 6479, "created_count": 6479, "failed_count": 0,
        "skipped_count": 400,
        "progress_json": '{"stats": {"exported": 6479, "skipped": 400, '
                         '"validation_errors": 12, "warnings": 7}}',
        "started_at": "2026-09-19 10:00:00", "finished_at": "2026-09-19 10:01:00",
    }

    class _Cur:
        def execute(self, sql, params=None):
            flat = " ".join(sql.split())
            self._kind = "success" if "status = 'SUCCEEDED'" in flat else (
                "runs" if "sync_runs" in flat else "other"
            )

        def fetchone(self):
            if getattr(self, "_kind", "") == "success":
                return ok_run
            if getattr(self, "_kind", "") == "runs":
                return failed_run
            return channel

    class _Conn:
        def close(self):
            pass

    monkeypatch.setattr(
        "app.api.admin.channels_google.admin_cursor", lambda: (_Conn(), _Cur())
    )
    monkeypatch.setattr(
        "app.api.admin.channels_google.taxonomy_stats",
        lambda cur, cid: {"categories": 0, "mapped_categories": 0},
    )
    monkeypatch.setattr(
        "app.api.admin.channels_google.public_site_url", lambda: "https://gadgeto.com.ua"
    )
    monkeypatch.setattr("app.api.admin.channels_google.os.path.exists", lambda p: True)
    monkeypatch.setattr("app.api.admin.channels_google.os.path.getsize", lambda p: 17783586)

    app.dependency_overrides[require_admin] = lambda: {"id": 1, "role": "admin"}
    try:
        with TestClient(app) as client:
            body = client.get("/api/v1/admin/channels/google/status").json()
    finally:
        app.dependency_overrides.pop(require_admin, None)

    # Fact 1: the feed file itself.
    assert body["feed_exists"] is True
    assert body["feed_size_bytes"] == 17783586
    assert body["feed_url"] == "https://gadgeto.com.ua/static/exports/google-merchant.xml"

    # Fact 2: no Merchant Center connection — never invent a "Connected" state.
    assert body["merchant_center_connected"] is False

    # The latest run may be FAILED while an earlier one succeeded; the UI shows
    # both, so the two must not be conflated.
    assert body["last_export"]["status"] == "FAILED"
    assert body["last_successful_export"]["status"] == "SUCCEEDED"
    assert body["last_successful_export"]["id"] == 8
    assert body["last_successful_export"]["processed_count"] == 6479
    assert body["last_successful_export"]["skipped_count"] == 400
    # progress_json is decoded so the UI can show error/warning counts.
    assert body["last_successful_export"]["progress"]["stats"]["validation_errors"] == 12
    assert body["last_successful_export"]["progress"]["stats"]["warnings"] == 7


def test_status_handles_a_run_row_without_progress_json(monkeypatch):
    """A FAILED run stores no stats; the payload must still be well formed."""
    from app.api.admin.channels_google import _export_run_payload

    assert _export_run_payload(None) is None
    decoded = _export_run_payload({"id": 1, "status": "FAILED", "progress_json": None})
    assert decoded["progress"] is None
    # Malformed JSON must not 500 the settings page.
    broken = _export_run_payload({"id": 2, "status": "SUCCEEDED", "progress_json": "{oops"})
    assert broken["progress"] is None
    assert broken["status"] == "SUCCEEDED"


def test_there_is_exactly_one_feed_generation_implementation():
    """The Settings and Overview pages must share one generation endpoint."""
    from fastapi.testclient import TestClient
    from app.api.admin.deps import require_admin
    from app.main import app

    paths = app.openapi()["paths"]
    # Scoped to Google: Prom has its own legitimate generate-feed endpoint.
    generators = [
        p for p in paths
        if "channels/google" in p and ("generate-feed" in p or "generate_feed" in p)
    ]
    assert generators == ["/api/v1/admin/channels/google/generate-feed"], generators

    # No Content API / OAuth upload endpoint may exist (nothing to imply a
    # Merchant Center connection).
    for p in paths:
        assert "content-api" not in p
        assert "merchant" not in p.lower() or "channels/google" in p
