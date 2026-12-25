"""Tests for Admin Dropshipper QA issues (backend):
1. Sending an admin partner warning records a `warning_sent` activity log event.
2. Admin Referrals API returns in-progress referral relationships (0/5 deliveries,
   referrer -> referee, status) globally and scoped by `profile_id`.
3. Admin Wallet Ledger & Partner Wallet tab support `entry_type` filter including `referral_bonus`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshipperWalletTransaction,
    PayoutMethod,
    WalletBucket,
    WalletEntryType,
)
from app.models.user import User, UserRole


async def _create_partner(
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    shop_slug: str,
    shop_name: str,
    referred_by_id: uuid.UUID | None = None,
) -> tuple[User, DropshipperProfile]:
    user = User(
        email=email,
        phone=phone,
        full_name=shop_name,
        password_hash=hash_password("QaAdminPass123!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_slug=shop_slug,
        shop_name=shop_name,
        shop_phone=phone,
        contact_email=email,
        nid_number="9876543210",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number=phone,
        payout_account_name=shop_name,
        referred_by_id=referred_by_id,
        approved_at=datetime.now(UTC),
    )
    db.add(prof)
    await db.commit()
    await db.refresh(user)
    await db.refresh(prof)
    return user, prof


@pytest.mark.asyncio
async def test_admin_send_warning_records_warning_sent_activity_event(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    _user, profile = await _create_partner(
        db_session,
        email="warn-audit@example.com",
        phone="01711112222",
        shop_slug="warn-audit-shop",
        shop_name="Warn Audit Shop",
    )

    resp = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile.id}/warnings",
        headers=auth_headers,
        json={
            "severity": "warning",
            "reason_code": "high_rto",
            "title": "High RTO Alert",
            "message": "Please verify customer addresses before dispatching.",
        },
    )
    assert resp.status_code == 201, resp.text

    # Global activity log filtered by warning_sent
    global_events = await client.get(
        "/api/v1/admin/dropshipping/console/events",
        headers=auth_headers,
        params={"event_type": "warning_sent"},
    )
    assert global_events.status_code == 200, global_events.text
    g_items = global_events.json()["items"]
    assert len(g_items) >= 1
    matching = [ev for ev in g_items if ev["dropshipper_id"] == str(profile.user_id)]
    assert len(matching) == 1
    assert matching[0]["event_type"] == "warning_sent"
    assert "High RTO Alert" in matching[0]["summary"]
    assert matching[0]["details"]["reason_code"] == "high_rto"

    # Partner-scoped activity tab filtered by warning_sent
    partner_events = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{profile.id}/events",
        headers=auth_headers,
        params={"event_type": "warning_sent"},
    )
    assert partner_events.status_code == 200, partner_events.text
    p_items = partner_events.json()["items"]
    assert len(p_items) == 1
    assert p_items[0]["event_type"] == "warning_sent"


@pytest.mark.asyncio
async def test_admin_referrals_returns_in_progress_relationships_globally_and_per_partner(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    referrer_user, referrer_prof = await _create_partner(
        db_session,
        email="referrer-qa@example.com",
        phone="01722223333",
        shop_slug="referrer-qa-shop",
        shop_name="Referrer QA Shop",
    )
    _referee_user, referee_prof = await _create_partner(
        db_session,
        email="referee-qa@example.com",
        phone="01733334444",
        shop_slug="referee-qa-shop",
        shop_name="Referee QA Shop",
        referred_by_id=referrer_user.id,
    )

    # Global referrals overview includes in-progress 0/5 relationship even with 0 reward rows
    res = await client.get(
        "/api/v1/admin/dropshipping/referrals",
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["in_progress_count"] >= 1
    rels = body["relationships"]
    found = [r for r in rels if r["referee_id"] == str(referee_prof.user_id)]
    assert len(found) == 1
    rel = found[0]
    assert rel["referrer_shop_name"] == "Referrer QA Shop"
    assert rel["referee_shop_name"] == "Referee QA Shop"
    assert rel["settled_delivered_orders"] == 0
    assert rel["required_delivered_orders"] == 5
    assert rel["overall_status"] == "in_progress"
    assert rel["referrer_profile_id"] == str(referrer_prof.id)
    assert rel["referee_profile_id"] == str(referee_prof.id)

    # Filtering by status=in_progress returns the relationship and no credited reward rows
    res_in_prog = await client.get(
        "/api/v1/admin/dropshipping/referrals",
        headers=auth_headers,
        params={"status": "in_progress"},
    )
    assert res_in_prog.status_code == 200
    assert len(res_in_prog.json()["items"]) == 0
    assert any(
        r["referee_id"] == str(referee_prof.user_id) for r in res_in_prog.json()["relationships"]
    )

    # Scoped to partner detail via profile_id
    res_partner = await client.get(
        "/api/v1/admin/dropshipping/referrals",
        headers=auth_headers,
        params={"profile_id": str(referrer_prof.id)},
    )
    assert res_partner.status_code == 200
    p_rels = res_partner.json()["relationships"]
    assert len(p_rels) == 1
    assert p_rels[0]["referee_shop_name"] == "Referee QA Shop"


@pytest.mark.asyncio
async def test_admin_wallet_ledger_and_partner_wallet_filter_by_entry_type_referral_bonus(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    user, prof = await _create_partner(
        db_session,
        email="wallet-filter@example.com",
        phone="01744445555",
        shop_slug="wallet-filter-shop",
        shop_name="Wallet Filter Shop",
    )

    db_session.add(
        DropshipperWalletTransaction(
            dropshipper_id=user.id,
            entry_type=WalletEntryType.REFERRAL_BONUS.value,
            amount=250,
            balance_bucket=WalletBucket.AVAILABLE.value,
            running_balance=250,
            idempotency_key=f"qa-test-ref-{uuid.uuid4().hex}",
            note="Referral delivery milestone bonus",
        )
    )
    db_session.add(
        DropshipperWalletTransaction(
            dropshipper_id=user.id,
            entry_type=WalletEntryType.ADMIN_ADJUSTMENT.value,
            amount=100,
            balance_bucket=WalletBucket.AVAILABLE.value,
            running_balance=350,
            idempotency_key=f"qa-test-adj-{uuid.uuid4().hex}",
            note="Manual goodwill credit",
        )
    )
    await db_session.commit()

    # Global ledger filtered to referral_bonus
    ref_only = await client.get(
        "/api/v1/admin/dropshipping/console/wallet-adjustments",
        headers=auth_headers,
        params={"entry_type": "referral_bonus"},
    )
    assert ref_only.status_code == 200, ref_only.text
    ref_items = ref_only.json()["items"]
    assert len(ref_items) == 1
    assert ref_items[0]["entry_type"] == "referral_bonus"
    assert ref_items[0]["amount"] == 250
    assert ref_items[0]["balance_after"] == 250

    # Global ledger with entry_type=all returns both
    all_entries = await client.get(
        "/api/v1/admin/dropshipping/console/wallet-adjustments",
        headers=auth_headers,
        params={"entry_type": "all"},
    )
    assert all_entries.status_code == 200
    all_types = {row["entry_type"] for row in all_entries.json()["items"]}
    assert {"referral_bonus", "admin_adjustment"}.issubset(all_types)

    # Partner Wallet tab filtered to referral_bonus
    partner_wallet = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{prof.id}/wallet",
        headers=auth_headers,
        params={"entry_type": "referral_bonus"},
    )
    assert partner_wallet.status_code == 200, partner_wallet.text
    pw_body = partner_wallet.json()
    assert pw_body["ledger_total"] == 1
    assert len(pw_body["ledger"]) == 1
    assert pw_body["ledger"][0]["entry_type"] == "referral_bonus"
