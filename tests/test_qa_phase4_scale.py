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
    now = datetime.now(UTC)
    # Attach a published StoreVersion so storefront_engine_service.get_public_published_version
    # is exercised on the public GET (A2).
    from app.models.storefront_engine import StoreVersion, StoreVersionStatus

    published_ver = StoreVersion(
        store_id=store.id,
        status=StoreVersionStatus.PUBLISHED.value,
        version_number=1,
        template_key=store.template_id,
        published_at=now,
    )
    db_session.add(published_ver)
    await db_session.flush()
    store.published_version_id = published_ver.id

    # Past current_period_end, still within grace, auto_renew=True & rich wallet:
    # A public GET must NEVER trigger auto-renew, writes, or commit!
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
        # 1) Cache MISS (with published_version_id set!)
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
    assert res1.published_version is not None
    cached_before = await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    assert cached_before.allow_custom_domain is False

    # Wallet balance must still be untouched by shopper page views
    await db_session.refresh(profile)
    assert profile.available_balance == 5000

    # Invalidation on plan grant -> reflects Business allow_custom_domain=True after commit
    from app.services import storefront_revalidation

    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile.id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=business.id, duration_days=30, reason="Test cache invalidation"
        ),
        actor=admin,
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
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
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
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


async def test_a13_external_products_over_100_get_by_id_and_server_search(
    db_session: AsyncSession,
) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    business = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert business is not None
    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="a13-over100-shop",
        email="a13-over100@example.com",
    )
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=business.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()

    from app.models.dropshipper_hybrid import DropshipperExternalProduct

    rows = [
        DropshipperExternalProduct(
            dropshipper_id=partner.id,
            store_id=store.id,
            title=f"Catalog Item {i:03d}" if i != 104 else "Needle Product #105",
            slug=f"catalog-item-{i:03d}",
            price=100 + i,
            stock=10,
            is_active=True,
        )
        for i in range(105)
    ]
    db_session.add_all(rows)
    await db_session.commit()

    target = rows[104]
    fetched = await dropshipper_hybrid_service.get_external_product(db_session, partner, target.id)
    assert fetched.id == target.id
    assert fetched.title == "Needle Product #105"

    # Server-side search finds product #105 even when >100 products exist
    searched = await dropshipper_hybrid_service.list_external_products(
        db_session, partner, q="Needle", page=1, limit=20
    )
    assert searched.total == 1
    assert len(searched.items) == 1
    assert searched.items[0].id == target.id


async def test_b08_public_statement_timeout_helper(db_session: AsyncSession) -> None:
    # No-op on SQLite
    await apply_public_statement_timeout(db_session)

    # On PostgreSQL dialect, executes all 3 SET LOCAL guards (D2)
    fake_session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(),
    )
    await apply_public_statement_timeout(fake_session)  # type: ignore[arg-type]
    assert fake_session.execute.await_count == 3
    stmts = [str(call.args[0]) for call in fake_session.execute.call_args_list]
    assert any("SET LOCAL statement_timeout = '5000ms'" in s for s in stmts)
    assert any("SET LOCAL lock_timeout = '5000ms'" in s for s in stmts)
    assert any("SET LOCAL idle_in_transaction_session_timeout = '60000ms'" in s for s in stmts)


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


async def test_b3_revalidation_tags_only_after_commit_and_not_on_rollback(
    db_session: AsyncSession,
) -> None:
    from app.services import storefront_revalidation

    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="b3-tx-shop",
        email="b3-tx@example.com",
    )
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    redis_client.reset_memory_state()

    # Rollback must NEVER enqueue tags
    storefront_revalidation.mark_store_changed(db_session, store_id=store.id, slug=store.slug)
    await db_session.rollback()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert (
        await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == set()
    )

    # Pre-commit must NOT enqueue tags yet
    storefront_revalidation.mark_store_changed(
        db_session,
        store_id=store.id,
        slug=store.slug,
        product_slugs=("demo-item",),
        old_slugs=("old-b3-tx-shop",),
    )
    assert (
        await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == set()
    )

    # After commit, tags appear in Redis set
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    pending = await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
    assert {
        "store:b3-tx-shop",
        "store:old-b3-tx-shop",
        "product:b3-tx-shop:demo-item",
    }.issubset(pending)
    assert partner.id is not None


