"""Dropshipping business logic: settings, KYC onboarding, catalog, and admin partner lifecycle."""

import math
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings as app_settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.core.logging import get_logger
from app.models.audit_event import AuditAction
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshipperWarning,
    DropshippingSettings,
    PayoutMethod,
    RtoChargeMode,
)
from app.models.notification import CustomerNotification
from app.models.product import Product, ProductVariant
from app.models.user import User, UserRole
from app.schemas.dropshipping import (
    NID_INVALID_MESSAGE_BN,
    NID_INVALID_MESSAGE_EN,
    AdminDropshipperListResponse,
    AdminDropshipperPartnerRead,
    AdminDropshipperWarningCreate,
    AdminDropshippingOverview,
    DropshipperApplyRequest,
    DropshipperCatalogMediaItem,
    DropshipperCatalogProduct,
    DropshipperCatalogProductDetail,
    DropshipperCatalogResponse,
    DropshipperCatalogVariant,
    DropshipperMeResponse,
    DropshipperNidSignedUrlsRead,
    DropshipperProfileRead,
    DropshipperProfileUpdate,
    DropshipperUploadResponse,
    DropshipperWarningListResponse,
    DropshipperWarningRead,
    DropshippingSettingsRead,
    DropshippingSettingsSummary,
    DropshippingSettingsUpdate,
    NidCheckDetails,
    PartnerNotificationPreferencesRead,
    PartnerNotificationPreferencesUpdate,
    PartnerNotificationPrefItem,
    PublicCatalogPreviewItem,
    PublicCatalogPreviewResponse,
    PublicDropshippingSettingsRead,
    normalize_bd_nid,
)
from app.services import (
    audit_service,
    category_service,
    dropship_history_service,
    dropship_notification_service,
    image_storage,
    notification_service,
    permission_service,
    private_kyc_storage,
    product_service,
    public_cache,
    variant_service,
)
from app.services.realtime_hub import realtime_hub, user_channel

logger = get_logger("dropshipping_service")

_SLUG_CLEAN = re.compile(r"[^a-z0-9]+")


def _slugify_shop(raw: str) -> str:
    from app.services.dropshipper_store_service import to_ascii_store_slug

    return to_ascii_store_slug(raw)[:72]


async def _unique_shop_slug(
    db: AsyncSession,
    desired: str,
    *,
    exclude_profile_id: uuid.UUID | None = None,
) -> str:
    base = _slugify_shop(desired)
    candidate = base
    suffix = 2
    while True:
        stmt = select(DropshipperProfile.id).where(DropshipperProfile.shop_slug == candidate)
        if exclude_profile_id is not None:
            stmt = stmt.where(DropshipperProfile.id != exclude_profile_id)
        existing = await db.scalar(stmt)
        if existing is None:
            return candidate
        candidate = f"{base[:68]}-{suffix}"
        suffix += 1


def _rto_rate(delivered: int, returned: int) -> float:
    total = delivered + returned
    if total <= 0:
        return 0.0
    return round((returned / total) * 100.0, 2)


def _nid_digits(value: str) -> str:
    return "".join(ch for ch in value if ch.isdigit())


def _extracted_matches_typed_nid(typed_nid: str, extracted: list[str]) -> bool:
    typed_digits = _nid_digits(typed_nid)
    if len(typed_digits) not in (10, 13, 17):
        return False
    return any(_nid_digits(item) == typed_digits for item in extracted)


def _resolve_nid_check(
    payload: DropshipperApplyRequest,
) -> tuple[Literal["passed", "needs_review"], dict[str, Any] | None]:
    """Store the browser OCR result, but never trust a bare ``passed``.

    A missing payload, a failed flag, or extracted numbers that do not contain
    the typed NID are stored as ``needs_review``. The application is still accepted.
    """
    details = payload.nid_check_details
    stored = details.model_dump(mode="json") if details is not None else None
    trusted = (
        payload.nid_check_status == "passed"
        and details is not None
        and details.keyword_match
        and details.number_match
        and _extracted_matches_typed_nid(payload.nid_number, details.extracted_numbers)
    )
    if trusted:
        return "passed", stored
    return "needs_review", stored


def _stored_nid_check_status(
    value: str | None,
) -> Literal["passed", "needs_review"] | None:
    if value == "passed":
        return "passed"
    if value == "needs_review":
        return "needs_review"
    return None


def _stored_nid_check_details(raw: object) -> NidCheckDetails | None:
    if not isinstance(raw, dict):
        return None
    try:
        return NidCheckDetails.model_validate(raw)
    except ValidationError:
        return None


def _has_legacy_unmigrated_nid(profile: DropshipperProfile) -> bool:
    return bool(
        (profile.nid_front_url and not profile.nid_front_key)
        or (profile.nid_back_url and not profile.nid_back_key)
    )


def _profile_read(
    profile: DropshipperProfile,
    *,
    duplicate_nid_warning: bool = False,
    referred_by_code: str | None = None,
) -> DropshipperProfileRead:
    has_front = bool(profile.nid_front_key)
    has_back = bool(profile.nid_back_key)
    return DropshipperProfileRead(
        id=profile.id,
        user_id=profile.user_id,
        status=DropshipperStatus(profile.status),
        tier=DropshipperTier(profile.tier),
        shop_slug=profile.shop_slug,
        shop_name=profile.shop_name,
        shop_phone=profile.shop_phone,
        contact_email=profile.contact_email,
        shop_logo_url=profile.shop_logo_url,
        shop_address=profile.shop_address,
        business_url=profile.business_url,
        nid_number=profile.nid_number,
        has_nid_front=has_front,
        has_nid_back=has_back,
        has_legacy_unmigrated_nid=_has_legacy_unmigrated_nid(profile),
        duplicate_nid_warning=duplicate_nid_warning,
        nid_images_missing_warning=(not has_front or not has_back),
        payout_method=PayoutMethod(profile.payout_method),
        payout_account_number=profile.payout_account_number,
        payout_account_name=profile.payout_account_name,
        bank_name=profile.bank_name,
        bank_branch=profile.bank_branch,
        auto_forward_orders=profile.auto_forward_orders,
        auto_forward_locked=profile.auto_forward_locked,
        auto_forward_lock_reason=profile.auto_forward_lock_reason,
        auto_forward_locked_at=profile.auto_forward_locked_at,
        pending_balance=profile.pending_balance,
        available_balance=profile.available_balance,
        locked_withdrawal_balance=profile.locked_withdrawal_balance,
        total_earned=profile.total_earned,
        total_withdrawn=profile.total_withdrawn,
        delivered_count=profile.delivered_count,
        returned_count=profile.returned_count,
        rto_rate=_rto_rate(profile.delivered_count, profile.returned_count),
        rejection_reason=profile.rejection_reason,
        resubmitted_at=profile.resubmitted_at,
        approved_at=profile.approved_at,
        policy_version=profile.policy_version,
        policy_accepted_at=profile.policy_accepted_at,
        warning_count=int(getattr(profile, "warning_count", 0) or 0),
        last_warning_at=getattr(profile, "last_warning_at", None),
        referral_code=getattr(profile, "referral_code", None),
        referred_by_id=getattr(profile, "referred_by_id", None),
        referred_by_code=referred_by_code,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


async def _resolve_referred_by_code(
    db: AsyncSession, profile: DropshipperProfile | None
) -> str | None:
    if profile is None or profile.referred_by_id is None:
        return None
    return await db.scalar(
        select(DropshipperProfile.referral_code).where(
            DropshipperProfile.user_id == profile.referred_by_id
        )
    )


def _partner_read(
    profile: DropshipperProfile,
    user: User,
    store: DropshipperStore | None = None,
    *,
    cancelled_count: int = 0,
    settings_row: DropshippingSettings | None = None,
    duplicate_nid_warning: bool = False,
) -> AdminDropshipperPartnerRead:
    base = _profile_read(profile, duplicate_nid_warning=duplicate_nid_warning)
    denom = (
        max(0, profile.delivered_count) + max(0, profile.returned_count) + max(0, cancelled_count)
    )
    cancel_rate = round((cancelled_count / denom) * 100.0, 2) if denom > 0 else 0.0
    rto_denom = max(0, profile.delivered_count) + max(0, profile.returned_count)
    rto_pct = round((profile.returned_count / rto_denom) * 100.0, 2) if rto_denom > 0 else 0.0
    eligible = False
    advisory_high_risk = False
    if settings_row is not None:
        if profile.status == DropshipperStatus.APPROVED.value and not profile.auto_forward_locked:
            eligible = (
                profile.delivered_count >= settings_row.auto_forward_eligible_min_delivered
                and rto_pct < float(settings_row.auto_forward_eligible_max_rto_percent)
            )
        min_orders = int(getattr(settings_row, "auto_suspend_min_orders", 15) or 15)
        max_rto = float(getattr(settings_row, "auto_suspend_max_rto_percent", 45) or 45)
        advisory_high_risk = rto_denom >= min_orders and rto_pct >= max_rto
    return AdminDropshipperPartnerRead(
        **base.model_dump(),
        user_full_name=user.full_name,
        user_email=user.email,
        user_phone=user.phone,
        user_role=user.role,
        store_slug=store.slug if store is not None else None,
        store_published=bool(store.is_published) if store is not None else False,
        store_published_at=store.published_at if store is not None else None,
        cancelled_count=cancelled_count,
        cancel_rate=cancel_rate,
        auto_forward_eligible=eligible,
        advisory_high_risk=advisory_high_risk,
        nid_check_status=_stored_nid_check_status(profile.nid_check_status),
        nid_check_details=_stored_nid_check_details(profile.nid_check_details),
    )


def _settings_read(row: DropshippingSettings) -> DropshippingSettingsRead:
    raw_fee_type = str(getattr(row, "mfs_payout_fee_type", "percent") or "percent").lower()
    fee_type: Literal["percent", "flat"] = "flat" if raw_fee_type == "flat" else "percent"
    return DropshippingSettingsRead(
        enabled=row.enabled,
        registration_fee=row.registration_fee,
        new_seller_max_active_orders=row.new_seller_max_active_orders,
        trusted_delivery_threshold=row.trusted_delivery_threshold,
        trusted_max_rto_percent=int(getattr(row, "trusted_max_rto_percent", 30) or 0),
        negative_wallet_limit=row.negative_wallet_limit,
        payout_unlock_days=row.payout_unlock_days,
        require_cod_reconciled=row.require_cod_reconciled,
        min_withdrawal_amount=row.min_withdrawal_amount,
        rto_charge_mode=RtoChargeMode(row.rto_charge_mode),
        rto_fixed_fee=row.rto_fixed_fee,
        platform_fee_percent=row.platform_fee_percent,
        packaging_fee_flat=row.packaging_fee_flat,
        subscription_grace_days=row.subscription_grace_days,
        subscription_expiry_policy=(
            "hold_new_orders"
            if row.subscription_expiry_policy == "hold_new_orders"
            else "downgrade_to_free"
        ),
        expiry_reminder_days=row.expiry_reminder_days,
        pending_partner_remind_hours=row.pending_partner_remind_hours,
        pending_partner_autocancel_hours=row.pending_partner_autocancel_hours,
        launch_free_mode=row.launch_free_mode,
        launch_notice_days=row.launch_notice_days,
        launch_free_ends_at=row.launch_free_ends_at,
        notify_partners_on_low_stock=bool(row.notify_partners_on_low_stock),
        low_stock_threshold=int(row.low_stock_threshold),
        default_reorder_lead_days=int(row.default_reorder_lead_days),
        onboarding_help_video_url=row.onboarding_help_video_url,
        approval_review_time_bn=row.approval_review_time_bn,
        approval_review_time_en=row.approval_review_time_en,
        launch_mode_enabled=row.launch_mode_enabled,
        launch_mode_note_bn=row.launch_mode_note_bn,
        launch_mode_note_en=row.launch_mode_note_en,
        calc_example_title_bn=row.calc_example_title_bn,
        calc_example_title_en=row.calc_example_title_en,
        calc_example_retail_price=row.calc_example_retail_price,
        calc_example_profit_min=row.calc_example_profit_min,
        calc_example_profit_max=row.calc_example_profit_max,
        show_home_dual_strip=row.show_home_dual_strip,
        auto_forward_eligible_min_delivered=row.auto_forward_eligible_min_delivered,
        auto_forward_eligible_max_rto_percent=row.auto_forward_eligible_max_rto_percent,
        auto_suspend_enabled=row.auto_suspend_enabled,
        auto_suspend_min_orders=row.auto_suspend_min_orders,
        auto_suspend_max_rto_percent=row.auto_suspend_max_rto_percent,
        new_partner_call_confirm_orders=row.new_partner_call_confirm_orders,
        risk_min_finished_parcels=row.risk_min_finished_parcels,
        risk_high_success_below_pct=row.risk_high_success_below_pct,
        risk_medium_success_below_pct=row.risk_medium_success_below_pct,
        risk_own_db_rto_high_count=row.risk_own_db_rto_high_count,
        risk_own_db_rto_medium_count=row.risk_own_db_rto_medium_count,
        risk_velocity_24h_limit=row.risk_velocity_24h_limit,
        risk_require_advance_on_high=bool(row.risk_require_advance_on_high),
        risk_cache_retention_hours=row.risk_cache_retention_hours,
        payout_weekdays=row.payout_weekdays,
        payout_cutoff_hour_dhaka=row.payout_cutoff_hour_dhaka,
        payout_holidays=row.payout_holidays,
        payout_account_change_cooldown_hours=row.payout_account_change_cooldown_hours,
        dropship_rto_reserve_amount=int(getattr(row, "dropship_rto_reserve_amount", 500) or 0),
        mfs_payout_fee_type=fee_type,
        mfs_payout_fee_value=float(getattr(row, "mfs_payout_fee_value", 0) or 0),
        bank_payout_fee_flat=int(getattr(row, "bank_payout_fee_flat", 0) or 0),
        referral_enabled=bool(getattr(row, "referral_enabled", True)),
        referral_min_delivered_orders=max(
            1, int(getattr(row, "referral_min_delivered_orders", 5) or 5)
        ),
        referral_delivery_bonus_referrer=max(
            0, int(getattr(row, "referral_delivery_bonus_referrer", 250) or 0)
        ),
        referral_delivery_bonus_referee=max(
            0, int(getattr(row, "referral_delivery_bonus_referee", 100) or 0)
        ),
        referral_plan_bonus_monthly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_monthly_pct", 20) or 0))
        ),
        referral_plan_bonus_yearly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_yearly_pct", 10) or 0))
        ),
        updated_at=row.updated_at,
    )


