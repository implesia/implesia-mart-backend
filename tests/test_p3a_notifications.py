"""Tests for Phase 3A: dropshipping admin alerts, sidebar badges, partner notifications & prefs."""

import importlib.util
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipper_subscription import DropshipperPlan
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
)
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderOrigin, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import (
    dropship_notification_service,
    dropship_subscription_service,
    dropship_wallet_service,
    push_service,
    telegram_notify,
)
from app.services.realtime_hub import STAFF_DROPSHIPPING_CHANNEL, realtime_hub


def _load_migration_0127() -> Any:
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0128_dropship_notification_prefs.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0128_p3a", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _DispatchRecorder:
    def __init__(self) -> None:
        self.telegram: list[dict[str, Any]] = []
        self.pushes: list[dict[str, Any]] = []
        self.realtime: list[tuple[str, str, dict[str, Any]]] = []
        self.emails: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(telegram_notify, "dropship_enabled", lambda: True)

        async def _fake_tg(
            order_number: str, text: str, *, chat_ids: list[str] | None = None
        ) -> None:
            self.telegram.append({"key": order_number, "text": text, "chat_ids": chat_ids})

        monkeypatch.setattr(telegram_notify, "send_message", _fake_tg)

        def _fake_schedule_tg(
            _bg: Any,
            *,
            event_key: str,
            title: str,
            lines: list[str],
            admin_path: str | None = None,
        ) -> None:
            self.telegram.append(
                {
                    "key": event_key,
                    "title": title,
                    "lines": lines,
                    "admin_path": admin_path,
                    "chat_ids": telegram_notify.dropship_chat_ids(),
                }
            )

        monkeypatch.setattr(telegram_notify, "schedule_dropship_admin_alert", _fake_schedule_tg)
        monkeypatch.setattr(push_service, "is_configured", lambda: True)

        def _fake_push(_bg: Any, user_ids: Any, scope: str, payload: dict[str, Any]) -> None:
            self.pushes.append(
                {"user_ids": [str(u) for u in user_ids], "scope": scope, "payload": payload}
            )

        monkeypatch.setattr(push_service, "schedule_push_to_users", _fake_push)

        async def _fake_publish(channel: str, event: str, data: dict[str, Any]) -> None:
            self.realtime.append((channel, event, data))

        monkeypatch.setattr(realtime_hub, "publish", _fake_publish)

        def _fake_email(
            _bg: Any,
            *,
            to_email: str | None,
            subject: str,
            text: str,
            language: str,
        ) -> None:
            self.emails.append(
                {"to": to_email, "subject": subject, "text": text, "language": language}
            )

        monkeypatch.setattr(
            dropship_notification_service, "_schedule_partner_money_email", _fake_email
        )
        monkeypatch.setattr(settings, "smtp_host", "smtp.gmail.com")

    def clear(self) -> None:
        self.telegram.clear()
        self.pushes.clear()
        self.realtime.clear()
        self.emails.clear()

    @property
    def admin_realtime_alerts(self) -> list[dict[str, Any]]:
        return [
            data
            for ch, ev, data in self.realtime
            if ch == STAFF_DROPSHIPPING_CHANNEL and ev == "dropshipping.alert"
        ]

    @property
    def admin_pushes(self) -> list[dict[str, Any]]:
        return [p for p in self.pushes if p["scope"] == "admin"]

    @property
    def partner_pushes(self) -> list[dict[str, Any]]:
        return [p for p in self.pushes if p["scope"] == "customer"]


# ---------------------------------------------------------------------------
# 1. Migration 0128 upgrade + downgrade
# ---------------------------------------------------------------------------


