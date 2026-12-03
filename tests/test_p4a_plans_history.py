"""Phase 4A tests: periods, timeline, dynamic plans, launch mode, gating & backfill."""

from __future__ import annotations

import importlib.util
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
from app.models.audit_event import AuditAction, AuditEvent
from app.models.dropshipper_subscription import (
    AccountEventType,
    DropshipperAccountEvent,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
)
from app.models.user import User, UserRole
from app.services import dropship_history_service, dropship_subscription_service
from scripts.backfill_dropship_history import backfill_dropship_history

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _load_0128() -> Any:
    path = BACKEND_ROOT / "alembic" / "versions" / "0130_plans_history_launch_mode.py"
    spec = importlib.util.spec_from_file_location("mig_0128", path)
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


async def _seed_admin_and_partner(
    db: AsyncSession,
    *,
    available_balance: int = 2000,
    slug_suffix: str = "p4a",
) -> tuple[User, User, DropshipperProfile]:
    admin = User(
        full_name="Admin P4A",
        email=f"admin-{slug_suffix}@implesia.com",
        phone=f"0170000{slug_suffix[:4]}",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        full_name="Partner P4A",
        email=f"partner-{slug_suffix}@implesia.com",
        phone=f"0180000{slug_suffix[:4]}",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"shop-{slug_suffix}",
        shop_name=f"Shop {slug_suffix}",
        shop_phone="01812345678",
        payout_method="bkash",
        payout_account_number="01812345678",
        available_balance=available_balance,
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
# 1. Migration 0130: single head + additive upgrade/downgrade on populated DB
# ---------------------------------------------------------------------------


def test_alembic_0130_single_head_and_upgrade_downgrade(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    rev = script.get_revision("0130")
    assert rev is not None and rev.down_revision == "0129"

    mod = _load_0128()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0128.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_plans ("
                "id VARCHAR(36) PRIMARY KEY, slug VARCHAR(32) NOT NULL, "
                "name VARCHAR(80) NOT NULL, monthly_price INTEGER NOT NULL DEFAULT 0, "
                "yearly_price INTEGER NOT NULL DEFAULT 0)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipping_settings ("
                "id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT 1, "
                "subscription_grace_days INTEGER NOT NULL DEFAULT 3, "
                "launch_free_mode BOOLEAN NOT NULL DEFAULT 0)"
            )
        )
        # Created by 0129 (Phase 3B), which 0130 now builds on.
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_account_events ("
                "id VARCHAR(36) PRIMARY KEY, dropshipper_id VARCHAR(36) NOT NULL, "
                "event_type VARCHAR(64) NOT NULL, actor_user_id VARCHAR(36), "
                "plan_id VARCHAR(36))"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO dropshipper_plans (id, slug, name, monthly_price, yearly_price) "
                "VALUES ('p1', 'starter', 'Starter', 0, 0)"
            )
        )
        conn.execute(sa.text("INSERT INTO dropshipping_settings (id, enabled) VALUES (1, 1)"))

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        plan_cols = {c["name"] for c in insp.get_columns("dropshipper_plans")}
        assert {
            "name_bn",
            "max_templates",
            "allow_ad_profit_analytics",
            "monthly_price_tbd",
        } <= plan_cols
        settings_cols = {c["name"] for c in insp.get_columns("dropshipping_settings")}
        assert {
            "subscription_grace_days",
            "launch_free_mode",
            "launch_notice_days",
            "launch_free_ends_at",
        } <= settings_cols
        tables = set(insp.get_table_names())
        assert "dropshipper_subscription_periods" in tables
        assert "dropshipper_account_events" in tables

        # Existing data stays intact
        row = conn.execute(sa.text("SELECT slug, monthly_price FROM dropshipper_plans")).fetchone()
        assert row == ("starter", 0)

        ctx_down = MigrationContext.configure(conn)
        with Operations.context(ctx_down):
            mod.downgrade()

        insp_after = sa.inspect(conn)
        tables_after = set(insp_after.get_table_names())
        assert "dropshipper_subscription_periods" not in tables_after
        # 0129 owns dropshipper_account_events; 0130 downgrade only drops its own indexes.
        assert "dropshipper_account_events" in tables_after
        event_indexes = {
            ix["name"] for ix in insp_after.get_indexes("dropshipper_account_events")
        }
        assert "ix_dropshipper_account_events_actor_user_id" not in event_indexes
        settings_after = {c["name"] for c in insp_after.get_columns("dropshipping_settings")}
        assert {"subscription_grace_days", "launch_free_mode"} <= settings_after
        assert "launch_notice_days" not in settings_after
        row_after = conn.execute(sa.text("SELECT slug FROM dropshipper_plans")).fetchone()
        assert row_after == ("starter",)


