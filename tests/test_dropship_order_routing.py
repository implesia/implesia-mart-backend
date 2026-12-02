"""Tests for dropship order routing, shared guards, single Implesia alert,
admin auto-forward lock, admin orders filters, and migration 0126."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_event import AuditAction, AuditEvent
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshippingSettings,
)
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderActivity, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import push_service, telegram_notify
from app.services.realtime_hub import STAFF_ORDERS_CHANNEL, realtime_hub
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0126_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "0126_dropship_order_routing.py"
)


def _load_0126() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0126_routing", MIGRATION_0126_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _AlertRecorder:
    """Captures Telegram, Web Push, and Realtime events without external I/O."""

    def __init__(self) -> None:
        self.telegram: list[tuple[str, str]] = []
        self.pushes: list[dict[str, Any]] = []
        self.realtime: list[tuple[str, str, dict[str, Any]]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(telegram_notify, "enabled", lambda: True)

        async def _fake_send(order_number: str, text: str, **_kwargs: Any) -> None:
            self.telegram.append((order_number, text))

        monkeypatch.setattr(telegram_notify, "send_message", _fake_send)
        monkeypatch.setattr(push_service, "is_configured", lambda: True)

        def _fake_push(
            _bg: Any,
            user_ids: Any,
            scope: str,
            payload: dict[str, Any],
        ) -> None:
            self.pushes.append(
                {
                    "user_ids": [str(u) for u in user_ids],
                    "scope": scope,
                    "payload": payload,
                }
            )

        monkeypatch.setattr(push_service, "schedule_push_to_users", _fake_push)

        async def _fake_publish(
            channel: str, event: str, data: dict[str, Any]
        ) -> None:
            self.realtime.append((channel, event, data))

        monkeypatch.setattr(realtime_hub, "publish", _fake_publish)

    def clear(self) -> None:
        self.telegram.clear()
        self.pushes.clear()
        self.realtime.clear()

    @property
    def staff_pushes(self) -> list[dict[str, Any]]:
        return [p for p in self.pushes if p["scope"] == "admin"]

    @property
    def partner_pushes(self) -> list[dict[str, Any]]:
        return [p for p in self.pushes if p["scope"] == "customer"]

    @property
    def staff_realtime_orders(self) -> list[dict[str, Any]]:
        return [
            data
            for ch, ev, data in self.realtime
            if ch == STAFF_ORDERS_CHANNEL and ev == "order.new"
        ]


async def _seed_partner_and_store(
    client: AsyncClient,
    db: AsyncSession,
    *,
    auto_forward: bool,
    slug_prefix: str = "route-shop",
    shop_name: str = "Route Mart",
    shop_phone: str = "01799001122",
    product_stock: int = 20,
    available_balance: int = 0,
    tier: str = DropshipperTier.NEW.value,
    preferred_language: str | None = None,
) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:6]
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": f"Partner {suffix}",
            "phone": f"017{uuid.uuid4().int % 10**8:08d}",
            "email": f"partner_{suffix}@example.com",
            "password": TEST_PASSWORD,
        },
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    user = (
        await db.scalars(select(User).where(User.email == f"partner_{suffix}@example.com"))
    ).one()
    user.role = UserRole.DROPSHIPPER.value
    user.preferred_language = preferred_language

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=tier,
        shop_slug=f"{slug_prefix}-{suffix}",
        shop_name=shop_name,
        shop_phone=shop_phone,
        payout_method="bkash",
        payout_account_number=shop_phone,
        auto_forward_orders=auto_forward,
        available_balance=available_balance,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"{slug_prefix}-{suffix}",
        is_published=True,
    )
    db.add(store)

    prod = Product(
        slug=f"gadget-{suffix}",
        title="Smart Watch X",
        price=1500,
        dropship_price=900,
        allow_dropshipping=True,
        published=True,
        status="available",
        content={},
        quantity=product_stock,
        weight_grams=250,
    )
    db.add(prod)
    await db.flush()
    user_id = user.id
    profile_id = profile.id
    store_slug = store.slug
    product_id = prod.id
    db.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=product_id,
            selling_price=1600,
            is_active=True,
        )
    )
    await db.commit()
    return {
        "headers": headers,
        "user_id": user_id,
        "profile_id": profile_id,
        "store_slug": store_slug,
        "product_id": product_id,
    }


# ---------------------------------------------------------------------------
# 1. Migration 0126: additive-only upgrade & downgrade on empty & populated DB
# ---------------------------------------------------------------------------


def test_alembic_0126_single_head_and_upgrade_downgrade(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {rev.revision for rev in script.walk_revisions(head=heads[0], base="base")}
    assert "0126" in ancestors, f"Expected 0126 in revision ancestry of {heads[0]}"
    ancestors = {r.revision for r in script.walk_revisions(base="base", head=heads[0])}
    assert "0126" in ancestors
    assert "0123" in ancestors
    rev = script.get_revision("0126")
    assert rev is not None and rev.down_revision == "0125"

    mod = _load_0126()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0126_routing.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_profiles ("
                "id VARCHAR(36) PRIMARY KEY, auto_forward_orders BOOLEAN DEFAULT 0)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE orders ("
                "id VARCHAR(36) PRIMARY KEY, partner_fulfillment_status VARCHAR(24))"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
        p_cols = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        o_cols = {c["name"] for c in sa.inspect(conn).get_columns("orders")}
        assert {
            "auto_forward_locked",
            "auto_forward_lock_reason",
            "auto_forward_locked_at",
            "auto_forward_locked_by",
        } <= p_cols
        assert {"implesia_alerted_at", "forwarded_source"} <= o_cols

        with Operations.context(ctx):
            mod.downgrade()
        p_down = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        o_down = {c["name"] for c in sa.inspect(conn).get_columns("orders")}
        assert "auto_forward_locked" not in p_down
        assert "implesia_alerted_at" not in o_down

        # Populated DB: existing rows stay intact through upgrade & downgrade
        conn.execute(
            sa.text("INSERT INTO dropshipper_profiles (id, auto_forward_orders) VALUES ('dp1', 1)")
        )
        conn.execute(
            sa.text(
                "INSERT INTO orders (id, partner_fulfillment_status) "
                "VALUES ('ord1', 'pending_partner')"
            )
        )
        with Operations.context(ctx):
            mod.upgrade()
        row_p = conn.execute(
            sa.text(
                "SELECT auto_forward_orders, auto_forward_locked "
                "FROM dropshipper_profiles WHERE id = 'dp1'"
            )
        ).one()
        assert bool(row_p[0]) is True
        assert bool(row_p[1]) is False
        row_o = conn.execute(
            sa.text(
                "SELECT partner_fulfillment_status, implesia_alerted_at "
                "FROM orders WHERE id = 'ord1'"
            )
        ).one()
        assert row_o == ("pending_partner", None)


# ---------------------------------------------------------------------------
# 2. Switch ON -> auto-forwarded, 1 Implesia alert, status NEW, partner info,
#    idempotent retry -> no duplicate alerts
# ---------------------------------------------------------------------------


async def test_auto_forward_on_routes_immediately_with_single_alert_and_retry_idempotency(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert auth_headers
    rec = _AlertRecorder()
    rec.install(monkeypatch)
    seeded = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=True,
        shop_name="Dhaka Gadgets",
        shop_phone="01755009988",
    )
    user_id = seeded["user_id"]
    store_slug = seeded["store_slug"]
    prod_id = seeded["product_id"]

    idem = f"auto-on-{uuid.uuid4().hex[:10]}"
    body = {
        "items": [{"source_type": "implesia", "product_id": str(prod_id), "quantity": 1}],
        "customer_name": "Karim Uddin",
        "phone": "01812345678",
        "district": "Dhaka",
        "area": "Mirpur",
        "address": "Section 10, Mirpur",
    }
    res = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": idem},
        json=body,
    )
    assert res.status_code == 201, res.text
    order_num = res.json()["order_number"]

    order = await db_session.scalar(select(Order).where(Order.number == order_num))
    assert order is not None
    assert order.status == OrderStatus.NEW.value
    assert order.partner_fulfillment_status == "sent_to_implesia"
    assert order.forwarded_source == "auto"
    assert order.sent_to_implesia_at is not None
    assert order.implesia_alerted_at is not None

    # Exactly 1 Telegram alert with required DROPSHIP metadata
    assert len(rec.telegram) == 1
    tg_num, tg_text = rec.telegram[0]
    assert tg_num == order_num
    assert "DROPSHIP" in tg_text
    assert "auto-forwarded" in tg_text
    assert "Dhaka Gadgets" in tg_text
    assert "01755009988" in tg_text
    assert f"Total: ৳{order.total}" in tg_text
    assert f"Wholesale: ৳{order.dropship_wholesale_total}" in tg_text

    # Exactly 1 staff web push + 1 staff realtime order.new
    assert len(rec.staff_pushes) == 1
    assert "DROPSHIP" in rec.staff_pushes[0]["payload"]["title"]
    assert "auto-forwarded" in rec.staff_pushes[0]["payload"]["title"]
    assert len(rec.staff_realtime_orders) == 1
    assert rec.staff_realtime_orders[0]["forwarded_source"] == "auto"

    # Partner received info notification in Bangla (default)
    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == user_id)
        )
    ).all()
    assert len(notifs) == 1
    assert notifs[0].language == "bn"
    assert order_num in notifs[0].title

    # Activity log records forwarded_by = auto and forwarded_at
    acts = (
        await db_session.scalars(
            select(OrderActivity).where(OrderActivity.order_id == order.id)
        )
    ).all()
    assert any(
        a.detail.get("forwarded_by") == "auto" and a.detail.get("forwarded_at")
        for a in acts
    )

    # Idempotent retry -> zero duplicate Telegram/push/realtime/partner notifications
    retry = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": idem},
        json=body,
    )
    assert retry.status_code == 201
    assert retry.json()["order_number"] == order_num
    assert len(rec.telegram) == 1
    assert len(rec.staff_pushes) == 1
    assert len(rec.staff_realtime_orders) == 1
    notifs_after = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == user_id)
        )
    ).all()
    assert len(notifs_after) == 1


# ---------------------------------------------------------------------------
# 3. Switch OFF -> 0 Implesia alerts, excluded from badges/packing, partner
#    alerted; Confirm & Send -> exactly 1 Implesia alert; double-click -> 0 dup
# ---------------------------------------------------------------------------


async def test_auto_forward_off_stays_silent_until_partner_confirms_then_alerts_once(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _AlertRecorder()
    rec.install(monkeypatch)
    seeded = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=False,
        shop_name="Manual Shop",
        shop_phone="01711223344",
    )
    partner_headers = seeded["headers"]
    user_id = seeded["user_id"]
    store_slug = seeded["store_slug"]
    prod_id = seeded["product_id"]

    since_iso = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    res = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": f"auto-off-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [{"source_type": "implesia", "product_id": str(prod_id), "quantity": 1}],
            "customer_name": "Nusrat Jahan",
            "phone": "01911223344",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "Road 27, Dhanmondi",
        },
    )
    assert res.status_code == 201, res.text
    order_num = res.json()["order_number"]

    order = await db_session.scalar(select(Order).where(Order.number == order_num))
    assert order is not None
    order_id = order.id
    assert order.partner_fulfillment_status == "pending_partner"
    assert order.implesia_alerted_at is None

    # ZERO Implesia Telegram, push, or realtime events
    assert rec.telegram == []
    assert rec.staff_pushes == []
    assert rec.staff_realtime_orders == []

    # Excluded from Implesia new-order badge feed, ready-to-pack, and packing print-data
    feed = await client.get(
        "/api/v1/admin/orders/new",
        headers=auth_headers,
        params={"since": since_iso},
    )
    assert feed.status_code == 200
    assert order_num not in {item["number"] for item in feed.json()["items"]}

    rtp = await client.get("/api/v1/admin/orders/ready-to-pack", headers=auth_headers)
    assert rtp.status_code == 200
    assert order_num not in {item["number"] for item in rtp.json()["items"]}

    printed = await client.post(
        "/api/v1/admin/orders/print-data",
        headers=auth_headers,
        json={"ids": [str(order_id)]},
    )
    assert printed.status_code == 200
    assert printed.json()["orders"] == []
    assert str(order_id) in printed.json()["missing"]

    # Partner received actionable notification + push with Confirm & Send deep link
    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == user_id)
        )
    ).all()
    assert len(notifs) == 1
    assert notifs[0].type == "dropshipper_order_action"
    assert len(rec.partner_pushes) == 1
    assert f"/dropshipper/orders?order={order_num}&action=confirm" == (
        rec.partner_pushes[0]["payload"]["url"]
    )

    # Partner clicks Confirm & Send -> exactly ONE Implesia alert labelled partner-confirmed
    send1 = await client.post(
        f"/api/v1/dropshipper/orders/{order_num}/send-to-implesia",
        headers=partner_headers,
    )
    assert send1.status_code == 200, send1.text
    assert send1.json()["partner_fulfillment_status"] == "sent_to_implesia"

    assert len(rec.telegram) == 1
    assert "DROPSHIP" in rec.telegram[0][1]
    assert "partner-confirmed" in rec.telegram[0][1]
    assert "Manual Shop" in rec.telegram[0][1]
    assert "01711223344" in rec.telegram[0][1]
    assert len(rec.staff_pushes) == 1
    assert len(rec.staff_realtime_orders) == 1

    # Activity log records forwarded_by = partner
    acts = (
        await db_session.scalars(
            select(OrderActivity).where(OrderActivity.order_id == order_id)
        )
    ).all()
    assert any(
        a.detail.get("forwarded_by") == "partner" and a.detail.get("forwarded_at")
        for a in acts
    )

    # Now visible in Implesia new-order badge feed and ready-to-pack
    feed2 = await client.get(
        "/api/v1/admin/orders/new",
        headers=auth_headers,
        params={"since": since_iso},
    )
    assert order_num in {item["number"] for item in feed2.json()["items"]}

    # Double-click Confirm & Send -> zero duplicate alerts
    send2 = await client.post(
        f"/api/v1/dropshipper/orders/{order_num}/send-to-implesia",
        headers=partner_headers,
    )
    assert send2.status_code == 200
    assert len(rec.telegram) == 1
    assert len(rec.staff_pushes) == 1
    assert len(rec.staff_realtime_orders) == 1


# ---------------------------------------------------------------------------
# 4. Guard failure on Switch ON -> stays pending_partner, 0 Implesia alerts,
#    partner gets reason (wallet limit, active-order limit, stock)
# ---------------------------------------------------------------------------


async def test_guard_failures_on_auto_forward_hold_order_and_alert_partner(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _AlertRecorder()
    rec.install(monkeypatch)

    # (a) Negative wallet limit failure
    sw = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=True,
        slug_prefix="wallet-guard",
        available_balance=-500,  # below default -200 limit
        preferred_language="en",
    )
    res_w = await client.post(
        f"/api/v1/public/stores/{sw['store_slug']}/orders",
        headers={"Idempotency-Key": f"guard-w-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [
                {"source_type": "implesia", "product_id": str(sw["product_id"]), "quantity": 1}
            ],
            "customer_name": "Wallet Guard Buyer",
            "phone": "01710002000",
            "district": "Dhaka",
            "area": "Uttara",
            "address": "Sector 4",
        },
    )
    assert res_w.status_code == 201, res_w.text
    num_w = res_w.json()["order_number"]
    ord_w = await db_session.scalar(select(Order).where(Order.number == num_w))
    assert ord_w is not None
    assert ord_w.partner_fulfillment_status == "pending_partner"
    assert rec.telegram == []
    assert rec.staff_pushes == []
    assert rec.staff_realtime_orders == []

    notif_w = await db_session.scalar(
        select(CustomerNotification).where(CustomerNotification.user_id == sw["user_id"])
    )
    assert notif_w is not None
    assert "wallet top-up" in notif_w.message.lower()

    # Manual send also fails with the same shared guard code
    manual_w = await client.post(
        f"/api/v1/dropshipper/orders/{num_w}/send-to-implesia",
        headers=sw["headers"],
    )
    assert manual_w.status_code == 422
    assert manual_w.json()["error"]["code"] == "wallet_limit_exceeded"

    # (b) New-seller active-order limit failure
    ds_settings = await db_session.get(DropshippingSettings, 1)
    if ds_settings is None:
        ds_settings = DropshippingSettings(id=1, new_seller_max_active_orders=1)
        db_session.add(ds_settings)
    else:
        ds_settings.new_seller_max_active_orders = 1
    await db_session.commit()

    sc = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=True,
        slug_prefix="cap-guard",
        tier=DropshipperTier.NEW.value,
    )
    # 1st order succeeds and forwards
    r1 = await client.post(
        f"/api/v1/public/stores/{sc['store_slug']}/orders",
        headers={"Idempotency-Key": f"cap1-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [
                {"source_type": "implesia", "product_id": str(sc["product_id"]), "quantity": 1}
            ],
            "customer_name": "First Buyer",
            "phone": "01710003001",
            "district": "Dhaka",
            "area": "Banani",
            "address": "Road 11",
        },
    )
    assert r1.status_code == 201
    assert len(rec.telegram) == 1
    rec.clear()

    # 2nd order hits active-order cap -> held as pending_partner, 0 Implesia alerts
    r2 = await client.post(
        f"/api/v1/public/stores/{sc['store_slug']}/orders",
        headers={"Idempotency-Key": f"cap2-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [
                {"source_type": "implesia", "product_id": str(sc["product_id"]), "quantity": 1}
            ],
            "customer_name": "Second Buyer",
            "phone": "01710003002",
            "district": "Dhaka",
            "area": "Banani",
            "address": "Road 12",
        },
    )
    assert r2.status_code == 201
    ord2 = await db_session.scalar(select(Order).where(Order.number == r2.json()["order_number"]))
    assert ord2 is not None and ord2.partner_fulfillment_status == "pending_partner"
    assert rec.telegram == []
    cap_notifs = (
        await db_session.scalars(
            select(CustomerNotification)
            .where(CustomerNotification.user_id == sc["user_id"])
            .order_by(CustomerNotification.created_at.desc())
        )
    ).all()
    assert "সীমা" in cap_notifs[0].message or "limit" in cap_notifs[0].message.lower()

    # (c) Stock shortage on auto-forward -> stays pending_partner with inventory_held=False
    ss = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=True,
        slug_prefix="stock-guard",
        product_stock=1,
        tier=DropshipperTier.TRUSTED.value,
    )
    r_stk = await client.post(
        f"/api/v1/public/stores/{ss['store_slug']}/orders",
        headers={"Idempotency-Key": f"stk-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [
                {"source_type": "implesia", "product_id": str(ss["product_id"]), "quantity": 3}
            ],
            "customer_name": "Stock Buyer",
            "phone": "01710004001",
            "district": "Dhaka",
            "area": "Gulshan",
            "address": "Road 90",
        },
    )
    assert r_stk.status_code == 201, r_stk.text
    stk_num = r_stk.json()["order_number"]
    ord_stk = await db_session.scalar(select(Order).where(Order.number == stk_num))
    assert ord_stk is not None
    assert ord_stk.partner_fulfillment_status == "pending_partner"
    assert ord_stk.inventory_held is False
    assert rec.telegram == []

    # Manual send blocked until restocked
    send_blocked = await client.post(
        f"/api/v1/dropshipper/orders/{stk_num}/send-to-implesia",
        headers=ss["headers"],
    )
    assert send_blocked.status_code == 422
    assert send_blocked.json()["error"]["code"] == "insufficient_stock"


# ---------------------------------------------------------------------------
# 5. Admin auto-forward lock OFF (reason required, audited, blocks partner)
# ---------------------------------------------------------------------------


async def test_admin_auto_forward_lock_requires_reason_audits_and_blocks_partner(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _AlertRecorder()
    rec.install(monkeypatch)
    sl = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=True,
        slug_prefix="lock-shop",
    )
    partner_headers = sl["headers"]
    profile_id = sl["profile_id"]
    store_slug = sl["store_slug"]
    prod_id = sl["product_id"]

    # Locking without reason -> 422
    bad_lock = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/auto-forward-lock",
        headers=auth_headers,
        json={"locked": True, "reason": " "},
    )
    assert bad_lock.status_code == 422

    # Lock with reason -> 200, auto_forward_orders forced False, audited
    locked = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/auto-forward-lock",
        headers=auth_headers,
        json={"locked": True, "reason": "High RTO rate — manual confirmation required"},
    )
    assert locked.status_code == 200, locked.text
    assert locked.json()["auto_forward_locked"] is True
    assert locked.json()["auto_forward_orders"] is False
    assert "High RTO" in locked.json()["auto_forward_lock_reason"]

    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == AuditAction.DROPSHIPPER_AUTO_FORWARD_LOCKED.value,
            AuditEvent.target_id == str(profile_id),
        )
    )
    assert audit is not None

    # Partner cannot re-enable auto_forward_orders while locked
    try_enable = await client.patch(
        "/api/v1/dropshipper/profile",
        headers=partner_headers,
        json={"auto_forward_orders": True},
    )
    assert try_enable.status_code == 403
    assert try_enable.json()["error"]["code"] == "auto_forward_locked"

    # Storefront order while locked stays pending_partner with 0 Implesia alerts
    r_ord = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": f"locked-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [{"source_type": "implesia", "product_id": str(prod_id), "quantity": 1}],
            "customer_name": "Locked Buyer",
            "phone": "01710005001",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "Mirpur 2",
        },
    )
    assert r_ord.status_code == 201
    assert rec.telegram == []

    # Unlock -> audited & partner can toggle ON again
    unlocked = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/auto-forward-lock",
        headers=auth_headers,
        json={"locked": False, "reason": "RTO improved"},
    )
    assert unlocked.status_code == 200
    assert unlocked.json()["auto_forward_locked"] is False

    re_enable = await client.patch(
        "/api/v1/dropshipper/profile",
        headers=partner_headers,
        json={"auto_forward_orders": True},
    )
    assert re_enable.status_code == 200
    assert re_enable.json()["auto_forward_orders"] is True


# ---------------------------------------------------------------------------
# 6. Offline portal order, Admin Orders List filters, Admin forward, Retail
# ---------------------------------------------------------------------------


async def test_offline_order_admin_filters_admin_forward_and_retail_unchanged(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _AlertRecorder()
    rec.install(monkeypatch)
    sf = await _seed_partner_and_store(
        client,
        db_session,
        auto_forward=False,
        slug_prefix="filter-shop",
        shop_name="Alpha Electronics",
        tier=DropshipperTier.TRUSTED.value,
    )
    partner_headers = sf["headers"]
    store_slug = sf["store_slug"]
    prod_id = sf["product_id"]

    # 1. Portal offline order -> goes to Implesia immediately, labelled DROPSHIP
    off = await client.post(
        "/api/v1/dropshipper/orders/offline",
        headers={**partner_headers, "Idempotency-Key": f"off-imp-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [
                {
                    "source_type": "implesia",
                    "product_id": str(prod_id),
                    "quantity": 1,
                    "selling_price": 1550,
                }
            ],
            "customer_name": "Offline Buyer",
            "phone": "01710006001",
            "district": "Dhaka",
            "area": "Motijheel",
            "address": "Motijheel C/A",
            "send_to_implesia_now": True,
        },
    )
    assert off.status_code == 201, off.text
    assert off.json()["partner_fulfillment_status"] == "sent_to_implesia"
    assert len(rec.telegram) == 1
    assert "DROPSHIP" in rec.telegram[0][1]
    assert "Alpha Electronics" in rec.telegram[0][1]
    rec.clear()

    # 2. Storefront pending order (switch OFF) -> Admin can filter & forward
    st = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": f"st-filt-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [{"source_type": "implesia", "product_id": str(prod_id), "quantity": 1}],
            "customer_name": "Pending Buyer",
            "phone": "01710006002",
            "district": "Dhaka",
            "area": "Farmgate",
            "address": "Farmgate",
        },
    )
    assert st.status_code == 201
    pending_num = st.json()["order_number"]
    assert rec.telegram == []

    # 3. Retail order -> standard Telegram alert (no DROPSHIP label)
    ret_prod = Product(
        slug=f"retail-item-{uuid.uuid4().hex[:6]}",
        title="Retail Kettle",
        price=1200,
        published=True,
        status="available",
        content={},
        quantity=10,
    )
    db_session.add(ret_prod)
    await db_session.flush()
    ret_prod_id = ret_prod.id
    await db_session.commit()

    ret = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": f"ret-{uuid.uuid4().hex[:10]}"},
        json={
            "items": [{"product_id": str(ret_prod_id), "quantity": 1}],
            "customer_name": "Retail Customer",
            "phone": "01710006003",
            "district": "Dhaka",
            "area": "Uttara",
            "address": "Sector 1",
            "delivery_zone": "inside",
            "source": "direct",
        },
    )
    assert ret.status_code == 201, ret.text
    ret_num = ret.json()["number"]
    assert len(rec.telegram) == 1
    assert f"New order {ret_num}" in rec.telegram[0][1]
    assert "DROPSHIP" not in rec.telegram[0][1]
    rec.clear()

    # 4. Admin orders list filters: channel=retail, channel=dropship, shop, partner_status
    only_retail = await client.get(
        "/api/v1/admin/orders", headers=auth_headers, params={"channel": "retail"}
    )
    assert only_retail.status_code == 200
    retail_nums = {o["number"] for o in only_retail.json()["items"]}
    assert ret_num in retail_nums
    assert pending_num not in retail_nums

    only_ds = await client.get(
        "/api/v1/admin/orders",
        headers=auth_headers,
        params={"channel": "dropship", "shop": "Alpha"},
    )
    assert only_ds.status_code == 200
    ds_nums = {o["number"] for o in only_ds.json()["items"]}
    assert pending_num in ds_nums
    assert ret_num not in ds_nums

    only_pending = await client.get(
        "/api/v1/admin/orders",
        headers=auth_headers,
        params={"partner_status": "pending_partner"},
    )
    assert only_pending.status_code == 200
    assert {o["number"] for o in only_pending.json()["items"]} == {pending_num}

    # 5. Admin forward override -> audited + forwarded_by=admin + 1 admin-forwarded alert
    pending_ord = await db_session.scalar(select(Order).where(Order.number == pending_num))
    assert pending_ord is not None
    pending_ord_id = pending_ord.id
    fwd = await client.post(
        f"/api/v1/admin/orders/{pending_ord_id}/forward-to-implesia",
        headers=auth_headers,
    )
    assert fwd.status_code == 200, fwd.text
    assert fwd.json()["partner_fulfillment_status"] == "sent_to_implesia"
    assert fwd.json()["forwarded_source"] == "admin"
    assert len(rec.telegram) == 1
    assert "admin-forwarded" in rec.telegram[0][1]

    fwd_audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == AuditAction.ORDER_FORWARDED_TO_IMPLESIA.value,
            AuditEvent.target_id == str(pending_ord_id),
        )
    )
    assert fwd_audit is not None
