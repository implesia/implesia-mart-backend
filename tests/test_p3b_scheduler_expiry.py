"""Phase 3B tests: scheduler locks, expiry reminders, order hold, auto-cancel & nightly summary."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipper_subscription import (
    DropshipperAccountEvent,
    DropshipperSubscription,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
)
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product
from app.models.scheduler import ScheduledJobStatus
from app.models.user import User, UserRole
from app.schemas.order import OrderUpdate
from app.services import (
    dropship_expiry_service,
    dropship_subscription_service,
    order_service,
    scheduler_service,
    telegram_notify,
)
from app.services.redis_client import redis_client

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _load_0128() -> Any:
    path = BACKEND_ROOT / "alembic" / "versions" / "0129_scheduler_expiry_hold.py"
    spec = importlib.util.spec_from_file_location("mig_0129_p3b", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _auth_header(client: AsyncClient, user: User) -> dict[str, str]:
    if user.role == UserRole.SUPERADMIN.value:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "Pass1234!"},
        )
    else:
        resp = await client.post(
            "/api/v1/customer/auth/login",
            json={"identifier": user.email, "password": "Pass1234!"},
        )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _seed_partner_and_admin(
    db: AsyncSession,
    *,
    suffix: str,
    balance: int = 2000,
) -> tuple[User, User, DropshipperProfile]:
    admin = User(
        full_name="Admin 3B",
        email=f"admin-{suffix}@implesia.com",
        phone=f"0171111{suffix[:4]}",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        full_name="Partner 3B",
        email=f"partner-{suffix}@implesia.com",
        phone=f"0181111{suffix[:4]}",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.DROPSHIPPER.value,
        preferred_language="bn",
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"shop-{suffix}",
        shop_name=f"Shop {suffix}",
        shop_phone="01812345678",
        payout_method="bkash",
        payout_account_number="01812345678",
        available_balance=balance,
        approved_at=datetime.now(UTC),
        approved_by=admin.id,
    )
    db.add(profile)
    await db.commit()
    await db.refresh(admin)
    await db.refresh(partner)
    await db.refresh(profile)
    return admin, partner, profile


# ---------------------------------------------------------------------------
# 1. Migration 0129: single head + additive upgrade/downgrade
# ---------------------------------------------------------------------------


def test_alembic_0129_scheduler_upgrade_downgrade(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    rev = script.get_revision("0129")
    assert rev is not None and rev.down_revision == "0128"

    mod = _load_0128()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0129_p3b.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE dropshipper_plans (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipping_settings "
                "(id INTEGER PRIMARY KEY, enabled BOOLEAN DEFAULT 1)"
            )
        )
        conn.execute(sa.text("CREATE TABLE dropshipper_subscriptions (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE orders (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(sa.text("INSERT INTO dropshipping_settings (id, enabled) VALUES (1, 1)"))

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        tables = set(insp.get_table_names())
        assert {
            "scheduled_job_configs",
            "scheduled_job_runs",
            "dropshipper_account_events",
        } <= tables

        ctx_down = MigrationContext.configure(conn)
        with Operations.context(ctx_down):
            mod.downgrade()

        tables_after = set(sa.inspect(conn).get_table_names())
        assert "scheduled_job_configs" not in tables_after
        assert "scheduled_job_runs" not in tables_after


# ---------------------------------------------------------------------------
# 2. Scheduler distributed lock: two workers -> one run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_lock_two_workers_only_one_runs(db_session: AsyncSession) -> None:
    # Acquire lock manually to simulate Worker 1 holding it
    token, skip = await redis_client.acquire_job_lock("plan_expiry_reminders", ttl_seconds=60)
    assert token is not None and skip is None

    try:
        # Worker 2 tries to run the same job -> skipped due to lock
        run_skipped = await scheduler_service.execute_job("plan_expiry_reminders", db=db_session)
        assert run_skipped.status == ScheduledJobStatus.SKIPPED_LOCK.value
    finally:
        await redis_client.release_job_lock("plan_expiry_reminders", token)

    # Now lock is free -> executes cleanly
    run_ok = await scheduler_service.execute_job("plan_expiry_reminders", db=db_session)
    assert run_ok.status == ScheduledJobStatus.SUCCESS.value


# ---------------------------------------------------------------------------
# 3. Test clock: exactly 3 pre-expiry reminders + hold on expiry + release on renewal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_expiry_reminders_order_hold_and_release_on_renewal(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tg_sent: list[tuple[str, str]] = []
    monkeypatch.setattr(telegram_notify, "enabled", lambda: True)

    async def _fake_tg(key: str, text: str, **_kw: Any) -> None:
        tg_sent.append((key, text))

    monkeypatch.setattr(telegram_notify, "send_message", _fake_tg)

    admin, partner, profile = await _seed_partner_and_admin(db_session, suffix="exp1", balance=2000)
    partner_id = partner.id
    plans = await dropship_subscription_service.ensure_default_plans(db_session)
    growth = next(p for p in plans if p.slug == "growth")
    growth_id = str(growth.id)

    # Configure hold_new_orders policy with 3-day grace
    settings_row = await db_session.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1)
        db_session.add(settings_row)
    settings_row.subscription_expiry_policy = "hold_new_orders"
    settings_row.subscription_grace_days = 3
    settings_row.expiry_reminder_days = "7,3,1"
    settings_row.launch_free_mode = False

    # Seed published storefront + product + 1 in-flight order
    product = Product(
        slug="p3b-gadget",
        title="P3B Smart Watch",
        category="gadget",
        status="available",
        price=1500,
        dropship_price=1000,
        allow_dropshipping=True,
        quantity=10,
        published=True,
        content={},
    )
    db_session.add(product)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner_id,
        profile_id=profile.id,
        slug="store-exp1",
        is_published=True,
        published_at=datetime.now(UTC),
        brand_config={"shop_name": "Shop exp1", "phone": "01812345678"},
    )
    db_session.add(store)
    await db_session.flush()

    sp = DropshipperStoreProduct(
        store_id=store.id,
        product_id=product.id,
        selling_price=1800,
        is_active=True,
    )
    db_session.add(sp)

    # Existing in-flight order (already sent to Implesia)
    inflight_order = Order(
        number=f"IM-INF-{uuid.uuid4().hex[:6].upper()}",
        source="cart",
        status=OrderStatus.SHIPPED.value,
        dropshipper_id=partner_id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        customer_name="In-flight Buyer",
        phone="01755555555",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
        delivery_zone="inside",
        subtotal=1800,
        shipping=60,
        total=1860,
        dropship_wholesale_total=1000,
        dropship_profit_amount=800,
    )
    db_session.add(inflight_order)
    await db_session.flush()
    inflight_order_id = inflight_order.id

    # Paid subscription expiring at T0 (auto_renew OFF so it expires)
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    sub = DropshipperSubscription(
        dropshipper_id=partner_id,
        plan_id=growth.id,
        billing_cycle="monthly",
        status="active",
        auto_renew=False,
        current_period_start=t0 - timedelta(days=30),
        current_period_end=t0,
        grace_ends_at=t0 + timedelta(days=3),
    )
    db_session.add(sub)
    await db_session.commit()

    # Step through test clock: 7d, 3d, 1d before expiry — run BOTH scheduler AND lazy path twice
    for days_before in (7, 3, 1):
        clock = t0 - timedelta(days=days_before) + timedelta(hours=1)
        r1 = await dropship_expiry_service.run_plan_expiry_reminders_job(db_session, now=clock)
        assert r1["reminders_sent"] == 1
        # Running scheduler again & lazy resolve at same clock must send 0 duplicates
        r2 = await dropship_expiry_service.run_plan_expiry_reminders_job(db_session, now=clock)
        assert r2["reminders_sent"] == 0
        await dropship_subscription_service.resolve_effective_plan(
            db_session, partner_id, now=clock
        )

    pre_events = (
        await db_session.scalars(
            select(DropshipperAccountEvent).where(
                DropshipperAccountEvent.dropshipper_id == partner_id,
                DropshipperAccountEvent.event_type.like("plan_expiry_reminder_%"),
            )
        )
    ).all()
    assert len(pre_events) == 3

    # Past expiry (+2h): expired today notice
    r_exp = await dropship_expiry_service.run_plan_expiry_reminders_job(
        db_session, now=t0 + timedelta(hours=2)
    )
    assert r_exp["expired_notices"] == 1

    # Grace ends tomorrow (t0 + 2d + 12h -> 12h left in 3d grace)
    r_grace = await dropship_expiry_service.run_plan_expiry_reminders_job(
        db_session, now=t0 + timedelta(days=2, hours=12)
    )
    assert r_grace["grace_notices"] == 1

    # Past grace (t0 + 4d): enters order hold, admin alerted via Telegram + in-app
    r_hold = await dropship_expiry_service.run_plan_expiry_reminders_job(
        db_session, now=t0 + timedelta(days=4)
    )
    assert r_hold["holds_started"] == 1
    assert any(k.startswith("hold:") for k, _ in tg_sent)

    # Public storefront shows orders_on_hold=True & refuses new checkout politely
    r_store = await client.get("/api/v1/public/stores/store-exp1")
    assert r_store.status_code == 200
    assert r_store.json()["orders_on_hold"] is True

    r_new_ord = await client.post(
        "/api/v1/public/stores/store-exp1/orders",
        json={
            "customer_name": "Blocked Buyer",
            "phone": "01799999999",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "Road 2",
            "delivery_zone": "inside",
            "items": [{"product_id": str(product.id), "quantity": 1}],
        },
        headers={"Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
    )
    assert r_new_ord.status_code == 403
    assert "01812345678" in r_new_ord.text

    # Existing in-flight order STILL delivers cleanly while partner is on hold!
    delivered = await order_service.update_order(
        db_session,
        inflight_order_id,
        OrderUpdate(status=OrderStatus.DELIVERED),
        actor=None,
    )
    assert delivered.status == OrderStatus.DELIVERED.value

    # Partner renews via wallet -> hold immediately released!
    partner_fresh = await db_session.get(User, partner_id)
    assert partner_fresh is not None
    partner_hdr = await _auth_header(client, partner_fresh)
    r_renew = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        json={"plan_id": growth_id, "billing_cycle": "monthly", "auto_renew": True},
        headers=partner_hdr,
    )
    assert r_renew.status_code == 200, r_renew.text
    assert r_renew.json()["order_hold_active"] is False

    released_evt = await db_session.scalar(
        select(DropshipperAccountEvent).where(
            DropshipperAccountEvent.dropshipper_id == partner_id,
            DropshipperAccountEvent.event_type == "order_hold_released",
        )
    )
    assert released_evt is not None


# ---------------------------------------------------------------------------
# 4. Awaiting-partner orders: 24h reminder + 48h auto-cancel restores stock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pending_partner_orders_24h_remind_and_48h_autocancel_restores_stock(
    db_session: AsyncSession,
) -> None:
    _admin, partner, _profile = await _seed_partner_and_admin(db_session, suffix="pend1")
    partner_id = partner.id

    product = Product(
        slug="p3b-stock-item",
        title="P3B Earbuds",
        category="gadget",
        status="available",
        price=1000,
        dropship_price=700,
        allow_dropshipping=True,
        quantity=8,
        published=True,
        content={},
    )
    db_session.add(product)
    await db_session.flush()
    product_id = product.id

    created_at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    ord_row = Order(
        number=f"IM-PEND-{uuid.uuid4().hex[:6].upper()}",
        source="cart",
        status=OrderStatus.NEW.value,
        inventory_held=True,
        dropshipper_id=partner_id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="pending_partner",
        customer_name="Waiting Buyer",
        phone="01733333333",
        district="Dhaka",
        area="Uttara",
        address="Sector 7",
        delivery_zone="inside",
        subtotal=2000,
        shipping=60,
        total=2060,
        created_at=created_at,
    )
    db_session.add(ord_row)
    await db_session.flush()
    db_session.add(
        OrderItem(
            order_id=ord_row.id,
            product_id=product_id,
            title="P3B Earbuds",
            slug="p3b-stock-item",
            sku="SKU-EB1",
            unit_price=1000,
            quantity=2,
            line_total=2000,
        )
    )
    await db_session.commit()
    order_id = ord_row.id

    # At +25h: reminder sent once (idempotent on second run)
    r24 = await dropship_expiry_service.run_pending_partner_orders_job(
        db_session, now=created_at + timedelta(hours=25)
    )
    assert r24["reminded_24h"] == 1
    assert r24["auto_cancelled"] == 0

    r24_again = await dropship_expiry_service.run_pending_partner_orders_job(
        db_session, now=created_at + timedelta(hours=26)
    )
    assert r24_again["reminded_24h"] == 0

    # At +49h: auto-cancelled and stock restored (8 + 2 = 10)
    r48 = await dropship_expiry_service.run_pending_partner_orders_job(
        db_session, now=created_at + timedelta(hours=49)
    )
    assert r48["auto_cancelled"] == 1

    refreshed_order = await db_session.get(Order, order_id)
    assert refreshed_order is not None and refreshed_order.status == OrderStatus.CANCELLED.value
    refreshed_product = await db_session.get(Product, product_id)
    assert refreshed_product is not None and refreshed_product.quantity == 10

    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == partner_id)
        )
    ).all()
    assert len(notifs) >= 2


# ---------------------------------------------------------------------------
# 5. Nightly Telegram summary content & Admin Scheduler API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nightly_summary_content_and_admin_scheduler_api(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin, partner, _profile = await _seed_partner_and_admin(db_session, suffix="sum1")

    now_utc = datetime.now(UTC)
    ord_pack = Order(
        number=f"IM-PACK-{uuid.uuid4().hex[:6].upper()}",
        source="cart",
        status=OrderStatus.CONFIRMED.value,
        customer_name="Pack Customer",
        phone="01744444444",
        district="Dhaka",
        area="Banani",
        address="Road 11",
        delivery_zone="inside",
        subtotal=3000,
        shipping=60,
        total=3060,
        created_at=now_utc,
    )
    db_session.add(ord_pack)
    await db_session.flush()
    db_session.add(
        OrderItem(
            order_id=ord_pack.id,
            title="Power Bank 20000mAh",
            slug="power-bank-20000mah",
            sku="PB-20K",
            unit_price=1500,
            quantity=2,
            line_total=3000,
        )
    )
    await db_session.commit()

    text, counts = await dropship_expiry_service.build_nightly_summary_text(db_session, now=now_utc)
    assert "Implesia Mart — Nightly Summary" in text
    assert "Power Bank 20000mAh x 2" in text
    assert counts["today_orders"] >= 1
    assert counts["ready_to_pack_orders"] >= 1

    # Admin Scheduler API
    admin_hdr = await _auth_header(client, admin)
    partner_hdr = await _auth_header(client, partner)

    r_list = await client.get("/api/v1/admin/scheduler/jobs", headers=admin_hdr)
    assert r_list.status_code == 200, r_list.text
    assert {job["job_name"] for job in r_list.json()["jobs"]} == {
        spec["job_name"] for spec in scheduler_service.DEFAULT_JOBS
    }

    r_upd = await client.patch(
        "/api/v1/admin/scheduler/jobs/nightly_telegram_summary",
        json={"enabled": True, "run_hour_dhaka": 21, "run_minute_dhaka": 30},
        headers=admin_hdr,
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["run_minute_dhaka"] == 30

    r_run = await client.post(
        "/api/v1/admin/scheduler/jobs/nightly_telegram_summary/run",
        headers=admin_hdr,
    )
    assert r_run.status_code == 200
    assert r_run.json()["status"] == "success"

    # Non-admin forbidden
    r_forbid = await client.get("/api/v1/admin/scheduler/jobs", headers=partner_hdr)
    assert r_forbid.status_code == 403