# ---------------------------------------------------------------------------
# 2. Metadata sanitizer never persists secrets or NID fields
# ---------------------------------------------------------------------------


def test_sanitize_event_metadata_strips_secrets_and_nid() -> None:
    cleaned = dropship_history_service.sanitize_event_metadata(
        {
            "shop_name": "ElectroBD",
            "nid_number": "1234567890",
            "capi_access_token": "secret-token",
            "nested": {
                "api_key": "k123",
                "password": "pw",
                "safe_field": "ok",
            },
        }
    )
    assert cleaned == {"shop_name": "ElectroBD", "nested": {"safe_field": "ok"}}


# ---------------------------------------------------------------------------
# 3. Subscription periods, event timeline & admin grant with audit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wallet_subscribe_manual_payment_and_admin_grant_history(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin, partner, profile = await _seed_admin_and_partner(
        db_session, available_balance=2000, slug_suffix="hist1"
    )
    plans = await dropship_subscription_service.ensure_default_plans(db_session)
    growth_id = str(next(p for p in plans if p.slug == "growth").id)
    business_id = str(next(p for p in plans if p.slug == "business").id)
    profile_id = str(profile.id)

    admin_hdr = await _auth_header(client, admin)
    partner_hdr = await _auth_header(client, partner)

    # 1. Partner buys Growth via wallet
    r_sub = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        json={"plan_id": growth_id, "billing_cycle": "monthly", "auto_renew": True},
        headers=partner_hdr,
    )
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["plan"]["slug"] == "growth"

    # 2. Partner submits manual payment for Business & admin approves
    r_man = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        json={
            "plan_id": business_id,
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01812345678",
            "transaction_id": "TRX99887766",
        },
        headers=partner_hdr,
    )
    assert r_man.status_code == 201, r_man.text
    pay_id = r_man.json()["id"]

    r_app = await client.post(
        f"/api/v1/admin/dropshipping/plan-payments/{pay_id}/approve",
        json={"admin_note": "Verified bKash TrxID"},
        headers=admin_hdr,
    )
    assert r_app.status_code == 200, r_app.text

    # 3. Admin grants Growth for 45 days with reason (short reason rejected with 422)
    r_bad = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/subscription/grant",
        json={
            "plan_id": growth_id,
            "billing_cycle": "monthly",
            "duration_days": 45,
            "reason": "ok",
        },
        headers=admin_hdr,
    )
    assert r_bad.status_code == 422

    r_grant = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/subscription/grant",
        json={
            "plan_id": growth_id,
            "billing_cycle": "monthly",
            "duration_days": 45,
            "reason": "VIP partner launch compensation",
        },
        headers=admin_hdr,
    )
    assert r_grant.status_code == 200, r_grant.text
    assert r_grant.json()["plan"]["slug"] == "growth"

    # Verify admin audit log recorded DROPSHIPPER_PLAN_GRANTED
    audit = await db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == AuditAction.DROPSHIPPER_PLAN_GRANTED.value)
    )
    assert audit is not None

    # 4. Both partner & admin history endpoints return all 3 periods + timeline events
    r_hist = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/history",
        headers=admin_hdr,
    )
    assert r_hist.status_code == 200, r_hist.text
    hist = r_hist.json()
    assert len(hist["periods"]) == 3
    methods = {p["payment_method"] for p in hist["periods"]}
    assert methods == {"wallet", "bkash", "admin_grant"}
    grant_period = next(p for p in hist["periods"] if p["payment_method"] == "admin_grant")
    assert grant_period["reason"] == "VIP partner launch compensation"
    assert grant_period["approved_by_name"] == "Admin P4A"

    event_types = {e["event_type"] for e in hist["events"]}
    assert AccountEventType.PLAN_PURCHASED.value in event_types
    assert AccountEventType.PLAN_PAYMENT_SUBMITTED.value in event_types
    assert AccountEventType.PLAN_PAYMENT_APPROVED.value in event_types
    assert AccountEventType.PLAN_GRANTED.value in event_types

    # Partner can also read their own history, but NOT admin endpoints
    r_my_hist = await client.get(
        "/api/v1/dropshipper/billing/history",
        headers=partner_hdr,
    )
    assert r_my_hist.status_code == 200
    assert len(r_my_hist.json()["periods"]) == 3

    r_forbid = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/history",
        headers=partner_hdr,
    )
    assert r_forbid.status_code == 403


