"""Phase 15 QA tests: XSS/sanitization fuzzing, cross-tenant isolation, zero leakage & E2E."""

from __future__ import annotations

import json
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
from app.models.user import User, UserRole
from app.services import storefront_section_registry as reg
from app.services.cf_saas_provider import MockCustomHostnameProvider


async def _seed_partner(
    db: AsyncSession,
    *,
    plan_slug: str,
    is_business: bool,
    slug: str,
) -> tuple[User, DropshipperStore]:
    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == plan_slug))
    if plan is None:
        plan = DropshipperPlan(
            slug=plan_slug,
            name=plan_slug.title(),
            name_bn=plan_slug.title(),
            monthly_price=1499 if is_business else 0,
            yearly_price=14990 if is_business else 0,
            allow_custom_domain=is_business,
            allow_multi_page_templates=is_business,
            max_custom_pages=10 if is_business else 0,
            max_sections_per_page=20 if is_business else 12,
            max_published_versions=10,
            is_active=True,
        )
        db.add(plan)
        await db.flush()
    else:
        plan.allow_custom_domain = is_business
        plan.allow_multi_page_templates = is_business
        plan.max_custom_pages = 10 if is_business else 0

    email = f"p15-{slug}-{uuid.uuid4().hex[:6]}@example.com"
    user = User(
        email=email,
        password_hash=hash_password("StrongPass123!"),
        full_name=f"Partner {slug}",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED,
        shop_name=f"Shop {slug}",
        shop_slug=slug,
        shop_phone="01712345678",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        meta_capi_token="super-secret-capi-token-never-leak",
    )
    db.add(store)

    now = datetime.now(UTC)
    db.add(
        DropshipperSubscription(
            dropshipper_id=user.id,
            plan_id=plan.id,
            status=SubscriptionStatus.ACTIVE,
            billing_cycle=BillingCycle.MONTHLY,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db.commit()
    return user, store


async def _login(client: AsyncClient, email: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": "StrongPass123!"},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_security_sanitization_xss_fuzz_vectors() -> None:
    """Rich text sanitizer strips scripts, event handlers, SVGs, iframes & javascript: URIs."""
    vectors = [
        '<script>alert("xss")</script><p>Safe text</p>',
        '<img src="x" onerror="alert(1)"><b>Bold</b>',
        '<svg onload="alert(1)"><circle r="10"/></svg><p>OK</p>',
        '<iframe srcdoc="<script>alert(1)</script>"></iframe>',
        '<a href="javascript:alert(1)">Click</a>',
        '<a href="data:text/html,<script>alert(1)</script>">Bad</a>',
        '<p onclick="evil()">Hello</p>',
    ]
    for raw in vectors:
        cleaned = reg.sanitize_rich_text_html(raw)
        lowered = cleaned.lower()
        assert "<script" not in lowered, f"Script survived: {cleaned}"
        assert "onerror" not in lowered, f"onerror survived: {cleaned}"
        assert "onload" not in lowered, f"onload survived: {cleaned}"
        assert "onclick" not in lowered, f"onclick survived: {cleaned}"
        assert "<svg" not in lowered, f"svg survived: {cleaned}"
        assert "<iframe" not in lowered, f"iframe survived: {cleaned}"
        assert "javascript:" not in lowered, f"javascript: survived: {cleaned}"
        assert "data:text/html" not in lowered, f"data: survived: {cleaned}"


@pytest.mark.asyncio
async def test_security_cross_tenant_isolation_and_zero_internal_leakage(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    slug_a = f"qa-a-{uuid.uuid4().hex[:6]}"
    slug_b = f"qa-b-{uuid.uuid4().hex[:6]}"
    user_a, _store_a = await _seed_partner(
        db_session, plan_slug="business", is_business=True, slug=slug_a
    )
    user_b, _store_b = await _seed_partner(
        db_session, plan_slug="business", is_business=True, slug=slug_b
    )

    headers_a = await _login(client, user_a.email)
    headers_b = await _login(client, user_b.email)

    # Partner B publishes a version and adds a custom domain
    pub_b = await client.post(
        "/api/v1/dropshipper/store/builder/publish",
        headers=headers_b,
        json={"note": "Partner B v1"},
    )
    assert pub_b.status_code == 200
    version_b_id = pub_b.json()["id"]

    dom_b = await client.post(
        "/api/v1/dropshipper/store/domains",
        headers=headers_b,
        json={"hostname": f"shop.{uuid.uuid4().hex[:6]}b.com"},
    )
    assert dom_b.status_code == 200
    dom_b_id = dom_b.json()["id"]

    # Partner A CANNOT restore Partner B's version
    cross_restore = await client.post(
        f"/api/v1/dropshipper/store/builder/versions/{version_b_id}/restore",
        headers=headers_a,
    )
    assert cross_restore.status_code in {403, 404}

    # Partner A CANNOT check, set primary, or delete Partner B's domain
    for method, path in [
        ("POST", f"/api/v1/dropshipper/store/domains/{dom_b_id}/check"),
        ("POST", f"/api/v1/dropshipper/store/domains/{dom_b_id}/primary"),
        ("DELETE", f"/api/v1/dropshipper/store/domains/{dom_b_id}"),
    ]:
        res = await client.request(method, path, headers=headers_a)
        assert res.status_code == 404, f"Expected 404 for cross-tenant {method} {path}"

    # Public storefront response leaks zero internal secrets & sets cache headers
    pub = await client.get(f"/api/v1/public/stores/{slug_b}")
    assert pub.status_code == 200
    assert pub.headers.get("cache-control") == "private, no-store"
    assert "s-maxage" not in pub.headers.get("cache-control", "")
    assert pub.headers.get("cdn-cache-control") == "no-store"
    assert pub.headers.get("etag")
    raw_text = json.dumps(pub.json())
    assert "super-secret-capi-token-never-leak" not in raw_text
    assert "meta_capi_token" not in raw_text
    assert "wholesale_price" not in raw_text
    assert "password_hash" not in raw_text

    # Draft preview MUST NEVER be cached
    tok = (
        await client.post("/api/v1/dropshipper/store/builder/preview-token", headers=headers_b)
    ).json()["token"]
    prev = await client.get(f"/api/v1/public/stores/{slug_b}/draft-preview?token={tok}")
    assert prev.status_code == 200
    assert "no-store" in prev.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_e2e_storefront_journey_business_and_starter(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    MockCustomHostnameProvider.reset()
    biz_slug = f"e2e-biz-{uuid.uuid4().hex[:6]}"
    starter_slug = f"e2e-str-{uuid.uuid4().hex[:6]}"
    biz_user, _ = await _seed_partner(
        db_session, plan_slug="business", is_business=True, slug=biz_slug
    )
    starter_user, _ = await _seed_partner(
        db_session, plan_slug="starter", is_business=False, slug=starter_slug
    )

    biz_h = await _login(client, biz_user.email)
    str_h = await _login(client, starter_user.email)

    # 1. Starter blocked on premium template, custom page, and custom domain
    assert (
        await client.post(
            "/api/v1/dropshipper/store/builder/apply-template",
            headers=str_h,
            json={"template_key": "mega_store"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/dropshipper/store/builder/pages",
            headers=str_h,
            json={"slug": "promo", "title": "Promo"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/dropshipper/store/domains",
            headers=str_h,
            json={"hostname": "shop.starter-blocked.com"},
        )
    ).status_code == 403

    # 2. Business applies premium template, saves with concurrency check, publishes, restores
    applied = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        headers=biz_h,
        json={"template_key": "mega_store"},
    )
    assert applied.status_code == 200
    draft = applied.json()

    # Stale expected_updated_at triggers 409 Conflict (two-tab overwrite protection)
    pages_payload = [{k: v for k, v in p.items() if k != "id"} for p in draft["pages"]]
    stale_save = await client.put(
        "/api/v1/dropshipper/store/builder/draft",
        headers=biz_h,
        json={
            "style_tokens": draft["style_tokens"],
            "header_config": draft["header_config"],
            "footer_config": draft["footer_config"],
            "menus_config": draft["menus_config"],
            "pages": pages_payload,
            "expected_updated_at": "2020-01-01T00:00:00Z",
        },
    )
    assert stale_save.status_code == 409

    # Publish v1
    v1 = await client.post(
        "/api/v1/dropshipper/store/builder/publish",
        headers=biz_h,
        json={"note": "First launch"},
    )
    assert v1.status_code == 200

    # Add custom page
    cp = await client.post(
        "/api/v1/dropshipper/store/builder/pages",
        headers=biz_h,
        json={"slug": "eid-sale", "title": "Eid Sale"},
    )
    assert cp.status_code == 200

    # Publish v2 and restore v1
    v2 = await client.post(
        "/api/v1/dropshipper/store/builder/publish",
        headers=biz_h,
        json={"note": "With Eid Sale"},
    )
    assert v2.status_code == 200
    restored = await client.post(
        f"/api/v1/dropshipper/store/builder/versions/{v1.json()['id']}/restore",
        headers=biz_h,
    )
    assert restored.status_code == 200

    # 3. Business custom domain flow with mock provider
    host = f"e2e.{uuid.uuid4().hex[:6]}.com"
    dom = (
        await client.post(
            "/api/v1/dropshipper/store/domains",
            headers=biz_h,
            json={"hostname": host},
        )
    ).json()
    await client.post(f"/api/v1/dropshipper/store/domains/{dom['id']}/check", headers=biz_h)
    live = await client.post(f"/api/v1/dropshipper/store/domains/{dom['id']}/check", headers=biz_h)
    assert live.status_code == 200
    assert live.json()["status"] == "active"

    resolved = await client.get(f"/api/v1/public/stores/resolve-host?host={host}")
    assert resolved.status_code == 200
    assert resolved.json()["slug"] == biz_slug
