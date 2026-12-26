"""Pydantic schemas for Dropshipping onboarding, catalog, and admin partner management."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.models.dropshipping import (
    DropshipperStatus,
    DropshipperTier,
    PayoutMethod,
    PayoutRequestStatus,
    RtoChargeMode,
    TopupRequestStatus,
    WalletBucket,
    WalletEntryType,
)
from app.schemas.product import clean_line, clean_media_ref


class DropshippingSettingsRead(BaseModel):
    enabled: bool
    registration_fee: int
    new_seller_max_active_orders: int
    trusted_delivery_threshold: int
    trusted_max_rto_percent: int = 30
    negative_wallet_limit: int
    payout_unlock_days: int
    require_cod_reconciled: bool
    min_withdrawal_amount: int
    rto_charge_mode: RtoChargeMode
    rto_fixed_fee: int
    platform_fee_percent: int
    packaging_fee_flat: int
    subscription_grace_days: int = 7
    subscription_expiry_policy: Literal["downgrade_to_free", "hold_new_orders"] = (
        "downgrade_to_free"
    )
    expiry_reminder_days: str = "7,3,1"
    pending_partner_remind_hours: int = 24
    pending_partner_autocancel_hours: int = 48
    launch_free_mode: bool = False
    launch_notice_days: int = 14
    launch_free_ends_at: datetime | None = None
    notify_partners_on_low_stock: bool = False
    low_stock_threshold: int = 5
    default_reorder_lead_days: int = 7
    onboarding_help_video_url: str | None = None
    approval_review_time_bn: str = "২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই"
    approval_review_time_en: str = "Admin review within 24–48 hours"
    launch_mode_enabled: bool = False
    launch_mode_note_bn: str = ""
    launch_mode_note_en: str = ""
    calc_example_title_bn: str = "ওয়্যারলেস ইয়ারবাডস / স্মার্টওয়াচ"
    calc_example_title_en: str = "Wireless Earbuds / Smartwatch"
    calc_example_retail_price: int = 1290
    calc_example_profit_min: int = 220
    calc_example_profit_max: int = 350
    show_home_dual_strip: bool = True
    auto_forward_eligible_min_delivered: int = 5
    auto_forward_eligible_max_rto_percent: int = 20
    auto_suspend_enabled: bool = False
    auto_suspend_min_orders: int = 15
    auto_suspend_max_rto_percent: int = 45
    new_partner_call_confirm_orders: int = 3
    risk_min_finished_parcels: int = 3
    risk_high_success_below_pct: int = 50
    risk_medium_success_below_pct: int = 80
    risk_own_db_rto_high_count: int = 2
    risk_own_db_rto_medium_count: int = 1
    risk_velocity_24h_limit: int = 3
    risk_require_advance_on_high: bool = False
    risk_cache_retention_hours: int = 72
    payout_weekdays: str = "mon,thu"
    payout_cutoff_hour_dhaka: int = 14
    payout_holidays: str = ""
    payout_account_change_cooldown_hours: int = 48
    dropship_rto_reserve_amount: int = 500
    mfs_payout_fee_type: Literal["percent", "flat"] = "percent"
    mfs_payout_fee_value: float = 0.0
    bank_payout_fee_flat: int = 0
    referral_enabled: bool = True
    referral_min_delivered_orders: int = 5
    referral_delivery_bonus_referrer: int = 250
    referral_delivery_bonus_referee: int = 100
    referral_plan_bonus_monthly_pct: int = 20
    referral_plan_bonus_yearly_pct: int = 10
    updated_at: datetime


class DropshippingSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    registration_fee: int | None = Field(default=None, ge=0, le=100_000)
    new_seller_max_active_orders: int | None = Field(default=None, ge=0, le=1_000)
    trusted_delivery_threshold: int | None = Field(default=None, ge=0, le=10_000)
    trusted_max_rto_percent: int | None = Field(default=None, ge=0, le=100)
    negative_wallet_limit: int | None = Field(default=None, le=0, ge=-1_000_000)
    payout_unlock_days: int | None = Field(default=None, ge=0, le=90)
    require_cod_reconciled: bool | None = None
    min_withdrawal_amount: int | None = Field(default=None, ge=0, le=1_000_000)
    rto_charge_mode: RtoChargeMode | None = None
    rto_fixed_fee: int | None = Field(default=None, ge=0, le=10_000)
    platform_fee_percent: int | None = Field(default=None, ge=0, le=100)
    packaging_fee_flat: int | None = Field(default=None, ge=0, le=10_000)
    subscription_grace_days: int | None = Field(default=None, ge=0, le=60)
    subscription_expiry_policy: Literal["downgrade_to_free", "hold_new_orders"] | None = None
    expiry_reminder_days: str | None = Field(default=None, max_length=64)
    pending_partner_remind_hours: int | None = Field(default=None, ge=1, le=168)
    pending_partner_autocancel_hours: int | None = Field(default=None, ge=2, le=336)
    launch_free_mode: bool | None = None
    launch_notice_days: int | None = Field(default=None, ge=1, le=90)
    notify_partners_on_low_stock: bool | None = None
    low_stock_threshold: int | None = Field(default=None, ge=0, le=1000)
    default_reorder_lead_days: int | None = Field(default=None, ge=1, le=90)
    onboarding_help_video_url: str | None = Field(default=None, max_length=500)
    approval_review_time_bn: str | None = Field(default=None, max_length=160)
    approval_review_time_en: str | None = Field(default=None, max_length=160)
    launch_mode_enabled: bool | None = None
    launch_mode_note_bn: str | None = Field(default=None, max_length=300)
    launch_mode_note_en: str | None = Field(default=None, max_length=300)
    calc_example_title_bn: str | None = Field(default=None, max_length=160)
    calc_example_title_en: str | None = Field(default=None, max_length=160)
    calc_example_retail_price: int | None = Field(default=None, ge=0, le=500_000)
    calc_example_profit_min: int | None = Field(default=None, ge=0, le=500_000)
    calc_example_profit_max: int | None = Field(default=None, ge=0, le=500_000)
    show_home_dual_strip: bool | None = None
    auto_forward_eligible_min_delivered: int | None = Field(default=None, ge=0, le=10_000)
    auto_forward_eligible_max_rto_percent: int | None = Field(default=None, ge=0, le=100)
    auto_suspend_enabled: bool | None = None
    auto_suspend_min_orders: int | None = Field(default=None, ge=1, le=10_000)
    auto_suspend_max_rto_percent: int | None = Field(default=None, ge=1, le=100)
    new_partner_call_confirm_orders: int | None = Field(default=None, ge=0, le=100)
    risk_min_finished_parcels: int | None = Field(default=None, ge=1, le=50)
    risk_high_success_below_pct: int | None = Field(default=None, ge=0, le=100)
    risk_medium_success_below_pct: int | None = Field(default=None, ge=0, le=100)
    risk_own_db_rto_high_count: int | None = Field(default=None, ge=1, le=50)
    risk_own_db_rto_medium_count: int | None = Field(default=None, ge=1, le=50)
    risk_velocity_24h_limit: int | None = Field(default=None, ge=1, le=50)
    risk_require_advance_on_high: bool | None = None
    risk_cache_retention_hours: int | None = Field(default=None, ge=1, le=720)
    payout_weekdays: str | None = Field(default=None, max_length=32)
    payout_cutoff_hour_dhaka: int | None = Field(default=None, ge=0, le=23)
    payout_holidays: str | None = Field(default=None, max_length=500)
    payout_account_change_cooldown_hours: int | None = Field(default=None, ge=0, le=720)
    dropship_rto_reserve_amount: int | None = Field(default=None, ge=0, le=100_000)
    mfs_payout_fee_type: Literal["percent", "flat"] | None = None
    mfs_payout_fee_value: float | None = Field(default=None, ge=0, le=100_000)
    bank_payout_fee_flat: int | None = Field(default=None, ge=0, le=100_000)
    referral_enabled: bool | None = None
    referral_min_delivered_orders: int | None = Field(default=None, ge=1, le=1000)
    referral_delivery_bonus_referrer: int | None = Field(default=None, ge=0, le=100_000)
    referral_delivery_bonus_referee: int | None = Field(default=None, ge=0, le=100_000)
    referral_plan_bonus_monthly_pct: int | None = Field(default=None, ge=0, le=100)
    referral_plan_bonus_yearly_pct: int | None = Field(default=None, ge=0, le=100)


class DropshippingSettingsSummary(BaseModel):
    enabled: bool
    registration_fee: int
    new_seller_max_active_orders: int
    trusted_delivery_threshold: int
    trusted_max_rto_percent: int = 30
    payout_unlock_days: int
    min_withdrawal_amount: int
    dropship_rto_reserve_amount: int = 500
    mfs_payout_fee_type: Literal["percent", "flat"] = "percent"
    mfs_payout_fee_value: float = 0.0
    bank_payout_fee_flat: int = 0
    referral_enabled: bool = True
    referral_min_delivered_orders: int = 5
    referral_delivery_bonus_referrer: int = 250
    referral_delivery_bonus_referee: int = 100
    referral_plan_bonus_monthly_pct: int = 20
    referral_plan_bonus_yearly_pct: int = 10
    rto_charge_mode: RtoChargeMode
    rto_fixed_fee: int
    platform_fee_percent: int
    packaging_fee_flat: int
    subscription_grace_days: int = 7
    subscription_expiry_policy: Literal["downgrade_to_free", "hold_new_orders"] = (
        "downgrade_to_free"
    )
    launch_free_mode: bool = False
    launch_notice_days: int = 14
    launch_free_ends_at: datetime | None = None
    onboarding_help_video_url: str | None = None
    show_home_dual_strip: bool = True
    approval_review_time_bn: str = "২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই"
    approval_review_time_en: str = "Admin review within 24–48 hours"


class PublicDropshippingSettingsRead(BaseModel):
    """Publicly safe dropshipping program settings for the marketing/apply pages."""

    enabled: bool
    registration_fee: int
    payout_unlock_days: int
    min_withdrawal_amount: int
    require_cod_reconciled: bool
    launch_free_mode: bool = False
    launch_free_ends_at: datetime | None = None
    rto_charge_mode: RtoChargeMode = RtoChargeMode.ORDER_SHIPPING
    approval_review_time_bn: str = "২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই"
    approval_review_time_en: str = "Admin review within 24–48 hours"
    launch_mode_enabled: bool = False
    launch_mode_note_bn: str = ""
    launch_mode_note_en: str = ""
    calc_example_title_bn: str = "ওয়্যারলেস ইয়ারবাডস / স্মার্টওয়াচ"
    calc_example_title_en: str = "Wireless Earbuds / Smartwatch"
    calc_example_retail_price: int = 1290
    calc_example_profit_min: int = 220
    calc_example_profit_max: int = 350
    active_catalog_count: int = 0
    active_partners_count: int | None = None
    show_home_dual_strip: bool = True
    payout_weekdays: str = "mon,thu"
    payout_cutoff_hour_dhaka: int = 14
    payout_account_change_cooldown_hours: int = 48
    dropship_rto_reserve_amount: int = 500
    negative_wallet_limit: int = -300
    mfs_payout_fee_type: Literal["percent", "flat"] = "percent"
    mfs_payout_fee_value: float = 0.0
    bank_payout_fee_flat: int = 0
    referral_enabled: bool = True
    referral_min_delivered_orders: int = 5
    referral_delivery_bonus_referrer: int = 250
    referral_delivery_bonus_referee: int = 100
    referral_plan_bonus_monthly_pct: int = 20
    referral_plan_bonus_yearly_pct: int = 10
    payout_methods: list[PayoutMethod] = Field(
        default_factory=lambda: [
            PayoutMethod.BKASH,
            PayoutMethod.NAGAD,
            PayoutMethod.BANK,
        ]
    )


class PublicCatalogPreviewItem(BaseModel):
    """Strict public catalog preview: NEVER includes cost, wholesale, stock, or internal fields."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    image: str | None = None
    retail_price: int
    estimated_profit_min: int
    estimated_profit_max: int


