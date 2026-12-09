from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

_pool_options: dict[str, object] = {}
if not settings.database_url.startswith("sqlite"):
    _pool_options = {
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "pool_recycle": settings.db_pool_recycle,
    }

engine = create_async_engine(
    settings.database_url,
    echo=settings.sql_echo and not settings.is_production,
    **_pool_options,
)

SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def apply_public_statement_timeout(session: AsyncSession) -> None:
    """Enforce per-statement timeout on public storefront read sessions (PostgreSQL only)."""
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    timeout_ms = max(500, min(60000, int(settings.public_storefront_statement_timeout_ms)))
    await session.execute(text(f"SET LOCAL statement_timeout = '{timeout_ms}ms'"))


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
