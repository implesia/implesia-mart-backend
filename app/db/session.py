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
    """Enforce statement, lock, and idle-in-tx timeouts on public read sessions (PostgreSQL).

    Uses SET LOCAL so settings stay transaction-scoped and safe under PgBouncer transaction pooling.
    """
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    stmt_ms = max(500, min(60000, int(settings.public_storefront_statement_timeout_ms)))
    lock_ms = max(500, min(60000, int(settings.public_storefront_lock_timeout_ms)))
    idle_ms = max(1000, min(300000, int(settings.public_storefront_idle_in_tx_timeout_ms)))
    await session.execute(text(f"SET LOCAL statement_timeout = '{stmt_ms}ms'"))
    await session.execute(text(f"SET LOCAL lock_timeout = '{lock_ms}ms'"))
    await session.execute(text(f"SET LOCAL idle_in_transaction_session_timeout = '{idle_ms}ms'"))


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