async def test_b3_write_paths_enqueue_expected_tags(db_session: AsyncSession) -> None:
    from app.schemas.dropshipper_store import DropshipperStoreUpdate
    from app.services import storefront_pages_service, storefront_revalidation

    await dropship_subscription_service.ensure_default_plans(db_session)
    business = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert business is not None
    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="b3-writers-old",
        email="b3-writers@example.com",
    )
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=business.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    redis_client.reset_memory_state()

    # 1) Store update with slug rename -> both old & new store tags
    await dropshipper_store_service.update_my_store(
        db_session,
        partner,
        DropshipperStoreUpdate(slug="b3-writers-new"),
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    tags = await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
    assert "store:b3-writers-old" in tags
    assert "store:b3-writers-new" in tags

    # 2) Custom page create -> store:<slug>
    redis_client.reset_memory_state()
    await storefront_pages_service.create_custom_page(
        db_session,
        partner,
        storefront_pages_service.CustomPageCreateRequest(
            slug="shipping-info", title="Shipping Info"
        ),
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    tags = await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
    assert "store:b3-writers-new" in tags

    # 3) External product create -> store:<slug>
    redis_client.reset_memory_state()
    await dropshipper_hybrid_service.create_external_product(
        db_session,
        partner,
        ExternalProductCreate(title="B3 Ext Widget", price=450, stock=5),
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    tags = await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
    assert "store:b3-writers-new" in tags
    assert store.id is not None


async def test_b3_flusher_batching_signing_retry_and_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    import httpx
    from pydantic import SecretStr

    from app.core.config import settings
    from app.services import storefront_revalidation

    redis_client.reset_memory_state()
    secret = "test-revalidate-hmac-secret-32chars"
    monkeypatch.setattr(
        settings, "frontend_revalidate_url", "https://example.test/api/internal/revalidate"
    )
    monkeypatch.setattr(settings, "frontend_revalidate_secret", SecretStr(secret))

    # 125 tags with default cap 100 -> cycle 1 sends 100 (leaves 25 pending), cycle 2 sends 25 (S2)
    tags_125 = [f"store:shop-{i:03d}" for i in range(125)]
    await redis_client.sadd_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY, tags_125)

    captured: list[tuple[list[str], str, str, str]] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        raw = request.content.decode("utf-8")
        body = json.loads(raw)
        ts = request.headers["X-Revalidate-Timestamp"]
        sig = request.headers["X-Revalidate-Signature"]
        captured.append((body["tags"], raw, ts, sig))
        return httpx.Response(200, json={"ok": True, "revalidated": body["tags"]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        res1 = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0
        )
        assert res1["sent"] == 100
        assert res1["batches"] == 1
        assert res1["remaining"] == 25
        still_pending = await redis_client.smembers_strings(
            storefront_revalidation.PENDING_EDGE_TAGS_KEY
        )
        assert len(still_pending) == 25

        res2 = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0
        )

    assert res2["sent"] == 25
    assert res2["batches"] == 1
    assert res2["remaining"] == 0
    assert [len(c[0]) for c in captured] == [100, 25]
    for _batch_tags, raw, ts, sig in captured:
        assert sig == storefront_revalidation.sign_revalidate_payload(secret, ts, raw)
    assert (
        await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == set()
    )

    # On 502 partial failure (S1/S2), succeeded tags are removed and failed tags stay pending
    await redis_client.sadd_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY, ["store:ok-tag", "store:retry-me"]
    )

    def _partial_fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502,
            json={
                "error": "revalidation_failed",
                "revalidated": 1,
                "failed": ["store:retry-me"],
                "tags": ["store:ok-tag"],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_partial_fail_handler)) as client:
        fail_res = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0
        )
    assert fail_res["sent"] == 1
    assert fail_res["failed"] == 1
    assert await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == {
        "store:retry-me"
    }

    # On request timeout (S2), tags stay pending
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_timeout_handler)) as client:
        to_res = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0, request_timeout=2.0
        )
    assert to_res["failed"] == 1
    assert await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == {
        "store:retry-me"
    }

    # Held Redis lock skips flush (simulate another worker holding the Redis lock)
    monkeypatch.setattr(redis_client, "acquire_job_lock", AsyncMock(return_value=(None, "locked")))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        locked_res = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0
        )
    assert locked_res["locked"] == 0
    assert locked_res["sent"] == 0


