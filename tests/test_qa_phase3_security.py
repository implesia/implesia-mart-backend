"""QA Fix Phase 3: Security & abuse hardening tests (A-06..B-12, Support Chat, Migration 0150)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.core.security import hash_password
from app.models.audit_event import AuditAction, AuditEvent
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreSlugRedirect
from app.models.dropshipper_subscription import (
    BillingCycle,
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    PlanPaymentStatus,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    PayoutMethod,
    TopupRequestStatus,
)
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderOrigin, OrderSource
from app.models.user import User, UserRole
from app.schemas.communication import ConversationCreateRequest
from app.schemas.dropshipper_hybrid import (
    ExternalProductCreate,
    PublicIncompleteCheckoutRequest,
)
from app.schemas.dropshipper_store import (
    DropshipperStoreUpdate,
    PublicStoreOrderCreateRequest,
    PublicStoreOrderItemInput,
    StoreBrandConfig,
    StoreHeroConfig,
)
from app.schemas.dropshipper_subscription import ManualPlanPaymentCreateRequest
from app.schemas.dropshipping import (
    DropshipperApplyRequest,
    DropshipperTopupCreateRequest,
)
from app.services import (
    communication_service,
    dropship_order_service,
    dropship_subscription_service,
    dropship_wallet_service,
    dropshipper_hybrid_service,
    dropshipper_portal_ux_service,
    dropshipper_store_service,
    dropshipping_service,
    telegram_notify,
    user_service,
)


def test_a06_a07_href_social_and_size_validation() -> None:
    # A-07: hero cta_href rejects unsafe schemes
    for bad in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "vbscript:x"):
        with pytest.raises(ValidationError):
            StoreHeroConfig(cta_href=bad)
    ok_hero = StoreHeroConfig(cta_href="#products")
    assert ok_hero.cta_href == "#products"

    # A-07: social URLs reject javascript: and bare non-URLs (never prefix https://)
    for bad_social in ("javascript:alert(1)", "facebook.com/no-scheme", "data:text/plain,hi"):
        with pytest.raises(ValidationError):
            StoreBrandConfig(facebook_url=bad_social)
    ok_brand = StoreBrandConfig(facebook_url="https://facebook.com/myshop")
    assert ok_brand.facebook_url == "https://facebook.com/myshop"

    # A-06: navbar_config rejects javascript: href and >10 links; strips unknown keys
    with pytest.raises(ValidationError):
        DropshipperStoreUpdate(
            navbar_config={"links": [{"label": "Click", "href": "javascript:alert(1)"}]}  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        DropshipperStoreUpdate(
            navbar_config={  # type: ignore[arg-type]
                "links": [{"label": f"L{i}", "href": f"/p{i}"} for i in range(11)]
            }
        )
    # Unknown keys ignored (backward compatible, no 422)
    upd = DropshipperStoreUpdate(
        navbar_config={  # type: ignore[arg-type]
            "links": [{"label": "Shop", "href": "/products", "legacy_extra": 123}],
            "unknown_flag": True,
        }
    )
    assert upd.navbar_config is not None
    assert len(upd.navbar_config.links) == 1
    assert "unknown_flag" not in upd.navbar_config.model_dump()

    # A-06: 64 KB cap rejected
    with pytest.raises(ValidationError):
        DropshipperStoreUpdate(pages_config={"about": "A" * 70_000})  # type: ignore[arg-type]


async def test_a06_a07_a21_sanitize_legacy_rows_on_read_without_rewriting_db(
    db_session: AsyncSession,
) -> None:
    partner = User(
        email="legacy-san@example.com",
        full_name="Legacy Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Legacy Shop",
        shop_slug="legacy-san-shop",
        shop_phone="01700000101",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="legacy-san-shop",
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": "Legacy Shop", "facebook_url": "javascript:alert(1)"},
        hero_config={"title": "Hi", "cta_href": "javascript:alert(1)"},
        navbar_config={
            "links": [
                {"label": "Safe", "href": "#products"},
                {"label": "Evil", "href": "javascript:alert(1)"},
            ]
        },
    )
    db_session.add(store)
    await db_session.flush()
    ext = DropshipperExternalProduct(
        dropshipper_id=partner.id,
        store_id=store.id,
        title="Legacy Item",
        slug="legacy-item",
        description="<script>alert(1)</script>Clean desc",
        price=500,
        stock=5,
        variants_json=[{"name": "<b>Size</b>", "values": ["<i>M</i>", "L"]}],
        is_active=True,
    )
    db_session.add(ext)
    await db_session.commit()

    # Public read sanitizes without crashing or mutating DB
    pub = await dropshipper_store_service.public_get_store(db_session, "legacy-san-shop")
    assert pub.brand_config.facebook_url == ""
    assert pub.hero_config.cta_href == "#products"
    assert pub.navbar_config is not None
    assert len(pub.navbar_config["links"]) == 1
    assert pub.navbar_config["links"][0]["label"] == "Safe"

    # A-21 write & read sanitization
    payload = ExternalProductCreate(
        title="Safe Item",
        description="<b>Hello</b> <script>x()</script>World",
        price=400,
        stock=3,
        variants_json=[{"name": "<b>Color</b>", "values": ["<em>Red</em>"]}],  # type: ignore[list-item]
    )
    assert "<" not in payload.description
    assert payload.variants_json[0].name == "Color"
    assert payload.variants_json[0].values == ["Red"]

    ext_list = await dropshipper_hybrid_service.list_external_products(db_session, partner)
    assert "<script>" not in ext_list.items[0].description
    assert ext_list.items[0].variants_json == [{"name": "Size", "values": ["M", "L"]}]


async def test_a09_a10_pending_caps_and_slug_change_rate_limit(
    db_session: AsyncSession,
) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    partner = User(
        email="a09-partner@example.com",
        full_name="A09 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="A09 Shop",
        shop_slug="a09-shop",
        shop_phone="01700000102",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="a09-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    await db_session.flush()
    # Seed 3 pending top-ups and 3 pending plan payments
    for i in range(3):
        db_session.add(
            DropshipperTopupRequest(
                dropshipper_id=partner.id,
                amount=500,
                payment_method="bkash",
                sender_number="01700000102",
                transaction_id=f"TOPUP{i}XYZ",
                status=TopupRequestStatus.PENDING.value,
            )
        )
        db_session.add(
            DropshipperPlanPaymentRequest(
                dropshipper_id=partner.id,
                plan_id=growth.id,
                billing_cycle="monthly",
                amount=490,
                payment_method="bkash",
                sender_number="01700000102",
                transaction_id=f"PLAN{i}XYZ",
                status=PlanPaymentStatus.PENDING.value,
            )
        )
    # Seed 3 slug redirects created in the last 30 days
    for i in range(3):
        db_session.add(
            DropshipperStoreSlugRedirect(
                slug=f"old-slug-{i}",
                store_id=store.id,
            )
        )
    await db_session.commit()

    with pytest.raises(ConflictError) as exc_top:
        await dropship_wallet_service.create_topup_request(
            db_session,
            partner,
            DropshipperTopupCreateRequest(
                amount=500,
                payment_method="bkash",
                sender_number="01700000102",
                transaction_id="TOPUP4NEW",
            ),
        )
    assert exc_top.value.code == "max_pending_topups"

    with pytest.raises(ConflictError) as exc_plan:
        await dropship_subscription_service.create_manual_payment_request(
            db_session,
            partner,
            ManualPlanPaymentCreateRequest(
                plan_id=growth.id,
                billing_cycle="monthly",
                payment_method="bkash",
                sender_number="01700000102",
                transaction_id="PLAN4NEW",
            ),
        )
    assert exc_plan.value.code == "max_pending_plan_payments"

    with pytest.raises(ConflictError) as exc_slug:
        await dropshipper_store_service.update_my_store(
            db_session,
            partner,
            DropshipperStoreUpdate(slug="fourth-slug-change"),
        )
    assert exc_slug.value.code == "slug_change_rate_limited"


async def test_a14_per_phone_per_store_order_cap(db_session: AsyncSession) -> None:
    assert settings.rate_limit_orders == "30/hour"
    partner = User(
        email="a14-partner@example.com",
        full_name="A14 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="A14 Shop",
        shop_slug="a14-shop",
        shop_phone="01700000103",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="a14-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    await db_session.flush()
    ext = DropshipperExternalProduct(
        dropshipper_id=partner.id,
        store_id=store.id,
        title="A14 Item",
        slug="a14-item",
        price=300,
        stock=20,
        is_active=True,
    )
    db_session.add(ext)
    await db_session.flush()
    ext_id = ext.id

    await dropship_subscription_service.ensure_default_plans(db_session)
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

    # 3 orders from the same phone succeed; 4th returns 429 phone_order_rate_limited
    for i in range(3):
        created = await dropshipper_store_service.public_create_order(
            db_session,
            "a14-shop",
            PublicStoreOrderCreateRequest(
                items=[
                    PublicStoreOrderItemInput(product_id=ext_id, source_type="external", quantity=1)
                ],
                customer_name="Same Buyer",
                phone="01700000199",
                district="Dhaka",
                area="Mirpur",
                address="Road 1",
            ),
            idempotency_key=f"a14-same-{i}",
        )
        assert created.order_number

    with pytest.raises(AppError) as exc_rate:
        await dropshipper_store_service.public_create_order(
            db_session,
            "a14-shop",
            PublicStoreOrderCreateRequest(
                items=[
                    PublicStoreOrderItemInput(product_id=ext_id, source_type="external", quantity=1)
                ],
                customer_name="Same Buyer",
                phone="01700000199",
                district="Dhaka",
                area="Mirpur",
                address="Road 1",
            ),
            idempotency_key="a14-same-4",
        )
    assert exc_rate.value.status_code == 429
    assert exc_rate.value.code == "phone_order_rate_limited"

    # Different phone still succeeds immediately
    other = await dropshipper_store_service.public_create_order(
        db_session,
        "a14-shop",
        PublicStoreOrderCreateRequest(
            items=[
                PublicStoreOrderItemInput(product_id=ext_id, source_type="external", quantity=1)
            ],
            customer_name="Other Buyer",
            phone="01700000198",
            district="Dhaka",
            area="Mirpur",
            address="Road 2",
        ),
        idempotency_key="a14-other-1",
    )
    assert other.order_number


async def test_a19_bulk_confirm_does_not_leak_unexpected_exception_text(
    db_session: AsyncSession,
) -> None:
    partner = User(
        email="a19-partner@example.com",
        full_name="A19 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    db_session.add(
        DropshipperProfile(
            user_id=partner.id,
            shop_name="A19 Shop",
            shop_slug="a19-shop",
            shop_phone="01700000104",
            status=DropshipperStatus.APPROVED.value,
        )
    )
    await db_session.commit()

    with patch(
        "app.services.dropshipper_hybrid_service.send_order_to_implesia",
        new=AsyncMock(side_effect=RuntimeError("SECRET SQL PARAMS: password=xyz")),
    ):
        res = await dropshipper_portal_ux_service.bulk_confirm_orders(
            db_session, partner, ["IM-TEST-001"]
        )
    assert len(res.failed) == 1
    assert res.failed[0].reason == "Could not confirm this order"
    assert "SECRET SQL" not in res.failed[0].reason


async def test_a23_b12_login_lockout_and_pii_masking(db_session: AsyncSession) -> None:
    user_service._reset_login_lockout_for_tests()
    assert user_service.mask_email("tushar@implesia.com") == "tu***@implesia.com"
    assert telegram_notify.mask_phone("01712345678") == "017••••5678"
    tg_msg = telegram_notify.build_unanswered_chat_message(
        conversation_id=uuid.uuid4(),
        customer_name="Buyer",
        customer_phone="01712345678",
        order_number="IM-1",
        excerpt="Hello",
    )
    assert "01712345678" not in tg_msg
    assert "017••••5678" in tg_msg

    user = User(
        email="a23-user@example.com",
        full_name="A23 User",
        password_hash=hash_password("correct-pass-123"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()

    for _ in range(settings.login_lockout_max_attempts):
        with pytest.raises(AuthenticationError) as exc:
            await user_service.authenticate(db_session, "a23-user@example.com", "wrong-pass")
        assert exc.value.code == "invalid_credentials"

    # Now locked even with the correct password, returning the same generic error (no enumeration)
    with pytest.raises(AuthenticationError) as exc_locked:
        await user_service.authenticate(db_session, "a23-user@example.com", "correct-pass-123")
    assert exc_locked.value.code == "invalid_credentials"
    user_service._reset_login_lockout_for_tests()


async def test_b02_b03_b04_apply_email_immutable_nid_validation_and_audit(
    client,
    db_session: AsyncSession,
) -> None:
    # B-03: invalid NID rejected
    with pytest.raises(ValidationError):
        DropshipperApplyRequest(
            shop_name="Bad NID Shop",
            shop_phone="01700000105",
            email="u@example.com",
            nid_number="12345",
            payout_method=PayoutMethod.BKASH,
            payout_account_number="01700000105",
        )

    u1 = User(
        email="original-login@example.com",
        full_name="Applicant One",
        password_hash=hash_password("pass-1234"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    u2 = User(
        email="applicant-two@example.com",
        full_name="Applicant Two",
        password_hash=hash_password("pass-1234"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    editor = User(
        email="b04-editor@example.com",
        full_name="Editor",
        password_hash=hash_password("editor-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    viewer = User(
        email="b04-viewer@example.com",
        full_name="Viewer",
        password_hash=hash_password("viewer-pass-1234"),
        role=UserRole.VIEWER,
        is_active=True,
    )
    db_session.add_all([u1, u2, editor, viewer])
    await db_session.commit()

    from tests.helpers_kyc import mint_service_nid_tokens

    # B-02: apply with different email keeps user.email immutable and stores contact_email
    prof1 = await dropshipping_service.apply_dropshipper(
        db_session,
        u1,
        DropshipperApplyRequest(
            shop_name="Shop One",
            shop_phone="01700000106",
            email="different-business@example.com",
            nid_number="1234 5678 90",
            payout_method=PayoutMethod.BKASH,
            payout_account_number="01700000106",
            policy_accepted=True,
            **mint_service_nid_tokens(u1.id),
        ),
    )
    await db_session.refresh(u1)
    assert u1.email == "original-login@example.com"
    assert prof1.contact_email == "different-business@example.com"

    # B-03: duplicate normalized NID triggers duplicate_nid_warning
    prof2 = await dropshipping_service.apply_dropshipper(
        db_session,
        u2,
        DropshipperApplyRequest(
            shop_name="Shop Two",
            shop_phone="01700000107",
            email="applicant-two@example.com",
            nid_number="1234567890",
            payout_method=PayoutMethod.BKASH,
            payout_account_number="01700000107",
            policy_accepted=True,
            **mint_service_nid_tokens(u2.id),
        ),
    )
    admin_view = await dropshipping_service.admin_get_partner(db_session, prof2.id)
    assert admin_view.duplicate_nid_warning is True
    assert admin_view.nid_images_missing_warning is False

    # B-04: viewer gets 403 on NID signed URLs; superadmin/write succeeds & writes audit row
    v_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "b04-viewer@example.com", "password": "viewer-pass-1234"},
    )
    assert v_login.status_code == 200
    v_res = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof1.id}/nid-urls",
        headers={"Authorization": f"Bearer {v_login.json()['access_token']}"},
    )
    assert v_res.status_code == 403

    e_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "b04-editor@example.com", "password": "editor-pass-1234"},
    )
    assert e_login.status_code == 200
    e_res = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof1.id}/nid-urls",
        headers={"Authorization": f"Bearer {e_login.json()['access_token']}"},
    )
    assert e_res.status_code == 200
    audit_row = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == AuditAction.DROPSHIPPER_NID_URLS_VIEWED.value,
            AuditEvent.target_id == str(prof1.id),
        )
    )
    assert audit_row is not None


async def test_b06_b07_fraud_check_and_incomplete_checkout_hardening(
    db_session: AsyncSession,
) -> None:
    dropship_order_service._reset_fraud_refresh_mem_for_tests()
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    superadmin = User(
        email="b06-super@example.com",
        full_name="Super",
        password_hash=hash_password("super-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    partner = User(
        email="b06-partner@example.com",
        full_name="B06 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add_all([superadmin, partner])
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="B06 Shop",
        shop_slug="b06-shop",
        shop_phone="01700000108",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="b06-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    db_session.add(
        Order(
            number=f"IM-B06-{uuid.uuid4().hex[:6].upper()}",
            source=OrderSource.DIRECT.value,
            origin=OrderOrigin.ONLINE.value,
            channel="website",
            customer_name="Own Buyer",
            phone="01711112222",
            district="Dhaka",
            area="Mirpur",
            address="Road 1",
            delivery_zone="inside",
            subtotal=500,
            shipping=80,
            total=580,
            due_amount=580,
            dropshipper_id=partner.id,
        )
    )
    await db_session.commit()

    # B-06: unowned phone rejected
    with pytest.raises(PermissionDeniedError) as exc_unowned:
        await dropship_order_service.fraud_check(db_session, "01899998888", actor=partner)
    assert exc_unowned.value.code == "fraud_check_phone_not_owned"

    # B-06: owned phone refresh capped at 3/day
    with patch(
        "app.services.dropship_order_service.courier_service.refresh_courier_check",
        new=AsyncMock(return_value=AsyncMock()),
    ):
        for _ in range(3):
            await dropship_order_service.fraud_check(
                db_session, "01711112222", refresh=True, actor=partner
            )
        with pytest.raises(AppError) as exc_refresh:
            await dropship_order_service.fraud_check(
                db_session, "01711112222", refresh=True, actor=partner
            )
        assert exc_refresh.value.status_code == 429
        assert exc_refresh.value.code == "fraud_refresh_limit_exceeded"

    # B-07: invalid BD phone rejected on incomplete checkout
    with pytest.raises(UnprocessableError) as exc_phone:
        await dropshipper_hybrid_service.upsert_public_incomplete_checkout(
            db_session,
            "b06-shop",
            PublicIncompleteCheckoutRequest(phone="1234567890", estimated_total=500),
        )
    assert exc_phone.value.code == "invalid_phone"

    # B-07: notification batching (max 1 per store per 10 min)
    from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest

    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile.id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=growth.id, duration_days=30, reason="Test B-07 batching"
        ),
        actor=superadmin,
    )
    await dropshipper_hybrid_service.upsert_public_incomplete_checkout(
        db_session,
        "b06-shop",
        PublicIncompleteCheckoutRequest(phone="01711113333", estimated_total=500),
    )
    await dropshipper_hybrid_service.upsert_public_incomplete_checkout(
        db_session,
        "b06-shop",
        PublicIncompleteCheckoutRequest(phone="01711114444", estimated_total=600),
    )
    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(
                CustomerNotification.user_id == partner.id,
                CustomerNotification.type == "dropshipper_incomplete",
            )
        )
    ).all()
    assert len(notifs) == 1


async def test_support_chat_conversation_creation_is_idempotent(db_session: AsyncSession) -> None:
    partner = User(
        email="support-idem@example.com",
        full_name="Support Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.commit()

    c1 = await communication_service.start_or_reuse_customer_conversation(
        db_session, partner, ConversationCreateRequest(subject="Partner Support")
    )
    c2 = await communication_service.start_or_reuse_customer_conversation(
        db_session, partner, ConversationCreateRequest(subject="Partner Support")
    )
    assert c1.id == c2.id


async def test_b02_phone_only_user_sets_login_email_on_apply(db_session: AsyncSession) -> None:
    phone_only = User(
        email=None,
        phone="01700000188",
        full_name="Phone Only User",
        password_hash=hash_password("pass-1234"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(phone_only)
    await db_session.commit()

    from tests.helpers_kyc import mint_service_nid_tokens

    prof = await dropshipping_service.apply_dropshipper(
        db_session,
        phone_only,
        DropshipperApplyRequest(
            shop_name="Phone Only Shop",
            shop_phone="01700000188",
            email="phone-only-new@example.com",
            nid_number="9876543210",
            payout_method=PayoutMethod.BKASH,
            payout_account_number="01700000188",
            policy_accepted=True,
            **mint_service_nid_tokens(phone_only.id),
        ),
    )
    await db_session.refresh(phone_only)
    assert phone_only.email == "phone-only-new@example.com"
    assert phone_only.email_verified_at is None
    assert prof.contact_email is None


async def test_b06_risk_check_enforces_own_phone_guard_and_shares_refresh_quota(
    db_session: AsyncSession,
) -> None:
    from app.services import order_risk_service

    dropship_order_service._reset_fraud_refresh_mem_for_tests()
    partner = User(
        email="b06-risk-partner@example.com",
        full_name="B06 Risk Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    db_session.add(
        DropshipperProfile(
            user_id=partner.id,
            shop_name="B06 Risk Shop",
            shop_slug="b06-risk-shop",
            shop_phone="01700000189",
            status=DropshipperStatus.APPROVED.value,
        )
    )
    db_session.add(
        Order(
            number=f"IM-RISK-{uuid.uuid4().hex[:6].upper()}",
            source=OrderSource.DIRECT.value,
            origin=OrderOrigin.ONLINE.value,
            channel="website",
            customer_name="Risk Buyer",
            phone="01733334444",
            district="Dhaka",
            area="Mirpur",
            address="Road 1",
            delivery_zone="inside",
            subtotal=500,
            shipping=80,
            total=580,
            due_amount=580,
            dropshipper_id=partner.id,
        )
    )
    await db_session.commit()

    # Non-refresh AND refresh risk-check on unowned phone -> 403 fraud_check_phone_not_owned
    for do_refresh in (False, True):
        with pytest.raises(PermissionDeniedError) as exc_unowned:
            await order_risk_service.assess_phone_risk_for_partner(
                db_session, "01877776666", refresh_courier=do_refresh, actor=partner
            )
        assert exc_unowned.value.code == "fraud_check_phone_not_owned"

    # Shared daily refresh quota across fraud-check (2) + risk-check (1) = 3; 4th -> 429
    with (
        patch(
            "app.services.dropship_order_service.courier_service.refresh_courier_check",
            new=AsyncMock(return_value=AsyncMock()),
        ),
        patch(
            "app.services.order_risk_service.refresh_courier_check",
            new=AsyncMock(return_value=None),
        ),
    ):
        await dropship_order_service.fraud_check(
            db_session, "01733334444", refresh=True, actor=partner
        )
        await dropship_order_service.fraud_check(
            db_session, "01733334444", refresh=True, actor=partner
        )
        await order_risk_service.assess_phone_risk_for_partner(
            db_session, "01733334444", refresh_courier=True, actor=partner
        )
        with pytest.raises(AppError) as exc_cap:
            await order_risk_service.assess_phone_risk_for_partner(
                db_session, "01733334444", refresh_courier=True, actor=partner
            )
        assert exc_cap.value.status_code == 429
        assert exc_cap.value.code == "fraud_refresh_limit_exceeded"


async def test_b12_unhandled_error_logs_traceback_without_raw_message_or_pii() -> None:
    from fastapi import FastAPI
    from starlette.requests import Request

    from app.core.exceptions import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    handler = app.exception_handlers[Exception]
    req = Request({"type": "http", "method": "GET", "path": "/api/v1/test", "headers": []})
    boom = RuntimeError("sensitive user@example.com 01700000999 secret_token_xyz")

    with patch("app.core.exceptions.logger.error") as mock_log:
        resp = await handler(req, boom)

    assert resp.status_code == 500
    mock_log.assert_called_once()
    args, kwargs = mock_log.call_args
    assert args == ("unhandled_error",)
    assert kwargs.get("error_type") == "RuntimeError"
    assert kwargs.get("exc_info") is boom
    assert "error" not in kwargs
    structured = str({k: v for k, v in kwargs.items() if k != "exc_info"})
    assert "user@example.com" not in structured
    assert "01700000999" not in structured
    assert "secret_token_xyz" not in structured