def _settings_summary(row: DropshippingSettings) -> DropshippingSettingsSummary:
    raw_fee_type = str(getattr(row, "mfs_payout_fee_type", "percent") or "percent").lower()
    fee_type: Literal["percent", "flat"] = "flat" if raw_fee_type == "flat" else "percent"
    return DropshippingSettingsSummary(
        enabled=row.enabled,
        registration_fee=row.registration_fee,
        new_seller_max_active_orders=row.new_seller_max_active_orders,
        trusted_delivery_threshold=row.trusted_delivery_threshold,
        trusted_max_rto_percent=int(getattr(row, "trusted_max_rto_percent", 30) or 0),
        payout_unlock_days=row.payout_unlock_days,
        min_withdrawal_amount=row.min_withdrawal_amount,
        dropship_rto_reserve_amount=int(getattr(row, "dropship_rto_reserve_amount", 500) or 0),
        mfs_payout_fee_type=fee_type,
        mfs_payout_fee_value=float(getattr(row, "mfs_payout_fee_value", 0) or 0),
        bank_payout_fee_flat=int(getattr(row, "bank_payout_fee_flat", 0) or 0),
        referral_enabled=bool(getattr(row, "referral_enabled", True)),
        referral_min_delivered_orders=max(
            1, int(getattr(row, "referral_min_delivered_orders", 5) or 5)
        ),
        referral_delivery_bonus_referrer=max(
            0, int(getattr(row, "referral_delivery_bonus_referrer", 250) or 0)
        ),
        referral_delivery_bonus_referee=max(
            0, int(getattr(row, "referral_delivery_bonus_referee", 100) or 0)
        ),
        referral_plan_bonus_monthly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_monthly_pct", 20) or 0))
        ),
        referral_plan_bonus_yearly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_yearly_pct", 10) or 0))
        ),
        rto_charge_mode=RtoChargeMode(row.rto_charge_mode),
        rto_fixed_fee=row.rto_fixed_fee,
        platform_fee_percent=row.platform_fee_percent,
        packaging_fee_flat=row.packaging_fee_flat,
        subscription_grace_days=row.subscription_grace_days,
        subscription_expiry_policy=(
            "hold_new_orders"
            if row.subscription_expiry_policy == "hold_new_orders"
            else "downgrade_to_free"
        ),
        launch_free_mode=row.launch_free_mode,
        launch_notice_days=row.launch_notice_days,
        launch_free_ends_at=row.launch_free_ends_at,
        onboarding_help_video_url=row.onboarding_help_video_url,
        show_home_dual_strip=row.show_home_dual_strip,
        approval_review_time_bn=row.approval_review_time_bn,
        approval_review_time_en=row.approval_review_time_en,
    )


