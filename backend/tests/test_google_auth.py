"""Unit tests for Google OAuth sign-in / registration.

All external calls (Google token exchange, ID token verification) are mocked.
No PostgreSQL is required: the database session is faked. These are unit
tests and must run without TEST_DATABASE_URL.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.v1 import auth as auth_module
from app.core.config import settings
from app.models.user import User, UserRole, UserStatus
from app.models.session import UserSession


# ── Helpers ─────────────────────────────────────────────────────────────────


def _make_request(query_params=None, cookies=None):
    return SimpleNamespace(
        query_params=query_params or {},
        cookies=cookies or {},
    )


def _make_user(**overrides):
    data = dict(
        id=1,
        email="user@example.com",
        password_hash=None,
        google_sub="google-123",
        full_name="User Example",
        phone=None,
        role=UserRole.CUSTOMER.value,
        status=UserStatus.ACTIVE.value,
        email_verified_at=None,
        last_login_at=None,
        login_count=0,
    )
    data.update(overrides)
    return User(**data)


def _make_db(execute_results=None):
    """Fake async session. ``execute_results`` is a list of values returned
    by successive ``scalar_one_or_none()`` calls."""
    db = AsyncMock()
    db.add = MagicMock()
    db.committed = False

    async def _commit():
        db.committed = True

    db.commit = _commit
    db.refresh = AsyncMock()
    if execute_results is None:
        execute_results = [SimpleNamespace(scalar_one_or_none=lambda: None)]
    results = [SimpleNamespace(scalar_one_or_none=lambda r=r: r) for r in execute_results]
    db.execute = AsyncMock(side_effect=results)
    return db


# ── _require_google_configured ─────────────────────────────────────────────


@pytest.mark.unit
def test_require_google_configured_raises_when_missing(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    with pytest.raises(auth_module.HTTPException) as exc:
        auth_module._require_google_configured()
    assert exc.value.status_code == 500


@pytest.mark.unit
def test_require_google_configured_raises_when_redirect_uri_missing(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "")
    with pytest.raises(auth_module.HTTPException) as exc:
        auth_module._require_google_configured()
    assert exc.value.status_code == 500


@pytest.mark.unit
def test_require_google_configured_ok(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    assert auth_module._require_google_configured() is None


# ── _safe_next_path ────────────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.parametrize(
    "value,expected",
    [
        ("/account", "/account"),
        ("/catalog/slug", "/catalog/slug"),
        (None, "/account"),
        ("", "/account"),
        ("https://evil.com", "/account"),
        ("relative", "/account"),
    ],
)
def test_safe_next_path(value, expected):
    assert auth_module._safe_next_path(value) == expected


# ── google/login ───────────────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_login_redirects_to_google(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(
        settings, "GOOGLE_REDIRECT_URI", "http://localhost:8000/api/v1/auth/google/callback"
    )

    response = await auth_module.google_login(
        request=_make_request(),
        next="/account",
    )

    assert isinstance(response, auth_module.RedirectResponse)
    location = response.headers["location"]
    assert "accounts.google.com/o/oauth2/v2/auth" in location
    assert "client_id=client-id" in location
    assert "scope=openid+email+profile" in location
    assert "response_type=code" in location
    assert "state=" in location
    # CSRF nonce cookie set
    set_cookie = response.headers.getlist("set-cookie")
    assert any("google_oauth_state=" in c for c in set_cookie)
    assert any("google_oauth_next=" in c for c in set_cookie)


# ── google/callback ────────────────────────────────────────────────────────

_ID_INFO = {
    "sub": "google-123",
    "email": "user@example.com",
    "email_verified": True,
    "name": "User Example",
}


async def _setup_callback_mocks(monkeypatch, id_info=_ID_INFO):
    """Mock the token exchange and ID token verification."""
    mock_resp = AsyncMock()
    mock_resp.status_code = 200
    mock_resp.json = MagicMock(return_value={"id_token": "some.id.token"})

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(auth_module.httpx, "AsyncClient", MagicMock(return_value=mock_client))
    monkeypatch.setattr(auth_module, "_verify_google_id_token", AsyncMock(return_value=id_info))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_google_error(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"error": "access_denied"},
            cookies={auth_module.NEXT_COOKIE_NAME: "/account"},
        ),
        db=_make_db(),
    )

    location = response.headers["location"]
    assert "http://localhost:3000/account" in location
    assert "error=google_cancelled" in location


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_invalid_state(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "wrong"},
            cookies={auth_module.STATE_COOKIE_NAME: "right"},
        ),
        db=_make_db(),
    )

    assert "error=google_failed" in response.headers["location"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_token_exchange_failure(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    monkeypatch.setattr(
        auth_module.httpx,
        "AsyncClient",
        MagicMock(side_effect=auth_module.httpx.RequestError("boom")),
    )

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=_make_db(),
    )

    assert "error=google_failed" in response.headers["location"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_id_token_verification_failure(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    # Token exchange succeeds, but ID token verification raises.
    await _setup_callback_mocks(monkeypatch)
    monkeypatch.setattr(
        auth_module,
        "_verify_google_id_token",
        AsyncMock(side_effect=auth_module.HTTPException(status_code=400, detail="bad token")),
    )

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=_make_db(),
    )

    assert "error=google_failed" in response.headers["location"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_missing_sub_email(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    await _setup_callback_mocks(monkeypatch, id_info={"sub": None, "email": None})

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=_make_db(),
    )

    assert "error=google_failed" in response.headers["location"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_email_exists_not_linked(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    existing = _make_user(google_sub=None)
    await _setup_callback_mocks(monkeypatch)
    db = _make_db(execute_results=[None, existing])

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=db,
    )

    assert "error=google_email_exists" in response.headers["location"]
    assert not db.committed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_new_user(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    await _setup_callback_mocks(monkeypatch)
    db = _make_db(execute_results=[None, None])

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=db,
    )

    location = response.headers["location"]
    assert "access_token=" in location
    assert "error=" not in location
    users_added = [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], User)]
    assert users_added, "expected a User to be added"
    created = users_added[0]
    assert created.email == "user@example.com"
    assert created.google_sub == "google-123"
    assert created.password_hash is None
    assert created.status == UserStatus.ACTIVE.value
    assert created.email_verified_at is not None
    sessions_added = [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], UserSession)]
    assert sessions_added
    assert db.committed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_google_callback_existing_linked_user(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://x/cb")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")

    existing = _make_user()
    await _setup_callback_mocks(monkeypatch)
    db = _make_db(execute_results=[existing])

    response = await auth_module.google_callback(
        request=_make_request(
            query_params={"code": "abc", "state": "xyz"},
            cookies={
                auth_module.STATE_COOKIE_NAME: "xyz",
                auth_module.NEXT_COOKIE_NAME: "/account",
            },
        ),
        db=db,
    )

    location = response.headers["location"]
    assert "access_token=" in location
    assert "error=" not in location
    users_added = [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], User)]
    assert not users_added
    assert db.committed


# ── _verify_google_id_token ────────────────────────────────────────────────

@pytest.mark.unit
@pytest.mark.asyncio
async def test_verify_google_id_token_valid(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "client-id")

    fake_id_info = {
        "sub": "s",
        "email": "e@example.com",
        "email_verified": True,
        "iss": "accounts.google.com",
    }
    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=fake_id_info):
        result = await auth_module._verify_google_id_token("a.token")
    assert result == fake_id_info


@pytest.mark.unit
@pytest.mark.asyncio
async def test_verify_google_id_token_unverified_email(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "client-id")
    with patch(
        "google.oauth2.id_token.verify_oauth2_token",
        return_value={"sub": "s", "email_verified": False},
    ):
        with pytest.raises(auth_module.HTTPException) as exc:
            await auth_module._verify_google_id_token("a.token")
    assert exc.value.status_code == 400

