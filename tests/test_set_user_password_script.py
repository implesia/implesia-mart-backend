"""Tests for scripts.set_user_password."""

from __future__ import annotations

import os
import uuid
from unittest import mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_password
from app.models.user import User, UserRole
from scripts.set_user_password import run
from tests.conftest import TEST_PASSWORD


async def _user(db: AsyncSession, *, active: bool = True, email: str | None = None) -> User:
    user = User(
        email=email or f"pw-{uuid.uuid4().hex[:8]}@example.com",
        full_name="Password Script User",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.SUPERADMIN.value,
        is_active=active,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@pytest.mark.asyncio
async def test_missing_env_var(db_session: AsyncSession) -> None:
    env = os.environ.copy()
    env.pop("NEW_USER_PASSWORD", None)
    with mock.patch.dict(os.environ, env, clear=True):
        result = await run(email="test@example.com", apply=False, db=db_session)
    assert result["error"] == "NEW_USER_PASSWORD environment variable is not set"


@pytest.mark.asyncio
async def test_invalid_email(db_session: AsyncSession) -> None:
    with mock.patch.dict(os.environ, {"NEW_USER_PASSWORD": "newpass123456"}):
        result = await run(email="not-an-email", apply=False, db=db_session)
    assert result["error"] == "Invalid email address"


@pytest.mark.asyncio
async def test_user_not_found(db_session: AsyncSession) -> None:
    with mock.patch.dict(os.environ, {"NEW_USER_PASSWORD": "newpass123456"}):
        result = await run(email="missing@example.com", apply=False, db=db_session)
    assert "User not found" in result["error"]


@pytest.mark.asyncio
async def test_dry_run_does_not_change_password(db_session: AsyncSession) -> None:
    user = await _user(db_session)
    old_hash = user.password_hash

    with mock.patch.dict(os.environ, {"NEW_USER_PASSWORD": "newpass123456"}):
        result = await run(email=user.email or "", apply=False, db=db_session)

    assert result["status"] == "dry-run"
    assert result["email"] == user.email
    await db_session.refresh(user)
    assert user.password_hash == old_hash
    assert verify_password(TEST_PASSWORD, user.password_hash)


@pytest.mark.asyncio
async def test_apply_updates_password_and_activates(db_session: AsyncSession) -> None:
    user = await _user(db_session, active=False)
    old_hash = user.password_hash

    with mock.patch.dict(os.environ, {"NEW_USER_PASSWORD": "newpass123456"}):
        result = await run(email=(user.email or "").upper(), apply=True, db=db_session)

    assert result == {"status": "updated", "email": user.email}
    await db_session.refresh(user)
    assert user.password_hash != old_hash
    assert verify_password("newpass123456", user.password_hash)
    assert user.is_active is True
