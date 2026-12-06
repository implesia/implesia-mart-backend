"""Phase 9 (F4): Verified badge, product warranty terms, and warranty claim service."""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models.dropshipper_store import DropshipperStore
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product
from app.models.user import User
from app.models.warranty_claim import WarrantyClaim, WarrantyClaimStatus
from app.services import audit_service, dropship_tracking_service


class ValidationError(AppError):
    status_code = 422
    code = "validation_error"


DHAKA_TZ = ZoneInfo("Asia/Dhaka")

_WARRANTY_TYPE_BN: dict[str, str] = {
    "replacement": "রিপ্লেসমেন্ট ওয়ারেন্টি",
    "repair": "রিপেয়ার ওয়ারেন্টি",
    "service": "সার্ভিস ওয়ারেন্টি",
}

_CLAIM_STATUS_BN: dict[str, tuple[str, str]] = {
    WarrantyClaimStatus.PENDING.value: ("আবেদন গৃহীত হয়েছে", "Pending Review"),
    WarrantyClaimStatus.INFO_REQUESTED.value: ("অতিরিক্ত তথ্য প্রয়োজন", "More Info Requested"),
    WarrantyClaimStatus.APPROVED_REPLACE.value: ("রিপ্লেসমেন্ট অনুমোদিত", "Approved for Replacement"),
    WarrantyClaimStatus.APPROVED_REPAIR.value: ("রিপেয়ার অনুমোদিত", "Approved for Repair"),
    WarrantyClaimStatus.REJECTED.value: ("আবেদন বাতিল", "Rejected"),
    WarrantyClaimStatus.COMPLETED.value: ("সমাধান সম্পন্ন", "Completed"),
}


class VerifiedChecklist(BaseModel):
    product_tested: bool = False
    supplier_checked: bool = False
    sourcing_confirmed: bool = False


class AdminProductVerificationWarrantyPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_verified: bool | None = None
    verified_checklist: VerifiedChecklist | None = None
    warranty_months: int | None = Field(default=None, ge=0, le=120)
    warranty_type: Literal["none", "replacement", "repair", "service"] | None = None
    warranty_covered_bn: str | None = Field(default=None, max_length=1000)
    warranty_covered_en: str | None = Field(default=None, max_length=1000)
    warranty_excluded_bn: str | None = Field(default=None, max_length=1000)
    warranty_excluded_en: str | None = Field(default=None, max_length=1000)
    warranty_claim_window_days: int | None = Field(default=None, ge=1, le=365)
    warranty_required_proof: list[Literal["photo", "video", "invoice"]] | None = None
    warranty_handler: Literal["implesia", "brand", "partner"] | None = None


class AdminProductVerificationWarrantyRead(BaseModel):
    product_id: str
    is_verified: bool
    verified_checklist: dict[str, Any] | None
    verified_at: datetime | None
    warranty_months: int
    warranty_type: str
    warranty_covered_bn: str
    warranty_covered_en: str
    warranty_excluded_bn: str
    warranty_excluded_en: str
    warranty_claim_window_days: int
    warranty_required_proof: list[str]
    warranty_handler: str
    warranty_summary: str


class PublicWarrantyClaimCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=512)
    order_number: str | None = Field(default=None, max_length=48)
    phone: str | None = Field(default=None, max_length=32)
    order_item_id: uuid.UUID
    quantity: int = Field(default=1, ge=1, le=100)
    description: str = Field(min_length=10, max_length=1000)
    proof_keys: list[str] = Field(default_factory=list, max_length=6)


class PublicWarrantyClaimStatusLookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=512)
    order_number: str | None = Field(default=None, max_length=48)
    phone: str | None = Field(default=None, max_length=32)


class WarrantyClaimRead(BaseModel):
    id: str
    claim_number: str
    order_number: str
    product_title: str
    quantity: int
    description: str
    status: str
    status_label_bn: str
    status_label_en: str
    partner_note: str
    partner_forwarded_at: datetime | None
    admin_note: str
    rejection_reason: str
    warranty_expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PublicWarrantyClaimRead(BaseModel):
    """Customer-safe claim payload (never leaks internal/partner notes or proof keys)."""

    claim_number: str
    order_number: str
    product_title: str
    quantity: int
    status: str
    status_label_bn: str
    status_label_en: str
    rejection_reason: str
    created_at_dhaka: str
    updated_at_dhaka: str


class PartnerWarrantyClaimForwardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    partner_note: str = Field(default="", max_length=500)


class AdminWarrantyClaimDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "info_requested",
        "approved_replace",
        "approved_repair",
        "rejected",
        "completed",
    ]
    admin_note: str = Field(default="", max_length=500)
    rejection_reason: str = Field(default="", max_length=500)


class WarrantyClaimListResponse(BaseModel):
    items: list[WarrantyClaimRead]
    total: int
    page: int
    pages: int


class ProductClaimRateRow(BaseModel):
    product_id: str
    product_title: str
    is_verified: bool
    warranty_months: int
    delivered_units: int
    claim_count: int
    claim_rate_pct: float


def build_verified_badge_info(product: Product, *, badge_mode: str = "neutral") -> tuple[bool, str]:
    if not bool(getattr(product, "is_verified", False)):
        return False, ""
    if badge_mode == "implesia":
        return True, "Implesia Verified"
    return True, "যাচাইকৃত পণ্য"


def build_warranty_summary(product: Product) -> str:
    months = int(getattr(product, "warranty_months", 0) or 0)
    wtype = str(getattr(product, "warranty_type", "none") or "none")
    if months <= 0 or wtype == "none":
        return ""
    bn_type = _WARRANTY_TYPE_BN.get(wtype, "ওয়ারেন্টি")
    return f"{months} মাসের {bn_type}"


def _format_dhaka(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(DHAKA_TZ).strftime("%d %b %Y, %I:%M %p")


def _new_claim_number() -> str:
    return f"WC-{datetime.now(UTC).strftime('%y%m%d')}-{secrets.token_hex(3).upper()}"


async def update_product_verification_warranty(
    db: AsyncSession,
    admin_user: User,
    product_id: uuid.UUID,
    payload: AdminProductVerificationWarrantyPatch,
) -> AdminProductVerificationWarrantyRead:
    product = await db.get(Product, product_id)
    if product is None:
        raise NotFoundError("Product not found.")

    before = {
        "is_verified": product.is_verified,
        "warranty_months": product.warranty_months,
        "warranty_type": product.warranty_type,
    }

    if payload.is_verified is not None:
        product.is_verified = payload.is_verified
        if payload.is_verified:
            product.verified_at = datetime.now(UTC)
            product.verified_by = admin_user.id
        else:
            product.verified_at = None
            product.verified_by = None

    if payload.verified_checklist is not None:
        product.verified_checklist = payload.verified_checklist.model_dump()
    if payload.warranty_months is not None:
        product.warranty_months = payload.warranty_months
        if payload.warranty_months == 0 and payload.warranty_type is None:
            product.warranty_type = "none"
    if payload.warranty_type is not None:
        product.warranty_type = payload.warranty_type
    if payload.warranty_covered_bn is not None:
        product.warranty_covered_bn = payload.warranty_covered_bn.strip()
    if payload.warranty_covered_en is not None:
        product.warranty_covered_en = payload.warranty_covered_en.strip()
    if payload.warranty_excluded_bn is not None:
        product.warranty_excluded_bn = payload.warranty_excluded_bn.strip()
    if payload.warranty_excluded_en is not None:
        product.warranty_excluded_en = payload.warranty_excluded_en.strip()
    if payload.warranty_claim_window_days is not None:
        product.warranty_claim_window_days = payload.warranty_claim_window_days
    if payload.warranty_required_proof is not None:
        product.warranty_required_proof = list(payload.warranty_required_proof)
    if payload.warranty_handler is not None:
        product.warranty_handler = payload.warranty_handler

    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="product.verification_warranty.updated",
        target_type="product",
        target_id=str(product.id),
        metadata={
            "before": before,
            "after": {
                "is_verified": product.is_verified,
                "warranty_months": product.warranty_months,
                "warranty_type": product.warranty_type,
            },
        },
    )
    await db.commit()
    await db.refresh(product)

    return AdminProductVerificationWarrantyRead(
        product_id=str(product.id),
        is_verified=product.is_verified,
        verified_checklist=product.verified_checklist,
        verified_at=product.verified_at,
        warranty_months=product.warranty_months,
        warranty_type=product.warranty_type,
        warranty_covered_bn=product.warranty_covered_bn,
        warranty_covered_en=product.warranty_covered_en,
        warranty_excluded_bn=product.warranty_excluded_bn,
        warranty_excluded_en=product.warranty_excluded_en,
        warranty_claim_window_days=product.warranty_claim_window_days,
        warranty_required_proof=list(product.warranty_required_proof or []),
        warranty_handler=product.warranty_handler,
        warranty_summary=build_warranty_summary(product),
    )


