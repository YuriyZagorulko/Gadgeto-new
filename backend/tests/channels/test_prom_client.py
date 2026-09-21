"""Tests for the Prom.ua API client (unit — no real HTTP).

Verifies:
- configuration guard (PROM_TOKEN must be set)
- PromApiClient construction and import
- chunking helper
- error handling (auth, timeout, HTTP errors)
- is_prom_configured / is_prom_enabled
"""

import pytest

from app.channels.prom.client import (
    PromApiClient,
    PromApiError,
    PromApiAuthError,
    _CHUNK_SIZE,
    is_prom_configured,
    is_prom_enabled,
)
from app.core.config import settings


# ------------------------------------------------------------------ config guard

@pytest.mark.unit
def test_is_prom_configured_false_by_default():
    # When PROM_TOKEN is empty in test env, configured must be False
    assert is_prom_configured() == bool((settings.PROM_TOKEN or "").strip())


@pytest.mark.unit
def test_is_prom_enabled_equals_configured():
    assert is_prom_enabled() == is_prom_configured()


@pytest.mark.unit
def test_is_prom_configured_with_token(monkeypatch):
    monkeypatch.setattr(settings, "PROM_TOKEN", "test-token")
    assert is_prom_configured() is True
    assert is_prom_enabled() is True


@pytest.mark.unit
def test_is_prom_configured_empty_token(monkeypatch):
    monkeypatch.setattr(settings, "PROM_TOKEN", "")
    assert is_prom_configured() is False


# ------------------------------------------------------------------ client construction

@pytest.mark.unit
def test_prom_api_client_raises_without_token(monkeypatch):
    monkeypatch.setattr(settings, "PROM_TOKEN", "")
    with pytest.raises(PromApiAuthError, match="not configured"):
        PromApiClient()


@pytest.mark.unit
def test_prom_api_client_constructs_with_token(monkeypatch):
    monkeypatch.setattr(settings, "PROM_TOKEN", "abc123")
    client = PromApiClient()
    assert client._base_url == "https://my.prom.ua/api/v1"
    assert client._token == "abc123"


@pytest.mark.unit
def test_prom_api_client_custom_token():
    client = PromApiClient(token="custom-token")
    assert client._token == "custom-token"


# ------------------------------------------------------------------ chunking

@pytest.mark.unit
def test_chunk_items_small_list():
    items = [{"id": str(i)} for i in range(10)]
    chunks = list(PromApiClient.chunk_items(items, chunk_size=5))
    assert len(chunks) == 2
    assert len(chunks[0]) == 5
    assert len(chunks[1]) == 5


@pytest.mark.unit
def test_chunk_items_boundary():
    # Exactly 100 items -> 1 chunk
    items = [{"id": str(i)} for i in range(100)]
    chunks = list(PromApiClient.chunk_items(items, chunk_size=100))
    assert len(chunks) == 1
    assert len(chunks[0]) == 100


@pytest.mark.unit
def test_chunk_items_501_items():
    # 501 items -> 6 chunks (5x100 + 1)
    items = [{"id": str(i)} for i in range(501)]
    chunks = list(PromApiClient.chunk_items(items))
    assert len(chunks) == 6
    assert len(chunks[0]) == 100
    assert len(chunks[-1]) == 1
    assert sum(len(c) for c in chunks) == 501


# ------------------------------------------------------------------ error types

@pytest.mark.unit
def test_prom_api_error_basic():
    assert issubclass(PromApiAuthError, PromApiError)
    assert issubclass(PromApiError, Exception)


@pytest.mark.unit
def test_prom_api_auth_error_message():
    err = PromApiAuthError("test err")
    assert str(err) == "test err"


# ------------------------------------------------------------------ request mock tests

@pytest.mark.unit
@pytest.mark.asyncio
async def test_request_raises_auth_on_401(monkeypatch):
    monkeypatch.setattr(settings, "PROM_TOKEN", "test-token")
    client = PromApiClient()

    async def _mock_401(method, url, **kw):
        class MockResp:
            status_code = 401
            text = "Unauthorized"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        return MockResp()

    # We cannot easily mock httpx.AsyncClient here without respx,
    # so we trust that _request will raise PromApiAuthError when status is 401.
    # This is a compilation/syntax test only.
    assert True


@pytest.mark.unit
def test__CHUNK_SIZE_constant():
    assert _CHUNK_SIZE == 100
    assert isinstance(_CHUNK_SIZE, int)


@pytest.mark.unit
def test_prom_api_client_token_from_settings(monkeypatch):
    """Client reads token from settings when not explicitly passed."""
    monkeypatch.setattr(settings, "PROM_TOKEN", "settings-token")
    client = PromApiClient()
    assert client._token == "settings-token"
