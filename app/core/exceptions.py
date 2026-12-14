from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

logger = get_logger(__name__)


class AppError(Exception):
    """Base class for errors the API knows how to turn into a response."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "bad_request"

    def __init__(
        self,
        message: str,
        details: Any = None,
        *,
        code: str | None = None,
        message_bn: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        self.message_bn = message_bn
        if code is not None:
            self.code = code


def payload_errors(exc: Any) -> list[dict[str, Any]]:
    """Field errors from a form ``payload`` JSON, shaped like FastAPI's body errors."""
    return [
        {"type": error["type"], "loc": ["payload", *error["loc"]], "msg": error["msg"]}
        for error in exc.errors(include_url=False, include_context=False, include_input=False)
    ]


class NotFoundError(AppError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"


class ConflictError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "conflict"


class AuthenticationError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthenticated"


class PermissionDeniedError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"


class PlanLimitError(PermissionDeniedError):
    """HTTP 403 machine-distinguishable plan entitlement / quota limit error."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "plan_limit"

    def __init__(
        self,
        message: str,
        *,
        message_bn: str = "",
        required_plan: str | None = None,
        current_plan: str | None = None,
        limit: int | None = None,
        details: Any = None,
    ) -> None:
        meta: dict[str, Any] = {
            "message_bn": message_bn or message,
            "required_plan": required_plan,
            "current_plan": current_plan,
            "limit": limit,
        }
        merged = {**meta, **details} if isinstance(details, dict) else meta
        super().__init__(message, details=merged, code="plan_limit")
        self.message_bn = message_bn or message
        self.required_plan = required_plan
        self.current_plan = current_plan
        self.limit = limit


class TooManyRequestsError(AppError):
    status_code = 429
    code = "rate_limited"


class UnprocessableError(AppError):
    status_code = 422
    code = "validation_error"


class CouponError(UnprocessableError):
    """A coupon the shopper sent cannot be used. `code` is the coupon error code."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.code = error_code


def _envelope(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details}}


_VALIDATION_LOC_ROOTS = frozenset({"body", "query", "path", "header", "cookie"})


def _validation_field(loc: Any) -> str:
    """Field path from a FastAPI/Pydantic `loc`, without the body/query/path root."""
    if not isinstance(loc, list | tuple):
        return "request"
    parts = list(loc)
    if parts and str(parts[0]) in _VALIDATION_LOC_ROOTS:
        parts = parts[1:]
    if not parts:
        return "request"
    label = ""
    for part in parts:
        if isinstance(part, int):
            label = f"{label}[{part}]"
            continue
        text = str(part)
        label = f"{label}.{text}" if label else text
    return label or "request"


def _validation_message_bn(errors: Any) -> str | None:
    """Bangla text attached by a field validator via ``ctx['message_bn']``."""
    if not isinstance(errors, list):
        return None
    pieces: list[str] = []
    for error in errors:
        if not isinstance(error, dict):
            continue
        ctx = error.get("ctx")
        if not isinstance(ctx, dict):
            continue
        raw = ctx.get("message_bn")
        if isinstance(raw, str) and raw.strip():
            pieces.append(raw.strip())
    if not pieces:
        return None
    return "; ".join(pieces)


def _validation_message(errors: Any) -> str:
    """Join each invalid field with its validation message for ``error.message``."""
    if not isinstance(errors, list):
        return "Request payload is invalid"
    pieces: list[str] = []
    for error in errors:
        if not isinstance(error, dict):
            continue
        raw_msg = error.get("msg")
        msg = raw_msg.strip() if isinstance(raw_msg, str) else ""
        if not msg:
            continue
        pieces.append(f"{_validation_field(error.get('loc'))}: {msg}")
    if not pieces:
        return "Request payload is invalid"
    return "; ".join(pieces)


def _jsonable(value: Any) -> Any:
    """Validation errors can carry raw request bytes. JSON cannot."""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
        return text if len(text) <= 200 else f"{text[:200]}…"
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _public_store_visibility_error_headers(
    request: Request, status_code: int
) -> dict[str, str] | None:
    """Keep unpublished/hidden store reads out of shared caches.

    A 404 raised before the route sets headers would otherwise leave
    ``Cache-Control`` unset. Success responses set the same headers in
    ``public_stores._apply_visibility_cache``.
    """
    if status_code != status.HTTP_404_NOT_FOUND or request.method not in {"GET", "HEAD"}:
        return None
    if "/public/stores/" not in request.url.path:
        return None
    from app.api.v1.endpoints.public_stores import PUBLIC_STORE_VISIBILITY_CACHE_HEADERS

    return dict(PUBLIC_STORE_VISIBILITY_CACHE_HEADERS)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        payload = _envelope(exc.code, exc.message, exc.details)
        if exc.message_bn:
            payload["error"]["message_bn"] = exc.message_bn
        if isinstance(exc, PlanLimitError):
            payload["error"]["message_bn"] = exc.message_bn
            payload["error"]["required_plan"] = exc.required_plan
            payload["error"]["current_plan"] = exc.current_plan
            payload["error"]["limit"] = exc.limit
        return JSONResponse(
            status_code=exc.status_code,
            content=payload,
            headers=_public_store_visibility_error_headers(request, exc.status_code),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = _jsonable(exc.errors())
        payload = _envelope(
            "validation_error",
            _validation_message(details),
            details,
        )
        message_bn = _validation_message_bn(details)
        if message_bn:
            payload["error"]["message_bn"] = message_bn
        return JSONResponse(status_code=422, content=payload)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope("http_error", str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_error",
            path=request.url.path,
            error_type=type(exc).__name__,
            exc_info=exc,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_envelope("internal_error", "An unexpected error occurred"),
        )
