"""Phase 5A tests: public catalog preview field safety & landing settings/plans."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.models.dropshipper_subscription import DropshipperPlan
from app.models.product import Product
from app.services import dropship_subscription_service, dropshipping_service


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
async def test_public_catalog_preview_field_safety(db_session: AsyncSession) -> None:
    """Preview must expose ONLY title, image, retail_price & estimated profit range."""
    p_ok = Product(
        id=uuid.uuid4(),
        slug="tws-earbuds-pro",
        title="TWS Earbuds Pro",
        price=1400,
        cost_price=650,
        dropship_price=1000,
        quantity=42,
        status="available",
        content={},
        published=True,
        allow_dropshipping=True,
        image_src="/media/tws.jpg",
    )
    p_draft = Product(
        id=uuid.uuid4(),
        slug="hidden-draft",
        title="Hidden Draft",
        price=1000,
        cost_price=400,
        dropship_price=700,
        status="available",
        content={},
        published=False,
        allow_dropshipping=True,
    )
    p_retail_only = Product(
        id=uuid.uuid4(),
        slug="retail-only",
        title="Retail Only",
        price=1200,
        cost_price=500,
        dropship_price=None,
        status="available",
        content={},
        published=True,
        allow_dropshipping=False,
    )
    db_session.add_all([p_ok, p_draft, p_retail_only])
    await db_session.commit()

    resp = await dropshipping_service.list_public_catalog_preview(db_session, limit=6)
    assert len(resp.items) == 1
    item = resp.items[0]
    dumped = item.model_dump()

    assert set(dumped.keys()) == {
        "id",
        "title",
        "image",
        "retail_price",
        "estimated_profit_min",
        "estimated_profit_max",
    }
    for forbidden in (
        "cost_price",
        "dropship_price",
        "wholesale_price",
        "quantity",
        "stock_quantity",
        "min_sell_price",
        "max_sell_price",
    ):
        assert forbidden not in dumped

    assert item.title == "TWS Earbuds Pro"
    assert item.retail_price == 1400
    assert 0 < item.estimated_profit_min <= item.estimated_profit_max
    # Exact margin is 400; range should bracket it without leaking exact wholesale price
    assert item.estimated_profit_min < 400 < item.estimated_profit_max


@pytest.mark.asyncio
async def test_public_settings_and_tbd_plans(db_session: AsyncSession) -> None:
    """Public settings returns live counts, review time & launch mode; plans support TBD flag."""
    p = Product(
        id=uuid.uuid4(),
        slug="smart-watch-x",
        title="Smart Watch X",
        price=1800,
        cost_price=900,
        dropship_price=1350,
        status="available",
        content={},
        published=True,
        allow_dropshipping=True,
    )
    db_session.add(p)

    row = await dropshipping_service.get_settings_row(db_session)
    row.launch_mode_enabled = True
    row.launch_mode_note_bn = "লঞ্চ অফার: এখনই ফ্রি শুরু করুন।"
    row.approval_review_time_bn = "২৪ ঘণ্টার মধ্যে যাচাই"

    tbd_plan = DropshipperPlan(
        slug="pro-tbd",
        name="Pro",
        description="Upcoming tier",
        monthly_price=0,
        yearly_price=0,
        is_active=True,
        is_price_tbd=True,
        sort_order=2,
    )
    db_session.add(tbd_plan)
    await db_session.commit()

    pub = await dropshipping_service.get_public_settings(db_session)
    assert pub.launch_mode_enabled is True
    assert pub.launch_mode_note_bn == "লঞ্চ অফার: এখনই ফ্রি শুরু করুন।"
    assert pub.approval_review_time_bn == "২৪ ঘণ্টার মধ্যে যাচাই"
    assert pub.active_catalog_count == 1
    assert pub.active_partners_count is None  # hidden until >= 10 real approved partners

    plans = await dropship_subscription_service.list_public_plans(db_session)
    by_slug = {pl.slug: pl for pl in plans.items}
    assert by_slug["pro-tbd"].is_price_tbd is True
