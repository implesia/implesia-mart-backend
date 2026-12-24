"""Phase 7: rejection deep link, email verification alignment, delivered-order alerts."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshippingSettings
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import push_service, user_service
from app.services.realtime_hub import user_channel
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0156_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "0156_customer_notification_action_url.py"
)


def _load_0156() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0156_action_url", MIGRATION_0156_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def test_0156_is_additive_single_head_and_downgrade_safe(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    assert "0156" in ancestors
    rev = script.get_revision("0156")
    assert rev is not None and rev.down_revision == "0155"

    mig = _load_0156()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'action_url.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE customer_notifications ("
                "id VARCHAR(36) PRIMARY KEY, title VARCHAR(160), message VARCHAR(1000))"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO customer_notifications (id, title, message) "
                "VALUES ('n1', 'Keep me', 'Existing row')"
            )
        )
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        cols = {c["name"] for c in sa.inspect(conn).get_columns("customer_notifications")}
        assert "action_url" in cols
        action_url, title = conn.execute(
            sa.text("SELECT action_url, title FROM customer_notifications WHERE id = 'n1'")
        ).one()
        assert action_url is None
        assert title == "Keep me"

        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
        cols_down = {c["name"] for c in sa.inspect(conn).get_columns("customer_notifications")}
        assert "action_url" not in cols_down
        kept = conn.execute(
            sa.text("SELECT title, message FROM customer_notifications WHERE id = 'n1'")
        ).one()
        assert kept == ("Keep me", "Existing row")

        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        cols_again = {c["name"] for c in sa.inspect(conn).get_columns("customer_notifications")}
        assert "action_url" in cols_again


async def _register_customer(
    client: AsyncClient,
    *,
    phone: str,
    email: str,
) -> tuple[dict[str, str], str]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Phase 7 Applicant",
            "phone": phone,
            "email": email,
            "password": TEST_PASSWORD,
        },
    )
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    profile = await client.get("/api/v1/customer/profile", headers=headers)
    assert profile.status_code == 200, profile.text
    return headers, profile.json()["id"]


async def test_reject_partner_sets_action_url_and_exposes_it_on_notification_apis(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    headers, user_id = await _register_customer(
        client, phone="01716000001", email="phase7-reject@example.com"
    )
    ds = await db_session.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        db_session.add(DropshippingSettings(enabled=True))
    else:
        ds.enabled = True
    profile = DropshipperProfile(
        user_id=uuid.UUID(user_id),
        shop_name="Reject Deep Link Shop",
        shop_slug="reject-deep-link-shop",
        shop_phone="01716000001",
        status=DropshipperStatus.PENDING.value,
    )
    db_session.add(profile)
    await db_session.commit()
    await db_session.refresh(profile)

    captured_push: list[dict[str, Any]] = []

    def _capture_push(
        _background: object,
        _user_ids: object,
        _scope: object,
        payload: dict[str, Any],
    ) -> None:
        captured_push.append(payload)

    with (
        patch(
            "app.services.dropshipping_service.realtime_hub.publish", new_callable=AsyncMock
        ) as pub,
        patch("app.services.push_service.is_configured", return_value=True),
        patch("app.services.push_service.schedule_push_to_users", side_effect=_capture_push),
    ):
        rejected = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile.id}/reject",
            headers=auth_headers,
            json={"reason": "NID photo is unreadable"},
        )
        assert rejected.status_code == 200, rejected.text
        created = [c for c in pub.await_args_list if c.args[1] == "notification.created"]
        assert len(created) == 1
        assert created[0].args[0] == user_channel(uuid.UUID(user_id))
        ws_payload = created[0].args[2]
        assert ws_payload["action_url"] == "/dropshipper/apply"
        assert "NID photo is unreadable" in ws_payload["message"]

    notif = await db_session.scalar(
        select(CustomerNotification)
        .where(CustomerNotification.user_id == uuid.UUID(user_id))
        .order_by(CustomerNotification.created_at.desc())
    )
    assert notif is not None
    assert notif.action_url == "/dropshipper/apply"
    assert "NID photo is unreadable" in notif.message

    listed = await client.get("/api/v1/customer/notifications", headers=headers)
    assert listed.status_code == 200, listed.text
    item = next(row for row in listed.json()["items"] if row["id"] == str(notif.id))
    assert item["action_url"] == "/dropshipper/apply"
    assert "NID photo is unreadable" in item["message"]

    detail = await client.get(f"/api/v1/customer/notifications/{notif.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["action_url"] == "/dropshipper/apply"
    assert "NID photo is unreadable" in detail.json()["message"]

    patched = await client.patch(
        f"/api/v1/customer/notifications/{notif.id}",
        headers=headers,
        json={"is_read": True},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["action_url"] == "/dropshipper/apply"
    assert patched.json()["is_read"] is True

    assert captured_push, "rejection should schedule a customer push when VAPID is configured"
    assert captured_push[0]["action_url"] == "/dropshipper/apply"
    assert captured_push[0]["url"] == "/dropshipper/apply"


async def test_email_verified_fields_align_with_user_row(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers, user_id = await _register_customer(
        client, phone="01716000002", email="phase7-verify@example.com"
    )
    user = await db_session.get(User, uuid.UUID(user_id))
    assert user is not None

    async def _assert_unverified() -> None:
        await db_session.refresh(user)
        assert user.email_verified_at is None
        profile = await client.get("/api/v1/customer/profile", headers=headers)
        dashboard = await client.get("/api/v1/customer/dashboard-summary", headers=headers)
        send = await client.post("/api/v1/customer/email/send-verification", headers=headers)
        assert profile.status_code == 200, profile.text
        assert dashboard.status_code == 200, dashboard.text
        assert send.status_code == 200, send.text
        assert profile.json()["email_verified_at"] is None
        assert dashboard.json()["email_verified_at"] is None
        assert send.json()["already_verified"] is False
        assert send.json()["sent"] is True

    await _assert_unverified()

    verified_at = datetime.now(UTC)
    user.email_verified_at = verified_at
    await db_session.commit()
    await db_session.refresh(user)

    profile = await client.get("/api/v1/customer/profile", headers=headers)
    dashboard = await client.get("/api/v1/customer/dashboard-summary", headers=headers)
    send = await client.post("/api/v1/customer/email/send-verification", headers=headers)
    assert profile.status_code == 200, profile.text
    assert dashboard.status_code == 200, dashboard.text
    assert send.status_code == 200, send.text

    db_verified = _as_utc(user.email_verified_at)
    assert db_verified is not None
    assert _parse_dt(profile.json()["email_verified_at"]) == db_verified
    assert _parse_dt(dashboard.json()["email_verified_at"]) == db_verified
    assert send.json()["already_verified"] is True
    assert send.json()["sent"] is False

    user.email_verified_at = None
    await db_session.commit()
    await _assert_unverified()


async def _seed_approved_partner(
    db: AsyncSession,
    *,
    email: str,
    phone: str,
) -> tuple[User, DropshipperProfile]:
    ds = await db.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        db.add(
            DropshippingSettings(
                enabled=True,
                launch_free_mode=False,
                payout_unlock_days=3,
            )
        )
    else:
        ds.enabled = True
    await db.flush()

    user = await user_service.create_user(
        db,
        UserCreate(
            email=email,
            full_name="Delivered Partner",
            password=TEST_PASSWORD,
            role=UserRole.DROPSHIPPER,
        ),
    )
    user.phone = phone
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name=f"Delivered Shop {uuid.uuid4().hex[:6]}",
        shop_slug=f"delivered-shop-{uuid.uuid4().hex[:8]}",
        shop_phone=phone,
        payout_method="bkash",
        payout_account_number=phone,
        status=DropshipperStatus.APPROVED.value,
        available_balance=0,
    )
    db.add(profile)
    await db.commit()
    await db.refresh(user)
    await db.refresh(profile)
    return user, profile


async def test_delivered_dropship_order_notifies_owning_dropshipper(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    partner, _profile = await _seed_approved_partner(
        db_session, email="phase7-delivered@example.com", phone="01716000003"
    )
    other, _other_profile = await _seed_approved_partner(
        db_session, email="phase7-other-ds@example.com", phone="01716000004"
    )
    order = Order(
        number=f"IM-P7{uuid.uuid4().hex[:6].upper()}",
        source="direct",
        channel="dropship",
        origin="online",
        delivery_zone="inside",
        status=OrderStatus.SHIPPED.value,
        dropshipper_id=partner.id,
        dropship_profit_amount=250,
        customer_name="Buyer",
        phone="01816000003",
        district="Dhaka",
        area="Mirpur",
        address="House 7",
        subtotal=1500,
        shipping=60,
        total=1560,
        payment_method="cod",
    )
    db_session.add(order)
    await db_session.commit()
    await db_session.refresh(order)
    partner_id = partner.id
    other_id = other.id
    partner_email = partner.email
    order_id = order.id

    delivered = await client.patch(
        f"/api/v1/admin/orders/{order_id}",
        headers=auth_headers,
        json={"status": "delivered"},
    )
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["status"] == "delivered"

    owner_notes = list(
        (
            await db_session.scalars(
                select(CustomerNotification).where(
                    CustomerNotification.user_id == partner_id,
                    CustomerNotification.type == "dropshipper_delivered",
                )
            )
        ).all()
    )
    other_notes = list(
        (
            await db_session.scalars(
                select(CustomerNotification).where(
                    CustomerNotification.user_id == other_id,
                    CustomerNotification.type == "dropshipper_delivered",
                )
            )
        ).all()
    )
    assert len(owner_notes) == 1
    assert owner_notes[0].order_id == order_id
    assert other_notes == []

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": partner_email, "password": TEST_PASSWORD},
    )
    assert login.status_code == 200, login.text
    partner_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    listed = await client.get("/api/v1/customer/notifications", headers=partner_headers)
    assert listed.status_code == 200, listed.text
    delivered_item = next(
        row for row in listed.json()["items"] if row["type"] == "dropshipper_delivered"
    )
    assert delivered_item["order_id"] == str(order_id)
    assert delivered_item["action_url"] == "/dropshipper/wallet"


def test_push_payload_includes_action_url_when_provided() -> None:
    payload = push_service.build_push_payload(
        title="Rejected",
        body="Please re-apply",
        url="/dropshipper/apply",
        tag="implesia-dropshipper-test",
        scope="customer",
        action_url="/dropshipper/apply",
    )
    assert payload["url"] == "/dropshipper/apply"
    assert payload["action_url"] == "/dropshipper/apply"
