"""WebSocket endpoint (`WS /api/v1/ws?ticket=...`).

Zero PostgreSQL ``AsyncSession`` dependency is injected into the WebSocket handler so
long-lived connections NEVER hold database pool connections open.
"""

from __future__ import annotations

import asyncio
import contextlib
from urllib.parse import urlparse

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.config import settings
from app.core.logging import get_logger
from app.services.redis_client import redis_client
from app.services.ws_manager import (
    WS_CLOSE_AUTH_FAILED,
    WS_CLOSE_IDLE_TIMEOUT,
    ws_manager,
)

logger = get_logger(__name__)

router = APIRouter()


def _normalize_origin(raw: str) -> str:
    parsed = urlparse(raw.strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return raw.strip().rstrip("/").lower()


def _allowed_ws_origins() -> set[str]:
    origins: set[str] = set()
    for item in settings.cors_origins:
        if item and item.strip():
            origins.add(_normalize_origin(item))
    if settings.admin_base_url and settings.admin_base_url.strip():
        origins.add(_normalize_origin(settings.admin_base_url))
    return origins


def _is_allowed_ws_origin(origin: str | None) -> bool:
    allowed = _allowed_ws_origins()
    if origin is None or not origin.strip():
        # Browsers always send Origin on WebSocket handshakes. Allow missing Origin only in
        # local/test environments (or when no origins are configured) for non-browser tests.
        return not (settings.environment in {"production", "staging"} and allowed)
    normalized = _normalize_origin(origin)
    if not allowed:
        return False
    return normalized in allowed


@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    ticket: str | None = Query(default=None),
) -> None:
    """Authenticate via single-use 30s Redis ticket and enter zero-DB-hold event loop."""
    origin = websocket.headers.get("origin")
    if not _is_allowed_ws_origin(origin):
        logger.warning("ws_origin_rejected", origin=origin or "")
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    if not ticket:
        await websocket.accept()
        await websocket.close(code=WS_CLOSE_AUTH_FAILED, reason="Missing WebSocket ticket")
        return

    ticket_payload = await redis_client.consume_ws_ticket(ticket)
    if ticket_payload is None:
        await websocket.accept()
        await websocket.close(
            code=WS_CLOSE_AUTH_FAILED,
            reason="Invalid, expired, or already used WebSocket ticket",
        )
        return

    conn = await ws_manager.accept_connection(websocket, ticket_payload)
    if conn is None:
        return

    try:
        while True:
            try:
                raw_text = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=ws_manager.idle_timeout_seconds,
                )
            except TimeoutError:
                with contextlib.suppress(Exception):
                    await websocket.close(
                        code=WS_CLOSE_IDLE_TIMEOUT,
                        reason="Idle heartbeat timeout",
                    )
                break

            keep_open = await ws_manager.handle_client_message(conn, raw_text)
            if not keep_open:
                break
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("ws_loop_error", user_id=conn.user_id, error=str(exc))
    finally:
        await ws_manager.disconnect(conn)
