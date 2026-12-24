"""Tests for Hybrid Admin Warning / Notice system, warning_count, history,
graceful SMTP failure handling, and advisory_high_risk flag.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    PayoutMethod,
)
from app.models.notification import CustomerNotification
from app.models.user import User, UserRole
from app.services import email_service


async def _make_partner(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    shop_slug: str,
    delivered_count: int = 0,
    returned_count: int = 0,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    user = User(
        email=email,
        phone=phone,
        full_name="Warn Test Partner",
        password_hash=hash_password("WarnPass123!"),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=shop_slug,
        shop_name=f"Shop {shop_slug}",
        shop_phone=phone,
        contact_email=email,
        nid_number="1234567890",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number=phone,
        delivered_count=delivered_count,
        returned_count=returned_count,
    )
    db.add(prof)
    await db.commit()
    await db.refresh(user)
    await db.refresh(prof)

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "WarnPass123!"},
    )
    assert login.status_code == 200, login.text
    return user, prof, {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.asyncio
async def test_send_warning_increments_count_notifies_and_never_auto_bans(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, prof, partner_headers = await _make_partner(
        client,
        db_session,
        email="warn-ok@example.com",
        phone="01720000101",
        shop_slug="warn-ok-shop",
    )

    sent_calls: list[dict[str, Any]] = []

    async def _fake_send_email(**kwargs: Any) -> bool:
        sent_calls.append(kwargs)
        return True

    monkeypatch.setattr(email_service, "send_email", _fake_send_email)

    res = await client.post(
        f"/api/v1/admin/dropshipping/partners/{prof.id}/warnings",
        headers=auth_headers,
        json={
            "severity": "warning",
            "reason_code": "high_rto",
            "title": "High Return Rate Notice",
            "message": (
                "Your recent RTO rate exceeded policy guidance. Please verify orders by phone."
            ),
        },
    )
    assert res.status_code == 201, res.text
    w = res.json()
    assert w["severity"] == "warning"
    assert w["reason_code"] == "high_rto"
    assert w["email_sent"] is True
    assert len(sent_calls) == 1
    assert sent_calls[0]["template"] == "dropshipper_warning"

    # Partner detail reflects warning_count=1, last_warning_at set, status stays APPROVED
    detail = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof.id}", headers=auth_headers
    )
    assert detail.status_code == 200
    d = detail.json()
    assert d["warning_count"] == 1
    assert d["last_warning_at"] is not None
    assert d["status"] == "approved"

    # In-app notification created
    notifs = (
        (
            await db_session.execute(
                select(CustomerNotification).where(
                    CustomerNotification.user_id == user.id,
                    CustomerNotification.type == "dropshipper_warning",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(notifs) == 1

    # Admin history & partner /warnings both return the immutable warning
    hist = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof.id}/warnings", headers=auth_headers
    )
    assert hist.status_code == 200
    assert hist.json()["total"] == 1
    assert hist.json()["items"][0]["title"] == "High Return Rate Notice"

    my_w = await client.get("/api/v1/dropshipper/warnings", headers=partner_headers)
    assert my_w.status_code == 200
    assert my_w.json()["total"] == 1
    assert my_w.json()["items"][0]["id"] == w["id"]


@pytest.mark.asyncio
async def test_send_warning_graceful_smtp_failure_saves_email_sent_false(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, prof, _ = await _make_partner(
        client,
        db_session,
        email="warn-smtp-fail@example.com",
        phone="01720000102",
        shop_slug="warn-smtp-shop",
    )

    async def _boom(**_kwargs: Any) -> bool:
        raise RuntimeError("SMTP connection refused")

    monkeypatch.setattr(email_service, "send_email", _boom)

    res = await client.post(
        f"/api/v1/admin/dropshipping/partners/{prof.id}/warnings",
        headers=auth_headers,
        json={
            "severity": "final_warning",
            "reason_code": "pricing_violation",
            "title": "Pricing Policy Final Warning",
            "message": "Selling below minimum allowed price violates Policy v1.0.",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["email_sent"] is False
    assert body["severity"] == "final_warning"

    await db_session.refresh(prof)
    assert prof.warning_count == 1
    assert prof.status == DropshipperStatus.APPROVED.value


@pytest.mark.asyncio
async def test_advisory_high_risk_flag_on_admin_partner_list_and_detail(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Default Policy v1.0: auto_suspend_min_orders=15, auto_suspend_max_rto_percent=45
    # Partner A: 8 delivered + 8 returned => 16 completed, 50% RTO => advisory_high_risk=True
    _, prof_risky, _ = await _make_partner(
        client,
        db_session,
        email="risky-partner@example.com",
        phone="01720000103",
        shop_slug="risky-partner-shop",
        delivered_count=8,
        returned_count=8,
    )
    # Partner B: 10 delivered + 2 returned => 12 completed (<15) => advisory_high_risk=False
    _, prof_safe, _ = await _make_partner(
        client,
        db_session,
        email="safe-partner@example.com",
        phone="01720000104",
        shop_slug="safe-partner-shop",
        delivered_count=10,
        returned_count=2,
    )

    detail_risky = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof_risky.id}", headers=auth_headers
    )
    assert detail_risky.status_code == 200
    assert detail_risky.json()["advisory_high_risk"] is True

    detail_safe = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof_safe.id}", headers=auth_headers
    )
    assert detail_safe.status_code == 200
    assert detail_safe.json()["advisory_high_risk"] is False

    list_res = await client.get(
        "/api/v1/admin/dropshipping/partners?page_size=50", headers=auth_headers
    )
    assert list_res.status_code == 200
    by_id = {item["id"]: item for item in list_res.json()["items"]}
    assert by_id[str(prof_risky.id)]["advisory_high_risk"] is True
    assert by_id[str(prof_safe.id)]["advisory_high_risk"] is False