async def test_b4_public_quote_computes_server_side_price_after_price_change(
    db_session: AsyncSession,
) -> None:
    from app.schemas.dropshipper_store import (
        PublicStoreOrderItemInput,
        PublicStoreOrderQuoteRequest,
    )

    await dropship_subscription_service.ensure_default_plans(db_session)
    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="b4-quote-price-shop",
        email="b4-quote@example.com",
    )
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()

    ext = await dropshipper_hybrid_service.create_external_product(
        db_session,
        partner,
        ExternalProductCreate(title="Dynamic Priced Shirt", price=500, stock=10),
    )

    # Partner raises price from 500 -> 850; shopper quote MUST compute 850 from DB
    from app.schemas.dropshipper_hybrid import ExternalProductUpdate

    await dropshipper_hybrid_service.update_external_product(
        db_session, partner, ext.id, ExternalProductUpdate(price=850)
    )

    quote = await dropshipper_store_service.public_quote_order(
        db_session,
        store.slug,
        PublicStoreOrderQuoteRequest(
            delivery_zone="inside",
            items=[PublicStoreOrderItemInput(product_id=ext.id, quantity=2)],
        ),
    )
    assert quote.subtotal == 1700


async def test_c3_after_commit_plan_cache_invalidation_race_and_rollback(
    db_session: AsyncSession,
) -> None:
    from app.services import storefront_revalidation

    await dropship_subscription_service.ensure_default_plans(db_session)
    starter = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "starter")
    )
    business = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert starter is not None and business is not None

    srow = await db_session.get(DropshippingSettings, 1)
    if srow is None:
        srow = DropshippingSettings(id=1, launch_free_mode=False)
        db_session.add(srow)
    else:
        srow.launch_free_mode = False

    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="c3-race-shop",
        email="c3-race@example.com",
    )
    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=partner.id,
        plan_id=starter.id,
        billing_cycle=BillingCycle.MONTHLY.value,
        status=SubscriptionStatus.ACTIVE.value,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
    )
    db_session.add(sub)
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()

    store_id = store.id
    partner_id = partner.id
    business_id = business.id

    # Populate cache with Starter (allow_custom_domain=False)
    f0 = await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store_id, partner_id
    )
    assert f0.allow_custom_domain is False

    # Simulate write + mark_plan_changed BEFORE commit, then rollback -> cache untouched
    sub.plan_id = business_id
    storefront_revalidation.mark_plan_changed(db_session, dropshipper_id=partner_id)
    await db_session.rollback()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert await redis_client.get_json(f"store_plan_features:{store_id}") is not None

    # Re-fetch sub after rollback and simulate race: write + mark_plan_changed BEFORE commit
    sub_fresh = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == partner_id)
    )
    assert sub_fresh is not None
    sub_fresh.plan_id = business_id
    storefront_revalidation.mark_plan_changed(db_session, dropshipper_id=partner_id)
    # Cache still holds old Starter before commit
    still_old = await redis_client.get_json(f"store_plan_features:{store_id}")
    assert still_old is not None and still_old["allow_custom_domain"] is False

    # Now commit -> after_commit hook deletes cache -> next read sees Business!
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert await redis_client.get_json(f"store_plan_features:{store_id}") is None
    f_after = await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store_id, partner_id
    )
    assert f_after.allow_custom_domain is True


