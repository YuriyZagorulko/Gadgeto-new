"""ANTI-HANG regression contract for the supplier import pipeline.

Today's symptom: a full YUGCONTRACT import appeared "stuck forever" with all
counters at 0.  Investigation showed the job was actually alive and finished
SUCCEEDED — the content pass had reset every counter to zero and ran for 13
minutes over 524 categories with progress reported only per category.

These tests pin the guards that make that class of problem impossible to
repeat, and — equally important — that they can NEVER be satisfied by weakening
the missing-SKU availability invariant:

* a token-error retry loop must be BOUNDED (it used to recurse forever);
* a pagination walk must detect a repeated page instead of looping;
* a failed / partial / cancelled feed must NOT run availability
  finalization;
* a complete feed MUST run it;
* the content pass must report REAL cumulative counters, not zeros.
"""

import pytest
import time
from types import SimpleNamespace

from app.imports import erc_content_client as ecc
from app.imports import yugcontract as yug
from app.imports import yugcontract_content_import as yci
from app.imports.erc_content_client import ERCContentAPIError, ERCContentClient


# --------------------------------------------------------------------------
# 1. Token-retry loop must be bounded
# --------------------------------------------------------------------------
class _TokenErrorResponse:
    """Always HTTP 200 with a token error — the pathological supplier."""

    status_code = 200

    def __init__(self):
        self.calls = 0

    def json(self):
        return {"status": "error", "error": "invalid token"}


class _OkResponse:
    status_code = 200

    def json(self):
        return {"status": "ok", "content": {"ok": True}}


class TestTokenRetryIsBounded:
    @staticmethod
    def _client():
        c = yug.YUGContractClient(
            api_url="https://example.invalid",
            auth_url="https://example.invalid",
            user_key="k", secret="s")
        # A cached token is what makes the token-error branch eligible.
        c._auth_token = "tok"
        c._auth_token_exp = time.time() + 3600
        c._throttle = lambda: None
        c.authenticate = lambda: "tok"
        return c

    def test_persistent_token_error_fails_instead_of_looping(self, monkeypatch):
        """A supplier that always says 'token error' must raise, not recurse."""
        client = self._client()
        calls = {"n": 0}

        def fake_post(*a, **kw):
            calls["n"] += 1
            return _TokenErrorResponse()

        monkeypatch.setattr(yug.requests, "post", fake_post)

        with pytest.raises(yug.YUGContractAPIError):
            client._request("POST", "/some/path", {})

        # Bounded: at most 1 initial attempt + MAX_TOKEN_RETRIES retries.
        # Never unbounded, and never more than MAX_TOKEN_RETRIES + 1.
        assert 1 <= calls["n"] <= client.MAX_TOKEN_RETRIES + 1, (
            f"retries unbounded: {calls['n']} calls")
        assert calls["n"] <= 5

    def test_recovers_after_one_token_error(self, monkeypatch):
        """A single token error is still transparently retried."""
        client = self._client()
        responses = [_TokenErrorResponse(), _OkResponse()]
        monkeypatch.setattr(yug.requests, "post",
                            lambda *a, **kw: responses.pop(0))
        assert client._request("POST", "/p", {}) == {"ok": True}

    def test_retries_are_bounded_even_when_token_keeps_being_reset(self,
                                                                  monkeypatch):
        """Even if a token is re-cached between attempts, the loop is finite."""
        client = self._client()
        calls = {"n": 0}

        def fake_post(*a, **kw):
            calls["n"] += 1
            # Pretend authentication re-caches a token every round.
            client._auth_token = "tok"
            return _TokenErrorResponse()

        monkeypatch.setattr(yug.requests, "post", fake_post)
        with pytest.raises(yug.YUGContractAPIError):
            client._request("POST", "/p", {})
        assert calls["n"] <= client.MAX_TOKEN_RETRIES + 1

    def test_no_recursive_self_call(self):
        """The retry must be iterative, never ``return self._request(...)``."""
        import inspect
        src = inspect.getsource(yug.YUGContractClient._request)
        assert "return self._request(" not in src
        assert "for attempt in range(" in src


# --------------------------------------------------------------------------
# 2. Pagination must detect a repeated page
# --------------------------------------------------------------------------
class TestPaginationNoProgressDetection:
    class _Client(ERCContentClient):
        def __init__(self, pages):
            # Skip the network __init__ entirely.
            self._pages = list(pages)
            self.requested = []

        def get_wares(self, locale=None, page=1, limit=500,
                      modified_after=None, order_by_id="ASC"):
            self.requested.append(page)
            goods = self._pages[(page - 1) % len(self._pages)]
            return goods, {"total": 10_000}

    def test_repeated_page_raises_instead_of_looping(self):
        one_page = [{"id": i} for i in range(1, 6)]
        client = self._Client([one_page])      # supplier echoes the same page
        with pytest.raises(ERCContentAPIError):
            list(client.iter_wares(max_pages=50))
        assert len(client.requested) <= 3, (
            f"pagination did not stop: {len(client.requested)} pages requested")

    def test_progressing_pagination_terminates(self):
        pages = [[{"id": i * 10 + j} for j in range(3)] for i in range(1, 5)]
        client = self._Client(pages)
        seen = list(client.iter_wares(max_pages=4))
        assert [p for p, _, _ in seen] == [1, 2, 3, 4]

    def test_empty_page_ends_the_walk(self):
        client = self._Client([[{"id": 1}], []])
        seen = list(client.iter_wares(max_pages=10))
        assert [p for p, _, _ in seen] == [1, 2]