def test_migration_0128_upgrade_and_downgrade() -> None:
    mod = _load_migration_0127()
    assert mod.revision == "0128"
    assert mod.down_revision == "0127"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_profiles ("
                "id VARCHAR(36) PRIMARY KEY, "
                "shop_name VARCHAR(160) NOT NULL)"
            )
        )
        conn.execute(
            sa.text("INSERT INTO dropshipper_profiles (id, shop_name) VALUES ('p1', 'Keep Shop')")
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        cols = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert {
            "notification_preferences",
            "payout_account_change_pending",
            "rto_alert_last_sent_at",
        }.issubset(cols)
        row = conn.execute(
            sa.text(
                "SELECT shop_name, payout_account_change_pending, notification_preferences "
                "FROM dropshipper_profiles WHERE id = 'p1'"
            )
        ).one()
        assert row[0] == "Keep Shop"
        assert bool(row[1]) is False
        assert row[2] is None

        with Operations.context(ctx):
            mod.downgrade()
        cols2 = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert "notification_preferences" not in cols2
        assert "payout_account_change_pending" not in cols2
        assert "rto_alert_last_sent_at" not in cols2


# ---------------------------------------------------------------------------
# 2. Telegram dropship chat fallback & admin alerts + sidebar badges
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_alerts_chat_fallback_and_sidebar_badges(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _DispatchRecorder()
    rec.install(monkeypatch)

    # Verify TELEGRAM_DROPSHIP_CHAT_IDS falls back to TELEGRAM_CHAT_IDS
    monkeypatch.setattr(settings, "telegram_chat_ids", ["-100111"])
    monkeypatch.setattr(settings, "telegram_dropship_chat_ids", [])
    assert telegram_notify.dropship_chat_ids() == ["-100111"]
    monkeypatch.setattr(settings, "telegram_dropship_chat_ids", ["-100999"])
    assert telegram_notify.dropship_chat_ids() == ["-100999"]

    # Ensure dropshipping enabled
    ds = await db_session.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        ds = DropshippingSettings(enabled=True, min_withdrawal_amount=100)
        db_session.add(ds)
    else:
        ds.enabled = True
        ds.min_withdrawal_amount = 100
    await db_session.commit()

    # Register & apply -> fires admin application_submitted + partner application received
    phone = f"017{uuid.uuid4().int % 100_000_000:08d}"
    email = f"p3a-{uuid.uuid4().hex[:8]}@example.com"
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "P3A Partner", "phone": phone, "email": email, "password": "Password1!"},
    )
    assert reg.status_code == 201
    partner_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, partner_headers)

    apply_res = await client.post(
        "/api/v1/dropshipper/apply",
        headers=partner_headers,
        json={
            "shop_name": f"Notify Shop {uuid.uuid4().hex[:5]}",
            "shop_phone": phone,
            "nid_number": "1234567890",
            **nid_tokens,
            "payout_method": "bkash",
            "payout_account_number": phone,
            "policy_accepted": True,
        },
    )
    assert apply_res.status_code == 201, apply_res.text
    profile_id = apply_res.json()["id"]
    assert len(rec.telegram) == 1
    assert rec.telegram[0]["chat_ids"] == ["-100999"]
    assert len(rec.admin_realtime_alerts) == 1
    assert rec.admin_realtime_alerts[0]["event_type"] == "application_submitted"
    assert len(rec.admin_pushes) == 1
    assert len(rec.partner_pushes) == 1

    # Badges reflect pending_applications >= 1
    b1 = await client.get("/api/v1/admin/dropshipping/badges", headers=auth_headers)
    assert b1.status_code == 200
    assert b1.json()["pending_applications"] >= 1

    # Approve partner, add balance, test payout/topup/plan/account-change alerts
    rec.clear()
    app_ok = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
        headers=auth_headers,
    )
    assert app_ok.status_code == 200
    profile = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.id == uuid.UUID(profile_id))
    )
    assert profile is not None
    profile.available_balance = 5000
    await db_session.commit()

    # Payout request -> admin payout_requested + partner money alert + email
    rec.clear()
    p_req = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=partner_headers,
        json={"amount": 500},
    )
    assert p_req.status_code == 201, p_req.text
    assert any(a["event_type"] == "payout_requested" for a in rec.admin_realtime_alerts)
    assert len(rec.emails) == 1
    assert rec.emails[0]["to"] == email

    # Top-up request -> admin topup_requested
    rec.clear()
    t_req = await client.post(
        "/api/v1/dropshipper/topups",
        headers=partner_headers,
        json={
            "amount": 1000,
            "payment_method": "bkash",
            "sender_number": phone,
            "transaction_id": f"TRX{uuid.uuid4().hex[:8].upper()}",
        },
    )
    assert t_req.status_code == 201, t_req.text
    assert any(a["event_type"] == "topup_requested" for a in rec.admin_realtime_alerts)

    # Plan payment submitted -> admin plan_payment_submitted
    rec.clear()
    await dropship_subscription_service.ensure_default_plans(db_session)
    pro_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.monthly_price > 0).limit(1)
    )
    assert pro_plan is not None
    pl_req = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers=partner_headers,
        json={
            "plan_id": str(pro_plan.id),
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": phone,
            "transaction_id": f"PLN{uuid.uuid4().hex[:8].upper()}",
        },
    )
    assert pl_req.status_code == 201, pl_req.text
    assert any(a["event_type"] == "plan_payment_submitted" for a in rec.admin_realtime_alerts)

    # Payout account change -> admin payout_account_changed + partner security alert
    rec.clear()
    chg = await client.patch(
        "/api/v1/dropshipper/profile",
        headers=partner_headers,
        json={"payout_account_number": "01899887766"},
    )
    assert chg.status_code == 200
    assert any(a["event_type"] == "payout_account_changed" for a in rec.admin_realtime_alerts)
    assert len(rec.partner_pushes) == 1

    # Badges reflect pending_payouts, pending_topups, pending_plan_payments, pending_account_changes
    b2 = await client.get("/api/v1/admin/dropshipping/badges", headers=auth_headers)
    assert b2.status_code == 200
    counts = b2.json()
    assert counts["pending_payouts"] >= 1
    assert counts["pending_topups"] >= 1
    assert counts["pending_plan_payments"] >= 1
    assert counts["pending_account_changes"] >= 1
    assert counts["total"] >= 4