async def test_c3_admin_plan_and_settings_paths_invalidate_cache(
    db_session: AsyncSession,
) -> None:
    from app.schemas.dropshipper_subscription import AdminDropshipperPlanUpdate
    from app.schemas.dropshipping import DropshippingSettingsUpdate
    from app.services import dropshipping_service, storefront_revalidation

    await dropship_subscription_service.ensure_default_plans(db_session)
    starter = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "starter")
    )
    assert starter is not None
    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="c3-paths-shop",
        email="c3-paths@example.com",
    )
    admin = User(
        email="c3-admin@example.com",
        full_name="C3 Admin",
        password_hash=hash_password("admin-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    db_session.add(admin)
    await db_session.commit()

    # Warm cache
    await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    assert await redis_client.get_json(f"store_plan_features:{store.id}") is not None

    # 1) admin_update_plan invalidates all store_plan_features:* after commit
    await dropship_subscription_service.admin_update_plan(
        db_session,
        starter.id,
        AdminDropshipperPlanUpdate(max_external_products=7),
        actor=admin,
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert await redis_client.get_json(f"store_plan_features:{store.id}") is None

    # Re-warm cache
    await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    assert await redis_client.get_json(f"store_plan_features:{store.id}") is not None

    # 2) dropshipping_service.update_settings invalidates all store_plan_features:* after commit
    await dropshipping_service.update_settings(
        db_session, DropshippingSettingsUpdate(launch_free_mode=True), actor=admin
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert await redis_client.get_json(f"store_plan_features:{store.id}") is None


async def test_d1_readonly_order_hold_aligned_with_expiry_policy(
    db_session: AsyncSession,
) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    srow = await db_session.get(DropshippingSettings, 1)
    if srow is None:
        srow = DropshippingSettings(
            id=1, launch_free_mode=False, subscription_expiry_policy="hold_new_orders"
        )
        db_session.add(srow)
    else:
        srow.launch_free_mode = False
        srow.subscription_expiry_policy = "hold_new_orders"

    partner, _profile, _store = await _seed_partner_and_store(
        db_session,
        slug="d1-hold-shop",
        email="d1-hold@example.com",
    )
    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=partner.id,
        plan_id=growth.id,
        billing_cycle=BillingCycle.MONTHLY.value,
        status=SubscriptionStatus.EXPIRED.value,
        order_hold_active=True,
        current_period_start=now - timedelta(days=40),
        current_period_end=now - timedelta(days=10),
        grace_ends_at=now - timedelta(days=7),
    )
    db_session.add(sub)
    await db_session.commit()

    # Policy = hold_new_orders -> readonly reports order_hold_active=True
    eff_hold = await dropship_subscription_service.resolve_effective_plan_readonly(
        db_session, partner.id, now=now
    )
    assert eff_hold.order_hold_active is True

    # Policy = soft_downgrade -> readonly reports order_hold_active=False (matches full resolver!)
    srow.subscription_expiry_policy = "soft_downgrade"
    await db_session.commit()
    eff_soft = await dropship_subscription_service.resolve_effective_plan_readonly(
        db_session, partner.id, now=now
    )
    assert eff_soft.order_hold_active is False


async def test_b3_visibility_changes_enqueue_after_commit_purge(
    db_session: AsyncSession,
) -> None:
    from app.models.dropshipper_store import DropshipperStoreProduct
    from app.models.product import Product
    from app.models.review import ProductReview
    from app.schemas.review import AdminReviewUpdate
    from app.services import (
        dropship_admin_automation_service,
        dropshipping_service,
        review_service,
        storefront_revalidation,
    )

    await dropship_subscription_service.ensure_default_plans(db_session)
    partner, profile, store = await _seed_partner_and_store(
        db_session,
        slug="b3-vis-shop",
        email="b3-vis@example.com",
    )
    store.brand_config = {"shop_name": "B3 Vis Shop", "phone": "01700000101"}
    admin = User(
        email="b3-vis-admin@example.com",
        full_name="B3 Admin",
        password_hash=hash_password("admin-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    db_session.add(admin)
    prod = Product(
        title="B3 Reviewable Jacket",
        slug="b3-reviewable-jacket",
        price=1200,
        dropship_price=900,
        status="available",
        content={},
        allow_dropshipping=True,
        published=True,
    )
    db_session.add(prod)
    await db_session.flush()
    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=prod.id,
            selling_price=1200,
            is_active=True,
        )
    )
    rev = ProductReview(
        product_id=prod.id,
        user_id=partner.id,
        rating=5,
        headline="Great",
        comment="Nice quality",
        is_published=True,
    )
    db_session.add(rev)
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()

    # 1) unpublish_my_store -> enqueues store:<slug>
    redis_client.reset_memory_state()
    await dropshipper_store_service.unpublish_my_store(db_session, partner)
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )

    # 2) publish_my_store -> enqueues store:<slug>
    redis_client.reset_memory_state()
    await dropshipper_store_service.publish_my_store(db_session, partner)
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )

    # 3) admin_suspend_partner -> enqueues store:<slug> + clears plan cache
    redis_client.reset_memory_state()
    await dropship_subscription_service.get_cached_store_plan_features(
        db_session, store.id, partner.id
    )
    await dropshipping_service.admin_suspend_partner(db_session, profile.id, "Policy test", admin)
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )
    assert await redis_client.get_json(f"store_plan_features:{store.id}") is None

    # 4) admin_reactivate_partner -> enqueues store:<slug>
    redis_client.reset_memory_state()
    await dropshipping_service.admin_reactivate_partner(db_session, profile.id, admin)
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )

    # 5) admin_approve_partner -> enqueues store:<slug>
    redis_client.reset_memory_state()
    await dropshipping_service.admin_approve_partner(db_session, profile.id, admin)
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )

    # 6) update_admin_review -> enqueues store:<slug> and product:<slug>:<product_slug>
    redis_client.reset_memory_state()
    await review_service.update_admin_review(
        db_session, rev.id, AdminReviewUpdate(is_published=False), actor=admin
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    tags = await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
    assert "store:b3-vis-shop" in tags
    assert "product:b3-vis-shop:b3-reviewable-jacket" in tags

    # 7) evaluate_auto_suspend_risk -> enqueues store:<slug>
    srow = await db_session.get(DropshippingSettings, 1)
    if srow is None:
        srow = DropshippingSettings(
            id=1,
            auto_suspend_enabled=True,
            auto_suspend_min_orders=5,
            auto_suspend_max_rto_percent=50,
        )
        db_session.add(srow)
    else:
        srow.auto_suspend_enabled = True
        srow.auto_suspend_min_orders = 5
        srow.auto_suspend_max_rto_percent = 50
    profile.delivered_count = 1
    profile.returned_count = 9
    await db_session.commit()
    await storefront_revalidation.drain_pending_invalidation_tasks()

    redis_client.reset_memory_state()
    auto_res = await dropship_admin_automation_service.evaluate_auto_suspend_risk(
        db_session, actor=admin, dry_run=False
    )
    await storefront_revalidation.drain_pending_invalidation_tasks()
    assert profile.id in auto_res.suspended_partner_ids
    assert "store:b3-vis-shop" in await redis_client.smembers_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY
    )