def safe_estimated_profit_range(retail_price: int, dropship_price: int) -> tuple[int, int]:
    """Return a safe rounded estimated profit range without exposing exact wholesale cost."""
    raw = max(0, int(retail_price) - int(dropship_price))
    if raw <= 0:
        return (0, 0)
    low = max(10, (int(raw * 0.85) // 10) * 10) if raw >= 20 else raw
    high = max(low, ((int(raw * 1.15) + 9) // 10) * 10) if raw >= 20 else raw
    return (low, high)


async def get_settings_row(db: AsyncSession) -> DropshippingSettings:
    row = await db.get(DropshippingSettings, 1)
    if row is None:
        row = DropshippingSettings(id=1)
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return row


async def get_settings(db: AsyncSession) -> DropshippingSettingsRead:
    return _settings_read(await get_settings_row(db))


async def get_public_settings(db: AsyncSession) -> PublicDropshippingSettingsRead:
    """Return publicly safe dropshipping settings for the public landing page."""
    row = await get_settings_row(db)
    active_catalog_count = int(
        await db.scalar(
            select(func.count(Product.id)).where(
                Product.published.is_(True),
                Product.allow_dropshipping.is_(True),
                Product.dropship_price.is_not(None),
            )
        )
        or 0
    )
    approved_partners = int(
        await db.scalar(
            select(func.count(DropshipperProfile.id)).where(
                DropshipperProfile.status == DropshipperStatus.APPROVED.value
            )
        )
        or 0
    )
    raw_fee_type = str(getattr(row, "mfs_payout_fee_type", "percent") or "percent").lower()
    fee_type: Literal["percent", "flat"] = "flat" if raw_fee_type == "flat" else "percent"
    return PublicDropshippingSettingsRead(
        enabled=row.enabled,
        registration_fee=row.registration_fee,
        payout_unlock_days=row.payout_unlock_days,
        min_withdrawal_amount=row.min_withdrawal_amount,
        require_cod_reconciled=row.require_cod_reconciled,
        launch_free_mode=row.launch_free_mode,
        launch_free_ends_at=row.launch_free_ends_at,
        rto_charge_mode=RtoChargeMode(row.rto_charge_mode),
        approval_review_time_bn=row.approval_review_time_bn,
        approval_review_time_en=row.approval_review_time_en,
        launch_mode_enabled=row.launch_mode_enabled,
        launch_mode_note_bn=row.launch_mode_note_bn,
        launch_mode_note_en=row.launch_mode_note_en,
        calc_example_title_bn=row.calc_example_title_bn,
        calc_example_title_en=row.calc_example_title_en,
        calc_example_retail_price=row.calc_example_retail_price,
        calc_example_profit_min=row.calc_example_profit_min,
        calc_example_profit_max=row.calc_example_profit_max,
        active_catalog_count=active_catalog_count,
        active_partners_count=approved_partners if approved_partners >= 10 else None,
        show_home_dual_strip=row.show_home_dual_strip,
        payout_weekdays=row.payout_weekdays,
        payout_cutoff_hour_dhaka=row.payout_cutoff_hour_dhaka,
        payout_account_change_cooldown_hours=row.payout_account_change_cooldown_hours,
        dropship_rto_reserve_amount=int(getattr(row, "dropship_rto_reserve_amount", 500) or 0),
        negative_wallet_limit=int(getattr(row, "negative_wallet_limit", -300) or -300),
        mfs_payout_fee_type=fee_type,
        mfs_payout_fee_value=float(getattr(row, "mfs_payout_fee_value", 0) or 0),
        bank_payout_fee_flat=int(getattr(row, "bank_payout_fee_flat", 0) or 0),
        referral_enabled=bool(getattr(row, "referral_enabled", True)),
        referral_min_delivered_orders=max(
            1, int(getattr(row, "referral_min_delivered_orders", 5) or 5)
        ),
        referral_delivery_bonus_referrer=max(
            0, int(getattr(row, "referral_delivery_bonus_referrer", 250) or 0)
        ),
        referral_delivery_bonus_referee=max(
            0, int(getattr(row, "referral_delivery_bonus_referee", 100) or 0)
        ),
        referral_plan_bonus_monthly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_monthly_pct", 20) or 0))
        ),
        referral_plan_bonus_yearly_pct=max(
            0, min(100, int(getattr(row, "referral_plan_bonus_yearly_pct", 10) or 0))
        ),
    )


async def list_public_catalog_preview(
    db: AsyncSession,
    *,
    limit: int = 6,
) -> PublicCatalogPreviewResponse:
    """Publicly safe catalog preview: title, image, retail price & estimated profit range only."""
    safe_limit = max(1, min(int(limit), 12))
    products = list(
        (
            await db.scalars(
                select(Product)
                .where(
                    Product.published.is_(True),
                    Product.allow_dropshipping.is_(True),
                    Product.dropship_price.is_not(None),
                    Product.price > 0,
                )
                .order_by(Product.sort_order.asc(), Product.created_at.desc())
                .limit(safe_limit)
            )
        ).all()
    )
    items: list[PublicCatalogPreviewItem] = []
    for p in products:
        if p.dropship_price is None:
            continue
        est_min, est_max = safe_estimated_profit_range(p.price, p.dropship_price)
        items.append(
            PublicCatalogPreviewItem(
                id=p.id,
                title=p.title,
                image=p.image_src or None,
                retail_price=p.price,
                estimated_profit_min=est_min,
                estimated_profit_max=est_max,
            )
        )
    return PublicCatalogPreviewResponse(items=items)


async def update_settings(
    db: AsyncSession,
    payload: DropshippingSettingsUpdate,
    actor: User,
) -> DropshippingSettingsRead:
    row = await get_settings_row(db)
    prev_launch_free = row.launch_free_mode
    changes: dict[str, object] = {}
    launch_changed = False

    data = payload.model_dump(exclude_unset=True)
    eff_fee_type = str(
        data.get("mfs_payout_fee_type") or getattr(row, "mfs_payout_fee_type", "percent")
    ).lower()
    eff_fee_val = float(
        data["mfs_payout_fee_value"]
        if data.get("mfs_payout_fee_value") is not None
        else getattr(row, "mfs_payout_fee_value", 0) or 0
    )
    if eff_fee_type == "percent" and eff_fee_val > 100.0:
        raise UnprocessableError(
            "MFS percentage payout fee cannot exceed 100%.",
            code="invalid_mfs_payout_fee",
            message_bn="MFS শতাংশ পেআউট ফি ১০০%-এর বেশি হতে পারবে না।",
        )
    for field_name, value in data.items():
        if value is None:
            continue
        stored_val = value.value if isinstance(value, RtoChargeMode) else value
        if getattr(row, field_name) != stored_val:
            setattr(row, field_name, stored_val)
            changes[field_name] = stored_val
            if field_name in ("launch_free_mode", "launch_notice_days"):
                launch_changed = True

    if "launch_free_mode" in changes:
        if row.launch_free_mode:
            # Turning Launch Free Mode ON clears any previous countdown
            row.launch_free_ends_at = None
            changes["launch_free_ends_at"] = None
        elif prev_launch_free and not row.launch_free_mode:
            # Turning Launch Free Mode OFF starts the notice period countdown
            ends_at = datetime.now(UTC) + timedelta(days=max(1, row.launch_notice_days))
            row.launch_free_ends_at = ends_at
            changes["launch_free_ends_at"] = ends_at.isoformat()

    if changes:
        await audit_service.record(
            db,
            actor_id=actor.id,
            action=(
                AuditAction.DROPSHIPPER_LAUNCH_MODE_UPDATED
                if launch_changed
                else AuditAction.DROPSHIPPING_SETTINGS_UPDATED
            ),
            target_type="dropshipping_settings",
            target_id="1",
            metadata=changes,
        )
        plan_affecting = bool(
            launch_changed
            or "subscription_grace_days" in changes
            or "subscription_expiry_policy" in changes
        )
        if plan_affecting:
            from app.services import storefront_revalidation

            storefront_revalidation.mark_all_stores_plan_changed(db)
        await db.commit()
        await db.refresh(row)
        await public_cache.invalidate_dropshipping_settings()
        if launch_changed or "subscription_grace_days" in changes:
            await public_cache.invalidate_dropshipping_plans()
    return _settings_read(row)


async def get_me(db: AsyncSession, user: User) -> DropshipperMeResponse:
    settings_row = await get_settings_row(db)
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    referred_by_code = await _resolve_referred_by_code(db, profile)
    return DropshipperMeResponse(
        profile=(
            _profile_read(profile, referred_by_code=referred_by_code)
            if profile is not None
            else None
        ),
        settings=_settings_summary(settings_row),
    )


async def apply_dropshipper(
    db: AsyncSession,
    user: User,
    payload: DropshipperApplyRequest,
) -> DropshipperProfileRead:
    settings_row = await get_settings_row(db)
    if not settings_row.enabled:
        raise UnprocessableError(
            "Dropshipping applications are currently paused",
            code="dropshipping_paused",
        )
    if not payload.policy_accepted:
        raise UnprocessableError(
            "You must read and accept the Dropshipper Policy before applying.",
            code="policy_not_accepted",
            message_bn="আবেদন করার আগে ড্রপশিপার নীতিমালা পড়ে মেনে নিতে হবে।",
        )
    accepted_version = (payload.policy_version or "v1.0").strip() or "v1.0"
    accepted_at = datetime.now(UTC)

    # B-02: If the user already has a login email, NEVER mutate user.email (store differing
    # email in profile.contact_email). If a phone-only user has no login email yet and
    # supplies one on apply, set user.email (unverified) subject to uniqueness check so
    # email verification and password reset continue to work.
    provided_email = str(payload.contact_email or payload.email or "").strip().lower() or None
    login_email = (user.email or "").strip().lower() or None
    if not login_email:
        if not provided_email:
            raise UnprocessableError(
                "An email address is required to apply as a dropshipping partner.",
                code="email_required_for_dropshipper",
            )
        taken = await db.scalar(
            select(User.id).where(User.email == provided_email, User.id != user.id)
        )
        if taken is not None:
            raise ConflictError(
                "This email is already registered to another account.",
                code="email_already_registered",
            )
        user.email = provided_email
        user.email_verified_at = None
        contact_email = None
    else:
        contact_email = provided_email if provided_email and provided_email != login_email else None
    try:
        nid_norm = normalize_bd_nid(payload.nid_number)
    except ValueError:
        raise UnprocessableError(
            NID_INVALID_MESSAGE_EN,
            code="invalid_nid_number",
            message_bn=NID_INVALID_MESSAGE_BN,
        ) from None
    if not nid_norm:
        raise UnprocessableError(
            "NID number is required (10, 13, or 17 digits).",
            code="nid_number_required",
            message_bn="এনআইডি নম্বর আবশ্যক (১০, ১৩ বা ১৭ সংখ্যার)।",
        )
    nid_check_status, nid_check_details = _resolve_nid_check(payload)

    existing = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if existing is not None:
        if existing.status == DropshipperStatus.APPROVED.value:
            raise ConflictError(
                "You are already an approved dropshipping partner",
                code="already_approved_partner",
            )
        if existing.status == DropshipperStatus.PENDING.value:
            raise ConflictError(
                "Your dropshipping application is already pending review",
                code="application_pending",
            )
        if existing.status == DropshipperStatus.SUSPENDED.value:
            raise PermissionDeniedError(
                "Suspended dropshipper accounts cannot re-apply",
                code="account_suspended",
            )
        # Rejected -> allow clean re-application
        nid_front_key = (
            private_kyc_storage.verify_upload_token(
                payload.nid_front_token,
                user_id=user.id,
                side="nid_front",
            )
            if payload.nid_front_token
            else existing.nid_front_key
        )
        nid_back_key = (
            private_kyc_storage.verify_upload_token(
                payload.nid_back_token,
                user_id=user.id,
                side="nid_back",
            )
            if payload.nid_back_token
            else existing.nid_back_key
        )
        if not nid_front_key or not nid_back_key:
            raise UnprocessableError(
                "Both front and back NID photos are required.",
                code="nid_photos_required",
                message_bn="এনআইডি-র সামনের ও পেছনের উভয় ছবি আপলোড করা আবশ্যক।",
            )
        slug = await _unique_shop_slug(
            db,
            payload.shop_slug or payload.shop_name,
            exclude_profile_id=existing.id,
        )
        existing.status = DropshipperStatus.PENDING.value
        existing.rejection_reason = None
        existing.resubmitted_at = datetime.now(UTC)
        existing.policy_version = accepted_version
        existing.policy_accepted_at = accepted_at
        existing.shop_slug = slug
        existing.shop_name = payload.shop_name
        existing.shop_phone = payload.shop_phone
        existing.contact_email = contact_email
        existing.shop_logo_url = payload.shop_logo_url
        existing.shop_address = payload.shop_address
        existing.business_url = payload.business_url
        nid_unchanged = (
            not payload.nid_front_token
            and not payload.nid_back_token
            and nid_norm == existing.nid_number_normalized
            and payload.nid_check_status is None
            and payload.nid_check_details is None
            and existing.nid_check_status is not None
        )
        existing.nid_number = payload.nid_number
        existing.nid_number_normalized = nid_norm
        if not nid_unchanged:
            existing.nid_check_status = nid_check_status
            existing.nid_check_details = nid_check_details
        # Never write public nid_front_url / nid_back_url; only store private keys.
        existing.nid_front_key = nid_front_key
        existing.nid_back_key = nid_back_key
        existing.payout_method = payload.payout_method.value
        existing.payout_account_number = payload.payout_account_number
        existing.payout_account_name = payload.payout_account_name
        existing.bank_name = payload.bank_name
        existing.bank_branch = payload.bank_branch
        if existing.referred_by_id is None and payload.referral_code:
            from app.services import dropship_referral_service

            existing.referred_by_id = await dropship_referral_service.resolve_referrer_by_code(
                db, payload.referral_code, applicant_user_id=user.id
            )
        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.APPLICATION_SUBMITTED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            status=DropshipperStatus.PENDING.value,
            metadata={
                "shop_name": existing.shop_name,
                "reapplied": True,
                "policy_version": accepted_version,
            },
        )
        await db.commit()
        await db.refresh(existing)
        await _notify_application_submitted(db, existing, is_reapply=True)
        referred_by_code = await _resolve_referred_by_code(db, existing)
        return _profile_read(existing, referred_by_code=referred_by_code)

    nid_front_key = (
        private_kyc_storage.verify_upload_token(
            payload.nid_front_token,
            user_id=user.id,
            side="nid_front",
        )
        if payload.nid_front_token
        else None
    )
    nid_back_key = (
        private_kyc_storage.verify_upload_token(
            payload.nid_back_token,
            user_id=user.id,
            side="nid_back",
        )
        if payload.nid_back_token
        else None
    )
    if not nid_front_key or not nid_back_key:
        raise UnprocessableError(
            "Both front and back NID photos are required.",
            code="nid_photos_required",
            message_bn="এনআইডি-র সামনের ও পেছনের উভয় ছবি আপলোড করা আবশ্যক।",
        )

    referred_by_id: uuid.UUID | None = None
    if payload.referral_code:
        from app.services import dropship_referral_service

        referred_by_id = await dropship_referral_service.resolve_referrer_by_code(
            db, payload.referral_code, applicant_user_id=user.id
        )

    slug = await _unique_shop_slug(db, payload.shop_slug or payload.shop_name)
    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.PENDING.value,
        tier=DropshipperTier.NEW.value,
        shop_slug=slug,
        shop_name=payload.shop_name,
        shop_phone=payload.shop_phone,
        contact_email=contact_email,
        shop_logo_url=payload.shop_logo_url,
        shop_address=payload.shop_address,
        business_url=payload.business_url,
        nid_number=payload.nid_number,
        nid_number_normalized=nid_norm,
        nid_check_status=nid_check_status,
        nid_check_details=nid_check_details,
        nid_front_key=nid_front_key,
        nid_back_key=nid_back_key,
        payout_method=payload.payout_method.value,
        payout_account_number=payload.payout_account_number,
        payout_account_name=payload.payout_account_name,
        bank_name=payload.bank_name,
        bank_branch=payload.bank_branch,
        policy_version=accepted_version,
        policy_accepted_at=accepted_at,
        referred_by_id=referred_by_id,
    )
    db.add(profile)
    await db.flush()
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.APPLICATION_SUBMITTED,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user.id,
        status=DropshipperStatus.PENDING.value,
        metadata={"shop_name": profile.shop_name, "reapplied": False},
    )
    await db.commit()
    await db.refresh(profile)
    await _notify_application_submitted(db, profile, is_reapply=False)
    referred_by_code = await _resolve_referred_by_code(db, profile)
    return _profile_read(profile, referred_by_code=referred_by_code)


