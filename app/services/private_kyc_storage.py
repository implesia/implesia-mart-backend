"""Private storage and short-lived signed URLs for sensitive KYC (NID) documents.

NID front/back images are NEVER stored in the public media bucket or under the
public ``media_root`` directory.

- When ``S3_PRIVATE_BUCKET`` (+ endpoint & credentials, falling back to ``S3_*``)
  is configured, objects go into that private Cloudflare R2 bucket with
  ``CacheControl="private, no-store"`` and are served only via short-lived SigV4
  presigned GET URLs (strictly capped at 10 minutes / 600 seconds).
- Outside production, when ``S3_PRIVATE_BUCKET`` is empty, objects are stored
  under ``PRIVATE_MEDIA_ROOT`` (strictly outside ``MEDIA_ROOT``, never mounted
  under ``/media``) and served only via short-lived HMAC-signed URLs on
  ``GET /api/v1/dropshipper/kyc-files/signed`` (also capped at 600 seconds).
- In production, an unconfigured private bucket refuses NID uploads with HTTP
  503 (``kyc_storage_not_configured``).

Raw private storage keys are NEVER returned to clients; upload endpoints return
an HMAC-signed ``upload_token`` bound to ``(user_id, side, key)`` plus a
short-lived signed ``preview_url``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import UploadFile

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.core.logging import get_logger
from app.services import image_storage

logger = get_logger("private_kyc_storage")

KycSide = Literal["nid_front", "nid_back"]

MAX_SIGNED_URL_TTL_SECONDS = 600  # 10 minutes hard ceiling
MIN_SIGNED_URL_TTL_SECONDS = 30
UPLOAD_TOKEN_TTL_SECONDS = 3600

_READ_CHUNK = 64 * 1024
_KYC_CONTENT_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
# Declared multipart Content-Type -> sniffed suffix. image/jpg is a common browser alias.
_NID_CONTENT_TYPE_SUFFIX: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/pjpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
_NID_TYPE_MESSAGE = "NID image must be a JPEG, PNG, or WEBP file"
_NID_TYPE_MESSAGE_BN = "এনআইডি ছবি JPEG, PNG অথবা WEBP ফরম্যাটের হতে হবে।"
_KYC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
)
_PRIVATE_KEY_RE = re.compile(
    r"^(?:kyc/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"(?:nid_front|nid_back)|"
    r"returns/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"evidence)/[0-9a-f]{32}\.(jpg|png|webp)$"
)


class KycStorageUnavailableError(AppError):
    """Private KYC storage is not configured in production. Status 503."""

    status_code = 503
    code = "kyc_storage_not_configured"

    def __init__(
        self,
        message: str = "Private KYC storage is not configured. Contact support.",
    ) -> None:
        super().__init__(message)


def sniff_kyc_image(
    data: bytes,
    *,
    label: str = "NID image",
    code: str = "invalid_kyc_file_type",
) -> str:
    """Allow only JPEG, PNG, or WEBP magic bytes (reject GIF/SVG/HTML/PDF/etc.)."""
    if data[:4] == b"RIFF" and len(data) >= 12 and data[8:12] == b"WEBP":
        return ".webp"
    for signature, suffix in _KYC_SIGNATURES:
        if data.startswith(signature):
            return suffix
    raise UnprocessableError(
        f"{label} must be a JPEG, PNG, or WEBP file",
        code=code,
        message_bn=_NID_TYPE_MESSAGE_BN if code == "invalid_kyc_file_type" else None,
    )


async def read_kyc_image(
    upload: UploadFile,
    *,
    label: str = "NID image",
    type_code: str = "invalid_kyc_file_type",
    size_code: str = "kyc_file_too_large",
) -> bytes:
    """Read and validate an uploaded image against size and magic-byte rules."""
    chunks: list[bytes] = []
    total = 0
    limit = settings.max_kyc_image_bytes
    while True:
        chunk = await upload.read(_READ_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            megabytes = limit // (1024 * 1024)
            raise UnprocessableError(
                f"{label} exceeds maximum size of {megabytes} MB",
                code=size_code,
                message_bn=(
                    f"এনআইডি ছবির সর্বোচ্চ আকার {megabytes} এমবি।"
                    if size_code == "kyc_file_too_large"
                    else None
                ),
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise UnprocessableError(f"{label} is empty", code=type_code)
    sniff_kyc_image(data, label=label, code=type_code)
    return data


def assert_nid_image_content_type(content_type: str | None, data: bytes) -> None:
    """Require an allowed NID Content-Type that matches the sniffed magic bytes.

    ``read_kyc_image`` already rejects non-image bytes. This also rejects a
    mismatched or missing multipart type (for example ``image/jpeg`` on a PNG).
    """
    raw = (content_type or "").split(";", 1)[0].strip().lower()
    expected = _NID_CONTENT_TYPE_SUFFIX.get(raw)
    if expected is None:
        raise UnprocessableError(
            _NID_TYPE_MESSAGE,
            code="invalid_kyc_file_type",
            message_bn=_NID_TYPE_MESSAGE_BN,
        )
    actual = sniff_kyc_image(data)
    if actual != expected:
        raise UnprocessableError(
            "NID image content type does not match the file",
            code="invalid_kyc_file_type",
            message_bn="এনআইডি ছবির ধরন এবং ফাইলের ভেতরের ডেটা মিলছে না। JPEG, PNG অথবা WEBP দিন।",
        )


def is_valid_private_key(key: str | None) -> bool:
    return bool(isinstance(key, str) and _PRIVATE_KEY_RE.fullmatch(key.strip()))


def _private_root() -> Path:
    media_resolved = settings.media_root.resolve()
    private_resolved = settings.private_media_root.resolve()
    if private_resolved == media_resolved or media_resolved in private_resolved.parents:
        raise KycStorageUnavailableError("Private KYC folder must be outside public media_root")
    return private_resolved


def _local_path_for_key(key: str) -> Path:
    if not is_valid_private_key(key):
        raise UnprocessableError("Invalid private KYC key", code="invalid_kyc_token")
    root = _private_root()
    target = (root / key).resolve()
    if root not in target.parents:
        raise UnprocessableError("Invalid private KYC path", code="invalid_kyc_token")
    return target


def _kyc_s3() -> Any:
    return boto3.client(
        "s3",
        endpoint_url=settings.kyc_s3_effective_endpoint,
        aws_access_key_id=settings.kyc_s3_effective_access_key_id,
        aws_secret_access_key=settings.kyc_s3_effective_secret_access_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def _content_type_for_key(key: str) -> str:
    suffix = Path(key).suffix.lower()
    return _KYC_CONTENT_TYPES.get(suffix, "application/octet-stream")


def store_kyc_image(
    data: bytes,
    *,
    user_id: uuid.UUID,
    side: KycSide,
) -> str:
    """Persist validated KYC image bytes into private storage and return the private key."""
    suffix = sniff_kyc_image(data)
    content_type = _KYC_CONTENT_TYPES[suffix]
    key = f"kyc/{user_id}/{side}/{uuid.uuid4().hex}{suffix}"

    if settings.private_object_storage_enabled:
        try:
            _kyc_s3().put_object(
                Bucket=settings.s3_private_bucket.strip(),
                Key=key,
                Body=data,
                ContentType=content_type,
                CacheControl="private, no-store",
            )
        except (BotoCoreError, ClientError):
            logger.error("kyc_private_upload_failed", side=side)
            raise RuntimeError("Could not store private KYC document") from None
        return key

    if settings.is_production:
        logger.error("kyc_private_storage_not_configured", side=side)
        raise KycStorageUnavailableError()

    target = _local_path_for_key(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return key


def verify_private_object(key: str, *, expected_size: int | None = None) -> bool:
    """Verify that a private KYC object exists and (optionally) matches byte length."""
    if not is_valid_private_key(key):
        return False

    if settings.private_object_storage_enabled:
        try:
            head = _kyc_s3().head_object(
                Bucket=settings.s3_private_bucket.strip(),
                Key=key,
            )
        except (BotoCoreError, ClientError):
            return False
        if expected_size is not None:
            actual = head.get("ContentLength")
            return isinstance(actual, int) and actual == expected_size
        return True

    if settings.is_production:
        return False

    try:
        target = _local_path_for_key(key)
    except AppError:
        return False
    if not target.is_file():
        return False
    if expected_size is not None:
        return target.stat().st_size == expected_size
    return True


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


def _sign_token(purpose: str, payload: dict[str, Any]) -> str:
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body_b64 = _b64url_encode(body)
    mac = hmac.new(
        settings.secret_key.encode("utf-8"),
        f"{purpose}:{body_b64}".encode(),
        hashlib.sha256,
    ).digest()
    return f"{body_b64}.{_b64url_encode(mac)}"


def _verify_token(purpose: str, token: str) -> dict[str, Any]:
    cleaned = token.strip()
    if "." not in cleaned:
        raise UnprocessableError("Invalid KYC token", code="invalid_kyc_token")
    body_b64, sig_b64 = cleaned.split(".", 1)
    expected = hmac.new(
        settings.secret_key.encode("utf-8"),
        f"{purpose}:{body_b64}".encode(),
        hashlib.sha256,
    ).digest()
    try:
        provided = _b64url_decode(sig_b64)
    except Exception:
        raise UnprocessableError("Invalid KYC token", code="invalid_kyc_token") from None
    if not hmac.compare_digest(expected, provided):
        raise UnprocessableError("Invalid KYC token", code="invalid_kyc_token")
    try:
        parsed = json.loads(_b64url_decode(body_b64).decode("utf-8"))
    except Exception:
        raise UnprocessableError("Invalid KYC token", code="invalid_kyc_token") from None
    if not isinstance(parsed, dict):
        raise UnprocessableError("Invalid KYC token", code="invalid_kyc_token")
    exp = parsed.get("exp")
    if not isinstance(exp, int) or int(time.time()) > exp:
        raise UnprocessableError("KYC token has expired", code="invalid_kyc_token")
    return parsed


def create_upload_token(
    key: str,
    *,
    user_id: uuid.UUID,
    side: KycSide,
    expires_in: int = UPLOAD_TOKEN_TTL_SECONDS,
) -> str:
    """Mint an opaque HMAC-signed receipt token so raw private keys never leave the API."""
    if not is_valid_private_key(key):
        raise ValueError("Invalid private KYC key")
    exp = int(time.time()) + max(60, min(expires_in, UPLOAD_TOKEN_TTL_SECONDS))
    return _sign_token(
        "kyc-upload",
        {"k": key, "u": str(user_id), "s": side, "exp": exp},
    )


def verify_upload_token(
    token: str,
    *,
    user_id: uuid.UUID,
    side: KycSide,
) -> str:
    """Validate an upload receipt token belongs to ``user_id`` & ``side`` and exists privately."""
    data = _verify_token("kyc-upload", token)
    key = data.get("k")
    if (
        not isinstance(key, str)
        or data.get("u") != str(user_id)
        or data.get("s") != side
        or not is_valid_private_key(key)
        or not key.startswith(f"kyc/{user_id}/{side}/")
    ):
        raise UnprocessableError("Invalid KYC upload token", code="invalid_kyc_token")
    if not verify_private_object(key):
        raise UnprocessableError(
            "Uploaded KYC document could not be found. Please upload again.",
            code="invalid_kyc_token",
        )
    return key


def store_return_photo(data: bytes, *, user_id: uuid.UUID) -> str:
    """Persist validated return-evidence photo bytes into private storage (NEVER public)."""
    suffix = sniff_kyc_image(data)
    content_type = _KYC_CONTENT_TYPES[suffix]
    key = f"returns/{user_id}/evidence/{uuid.uuid4().hex}{suffix}"

    if settings.private_object_storage_enabled:
        try:
            _kyc_s3().put_object(
                Bucket=settings.s3_private_bucket.strip(),
                Key=key,
                Body=data,
                ContentType=content_type,
                CacheControl="private, no-store",
            )
        except (BotoCoreError, ClientError):
            logger.error("return_private_upload_failed")
            raise RuntimeError("Could not store private return photo") from None
        return key

    if settings.is_production:
        logger.error("return_private_storage_not_configured")
        raise KycStorageUnavailableError(
            "Private photo storage is not configured. Contact support."
        )

    target = _local_path_for_key(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return key


def create_return_upload_token(
    key: str,
    *,
    user_id: uuid.UUID,
    expires_in: int = UPLOAD_TOKEN_TTL_SECONDS,
) -> str:
    """Mint an opaque HMAC-signed receipt token for a private return-evidence photo."""
    if not is_valid_private_key(key) or not key.startswith(f"returns/{user_id}/evidence/"):
        raise ValueError("Invalid private return photo key")
    exp = int(time.time()) + max(60, min(expires_in, UPLOAD_TOKEN_TTL_SECONDS))
    return _sign_token("return-upload", {"k": key, "u": str(user_id), "exp": exp})


def verify_return_upload_token(token: str, *, user_id: uuid.UUID) -> str:
    """Validate a return-photo upload token belongs to ``user_id`` and exists privately."""
    data = _verify_token("return-upload", token)
    key = data.get("k")
    if (
        not isinstance(key, str)
        or data.get("u") != str(user_id)
        or not is_valid_private_key(key)
        or not key.startswith(f"returns/{user_id}/evidence/")
    ):
        raise UnprocessableError("Invalid return photo token", code="invalid_return_photo_token")
    if not verify_private_object(key):
        raise UnprocessableError(
            "Uploaded return photo could not be found. Please upload again.",
            code="invalid_return_photo_token",
        )
    return key


def clamp_signed_ttl(expires_in: int | None = None) -> int:
    raw = settings.kyc_signed_url_ttl_seconds if expires_in is None else expires_in
    return max(MIN_SIGNED_URL_TTL_SECONDS, min(int(raw), MAX_SIGNED_URL_TTL_SECONDS))


def create_signed_url(
    key: str,
    *,
    expires_in: int | None = None,
    api_base_url: str | None = None,
) -> tuple[str, datetime, int]:
    """Generate a short-lived signed URL (strictly <= 600s) for a private KYC key."""
    if not is_valid_private_key(key):
        raise NotFoundError("KYC document not found")

    ttl = clamp_signed_ttl(expires_in)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl)

    if settings.private_object_storage_enabled:
        try:
            url = str(
                _kyc_s3().generate_presigned_url(
                    "get_object",
                    Params={
                        "Bucket": settings.s3_private_bucket.strip(),
                        "Key": key,
                    },
                    ExpiresIn=ttl,
                )
            )
        except (BotoCoreError, ClientError):
            logger.error("kyc_presign_failed")
            raise RuntimeError("Could not generate signed URL for KYC document") from None
        return url, expires_at, ttl

    if settings.is_production:
        raise KycStorageUnavailableError()

    exp_ts = int(now.timestamp()) + ttl
    signed_token = _sign_token("kyc-local-read", {"k": key, "exp": exp_ts})
    encoded = quote(signed_token, safe="")
    path = f"{settings.api_v1_prefix}/dropshipper/kyc-files/signed?token={encoded}"
    base = (api_base_url or "").strip().rstrip("/")
    url = f"{base}{path}" if base else path
    return url, expires_at, ttl


def resolve_local_signed_file(token: str) -> tuple[Path, str]:
    """Validate a local-dev signed KYC URL token and return ``(path, content_type)``."""
    if settings.is_production or settings.private_object_storage_enabled:
        raise NotFoundError("Not found")
    try:
        data = _verify_token("kyc-local-read", token)
    except UnprocessableError:
        raise PermissionDeniedError(
            "Signed KYC link is invalid or expired",
            code="kyc_link_expired",
        ) from None
    key = data.get("k")
    if not isinstance(key, str) or not is_valid_private_key(key):
        raise PermissionDeniedError(
            "Signed KYC link is invalid or expired",
            code="kyc_link_expired",
        )
    target = _local_path_for_key(key)
    if not target.is_file():
        raise NotFoundError("KYC document not found")
    return target, _content_type_for_key(key)


def public_ref_to_object_key(public_ref: str) -> str | None:
    """Convert a legacy public ``/media/...`` or public-domain URL to a safe ``folder/name`` key."""
    raw = (public_ref or "").strip()
    if not raw:
        return None
    path = urlsplit(raw).path if raw.startswith(("http://", "https://")) else raw
    if path.startswith("/media/"):
        path = path.removeprefix("/media/")
    return image_storage.safe_object_key(path)


def read_public_media_bytes(public_ref: str) -> tuple[str, bytes]:
    """Read legacy public NID bytes from public R2 bucket or local ``media_root``."""
    object_key = public_ref_to_object_key(public_ref)
    if object_key is None:
        raise ValueError(f"Unsupported public media reference: {public_ref!r}")

    if settings.object_storage_enabled:
        resp = image_storage._s3().get_object(
            Bucket=settings.s3_bucket.strip(),
            Key=object_key,
        )
        body = resp["Body"].read()
        if not isinstance(body, bytes) or not body:
            raise ValueError(f"Empty public S3 object: {object_key}")
        return object_key, body

    root = settings.media_root.resolve()
    target = (root / object_key).resolve()
    if root not in target.parents or not target.is_file():
        raise FileNotFoundError(f"Public media file not found on disk: {object_key}")
    return object_key, target.read_bytes()
