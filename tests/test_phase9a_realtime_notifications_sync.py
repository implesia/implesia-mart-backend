"""Phase 9A regression tests: realtime apply/re-apply, top-up approve, payout approve & badges."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    PayoutRequestStatus,
    TopupRequestStatus,
)
from app.models.user import User, UserRole
from app.schemas.dropshipping import (
    AdminPayoutMarkPaidRequest,
    AdminTopupApproveRequest,
    DropshipperApplyRequest,
    PayoutMethod,
)
from app.services import dropship_wallet_service, dropshipping_service
from app.services.realtime_hub import STAFF_DROPSHIPPING_CHANNEL, user_channel

pytestmark = pytest.mark.asyncio


async def _make_user(
    db: AsyncSession,
    *,
    role: UserRole = UserRole.CUSTOMER,
    phone: str = "01710001111",
    email: str | None = None,
) -> User:
    u = User(
        full_name="Test Partner",
        phone=phone,
        email=email or f"p-{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("Pass1234!"),
        role=role,
        is_active=True,
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    return u


async def test_apply_and_reapply_publish_distinct_event_ids_to_admin_channel(
    db_session: AsyncSession,
) -> None:
    partner_user = await _make_user(db_session, phone="01712340001")
    admin_user = await _make_user(db_session, role=UserRole.SUPERADMIN, phone="01712340002")

    published: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_publish(channel: str, event: str, data: dict[str, Any]) -> None:
        published.append((channel, event, data))

    from tests.helpers_kyc import mint_service_nid_tokens

    payload = DropshipperApplyRequest(
        shop_name="Alpha Gadgets",
        shop_phone="01712340001",
        shop_address="Dhaka",
        nid_number="1234567890",
        payout_method=PayoutMethod.BKASH,
        payout_account_number="01712340001",
        payout_account_name="Alpha Owner",
        policy_accepted=True,
        **mint_service_nid_tokens(partner_user.id),
    )

    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new=AsyncMock(side_effect=fake_publish),
    ):
        profile_read = await dropshipping_service.apply_dropshipper(
            db_session, partner_user, payload
        )

    apply_alerts = [
        data
        for ch, ev, data in published
        if ch == STAFF_DROPSHIPPING_CHANNEL
        and ev == "dropshipping.alert"
        and data.get("event_type") == "application_submitted"
    ]
    assert len(apply_alerts) == 1
    first_event_id = apply_alerts[0].get("event_id")
    assert isinstance(first_event_id, str) and len(first_event_id) >= 16

    # Reject the application, then re-apply
    await dropshipping_service.admin_reject_partner(
        db_session,
        profile_read.id,
        reason="Please upload clearer NID",
        actor=admin_user,
    )

    published.clear()
    reapply_payload = payload.model_copy(update={"shop_name": "Alpha Gadgets Updated"})
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new=AsyncMock(side_effect=fake_publish),
    ):
        await dropshipping_service.apply_dropshipper(db_session, partner_user, reapply_payload)

    reapply_alerts = [
        data
        for ch, ev, data in published
        if ch == STAFF_DROPSHIPPING_CHANNEL
        and ev == "dropshipping.alert"
        and data.get("event_type") == "application_submitted"
    ]
    assert len(reapply_alerts) == 1
    second_event_id = reapply_alerts[0].get("event_id")
    assert isinstance(second_event_id, str) and len(second_event_id) >= 16
    assert second_event_id != first_event_id
    assert "Re-application" in reapply_alerts[0]["title"]


async def test_topup_approve_and_payout_approve_emit_partner_ws_and_admin_badges(
    db_session: AsyncSession,
) -> None:
    partner_user = await _make_user(db_session, phone="01712340011")
    admin_user = await _make_user(db_session, role=UserRole.SUPERADMIN, phone="01712340012")

    profile = DropshipperProfile(
        user_id=partner_user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"shop-{uuid.uuid4().hex[:6]}",
        shop_name="Realtime Partner Shop",
        shop_phone="01712340011",
        payout_method="bkash",
        payout_account_number="01712340011",
        payout_account_name="Realtime Owner",
        available_balance=1000,
        locked_withdrawal_balance=500,
    )
    db_session.add(profile)
    await db_session.flush()

    topup = DropshipperTopupRequest(
        dropshipper_id=partner_user.id,
        amount=600,
        payment_method="bkash",
        sender_number="01712340011",
        transaction_id=f"TOP{uuid.uuid4().hex[:8].upper()}",
        status=TopupRequestStatus.PENDING.value,
    )
    payout = DropshipperPayoutRequest(
        dropshipper_id=partner_user.id,
        amount=500,
        payout_method="bkash",
        payout_account_number="01712340011",
        payout_account_name="Realtime Owner",
        status=PayoutRequestStatus.PENDING.value,
    )
    db_session.add_all([topup, payout])
    await db_session.commit()
    await db_session.refresh(topup)
    await db_session.refresh(payout)

    published: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_publish(channel: str, event: str, data: dict[str, Any]) -> None:
        published.append((channel, event, data))

    with (
        patch(
            "app.services.notification_service.realtime_hub.publish",
            new=AsyncMock(side_effect=fake_publish),
        ),
        patch(
            "app.services.dropship_notification_service.realtime_hub.publish",
            new=AsyncMock(side_effect=fake_publish),
        ),
    ):
        await dropship_wallet_service.admin_approve_topup(
            db_session,
            topup.id,
            AdminTopupApproveRequest(admin_note="Verified"),
            actor=admin_user,
        )

    partner_ch = user_channel(partner_user.id)
    assert any(ch == partner_ch and ev == "notification.created" for ch, ev, _ in published)
    assert any(ch == partner_ch and ev == "notification.unread" for ch, ev, _ in published)
    topup_badges = [
        data
        for ch, ev, data in published
        if ch == STAFF_DROPSHIPPING_CHANNEL and ev == "dropshipping.badges"
    ]
    assert len(topup_badges) == 1
    assert topup_badges[0]["pending_topups"] == 0
    assert topup_badges[0]["pending_payouts"] == 1

    # Now approve payout -> pending_payouts drops to 0 and dropshipper gets WS notification
    published.clear()
    with (
        patch(
            "app.services.notification_service.realtime_hub.publish",
            new=AsyncMock(side_effect=fake_publish),
        ),
        patch(
            "app.services.dropship_notification_service.realtime_hub.publish",
            new=AsyncMock(side_effect=fake_publish),
        ),
    ):
        await dropship_wallet_service.admin_mark_payout_paid(
            db_session,
            payout.id,
            AdminPayoutMarkPaidRequest(
                transaction_id=f"PAY{uuid.uuid4().hex[:8].upper()}",
                admin_note="Sent via bKash",
            ),
            actor=admin_user,
        )

    assert any(ch == partner_ch and ev == "notification.created" for ch, ev, _ in published)
    assert any(ch == partner_ch and ev == "notification.unread" for ch, ev, _ in published)
    payout_badges = [
        data
        for ch, ev, data in published
        if ch == STAFF_DROPSHIPPING_CHANNEL and ev == "dropshipping.badges"
    ]
    assert len(payout_badges) == 1
    assert payout_badges[0]["pending_payouts"] == 0
