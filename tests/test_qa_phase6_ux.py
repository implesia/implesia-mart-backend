"""Phase 6 QA tests: Dropshipper UX and onboarding (UX-01, UX-02, UX-06, UX-07, UX-09)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import (
    dropship_inventory_report_service,
    dropshipper_portal_ux_service,
    dropshipping_service,
)


async def _make_approved_partner(
    db: AsyncSession,
    *,
    email: str = "ux6-partner@example.com",
    slug: str = "ux6-shop",
) -> tuple[User, DropshipperProfile]:
    user = User(
        email=email,
        full_name="UX6 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="UX6 Shop",
        shop_slug=slug,
        shop_phone="01700000001",
        status=DropshipperStatus.APPROVED.value,
        nid_number="1234567890",
    )
    db.add(profile)
    await db.flush()
    return user, profile


# ---------------------------------------------------------------------------
# UX-01: Catalog selling price defaults above wholesale + fees; admin flag
# ---------------------------------------------------------------------------


def test_ux01_compute_default_catalog_selling_price() -> None:
    # Suggested retail strictly above (wholesale + fees) is kept
    sell, min_p, fees, profit = dropshipping_service.compute_default_catalog_selling_price(
        1000,
        suggested_retail=1400,
        min_sell_price=None,
        platform_fee_percent=Decimal("5"),
        packaging_fee_flat=20,
        default_margin_percent=20,
    )
    assert fees == 70
    assert min_p == 1070
    assert sell == 1400
    assert profit == 330

    # Suggested retail == wholesale (zero gross, negative net) -> min_profitable + 20%
    sell2, min_p2, fees2, profit2 = dropshipping_service.compute_default_catalog_selling_price(
        1000,
        suggested_retail=1000,
        min_sell_price=1000,
        platform_fee_percent=Decimal("5"),
        packaging_fee_flat=20,
        default_margin_percent=20,
    )
    assert fees2 == 70
    assert min_p2 == 1070
    assert sell2 == 1270
    assert profit2 == 200

    # Suggested retail below wholesale (Haier anomaly) -> min_profitable + 20%
    sell3, _, _, profit3 = dropshipping_service.compute_default_catalog_selling_price(
        1200,
        suggested_retail=900,
        min_sell_price=None,
        platform_fee_percent=Decimal("0"),
        packaging_fee_flat=30,
        default_margin_percent=20,
    )
    assert sell3 == 1470
    assert profit3 == 240


async def test_ux01_bulk_add_and_catalog_and_admin_report_flag(
    db_session: AsyncSession,
) -> None:
    user, _ = await _make_approved_partner(
        db_session, email="ux01-partner@example.com", slug="ux01-shop"
    )
    ds_settings = await dropshipping_service.get_settings_row(db_session)
    ds_settings.platform_fee_percent = 5.0
    ds_settings.packaging_fee_flat = 20

    # Product with suggested retail == wholesale and min_sell_price == wholesale
    p_zero = Product(
        slug=f"ux01-zero-{uuid.uuid4().hex[:6]}",
        title="Zero Margin Kettle",
        price=1000,
        dropship_price=1000,
        min_sell_price=1000,
        allow_dropshipping=True,
        published=True,
        quantity=10,
        status="available",
        content={"description": "Kettle description"},
    )
    # Product with suggested retail BELOW wholesale (read-only admin flag)
    p_below = Product(
        slug=f"ux01-below-{uuid.uuid4().hex[:6]}",
        title="Haier Anomaly Heater",
        price=800,
        dropship_price=1000,
        min_sell_price=None,
        allow_dropshipping=True,
        published=True,
        quantity=5,
        status="available",
        content={"description": "Heater description"},
    )
    db_session.add_all([p_zero, p_below])
    await db_session.commit()

    # 1) Catalog listing exposes default_selling_price, estimated_profit > 0, and anomaly flag
    catalog = await dropshipping_service.list_catalog(db_session, page=1, page_size=50)
    by_id = {it.id: it for it in catalog.items}
    assert by_id[p_zero.id].default_selling_price == 1270
    assert by_id[p_zero.id].estimated_profit == 200
    assert by_id[p_zero.id].suggested_retail_below_wholesale is False
    assert by_id[p_below.id].default_selling_price == 1270
    assert by_id[p_below.id].suggested_retail_below_wholesale is True

    # 2) Bulk add sets selling_price to default_selling_price (positive margin)
    res = await dropshipper_portal_ux_service.bulk_add_catalog_products(
        db_session, user, [p_zero.id, p_below.id]
    )
    assert res.added == 2
    store = await db_session.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    assert store is not None
    sp_rows = list(
        (
            await db_session.scalars(
                select(DropshipperStoreProduct).where(DropshipperStoreProduct.store_id == store.id)
            )
        ).all()
    )
    sp_by_pid = {sp.product_id: sp for sp in sp_rows}
    assert sp_by_pid[p_zero.id].selling_price == 1270
    assert sp_by_pid[p_below.id].selling_price == 1270

    # 3) Admin demand-vs-stock report flags suggested_retail < wholesale without editing product
    report = await dropship_inventory_report_service.get_demand_vs_stock_report(db_session)
    rep_by_pid = {row.product_id: row for row in report.items}
    assert rep_by_pid[p_below.id].suggested_retail_price == 800
    assert rep_by_pid[p_below.id].suggested_retail_below_wholesale is True
    assert rep_by_pid[p_zero.id].suggested_retail_below_wholesale is False


# ---------------------------------------------------------------------------
# UX-02: Catalog bulk-add preserves per-product descriptions & exact slugs
# ---------------------------------------------------------------------------


async def test_ux02_bulk_add_preserves_distinct_descriptions_and_slugs(
    db_session: AsyncSession,
) -> None:
    from app.services import dropshipper_store_service

    user, _ = await _make_approved_partner(
        db_session, email="ux02-partner@example.com", slug="ux02-shop"
    )
    p1 = Product(
        slug=f"ux02-kettle-{uuid.uuid4().hex[:6]}",
        title="Electric Kettle 2L",
        price=1500,
        dropship_price=1000,
        allow_dropshipping=True,
        published=True,
        quantity=10,
        status="available",
        content={"description": "Unique kettle description 2L stainless steel."},
    )
    p2 = Product(
        slug=f"ux02-heater-{uuid.uuid4().hex[:6]}",
        title="Room Heater 2000W",
        price=2500,
        dropship_price=1800,
        allow_dropshipping=True,
        published=True,
        quantity=8,
        status="available",
        content={"description": "Unique heater description 2000W ceramic."},
    )
    db_session.add_all([p1, p2])
    await db_session.commit()

    res = await dropshipper_portal_ux_service.bulk_add_catalog_products(
        db_session, user, [p1.id, p2.id]
    )
    assert res.added == 2

    store = await db_session.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    assert store is not None
    store.is_published = True
    await db_session.commit()

    pub1 = await dropshipper_store_service.public_get_product(db_session, store.slug, p1.slug)
    pub2 = await dropshipper_store_service.public_get_product(db_session, store.slug, p2.slug)
    assert pub1.slug == p1.slug
    assert pub1.title == "Electric Kettle 2L"
    assert pub1.description == "Unique kettle description 2L stainless steel."
    assert pub2.slug == p2.slug
    assert pub2.title == "Room Heater 2000W"
    assert pub2.description == "Unique heater description 2000W ceramic."
    assert pub1.description != pub2.description


# ---------------------------------------------------------------------------
# UX-06: Incomplete order prefill fetch & idempotent auto-link within window
# ---------------------------------------------------------------------------


async def test_ux06_incomplete_auto_link_idempotent_and_window(
    db_session: AsyncSession,
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.models.dropshipper_hybrid import DropshipperIncompleteOrder, IncompleteOrderStatus
    from app.services import dropshipper_hybrid_service

    user, profile = await _make_approved_partner(
        db_session, email="ux06-partner@example.com", slug="ux06-shop"
    )
    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=profile.shop_slug,
        is_published=True,
    )
    db_session.add(store)
    await db_session.flush()

    now = datetime.now(UTC)
    recent = DropshipperIncompleteOrder(
        store_id=store.id,
        dropshipper_id=user.id,
        customer_name="Rahim",
        phone="01711223344",
        district="Dhaka",
        area="Mirpur",
        address="House 10",
        items_json=[
            {
                "source_type": "implesia",
                "product_id": str(uuid.uuid4()),
                "title": "Test Kettle",
                "quantity": 1,
                "unit_price": 570,
            }
        ],
        estimated_total=570,
        status=IncompleteOrderStatus.OPEN.value,
        created_at=now - timedelta(days=1),
        updated_at=now - timedelta(days=1),
    )
    expired = DropshipperIncompleteOrder(
        store_id=store.id,
        dropshipper_id=user.id,
        customer_name="Rahim Old",
        phone="01711223344",
        district="Dhaka",
        area="Mirpur",
        address="House 10",
        items_json=[],
        estimated_total=400,
        status=IncompleteOrderStatus.OPEN.value,
        created_at=now - timedelta(days=10),
        updated_at=now - timedelta(days=10),
    )
    db_session.add_all([recent, expired])
    await db_session.commit()

    # First call converts recent (within 7d window), leaves >7d expired record open
    linked = await dropshipper_hybrid_service.mark_incomplete_converted(
        db_session,
        store_id=store.id,
        phone="01711223344",
        order_number="IM-UX06-001",
    )
    assert linked == 1
    await db_session.refresh(recent)
    await db_session.refresh(expired)
    assert recent.status == IncompleteOrderStatus.CONVERTED.value
    assert recent.converted_order_number == "IM-UX06-001"
    assert expired.status == IncompleteOrderStatus.OPEN.value

    # Second call with another order number is idempotent — does NOT overwrite existing link
    linked_again = await dropshipper_hybrid_service.mark_incomplete_converted(
        db_session,
        store_id=store.id,
        phone="01711223344",
        order_number="IM-UX06-002",
        incomplete_order_id=recent.id,
    )
    assert linked_again == 0
    await db_session.refresh(recent)
    assert recent.converted_order_number == "IM-UX06-001"


# ---------------------------------------------------------------------------
# UX-07: Locked plan hides incomplete counts and disables alert toggle
# ---------------------------------------------------------------------------


async def test_ux07_locked_plan_hides_incomplete_counts_and_disables_alert_pref(
    db_session: AsyncSession,
) -> None:
    from app.models.dropshipper_hybrid import DropshipperIncompleteOrder, IncompleteOrderStatus
    from app.schemas.dropshipping import (
        PartnerNotificationPreferencesUpdate,
        PartnerNotificationPrefPatchItem,
    )
    from app.services import dropship_subscription_service, dropshipper_hybrid_service

    # Ensure Starter plan exists with allow_incomplete_recovery=False and launch mode OFF
    await dropship_subscription_service.ensure_default_plans(db_session)
    ds_settings = await dropshipping_service.get_settings_row(db_session)
    ds_settings.launch_free_mode = False
    await db_session.flush()

    user, profile = await _make_approved_partner(
        db_session, email="ux07-starter@example.com", slug="ux07-shop"
    )
    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=profile.shop_slug,
        is_published=True,
    )
    db_session.add(store)
    await db_session.flush()

    db_session.add(
        DropshipperIncompleteOrder(
            store_id=store.id,
            dropshipper_id=user.id,
            customer_name="Starter Visitor",
            phone="01722334455",
            district="Dhaka",
            area="Dhanmondi",
            address="Road 4",
            items_json=[],
            estimated_total=570,
            status=IncompleteOrderStatus.OPEN.value,
        )
    )
    await db_session.commit()

    overview = await dropshipper_hybrid_service.get_partner_analytics_overview(db_session, user)
    assert overview.incomplete_open_count == 0
    assert overview.incomplete_converted_count == 0

    prefs = await dropshipping_service.get_notification_preferences(db_session, user)
    inc_pref = next(i for i in prefs.items if i.category == "incomplete_checkouts")
    assert inc_pref.in_app is False
    assert inc_pref.push is False

    updated = await dropshipping_service.update_notification_preferences(
        db_session,
        user,
        PartnerNotificationPreferencesUpdate(
            items=[
                PartnerNotificationPrefPatchItem(
                    category="incomplete_checkouts", in_app=True, push=True
                )
            ]
        ),
    )
    inc_after = next(i for i in updated.items if i.category == "incomplete_checkouts")
    assert inc_after.in_app is False
    assert inc_after.push is False


# ---------------------------------------------------------------------------
# UX-09: Context-aware upload validation message (Logo vs NID image)
# ---------------------------------------------------------------------------


async def test_ux09_logo_upload_error_says_logo_not_nid(db_session: AsyncSession) -> None:
    import io

    import pytest
    from fastapi import UploadFile

    from app.core.exceptions import UnprocessableError
    from app.services import private_kyc_storage

    user, _ = await _make_approved_partner(
        db_session, email="ux09-partner@example.com", slug="ux09-shop"
    )
    await db_session.commit()

    txt_logo = UploadFile(filename="bad.txt", file=io.BytesIO(b"not an image"))
    with pytest.raises(UnprocessableError) as exc_info:
        await dropshipping_service.upload_partner_asset(db_session, user, txt_logo, "shop_logo")
    assert "Logo must be a JPEG, PNG, or WEBP file" in exc_info.value.message
    assert "NID" not in exc_info.value.message
    assert exc_info.value.code == "invalid_logo_file_type"

    # NID default message & code stay unchanged for backward compatibility
    txt_nid = UploadFile(filename="bad.txt", file=io.BytesIO(b"not an image"))
    with pytest.raises(UnprocessableError) as nid_exc:
        await private_kyc_storage.read_kyc_image(txt_nid)
    assert "NID image must be a JPEG, PNG, or WEBP file" in nid_exc.value.message
    assert nid_exc.value.code == "invalid_kyc_file_type"