async def _resolve_store_order_for_customer(
    db: AsyncSession,
    slug: str,
    *,
    token: str | None,
    order_number: str | None,
    phone: str | None,
) -> tuple[DropshipperStore, Order]:
    norm_slug = slug.strip().lower()
    store = await db.scalar(
        select(DropshipperStore).where(
            DropshipperStore.slug == norm_slug,
            DropshipperStore.is_published.is_(True),
        )
    )
    if store is None:
        raise NotFoundError("এই স্টোরটি বর্তমানে উপলব্ধ নয়।")

    target_order_num: str | None = None
    verified_by_token = False
    if token and token.strip():
        target_order_num = dropship_tracking_service.verify_order_tracking_token(norm_slug, token)
        if target_order_num is None:
            raise NotFoundError("অর্ডারটি খুঁজে পাওয়া যায়নি।")
        verified_by_token = True
    else:
        if not order_number or not phone:
            raise NotFoundError("অর্ডারটি খুঁজে পাওয়া যায়নি।")
        target_order_num = order_number.strip().upper()

    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(
                Order.number == target_order_num,
                Order.dropshipper_id == store.dropshipper_id,
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("অর্ডারটি খুঁজে পাওয়া যায়নি।")

    if not verified_by_token:
        supplied = dropship_tracking_service._normalize_bd_phone(phone)
        stored = dropship_tracking_service._normalize_bd_phone(order.phone)
        if not supplied or not hmac.compare_digest(supplied, stored):
            raise NotFoundError("অর্ডারটি খুঁজে পাওয়া যায়নি।")

    return store, order


async def submit_store_warranty_claim(
    db: AsyncSession,
    slug: str,
    payload: PublicWarrantyClaimCreateRequest,
) -> PublicWarrantyClaimRead:
    _store, order = await _resolve_store_order_for_customer(
        db,
        slug,
        token=payload.token,
        order_number=payload.order_number,
        phone=payload.phone,
    )

    if order.status != OrderStatus.DELIVERED.value:
        raise ValidationError("শুধুমাত্র ডেলিভারি সম্পন্ন অর্ডারের জন্য ওয়ারেন্টি ক্লেইম করা যাবে।")
    if order.delivered_at is None:
        raise ValidationError("এই অর্ডারের ডেলিভারি তারিখ পাওয়া যায়নি। সাপোর্টে যোগাযোগ করুন।")

    target_item: OrderItem | None = next(
        (it for it in (order.items or []) if it.id == payload.order_item_id), None
    )
    if target_item is None or target_item.product_id is None:
        raise NotFoundError("অর্ডারে এই পণ্যটি পাওয়া যায়নি।")
    if payload.quantity > target_item.quantity:
        raise ValidationError("ক্লেইম পরিমাণ অর্ডারকৃত পরিমাণের চেয়ে বেশি হতে পারবে না।")

    product = await db.get(Product, target_item.product_id)
    if product is None or product.warranty_months <= 0 or product.warranty_type == "none":
        raise ValidationError("এই পণ্যটির জন্য কোনো ওয়ারেন্টি প্রযোজ্য নয়।")

    delivered_at = order.delivered_at
    if delivered_at.tzinfo is None:
        delivered_at = delivered_at.replace(tzinfo=UTC)
    expires_at = delivered_at + timedelta(days=int(product.warranty_months) * 30)
    if datetime.now(UTC) > expires_at:
        raise ValidationError("এই পণ্যটির ওয়ারেন্টি মেয়াদ শেষ হয়ে গেছে।")

    existing = await db.scalar(
        select(WarrantyClaim).where(
            WarrantyClaim.order_item_id == target_item.id,
            WarrantyClaim.status.notin_(
                [WarrantyClaimStatus.REJECTED.value, WarrantyClaimStatus.COMPLETED.value]
            ),
        )
    )
    if existing is not None:
        raise ConflictError("এই পণ্যটির জন্য ইতিমধ্যে একটি সক্রিয় ওয়ারেন্টি ক্লেইম রয়েছে।")

    clean_keys = [k.strip() for k in payload.proof_keys if k and k.strip()][:6]
    claim = WarrantyClaim(
        claim_number=_new_claim_number(),
        order_id=order.id,
        order_item_id=target_item.id,
        product_id=product.id,
        dropshipper_id=order.dropshipper_id,
        quantity=payload.quantity,
        description=payload.description.strip(),
        proof_keys_json=clean_keys,
        status=WarrantyClaimStatus.PENDING.value,
        warranty_expires_at=expires_at,
    )
    db.add(claim)
    await db.commit()
    await db.refresh(claim)

    bn, en = _CLAIM_STATUS_BN[claim.status]
    return PublicWarrantyClaimRead(
        claim_number=claim.claim_number,
        order_number=order.number,
        product_title=target_item.title,
        quantity=claim.quantity,
        status=claim.status,
        status_label_bn=bn,
        status_label_en=en,
        rejection_reason=claim.rejection_reason,
        created_at_dhaka=_format_dhaka(claim.created_at),
        updated_at_dhaka=_format_dhaka(claim.updated_at),
    )


async def list_store_order_warranty_claims(
    db: AsyncSession,
    slug: str,
    payload: PublicWarrantyClaimStatusLookupRequest,
) -> list[PublicWarrantyClaimRead]:
    _store, order = await _resolve_store_order_for_customer(
        db,
        slug,
        token=payload.token,
        order_number=payload.order_number,
        phone=payload.phone,
    )
    item_titles = {it.id: it.title for it in (order.items or [])}
    rows = (
        await db.scalars(
            select(WarrantyClaim)
            .where(WarrantyClaim.order_id == order.id)
            .order_by(WarrantyClaim.created_at.desc())
        )
    ).all()
    out: list[PublicWarrantyClaimRead] = []
    for c in rows:
        bn, en = _CLAIM_STATUS_BN.get(c.status, ("প্রক্রিয়াধীন", "Processing"))
        out.append(
            PublicWarrantyClaimRead(
                claim_number=c.claim_number,
                order_number=order.number,
                product_title=item_titles.get(c.order_item_id, "Product")
                if c.order_item_id
                else "Product",
                quantity=c.quantity,
                status=c.status,
                status_label_bn=bn,
                status_label_en=en,
                rejection_reason=c.rejection_reason,
                created_at_dhaka=_format_dhaka(c.created_at),
                updated_at_dhaka=_format_dhaka(c.updated_at),
            )
        )
    return out


async def _to_claim_read(db: AsyncSession, claim: WarrantyClaim) -> WarrantyClaimRead:
    order = await db.get(Order, claim.order_id)
    item = await db.get(OrderItem, claim.order_item_id) if claim.order_item_id else None
    bn, en = _CLAIM_STATUS_BN.get(claim.status, ("প্রক্রিয়াধীন", "Processing"))
    return WarrantyClaimRead(
        id=str(claim.id),
        claim_number=claim.claim_number,
        order_number=order.number if order else "",
        product_title=item.title if item else "Product",
        quantity=claim.quantity,
        description=claim.description,
        status=claim.status,
        status_label_bn=bn,
        status_label_en=en,
        partner_note=claim.partner_note,
        partner_forwarded_at=claim.partner_forwarded_at,
        admin_note=claim.admin_note,
        rejection_reason=claim.rejection_reason,
        warranty_expires_at=claim.warranty_expires_at,
        created_at=claim.created_at,
        updated_at=claim.updated_at,
    )


async def list_partner_warranty_claims(
    db: AsyncSession,
    user: User,
    *,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> WarrantyClaimListResponse:
    stmt = select(WarrantyClaim).where(WarrantyClaim.dropshipper_id == user.id)
    if status_filter:
        stmt = stmt.where(WarrantyClaim.status == status_filter)
    total = int(
        await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(WarrantyClaim.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [await _to_claim_read(db, r) for r in rows]
    pages = max(1, (total + page_size - 1) // page_size)
    return WarrantyClaimListResponse(items=items, total=total, page=page, pages=pages)


async def forward_partner_warranty_claim(
    db: AsyncSession,
    user: User,
    claim_id: uuid.UUID,
    payload: PartnerWarrantyClaimForwardRequest,
) -> WarrantyClaimRead:
    claim = await db.scalar(
        select(WarrantyClaim).where(
            WarrantyClaim.id == claim_id,
            WarrantyClaim.dropshipper_id == user.id,
        )
    )
    if claim is None:
        raise NotFoundError("Warranty claim not found.")
    claim.partner_note = payload.partner_note.strip()
    claim.partner_forwarded_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(claim)
    return await _to_claim_read(db, claim)


async def list_admin_warranty_claims(
    db: AsyncSession,
    *,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> WarrantyClaimListResponse:
    stmt = select(WarrantyClaim)
    if status_filter:
        stmt = stmt.where(WarrantyClaim.status == status_filter)
    total = int(
        await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(WarrantyClaim.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [await _to_claim_read(db, r) for r in rows]
    pages = max(1, (total + page_size - 1) // page_size)
    return WarrantyClaimListResponse(items=items, total=total, page=page, pages=pages)


async def decide_admin_warranty_claim(
    db: AsyncSession,
    admin_user: User,
    claim_id: uuid.UUID,
    payload: AdminWarrantyClaimDecisionRequest,
) -> WarrantyClaimRead:
    claim = await db.get(WarrantyClaim, claim_id)
    if claim is None:
        raise NotFoundError("Warranty claim not found.")
    if (
        payload.status == WarrantyClaimStatus.REJECTED.value
        and not payload.rejection_reason.strip()
    ):
        raise ValidationError("Rejection reason is required when rejecting a warranty claim.")

    prev_status = claim.status
    claim.status = payload.status
    claim.admin_note = payload.admin_note.strip()
    if payload.rejection_reason.strip():
        claim.rejection_reason = payload.rejection_reason.strip()
    claim.reviewed_by = admin_user.id
    claim.reviewed_at = datetime.now(UTC)

    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="warranty_claim.decision",
        target_type="warranty_claim",
        target_id=str(claim.id),
        metadata={"from_status": prev_status, "to_status": claim.status},
    )
    await db.commit()
    await db.refresh(claim)
    return await _to_claim_read(db, claim)


async def get_warranty_claim_rate_report(db: AsyncSession) -> list[ProductClaimRateRow]:
    """Supplier-free per-product claim rate report for Implesia admin."""
    claim_counts_rows = (
        await db.execute(
            select(WarrantyClaim.product_id, func.count(WarrantyClaim.id))
            .where(WarrantyClaim.product_id.is_not(None))
            .group_by(WarrantyClaim.product_id)
        )
    ).all()
    if not claim_counts_rows:
        return []

    out: list[ProductClaimRateRow] = []
    for prod_id, count in claim_counts_rows:
        if prod_id is None:
            continue
        product = await db.get(Product, prod_id)
        if product is None:
            continue
        delivered_units = int(
            await db.scalar(
                select(func.coalesce(func.sum(OrderItem.quantity), 0))
                .join(Order, Order.id == OrderItem.order_id)
                .where(
                    OrderItem.product_id == prod_id,
                    Order.status == OrderStatus.DELIVERED.value,
                )
            )
            or 0
        )
        rate = round((int(count) / delivered_units) * 100.0, 2) if delivered_units > 0 else 0.0
        out.append(
            ProductClaimRateRow(
                product_id=str(product.id),
                product_title=product.title,
                is_verified=product.is_verified,
                warranty_months=product.warranty_months,
                delivered_units=delivered_units,
                claim_count=int(count),
                claim_rate_pct=rate,
            )
        )
    out.sort(key=lambda r: r.claim_rate_pct, reverse=True)
    return out
