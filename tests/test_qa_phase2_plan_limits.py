"""Phase 2 QA tests: plan limits, scheduler, entitlements, stock atomicity, and plan_limit errors."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.order import Order, OrderOrigin
from app.models.user import User, UserRole
from app.services import dropship_subscription_service


async def test_a20_offline_monthly_quota_uses_asia_dhaka_boundary(
    db_session: AsyncSession,
) -> None:
    partner = User(
        email="dhaka-quota@example.com",
        full_name="Dhaka Quota Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()

    dhaka = ZoneInfo("Asia/Dhaka")
    # 2026-04-30 23:30 Asia/Dhaka == 2026-04-30 17:30 UTC (still April in Dhaka)
    april_order_time = datetime(2026, 4, 30, 23, 30, tzinfo=dhaka).astimezone(UTC)
    # 2026-05-01 00:30 Asia/Dhaka == 2026-04-30 18:30 UTC (already May in Dhaka, April in UTC!)
    may_order_time = datetime(2026, 5, 1, 0, 30, tzinfo=dhaka).astimezone(UTC)

    for num, created_at in (
        ("IM-DHAKA-APR", april_order_time),
        ("IM-DHAKA-MAY", may_order_time),
    ):
        db_session.add(
            Order(
                number=num,
                source="direct",
                origin=OrderOrigin.OFFLINE.value,
                status="new",
                customer_name="Test Buyer",
                phone="01700000001",
                district="Dhaka",
                area="Mirpur",
                address="House 1",
                delivery_zone="inside",
                payment_method="cod",
                subtotal=500,
                shipping=70,
                total=570,
                dropshipper_id=partner.id,
                created_at=created_at,
            )
        )
    await db_session.commit()

    # Check at 2026-05-01 01:00 Asia/Dhaka (2026-04-30 19:00 UTC)
    check_now = datetime(2026, 5, 1, 1, 0, tzinfo=dhaka).astimezone(UTC)
    usage = await dropship_subscription_service._usage_counts(
        db_session, partner.id, now=check_now
    )
    assert usage.monthly_offline_orders_count == 1
