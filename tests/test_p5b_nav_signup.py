"""Phase 5B tests: home dual strip toggle & approval review time in dropshipping settings."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.models.user import User, UserRole
from app.schemas.dropshipping import DropshippingSettingsUpdate
from app.services import dropshipping_service


@pytest.fixture
async def db_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_home_dual_strip_toggle_and_review_time(db_session: AsyncSession) -> None:
    """Admin can toggle show_home_dual_strip and update approval review time; public reflects it."""
    admin = User(
        id=uuid.uuid4(),
        email="admin-p5b@implesia.com",
        password_hash="x",
        full_name="Admin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    db_session.add(admin)
    await db_session.commit()

    pub_default = await dropshipping_service.get_public_settings(db_session)
    assert pub_default.show_home_dual_strip is True
    assert "২৪–৪৮" in pub_default.approval_review_time_bn

    updated = await dropshipping_service.update_settings(
        db_session,
        DropshippingSettingsUpdate(
            show_home_dual_strip=False,
            approval_review_time_bn="১২–২৪ ঘণ্টার মধ্যে যাচাই",
            approval_review_time_en="Reviewed within 12–24 hours",
        ),
        actor=admin,
    )
    assert updated.show_home_dual_strip is False
    assert updated.approval_review_time_bn == "১২–২৪ ঘণ্টার মধ্যে যাচাই"

    pub_after = await dropshipping_service.get_public_settings(db_session)
    assert pub_after.show_home_dual_strip is False
    assert pub_after.approval_review_time_en == "Reviewed within 12–24 hours"