class PublicCatalogPreviewResponse(BaseModel):
    items: list[PublicCatalogPreviewItem]


NID_INVALID_MESSAGE_EN = "NID number must be 10, 13, or 17 digits"
NID_INVALID_MESSAGE_BN = "এনআইডি নম্বর শুধু সংখ্যা হতে হবে এবং দৈর্ঘ্য ১০, ১৩ অথবা ১৭ হতে হবে।"

_NID_CHECK_LIST_MAX = 20
_NID_CHECK_ITEM_MAX = 64


def normalize_bd_nid(raw: str | None) -> str | None:
    """Normalize Bangladesh NID (10, 13, or 17 digits) or return None when blank (B-03)."""
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip().replace(" ", "").replace("-", "")
    if not cleaned.isdigit() or len(cleaned) not in (10, 13, 17):
        raise ValueError(NID_INVALID_MESSAGE_EN)
    return cleaned


def _trim_nid_check_items(value: list[str]) -> list[str]:
    if len(value) > _NID_CHECK_LIST_MAX:
        raise ValueError(f"At most {_NID_CHECK_LIST_MAX} items are allowed")
    cleaned: list[str] = []
    for item in value:
        text = item.strip()
        if len(text) > _NID_CHECK_ITEM_MAX:
            raise ValueError(f"Each item must be at most {_NID_CHECK_ITEM_MAX} characters")
        if text:
            cleaned.append(text)
    return cleaned