async def _notify_application_submitted(
    db: AsyncSession,
    profile: DropshipperProfile,
    *,
    is_reapply: bool,
) -> None:
    label = "Re-application" if is_reapply else "New dropshipper application"
    await dropship_notification_service.notify_admin_dropship_event(
        db,
        event_type="application_submitted",
        title=f"{label}: {profile.shop_name}",
        body=f"{profile.shop_name} ({profile.shop_phone}) submitted a partner application.",
        telegram_lines=[
            f"Shop: {profile.shop_name}",
            f"Phone: {profile.shop_phone}",
            f"Type: {'Re-application' if is_reapply else 'New application'}",
        ],
        admin_path=f"/admin/dropshipping/partners/{profile.id}",
        entity_id=str(profile.id),
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=profile.user_id,
        category="account_security",
        title="Dropshipper application received",
        message=(
            f"We received your partner application for {profile.shop_name}. "
            "Our team will review it shortly."
        ),
        title_bn="ড্রপশিপার আবেদন গ্রহণ করা হয়েছে",
        message_bn=(
            f"{profile.shop_name}-এর জন্য আপনার পার্টনার আবেদন সফলভাবে জমা হয়েছে। "
            "আমাদের টিম শীঘ্রই এটি যাচাই করবে।"
        ),
        notif_type="dropshipper_application",
        url="/dropshipper/apply",
        commit=True,
    )


async def upload_partner_asset(
    db: AsyncSession,
    user: User,
    file: UploadFile,
    field: Literal["shop_logo", "nid_front", "nid_back"],
    *,
    api_base_url: str = "",
) -> DropshipperUploadResponse:
    """Guarded upload for dropshipper onboarding/profile assets.

    - ``nid_front`` / ``nid_back``: allowed ONLY during initial apply (no profile)
      or re-apply (status == rejected) while dropshipping applications are enabled.
      Stored ONLY in private KYC storage (never public ``/media``). Returns an
      opaque HMAC ``upload_token`` plus a short-lived signed ``preview_url`` (<= 10 min).
    - ``shop_logo``: allowed ONLY for applicants (when enabled) and active partners
      (not suspended). Stored in public ``/media/dropshippers/``.
    """
    settings_row = await get_settings_row(db)
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )

    if field in ("nid_front", "nid_back"):
        if not settings_row.enabled:
            raise PermissionDeniedError(
                "Dropshipping applications are currently paused",
                code="dropshipping_paused",
            )
        if profile is not None and profile.status != DropshipperStatus.REJECTED.value:
            raise PermissionDeniedError(
                "NID documents can only be uploaded while applying or re-applying",
                code="nid_upload_not_allowed",
            )
        data = await private_kyc_storage.read_kyc_image(file)
        private_kyc_storage.assert_nid_image_content_type(file.content_type, data)
        key = private_kyc_storage.store_kyc_image(data, user_id=user.id, side=field)
        upload_token = private_kyc_storage.create_upload_token(
            key,
            user_id=user.id,
            side=field,
        )
        preview_url, expires_at, _ttl = private_kyc_storage.create_signed_url(
            key,
            api_base_url=api_base_url,
        )
        return DropshipperUploadResponse(
            field=field,
            url=None,
            upload_token=upload_token,
            preview_url=preview_url,
            expires_at=expires_at,
        )

    # shop_logo guard: applicants (when enabled) and active partners only
    if profile is None:
        if not settings_row.enabled:
            raise PermissionDeniedError(
                "Dropshipping applications are currently paused",
                code="dropshipping_paused",
            )
    elif profile.status == DropshipperStatus.SUSPENDED.value:
        raise PermissionDeniedError(
            "Suspended dropshipper accounts cannot upload assets",
            code="account_suspended",
        )

    data = await private_kyc_storage.read_kyc_image(
        file,
        label="Logo",
        type_code="invalid_logo_file_type",
        size_code="logo_file_too_large",
    )
    url = image_storage.store_image(data, folder="dropshippers")
    return DropshipperUploadResponse(field="shop_logo", url=url)


def _build_nid_signed_urls(
    profile: DropshipperProfile,
    *,
    api_base_url: str = "",
) -> DropshipperNidSignedUrlsRead:
    ttl = private_kyc_storage.clamp_signed_ttl()
    front_url: str | None = None
    back_url: str | None = None
    expires_at: datetime | None = None

    if profile.nid_front_key:
        front_url, front_exp, ttl = private_kyc_storage.create_signed_url(
            profile.nid_front_key,
            api_base_url=api_base_url,
        )
        expires_at = front_exp
    if profile.nid_back_key:
        back_url, back_exp, ttl = private_kyc_storage.create_signed_url(
            profile.nid_back_key,
            api_base_url=api_base_url,
        )
        if expires_at is None:
            expires_at = back_exp

    return DropshipperNidSignedUrlsRead(
        profile_id=profile.id,
        nid_front_url=front_url,
        nid_back_url=back_url,
        expires_at=expires_at,
        expires_in_seconds=ttl,
        has_legacy_unmigrated_nid=_has_legacy_unmigrated_nid(profile),
    )


async def get_my_nid_signed_urls(
    db: AsyncSession,
    user: User,
    *,
    api_base_url: str = "",
) -> DropshipperNidSignedUrlsRead:
    """Owner-only short-lived signed URLs for the authenticated partner's own NIDs."""
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")
    return _build_nid_signed_urls(profile, api_base_url=api_base_url)


async def admin_get_partner_nid_signed_urls(
    db: AsyncSession,
    profile_id: uuid.UUID,
    actor: User,
    *,
    api_base_url: str = "",
) -> DropshipperNidSignedUrlsRead:
    """Admin-only (dropshipping:write) short-lived signed URLs for a partner's NIDs (audited)."""
    profile = await db.get(DropshipperProfile, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper partner not found")
    result = _build_nid_signed_urls(profile, api_base_url=api_base_url)
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_NID_URLS_VIEWED,
        target_type="dropshipper_profile",
        target_id=profile.id,
        metadata={
            "shop_slug": profile.shop_slug,
            "has_front": bool(result.nid_front_url),
            "has_back": bool(result.nid_back_url),
        },
    )
    await db.commit()
    logger.info(
        "admin_nid_urls_issued",
        actor_id=str(actor.id),
        profile_id=str(profile.id),
        has_front=bool(result.nid_front_url),
        has_back=bool(result.nid_back_url),
    )
    return result