# ---------------------------------------------------------------------------
# 4. TBD pricing blocks purchase + Admin plan updates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tbd_pricing_display_and_blocks_purchase(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin, partner, _profile = await _seed_admin_and_partner(
        db_session, available_balance=5000, slug_suffix="tbd1"
    )
    plans = await dropship_subscription_service.ensure_default_plans(db_session)
    growth_id = str(next(p for p in plans if p.slug == "growth").id)

    admin_hdr = await _auth_header(client, admin)
    partner_hdr = await _auth_header(client, partner)

    # Admin marks Growth monthly price as TBD (null) and sets Bangla name
    r_upd = await client.patch(
        f"/api/v1/admin/dropshipping/plans/{growth_id}",
        json={
            "name_bn": "গ্রোথ প্রো",
            "monthly_price": None,
            "highlight_badge": "Best Value",
        },
        headers=admin_hdr,
    )
    assert r_upd.status_code == 200, r_upd.text
    body = r_upd.json()
    assert body["monthly_price"] is None
    assert body["monthly_price_tbd"] is True
    assert body["name_bn"] == "গ্রোথ প্রো"
    assert body["highlight_badge"] == "Best Value"

    # Trying to purchase Growth monthly via wallet or manual payment is blocked
    r_w = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        json={"plan_id": growth_id, "billing_cycle": "monthly", "auto_renew": True},
        headers=partner_hdr,
    )
    assert r_w.status_code == 422

    r_m = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        json={
            "plan_id": growth_id,
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01812345678",
            "transaction_id": "TRX_TBD_01",
        },
        headers=partner_hdr,
    )
    assert r_m.status_code == 422