async def test_s3_public_store_routing_lightweight_zero_writes(
    db_session: AsyncSession,
) -> None:
    from app.models.dropshipper_store import DropshipperStoreSlugRedirect
    from app.models.storefront_domain import CustomDomainStatus, StorefrontCustomDomain

    partner, _profile, store = await _seed_partner_and_store(
        db_session,
        slug="s3-routing-canonical",
        email="s3-routing@example.com",
    )
    db_session.add(
        DropshipperStoreSlugRedirect(
            store_id=store.id,
            slug="s3-routing-old",
        )
    )
    db_session.add(
        StorefrontCustomDomain(
            store_id=store.id,
            hostname="shop.s3example.com",
            status=CustomDomainStatus.ACTIVE.value,
            ssl_status="active",
            is_primary=True,
        )
    )
    await db_session.commit()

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
        r_cur = await dropshipper_store_service.public_get_store_routing(
            db_session, "s3-routing-canonical"
        )
        r_old = await dropshipper_store_service.public_get_store_routing(
            db_session, "s3-routing-old"
        )
    finally:
        event.remove(sync_engine, "before_cursor_execute", _on_sql)
        db_session.commit = orig_commit  # type: ignore[method-assign]

    write_prefixes = ("INSERT", "UPDATE", "DELETE")
    writes = [s for s in statements if s.upper().startswith(write_prefixes)]
    assert writes == [], f"Unexpected writes on routing GET: {writes}"
    assert commits == [], "Routing GET must never commit"
    assert r_cur.canonical_slug == "s3-routing-canonical"
    assert r_cur.redirect_slug is None
    assert r_cur.primary_custom_domain == "shop.s3example.com"
    assert not hasattr(r_cur, "is_published")
    assert r_old.canonical_slug == "s3-routing-canonical"
    assert r_old.redirect_slug == "s3-routing-canonical"
    assert r_old.primary_custom_domain == "shop.s3example.com"
    assert partner.id is not None

    # F2: unpublished, suspended, unknown, and old-slug-of-unpublished all raise identical 404
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError) as exc_unknown:
        await dropshipper_store_service.public_get_store_routing(db_session, "no-such-slug-xyz")

    store.is_published = False
    await db_session.commit()
    with pytest.raises(NotFoundError) as exc_unpub:
        await dropshipper_store_service.public_get_store_routing(db_session, "s3-routing-canonical")
    with pytest.raises(NotFoundError) as exc_old_unpub:
        await dropshipper_store_service.public_get_store_routing(db_session, "s3-routing-old")

    store.is_published = True
    _profile.status = DropshipperStatus.SUSPENDED.value
    await db_session.commit()
    with pytest.raises(NotFoundError) as exc_susp:
        await dropshipper_store_service.public_get_store_routing(db_session, "s3-routing-canonical")

    assert exc_unknown.value.message == exc_unpub.value.message
    assert exc_unknown.value.message == exc_old_unpub.value.message
    assert exc_unknown.value.message == exc_susp.value.message


