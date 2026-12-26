"""Phase 6A tests: bulk pricing preview/undo, payout xlsx export & bulk paid, eligibility & risk."""

from __future__ import annotations

import io
import uuid

import pytest
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    PayoutMethod,
    PayoutRequestStatus,
)
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.dropship_admin_automation import (
    BulkPricingRuleRequest,
    BulkToggleDropshippingRequest,
    PayoutBulkMarkPaidItem,
)
from app.services import dropship_admin_automation_service, dropshipping_service


@pytest.fixture
async def db_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


async def _make_admin(db: AsyncSession) -> User:
    admin = User(
        id=uuid.uuid4(),
        email="admin-p6a@implesia.com",
        password_hash="x",
        full_name="Admin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    db.add(admin)
    await db.commit()
    return admin


@pytest.mark.asyncio
async def test_bulk_pricing_preview_apply_and_one_click_undo(db_session: AsyncSession) -> None:
    """15 products priced in one action (missing cost warned & skipped) and undone in one click."""
    admin = await _make_admin(db_session)
    products: list[Product] = []
    for i in range(15):
        products.append(
            Product(
                id=uuid.uuid4(),
                slug=f"gadget-{i}",
                title=f"Gadget {i}",
                price=1500,
                cost_price=800 if i < 14 else None,
                dropship_price=1200,
                min_sell_price=1350,
                status="available",
                content={},
                published=True,
                allow_dropshipping=False,
            )
        )
    db_session.add_all(products)
    await db_session.commit()

    rule = BulkPricingRuleRequest(
        product_ids=[p.id for p in products],
        wholesale_mode="cost_plus_percent",
        wholesale_percent=25,
        min_sell_percent_of_retail=90,
        round_to=10,
        enable_dropshipping=True,
    )
    preview = await dropship_admin_automation_service.preview_bulk_pricing_rule(db_session, rule)
    assert preview.total_matched == 15
    assert preview.missing_cost_count == 1
    assert preview.affected_count == 14

    applied = await dropship_admin_automation_service.apply_bulk_pricing_rule(
        db_session, rule, actor=admin
    )
    assert applied.batch_id is not None
    assert applied.updated_count == 14
    assert applied.skipped_count == 1

    await db_session.refresh(products[0])
    assert products[0].dropship_price == 1000  # 800 * 1.25 = 1000
    assert products[0].min_sell_price == 1350  # 1500 * 0.90 = 1350
    assert products[0].allow_dropshipping is True

    # One-click undo restores all 14 products cleanly
    undone = await dropship_admin_automation_service.undo_catalog_batch(
        db_session, applied.batch_id, actor=admin
    )
    assert undone.updated_count == 14
    await db_session.refresh(products[0])
    assert products[0].dropship_price == 1200
    assert products[0].allow_dropshipping is False

    # Bulk toggle enable works too
    toggled = await dropship_admin_automation_service.apply_bulk_toggle_dropshipping(
        db_session,
        BulkToggleDropshippingRequest(product_ids=[products[0].id], allow_dropshipping=True),
        actor=admin,
    )
    assert toggled.updated_count == 1


@pytest.mark.asyncio
async def test_payout_batch_xlsx_export_preview_and_bulk_paid(db_session: AsyncSession) -> None:
    """Pending payouts export to .xlsx with bKash/Nagad/Bank columns, preview & bulk mark paid."""
    admin = await _make_admin(db_session)
    partner = User(
        id=uuid.uuid4(),
        email="partner-p6a@implesia.com",
        password_hash="x",
        full_name="Partner One",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(partner)
    profile = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="partner-one",
        shop_name="Partner One Shop",
        shop_phone="01711112222",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711112222",
        payout_account_name="Partner One",
        locked_withdrawal_balance=1500,
    )
    db_session.add(profile)
    payout = DropshipperPayoutRequest(
        id=uuid.uuid4(),
        dropshipper_id=partner.id,
        amount=1500,
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711112222",
        payout_account_name="Partner One",
        status=PayoutRequestStatus.PENDING.value,
    )
    db_session.add(payout)
    await db_session.commit()

    xlsx_bytes = await dropship_admin_automation_service.export_pending_payouts_xlsx(db_session)
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb.active
    assert ws is not None
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert "bkash_number" in headers
    assert "nagad_number" in headers
    assert "bank_account_number" in headers
    assert "trx_id" in headers
    assert ws.max_row == 2
    assert ws.cell(2, headers.index("bkash_number") + 1).value == "01711112222"

    # Fill trx_id in workbook and preview
    ws.cell(2, headers.index("trx_id") + 1).value = "BKA99887766"
    updated_buf = io.BytesIO()
    wb.save(updated_buf)

    preview = await dropship_admin_automation_service.preview_payout_batch_xlsx(
        db_session, updated_buf.getvalue()
    )
    assert preview.total_rows == 1
    assert preview.valid_count == 1
    assert preview.invalid_count == 0

    res = await dropship_admin_automation_service.bulk_mark_payouts_paid(
        db_session,
        [PayoutBulkMarkPaidItem(payout_id=payout.id, payment_reference="BKA99887766")],
        actor=admin,
    )
    assert res.paid_count == 1
    assert res.failed == []
    await db_session.refresh(payout)
    assert payout.status == PayoutRequestStatus.PAID.value
    assert payout.transaction_id == "BKA99887766"


@pytest.mark.asyncio
async def test_eligibility_indicator_auto_suspend_and_call_confirm_flag(
    db_session: AsyncSession,
) -> None:
    """Eligibility is advisory only; auto-suspend defaults OFF and suspends when enabled."""
    admin = await _make_admin(db_session)
    settings = await dropshipping_service.get_settings_row(db_session)
    assert settings.auto_suspend_enabled is False

    u_good = User(
        id=uuid.uuid4(),
        email="good@implesia.com",
        password_hash="x",
        full_name="Good Partner",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    u_risky = User(
        id=uuid.uuid4(),
        email="risky@implesia.com",
        password_hash="x",
        full_name="Risky Partner",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add_all([u_good, u_risky])

    good_prof = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=u_good.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="good-shop",
        shop_name="Good Shop",
        shop_phone="01710000001",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000001",
        payout_account_name="Good",
        delivered_count=10,
        returned_count=1,  # 9.09% RTO
        auto_forward_orders=False,
    )
    risky_prof = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=u_risky.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="risky-shop",
        shop_name="Risky Shop",
        shop_phone="01710000002",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000002",
        payout_account_name="Risky",
        delivered_count=7,
        returned_count=9,  # 56.25% RTO >= 45% across 16 orders >= 15 (default min_orders)
        auto_forward_orders=True,
    )
    db_session.add_all([good_prof, risky_prof])
    await db_session.commit()

    # Eligibility: good is eligible, risky is not; neither has auto_forward_orders mutated!
    assert dropship_admin_automation_service.is_partner_auto_forward_eligible(good_prof, settings)
    assert not dropship_admin_automation_service.is_partner_auto_forward_eligible(
        risky_prof, settings
    )
    assert good_prof.auto_forward_orders is False

    # Call-to-confirm flag on first N orders of new partners
    assert dropship_admin_automation_service.get_partner_order_call_confirm_flag(
        is_dropship_order=True, partner_delivered_count=2, threshold=3
    )
    assert not dropship_admin_automation_service.get_partner_order_call_confirm_flag(
        is_dropship_order=True, partner_delivered_count=3, threshold=3
    )
    assert not dropship_admin_automation_service.get_partner_order_call_confirm_flag(
        is_dropship_order=False, partner_delivered_count=0, threshold=3
    )

    # Auto-suspend default OFF -> suspends nobody
    off_res = await dropship_admin_automation_service.evaluate_auto_suspend_risk(
        db_session, actor=admin
    )
    assert off_res.enabled is False
    assert off_res.suspended_partner_ids == []

    # Turn auto-suspend ON -> suspends risky_prof only
    settings.auto_suspend_enabled = True
    await db_session.commit()

    on_res = await dropship_admin_automation_service.evaluate_auto_suspend_risk(
        db_session, actor=admin
    )
    assert on_res.enabled is True
    assert on_res.suspended_partner_ids == [risky_prof.id]
    await db_session.refresh(risky_prof)
    assert risky_prof.status == DropshipperStatus.SUSPENDED.value
    assert risky_prof.auto_forward_locked is True
