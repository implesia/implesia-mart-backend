"""Phase 1 (F1) tests: unified fake-order risk check, thresholds, privacy & advance gate."""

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
from app.models.audit_event import AuditEvent
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshippingSettings
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.schemas.customer_report import CourierCheck, CourierTotals
from app.services import order_risk_service
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0139_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "0144_order_risk_assessment_settings.py"
)


def _load_0139() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0139_f1", MIGRATION_0139_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0139_upgrade_and_downgrade(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    rev = script.get_revision("0139")
    assert rev is not None and rev.down_revision == "0138"

    mod = _load_0139()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0139.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipping_settings ("
                "id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT 1)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE orders ("
                "id VARCHAR(36) PRIMARY KEY, phone VARCHAR(20) NOT NULL, "
                "created_at DATETIME NOT NULL)"
            )
        )
        conn.execute(sa.text("INSERT INTO dropshipping_settings (id, enabled) VALUES (1, 1)"))
        conn.execute(
            sa.text(
                "INSERT INTO orders (id, phone, created_at) "
                "VALUES ('o1', '01711112222', '2026-12-01 00:00:00')"
            )
        )

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        ds_cols = {c["name"] for c in insp.get_columns("dropshipping_settings")}
        assert {
            "risk_min_finished_parcels",
            "risk_high_success_below_pct",
            "risk_medium_success_below_pct",
            "risk_own_db_rto_high_count",
            "risk_own_db_rto_medium_count",
            "risk_velocity_24h_limit",
            "risk_require_advance_on_high",
            "risk_cache_retention_hours",
        } <= ds_cols
        ord_cols = {c["name"] for c in insp.get_columns("orders")}
        assert {
            "risk_advance_override_reason",
            "risk_advance_override_by",
            "risk_advance_override_at",
        } <= ord_cols
        ord_idx = {ix["name"] for ix in insp.get_indexes("orders")}
        assert {"ix_orders_risk_advance_override_by", "ix_orders_phone_created_at"} <= ord_idx

        # Existing rows intact
        assert conn.execute(sa.text("SELECT phone FROM orders")).fetchone() == ("01711112222",)

        ctx_down = MigrationContext.configure(conn)
        with Operations.context(ctx_down):
            mod.downgrade()

        insp_after = sa.inspect(conn)
        assert "risk_require_advance_on_high" not in {
            c["name"] for c in insp_after.get_columns("dropshipping_settings")
        }
        assert "risk_advance_override_at" not in {
            c["name"] for c in insp_after.get_columns("orders")
        }
        assert conn.execute(sa.text("SELECT phone FROM orders")).fetchone() == ("01711112222",)


def test_phone_normalization_and_masking() -> None:
    c1, v1 = order_risk_service.normalize_bd_phone_candidates("+8801711223344")
    c2, _ = order_risk_service.normalize_bd_phone_candidates("8801711223344")
    c3, _ = order_risk_service.normalize_bd_phone_candidates("01711223344")
    assert c1 == c2 == c3 == "01711223344"
    assert "+8801711223344" in v1 and "01711223344" in v1
    masked = order_risk_service.mask_phone("01711223344")
    assert "1122" not in masked
    assert masked == "017****3344"


def test_scoring_new_customer_and_courier_bands() -> None:
    ds = DropshippingSettings(id=1)
    # First-time customer -> unknown (NOT risky)
    lvl, is_new, bn, _en = order_risk_service.score_risk(
        own_db=order_risk_service.OwnDbRiskSummary(),
        courier=None,
        ds_settings=ds,
        has_phone=True,
    )
    assert lvl == "unknown"
    assert is_new is True
    assert any("নতুন গ্রাহক" in r for r in bn)

    # Low courier success ratio with >= min_finished parcels -> high risk
    low_courier = CourierCheck(
        enabled=True,
        checked_at=datetime.now(UTC),
        stale=False,
        totals=CourierTotals(
            total_parcels=5, delivered=1, returned_or_cancelled=4, success_rate=0.2
        ),
        risk_level="high",
        providers=[],
    )
    lvl2, is_new2, bn2, _ = order_risk_service.score_risk(
        own_db=order_risk_service.OwnDbRiskSummary(),
        courier=low_courier,
        ds_settings=ds,
        has_phone=True,
    )
    assert lvl2 == "high"
    assert is_new2 is False
    assert bn2


async def _seed_users(db: AsyncSession, suffix: str) -> tuple[User, User, DropshipperProfile]:
    admin = User(
        email=f"f1-admin-{suffix}@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        full_name="F1 Admin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        email=f"f1-partner-{suffix}@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        full_name="F1 Partner",
        phone=f"017{uuid.uuid4().int % 10**8:08d}",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_name=f"F1 Shop {suffix}",
        shop_slug=f"f1-shop-{suffix}",
        shop_phone="01711223344",
        shop_address="Dhaka",
        nid_number="1234567890",
        payout_method="bkash",
        payout_account_number="01711223344",
        payout_account_name="F1 Partner",
    )
    db.add(profile)
    await db.commit()
    return admin, partner, profile