# ---------------------------------------------------------------------------
# 5. Launch Mode "Free for all" + Notice Period + Backend Feature Gating
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_launch_free_mode_notice_countdown_and_feature_gates(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin, partner, _profile = await _seed_admin_and_partner(
        db_session, available_balance=0, slug_suffix="gate1"
    )
    partner_id = partner.id
    await dropship_subscription_service.ensure_default_plans(db_session)

    admin_hdr = await _auth_header(client, admin)
    partner_hdr = await _auth_header(client, partner)

    # Starter partner is blocked from switching to a paid template and from logging ad spend
    r_tpl = await client.patch(
        "/api/v1/dropshipper/store",
        json={"template_id": "minimal_boutique"},
        headers=partner_hdr,
    )
    assert r_tpl.status_code == 403, r_tpl.text

    r_ad = await client.post(
        "/api/v1/dropshipper/analytics/ad-spend",
        json={"spend_date": "2026-12-01", "platform": "meta", "amount_bdt": 500, "note": "Test"},
        headers=partner_hdr,
    )
    assert r_ad.status_code == 403, r_ad.text

    # Admin turns Launch Free Mode ON
    r_on = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        json={"launch_free_mode": True, "launch_notice_days": 14},
        headers=admin_hdr,
    )
    assert r_on.status_code == 200, r_on.text
    assert r_on.json()["launch_free_mode"] is True
    assert r_on.json()["launch_free_ends_at"] is None

    # Public plans hide paid plans while Launch Mode is ON
    r_pub = await client.get("/api/v1/public/dropshipping/plans")
    assert r_pub.status_code == 200
    pub_data = r_pub.json()
    assert pub_data["launch_free_mode"] is True
    assert pub_data["launch_free_active"] is True
    assert all(p["slug"] == "starter" for p in pub_data["items"])

    # Partner now gets all paid features unlocked!
    r_tpl_ok = await client.patch(
        "/api/v1/dropshipper/store",
        json={"template_id": "minimal_boutique"},
        headers=partner_hdr,
    )
    assert r_tpl_ok.status_code == 200, r_tpl_ok.text

    r_ad_ok = await client.post(
        "/api/v1/dropshipper/analytics/ad-spend",
        json={"spend_date": "2026-12-01", "platform": "meta", "amount_bdt": 500, "note": "Launch"},
        headers=partner_hdr,
    )
    assert r_ad_ok.status_code == 201, r_ad_ok.text

    # Admin turns Launch Mode OFF -> sets 14-day notice countdown
    r_off = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        json={"launch_free_mode": False},
        headers=admin_hdr,
    )
    assert r_off.status_code == 200, r_off.text
    assert r_off.json()["launch_free_mode"] is False
    assert r_off.json()["launch_free_ends_at"] is not None

    # During notice period, features remain active
    eff_notice = await dropship_subscription_service.resolve_effective_plan(db_session, partner_id)
    assert eff_notice.launch_free_active is True
    assert eff_notice.plan.allow_ad_profit_analytics is True

    # After notice period expires, partner soft-downgrades to Starter (ad-spend data intact!)
    future = datetime.now(UTC) + timedelta(days=15)
    eff_after = await dropship_subscription_service.resolve_effective_plan(
        db_session, partner_id, now=future
    )
    assert eff_after.launch_free_active is False
    assert eff_after.plan.allow_ad_profit_analytics is False
    assert eff_after.plan.max_templates == 1

    # Verify previously logged ad-spend is still readable (zero data loss)
    r_ads = await client.get(
        "/api/v1/dropshipper/analytics/ad-spend",
        headers=partner_hdr,
    )
    assert r_ads.status_code == 200
    assert r_ads.json()["total_amount_bdt"] == 500


# ---------------------------------------------------------------------------
# 6. Idempotent Backfill Script (--dry-run default + idempotent --apply)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backfill_dropship_history_dry_run_and_idempotent(
    db_session: AsyncSession,
) -> None:
    admin, partner, _profile = await _seed_admin_and_partner(
        db_session, available_balance=1000, slug_suffix="bf1"
    )
    plans = await dropship_subscription_service.ensure_default_plans(db_session)
    growth = next(p for p in plans if p.slug == "growth")

    # Seed a legacy subscription row directly without periods/events
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle="monthly",
            status="active",
            auto_renew=True,
            current_period_start=now - timedelta(days=5),
            current_period_end=now + timedelta(days=25),
        )
    )
    await db_session.commit()

    # Dry-run: reports counts but writes 0 rows
    dry = await backfill_dropship_history(db_session, apply=False)
    assert dry["applied"] == 0
    assert dry["periods_to_create"] >= 1
    assert dry["events_to_create"] >= 2

    periods_before = (await db_session.scalars(select(DropshipperSubscriptionPeriod))).all()
    events_before = (await db_session.scalars(select(DropshipperAccountEvent))).all()
    assert len(periods_before) == 0
    assert len(events_before) == 0

    # Apply: writes expected rows
    applied = await backfill_dropship_history(db_session, apply=True)
    assert applied["applied"] == 1
    assert applied["periods_to_create"] == dry["periods_to_create"]
    assert applied["events_to_create"] == dry["events_to_create"]

    # Second apply: 100% idempotent (0 new rows)
    second = await backfill_dropship_history(db_session, apply=True)
    assert second["periods_to_create"] == 0
    assert second["events_to_create"] == 0
