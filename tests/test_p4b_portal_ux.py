"""Tests for Phase 4B Portal UX (onboarding, bulk add, billing history, payout change)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_subscription import DropshipperPlan, DropshipperPlanPaymentRequest
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
)
from app.models.product import Product
from app.models.user import User, UserRole


async def _login_partner(client: AsyncClient, partner: User) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": partner.email or partner.phone, "password": "Pass1234!"},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.mark.asyncio
async def test_onboarding_checklist_bulk_add_billing_history_and_payout_change(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    suffix = uuid.uuid4().hex[:5]
    now = datetime.now(UTC)

    settings_row = await db_session.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1)
        db_session.add(settings_row)
    settings_row.onboarding_help_video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    partner = User(
        email=f"p4b-{suffix}@implesia.com",
        phone=f"01766{suffix}",
        full_name="New Reseller",
        role=UserRole.DROPSHIPPER.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()

    prof = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        tier="new",
        shop_slug=f"p4b-shop-{suffix}",
        shop_name=f"P4B Shop {suffix}",
        shop_phone="01811112222",
        payout_method="bkash",
        payout_account_number="01811112222",
        payout_account_name="New Reseller",
    )
    db_session.add(prof)

    p1 = Product(
        slug=f"p4b-item1-{suffix}",
        title="Smart Band",
        category="gadget",
        status="available",
        price=1400,
        dropship_price=950,
        min_sell_price=1200,
        allow_dropshipping=True,
        quantity=15,
        published=True,
        content={},
    )
    p2 = Product(
        slug=f"p4b-item2-{suffix}",
        title="USB-C Hub",
        category="gadget",
        status="available",
        price=900,
        dropship_price=600,
        min_sell_price=750,
        allow_dropshipping=True,
        quantity=20,
        published=True,
        content={},
    )
    plan = DropshipperPlan(
        slug=f"growth-p4b-{suffix}",
        name="Growth",
        monthly_price=990,
        yearly_price=9900,
        is_active=True,
    )
    db_session.add_all([p1, p2, plan])
    await db_session.flush()

    db_session.add(
        DropshipperPlanPaymentRequest(
            dropshipper_id=partner.id,
            plan_id=plan.id,
            billing_cycle="monthly",
            amount=990,
            payment_method="bkash",
            sender_number="01811112222",
            transaction_id=f"TRX-P4B-{suffix}",
            status="approved",
            processed_at=now,
        )
    )
    p1_id, p2_id = p1.id, p2.id
    await db_session.commit()

    hdr = await _login_partner(client, partner)

    # 1. Onboarding checklist starts with 2/7 complete (email + payout account)
    r_ob = await client.get("/api/v1/dropshipper/onboarding", headers=hdr)
    assert r_ob.status_code == 200, r_ob.text
    ob = r_ob.json()
    assert ob["total_count"] == 7
    assert ob["completed_count"] == 2
    assert ob["help_video_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert ob["dismissed"] is False

    # 2. Bulk add 2 catalog products -> onboarding progresses (first_product + set_prices)
    r_bulk = await client.post(
        "/api/v1/dropshipper/catalog/bulk-add",
        json={"product_ids": [str(p1_id), str(p2_id)]},
        headers=hdr,
    )
    assert r_bulk.status_code == 200, r_bulk.text
    assert r_bulk.json()["added"] == 2

    # 3. Mark store shared -> checklist reaches 5/7, then dismiss persists
    r_sh = await client.post("/api/v1/dropshipper/onboarding/mark-shared", headers=hdr)
    assert r_sh.status_code == 200
    assert r_sh.json()["completed_count"] == 5

    r_dis = await client.post("/api/v1/dropshipper/onboarding/dismiss", headers=hdr)
    assert r_dis.status_code == 200
    assert r_dis.json()["dismissed"] is True

    # 4. Billing history returns partner's own payments matching admin records
    r_hist = await client.get("/api/v1/dropshipper/billing/history", headers=hdr)
    assert r_hist.status_code == 200, r_hist.text
    hist = r_hist.json()["items"]
    assert len(hist) == 1
    assert hist[0]["transaction_id"] == f"TRX-P4B-{suffix}"
    assert hist[0]["amount"] == 990

    # 5. Payout account change request (creates 1 pending, blocks duplicate pending with 409)
    r_chg = await client.post(
        "/api/v1/dropshipper/wallet/payout-account-change",
        json={
            "payout_method": "nagad",
            "payout_account_number": "01911223344",
            "payout_account_name": "New Reseller Nagad",
            "reason": "Switched primary wallet to Nagad",
        },
        headers=hdr,
    )
    assert r_chg.status_code == 200, r_chg.text
    assert r_chg.json()["status"] == "pending"

    r_dup = await client.post(
        "/api/v1/dropshipper/wallet/payout-account-change",
        json={
            "payout_method": "nagad",
            "payout_account_number": "01911223344",
            "payout_account_name": "New Reseller Nagad",
            "reason": "Duplicate",
        },
        headers=hdr,
    )
    assert r_dup.status_code == 409
