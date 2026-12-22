import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app import __version__
from app.api.v1.endpoints import health, metrics
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.media_files import MediaFiles
from app.db.session import engine
from app.middleware import (
    PublicCatalogCacheMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.rate_limit import limiter
from app.services import communication_service, storefront_revalidation
from app.services.realtime_hub import realtime_hub
from app.services.redis_client import redis_client
from app.services.scheduler_service import scheduler
from app.services.ws_manager import ws_manager

logger = get_logger(__name__)


def openapi_docs_urls() -> tuple[str | None, str | None, str | None]:
    """Return FastAPI docs routes. Staging and production keep them disabled."""
    if settings.openapi_docs_enabled:
        return "/docs", "/redoc", "/openapi.json"
    return None, None, None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    logger.info("startup", environment=settings.environment, version=__version__)
    ws_manager.set_conversation_access_checker(communication_service.can_access_conversation)
    await realtime_hub.start()
    await scheduler.start()
    reval_stop = asyncio.Event()
    reval_task = asyncio.create_task(
        storefront_revalidation.run_revalidation_flusher_loop(reval_stop)
    )
    try:
        yield
    finally:
        reval_stop.set()
        reval_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reval_task
        await scheduler.stop()
        await realtime_hub.stop()
        await redis_client.close()
        await engine.dispose()
        logger.info("shutdown")


_docs_url, _redoc_url, _openapi_url = openapi_docs_urls()
app = FastAPI(
    title=settings.project_name,
    version=__version__,
    lifespan=lifespan,
    docs_url=_docs_url,
    redoc_url=_redoc_url,
    openapi_url=_openapi_url,
)

app.state.limiter = limiter

app.add_middleware(SlowAPIMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Idempotency-Key",
        "X-Request-ID",
        "X-Cart-Token",
    ],
    expose_headers=["X-Request-ID"],
)
# Outermost: sees CORS ``Vary: Origin`` and the finished status / Set-Cookie.
app.add_middleware(PublicCatalogCacheMiddleware)

register_exception_handlers(app)


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    logger.warning("rate_limited", path=request.url.path, detail=str(exc.detail))
    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "code": "rate_limited",
                "message": "Too many requests.",
            }
        },
    )


app.include_router(health.router, prefix="/health", tags=["health"])
app.include_router(metrics.router, tags=["metrics"])
app.include_router(api_router, prefix=settings.api_v1_prefix)

# Local disk only. With R2 configured the container has nothing to create,
# and /media redirects to the public bucket URL.
if not settings.object_storage_enabled:
    settings.media_root.mkdir(parents=True, exist_ok=True)
app.mount("/media", MediaFiles(), name="media")


@app.get("/", tags=["meta"])
async def root() -> dict[str, str]:
    return {"name": settings.project_name, "version": __version__, "docs": "/docs"}