class NidCheckDetails(BaseModel):
    """Browser OCR result for a NID image. The server stores it; it does not run OCR."""

    model_config = ConfigDict(extra="forbid")

    keywords_found: list[str] = Field(default_factory=list, max_length=_NID_CHECK_LIST_MAX)
    keyword_match: bool
    number_match: bool
    extracted_numbers: list[str] = Field(default_factory=list, max_length=_NID_CHECK_LIST_MAX)
    typed_nid_length: int = Field(ge=0, le=40)
    engine: str = Field(default="", max_length=_NID_CHECK_ITEM_MAX)
    langs: str = Field(default="", max_length=_NID_CHECK_ITEM_MAX)
    confidence: float | None = Field(default=None, ge=0, le=100)
    checked_at: datetime

    @field_validator("keywords_found", "extracted_numbers")
    @classmethod
    def _cap_lists(cls, value: list[str]) -> list[str]:
        return _trim_nid_check_items(value)

    @field_validator("engine", "langs")
    @classmethod
    def _trim_labels(cls, value: str) -> str:
        return value.strip()


class DropshipperApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_name: str = Field(min_length=2, max_length=160)
    shop_phone: str = Field(min_length=6, max_length=32)
    email: EmailStr | None = None
    contact_email: EmailStr | None = None
    shop_slug: str | None = Field(default=None, max_length=80)
    shop_logo_url: str | None = Field(default=None, max_length=500)
    shop_address: str = Field(default="", max_length=400)
    business_url: str = Field(default="", max_length=300)
    nid_number: str = Field(default="", max_length=40)
    nid_front_token: str | None = Field(default=None, max_length=2048)
    nid_back_token: str | None = Field(default=None, max_length=2048)
    # Optional browser OCR result. Omitted by older clients. Never a hard reject.
    nid_check_status: Literal["passed", "needs_review"] | None = None
    nid_check_details: NidCheckDetails | None = None
    payout_method: PayoutMethod = PayoutMethod.BKASH
    payout_account_number: str = Field(min_length=4, max_length=64)
    payout_account_name: str = Field(default="", max_length=160)
    bank_name: str | None = Field(default=None, max_length=120)
    bank_branch: str | None = Field(default=None, max_length=120)
    auto_forward_orders: bool | None = None
    turnstile_token: str | None = Field(default=None, max_length=2048)
    policy_accepted: bool = False
    policy_version: str = Field(default="v1.0", min_length=1, max_length=32)
    referral_code: str | None = Field(default=None, max_length=24)

    @field_validator("email", "contact_email", mode="before")
    @classmethod
    def _clean_email(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower()
        return text or None

    @field_validator("shop_name", "shop_phone", "shop_address", "payout_account_name")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        return clean_line(value, 400)

    @field_validator("nid_number")
    @classmethod
    def _validate_nid(cls, value: str) -> str:
        cleaned = clean_line(value, 40)
        if not cleaned:
            return ""
        try:
            normalize_bd_nid(cleaned)
        except ValueError:
            raise PydanticCustomError(
                "nid_number_invalid",
                NID_INVALID_MESSAGE_EN,
                {"message_bn": NID_INVALID_MESSAGE_BN},
            ) from None
        return cleaned

    @field_validator("shop_logo_url")
    @classmethod
    def _clean_media(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return clean_media_ref(value)

    @field_validator("nid_front_token", "nid_back_token")
    @classmethod
    def _clean_kyc_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class DropshipperProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_name: str | None = Field(default=None, min_length=2, max_length=160)
    shop_phone: str | None = Field(default=None, min_length=6, max_length=32)
    shop_logo_url: str | None = Field(default=None, max_length=500)
    shop_address: str | None = Field(default=None, max_length=400)
    business_url: str | None = Field(default=None, max_length=300)
    payout_method: PayoutMethod | None = None
    payout_account_number: str | None = Field(default=None, min_length=4, max_length=64)
    payout_account_name: str | None = Field(default=None, max_length=160)
    bank_name: str | None = Field(default=None, max_length=120)
    bank_branch: str | None = Field(default=None, max_length=120)
    auto_forward_orders: bool | None = None

    @field_validator("shop_logo_url")
    @classmethod
    def _clean_logo(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return clean_media_ref(value)


class DropshipperProfileRead(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    status: DropshipperStatus
    tier: DropshipperTier
    shop_slug: str
    shop_name: str
    shop_phone: str
    contact_email: str | None = None
    shop_logo_url: str | None
    shop_address: str
    business_url: str
    nid_number: str
    # Private KYC presence flags only — NEVER return public NID URLs or raw storage keys.
    has_nid_front: bool = False
    has_nid_back: bool = False
    has_legacy_unmigrated_nid: bool = False
    duplicate_nid_warning: bool = False
    nid_images_missing_warning: bool = False
    payout_method: PayoutMethod
    payout_account_number: str
    payout_account_name: str
    bank_name: str | None
    bank_branch: str | None
    auto_forward_orders: bool = False
    auto_forward_locked: bool = False
    auto_forward_lock_reason: str | None = None
    auto_forward_locked_at: datetime | None = None
    pending_balance: int
    available_balance: int
    locked_withdrawal_balance: int
    total_earned: int
    total_withdrawn: int
    delivered_count: int
    returned_count: int
    rto_rate: float
    rejection_reason: str | None
    resubmitted_at: datetime | None = None
    approved_at: datetime | None
    policy_version: str | None = None
    policy_accepted_at: datetime | None = None
    warning_count: int = 0
    last_warning_at: datetime | None = None
    referral_code: str | None = None
    referred_by_id: uuid.UUID | None = None
    referred_by_code: str | None = None
    created_at: datetime
    updated_at: datetime


class DropshipperMeResponse(BaseModel):
    profile: DropshipperProfileRead | None
    settings: DropshippingSettingsSummary


class DropshipperUploadResponse(BaseModel):
    field: Literal["shop_logo", "nid_front", "nid_back"]
    # Public URL is populated ONLY for shop_logo; always None for NID uploads.
    url: str | None = None
    # Opaque HMAC-signed upload token for nid_front / nid_back; never the raw private key.
    upload_token: str | None = None
    # Short-lived signed URL (<= 10 min) so the applicant can preview their own upload.
    preview_url: str | None = None
    expires_at: datetime | None = None


class DropshipperNidSignedUrlsRead(BaseModel):
    """Short-lived signed URLs (max 10 minutes) for private NID documents."""

    profile_id: uuid.UUID
    nid_front_url: str | None = None
    nid_back_url: str | None = None
    expires_at: datetime | None = None
    expires_in_seconds: int
    has_legacy_unmigrated_nid: bool = False


class DropshipperCatalogVariant(BaseModel):
    id: uuid.UUID
    options: dict[str, str]
    label: str
    sku: str
    dropship_price: int
    suggested_retail_price: int
    stock_quantity: int | None
    weight_grams: int | None
    is_active: bool


class DropshipperCatalogMediaItem(BaseModel):
    kind: Literal["image", "video", "youtube"]
    url: str
    youtube_id: str = ""
    thumbnail: str = ""
    alt: str = ""


class DropshipperCatalogProduct(BaseModel):
    """Partner-facing wholesale catalog item. NEVER exposes cost_price or supplier_id."""

    id: uuid.UUID
    slug: str
    sku: str | None = None
    title: str
    subtitle: str
    category_id: uuid.UUID | None
    category_slug: str
    category_name: str
    dropship_price: int
    dropship_suggested_price: int | None = None
    dropship_notes: str | None = None
    suggested_retail_price: int
    default_selling_price: int = 0
    min_profitable_price: int = 0
    estimated_fees: int = 0
    estimated_profit: int = 0
    suggested_retail_below_wholesale: bool = False
    min_sell_price: int | None
    max_sell_price: int | None
    stock_quantity: int | None
    weight_grams: int | None
    status: str
    has_variants: bool
    image_src: str
    is_verified: bool = False
    warranty_months: int = 0
    warranty_type: str = "none"
    media: list[DropshipperCatalogMediaItem]
    variants: list[DropshipperCatalogVariant]


class DropshipperCatalogProductDetail(DropshipperCatalogProduct):
    """Full partner-facing catalog product detail. NEVER exposes cost_price or supplier_id."""

    tagline: str = ""
    description: str = ""
    highlights: list[str] = Field(default_factory=list)
    specs: list[dict[str, str]] = Field(default_factory=list)
    warranty_covered_bn: str = ""
    warranty_covered_en: str = ""
    warranty_excluded_bn: str = ""
    warranty_excluded_en: str = ""
    warranty_claim_window_days: int = 7
    warranty_handler: str = "implesia"
    platform_fee_percent: float = 0.0
    packaging_fee_flat: int = 0


class DropshipperCatalogResponse(BaseModel):
    items: list[DropshipperCatalogProduct]
    total: int
    page: int
    page_size: int
    pages: int


class AdminDropshipperPartnerRead(DropshipperProfileRead):
    user_full_name: str
    user_email: str | None
    user_phone: str | None
    user_role: str
    store_slug: str | None = None
    store_published: bool = False
    store_published_at: datetime | None = None
    cancelled_count: int = 0
    cancel_rate: float = 0.0
    auto_forward_eligible: bool = False
    advisory_high_risk: bool = False
    # Soft browser OCR result. Null on applications saved before this column existed.
    nid_check_status: Literal["passed", "needs_review"] | None = None
    nid_check_details: NidCheckDetails | None = None


class AdminDropshipperWarningCreate(BaseModel):
    severity: Literal["warning", "final_warning", "hold_notice"] = "warning"
    reason_code: str = Field(default="custom", min_length=1, max_length=48)
    title: str = Field(..., min_length=3, max_length=180)
    message: str = Field(..., min_length=5, max_length=2000)


class DropshipperWarningRead(BaseModel):
    id: uuid.UUID
    profile_id: uuid.UUID
    dropshipper_id: uuid.UUID
    severity: Literal["warning", "final_warning", "hold_notice"]
    reason_code: str
    title: str
    message: str
    email_sent: bool = False
    created_by: uuid.UUID | None = None
    created_by_name: str | None = None
    acknowledged_at: datetime | None = None
    created_at: datetime


class DropshipperWarningListResponse(BaseModel):
    items: list[DropshipperWarningRead]
    total: int


class AdminDropshipperListResponse(BaseModel):
    items: list[AdminDropshipperPartnerRead]
    total: int
    page: int
    page_size: int
    pages: int


class AdminDropshippingOverview(BaseModel):
    enabled: bool
    total_partners: int
    pending_count: int
    approved_count: int
    rejected_count: int
    suspended_count: int
    catalog_products_count: int
    total_pending_balance: int
    total_available_balance: int
    total_locked_balance: int


class AdminRejectPartnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


class AdminSuspendPartnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


class AdminAutoForwardLockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locked: bool
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _reason_required_when_locking(self) -> "AdminAutoForwardLockRequest":
        cleaned = self.reason.strip()
        if self.locked and len(cleaned) < 3:
            raise ValueError("Reason is required (at least 3 characters) when locking auto-forward")
        self.reason = cleaned
        return self


# ---------------------------------------------------------------------------
# Phase 32: Dropshipper Order Engine, Wallet Ledger, Payouts & Top-Ups
# ---------------------------------------------------------------------------


class DropshipOrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=500)
    selling_price: int = Field(ge=1, le=10_000_000)


class DropshipOrderQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DropshipOrderItemInput] = Field(min_length=1, max_length=50)
    district: str = Field(default="", max_length=80)
    area: str = Field(default="", max_length=120)
    delivery_zone: (
        Literal["inside", "suburban", "outside", "dhaka_inside", "dhaka_suburb", "outside_dhaka"]
        | None
    ) = None

    @field_validator("delivery_zone")
    @classmethod
    def _normalize_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        mapping = {
            "dhaka_inside": "inside",
            "dhaka_suburb": "suburban",
            "outside_dhaka": "outside",
        }
        return mapping.get(value, value)


class DropshipOrderQuoteLine(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None
    title: str
    slug: str
    image_src: str
    sku: str
    quantity: int
    wholesale_price: int
    selling_price: int
    wholesale_total: int
    selling_total: int
    weight_grams: int


class DropshipFeeBreakdown(BaseModel):
    platform_fee: int
    packaging_fee: int
    min_selling_price: int


class DropshipOrderQuoteResponse(BaseModel):
    lines: list[DropshipOrderQuoteLine]
    delivery_zone: str
    total_weight_grams: int
    shipping: int
    weight_surcharge: int
    wholesale_total: int
    platform_fee: int
    customer_subtotal: int
    customer_total: int
    profit_amount: int
    can_place_order: bool = True
    blocked_reason: str | None = None
    fee_breakdown: DropshipFeeBreakdown | None = None
    low_profit_warning: bool = False
    low_profit_threshold: int | None = None


class DropshipOrderCreateRequest(DropshipOrderQuoteRequest):
    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=6, max_length=32)
    address: str = Field(min_length=4, max_length=400)
    note: str = Field(default="", max_length=500)

    @field_validator("customer_name", "phone", "district", "area", "address", "note")
    @classmethod
    def _clean_order_text(cls, value: str) -> str:
        return clean_line(value, 500)


class DropshipOrderItemRead(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None
    title: str
    slug: str
    image_src: str
    sku: str
    quantity: int
    unit_price: int
    line_total: int


class DropshipOrderSummary(BaseModel):
    id: uuid.UUID
    number: str
    status: str
    customer_name: str
    phone: str
    district: str
    area: str
    customer_subtotal: int
    shipping: int
    customer_total: int
    wholesale_total: int
    platform_fee: int
    profit_amount: int
    courier_name: str | None
    tracking_number: str | None
    items_count: int
    first_item_title: str | None
    first_item_image: str | None
    created_at: datetime
    delivered_at: datetime | None
    returned_at: datetime | None
    fulfillment_owner: str | None = None
    partner_fulfillment_status: str | None = None
    sent_to_implesia_at: datetime | None = None
    needs_admin_review: bool = False


class DropshipOrderTrackingEvent(BaseModel):
    status: str
    message: str = ""
    timestamp: str | None = None
    source: str = "courier"


class DropshipOrderTrackingResponse(BaseModel):
    order_number: str
    order_status: str
    courier_name: str | None
    tracking_number: str | None
    consignment_id: str | None
    delivery_status: str | None
    return_status: str | None
    is_final: bool = False
    is_return_received: bool = False
    last_synced_at: datetime | None = None
    events: list[DropshipOrderTrackingEvent]


class DropshipOrderWalletEntryRead(BaseModel):
    id: uuid.UUID
    entry_type: str
    amount: int
    balance_bucket: str
    unlock_at: datetime | None = None
    unlocked_at: datetime | None = None
    note: str = ""
    created_at: datetime


class DropshipOrderDetail(DropshipOrderSummary):
    address: str
    note: str
    delivery_zone: str
    white_label_shop_name: str | None
    white_label_shop_phone: str | None
    white_label_logo_url: str | None
    items: list[DropshipOrderItemRead]
    low_profit_warning: bool = False
    low_profit_threshold: int | None = None
    profit_unlock_at: datetime | None = None
    profit_unlocked_at: datetime | None = None
    profit_status: Literal["pending", "unlocked", "clawed_back", "rto_debited", "none"] = "none"
    rto_debit_amount: int = 0
    wallet_entries: list[DropshipOrderWalletEntryRead] = Field(default_factory=list)
    tracking: DropshipOrderTrackingResponse | None = None


class DropshipOrderListResponse(BaseModel):
    items: list[DropshipOrderSummary]
    total: int
    page: int
    page_size: int
    pages: int


class DropshipperWalletSummary(BaseModel):
    pending_balance: int
    available_balance: int
    locked_withdrawal_balance: int
    total_earned: int
    total_withdrawn: int
    delivered_count: int
    returned_count: int
    rto_rate: float
    tier: DropshipperTier
    status: DropshipperStatus
    active_orders_count: int
    new_seller_max_active_orders: int
    trusted_delivery_threshold: int
    negative_wallet_limit: int
    min_withdrawal_amount: int
    effective_min_withdrawal_amount: int = 500
    payout_unlock_days: int
    is_blocked_negative_wallet: bool
    unlocked_just_now: int = 0
    next_payout_date: str | None = None
    next_payout_cutoff_at: datetime | None = None
    payout_weekdays: list[str] = Field(default_factory=lambda: ["mon", "thu"])
    payout_cutoff_hour_dhaka: int = 14
    in_transit_orders_count: int = 0
    rto_reserve_configured: int = 500
    rto_reserve_amount: int = 0
    withdrawable_balance: int = 0
    trusted_max_rto_percent: int = 30
    mfs_payout_fee_type: Literal["percent", "flat"] = "percent"
    mfs_payout_fee_value: float = 0.0
    bank_payout_fee_flat: int = 0


class DropshipperPayoutMethodCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: PayoutMethod
    account_name: str = Field(default="", max_length=160)
    account_number: str = Field(min_length=4, max_length=64)
    bank_name: str | None = Field(default=None, max_length=120)
    branch_name: str | None = Field(default=None, max_length=120)
    routing_number: str | None = Field(default=None, max_length=64)
    is_default: bool = False

    @field_validator("account_name", "account_number")
    @classmethod
    def _clean_required(cls, value: str) -> str:
        return clean_line(value, 160)

    @field_validator("bank_name", "branch_name", "routing_number")
    @classmethod
    def _clean_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = clean_line(value, 120)
        return cleaned or None

    @model_validator(mode="after")
    def _validate_bank_fields(self) -> "DropshipperPayoutMethodCreate":
        if self.method == PayoutMethod.BANK and not (self.bank_name or "").strip():
            raise ValueError("Bank name is required for bank payout methods")
        return self


class DropshipperPayoutMethodUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: PayoutMethod | None = None
    account_name: str | None = Field(default=None, max_length=160)
    account_number: str | None = Field(default=None, min_length=4, max_length=64)
    bank_name: str | None = Field(default=None, max_length=120)
    branch_name: str | None = Field(default=None, max_length=120)
    routing_number: str | None = Field(default=None, max_length=64)
    is_default: bool | None = None

    @field_validator("account_name", "account_number")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return clean_line(value, 160)

    @field_validator("bank_name", "branch_name", "routing_number")
    @classmethod
    def _clean_opt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = clean_line(value, 120)
        return cleaned or None


class DropshipperPayoutMethodRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    method: PayoutMethod
    account_name: str
    account_number: str
    bank_name: str | None = None
    branch_name: str | None = None
    routing_number: str | None = None
    is_default: bool = False
    is_verified: bool = True
    in_cooldown: bool = False
    cooldown_ends_at: datetime | None = None
    cooldown_remaining_seconds: int = 0
    cooldown_hours: int = 48
    created_at: datetime
    updated_at: datetime


class DropshipperPayoutMethodListResponse(BaseModel):
    items: list[DropshipperPayoutMethodRead]
    total: int


class DropshipperWalletTransactionRead(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID | None
    order_number: str | None = None
    payout_id: uuid.UUID | None
    topup_id: uuid.UUID | None
    entry_type: WalletEntryType
    amount: int
    balance_bucket: WalletBucket
    running_balance: int | None = None
    unlock_at: datetime | None
    unlocked_at: datetime | None
    note: str
    created_at: datetime


class DropshipperWalletTransactionListResponse(BaseModel):
    items: list[DropshipperWalletTransactionRead]
    total: int
    page: int
    page_size: int
    pages: int


class WalletOrderBreakdownRead(BaseModel):
    """Partner-safe per-order profit breakdown (never exposes internal Implesia cost/supplier)."""

    transaction_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    order_status: str
    selling_subtotal: int
    wholesale_subtotal: int
    shipping: int
    platform_fee: int
    packaging_fee: int
    net_profit: int
    delivered_at: datetime | None = None
    returned_at: datetime | None = None
    created_at: datetime


class DropshipperPayoutCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(ge=1, le=10_000_000)
    payout_method_id: uuid.UUID | None = None
    payout_method: PayoutMethod | None = None
    payout_account_number: str | None = Field(default=None, min_length=4, max_length=64)
    payout_account_name: str | None = Field(default=None, max_length=160)
    bank_name: str | None = Field(default=None, max_length=120)
    bank_branch: str | None = Field(default=None, max_length=120)
    auto_forward_orders: bool | None = None
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=160)


class DropshipperPayoutCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="Cancelled by partner before cutoff", max_length=300)


class DropshipperPayoutRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    payout_method_id: uuid.UUID | None = None
    amount: int
    payout_fee_amount: int = 0
    net_payout_amount: int | None = None
    status: PayoutRequestStatus
    payout_method: PayoutMethod
    payout_account_number: str
    payout_account_name: str
    bank_name: str | None
    bank_branch: str | None
    routing_number: str | None = None
    transaction_id: str | None
    admin_note: str
    processed_at: datetime | None
    scheduled_payout_date: str | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    cancelled_by_partner: bool = False
    can_cancel: bool = False
    created_at: datetime
    updated_at: datetime


class AdminDropshipperPayoutRead(DropshipperPayoutRead):
    profile_id: uuid.UUID | None = None
    shop_name: str
    shop_phone: str
    user_full_name: str


class AdminPayoutRunDaySummary(BaseModel):
    scheduled_date: str
    pending_count: int
    pending_total: int


class AdminPayoutRunOverviewRead(BaseModel):
    total_pending_liability: int
    total_available_liability: int
    total_locked_liability: int
    total_liability: int
    next_payout_date: str
    next_payout_cutoff_at: datetime
    next_run_count: int
    next_run_total: int
    overdue_count: int
    overdue_total: int
    upcoming_runs: list[AdminPayoutRunDaySummary] = Field(default_factory=list)


class WalletReconciliationMismatch(BaseModel):
    dropshipper_id: uuid.UUID
    shop_name: str
    stored_pending: int
    ledger_pending: int
    stored_available: int
    ledger_available: int
    stored_locked: int
    ledger_locked: int


class WalletReconciliationReportRead(BaseModel):
    checked_partners: int
    mismatches_count: int
    mismatches: list[WalletReconciliationMismatch] = Field(default_factory=list)


class DropshipperPayoutListResponse(BaseModel):
    items: list[DropshipperPayoutRead]
    total: int
    page: int
    page_size: int
    pages: int


class AdminDropshipperPayoutListResponse(BaseModel):
    items: list[AdminDropshipperPayoutRead]
    total: int
    page: int
    page_size: int
    pages: int


class AdminPayoutMarkPaidRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_id: str = Field(min_length=2, max_length=120)
    admin_note: str = Field(default="", max_length=500)


class AdminPayoutRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


class DropshipperTopupCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(ge=1, le=10_000_000)
    payment_method: str = Field(min_length=2, max_length=32)
    sender_number: str = Field(min_length=6, max_length=32)
    transaction_id: str = Field(min_length=2, max_length=120)

    @field_validator("payment_method", "sender_number", "transaction_id")
    @classmethod
    def _clean_topup(cls, value: str) -> str:
        return clean_line(value, 120)


class DropshipperTopupRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    amount: int
    payment_method: str
    sender_number: str
    transaction_id: str
    status: TopupRequestStatus
    admin_note: str
    processed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    has_duplicate_trx_id: bool = False


class AdminDropshipperTopupRead(DropshipperTopupRead):
    profile_id: uuid.UUID | None = None
    shop_name: str
    shop_slug: str | None = None
    store_slug: str | None = None
    shop_phone: str
    user_full_name: str


class DropshipperTopupListResponse(BaseModel):
    items: list[DropshipperTopupRead]
    total: int
    page: int
    page_size: int
    pages: int


class AdminDropshipperTopupListResponse(BaseModel):
    items: list[AdminDropshipperTopupRead]
    total: int
    page: int
    page_size: int
    pages: int


class AdminTopupApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    admin_note: str = Field(default="", max_length=500)


class AdminTopupRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


class AdminWalletAdjustRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(ge=-10_000_000, le=10_000_000)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("amount")
    @classmethod
    def _non_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Adjustment amount cannot be zero")
        return value


class AdminDropshippingBadgesRead(BaseModel):
    pending_applications: int
    pending_payouts: int
    pending_topups: int
    pending_plan_payments: int
    pending_account_changes: int
    awaiting_partner_orders: int
    total: int


class PartnerNotificationPrefItem(BaseModel):
    category: Literal[
        "order_updates",
        "incomplete_checkouts",
        "store_updates",
        "money_payouts",
        "account_security",
    ]
    in_app: bool
    push: bool
    email: bool
    locked: bool


class PartnerNotificationPreferencesRead(BaseModel):
    items: list[PartnerNotificationPrefItem]


class PartnerNotificationPrefPatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal[
        "order_updates",
        "incomplete_checkouts",
        "store_updates",
        "money_payouts",
        "account_security",
    ]
    in_app: bool | None = None
    push: bool | None = None


class PartnerNotificationPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PartnerNotificationPrefPatchItem] = Field(min_length=1, max_length=10)


class ReferralConfigSummary(BaseModel):
    referral_enabled: bool = True
    referral_min_delivered_orders: int = 5
    referral_delivery_bonus_referrer: int = 250
    referral_delivery_bonus_referee: int = 100
    referral_plan_bonus_monthly_pct: int = 20
    referral_plan_bonus_yearly_pct: int = 10


class PublicReferralCodeCheckResponse(BaseModel):
    valid: bool
    referrer_shop_name: str | None = None
    referee_bonus_bdt: int = 100
    min_delivered_orders: int = 5
    referral_enabled: bool = True


class PartnerReferralItemRead(BaseModel):
    referee_id: uuid.UUID
    referee_shop_name: str
    referee_status: str
    joined_at: datetime
    settled_delivered_orders: int = 0
    required_delivered_orders: int = 5
    delivery_bonus_status: str = "in_progress"
    delivery_bonus_amount: int = 0
    plan_bonus_status: str = "pending"
    plan_bonus_amount: int = 0
    fraud_reason: str | None = None
    overall_status: Literal["in_progress", "credited", "flagged"] = "in_progress"


class PartnerReferralSummaryResponse(BaseModel):
    referral_code: str | None = None
    config: ReferralConfigSummary
    total_invited: int = 0
    qualified_partners: int = 0
    pending_progress: int = 0
    total_earned_bdt: int = 0
    items: list[PartnerReferralItemRead] = Field(default_factory=list)


class AdminReferralRewardRead(BaseModel):
    id: uuid.UUID
    referrer_id: uuid.UUID
    referrer_shop_name: str = ""
    referee_id: uuid.UUID
    referee_shop_name: str = ""
    reward_type: str
    amount_bdt: int
    trigger_ref: str | None = None
    status: str
    fraud_reason: str | None = None
    wallet_tx_id: uuid.UUID | None = None
    created_at: datetime


class AdminReferralRelationshipRead(BaseModel):
    referrer_id: uuid.UUID
    referrer_profile_id: uuid.UUID | None = None
    referrer_shop_name: str = ""
    referee_id: uuid.UUID
    referee_profile_id: uuid.UUID | None = None
    referee_shop_name: str = ""
    referee_status: str = ""
    joined_at: datetime
    settled_delivered_orders: int = 0
    required_delivered_orders: int = 5
    delivery_bonus_status: str = "in_progress"
    delivery_bonus_amount: int = 0
    plan_bonus_status: str = "pending"
    plan_bonus_amount: int = 0
    fraud_reason: str | None = None
    overall_status: Literal["in_progress", "credited", "flagged"] = "in_progress"


class AdminReferralOverviewResponse(BaseModel):
    config: ReferralConfigSummary
    total_credited_bdt: int = 0
    credited_count: int = 0
    blocked_fraud_count: int = 0
    in_progress_count: int = 0
    items: list[AdminReferralRewardRead] = Field(default_factory=list)
    relationships: list[AdminReferralRelationshipRead] = Field(default_factory=list)
