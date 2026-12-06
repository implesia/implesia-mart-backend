"""Phase 2 (F5) tests: transparent wallet ledger, running balance & fixed payout schedule."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperPayoutAccountChangeRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    PayoutMethod,
)
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.services import dropship_payout_schedule_service, dropship_wallet_service
from scripts.backfill_wallet_running_balances import backfill_running_balances

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_migration_0139_upgrade_and_downgrade(tmp_path: Path) -> None:
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    db_file = tmp_path / "mp02_mig.db"
    url = f"sqlite:///{db_file}"
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE dropshipping_settings (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE dropshipper_plans (id TEXT PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE dropshipper_wallet_transactions (id TEXT PRIMARY KEY)")
        conn.exec_driver_sql(
            "CREATE TABLE dropshipper_payout_requests (id TEXT PRIMARY KEY, dropshipper_id TEXT)"
        )

    mig_path = BACKEND_ROOT / "alembic/versions/0139_wallet_ledger_and_payout_schedule.py"
    spec = importlib.util.spec_from_file_location("mig_0139", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

    insp = sa.inspect(engine)
    assert "payout_weekdays" in {c["name"] for c in insp.get_columns("dropshipping_settings")}
    assert "min_withdrawal_amount" in {c["name"] for c in insp.get_columns("dropshipper_plans")}
    assert "running_balance" in {
        c["name"] for c in insp.get_columns("dropshipper_wallet_transactions")
    }
    assert "scheduled_payout_date" in {
        c["name"] for c in insp.get_columns("dropshipper_payout_requests")
    }

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.downgrade()

    insp2 = sa.inspect(engine)
    assert "payout_weekdays" not in {c["name"] for c in insp2.get_columns("dropshipping_settings")}
    assert "running_balance" not in {
        c["name"] for c in insp2.get_columns("dropshipper_wallet_transactions")
    }
    engine.dispose()


def test_fixed_payout_schedule_cutoff_and_holidays() -> None:
    s = DropshippingSettings(
        id=1,
        payout_weekdays="mon,thu",
        payout_cutoff_hour_dhaka=14,
        payout_holidays="2026-12-07",  # Monday Dec 7 is a holiday
    )
    # Sun Dec 6 2026 10:00 Dhaka -> Mon Dec 7 is holiday -> next is Thu Dec 10
    now_sun = datetime(2026, 12, 6, 4, 0, tzinfo=UTC)
    sched = dropship_payout_schedule_service.compute_next_payout_schedule(s, now=now_sun)
    assert sched.next_payout_date == "2026-12-10"
    assert sched.weekdays == ["mon", "thu"]

    # Thu Dec 10 2026 13:30 Dhaka -> before 14:00 cutoff -> same day Dec 10
    now_before = datetime(2026, 12, 10, 7, 30, tzinfo=UTC)
    s_before = dropship_payout_schedule_service.compute_next_payout_schedule(s, now=now_before)
    assert s_before.next_payout_date == "2026-12-10"

    # Thu Dec 10 2026 14:05 Dhaka -> after 14:00 cutoff -> next Mon Dec 14
    now_after = datetime(2026, 12, 10, 8, 5, tzinfo=UTC)
    s_after = dropship_payout_schedule_service.compute_next_payout_schedule(s, now=now_after)
    assert s_after.next_payout_date == "2026-12-14"

    # Masking never leaks full account number
    masked = dropship_payout_schedule_service.mask_payout_account("01712345678")
    assert masked == "017****5678"
    assert "1234" not in masked


async def _seed_partner_and_admin(
    db: AsyncSession, suffix: str
) -> tuple[User, User, DropshipperProfile]:
    admin = User(
        email=f"mp02_admin_{suffix}@implesia.com",
        password_hash=hash_password("Pass1234!"),
        full_name="MP02 Admin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        email=f"mp02_partner_{suffix}@implesia.com",
        password_hash=hash_password("Pass1234!"),
        full_name="MP02 Partner",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"mp02-shop-{suffix}",
        shop_name=f"MP02 Shop {suffix}",
        shop_phone="01711002233",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711002233",
        payout_account_name="MP02 Partner",
        available_balance=0,
        pending_balance=0,
        locked_withdrawal_balance=0,
    )
    db.add(profile)
    await db.commit()
    return admin, partner, profile


async def _auth(client: AsyncClient, email: str, *, staff: bool) -> dict[str, str]:
    url = "/api/v1/auth/login" if staff else "/api/v1/customer/auth/login"
    body = (
        {"email": email, "password": "Pass1234!"}
        if staff
        else {"identifier": email, "password": "Pass1234!"}
    )
    r = await client.post(url, json=body)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.asyncio
async def test_wallet_ledger_payout_idempotency_cancel_breakdown_statement_and_reconcile(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin, partner, profile = await _seed_partner_and_admin(db_session, "e2e")
    admin_hdrs = await _auth(client, admin.email, staff=True)
    partner_hdrs = await _auth(client, partner.email, staff=False)

    # Seed a delivered dropship order & trigger delivered profit credit (1200 BDT)
    order = Order(
        number=f"IMP-MP02-{uuid.uuid4().hex[:5].upper()}",
        customer_name="Buyer",
        phone="01811223344",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
        delivery_zone="inside",
        source="direct",
        channel="dropship",
        origin="online",
        dropshipper_id=partner.id,
        status=OrderStatus.DELIVERED.value,
        subtotal=2000,
        shipping=60,
        total=2060,
        due_amount=0,
        dropship_wholesale_total=800,
        dropship_platform_fee=0,
        dropship_profit_amount=1200,
        delivered_at=datetime.now(UTC) - timedelta(days=5),
    )
    db_session.add(order)
    await db_session.flush()
    credited = await dropship_wallet_service.on_dropship_order_delivered(db_session, order)
    assert credited is True
    await db_session.commit()

    # Wallet summary unlocks matured 1200 BDT and includes next payout schedule
    r_w = await client.get("/api/v1/dropshipper/wallet", headers=partner_hdrs)
    assert r_w.status_code == 200, r_w.text
    w_body = r_w.json()
    assert w_body["available_balance"] == 1200
    assert w_body["pending_balance"] == 0
    assert w_body["next_payout_date"] is not None
    assert w_body["next_payout_cutoff_at"] is not None

    # Ledger has order_number and running_balance
    r_tx = await client.get("/api/v1/dropshipper/wallet/transactions", headers=partner_hdrs)
    assert r_tx.status_code == 200, r_tx.text
    tx_items = r_tx.json()["items"]
    assert len(tx_items) >= 2
    unlock_row = next(t for t in tx_items if t["entry_type"] == "unlock_available")
    assert unlock_row["running_balance"] == 1200
    assert unlock_row["order_number"] == order.number

    # Order profit breakdown drill-down
    r_bd = await client.get(
        f"/api/v1/dropshipper/wallet/transactions/{unlock_row['id']}/order-breakdown",
        headers=partner_hdrs,
    )
    assert r_bd.status_code == 200, r_bd.text
    bd = r_bd.json()
    assert bd["selling_subtotal"] == 2000
    assert bd["wholesale_subtotal"] == 800
    assert bd["net_profit"] == 1200

    # XLSX statement download
    r_xl = await client.get("/api/v1/dropshipper/wallet/statement.xlsx", headers=partner_hdrs)
    assert r_xl.status_code == 200
    assert r_xl.content[:2] == b"PK"

    # Reject unverified account override
    r_bad_acc = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 600, "payout_account_number": "01999999999"},
        headers=partner_hdrs,
    )
    assert r_bad_acc.status_code == 422
    assert r_bad_acc.json()["error"]["code"] == "payout_account_not_verified"

    # Reject above available
    r_over = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 5000},
        headers=partner_hdrs,
    )
    assert r_over.status_code == 422
    assert r_over.json()["error"]["code"] == "insufficient_available_balance"

    # Idempotent payout request (duplicate click with same Idempotency-Key locks only once)
    idem_hdrs = {**partner_hdrs, "Idempotency-Key": f"payout-click-{uuid.uuid4().hex[:8]}"}
    r_p1 = await client.post("/api/v1/dropshipper/payouts", json={"amount": 700}, headers=idem_hdrs)
    assert r_p1.status_code == 201, r_p1.text
    r_p2 = await client.post("/api/v1/dropshipper/payouts", json={"amount": 700}, headers=idem_hdrs)
    assert r_p2.status_code == 201, r_p2.text
    assert r_p1.json()["id"] == r_p2.json()["id"]
    assert r_p1.json()["scheduled_payout_date"] is not None
    assert r_p1.json()["can_cancel"] is True

    # Verify balance locked only once (1200 - 700 = 500 available, 700 locked)
    r_w2 = await client.get("/api/v1/dropshipper/wallet", headers=partner_hdrs)
    assert r_w2.json()["available_balance"] == 500
    assert r_w2.json()["locked_withdrawal_balance"] == 700

    # Admin payouts overview shows liability & next run
    r_ov = await client.get("/api/v1/admin/dropshipping/payouts/overview", headers=admin_hdrs)
    assert r_ov.status_code == 200, r_ov.text
    assert r_ov.json()["total_locked_liability"] >= 700
    assert r_ov.json()["next_run_total"] >= 700

    # Partner cancels payout before cutoff -> funds refunded to available
    payout_id = r_p1.json()["id"]
    r_can = await client.post(
        f"/api/v1/dropshipper/payouts/{payout_id}/cancel",
        json={"reason": "Need to wait for more orders"},
        headers=partner_hdrs,
    )
    assert r_can.status_code == 200, r_can.text
    assert r_can.json()["cancelled_by_partner"] is True

    r_w3 = await client.get("/api/v1/dropshipper/wallet", headers=partner_hdrs)
    assert r_w3.json()["available_balance"] == 1200
    assert r_w3.json()["locked_withdrawal_balance"] == 0

    # Reconciliation reports 0 mismatches on healthy ledger
    r_rec = await client.post("/api/v1/admin/dropshipping/wallets/reconcile", headers=admin_hdrs)
    assert r_rec.status_code == 200, r_rec.text
    assert r_rec.json()["mismatches_count"] == 0

    # Backfill script dry-run + apply on a simulated legacy NULL running_balance row
    tx_row = await db_session.scalar(
        select(DropshipperWalletTransaction)
        .where(DropshipperWalletTransaction.dropshipper_id == partner.id)
        .limit(1)
    )
    assert tx_row is not None
    tx_row.running_balance = None
    await db_session.commit()

    dry = await backfill_running_balances(db_session, apply=False)
    assert dry["rows_needing_update"] >= 1
    applied = await backfill_running_balances(db_session, apply=True)
    assert applied["rows_needing_update"] >= 1
    await db_session.refresh(tx_row)
    assert tx_row.running_balance is not None

    # Payout account change cooldown blocks withdrawal right after change approval
    db_session.add(
        DropshipperPayoutAccountChangeRequest(
            dropshipper_id=partner.id,
            profile_id=profile.id,
            payout_method=PayoutMethod.BKASH.value,
            payout_account_number="01711002233",
            payout_account_name="MP02 Partner",
            status="approved",
            processed_at=datetime.now(UTC) - timedelta(hours=2),
        )
    )
    await db_session.commit()
    r_cd = await client.post(
        "/api/v1/dropshipper/payouts", json={"amount": 600}, headers=partner_hdrs
    )
    assert r_cd.status_code == 422
    assert r_cd.json()["error"]["code"] == "payout_account_change_cooldown"