async def test_f1_overlong_tag_hashing_and_4xx_dead_letter_and_f3_clamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import json

    import httpx
    from pydantic import SecretStr, ValidationError

    from app.core.config import Settings, settings
    from app.services import storefront_revalidation

    # F1: 249-char product tag -> hashed deterministically to <=200 chars
    long_store = "s" * 80
    long_product = "p" * 160
    tag = storefront_revalidation.build_product_tag(long_store, long_product)
    expected_digest = hashlib.sha1(long_product.encode("utf-8")).hexdigest()[:16]
    assert len(tag) <= 200
    assert tag == f"product:{long_store}:h:{expected_digest}"

    # Short product tag stays verbatim
    assert storefront_revalidation.build_product_tag("demo-shop", "heater-1") == (
        "product:demo-shop:heater-1"
    )

    # F3: Settings rejects >100 max tags per cycle
    with pytest.raises(ValidationError):
        Settings(edge_revalidate_max_tags_per_cycle=101)

    # F1: 4xx response moves chunk to dead-letter without retrying, allowing queue to move on
    redis_client.reset_memory_state()
    secret = "test-revalidate-hmac-secret-32chars"
    monkeypatch.setattr(
        settings, "frontend_revalidate_url", "https://example.test/api/internal/revalidate"
    )
    monkeypatch.setattr(settings, "frontend_revalidate_secret", SecretStr(secret))

    await redis_client.sadd_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY, ["store:bad-chunk"]
    )
    attempts = 0

    def _400_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(400, json={"error": "invalid"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_400_handler)) as client:
        dl_res = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=2
        )
    assert attempts == 1, "4xx must never be retried"
    assert dl_res["dead_lettered"] == 1
    assert dl_res["failed"] == 0
    assert (
        await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY) == set()
    )
    assert await redis_client.zmembers_strings(
        storefront_revalidation.DEAD_LETTER_EDGE_TAGS_KEY
    ) == {"store:bad-chunk"}

    # F3: runtime cycle cap clamps even if caller passes >100
    tags_120 = [f"store:clamp-{i:03d}" for i in range(120)]
    await redis_client.sadd_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY, tags_120)

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"revalidated": len(body["tags"]), "tags": body["tags"]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        clamp_res = await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0, max_tags_per_cycle=150
        )
    assert clamp_res["sent"] == 100
    assert clamp_res["remaining"] == 20


