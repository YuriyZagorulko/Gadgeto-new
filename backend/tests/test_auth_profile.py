"""Unit tests for PATCH /auth/me (own profile update).

No PostgreSQL required: the database session is faked. These are unit
tests and must run without TEST_DATABASE_URL.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.api.v1 import auth as auth_module
from app.models.user import User, UserRole, UserStatus


def _make_user(**overrides):
    data = dict(
        id=1,
        email="user@example.com",
        password_hash=None,
        full_name="User Example",
        phone="+380501234567",
        role=UserRole.CUSTOMER.value,
        status=UserStatus.ACTIVE.value,
        email_verified_at=None,
        last_login_at=None,
        login_count=0,
    )
    data.update(overrides)
    return User(**data)


def _make_db():
    db = AsyncMock()
    db.add = MagicMock()
    db.committed = False

    async def _commit():
        db.committed = True

    db.commit = _commit
    db.refresh = AsyncMock()
    return db


# ── PATCH /me ──────────────────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_me_success(monkeypatch):
    user = _make_user()
    db = _make_db()

    profile = await auth_module.update_me(
        data=auth_module.UserUpdateRequest(
            full_name="Оновлене Ім'я", phone="+380671112233"
        ),
        user=user,
        db=db,
    )

    assert profile.full_name == "Оновлене Ім'я"
    assert profile.phone == "+380671112233"
    assert profile.email == "user@example.com"  # email unchanged
    assert db.committed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_me_email_is_read_only(monkeypatch):
    user = _make_user()
    db = _make_db()

    # Pydantic schema has no email field, so it cannot be sent at all.
    profile = await auth_module.update_me(
        data=auth_module.UserUpdateRequest(full_name="Нове Ім'я"),
        user=user,
        db=db,
    )

    assert profile.email == "user@example.com"
    assert profile.full_name == "Нове Ім'я"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_me_empty_phone_clears_it(monkeypatch):
    user = _make_user()
    db = _make_db()

    profile = await auth_module.update_me(
        data=auth_module.UserUpdateRequest(phone=""),
        user=user,
        db=db,
    )

    assert profile.phone is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_me_empty_full_name_clears_it(monkeypatch):
    user = _make_user()
    db = _make_db()

    profile = await auth_module.update_me(
        data=auth_module.UserUpdateRequest(full_name="   "),
        user=user,
        db=db,
    )

    assert profile.full_name is None


@pytest.mark.unit
def test_update_me_invalid_phone_rejected():
    with pytest.raises(ValidationError, match="коректний номер телефону"):
        auth_module.UserUpdateRequest(phone="not-a-phone")


@pytest.mark.unit
def test_update_me_long_full_name_rejected():
    with pytest.raises(ValidationError, match="довге"):
        auth_module.UserUpdateRequest(full_name="x" * 300)
