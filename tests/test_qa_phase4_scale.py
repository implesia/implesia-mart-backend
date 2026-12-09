"""QA Fix Phase 4 tests: Storefront performance and scale (A-11, A-12, A-13, B-08, B-09)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.session import apply_public_statement_timeout
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import (
    BillingCycle,
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshippingSettings
from app.models.user import User, UserRole
from app.schemas.dropshipper_hybrid import ExternalProductCreate
from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest
from app.services import (
    dropship_expiry_service,
    dropship_subscription_service,
    dropshipper_hybrid_service,
    dropshipper_store_service,
    storefront_grace_service,
)
from app.services.redis_client import redis_client

pytestmark = pytest.mark.asyncio


async def _seed_partner_and_store(
    db: AsyncSession,
    *,
    slug: str,
    email: str,
    available_balance: int = 0,
    template_id: str = "modern_tech",
) -> tuple[User, DropshipperProfile, DropshipperStore]:
    user = User(
        email=email,
        full_name=f"Partner {slug}",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name=f"Shop {slug}",
        shop_slug=slug,
        shop_phone="01700000101",
        status=DropshipperStatus.APPROVED.value,
        available_balance=available_balance,
    )
    db.add(profile)
    await db.flush()
    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        template_id=template_id,
        is_published=True,
        gtm_id="GTM-TEST123",
    )
    db.add(store)
    await db.flush()
    return user, profile, store


async def test_a11_public_store_get_zero_writes_no_commit_and_cached_queries(
    db_session: AsyncSession,
) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    business = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert growth is not None and business is not None

    # Ensure settings row exists with launch_free_mode=False
    srow = await db_session.get(DropshippingSettings, 1)
    if srow is None:
        srow = DropshippingSettings(id=1, launch_free_mode=False, subscription_grace_days=3)
        db_session.add(srow)
    else:
        srow.launch_free_mode = False
    await db_session.flush()

    partner, profile, store = await _seed_partner_and_store(
        db_session,
        slug="a11-zero-write-shop",
        email="a11-partner@example.com",
        available_balance=5000,
    )
    admin = User(
        email="a11-superadmin@example.com",
        full_name="A11 Superadmin",
        password_hash=hash_password("admin-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    db_session.add(admin)
    # Past current_period_end, still within grace, auto_renew=True & rich wallet:
    # A public GET must NEVER trigger auto-renew, writes, or commit!
    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=partner.id,
        plan_id=growth.id,
        billing_cycle=BillingCycle.MONTHLY.value,
        status=SubscriptionStatus.ACTIVE.value,
        auto_renew=True,
        current_period_start=now - timedelta(days=31),
        current_period_end=now - timedelta(hours=2),
        grace_ends_at=now + timedelta(days=2),
    )
    db_session.add(sub)
    await db_session.commit()
    await redis_client.delete_key(f"store_plan_features:{store.id}")

    statements: list[str] = []
    commits: list[bool] = []
    sync_engine = db_session.get_bind()

    def _on_sql(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement.strip())

    orig_commit = db_session.commit

    async def _spy_commit():
        commits.append(True)
        return await orig_commit()

    db_session.commit = _spy_commit  # type: ignore[method-assign]
    event.listen(sync_engine, "before_cursor_execute", _on_sql)
    try:
        # 1) Cache MISS
        res1 = await dropshipper_store_service.public_get_store(db_session, store.slug)
        miss_stmts = list(statements)
        statements.clear()

        # 2) Cache HIT
        res2 = await dropshipper_store_service.public_get_store(db_session, store.slug)
        hit_stmts = list(statements)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _on_sql)
        db_session.commit = orig_commit  # type: ignore[method-assign]

    write_prefixes = ("INSERT", "UPDATE", "DELETE")
    miss_writes = [s for s in miss_stmts if s.upper().startswith(write_prefixes)]
    hit_writes = [s for s in hit_stmts if s.upper().startswith(write_prefixes)]
    assert miss_writes == [], f"Unexpected writes on public GET (miss): {miss_writes}"
    assert hit_writes == [], f"Unexpected writes on public GET (hit): {hit_writes}"
    assert commits == [], "Public GET must never commit"
    assert len(hit_stmts) < len(miss_stmts), (
        f"Expected Redis cache hit ({len(hit_stmts)} queries) < miss ({len(miss_stmts)} queries)"
    )
    assert res1.plan_features is not None and res1.plan_features.allow_landing_funnel is True
    assert res2.plan_features is not None and res2.plan_features.allow_landing_funnel is True
    cached_before = await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    assert cached_before.allow_custom_domain is False

    # Wallet balance must still be untouched by shopper page views
    await db_session.refresh(profile)
    assert profile.available_balance == 5000

    # Invalidation on plan grant -> immediately reflects Business allow_custom_domain=True
    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile.id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=business.id, duration_days=30, reason="Test cache invalidation"
        ),
        actor=admin,
    )
    cached_after = await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    assert cached_after.allow_custom_domain is True


async def test_a11_hourly_expiry_job_runs_wallet_auto_renew(db_session: AsyncSession) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    growth.monthly_price = 499
    await db_session.flush()

    partner, profile, _store = await _seed_partner_and_store(
        db_session,
        slug="a11-job-renew-shop",
        email="a11-job-renew@example.com",
        available_balance=1000,
    )
    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=partner.id,
        plan_id=growth.id,
        billing_cycle=BillingCycle.MONTHLY.value,
        status=SubscriptionStatus.ACTIVE.value,
        auto_renew=True,
        current_period_start=now - timedelta(days=31),
        current_period_end=now - timedelta(hours=1),
        grace_ends_at=now + timedelta(days=2),
    )
    db_session.add(sub)
    await db_session.commit()

    totals = await dropship_expiry_service.run_plan_expiry_reminders_job(db_session, now=now)
    assert totals["auto_renewed"] == 1
    await db_session.refresh(profile)
    await db_session.refresh(sub)
    assert profile.available_balance == 1000 - 499
    assert sub.status == SubscriptionStatus.ACTIVE.value
    assert sub.current_period_end is not None and sub.current_period_end.replace(tzinfo=UTC) > now


async def test_a12_grace_sweep_and_expiry_job_keyset_batching(db_session: AsyncSession) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    now = datetime.now(UTC)
    # 5 candidate stores (premium template + expiring sub) + 1 non-candidate (far-future sub)
    for i in range(5):
        u, _p, s = await _seed_partner_and_store(
            db_session,
            slug=f"a12-cand-{i}",
            email=f"a12-cand-{i}@example.com",
            template_id="modern_tech",
        )
        s.premium_grace_ends_at = now + timedelta(days=2)
        db_session.add(
            DropshipperSubscription(
                dropshipper_id=u.id,
                plan_id=growth.id,
                billing_cycle=BillingCycle.MONTHLY.value,
                status=SubscriptionStatus.ACTIVE.value,
                auto_renew=False,
                current_period_start=now - timedelta(days=25),
                current_period_end=now + timedelta(days=5),
                grace_ends_at=now + timedelta(days=8),
            )
        )
    far_user, _fp, _fs = await _seed_partner_and_store(
        db_session,
        slug="a12-far-future",
        email="a12-far@example.com",
        template_id="modern_tech",
    )
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=far_user.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            auto_renew=False,
            current_period_start=now,
            current_period_end=now + timedelta(days=60),
            grace_ends_at=now + timedelta(days=63),
        )
    )
    await db_session.commit()

    exp_res = await dropship_expiry_service.run_plan_expiry_reminders_job(
        db_session, now=now, batch_size=2
    )
    assert exp_res["checked"] == 5
    assert exp_res["batches"] == 3

    grace_res = await storefront_grace_service.run_premium_grace_sweep(
        db_session, now=now, batch_size=2
    )
    assert grace_res["scanned"] == 5
    assert grace_res["batches"] == 3

    # Idempotent rerun
    exp_res_2 = await dropship_expiry_service.run_plan_expiry_reminders_job(
        db_session, now=now, batch_size=2
    )
    assert exp_res_2["reminders_sent"] == 0


async def test_a13_external_products_pagination_and_real_count(db_session: AsyncSession) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    partner, _profile, _store = await _seed_partner_and_store(
        db_session,
        slug="a13-page-shop",
        email="a13-page@example.com",
    )
    await db_session.commit()

    for i in range(5):
        await dropshipper_hybrid_service.create_external_product(
            db_session,
            partner,
            ExternalProductCreate(title=f"External Item {i}", price=500 + i * 10, stock=5),
        )

    p1 = await dropshipper_hybrid_service.list_external_products(
        db_session, partner, page=1, limit=2
    )
    p2 = await dropshipper_hybrid_service.list_external_products(
        db_session, partner, page=2, limit=2
    )
    p3 = await dropshipper_hybrid_service.list_external_products(
        db_session, partner, page=3, limit=2
    )

    assert p1.total == 5 and p1.page == 1 and p1.limit == 2 and len(p1.items) == 2
    assert p2.total == 5 and p2.page == 2 and p2.limit == 2 and len(p2.items) == 2
    assert p3.total == 5 and p3.page == 3 and p3.limit == 2 and len(p3.items) == 1
    seen = {it.id for it in (*p1.items, *p2.items, *p3.items)}
    assert len(seen) == 5


async def test_b08_public_statement_timeout_helper(db_session: AsyncSession) -> None:
    # No-op on SQLite
    await apply_public_statement_timeout(db_session)

    # On PostgreSQL dialect, executes SET LOCAL statement_timeout
    fake_session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(),
    )
    await apply_public_statement_timeout(fake_session)  # type: ignore[arg-type]
    fake_session.execute.assert_awaited_once()
    stmt = str(fake_session.execute.call_args.args[0])
    assert "SET LOCAL statement_timeout" in stmt
    assert "5000ms" in stmt


async def test_b09_migration_0151_upgrade_downgrade_upgrade() -> None:
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy import text as sa_text

    expected = {
        "ix_orders_dropshipper_id_created_at_desc",
        "ix_orders_dropshipper_id_origin_created_at",
        "ix_dropshipper_incomplete_orders_store_id_phone",
    }
    mig_path = Path("alembic/versions/0151_qa_phase4_composite_indexes.py")
    spec = importlib.util.spec_from_file_location("mig_0151", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0151"
    assert mod.down_revision == "0150"

    eng = create_engine("sqlite:///:memory:")
    with eng.begin() as conn:
        conn.execute(
            sa_text(
                "CREATE TABLE orders (id TEXT PRIMARY KEY, dropshipper_id TEXT, "
                "origin TEXT, created_at TEXT)"
            )
        )
        conn.execute(
            sa_text(
                "CREATE TABLE dropshipper_incomplete_orders (id TEXT PRIMARY KEY, "
                "store_id TEXT, phone TEXT)"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):

            def _indexes() -> set[str]:
                rows = conn.execute(
                    sa_text(
                        "SELECT name FROM sqlite_master WHERE type='index' AND name IS NOT NULL"
                    )
                ).fetchall()
                return {r[0] for r in rows}

            mod.upgrade()
            assert expected.issubset(_indexes())

            mod.downgrade()
            assert expected.isdisjoint(_indexes())

            mod.upgrade()
            assert expected.issubset(_indexes())
    eng.dispose()
