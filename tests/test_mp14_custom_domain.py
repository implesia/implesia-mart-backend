"""Phase 14 tests: Business custom domains, mock provider, sync job, grace & host lookup."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import (
    BillingCycle,
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.storefront_domain import (
    CustomDomainStatus,
    StorefrontCustomDomain,
)
from app.models.user import User, UserRole
from app.services import storefront_domain_service as domain_svc
from app.services import storefront_grace_service as grace_svc
from app.services.cf_saas_provider import MockCustomHostnameProvider


async def _login_partner(client: AsyncClient, email: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": "StrongPass123!"},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _seed_partner_with_plan(
    db: AsyncSession,
    *,
    plan_slug: str,
    allow_custom_domain: bool,
    store_slug: str,
) -> tuple[User, DropshipperStore, DropshipperSubscription]:
    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == plan_slug))
    if plan is None:
        plan = DropshipperPlan(
            slug=plan_slug,
            name=plan_slug.title(),
            name_bn=plan_slug.title(),
            monthly_price=1499 if plan_slug == "business" else 0,
            yearly_price=14990 if plan_slug == "business" else 0,
            allow_custom_domain=allow_custom_domain,
            allow_multi_page_templates=allow_custom_domain,
            is_active=True,
        )
        db.add(plan)
        await db.flush()
    else:
        plan.allow_custom_domain = allow_custom_domain
        plan.allow_multi_page_templates = allow_custom_domain

    user = User(
        email=f"p14-{store_slug}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash=hash_password("StrongPass123!"),
        full_name="Partner User",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED,
        shop_name=f"Shop {store_slug}",
        shop_slug=store_slug,
        shop_phone="01711000111",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=store_slug,
        is_published=True,
    )
    db.add(store)

    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=user.id,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        billing_cycle=BillingCycle.MONTHLY,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
    )
    db.add(sub)
    await db.commit()
    return user, store, sub


@pytest.mark.asyncio
async def test_non_business_plan_rejected_by_domain_api(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    starter_user, _store, _sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="starter",
        allow_custom_domain=False,
        store_slug=f"starter-dom-{uuid.uuid4().hex[:6]}",
    )

    headers = await _login_partner(client, starter_user.email)
    res_list = await client.get(
        "/api/v1/dropshipper/store/domains",
        headers=headers,
    )
    assert res_list.status_code == 403

    res_add = await client.post(
        "/api/v1/dropshipper/store/domains",
        headers=headers,
        json={"hostname": "shop.starterbrand.com"},
    )
    assert res_add.status_code == 403


@pytest.mark.asyncio
async def test_hostname_validation_rules_and_apex_warning(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    biz_user, _store, _sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="business",
        allow_custom_domain=True,
        store_slug=f"biz-val-{uuid.uuid4().hex[:6]}",
    )
    headers = await _login_partner(client, biz_user.email)

    for bad in [
        "192.168.1.1",
        "https://shop.example.com",
        "shop.example.com/path",
        "implesiamart.com",
        "sub.implesiamart.com",
        "shop.implesia.com",
        "localhost",
        "myshop.local",
        "bad_host.com",
    ]:
        res = await client.post(
            "/api/v1/dropshipper/store/domains",
            headers=headers,
            json={"hostname": bad},
        )
        assert res.status_code == 422, f"Expected 422 for {bad}, got {res.status_code}"

    # Apex domain is allowed with a clear warning/recommendation
    apex_host = f"apexbrand-{uuid.uuid4().hex[:6]}.com"
    res_apex = await client.post(
        "/api/v1/dropshipper/store/domains",
        headers=headers,
        json={"hostname": apex_host.upper()},
    )
    assert res_apex.status_code == 200, res_apex.text
    body = res_apex.json()
    assert body["hostname"] == apex_host
    assert body["is_apex"] is True
    assert body["apex_warning"] is not None
    assert "www." in body["apex_warning"]
    assert any(r["type"] == "CNAME" for r in body["validation_records"])


@pytest.mark.asyncio
async def test_full_mock_domain_lifecycle_and_public_host_lookup(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    slug = f"biz-live-{uuid.uuid4().hex[:6]}"
    biz_user, _store, _sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="business",
        allow_custom_domain=True,
        store_slug=slug,
    )
    headers = await _login_partner(client, biz_user.email)
    host1 = f"shop.{uuid.uuid4().hex[:6]}brand.com"
    host2 = f"www.{uuid.uuid4().hex[:6]}brand.com"

    # 1. Add host1 -> pending_dns
    add1 = await client.post(
        "/api/v1/dropshipper/store/domains",
        headers=headers,
        json={"hostname": host1},
    )
    assert add1.status_code == 200
    d1 = add1.json()
    assert d1["status"] == "pending_dns"
    assert d1["is_primary"] is False
    assert d1["is_apex"] is False
    assert len(d1["validation_records"]) >= 1

    # Duplicate rejected (409)
    dup = await client.post(
        "/api/v1/dropshipper/store/domains",
        headers=headers,
        json={"hostname": host1},
    )
    assert dup.status_code == 409

    # Not yet active -> resolve-host returns 404
    res_404 = await client.get(f"/api/v1/public/stores/resolve-host?host={host1}")
    assert res_404.status_code == 404

    # Cannot set primary while pending
    premature_primary = await client.post(
        f"/api/v1/dropshipper/store/domains/{d1['id']}/primary",
        headers=headers,
    )
    assert premature_primary.status_code == 422

    # 2. 1st check -> verifying / initializing
    chk1 = await client.post(
        f"/api/v1/dropshipper/store/domains/{d1['id']}/check",
        headers=headers,
    )
    assert chk1.status_code == 200
    assert chk1.json()["status"] == "verifying"
    assert chk1.json()["ssl_status"] == "initializing"

    # 3. 2nd check -> active / active, auto-primary
    chk2 = await client.post(
        f"/api/v1/dropshipper/store/domains/{d1['id']}/check",
        headers=headers,
    )
    assert chk2.status_code == 200
    assert chk2.json()["status"] == "active"
    assert chk2.json()["ssl_status"] == "active"
    assert chk2.json()["is_primary"] is True

    # Public host lookup works and sets cache headers without leaking internal IDs
    resolved = await client.get(f"/api/v1/public/stores/resolve-host?host={host1}")
    assert resolved.status_code == 200
    assert "max-age=60" in resolved.headers.get("cache-control", "")
    assert resolved.json() == {
        "host": host1,
        "slug": slug,
        "status": "active",
        "fallback_path": f"/s/{slug}",
    }

    # Public storefront endpoint exposes primary_custom_domain
    pub_store = await client.get(f"/api/v1/public/stores/{slug}")
    assert pub_store.status_code == 200
    assert pub_store.json()["primary_custom_domain"] == host1

    # 4. Add second domain, activate it, switch primary
    d2 = (
        await client.post(
            "/api/v1/dropshipper/store/domains",
            headers=headers,
            json={"hostname": host2},
        )
    ).json()
    await client.post(f"/api/v1/dropshipper/store/domains/{d2['id']}/check", headers=headers)
    chk2_d2 = await client.post(
        f"/api/v1/dropshipper/store/domains/{d2['id']}/check", headers=headers
    )
    assert chk2_d2.json()["status"] == "active"
    assert chk2_d2.json()["is_primary"] is False

    set_prim = await client.post(
        f"/api/v1/dropshipper/store/domains/{d2['id']}/primary",
        headers=headers,
    )
    assert set_prim.status_code == 200
    assert set_prim.json()["is_primary"] is True

    # 5. Remove primary host2 -> host1 is auto-promoted back to primary
    rm = await client.delete(
        f"/api/v1/dropshipper/store/domains/{d2['id']}",
        headers=headers,
    )
    assert rm.status_code == 200
    assert rm.json() == {"removed": True}

    res_removed = await client.get(f"/api/v1/public/stores/resolve-host?host={host2}")
    assert res_removed.status_code == 404

    listed = (await client.get("/api/v1/dropshipper/store/domains", headers=headers)).json()
    assert len(listed) == 1
    assert listed[0]["hostname"] == host1
    assert listed[0]["is_primary"] is True


@pytest.mark.asyncio
async def test_sync_job_activates_fails_and_cleans_abandoned_pending(
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    biz_user, _store, _sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="business",
        allow_custom_domain=True,
        store_slug=f"biz-sync-{uuid.uuid4().hex[:6]}",
    )

    good = await domain_svc.add_partner_domain(
        db_session,
        biz_user,
        domain_svc.CustomDomainCreateRequest(hostname=f"sync.{uuid.uuid4().hex[:6]}.com"),
    )
    bad = await domain_svc.add_partner_domain(
        db_session,
        biz_user,
        domain_svc.CustomDomainCreateRequest(hostname=f"fail.{uuid.uuid4().hex[:6]}.com"),
    )
    stale = await domain_svc.add_partner_domain(
        db_session,
        biz_user,
        domain_svc.CustomDomainCreateRequest(hostname=f"stale.{uuid.uuid4().hex[:6]}.com"),
    )

    # Backdate stale domain beyond 14-day retention
    stale_row = await db_session.get(StorefrontCustomDomain, stale.id)
    assert stale_row is not None
    stale_row.created_at = datetime.now(UTC) - timedelta(days=20)
    await db_session.commit()

    # 1st sync: good -> verifying, bad -> failed, stale -> removed
    c1 = await domain_svc.run_custom_domain_sync(db_session)
    assert c1["still_pending"] >= 1
    assert c1["failed"] >= 1
    assert c1["cleaned_up"] >= 1

    # 2nd sync: good -> active
    c2 = await domain_svc.run_custom_domain_sync(db_session)
    assert c2["activated"] >= 1

    # 3rd sync: idempotent (no pending rows left for these)
    db_session.expire_all()
    good_row = await db_session.get(StorefrontCustomDomain, good.id)
    bad_row = await db_session.get(StorefrontCustomDomain, bad.id)
    stale_row_after = await db_session.get(StorefrontCustomDomain, stale.id)
    assert good_row is not None and good_row.status == CustomDomainStatus.ACTIVE.value
    assert bad_row is not None and bad_row.status == CustomDomainStatus.FAILED.value
    assert bad_row.last_error
    assert stale_row_after is not None
    assert stale_row_after.status == CustomDomainStatus.REMOVED.value


@pytest.mark.asyncio
async def test_downgrade_grace_suspends_and_reupgrade_reactivates_custom_domain(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    slug = f"biz-grace-{uuid.uuid4().hex[:6]}"
    biz_user, store, sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="business",
        allow_custom_domain=True,
        store_slug=slug,
    )
    host = f"grace.{uuid.uuid4().hex[:6]}.com"
    dom = await domain_svc.add_partner_domain(
        db_session,
        biz_user,
        domain_svc.CustomDomainCreateRequest(hostname=host),
    )
    await domain_svc.check_partner_domain_now(db_session, biz_user, dom.id)
    dom_live = await domain_svc.check_partner_domain_now(db_session, biz_user, dom.id)
    assert dom_live.status == "active"

    # Downgrade partner to Starter
    starter_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "starter")
    )
    if starter_plan is None:
        starter_plan = DropshipperPlan(
            slug="starter",
            name="Starter",
            name_bn="স্টার্টার",
            monthly_price=0,
            yearly_price=0,
            allow_custom_domain=False,
            is_active=True,
        )
        db_session.add(starter_plan)
        await db_session.flush()
    biz_plan_id = sub.plan_id
    store_id = store.id
    sub_id = sub.id
    sub.plan_id = starter_plan.id
    await db_session.commit()
    db_session.expire_all()
    store_refreshed = await db_session.get(DropshipperStore, store_id)
    assert store_refreshed is not None

    # Day 0: grace starts, custom domain still active
    t0 = datetime.now(UTC)
    r0 = await grace_svc.evaluate_store_premium_grace(db_session, store_refreshed, now=t0)
    await db_session.commit()
    assert r0["action"] == "grace_started"
    res_day0 = await client.get(f"/api/v1/public/stores/resolve-host?host={host}")
    assert res_day0.json()["status"] == "active"

    # Day 8: grace expires -> custom domain suspended (record kept, friendly moved response)
    r_exp = await grace_svc.evaluate_store_premium_grace(
        db_session, store_refreshed, now=t0 + timedelta(days=8)
    )
    await db_session.commit()
    assert r_exp["action"] == "downgraded_to_free"
    assert r_exp["suspended_domains"] == 1

    res_susp = await client.get(f"/api/v1/public/stores/resolve-host?host={host}")
    assert res_susp.status_code == 200
    assert res_susp.json()["status"] == "suspended"
    assert res_susp.json()["fallback_path"] == f"/s/{slug}"

    pub_after_susp = await client.get(f"/api/v1/public/stores/{slug}")
    assert pub_after_susp.status_code == 200
    assert pub_after_susp.json()["primary_custom_domain"] is None

    # Re-upgrade to Business -> custom domain reactivated automatically!
    sub_refreshed = await db_session.get(DropshipperSubscription, sub_id)
    assert sub_refreshed is not None
    sub_refreshed.plan_id = biz_plan_id
    await db_session.commit()
    db_session.expire_all()
    store_refreshed = await db_session.get(DropshipperStore, store_id)
    assert store_refreshed is not None
    r_up = await grace_svc.evaluate_store_premium_grace(
        db_session, store_refreshed, now=t0 + timedelta(days=9)
    )
    await db_session.commit()
    assert r_up["action"] == "restored"
    assert r_up["reactivated_domains"] == 1

    res_back = await client.get(f"/api/v1/public/stores/resolve-host?host={host}")
    assert res_back.status_code == 200
    assert res_back.json()["status"] == "active"


@pytest.mark.asyncio
async def test_admin_can_manage_partner_custom_domains(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    slug = f"adm-dom-{uuid.uuid4().hex[:6]}"
    partner_user, store, _sub = await _seed_partner_with_plan(
        db_session,
        plan_slug="starter",
        allow_custom_domain=False,
        store_slug=slug,
    )

    admin_email = f"admin-p14-{uuid.uuid4().hex[:6]}@example.com"
    partner_email = partner_user.email
    profile_id = str(store.profile_id)
    admin = User(
        email=admin_email,
        password_hash=hash_password("StrongPass123!"),
        full_name="Super Admin",
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    db_session.add(admin)
    await db_session.commit()

    # Non-admin partner cannot access admin domain endpoints
    partner_headers = await _login_partner(client, partner_email)
    denied = await client.get(
        f"/api/v1/admin/dropshippers/{profile_id}/domains",
        headers=partner_headers,
    )
    assert denied.status_code == 403

    # Login as admin
    admin_login = await client.post(
        "/api/v1/auth/login",
        json={"email": admin_email, "password": "StrongPass123!"},
    )
    assert admin_login.status_code == 200, admin_login.text
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    host = f"adminshop.{uuid.uuid4().hex[:6]}.com"

    # Without override_plan, Starter partner is rejected
    no_override = await client.post(
        f"/api/v1/admin/dropshippers/{profile_id}/domains",
        headers=admin_headers,
        json={"hostname": host, "override_plan": False},
    )
    assert no_override.status_code == 403

    # With override_plan=True, admin adds domain for partner and gets DNS records
    added = await client.post(
        f"/api/v1/admin/dropshippers/{profile_id}/domains",
        headers=admin_headers,
        json={"hostname": host, "override_plan": True},
    )
    assert added.status_code == 200, added.text
    dom = added.json()
    assert dom["hostname"] == host
    assert len(dom["validation_records"]) >= 1

    # Admin checks twice -> becomes active & primary
    await client.post(
        f"/api/v1/admin/dropshippers/{profile_id}/domains/{dom['id']}/check",
        headers=admin_headers,
    )
    live = await client.post(
        f"/api/v1/admin/dropshippers/{profile_id}/domains/{dom['id']}/check",
        headers=admin_headers,
    )
    assert live.status_code == 200
    assert live.json()["status"] == "active"
    assert live.json()["is_primary"] is True

    # Admin lists and removes
    listed = await client.get(
        f"/api/v1/admin/dropshippers/{profile_id}/domains",
        headers=admin_headers,
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    removed = await client.delete(
        f"/api/v1/admin/dropshippers/{profile_id}/domains/{dom['id']}",
        headers=admin_headers,
    )
    assert removed.status_code == 200
    assert removed.json() == {"removed": True}

