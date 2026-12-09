import json

import redis
from fastapi import Request
from slowapi import Limiter

from app.api.deps import client_ip
from app.core.config import settings
from app.core.security import InvalidTokenError, decode_token


def _rate_limit_key(request: Request) -> str:
    return client_ip(request) or "anonymous"


def _json_object(request: Request) -> dict[str, object]:
    raw = getattr(request, "_body", b"") or b""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def login_account_key(request: Request) -> str:
    """One bucket per email, so a new address does not reset the password guesses."""
    email = str(_json_object(request).get("email") or "").strip().lower()
    if not email:
        return f"login-account:{_rate_limit_key(request)}"
    return f"login-account:{email}"


def customer_login_account_key(request: Request) -> str:
    """One bucket per customer identifier (phone or email), so guesses are tracked per account."""
    raw = _json_object(request)
    ident = str(raw.get("identifier") or raw.get("phone") or raw.get("email") or "").strip().lower()
    if not ident:
        return f"customer-login:{_rate_limit_key(request)}"
    return f"customer-login:{ident}"


def password_reset_identifier_key(request: Request) -> str:
    """One bucket per identifier on forgot-password so rotating IPs cannot spam one user."""
    raw = _json_object(request)
    ident = str(raw.get("identifier") or "").strip().lower()
    if not ident:
        return f"password-reset-ident:{_rate_limit_key(request)}"
    # Normalize common BD phone formatting so +88017... and 017... share one bucket.
    digits = "".join(ch for ch in ident if ch.isdigit())
    if digits.startswith("8801") and len(digits) == 13:
        ident = digits[2:]
    elif digits.startswith("01") and len(digits) == 11 and "@" not in ident:
        ident = digits
    return f"password-reset-ident:{ident}"


def refresh_account_key(request: Request) -> str:
    """One bucket per account named in a signed refresh token."""
    token = str(_json_object(request).get("refresh_token") or "")
    subject = _refresh_subject(token)
    if subject is None:
        return f"refresh-account:{_rate_limit_key(request)}"
    return f"refresh-account:{subject}"


def courier_check_account_key(request: Request) -> str:
    """One courier-check bucket per staff/partner account, so a new IP does not reset it."""
    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    subject = _access_subject(token)
    if subject is None:
        return f"courier-check-account:{_rate_limit_key(request)}"
    return f"courier-check-account:{subject}"


def partner_account_key(request: Request) -> str:
    """One bucket per authenticated partner account (uploads, billing actions)."""
    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    subject = _access_subject(token)
    if subject is None:
        return f"partner-account:{_rate_limit_key(request)}"
    return f"partner-account:{subject}"


def store_ip_key(request: Request) -> str:
    """One bucket per (store slug, client IP) for public storefront endpoints (B-07)."""
    slug = str(request.path_params.get("slug") or "unknown").strip().lower()
    return f"store-ip:{slug}:{_rate_limit_key(request)}"


def _access_subject(token: str) -> str | None:
    if not token:
        return None
    try:
        payload = decode_token(token, "access", verify_exp=False)
    except InvalidTokenError:
        return None
    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        return None
    return subject


def _refresh_subject(token: str) -> str | None:
    if not token:
        return None
    try:
        payload = decode_token(token, "refresh", verify_exp=False)
    except InvalidTokenError:
        return None
    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        return None
    return subject


# Redis storage keeps limits consistent across Gunicorn workers. There is no
# in-memory fallback: if Redis is down, limited routes cannot share one counter.
limiter = Limiter(
    key_func=_rate_limit_key,
    default_limits=[settings.rate_limit_default],
    storage_uri=settings.redis_url,
    enabled=settings.environment != "test",
)

_REDIS_URLS = ("redis://", "rediss://", "redis+unix://", "unix://")


def rate_limit_store_ready() -> bool:
    """The configured limit store answers. In-process memory storage always does."""
    url = settings.redis_url
    if not url.startswith(_REDIS_URLS):
        try:
            return bool(limiter._storage.check())
        except Exception:
            return False
    client = redis.Redis.from_url(
        url.replace("redis+unix://", "unix://", 1),
        socket_connect_timeout=1,
        socket_timeout=1,
    )
    try:
        return bool(client.ping())
    except Exception:
        return False
    finally:
        client.close()
