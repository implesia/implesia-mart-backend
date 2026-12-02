"""Password reset and email verification using single-use hashed tokens."""

import asyncio
import hashlib
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import UnprocessableError
from app.core.logging import get_logger
from app.core.security import hash_password
from app.models.audit_event import AuditAction
from app.models.auth_token import AuthTokenPurpose, UserAuthToken
from app.models.user import STAFF_ROLES, User
from app.services import audit_service, customer_auth_service, email_service, refresh_token_service

logger = get_logger("auth_tokens")

_DHAKA_TZ = ZoneInfo("Asia/Dhaka")
# Minimum duration (seconds) for forgot-password requests outside test mode so
# known and unknown identifiers have similar response timing.
_FORGOT_PASSWORD_TIMING_FLOOR_SECONDS = 0.15

GENERIC_FORGOT_MESSAGE = (
    "If an account with an email address matches what you entered, "
    "we have sent a password reset link."
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def generate_raw_token() -> str:
    """Return a URL-safe random token with >= 32 random bytes (256 bits)."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest stored in ``user_auth_tokens.token_hash``."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _public_origin() -> str:
    configured = settings.admin_base_url.strip().rstrip("/")
    if configured:
        return configured
    if settings.cors_origins:
        return settings.cors_origins[0].strip().rstrip("/")
    return "http://localhost:3000"


def _build_link(path: str, token: str) -> str:
    query = urlencode({"token": token})
    return f"{_public_origin()}{path}?{query}"


async def revoke_active_tokens(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    purpose: AuthTokenPurpose,
    now: datetime | None = None,
) -> None:
    """Invalidate all older unused tokens for ``(user_id, purpose)``."""
    ts = now or datetime.now(UTC)
    await db.execute(
        update(UserAuthToken)
        .where(
            UserAuthToken.user_id == user_id,
            UserAuthToken.purpose == purpose.value,
            UserAuthToken.used_at.is_(None),
            UserAuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )


async def _issue_token(
    db: AsyncSession,
    *,
    user: User,
    purpose: AuthTokenPurpose,
    ttl_minutes: int,
    requested_ip: str | None = None,
) -> tuple[str, UserAuthToken]:
    assert user.email is not None
    now = datetime.now(UTC)
    await revoke_active_tokens(db, user_id=user.id, purpose=purpose, now=now)

    raw_token = generate_raw_token()
    row = UserAuthToken(
        user_id=user.id,
        purpose=purpose.value,
        token_hash=hash_token(raw_token),
        target_email=user.email.lower(),
        expires_at=now + timedelta(minutes=ttl_minutes),
        requested_ip=(requested_ip or "")[:64] or None,
    )
    db.add(row)
    await db.flush()
    return raw_token, row


async def _find_active_token(
    db: AsyncSession,
    *,
    raw_token: str,
    purpose: AuthTokenPurpose,
) -> tuple[UserAuthToken, User] | None:
    cleaned = raw_token.strip()
    if len(cleaned) < 20 or len(cleaned) > 256:
        return None
    digest = hash_token(cleaned)
    row = await db.scalar(
        select(UserAuthToken).where(
            UserAuthToken.token_hash == digest,
            UserAuthToken.purpose == purpose.value,
        )
    )
    if row is None:
        return None
    now = datetime.now(UTC)
    if row.used_at is not None or row.revoked_at is not None:
        return None
    if _as_utc(row.expires_at) <= now:
        return None
    user = await db.scalar(select(User).where(User.id == row.user_id))
    if user is None or not user.is_active:
        return None
    return row, user


async def request_password_reset(
    db: AsyncSession,
    background: BackgroundTasks | None,
    *,
    identifier: str,
    requested_ip: str | None = None,
) -> str:
    """Always returns the same generic message regardless of whether the account exists.

    Staff/admin accounts are out of scope and silently receive the generic response
    without creating a token or sending an email.
    """
    started = time.monotonic()
    user = await customer_auth_service.get_by_identifier(db, identifier)

    eligible = (
        user is not None
        and user.is_active
        and user.role not in STAFF_ROLES
        and bool(user.email and user.email.strip())
    )

    if eligible and user is not None and user.email is not None:
        ttl = settings.password_reset_token_ttl_minutes
        raw_token, _ = await _issue_token(
            db,
            user=user,
            purpose=AuthTokenPurpose.PASSWORD_RESET,
            ttl_minutes=ttl,
            requested_ip=requested_ip,
        )
        await audit_service.record(
            db,
            actor_id=user.id,
            action=AuditAction.PASSWORD_RESET_REQUESTED,
            target_type="customer",
            target_id=user.id,
            metadata={"role": user.role},
        )
        await db.commit()

        reset_url = _build_link("/reset-password", raw_token)
        email_service.schedule_email(
            background,
            to_email=user.email,
            template="password_reset",
            language=user.preferred_language,
            context={
                "full_name": user.full_name,
                "reset_url": reset_url,
                "ttl_minutes": ttl,
            },
            dev_console_link=reset_url,
        )
    else:
        # Perform equivalent dummy hash work so timing does not leak existence.
        hash_token(generate_raw_token())

    if settings.environment != "test":
        elapsed = time.monotonic() - started
        remaining = _FORGOT_PASSWORD_TIMING_FLOOR_SECONDS - elapsed
        if remaining > 0:
            await asyncio.sleep(remaining)

    return GENERIC_FORGOT_MESSAGE


async def validate_password_reset_token(
    db: AsyncSession,
    raw_token: str,
) -> tuple[bool, datetime | None]:
    found = await _find_active_token(
        db,
        raw_token=raw_token,
        purpose=AuthTokenPurpose.PASSWORD_RESET,
    )
    if found is None:
        return False, None
    row, user = found
    if user.role in STAFF_ROLES:
        return False, None
    return True, _as_utc(row.expires_at)


async def reset_password_with_token(
    db: AsyncSession,
    background: BackgroundTasks | None,
    *,
    raw_token: str,
    new_password: str,
) -> None:
    """Validate token, update password, revoke all sessions, and send notice."""
    found = await _find_active_token(
        db,
        raw_token=raw_token,
        purpose=AuthTokenPurpose.PASSWORD_RESET,
    )
    if found is None:
        raise UnprocessableError(
            "This password reset link is invalid or has expired.",
            code="invalid_or_expired_token",
        )
    row, user = found
    if user.role in STAFF_ROLES:
        raise UnprocessableError(
            "This password reset link is invalid or has expired.",
            code="invalid_or_expired_token",
        )

    now = datetime.now(UTC)
    user.password_hash = hash_password(new_password)
    row.used_at = now
    await revoke_active_tokens(
        db,
        user_id=user.id,
        purpose=AuthTokenPurpose.PASSWORD_RESET,
        now=now,
    )
    await refresh_token_service.revoke_user_sessions(db, user.id)
    await audit_service.record(
        db,
        actor_id=user.id,
        action=AuditAction.PASSWORD_RESET_COMPLETED,
        target_type="customer",
        target_id=user.id,
        metadata={"via": "email_reset_token", "role": user.role},
    )
    await db.commit()

    if user.email:
        dhaka_str = now.astimezone(_DHAKA_TZ).strftime("%d %b %Y, %I:%M %p")
        email_service.schedule_email(
            background,
            to_email=user.email,
            template="password_changed",
            language=user.preferred_language,
            context={
                "full_name": user.full_name,
                "changed_at_dhaka": dhaka_str,
            },
        )


async def request_email_verification(
    db: AsyncSession,
    background: BackgroundTasks | None,
    *,
    user: User,
    requested_ip: str | None = None,
) -> bool:
    """Issue a one-time email verification link. Returns False if already verified."""
    if not user.email or not user.email.strip():
        raise UnprocessableError(
            "Please add an email address to your profile first.",
            code="email_required",
        )
    if user.email_verified_at is not None:
        return False

    ttl = settings.email_verification_token_ttl_minutes
    raw_token, _ = await _issue_token(
        db,
        user=user,
        purpose=AuthTokenPurpose.EMAIL_VERIFICATION,
        ttl_minutes=ttl,
        requested_ip=requested_ip,
    )
    await db.commit()

    verify_url = _build_link("/verify-email", raw_token)
    email_service.schedule_email(
        background,
        to_email=user.email,
        template="email_verification",
        language=user.preferred_language,
        context={
            "full_name": user.full_name,
            "verify_url": verify_url,
            "ttl_minutes": ttl,
        },
        dev_console_link=verify_url,
    )
    return True


async def verify_email_with_token(
    db: AsyncSession,
    *,
    raw_token: str,
) -> User:
    found = await _find_active_token(
        db,
        raw_token=raw_token,
        purpose=AuthTokenPurpose.EMAIL_VERIFICATION,
    )
    if found is None:
        raise UnprocessableError(
            "This email verification link is invalid or has expired.",
            code="invalid_or_expired_token",
        )
    row, user = found
    if not user.email or user.email.lower() != row.target_email.lower():
        raise UnprocessableError(
            "This email verification link no longer matches your account email.",
            code="invalid_or_expired_token",
        )

    now = datetime.now(UTC)
    user.email_verified_at = now
    row.used_at = now
    await revoke_active_tokens(
        db,
        user_id=user.id,
        purpose=AuthTokenPurpose.EMAIL_VERIFICATION,
        now=now,
    )
    await audit_service.record(
        db,
        actor_id=user.id,
        action=AuditAction.EMAIL_VERIFIED,
        target_type="customer",
        target_id=user.id,
        metadata={"role": user.role},
    )
    await db.commit()
    await db.refresh(user)
    return user
