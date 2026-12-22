import os

# Must be set before any app module reads the cached Settings instance.
os.environ.update(
    {
        "ENVIRONMENT": "test",
        "DEBUG": "false",
        "SECRET_KEY": "test-secret-key-not-used-in-production",
        "DATABASE_URL_OVERRIDE": "sqlite+aiosqlite:///:memory:",
        "REDIS_URL": "memory://",
        "CORS_ORIGINS": "http://testserver",
        "SMTP_HOST": "",
        "BREVO_API_KEY": "",
        "BREVO_API_URL": "https://api.brevo.com/v3/smtp/email",
        "EMAIL_ORDER_CONFIRMATION_ENABLED": "true",
        "EMAIL_ORDER_STATUS_UPDATES_ENABLED": "false",
        "TURNSTILE_SECRET_KEY": "",
        # Keep the suite on the local-disk media path even if a developer
        # .env points uploads at R2.
        "S3_ENDPOINT_URL": "",
        "S3_BUCKET": "",
        "S3_ACCESS_KEY_ID": "",
        "S3_SECRET_ACCESS_KEY": "",
        "MEDIA_PUBLIC_BASE_URL": "",
        # CAPI stays off in the suite even when a local .env has credentials.
        "META_PIXEL_ID": "",
        "META_CAPI_TOKEN": "",
        "META_TEST_EVENT_CODE": "",
        # Telegram stays off in the suite even when a local .env has a bot.
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_IDS": "",
        "TELEGRAM_NOTIFY_ORDER_CANCELLED": "false",
        "TELEGRAM_NOTIFY_LOW_STOCK": "false",
        "TELEGRAM_CHAT_FALLBACK_ENABLED": "false",
        "TELEGRAM_CHAT_FALLBACK_CHAT_IDS": "",
        "VAPID_PUBLIC_KEY": "",
        "VAPID_PRIVATE_KEY": "",
        "ADMIN_BASE_URL": "",
        # Customer SMS stays off even when a local .env turns it on.
        "CUSTOMER_SMS_ENABLED": "false",
        "CUSTOMER_SMS_PROVIDER": "log",
        "CUSTOMER_SMS_ON_CONFIRMED": "true",
        "CUSTOMER_SMS_ON_SHIPPED": "true",
        "DELIVERY_DAYS_INSIDE_DHAKA": "2",
        "DELIVERY_DAYS_OUTSIDE_DHAKA": "5",
        # Courier checks stay off and unauthenticated even when a local .env has keys.
        "COURIER_CHECK_ENABLED": "false",
        "COURIER_CHECK_CACHE_HOURS": "24",
        "COURIER_CHECK_TIMEOUT_SECONDS": "8",
        "COURIER_CHECK_RISK_HIGH_BELOW": "0.5",
        "COURIER_CHECK_RISK_MEDIUM_BELOW": "0.8",
        "RATE_LIMIT_COURIER_CHECK": "10/hour",
        "STEADFAST_API_KEY": "",
        "STEADFAST_SECRET_KEY": "",
        "PATHAO_USERNAME": "",
        "PATHAO_PASSWORD": "",
        "REDX_API_TOKEN": "",
        "REDX_PHONE": "",
        "REDX_PASSWORD": "",
        "COURIER_CHECK_GENERIC_URL": "",
        "COURIER_CHECK_GENERIC_API_KEY": "",
    }
)

from collections.abc import AsyncIterator  # noqa: E402

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool  # noqa: E402

import app.models  # noqa: E402, F401  (registers users and products on Base.metadata)
from app.api.deps import get_db  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.models.user import UserRole  # noqa: E402
from app.schemas.user import UserCreate  # noqa: E402
from app.services import permission_service, user_service  # noqa: E402
from app.services.redis_client import redis_client  # noqa: E402

TEST_PASSWORD = "sup3r-secret-passphrase"


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    permission_service.invalidate_permission_cache()
    redis_client.reset_memory_state()
    # StaticPool keeps the in-memory database alive across connections.
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        # System roles only. Legacy slugs (super_admin, admin, staff) are seeded
        # by migration 0108 and the Postgres fixture. Adding them here would
        # change the roles matrix the API tests assert.
        await permission_service.ensure_system_roles(session)
        yield session

    permission_service.invalidate_permission_cache()
    await engine.dispose()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        try:
            yield db_session
        except Exception:
            await db_session.rollback()
            raise

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client
    app.dependency_overrides.clear()


@pytest.fixture
async def superadmin_token(db_session: AsyncSession, client: AsyncClient) -> str:
    await user_service.create_user(
        db_session,
        UserCreate(
            email="admin@implesia.com",
            full_name="Implesia Mart Admin",
            password=TEST_PASSWORD,
            role=UserRole.SUPERADMIN,
        ),
    )
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@implesia.com", "password": TEST_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


@pytest.fixture
def auth_headers(superadmin_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {superadmin_token}"}