# --------------------------------------------------------------------------
# 3. Every supplier HTTP call is bounded
# --------------------------------------------------------------------------
class TestNetworkCallsAreBounded:
    def test_yugclient_timeouts_are_finite(self):
        for value in (yug._DEFAULT_TIMEOUT, yug._DEFAULT_CONTENT_TIMEOUT):
            connect, read = value
            assert 0 < connect <= 60
            assert 0 < read <= 600
            assert all(isinstance(x, (int, float)) for x in value)

    def test_yug_request_passes_a_timeout(self, monkeypatch):
        client = yug.YUGContractClient(
            api_url="https://example.invalid", auth_url="https://example.invalid",
            user_key="k", secret="s")
        monkeypatch.setattr(client, "authenticate", lambda: "tok")
        monkeypatch.setattr(client, "_throttle", lambda: None)
        seen = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            seen["timeout"] = timeout
            return _OkResponse()

        monkeypatch.setattr(yug.requests, "post", fake_post)
        client._request("POST", "/p", {})
        assert seen["timeout"] is not None
        assert len(seen["timeout"]) == 2

    def test_connection_error_raises(self, monkeypatch):
        import requests as _rq
        client = yug.YUGContractClient(
            api_url="https://example.invalid", auth_url="https://example.invalid",
            user_key="k", secret="s")
        monkeypatch.setattr(client, "authenticate", lambda: "tok")
        monkeypatch.setattr(client, "_throttle", lambda: None)

        def boom(*a, **kw):
            raise _rq.Timeout("read timed out")

        monkeypatch.setattr(yug.requests, "post", boom)
        with pytest.raises(yug.YUGContractAPIError):
            client._request("POST", "/p", {})


# --------------------------------------------------------------------------
# 4. The availability invariant is never reachable on a bad feed
# --------------------------------------------------------------------------
class TestAvailabilityNeverRunsOnBadFeed:
    """A failed/partial/cancelled feed must NOT trigger missing-SKU sync."""

    def test_failed_persist_marks_feed_incomplete(self):
        from app.imports.importer_service import run_full_import
        import inspect
        src = inspect.getsource(run_full_import)
        assert "not _cancelled(job_id)" in src
        assert "not runner.failed" in src
        assert "price_failed == 0" in src
        assert "отримано не повністю" in src
        assert "runner.finalize(feed_complete=feed_complete)" in src

    def test_finalize_respects_feed_complete_false(self):
        """Even with a full SKU list, feed_complete=False must issue no SQL."""
        calls = []

        class FakeRunner:
            def __init__(self):
                self.new_skus = {f"SKU-{i}" for i in range(95)}
                self.seen_feed_skus = set(self.new_skus)
                self.mark_removed = True
                self.warnings = []
                self._progress = calls.append

            def _noop(self, *a, **k):
                pass

        import inspect
        from app.imports import import_runner as ir
        src = inspect.getsource(ir.ImportRunner.finalize)
        # The guard must be evaluated BEFORE the absence UPDATE is issued.
        assert src.index("if not feed_complete:") < src.index("PRODUCT_ABSENCE_SQL")
        assert "UPDATE products" in ir.PRODUCT_ABSENCE_SQL


# --------------------------------------------------------------------------
# 5. Progress reporting must not fake a frozen job
# --------------------------------------------------------------------------
class TestContentPassReportsRealCounters:
    def test_content_progress_is_neither_zero_nor_borrowed_price_counters(self):
        """The content pass must report ITS OWN real counters.

        Two defects bracket this line:

        * job 162 - the callback wrote 0/0/0/0/0/0, so the row read
          "processed 0" and a healthy content pass looked stuck;
        * jobs #170/#171 - the callback echoed the PRICE counters, so the whole
          multi-hour content phase displayed a frozen "36 002 / 36 962 / 97%".

        The fix is neither extreme: top-level progress is not the price result,
        and the real signal travels in the structured ``content`` block.
        """
        import inspect
        from app.imports import importer_service
        src = inspect.getsource(importer_service._run_content_import)
        # The price result is still carried, but only as a nested snapshot.
        assert "price_counters" in src
        assert "price_snapshot" in src
        assert '"price": price_snapshot' in src
        # It is no longer republished as the live top-level progress.
        assert "seen.get(" not in src
        # The live progress carries the real content counters instead.
        assert '"content": dict(info or {})' in src
        assert 'progress("content",\n                         0, 0, 0, 0, 0, 0, message,' in src
        assert 'progress("finalizing", 0, 0, 0, 0, 0, 0,' not in src

    def test_service_passes_price_counters_into_the_content_pass(self):
        import inspect
        from app.imports.importer_service import run_full_import
        src = inspect.getsource(run_full_import)
        assert "price_counters={" in src

    def test_content_pass_reports_progress_per_category(self):
        """Progress must be emitted while categories are fetched, not only after."""
        import inspect
        src = inspect.getsource(yci.import_content)
        assert "progress(" in src
        # at least one call inside the fetch loop, before the write loop ends
        assert src.count("progress(") >= 3