async def update_profile(
    db: AsyncSession,
    user: User,
    payload: DropshipperProfileUpdate,
) -> DropshipperProfileRead:
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")
    if profile.status == DropshipperStatus.SUSPENDED.value:
        raise PermissionDeniedError("Suspended accounts cannot edit their profile")

    updates = payload.model_dump(exclude_unset=True)
    if updates.get("auto_forward_orders") is True and profile.auto_forward_locked:
        reason_suffix = (
            f" Reason: {profile.auto_forward_lock_reason}"
            if profile.auto_forward_lock_reason
            else ""
        )
        raise PermissionDeniedError(
            f"Auto-forward is locked by admin.{reason_suffix}",
            code="auto_forward_locked",
        )
    payout_fields = {
        "payout_method",
        "payout_account_number",
        "payout_account_name",
        "bank_name",
        "bank_branch",
    }
    payout_changed = False
    prev_auto_forward = profile.auto_forward_orders
    for key, value in updates.items():
        if key == "payout_method" and value is not None:
            new_val = value.value if isinstance(value, PayoutMethod) else str(value)
            if new_val != profile.payout_method:
                payout_changed = True
            setattr(profile, key, new_val)
        else:
            if key in payout_fields and getattr(profile, key) != value:
                payout_changed = True
            setattr(profile, key, value)
    if payout_changed:
        profile.payout_account_change_pending = True

    if "auto_forward_orders" in updates and profile.auto_forward_orders != prev_auto_forward:
        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.AUTO_FORWARD_SWITCHED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            status="enabled" if profile.auto_forward_orders else "disabled",
            metadata={"auto_forward_orders": profile.auto_forward_orders},
        )

    if payout_changed:
        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.PAYOUT_ACCOUNT_CHANGE_REQUESTED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            method=profile.payout_method,
            status="updated",
            metadata={"payout_method": profile.payout_method},
        )

    await db.commit()
    await db.refresh(profile)

    if payout_changed:
        await dropship_notification_service.notify_admin_dropship_event(
            db,
            event_type="payout_account_changed",
            title=f"Payout account changed: {profile.shop_name}",
            body=(
                f"{profile.shop_name} updated payout details to "
                f"{profile.payout_method.upper()} ({profile.payout_account_number})."
            ),
            telegram_lines=[
                f"Shop: {profile.shop_name} ({profile.shop_phone})",
                f"Method: {profile.payout_method.upper()}",
                f"Account: {profile.payout_account_number}",
            ],
            admin_path=f"/admin/dropshipping/partners/{profile.id}",
            entity_id=str(profile.id),
        )
        await dropship_notification_service.notify_partner_event(
            db,
            profile=profile,
            user_id=profile.user_id,
            category="account_security",
            title="Payout account updated",
            message=(
                f"Your payout account was updated to {profile.payout_method.upper()} "
                f"({profile.payout_account_number}). If you did not make this change, "
                "contact Implesia support immediately."
            ),
            title_bn="পেআউট অ্যাকাউন্ট আপডেট হয়েছে",
            message_bn=(
                f"আপনার পেআউট অ্যাকাউন্ট {profile.payout_method.upper()} "
                f"({profile.payout_account_number})-এ আপডেট করা হয়েছে। "
                "আপনি এটি না করে থাকলে এখনই ইমপ্লেসিয়া সাপোর্টে যোগাযোগ করুন।"
            ),
            notif_type="dropshipper_account_change",
            url="/dropshipper/settings",
            commit=True,
        )
    return _profile_read(profile)


async def get_notification_preferences(
    db: AsyncSession,
    user: User,
) -> PartnerNotificationPreferencesRead:
    from app.services import dropship_subscription_service

    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")
    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    items = dropship_notification_service.preferences_response_payload(
        profile.notification_preferences
    )
    if not eff.plan.allow_incomplete_recovery:
        for item in items:
            if item["category"] == "incomplete_checkouts":
                item["in_app"] = False
                item["push"] = False
    return PartnerNotificationPreferencesRead(
        items=[PartnerNotificationPrefItem(**item) for item in items]
    )


async def update_notification_preferences(
    db: AsyncSession,
    user: User,
    payload: PartnerNotificationPreferencesUpdate,
) -> PartnerNotificationPreferencesRead:
    from app.services import dropship_subscription_service

    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")
    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    current = dropship_notification_service.resolve_partner_preferences(
        profile.notification_preferences
    )
    for item in payload.items:
        if item.category in dropship_notification_service.LOCKED_CATEGORIES:
            continue
        if item.category == "incomplete_checkouts" and not eff.plan.allow_incomplete_recovery:
            continue
        if item.in_app is not None:
            current[item.category]["in_app"] = item.in_app
        if item.push is not None:
            current[item.category]["push"] = item.push
    # Always re-enforce locked categories before persisting.
    normalized = dropship_notification_service.resolve_partner_preferences(current)
    profile.notification_preferences = normalized
    await db.commit()
    await db.refresh(profile)
    items = dropship_notification_service.preferences_response_payload(
        profile.notification_preferences
    )
    if not eff.plan.allow_incomplete_recovery:
        for pref_item in items:
            if pref_item["category"] == "incomplete_checkouts":
                pref_item["in_app"] = False
                pref_item["push"] = False
    return PartnerNotificationPreferencesRead(
        items=[PartnerNotificationPrefItem(**item) for item in items]
    )


def _extract_catalog_media(product: Product) -> list[DropshipperCatalogMediaItem]:
    items: list[DropshipperCatalogMediaItem] = []
    seen_urls: set[str] = set()
    if product.image_src:
        items.append(
            DropshipperCatalogMediaItem(
                kind="image",
                url=product.image_src,
                alt=product.image_alt or product.title,
            )
        )
        seen_urls.add(product.image_src)
    raw_gallery = (product.content or {}).get("gallery")
    if isinstance(raw_gallery, list):
        for entry in raw_gallery:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("kind") or "image"
            if kind not in {"image", "video", "youtube"}:
                kind = "image"
            src = str(entry.get("src") or "").strip()
            yt_id = str(entry.get("youtube_id") or "").strip()
            thumb = str(entry.get("thumbnail") or "").strip()
            alt = str(entry.get("alt") or "")
            if kind == "youtube" and yt_id:
                url = f"https://www.youtube.com/watch?v={yt_id}"
                if url not in seen_urls:
                    seen_urls.add(url)
                    items.append(
                        DropshipperCatalogMediaItem(
                            kind="youtube",
                            url=url,
                            youtube_id=yt_id,
                            thumbnail=thumb,
                            alt=alt,
                        )
                    )
            elif src and src not in seen_urls:
                seen_urls.add(src)
                items.append(
                    DropshipperCatalogMediaItem(
                        kind=kind,
                        url=src,
                        thumbnail=thumb,
                        alt=alt,
                    )
                )
    return items