async def test_g1_narrow_4xx_dead_letter_and_retryable_401_404_429_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    import httpx
    from pydantic import SecretStr

    from app.core.config import settings
    from app.services import storefront_revalidation

    secret = "test-revalidate-hmac-secret-32chars"
    monkeypatch.setattr(
        settings, "frontend_revalidate_url", "https://example.test/api/internal/revalidate"
    )
    monkeypatch.setattr(settings, "frontend_revalidate_secret", SecretStr(secret))

    # 1) 400, 413, 422 -> dead-lettered and removed from pending queue
    for status_code in (400, 413, 422):
        redis_client.reset_memory_state()
        tag = f"store:perm-{status_code}"
        await redis_client.sadd_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY, [tag])

        def _perm_handler(_req: httpx.Request, code: int = status_code) -> httpx.Response:
            return httpx.Response(code, json={"error": "bad"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_perm_handler)) as client:
            res = await storefront_revalidation.flush_pending_edge_revalidations(
                http_client=client, max_retries=1
            )
        assert res["dead_lettered"] == 1
        assert (
            await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
            == set()
        )
        assert await redis_client.zmembers_strings(
            storefront_revalidation.DEAD_LETTER_EDGE_TAGS_KEY
        ) == {tag}

    # 2) 401, 404, 429 -> tags stay pending, nothing dead-lettered, retried next cycle
    for status_code in (401, 404, 429):
        redis_client.reset_memory_state()
        tag = f"store:retry-{status_code}"
        await redis_client.sadd_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY, [tag])

        def _retry_handler(_req: httpx.Request, code: int = status_code) -> httpx.Response:
            headers = {"Retry-After": "999"} if code == 429 else {}
            return httpx.Response(code, headers=headers, json={"error": "retryable"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_retry_handler)) as client:
            res = await storefront_revalidation.flush_pending_edge_revalidations(
                http_client=client, max_retries=0
            )
        assert res["dead_lettered"] == 0
        assert res["failed"] == 1
        assert await redis_client.smembers_strings(
            storefront_revalidation.PENDING_EDGE_TAGS_KEY
        ) == {tag}
        assert (
            await redis_client.zmembers_strings(storefront_revalidation.DEAD_LETTER_EDGE_TAGS_KEY)
            == set()
        )

        if status_code == 429:
            # Retry-After capped at 120s and next immediate cycle is skipped while window active
            ttl = await redis_client.key_ttl_seconds(storefront_revalidation.RETRY_AFTER_UNTIL_KEY)
            assert ttl is not None and 1 <= ttl <= 125
            async with httpx.AsyncClient(transport=httpx.MockTransport(_retry_handler)) as client:
                skipped = await storefront_revalidation.flush_pending_edge_revalidations(
                    http_client=client, max_retries=0
                )
            assert skipped.get("rate_limited") == 1
            assert skipped["sent"] == 0
            # Clearing retry-after lets the next cycle flush cleanly
            await redis_client.delete_key(storefront_revalidation.RETRY_AFTER_UNTIL_KEY)

        def _ok_next(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"revalidated": len(body["tags"])})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_next)) as client:
            ok_res = await storefront_revalidation.flush_pending_edge_revalidations(
                http_client=client, max_retries=0
            )
        assert ok_res["sent"] == 1
        assert (
            await redis_client.smembers_strings(storefront_revalidation.PENDING_EDGE_TAGS_KEY)
            == set()
        )


