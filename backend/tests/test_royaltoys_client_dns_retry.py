"""Royal Toys AUTH page open: transient DNS retries (no live Playwright)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.imports.royaltoys_importer import RoyalToysImporter
from app.suppliers.royaltoys.client import (
    _AUTH_GOTO_MAX_ATTEMPTS,
    _AUTH_URL,
    _NETWORK_ERROR_USER_MESSAGE,
    _goto_auth_page,
    _is_transient_dns_error,
    _perform_email_login,
)
from app.suppliers.royaltoys.exceptions import AuthenticationError, NetworkError


class _PlaywrightDnsError(Exception):
    pass


def _dns_goto_error() -> Exception:
    return _PlaywrightDnsError(
        "Page.goto: net::ERR_NAME_NOT_RESOLVED at "
        f"{_AUTH_URL}\nCall log:\n  - navigating to ..."
    )


def test_is_transient_dns_error_recognizes_playwright_markers():
    assert _is_transient_dns_error(_dns_goto_error())
    assert _is_transient_dns_error(Exception("net::ERR_DNS_TIMED_OUT"))
    assert _is_transient_dns_error(Exception("net::ERR_NAME_RESOLUTION_FAILED"))
    assert not _is_transient_dns_error(Exception("net::ERR_CONNECTION_REFUSED"))


def test_goto_auth_page_succeeds_after_transient_dns_failures(monkeypatch):
    page = MagicMock()
    calls = {"n": 0}

    def _goto(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _dns_goto_error()
        return None

    page.goto.side_effect = _goto
    sleeps: list[float] = []
    monkeypatch.setattr(
        "app.suppliers.royaltoys.client.time.sleep",
        lambda s: sleeps.append(s),
    )

    _goto_auth_page(page)

    assert calls["n"] == 3
    assert page.goto.call_count == 3
    assert sleeps == [2, 4]


def test_goto_auth_page_raises_network_error_after_exhausted_retries(monkeypatch):
    page = MagicMock()
    page.goto.side_effect = _dns_goto_error()
    monkeypatch.setattr("app.suppliers.royaltoys.client.time.sleep", lambda _s: None)

    with pytest.raises(NetworkError) as exc_info:
        _goto_auth_page(page)

    assert exc_info.value.message == _NETWORK_ERROR_USER_MESSAGE
    assert isinstance(exc_info.value.__cause__, _PlaywrightDnsError)
    assert page.goto.call_count == _AUTH_GOTO_MAX_ATTEMPTS


def test_goto_auth_page_does_not_retry_non_dns_errors():
    page = MagicMock()
    page.goto.side_effect = Exception("net::ERR_CONNECTION_REFUSED")

    with pytest.raises(Exception, match="ERR_CONNECTION_REFUSED"):
        _goto_auth_page(page)

    assert page.goto.call_count == 1


def test_perform_email_login_does_not_retry_after_auth_failure():
    page = MagicMock()
    response = MagicMock()
    response.json.return_value = {"status": "fail", "errors": {"password": "wrong"}}
    response.ok = True
    response.status = 200
    page.context.request.post.return_value = response

    with pytest.raises(AuthenticationError):
        _perform_email_login(page, "user@example.com", "bad-password")

    assert page.goto.call_count == 1
    page.context.request.post.assert_called_once()


def test_importer_surfaces_network_error_distinct_from_auth(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SUPPLIER_FEEDS_DIR", str(tmp_path))

    dest = tmp_path / "royaltoys" / "royaltoys_1.xml"

    def _fail():
        raise NetworkError(_NETWORK_ERROR_USER_MESSAGE)

    importer = RoyalToysImporter(generate_export_callable=_fail)
    importer.assign_job_feed_path(1)

    with pytest.raises(RuntimeError, match="Помилка мережі Royal Toys"):
        importer.download_feed()

    assert not dest.exists()
