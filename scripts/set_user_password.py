"""Set one user's password from the environment. Dry-run unless ``--apply``.

The hosting panel cannot pass a password file, so the plaintext is read from
``NEW_USER_PASSWORD``. It is hashed with the application's bcrypt hasher and
is never printed.

Usage:
    NEW_USER_PASSWORD='new-plaintext-password' \\
        python -m scripts.set_user_password --email admin@example.com
    NEW_USER_PASSWORD='new-plaintext-password' \\
        python -m scripts.set_user_password --email admin@example.com --apply

On success with ``--apply`` the only stdout line is ``updated: <email>``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.user import User

# No persisted lockout columns exist today (failed logins are counted in Redis
# and expire on their own). Clear these if a later migration adds them.
_LOCKOUT_FIELDS: tuple[str, ...] = (
    "failed_login_attempts",
    "failed_login_count",
    "locked_until",
    "lockout_until",
    "locked_at",
)


def _clear_lockouts(user: User) -> None:
    for name in _LOCKOUT_FIELDS:
        if name not in user.__dict__ and not hasattr(type(user), name):
            continue
        current = getattr(user, name, None)
        if isinstance(current, bool):
            setattr(user, name, False)
        elif isinstance(current, int):
            setattr(user, name, 0)
        else:
            setattr(user, name, None)


async def run(*, email: str, apply: bool, db: AsyncSession | None = None) -> dict[str, str]:
    """Update one user. Pass ``db`` from tests; otherwise open a session."""
    if db is not None:
        return await _run_with_session(db, email=email, apply=apply)

    async with SessionLocal() as session:
        return await _run_with_session(session, email=email, apply=apply)


async def _run_with_session(db: AsyncSession, *, email: str, apply: bool) -> dict[str, str]:
    password = os.environ.get("NEW_USER_PASSWORD")
    if password is None or password == "":
        return {"error": "NEW_USER_PASSWORD environment variable is not set"}

    normalized = email.strip().lower()
    if "@" not in normalized or len(normalized) > 320:
        return {"error": "Invalid email address"}

    result = await db.execute(select(User).where(User.email == normalized))
    user = result.scalar_one_or_none()
    if user is None:
        return {"error": f"User not found: {normalized}"}

    try:
        password_hash = hash_password(password)
    except ValueError:
        return {"error": "Password was rejected by the application hasher"}

    if not apply:
        return {
            "status": "dry-run",
            "email": normalized,
            "is_active": str(user.is_active),
        }

    user.password_hash = password_hash
    user.is_active = True
    _clear_lockouts(user)
    await db.commit()
    return {"status": "updated", "email": normalized}


def main() -> None:
    parser = argparse.ArgumentParser(description="Update one user's password from the environment")
    parser.add_argument("--email", required=True, help="User email address")
    parser.add_argument("--apply", action="store_true", help="Write the new password")
    args = parser.parse_args()

    result = asyncio.run(run(email=args.email, apply=args.apply))
    if "error" in result:
        print(f"ERROR: {result['error']}", file=sys.stderr)
        raise SystemExit(1)
    if result["status"] == "updated":
        print(f"updated: {result['email']}")
        return
    print(f"[DRY-RUN] would update: {result['email']}")


if __name__ == "__main__":
    main()