# ---------------------------------------------------------------------------
# 3. Partner preferences (locked money/security, toggleable orders & incomplete)
#    + plan-gated incomplete checkout + wallet below limit + partner RTO threshold
#    + retail unchanged
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preferences_order_status_incomplete_rto_and_retail_isolation(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _DispatchRecorder()
    rec.install(monkeypatch)

    ds = await db_session.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        ds = DropshippingSettings(enabled=True, negative_wallet_limit=-500, rto_fixed_fee=120)
        db_session.add(ds)
    else:
        ds.enabled = True
        ds.negative_wallet_limit = -500
        ds.rto_fixed_fee = 120
    await db_session.commit()

    # Seed approved partner + store + product
    phone = f"018{uuid.uuid4().int % 100_000_000:08d}"
    email = f"prefs-{uuid.uuid4().hex[:8]}@example.com"
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Prefs Partner",
            "phone": phone,
            "email": email,
            "password": "Password1!",
        },
    )
    assert reg.status_code == 201
    partner_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    user.role = UserRole.DROPSHIPPER.value
    user_id = user.id

    profile = DropshipperProfile(
        user_id=user_id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"prefs-shop-{uuid.uuid4().hex[:6]}",
        shop_name="Prefs Shop",
        shop_phone=phone,
        payout_account_number=phone,
        available_balance=-450,
        delivered_count=1,
        returned_count=4,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=profile.shop_slug,
        is_published=True,
    )
    db_session.add(store)
    prod = Product(
        slug=f"p3a-prod-{uuid.uuid4().hex[:6]}",
        title="P3A Gadget",
        price=1500,
        published=True,
        status="available",
        content={},
        quantity=10,
        dropship_price=1000,
    )
    db_session.add(prod)
    await db_session.flush()
    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=prod.id,
            selling_price=1500,
            is_active=True,
        )
    )
    await db_session.commit()
    store_slug = store.slug

    # 1. Notification preferences: cannot turn off money_payouts or account_security
    g1 = await client.get("/api/v1/dropshipper/notification-preferences", headers=partner_headers)
    assert g1.status_code == 200
    p1 = await client.patch(
        "/api/v1/dropshipper/notification-preferences",
        headers=partner_headers,
        json={
            "items": [
                {"category": "order_updates", "in_app": False, "push": False},
                {"category": "money_payouts", "in_app": False, "push": False},
                {"category": "account_security", "in_app": False, "push": False},
            ]
        },
    )
    assert p1.status_code == 200
    by_cat = {item["category"]: item for item in p1.json()["items"]}
    assert by_cat["order_updates"]["in_app"] is False
    assert by_cat["order_updates"]["push"] is False
    assert by_cat["money_payouts"]["in_app"] is True and by_cat["money_payouts"]["locked"] is True
    assert (
        by_cat["account_security"]["in_app"] is True
        and by_cat["account_security"]["locked"] is True
    )

    # 2. Order status update respects order_updates=OFF -> 0 notifications
    order = Order(
        number=f"DS-{uuid.uuid4().hex[:8].upper()}",
        source="direct",
        status=OrderStatus.NEW.value,
        origin=OrderOrigin.ONLINE.value,
        channel="dropship",
        dropshipper_id=user_id,
        partner_fulfillment_status="sent_to_implesia",
        customer_name="Buyer One",
        phone="01711112222",
        district="Dhaka",
        area="Mirpur",
        address="Road 1",
        delivery_zone="inside",
        subtotal=1500,
        shipping=60,
        total=1560,
        dropship_wholesale_total=1000,
        dropship_profit_amount=500,
        payment_method="cod",
    )
    db_session.add(order)
    await db_session.commit()
    order_id = order.id

    rec.clear()
    upd1 = await client.patch(
        f"/api/v1/admin/orders/{order_id}",
        headers=auth_headers,
        json={"status": "confirmed"},
    )
    assert upd1.status_code == 200
    assert rec.partner_pushes == []

    # Re-enable order_updates -> packed notifies partner once
    await client.patch(
        "/api/v1/dropshipper/notification-preferences",
        headers=partner_headers,
        json={"items": [{"category": "order_updates", "in_app": True, "push": True}]},
    )
    rec.clear()
    upd2 = await client.patch(
        f"/api/v1/admin/orders/{order_id}",
        headers=auth_headers,
        json={"status": "packed"},
    )
    assert upd2.status_code == 200
    assert len(rec.partner_pushes) == 1

    # 3. Incomplete checkout on Starter plan (disallowed) -> 0 partner alerts
    rec.clear()
    await dropship_subscription_service.ensure_default_plans(db_session)
    inc1 = await client.post(
        f"/api/v1/public/stores/{store_slug}/incomplete-checkout",
        json={"phone": "01712345670", "customer_name": "Starter Lead", "estimated_total": 1500},
    )
    assert inc1.status_code == 202
    assert rec.partner_pushes == []

    # 4. RTO triggers wallet-below-limit (money alert + email) AND admin high-RTO alert (once)
    rec.clear()
    o_ref = await db_session.get(Order, order_id)
    assert o_ref is not None
    await dropship_wallet_service.on_dropship_order_returned(db_session, o_ref)
    await db_session.commit()
    assert any(a["event_type"] == "partner_rto_high" for a in rec.admin_realtime_alerts)
    assert len(rec.emails) >= 2  # RTO deduction + wallet-below-limit email

    # 5. Retail order status change does NOT emit dropshipping admin alerts or partner notifications
    rec.clear()
    retail_order = Order(
        number=f"RT-{uuid.uuid4().hex[:8].upper()}",
        source="direct",
        status=OrderStatus.NEW.value,
        origin=OrderOrigin.ONLINE.value,
        channel="retail",
        dropshipper_id=None,
        customer_name="Retail Buyer",
        phone="01911112222",
        district="Dhaka",
        area="Banani",
        address="Road 2",
        delivery_zone="inside",
        subtotal=1200,
        shipping=60,
        total=1260,
        payment_method="cod",
    )
    db_session.add(retail_order)
    await db_session.commit()
    retail_id = retail_order.id
    r_upd = await client.patch(
        f"/api/v1/admin/orders/{retail_id}",
        headers=auth_headers,
        json={"status": "confirmed"},
    )
    assert r_upd.status_code == 200
    assert rec.admin_realtime_alerts == []
    partner_notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.order_id == retail_id)
        )
    ).all()
    assert partner_notifs == []