async def list_catalog(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 24,
) -> DropshipperCatalogResponse:
    page = max(1, page)
    page_size = max(1, min(page_size, 60))

    index = await category_service.load_index(db)
    conditions: list[Any] = [
        Product.published.is_(True),
        Product.allow_dropshipping.is_(True),
        Product.dropship_price.is_not(None),
    ]
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Product.title).like(needle),
                func.lower(Product.slug).like(needle),
                func.lower(Product.subtitle).like(needle),
            )
        )
    if category and category.strip():
        cat_token = category.strip().lower()
        matching_ids: set[uuid.UUID] = set()
        for node in index.by_id.values():
            if node.slug.lower() == cat_token or str(node.id) == cat_token:
                matching_ids.update(index.descendants(node.id))
        if matching_ids:
            conditions.append(Product.category_id.in_(matching_ids))
        else:
            return DropshipperCatalogResponse(
                items=[], total=0, page=page, page_size=page_size, pages=1
            )

    total = int(await db.scalar(select(func.count()).select_from(Product).where(*conditions)) or 0)
    pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    offset = (page - 1) * page_size

    products = list(
        (
            await db.scalars(
                select(Product)
                .where(*conditions)
                .order_by(Product.sort_order.asc(), Product.created_at.desc())
                .offset(offset)
                .limit(page_size)
            )
        ).all()
    )

    product_ids = [p.id for p in products]
    variants_by_product: dict[uuid.UUID, list[ProductVariant]] = {}
    if product_ids:
        v_rows = (
            await db.scalars(
                select(ProductVariant)
                .where(
                    ProductVariant.product_id.in_(product_ids),
                    ProductVariant.is_active.is_(True),
                )
                .order_by(ProductVariant.sort_order.asc())
            )
        ).all()
        for row in v_rows:
            variants_by_product.setdefault(row.product_id, []).append(row)

    ds_settings = await get_settings_row(db)
    result_items: list[DropshipperCatalogProduct] = []
    for p in products:
        assert p.dropship_price is not None
        cat_node = index.by_id.get(p.category_id) if p.category_id else None
        content = product_service.content_of(p)
        v_items = [
            DropshipperCatalogVariant(
                id=v.id,
                options=dict(v.options),
                label=variant_service.label_of(content, v.options),
                sku=v.sku,
                dropship_price=(
                    v.dropship_price if v.dropship_price is not None else p.dropship_price
                ),
                suggested_retail_price=v.price,
                stock_quantity=v.quantity,
                weight_grams=v.weight_grams if v.weight_grams is not None else p.weight_grams,
                is_active=v.is_active,
            )
            for v in variants_by_product.get(p.id, [])
        ]
        effective_suggested = (
            p.dropship_suggested_price if p.dropship_suggested_price is not None else p.price
        )
        default_sell, min_profitable, est_fees, est_profit = compute_default_catalog_selling_price(
            p.dropship_price,
            suggested_retail=p.price,
            dropship_suggested_price=p.dropship_suggested_price,
            min_sell_price=p.min_sell_price,
            platform_fee_percent=ds_settings.platform_fee_percent,
            packaging_fee_flat=ds_settings.packaging_fee_flat,
        )
        result_items.append(
            DropshipperCatalogProduct(
                id=p.id,
                slug=p.slug,
                sku=p.sku,
                title=p.title,
                subtitle=p.subtitle,
                category_id=p.category_id,
                category_slug=cat_node.slug if cat_node else (p.category or ""),
                category_name=cat_node.name if cat_node else "",
                dropship_price=p.dropship_price,
                dropship_suggested_price=p.dropship_suggested_price,
                dropship_notes=p.dropship_notes,
                suggested_retail_price=effective_suggested,
                default_selling_price=default_sell,
                min_profitable_price=min_profitable,
                estimated_fees=est_fees,
                estimated_profit=est_profit,
                suggested_retail_below_wholesale=bool(effective_suggested < p.dropship_price),
                min_sell_price=p.min_sell_price,
                max_sell_price=p.max_sell_price,
                stock_quantity=p.quantity,
                weight_grams=p.weight_grams,
                status=p.status,
                has_variants=p.has_variants,
                image_src=p.image_src,
                is_verified=bool(p.is_verified),
                warranty_months=int(p.warranty_months or 0),
                warranty_type=p.warranty_type or "none",
                media=_extract_catalog_media(p),
                variants=v_items,
            )
        )

    return DropshipperCatalogResponse(
        items=result_items,
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def get_catalog_product(
    db: AsyncSession,
    *,
    product_ref: str,
) -> DropshipperCatalogProductDetail:
    """Return a single dropshippable catalog product by UUID or slug (read-only).

    NEVER exposes internal cost_price or supplier_id.
    """
    ref = product_ref.strip()
    if not ref:
        raise NotFoundError("Catalog product not found")

    conditions: list[Any] = [
        Product.published.is_(True),
        Product.allow_dropshipping.is_(True),
        Product.dropship_price.is_not(None),
    ]
    parsed_uuid: uuid.UUID | None = None
    try:
        parsed_uuid = uuid.UUID(ref)
    except ValueError:
        parsed_uuid = None

    if parsed_uuid is not None:
        conditions.append(Product.id == parsed_uuid)
    else:
        conditions.append(Product.slug == ref)

    p = await db.scalar(select(Product).where(*conditions).limit(1))
    if p is None or p.dropship_price is None:
        raise NotFoundError("Catalog product not found")

    index = await category_service.load_index(db)
    cat_node = index.by_id.get(p.category_id) if p.category_id else None
    content = product_service.content_of(p)
    v_rows = list(
        (
            await db.scalars(
                select(ProductVariant)
                .where(
                    ProductVariant.product_id == p.id,
                    ProductVariant.is_active.is_(True),
                )
                .order_by(ProductVariant.sort_order.asc())
            )
        ).all()
    )
    v_items = [
        DropshipperCatalogVariant(
            id=v.id,
            options=dict(v.options),
            label=variant_service.label_of(content, v.options),
            sku=v.sku,
            dropship_price=(v.dropship_price if v.dropship_price is not None else p.dropship_price),
            suggested_retail_price=v.price,
            stock_quantity=v.quantity,
            weight_grams=v.weight_grams if v.weight_grams is not None else p.weight_grams,
            is_active=v.is_active,
        )
        for v in v_rows
    ]
    ds_settings = await get_settings_row(db)
    effective_suggested = (
        p.dropship_suggested_price if p.dropship_suggested_price is not None else p.price
    )
    default_sell, min_profitable, est_fees, est_profit = compute_default_catalog_selling_price(
        p.dropship_price,
        suggested_retail=p.price,
        dropship_suggested_price=p.dropship_suggested_price,
        min_sell_price=p.min_sell_price,
        platform_fee_percent=ds_settings.platform_fee_percent,
        packaging_fee_flat=ds_settings.packaging_fee_flat,
    )
    return DropshipperCatalogProductDetail(
        id=p.id,
        slug=p.slug,
        sku=p.sku,
        title=p.title,
        subtitle=p.subtitle,
        category_id=p.category_id,
        category_slug=cat_node.slug if cat_node else (p.category or ""),
        category_name=cat_node.name if cat_node else "",
        dropship_price=p.dropship_price,
        dropship_suggested_price=p.dropship_suggested_price,
        dropship_notes=p.dropship_notes,
        suggested_retail_price=effective_suggested,
        default_selling_price=default_sell,
        min_profitable_price=min_profitable,
        estimated_fees=est_fees,
        estimated_profit=est_profit,
        suggested_retail_below_wholesale=bool(effective_suggested < p.dropship_price),
        min_sell_price=p.min_sell_price,
        max_sell_price=p.max_sell_price,
        stock_quantity=p.quantity,
        weight_grams=p.weight_grams,
        status=p.status,
        has_variants=p.has_variants,
        image_src=p.image_src,
        is_verified=bool(p.is_verified),
        warranty_months=int(p.warranty_months or 0),
        warranty_type=p.warranty_type or "none",
        media=_extract_catalog_media(p),
        variants=v_items,
        tagline=content.tagline,
        description=content.description,
        highlights=list(content.highlights),
        specs=[
            {"label": item.label, "value": item.value, "group": item.group or ""}
            for item in content.specs
        ],
        warranty_covered_bn=p.warranty_covered_bn or "",
        warranty_covered_en=p.warranty_covered_en or "",
        warranty_excluded_bn=p.warranty_excluded_bn or "",
        warranty_excluded_en=p.warranty_excluded_en or "",
        warranty_claim_window_days=int(p.warranty_claim_window_days or 7),
        warranty_handler=p.warranty_handler or "implesia",
        platform_fee_percent=float(ds_settings.platform_fee_percent),
        packaging_fee_flat=int(ds_settings.packaging_fee_flat),
    )


def compute_default_catalog_selling_price(
    wholesale: int,
    *,
    suggested_retail: int | None,
    dropship_suggested_price: int | None = None,
    min_sell_price: int | None,
    platform_fee_percent: Decimal | float | int,
    packaging_fee_flat: int,
    default_margin_percent: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute (default_selling_price, min_profitable_price, estimated_fees, estimated_profit).

    Prefers admin-configured `dropship_suggested_price` over `suggested_retail` when set.
    Uses that primary suggested price when it is strictly above (wholesale + fees); otherwise
    adds default_margin_percent (default from config) on top of (wholesale + fees).
    Never drops below min_sell_price when configured.
    """
    margin_pct = (
        app_settings.dropship_default_catalog_margin_percent
        if default_margin_percent is None
        else default_margin_percent
    )
    platform_fee_only = int(round(wholesale * float(platform_fee_percent) / 100.0))
    estimated_fees = platform_fee_only + int(packaging_fee_flat)
    min_profitable = wholesale + estimated_fees
    primary_suggested = (
        dropship_suggested_price if dropship_suggested_price is not None else suggested_retail
    )
    if primary_suggested is not None and primary_suggested > min_profitable:
        default_sell = int(primary_suggested)
    else:
        margin_amount = int(round(wholesale * float(margin_pct) / 100.0))
        if margin_pct > 0 and margin_amount < 1:
            margin_amount = 1
        default_sell = min_profitable + margin_amount
    if min_sell_price is not None and min_sell_price > default_sell:
        default_sell = int(min_sell_price)
    estimated_profit = default_sell - min_profitable
    return default_sell, min_profitable, estimated_fees, estimated_profit


async def _notify_partner_status(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    title: str,
    message: str,
    title_bn: str | None = None,
    message_bn: str | None = None,
    notif_type: str = "dropshipper_status",
    action_url: str | None = None,
) -> None:
    lang = await notification_service.resolve_user_language(db, user_id, fallback="bn")
    chosen_title = title_bn if lang == "bn" and title_bn else title
    chosen_message = message_bn if lang == "bn" and message_bn else message
    stored_action_url = notification_service.clip_action_url(action_url)
    notification = CustomerNotification(
        user_id=user_id,
        order_id=None,
        type=notif_type,
        title=chosen_title[:160],
        message=chosen_message[:1000],
        language=lang,
        is_read=False,
        action_url=stored_action_url,
    )
    db.add(notification)
    await db.commit()
    await db.refresh(notification)

    unread_count = await notification_service.count_unread_notifications(db, user_id)
    channel = user_channel(user_id)
    await realtime_hub.publish(
        channel,
        "notification.created",
        notification_service.notification_created_payload(notification, unread_count=unread_count),
    )
    await realtime_hub.publish(
        channel,
        "notification.unread",
        {"unread_count": unread_count},
    )
    from app.services import push_service

    if push_service.is_configured():
        push_url = stored_action_url or "/dropshipper"
        push_service.schedule_push_to_users(
            None,
            [user_id],
            "customer",
            push_service.build_push_payload(
                title=notification.title,
                body=notification.message,
                url=push_url,
                tag=f"implesia-dropshipper-{notification.id}",
                scope="customer",
                can_quick_reply=False,
                action_url=notification.action_url,
            ),
        )


async def admin_overview(db: AsyncSession) -> AdminDropshippingOverview:
    settings_row = await get_settings_row(db)
    grouped = (
        await db.execute(
            select(DropshipperProfile.status, func.count()).group_by(DropshipperProfile.status)
        )
    ).all()
    counts: dict[str, int] = {str(status): int(cnt) for status, cnt in grouped}
    balances = (
        await db.execute(
            select(
                func.coalesce(func.sum(DropshipperProfile.pending_balance), 0),
                func.coalesce(func.sum(DropshipperProfile.available_balance), 0),
                func.coalesce(func.sum(DropshipperProfile.locked_withdrawal_balance), 0),
            )
        )
    ).one()
    catalog_count = int(
        await db.scalar(
            select(func.count())
            .select_from(Product)
            .where(
                Product.published.is_(True),
                Product.allow_dropshipping.is_(True),
                Product.dropship_price.is_not(None),
            )
        )
        or 0
    )
    return AdminDropshippingOverview(
        enabled=settings_row.enabled,
        total_partners=sum(counts.values()),
        pending_count=counts.get(DropshipperStatus.PENDING.value, 0),
        approved_count=counts.get(DropshipperStatus.APPROVED.value, 0),
        rejected_count=counts.get(DropshipperStatus.REJECTED.value, 0),
        suspended_count=counts.get(DropshipperStatus.SUSPENDED.value, 0),
        catalog_products_count=catalog_count,
        total_pending_balance=int(balances[0] or 0),
        total_available_balance=int(balances[1] or 0),
        total_locked_balance=int(balances[2] or 0),
    )


async def admin_list_partners(
    db: AsyncSession,
    *,
    status: str | None = None,
    tier: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> AdminDropshipperListResponse:
    page = max(1, page)
    page_size = max(1, min(page_size, 100))

    conditions = []
    if status and status != "all":
        conditions.append(DropshipperProfile.status == status)
    if tier and tier != "all":
        conditions.append(DropshipperProfile.tier == tier)
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(DropshipperProfile.shop_name).like(needle),
                func.lower(DropshipperProfile.shop_slug).like(needle),
                func.lower(func.coalesce(DropshipperStore.slug, "")).like(needle),
                func.lower(DropshipperProfile.shop_phone).like(needle),
                func.lower(User.full_name).like(needle),
                func.lower(func.coalesce(User.email, "")).like(needle),
                func.lower(func.coalesce(User.phone, "")).like(needle),
            )
        )

    total = int(
        await db.scalar(
            select(func.count())
            .select_from(DropshipperProfile)
            .join(User, User.id == DropshipperProfile.user_id)
            .outerjoin(DropshipperStore, DropshipperStore.profile_id == DropshipperProfile.id)
            .where(*conditions)
        )
        or 0
    )
    pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    rows = (
        await db.execute(
            select(DropshipperProfile, User, DropshipperStore)
            .join(User, User.id == DropshipperProfile.user_id)
            .outerjoin(DropshipperStore, DropshipperStore.profile_id == DropshipperProfile.id)
            .where(*conditions)
            .order_by(DropshipperProfile.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    settings_row = await get_settings_row(db)
    from app.models.order import Order  # local import avoids circular import

    user_ids = [profile.user_id for profile, _user, _store in rows]
    cancelled_map: dict[uuid.UUID, int] = {}
    if user_ids:
        cancel_rows = (
            await db.execute(
                select(Order.dropshipper_id, func.count(Order.id))
                .where(
                    Order.dropshipper_id.in_(user_ids),
                    Order.status == "cancelled",
                )
                .group_by(Order.dropshipper_id)
            )
        ).all()
        cancelled_map = {uid: int(cnt) for uid, cnt in cancel_rows if uid is not None}

    items = [
        _partner_read(
            profile,
            user,
            store,
            cancelled_count=cancelled_map.get(profile.user_id, 0),
            settings_row=settings_row,
        )
        for profile, user, store in rows
    ]
    return AdminDropshipperListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def _load_partner_pair(
    db: AsyncSession, profile_id: uuid.UUID
) -> tuple[DropshipperProfile, User]:
    row = (
        await db.execute(
            select(DropshipperProfile, User)
            .join(User, User.id == DropshipperProfile.user_id)
            .where(DropshipperProfile.id == profile_id)
        )
    ).first()
    if row is None:
        raise NotFoundError("Dropshipper partner not found")
    return row[0], row[1]


async def admin_get_partner(db: AsyncSession, profile_id: uuid.UUID) -> AdminDropshipperPartnerRead:
    from app.models.order import Order

    profile, user = await _load_partner_pair(db, profile_id)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.profile_id == profile.id)
    )
    settings_row = await get_settings_row(db)
    cancelled_count = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id == profile.user_id,
                Order.status == "cancelled",
            )
        )
        or 0
    )
    dup_nid = False
    if profile.nid_number_normalized:
        dup_id = await db.scalar(
            select(DropshipperProfile.id)
            .where(
                DropshipperProfile.nid_number_normalized == profile.nid_number_normalized,
                DropshipperProfile.id != profile.id,
            )
            .limit(1)
        )
        dup_nid = dup_id is not None
    return _partner_read(
        profile,
        user,
        store,
        cancelled_count=cancelled_count,
        settings_row=settings_row,
        duplicate_nid_warning=dup_nid,
    )


async def admin_approve_partner(
    db: AsyncSession,
    profile_id: uuid.UUID,
    actor: User,
) -> AdminDropshipperPartnerRead:
    await permission_service.ensure_system_roles(db)
    profile, user = await _load_partner_pair(db, profile_id)

    profile.status = DropshipperStatus.APPROVED.value
    profile.rejection_reason = None
    profile.approved_at = datetime.now(UTC)
    profile.approved_by = actor.id

    # Upgrade role to `dropshipper` ONLY if user is currently `customer` — NEVER downgrade staff!
    role_upgraded = False
    if user.role == UserRole.CUSTOMER.value:
        user.role = UserRole.DROPSHIPPER.value
        role_upgraded = True

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_APPROVED,
        target_type="dropshipper_profile",
        target_id=str(profile.id),
        metadata={
            "user_id": str(user.id),
            "shop_name": profile.shop_name,
            "shop_slug": profile.shop_slug,
            "role_upgraded": role_upgraded,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.APPLICATION_APPROVED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        status=DropshipperStatus.APPROVED.value,
        metadata={"shop_name": profile.shop_name, "shop_slug": profile.shop_slug},
    )
    from app.services import dropship_referral_service, storefront_revalidation

    await dropship_referral_service.ensure_partner_referral_code(db, profile, commit=False)
    storefront_revalidation.mark_plan_changed(db, dropshipper_id=user.id)
    await db.commit()
    await db.refresh(profile)
    await db.refresh(user)

    await _notify_partner_status(
        db,
        user.id,
        title="Dropshipper Application Approved",
        message=(
            f"Congratulations! Your shop “{profile.shop_name}” has been approved. "
            "You can now access the wholesale dropshipping catalog."
        ),
        title_bn="ড্রপশিপার আবেদন অনুমোদিত হয়েছে",
        message_bn=(
            f"অভিনন্দন! আপনার শপ “{profile.shop_name}” অনুমোদিত হয়েছে। "
            "এখন আপনি হোলসেল ক্যাটালগ থেকে অর্ডার দিতে পারবেন।"
        ),
    )
    await realtime_hub.publish(
        user_channel(user.id),
        "dropshipper.status_changed",
        {
            "profile_id": str(profile.id),
            "status": profile.status,
            "shop_name": profile.shop_name,
            "shop_slug": profile.shop_slug,
            "rejection_reason": None,
        },
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _partner_read(profile, user)


async def admin_reject_partner(
    db: AsyncSession,
    profile_id: uuid.UUID,
    reason: str,
    actor: User,
) -> AdminDropshipperPartnerRead:
    from app.models.dropshipping import DropshipperAdminNote

    profile, user = await _load_partner_pair(db, profile_id)
    cleaned = reason.strip()
    profile.status = DropshipperStatus.REJECTED.value
    profile.rejection_reason = cleaned

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_REJECTED,
        target_type="dropshipper_profile",
        target_id=str(profile.id),
        metadata={"user_id": str(user.id), "reason": cleaned},
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.APPLICATION_REJECTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        status=DropshipperStatus.REJECTED.value,
        reason=cleaned,
    )
    if cleaned:
        db.add(
            DropshipperAdminNote(
                profile_id=profile.id,
                dropshipper_id=profile.user_id,
                author_id=actor.id,
                body=f"[Rejection reason] {cleaned}",
            )
        )
    await db.commit()
    await db.refresh(profile)

    await _notify_partner_status(
        db,
        user.id,
        title="Dropshipper Application Rejected",
        message=(
            f"Your dropshipping application for “{profile.shop_name}” was not approved. "
            f"Reason: {cleaned}"
        ),
        title_bn="ড্রপশিপার আবেদন অনুমোদিত হয়নি",
        message_bn=(f"আপনার “{profile.shop_name}” শপের আবেদন অনুমোদিত হয়নি। কারণ: {cleaned}"),
        action_url="/dropshipper/apply",
    )
    await realtime_hub.publish(
        user_channel(user.id),
        "dropshipper.status_changed",
        {
            "profile_id": str(profile.id),
            "status": profile.status,
            "shop_name": profile.shop_name,
            "shop_slug": profile.shop_slug,
            "rejection_reason": cleaned,
        },
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _partner_read(profile, user)


async def admin_suspend_partner(
    db: AsyncSession,
    profile_id: uuid.UUID,
    reason: str,
    actor: User,
) -> AdminDropshipperPartnerRead:
    profile, user = await _load_partner_pair(db, profile_id)
    cleaned = reason.strip()
    profile.status = DropshipperStatus.SUSPENDED.value
    if cleaned:
        profile.rejection_reason = cleaned

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_SUSPENDED,
        target_type="dropshipper_profile",
        target_id=str(profile.id),
        metadata={"user_id": str(user.id), "reason": cleaned},
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.ACCOUNT_SUSPENDED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        status=DropshipperStatus.SUSPENDED.value,
        reason=cleaned or None,
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_plan_changed(db, dropshipper_id=user.id)
    await db.commit()
    await db.refresh(profile)

    await _notify_partner_status(
        db,
        user.id,
        title="Dropshipper Account Suspended",
        message=(
            f"Your dropshipping account “{profile.shop_name}” has been suspended."
            + (f" Reason: {cleaned}" if cleaned else "")
        ),
        title_bn="ড্রপশিপার অ্যাকাউন্ট স্থগিত করা হয়েছে",
        message_bn=(
            f"আপনার “{profile.shop_name}” ড্রপশিপিং অ্যাকাউন্ট স্থগিত করা হয়েছে।"
            + (f" কারণ: {cleaned}" if cleaned else "")
        ),
    )
    return _partner_read(profile, user)


async def admin_reactivate_partner(
    db: AsyncSession,
    profile_id: uuid.UUID,
    actor: User,
) -> AdminDropshipperPartnerRead:
    profile, user = await _load_partner_pair(db, profile_id)
    profile.status = DropshipperStatus.APPROVED.value
    profile.rejection_reason = None
    if profile.approved_at is None:
        profile.approved_at = datetime.now(UTC)
        profile.approved_by = actor.id

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_REACTIVATED,
        target_type="dropshipper_profile",
        target_id=str(profile.id),
        metadata={"user_id": str(user.id), "shop_name": profile.shop_name},
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.ACCOUNT_REACTIVATED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        status=DropshipperStatus.APPROVED.value,
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_plan_changed(db, dropshipper_id=user.id)
    await db.commit()
    await db.refresh(profile)

    await _notify_partner_status(
        db,
        user.id,
        title="Dropshipper Account Reactivated",
        message=(
            f"Your dropshipping account “{profile.shop_name}” has been reactivated. "
            "You can continue placing wholesale orders."
        ),
        title_bn="ড্রপশিপার অ্যাকাউন্ট পুনরায় চালু হয়েছে",
        message_bn=(
            f"আপনার “{profile.shop_name}” ড্রপশিপিং অ্যাকাউন্ট পুনরায় চালু করা হয়েছে। "
            "এখন আবার হোলসেল অর্ডার দিতে পারবেন।"
        ),
    )
    return _partner_read(profile, user)


async def admin_set_auto_forward_lock(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    locked: bool,
    reason: str,
    actor: User,
) -> AdminDropshipperPartnerRead:
    """Lock auto-forward OFF for a partner (reason required, audited) or unlock it."""
    profile, user = await _load_partner_pair(db, profile_id)
    cleaned = reason.strip()
    now = datetime.now(UTC)

    if locked:
        profile.auto_forward_locked = True
        profile.auto_forward_orders = False
        profile.auto_forward_lock_reason = cleaned
        profile.auto_forward_locked_at = now
        profile.auto_forward_locked_by = actor.id
        action = AuditAction.DROPSHIPPER_AUTO_FORWARD_LOCKED
    else:
        profile.auto_forward_locked = False
        profile.auto_forward_lock_reason = None
        profile.auto_forward_locked_at = None
        profile.auto_forward_locked_by = None
        action = AuditAction.DROPSHIPPER_AUTO_FORWARD_UNLOCKED

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=action,
        target_type="dropshipper_profile",
        target_id=str(profile.id),
        metadata={
            "user_id": str(user.id),
            "shop_name": profile.shop_name,
            "locked": locked,
            "reason": cleaned,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.AUTO_FORWARD_LOCKED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        status="locked" if locked else "unlocked",
        reason=cleaned or None,
        metadata={"locked": locked},
    )
    await db.commit()
    await db.refresh(profile)

    if locked:
        await _notify_partner_status(
            db,
            user.id,
            title="Auto-Forward Locked OFF by Admin",
            message=(
                f"Automatic order forwarding to Implesia has been locked OFF for "
                f"“{profile.shop_name}”. Reason: {cleaned}. "
                "Please confirm and send storefront orders manually."
            ),
            title_bn="অটো-ফরওয়ার্ড অ্যাডমিন দ্বারা বন্ধ (লক) করা হয়েছে",
            message_bn=(
                f"আপনার “{profile.shop_name}” শপের অটো-ফরওয়ার্ড সুবিধা অ্যাডমিন বন্ধ করেছেন। "
                f"কারণ: {cleaned}। এখন থেকে স্টোরফ্রন্ট অর্ডার নিজে কনফার্ম করে ইমপ্লেসিয়ায় পাঠান।"
            ),
        )
    else:
        await _notify_partner_status(
            db,
            user.id,
            title="Auto-Forward Lock Removed",
            message=(
                f"The admin lock on automatic order forwarding for “{profile.shop_name}” "
                "has been removed. You can re-enable it from Shop Settings if desired."
            ),
            title_bn="অটো-ফরওয়ার্ড লক তুলে নেওয়া হয়েছে",
            message_bn=(
                f"আপনার “{profile.shop_name}” শপের অটো-ফরওয়ার্ড লক তুলে নেওয়া হয়েছে। "
                "চাইলে শপ সেটিংস থেকে আবার চালু করতে পারবেন।"
            ),
        )
    return _partner_read(profile, user)


def _warning_read(
    row: DropshipperWarning, *, created_by_name: str | None = None
) -> DropshipperWarningRead:
    sev: Literal["warning", "final_warning", "hold_notice"] = (
        row.severity  # type: ignore[assignment]
        if row.severity in ("warning", "final_warning", "hold_notice")
        else "warning"
    )
    return DropshipperWarningRead(
        id=row.id,
        profile_id=row.profile_id,
        dropshipper_id=row.dropshipper_id,
        severity=sev,
        reason_code=row.reason_code,
        title=row.title,
        message=row.message,
        email_sent=bool(row.email_sent),
        created_by=row.created_by,
        created_by_name=created_by_name,
        acknowledged_at=getattr(row, "acknowledged_at", None),
        created_at=row.created_at,
    )


async def admin_send_partner_warning(
    db: AsyncSession,
    profile_id: uuid.UUID,
    payload: AdminDropshipperWarningCreate,
    *,
    admin_user: User,
) -> DropshipperWarningRead:
    """Issue a non-banning admin warning/notice to a dropshipper partner.

    Increments `warning_count`, updates `last_warning_at`, records an immutable
    `dropshipper_warnings` audit row, sends an in-app partner notification, and
    attempts a free email via `email_service` (gracefully catching any SMTP
    failure and saving `email_sent=False`). Never auto-bans.
    """
    from app.services import email_service, notification_service

    profile, user = await _load_partner_pair(db, profile_id)
    now = datetime.now(UTC)

    title = payload.title.strip()
    message = payload.message.strip()
    reason_code = re.sub(r"[^a-z0-9_]+", "_", payload.reason_code.strip().lower()).strip("_")
    if not reason_code:
        reason_code = "custom"

    profile.warning_count = int(getattr(profile, "warning_count", 0) or 0) + 1
    profile.last_warning_at = now

    warning = DropshipperWarning(
        profile_id=profile.id,
        dropshipper_id=profile.user_id,
        severity=payload.severity,
        reason_code=reason_code[:48],
        title=title[:180],
        message=message[:2000],
        email_sent=False,
        created_by=admin_user.id,
    )
    db.add(warning)
    await db.flush()

    sev_bn = {
        "warning": "নীতিমালা সতর্কতা",
        "final_warning": "চূড়ান্ত সতর্কতা",
        "hold_notice": "হোল্ড নোটিশ",
    }.get(payload.severity, "নীতিমালা সতর্কতা")

    await notification_service.create_dropshipper_notification(
        db,
        profile.user_id,
        title=title,
        message=message,
        title_bn=f"[{sev_bn}] {title}",
        message_bn=message,
        notif_type="dropshipper_warning",
        url="/dropshipper",
        commit=False,
    )

    recipient_email = (profile.contact_email or user.email or "").strip()
    if recipient_email:
        try:
            lang = await notification_service.resolve_user_language(
                db, profile.user_id, fallback="bn"
            )
            base_url = (app_settings.admin_base_url or "https://implesia.com").rstrip("/")
            sent = await email_service.send_email(
                to_email=recipient_email,
                template="dropshipper_warning",
                language=lang,
                context={
                    "shop_name": profile.shop_name,
                    "severity": payload.severity,
                    "title": title,
                    "message": message,
                    "dashboard_url": f"{base_url}/dropshipper",
                },
            )
            warning.email_sent = bool(sent)
        except Exception as exc:
            logger.warning(
                "dropshipper_warning_email_failed",
                profile_id=str(profile.id),
                error_type=type(exc).__name__,
            )
            warning.email_sent = False

    from app.services import admin_dropshipper_console_service

    await admin_dropshipper_console_service.record_account_event(
        db,
        dropshipper_id=profile.user_id,
        event_type="warning_sent",
        summary=f"[{payload.severity}] {title}",
        actor_id=admin_user.id,
        details={
            "warning_id": str(warning.id),
            "severity": payload.severity,
            "reason_code": reason_code[:48],
            "title": title[:180],
            "email_sent": warning.email_sent,
        },
    )

    await db.commit()
    await db.refresh(warning)
    return _warning_read(warning, created_by_name=admin_user.full_name)


async def admin_list_partner_warnings(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    limit: int = 50,
) -> DropshipperWarningListResponse:
    await _load_partner_pair(db, profile_id)
    total = int(
        await db.scalar(
            select(func.count(DropshipperWarning.id)).where(
                DropshipperWarning.profile_id == profile_id
            )
        )
        or 0
    )
    rows = (
        await db.execute(
            select(DropshipperWarning, User.full_name)
            .outerjoin(User, User.id == DropshipperWarning.created_by)
            .where(DropshipperWarning.profile_id == profile_id)
            .order_by(DropshipperWarning.created_at.desc())
            .limit(max(1, min(limit, 100)))
        )
    ).all()
    items = [_warning_read(w, created_by_name=admin_name) for w, admin_name in rows]
    return DropshipperWarningListResponse(items=items, total=total)


async def list_my_warnings(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    limit: int = 10,
) -> DropshipperWarningListResponse:
    total = int(
        await db.scalar(
            select(func.count(DropshipperWarning.id)).where(
                DropshipperWarning.dropshipper_id == user_id
            )
        )
        or 0
    )
    rows = (
        (
            await db.execute(
                select(DropshipperWarning)
                .where(DropshipperWarning.dropshipper_id == user_id)
                .order_by(DropshipperWarning.created_at.desc())
                .limit(max(1, min(limit, 50)))
            )
        )
        .scalars()
        .all()
    )
    items = [_warning_read(w) for w in rows]
    return DropshipperWarningListResponse(items=items, total=total)


async def partner_acknowledge_warning(
    db: AsyncSession,
    user_id: uuid.UUID,
    warning_id: uuid.UUID,
) -> DropshipperWarningRead:
    """Idempotently record when a partner acknowledges an admin warning."""
    warning = await db.scalar(
        select(DropshipperWarning).where(
            DropshipperWarning.id == warning_id,
            DropshipperWarning.dropshipper_id == user_id,
        )
    )
    if warning is None:
        raise NotFoundError("Warning not found.")
    if warning.acknowledged_at is None:
        warning.acknowledged_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(warning)
    return _warning_read(warning)