async def _auth(client: AsyncClient, email: str, *, staff: bool) -> dict[str, str]:
    url = "/api/v1/auth/login" if staff else "/api/v1/customer/auth/login"
    body = (
        {"email": email, "password": TEST_PASSWORD}
        if staff
        else {"identifier": email, "password": TEST_PASSWORD}
    )
    r = await client.post(url, json=body)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.asyncio
async def test_risk_endpoints_privacy_thresholds_and_advance_gate(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order_risk_service.reset_circuit_breaker()
    admin, partner, _profile = await _seed_users(db_session, "e2e1")
    admin_hdrs = await _auth(client, admin.email, staff=True)
    partner_hdrs = await _auth(client, partner.email, staff=False)

    risky_phone = "01899887766"
    other_partner_id = uuid.uuid4()
    now = datetime.now(UTC)

    # Seed 2 returned orders across another store + retail for risky_phone
    for i in range(2):
        db_session.add(
            Order(
                number=f"IMP-F1-RTO-{i}-{uuid.uuid4().hex[:4].upper()}",
                customer_name="Secret Other Store Customer",
                phone=risky_phone if i == 0 else f"+88{risky_phone}",
                district="Dhaka",
                area="Secret Area",
                address="Secret Address 123",
                delivery_zone="inside",
                source="direct",
                channel="web" if i == 0 else "dropship",
                origin="online",
                dropshipper_id=None if i == 0 else other_partner_id,
                white_label_shop_name="Secret Other Store" if i == 1 else None,
                status=OrderStatus.RETURNED.value,
                subtotal=1000,
                shipping=60,
                total=1060,
                due_amount=1060,
                created_at=now - timedelta(days=5),
            )
        )
    # Seed a pending-partner dropship order for partner with risky_phone
    pending_order = Order(
        number=f"IMP-F1-PEND-{uuid.uuid4().hex[:5].upper()}",
        customer_name="Buyer",
        phone=risky_phone,
        district="Dhaka",
        area="Mirpur",
        address="House 9",
        delivery_zone="inside",
        source="direct",
        channel="dropship",
        origin="online",
        dropshipper_id=partner.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="awaiting_partner",
        status=OrderStatus.CONFIRMED.value,
        subtotal=1200,
        shipping=60,
        total=1260,
        paid_amount=0,
        advance_amount=0,
        due_amount=1260,
    )
    db_session.add(pending_order)
    await db_session.commit()
    pending_order_id = pending_order.id
    pending_order_number = pending_order.number

    # Partner risk check: high risk, aggregate counts only, ZERO raw courier or cross-store PII
    r_pr = await client.get(
        "/api/v1/dropshipper/risk-check",
        params={"phone": risky_phone},
        headers=partner_hdrs,
    )
    assert r_pr.status_code == 200, r_pr.text
    pr_body = r_pr.json()
    assert pr_body["risk_level"] == "high"
    assert pr_body["call_first"] is True
    assert pr_body["own_db"]["returned"] == 2
    assert "courier_check" not in pr_body
    raw_text = r_pr.text
    assert "Secret Other Store" not in raw_text
    assert "Secret Address" not in raw_text

    # Audit record masks phone number (never stores raw phone)
    audit = await db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "order_risk.lookup").limit(1)
    )
    assert audit is not None
    assert risky_phone not in str(audit.event_metadata)
    assert risky_phone not in str(audit.target_id)

    # Admin enables risk_require_advance_on_high via settings PATCH (audited, no deploy needed)
    r_set = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        json={"risk_require_advance_on_high": True},
        headers=admin_hdrs,
    )
    assert r_set.status_code == 200, r_set.text
    assert r_set.json()["risk_require_advance_on_high"] is True

    # Partner tries send-to-implesia without advance -> blocked with 422 high_risk_advance_required
    r_blk = await client.post(
        f"/api/v1/dropshipper/orders/{pending_order_number}/send-to-implesia",
        headers=partner_hdrs,
    )
    assert r_blk.status_code == 422, r_blk.text
    assert r_blk.json()["error"]["code"] == "high_risk_advance_required"

    # Admin overrides with mandatory reason -> audited, then send-to-implesia succeeds
    r_ov = await client.post(
        f"/api/v1/admin/orders/{pending_order_id}/risk-advance-override",
        json={"reason": "Customer verified via phone call by Tushar"},
        headers=admin_hdrs,
    )
    assert r_ov.status_code == 200, r_ov.text
    assert (
        r_ov.json()["risk_advance_override_reason"] == "Customer verified via phone call by Tushar"
    )

    r_ok = await client.post(
        f"/api/v1/dropshipper/orders/{pending_order_number}/send-to-implesia",
        headers=partner_hdrs,
    )
    assert r_ok.status_code == 200, r_ok.text

    # Fail-open when courier refresh raises an exception -> returns own-DB / unknown without 500
    async def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated courier outage")

    monkeypatch.setattr(order_risk_service, "refresh_courier_check", _boom)
    r_failopen = await client.get(
        "/api/v1/admin/customers/risk-check",
        params={"phone": "01900001111", "refresh": "true"},
        headers=admin_hdrs,
    )
    assert r_failopen.status_code == 200, r_failopen.text
    assert r_failopen.json()["risk_level"] == "unknown"