async def test_g2_dead_letter_ttl_and_oldest_first_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from pydantic import SecretStr

    from app.core.config import settings
    from app.services import storefront_revalidation

    redis_client.reset_memory_state()
    secret = "test-revalidate-hmac-secret-32chars"
    monkeypatch.setattr(
        settings, "frontend_revalidate_url", "https://example.test/api/internal/revalidate"
    )
    monkeypatch.setattr(settings, "frontend_revalidate_secret", SecretStr(secret))

    def _400(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "bad"})

    # Push 8 tags in 2 cycles with dead_letter_max_members=5 -> size stays <=5 and TTL is set
    await redis_client.sadd_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY, ["store:dl-0", "store:dl-1", "store:dl-2"]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_400)) as client:
        await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0, dead_letter_max_members=5
        )
    ttl = await redis_client.key_ttl_seconds(storefront_revalidation.DEAD_LETTER_EDGE_TAGS_KEY)
    assert ttl is not None and ttl > 6 * 24 * 3600

    await redis_client.sadd_strings(
        storefront_revalidation.PENDING_EDGE_TAGS_KEY,
        ["store:dl-3", "store:dl-4", "store:dl-5", "store:dl-6", "store:dl-7"],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_400)) as client:
        await storefront_revalidation.flush_pending_edge_revalidations(
            http_client=client, max_retries=0, dead_letter_max_members=5
        )
    members = await redis_client.zmembers_strings(storefront_revalidation.DEAD_LETTER_EDGE_TAGS_KEY)
    assert len(members) == 5
    # Oldest batch (dl-0, dl-1, dl-2) was trimmed first
    assert {"store:dl-0", "store:dl-1", "store:dl-2"}.isdisjoint(members)


async def test_g4_shared_edge_tag_test_vector() -> None:
    from app.services import storefront_revalidation

    # Shared fixed vector mirrored identically in frontend tests/qa-phase4-scale.test.ts
    vectors: list[tuple[str, str, str, str]] = [
        ("product", "Demo-Shop", "Heater-1", "product:demo-shop:Heater-1"),
        (
            "product",
            "s" * 80,
            "p" * 160,
            f"product:{'s' * 80}:h:84df74942c731045",
        ),
        (
            "product",
            "x" * 85,
            "y" * 120,
            "product:h:309d21ed65c4b079:h:24c4850aaa7a3f04",
        ),
        (
            "product",
            "MixedCase-Shop",
            "Winter-Jacket-2026",
            "product:mixedcase-shop:Winter-Jacket-2026",
        ),
        (
            "product",
            "bangla-shop",
            "রুম-হিটার-" + "ক" * 190,
            "product:bangla-shop:h:385101be94e8b032",
        ),
        (
            "product",
            "emoji-shop",
            "🔥" * 180,
            "product:emoji-shop:" + "🔥" * 180,
        ),
        (
            "product",
            "emoji-shop",
            "🔥" * 190,
            "product:emoji-shop:h:bfce0f4da6e01eae",
        ),
        ("store", "My-Shop", "", "store:my-shop"),
        ("store", "z" * 205, "", "store:h:a666c3c6bf3753e1"),
    ]
    for kind, store_slug, prod_slug, expected in vectors:
        actual = (
            storefront_revalidation.build_store_tag(store_slug)
            if kind == "store"
            else storefront_revalidation.build_product_tag(store_slug, prod_slug)
        )
        assert actual == expected
        assert len(actual) <= 200
