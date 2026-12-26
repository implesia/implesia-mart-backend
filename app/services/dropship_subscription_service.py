"""Phase 39 + 4A SaaS subscriptions: dynamic plans, launch mode, history, grace & soft downgrade."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, cast
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.audit_event import AuditAction
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_subscription import (
    AccountEventActorType,
    AccountEventType,
    BillingCycle,
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    PlanPaymentStatus,
    SubscriptionPeriodMethod,
    SubscriptionPeriodStatus,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperWalletTransaction,
    DropshippingSettings,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order, OrderOrigin
from app.models.user import User
from app.schemas.dropshipper_subscription import (
    AdminDropshipperPlanUpdate,
    AdminGrantSubscriptionRequest,
    DropshipperAccountEventRead,
    DropshipperPlanListResponse,
    DropshipperPlanRead,
    DropshipperSubscriptionPeriodRead,
    DropshipperSubscriptionRead,
    DropshipperSubscriptionUsage,
    EffectivePlanResponse,
    ManualPlanPaymentCreateRequest,
    PartnerHistoryResponse,
    PlanPaymentRequestListResponse,
    PlanPaymentRequestRead,
    PublicStorePlanFeatures,
    SubscribeWalletRequest,
    UpgradeQuoteResponse,
)
from app.services import audit_service, dropship_history_service, notification_service, public_cache

GRACE_DAYS = 3

_DEFAULT_PLANS = (
    {
        "slug": "starter",
        "name": "Starter",
        "name_bn": "স্টার্টার",
        "description": (
            "Free forever for Implesia Mart dropshipping with essential storefront tools."
        ),
        "description_bn": ("ইমপ্লেসিয়া মার্ট ড্রপশিপিংয়ের জন্য আজীবন ফ্রি, প্রয়োজনীয় স্টোরফ্রন্ট টুলসহ।"),
        "monthly_price": 0,
        "yearly_price": 0,
        "monthly_price_tbd": False,
        "yearly_price_tbd": False,
        "max_external_products": 0,
        "max_monthly_offline_orders": 30,
        "max_templates": 1,
        "allow_landing_funnel": False,
        "max_landing_pages": 0,
        "allow_incomplete_recovery": False,
        "allow_capi_and_gtm": False,
        "allow_ad_profit_analytics": False,
        "allow_custom_domain": False,
        "allow_own_courier_api": False,
        "allow_priority_support": False,
        "hide_powered_by": False,
        "allow_multi_page_templates": False,
        "is_public": True,
        "highlight_badge": None,
        "is_active": True,
        "sort_order": 1,
    },
    {
        "slug": "growth",
        "name": "Growth",
        "name_bn": "গ্রোথ",
        "description": (
            "3 storefront templates, 15 external products, 5 landing funnels, incomplete checkout "
            "recovery, Meta Pixel/CAPI/GTM/GA4 & Ad Profit Analytics."
        ),
        "description_bn": (
            "৩টি স্টোরফ্রন্ট টেমপ্লেট, ১৫টি এক্সটার্নাল প্রোডাক্ট, ৫টি ল্যান্ডিং ফানেল, অসম্পূর্ণ চেকআউট রিকভারি, "
            "মেটা পিক্সেল/CAPI/GTM/GA4 ও অ্যাড প্রফিট অ্যানালিটিক্স।"
        ),
        "monthly_price": 499,
        "yearly_price": 4990,
        "monthly_price_tbd": False,
        "yearly_price_tbd": False,
        "max_external_products": 15,
        "max_monthly_offline_orders": None,
        "max_templates": 3,
        "allow_landing_funnel": True,
        "max_landing_pages": 5,
        "allow_incomplete_recovery": True,
        "allow_capi_and_gtm": True,
        "allow_ad_profit_analytics": True,
        "allow_custom_domain": False,
        "allow_own_courier_api": False,
        "allow_priority_support": False,
        "hide_powered_by": False,
        "allow_multi_page_templates": False,
        "is_public": True,
        "highlight_badge": "Popular",
        "is_active": True,
        "sort_order": 2,
    },
    {
        "slug": "business",
        "name": "Business",
        "name_bn": "বিজনেস",
        "description": (
            "All 5 storefront templates (including 2 premium multi-page), up to 100 external "
            "products, unlimited landing funnels, custom domain, and white-label footer."
        ),
        "description_bn": (
            "সব ৫টি স্টোরফ্রন্ট টেমপ্লেট (২টি প্রিমিয়াম মাল্টি-পেজসহ), "
            "সর্বোচ্চ ১০০টি এক্সটার্নাল প্রোডাক্ট, আনলিমিটেড ল্যান্ডিং ফানেল, কাস্টম ডোমেইন ও হোয়াইট-লেবেল ফুটার।"
        ),
        "monthly_price": 999,
        "yearly_price": 9990,
        "monthly_price_tbd": False,
        "yearly_price_tbd": False,
        "max_external_products": 100,
        "max_monthly_offline_orders": None,
        "max_templates": 5,
        "allow_landing_funnel": True,
        "max_landing_pages": None,
        "allow_incomplete_recovery": True,
        "allow_capi_and_gtm": True,
        "allow_ad_profit_analytics": True,
        "allow_custom_domain": True,
        "allow_own_courier_api": False,
        "allow_priority_support": False,
        "hide_powered_by": True,
        "allow_multi_page_templates": True,
        "is_public": True,
        "highlight_badge": "Best value",
        "is_active": True,
        "sort_order": 3,
    },
)


def _is_sqlite(db: AsyncSession) -> bool:
    try:
        bind = db.get_bind()
        return bind is not None and bind.dialect.name == "sqlite"
    except Exception:
        return True


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _plan_price(plan: DropshipperPlan, billing_cycle: str) -> int:
    return plan.yearly_price if billing_cycle == BillingCycle.YEARLY.value else plan.monthly_price


def _is_price_tbd(plan: DropshipperPlan, billing_cycle: str) -> bool:
    return (
        plan.yearly_price_tbd
        if billing_cycle == BillingCycle.YEARLY.value
        else plan.monthly_price_tbd
    )


def _period_delta(billing_cycle: str) -> timedelta:
    return timedelta(days=365) if billing_cycle == BillingCycle.YEARLY.value else timedelta(days=30)


def is_launch_free_active(settings: DropshippingSettings, now: datetime) -> bool:
    if settings.launch_free_mode:
        return True
    return settings.launch_free_ends_at is not None and now < _utc(settings.launch_free_ends_at)


async def _get_settings(db: AsyncSession) -> DropshippingSettings:
    settings = await db.get(DropshippingSettings, 1)
    if settings is None:
        if _is_sqlite(db):
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            await db.execute(
                sqlite_insert(DropshippingSettings)
                .values(id=1)
                .on_conflict_do_nothing(index_elements=["id"])
            )
        else:
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            await db.execute(
                pg_insert(DropshippingSettings)
                .values(id=1)
                .on_conflict_do_nothing(index_elements=["id"])
            )
        await db.flush()
        settings = await db.get(DropshippingSettings, 1)
        assert settings is not None
    return settings


def _apply_launch_free_overlay(plan_read: DropshipperPlanRead) -> DropshipperPlanRead:
    return plan_read.model_copy(
        update={
            "max_external_products": None,
            "max_monthly_offline_orders": None,
            "max_templates": None,
            "allow_landing_funnel": True,
            "max_landing_pages": None,
            "allow_incomplete_recovery": True,
            "allow_capi_and_gtm": True,
            "allow_ad_profit_analytics": True,
            "allow_custom_domain": True,
            "allow_own_courier_api": True,
            "allow_priority_support": True,
            "hide_powered_by": True,
            "allow_multi_page_templates": True,
        }
    )


def _to_plan_read(plan: DropshipperPlan) -> DropshipperPlanRead:
    return DropshipperPlanRead(
        id=plan.id,
        slug=plan.slug,
        name=plan.name,
        name_bn=plan.name_bn,
        description=plan.description,
        description_bn=plan.description_bn,
        monthly_price=None if plan.monthly_price_tbd else plan.monthly_price,
        yearly_price=None if plan.yearly_price_tbd else plan.yearly_price,
        monthly_price_tbd=plan.monthly_price_tbd,
        yearly_price_tbd=plan.yearly_price_tbd,
        max_external_products=plan.max_external_products,
        max_monthly_offline_orders=plan.max_monthly_offline_orders,
        max_templates=plan.max_templates,
        allow_landing_funnel=plan.allow_landing_funnel,
        max_landing_pages=getattr(plan, "max_landing_pages", None),
        allow_incomplete_recovery=plan.allow_incomplete_recovery,
        allow_capi_and_gtm=plan.allow_capi_and_gtm,
        allow_ad_profit_analytics=plan.allow_ad_profit_analytics,
        allow_custom_domain=plan.allow_custom_domain,
        allow_own_courier_api=plan.allow_own_courier_api,
        allow_priority_support=plan.allow_priority_support,
        hide_powered_by=plan.hide_powered_by,
        max_custom_pages=int(getattr(plan, "max_custom_pages", 0)),
        allow_multi_page_templates=bool(getattr(plan, "allow_multi_page_templates", False)),
        max_sections_per_page=int(getattr(plan, "max_sections_per_page", 12)),
        max_published_versions=int(getattr(plan, "max_published_versions", 10)),
        is_public=plan.is_public,
        highlight_badge=plan.highlight_badge,
        is_active=plan.is_active,
        is_price_tbd=bool(getattr(plan, "is_price_tbd", False)),
        sort_order=plan.sort_order,
    )


def _to_sub_read(
    sub: DropshipperSubscription,
    *,
    latest_payment_method: str | None = None,
) -> DropshipperSubscriptionRead:
    return DropshipperSubscriptionRead(
        id=sub.id,
        plan_id=sub.plan_id,
        plan_slug=sub.plan.slug,
        plan_name=sub.plan.name,
        billing_cycle=cast(Literal["monthly", "yearly"], sub.billing_cycle),
        status=cast(Literal["active", "grace", "expired"], sub.status),
        auto_renew=sub.auto_renew,
        current_period_start=sub.current_period_start,
        current_period_end=sub.current_period_end,
        grace_ends_at=sub.grace_ends_at,
        warned_7d_at=sub.warned_7d_at,
        warned_3d_at=sub.warned_3d_at,
        warned_1d_at=sub.warned_1d_at,
        order_hold_active=sub.order_hold_active,
        order_hold_started_at=sub.order_hold_started_at,
        payment_method=latest_payment_method,
        is_admin_granted=latest_payment_method == SubscriptionPeriodMethod.ADMIN_GRANT.value,
    )


async def _latest_period_payment_method(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    plan_id: uuid.UUID,
) -> str | None:
    return (
        await db.execute(
            select(DropshipperSubscriptionPeriod.payment_method)
            .where(
                DropshipperSubscriptionPeriod.dropshipper_id == dropshipper_id,
                DropshipperSubscriptionPeriod.plan_id == plan_id,
            )
            .order_by(DropshipperSubscriptionPeriod.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _to_payment_read(
    req: DropshipperPlanPaymentRequest, *, has_duplicate_trx_id: bool = False
) -> PlanPaymentRequestRead:
    return PlanPaymentRequestRead(
        id=req.id,
        dropshipper_id=req.dropshipper_id,
        plan_id=req.plan_id,
        plan_slug=req.plan.slug,
        plan_name=req.plan.name,
        billing_cycle=req.billing_cycle,
        amount=req.amount,
        payment_method=req.payment_method,
        sender_number=req.sender_number,
        transaction_id=req.transaction_id,
        status=req.status,
        admin_note=req.admin_note,
        processed_at=req.processed_at,
        created_at=req.created_at,
        has_duplicate_trx_id=has_duplicate_trx_id,
    )


def _is_paid_plan(plan: DropshipperPlan) -> bool:
    return (
        plan.monthly_price > 0
        or plan.yearly_price > 0
        or plan.monthly_price_tbd
        or plan.yearly_price_tbd
    )


async def ensure_default_plans(db: AsyncSession) -> list[DropshipperPlan]:
    existing = list(
        (await db.scalars(select(DropshipperPlan).order_by(DropshipperPlan.sort_order.asc()))).all()
    )
    if existing:
        return existing
    created: list[DropshipperPlan] = []
    for spec in _DEFAULT_PLANS:
        row = DropshipperPlan(**spec)
        db.add(row)
        created.append(row)
    await db.commit()
    return list(
        (await db.scalars(select(DropshipperPlan).order_by(DropshipperPlan.sort_order.asc()))).all()
    )


async def _get_starter_plan(db: AsyncSession) -> DropshipperPlan:
    plans = await ensure_default_plans(db)
    for p in plans:
        if p.slug == "starter":
            return p
    return plans[0]


async def list_public_plans(db: AsyncSession) -> DropshipperPlanListResponse:
    plans = await ensure_default_plans(db)
    settings = await _get_settings(db)
    now_dt = datetime.now(UTC)
    launch_active = is_launch_free_active(settings, now_dt)

    visible = [p for p in plans if p.is_active and p.is_public]
    if settings.launch_free_mode:
        visible = [p for p in visible if not _is_paid_plan(p)]

    return DropshipperPlanListResponse(
        items=[_to_plan_read(p) for p in visible],
        launch_free_mode=settings.launch_free_mode,
        launch_free_active=launch_active,
        launch_free_ends_at=settings.launch_free_ends_at,
        launch_notice_days=settings.launch_notice_days,
        subscription_grace_days=settings.subscription_grace_days,
    )


async def list_admin_plans(db: AsyncSession) -> DropshipperPlanListResponse:
    plans = await ensure_default_plans(db)
    settings = await _get_settings(db)
    now_dt = datetime.now(UTC)
    return DropshipperPlanListResponse(
        items=[_to_plan_read(p) for p in plans],
        launch_free_mode=settings.launch_free_mode,
        launch_free_active=is_launch_free_active(settings, now_dt),
        launch_free_ends_at=settings.launch_free_ends_at,
        launch_notice_days=settings.launch_notice_days,
        subscription_grace_days=settings.subscription_grace_days,
    )


async def admin_update_plan(
    db: AsyncSession,
    plan_id: uuid.UUID,
    payload: AdminDropshipperPlanUpdate,
    actor: User,
) -> DropshipperPlanRead:
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, plan_id)
    if plan is None:
        raise NotFoundError("Subscription plan not found")

    data = payload.model_dump(exclude_unset=True)

    # Keep underlying NOT NULL integer columns intact while allowing null price -> TBD flag
    if "monthly_price" in data:
        if data["monthly_price"] is None:
            data.pop("monthly_price")
            data.setdefault("monthly_price_tbd", True)
        elif "monthly_price_tbd" not in data:
            data["monthly_price_tbd"] = False

    if "yearly_price" in data:
        if data["yearly_price"] is None:
            data.pop("yearly_price")
            data.setdefault("yearly_price_tbd", True)
        elif "yearly_price_tbd" not in data:
            data["yearly_price_tbd"] = False

    for field, val in data.items():
        setattr(plan, field, val)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_PLAN_UPDATED,
        target_type="dropshipper_plan",
        target_id=plan.id,
        metadata={"plan_slug": plan.slug, **data},
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_all_stores_plan_changed(db)
    await db.commit()
    await db.refresh(plan)
    await public_cache.invalidate_dropshipping_plans()
    return _to_plan_read(plan)


_DHAKA_TZ = ZoneInfo("Asia/Dhaka")


def _dhaka_month_start_utc(now: datetime | None = None) -> datetime:
    current = now if now is not None else datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    dhaka_now = current.astimezone(_DHAKA_TZ)
    dhaka_start = dhaka_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return dhaka_start.astimezone(UTC)


async def _usage_counts(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> DropshipperSubscriptionUsage:
    ext_count = int(
        await db.scalar(
            select(func.count(DropshipperExternalProduct.id)).where(
                DropshipperExternalProduct.dropshipper_id == dropshipper_id
            )
        )
        or 0
    )
    month_start = _dhaka_month_start_utc(now)
    offline_count = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id == dropshipper_id,
                Order.origin == OrderOrigin.OFFLINE.value,
                Order.created_at >= month_start,
            )
        )
        or 0
    )
    return DropshipperSubscriptionUsage(
        external_products_count=ext_count,
        monthly_offline_orders_count=offline_count,
    )


async def _lock_profile(db: AsyncSession, dropshipper_id: uuid.UUID) -> DropshipperProfile | None:
    stmt = select(DropshipperProfile).where(DropshipperProfile.user_id == dropshipper_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def resolve_effective_plan(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> EffectivePlanResponse:
    """Resolve effective plan with launch mode, unified reminders, wallet auto-renew,
    grace period, account history and the configured post-grace expiry policy."""
    from app.services import dropship_expiry_service

    starter = await _get_starter_plan(db)
    settings = await _get_settings(db)
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    usage = await _usage_counts(db, dropshipper_id, now=now_dt)
    grace_days = max(0, settings.subscription_grace_days)
    launch_active = is_launch_free_active(settings, now_dt)

    def _finish(
        plan_read: DropshipperPlanRead,
        sub_read: DropshipperSubscriptionRead | None,
        in_grace: bool,
        days_rem: int | None,
        *,
        hold_active: bool = False,
        hold_started_at: datetime | None = None,
    ) -> EffectivePlanResponse:
        final_plan = _apply_launch_free_overlay(plan_read) if launch_active else plan_read
        return EffectivePlanResponse(
            plan=final_plan,
            subscription=sub_read,
            in_grace_period=in_grace,
            days_remaining=days_rem,
            usage=usage,
            order_hold_active=hold_active,
            order_hold_started_at=hold_started_at if hold_active else None,
            subscription_expiry_policy=settings.subscription_expiry_policy,
            launch_free_mode=settings.launch_free_mode,
            launch_free_active=launch_active,
            launch_free_ends_at=settings.launch_free_ends_at,
            subscription_grace_days=grace_days,
        )

    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()

    if sub is None:
        return _finish(_to_plan_read(starter), None, False, None)

    plan = sub.plan
    latest_method = await _latest_period_payment_method(db, dropshipper_id, plan.id)
    renewal_price = _plan_price(plan, sub.billing_cycle)
    if (renewal_price <= 0 and plan.slug == "starter") or sub.current_period_end is None:
        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            False,
            None,
        )

    period_end = _utc(sub.current_period_end)

    # Case A: Active period — delegate to shared lifecycle evaluator so nothing is sent twice
    if now_dt <= period_end:
        rem_sec = (period_end - now_dt).total_seconds()
        days_rem = max(1, int((rem_sec + 86399) // 86400))
        res = await dropship_expiry_service.evaluate_subscription_lifecycle(
            db, sub, settings, now=now_dt
        )
        dirty = res["reminders_sent"] > 0
        if sub.status != SubscriptionStatus.ACTIVE.value:
            sub.status = SubscriptionStatus.ACTIVE.value
            dirty = True
        if dirty:
            await db.commit()
            await db.refresh(sub)

        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            False,
            days_rem,
        )

    # Case B: Past current_period_end — attempt atomic wallet auto-renew first (if priced & active)
    if sub.auto_renew and renewal_price > 0 and not _is_price_tbd(plan, sub.billing_cycle):
        profile = await _lock_profile(db, dropshipper_id)
        if profile is not None and profile.available_balance >= renewal_price:
            idem = f"sub_renew:{sub.id}:{period_end.date().isoformat()}"
            tx = DropshipperWalletTransaction(
                dropshipper_id=dropshipper_id,
                entry_type=WalletEntryType.SUBSCRIPTION_PAYMENT.value,
                amount=-renewal_price,
                balance_bucket=WalletBucket.AVAILABLE.value,
                idempotency_key=idem,
                note=f"Auto-renewed {plan.name} ({sub.billing_cycle}) plan",
            )
            try:
                async with db.begin_nested():
                    db.add(tx)
                    await db.flush()
                    profile.available_balance -= renewal_price
                    tx.running_balance = profile.available_balance
                    new_end = now_dt + _period_delta(sub.billing_cycle)
                    sub.current_period_start = now_dt
                    sub.current_period_end = new_end
                    sub.grace_ends_at = new_end + timedelta(days=grace_days)
                    sub.status = SubscriptionStatus.ACTIVE.value
                    sub.warned_7d_at = None
                    sub.warned_3d_at = None
                    sub.warned_1d_at = None
                    await dropship_expiry_service.release_order_hold_if_active(
                        db, sub, actor_type="system", reason="Auto-renewed from wallet"
                    )
                await dropship_history_service.record_subscription_period(
                    db,
                    dropshipper_id=dropshipper_id,
                    plan_id=plan.id,
                    billing_cycle=sub.billing_cycle,
                    period_start=now_dt,
                    period_end=new_end,
                    amount=renewal_price,
                    payment_method=SubscriptionPeriodMethod.WALLET,
                    payment_reference=idem,
                    status=SubscriptionPeriodStatus.ACTIVE,
                    reason="Auto-renewed from wallet",
                )
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=dropshipper_id,
                    event_type=AccountEventType.PLAN_AUTO_RENEWED,
                    actor_type=AccountEventActorType.SYSTEM,
                    plan_id=plan.id,
                    amount=renewal_price,
                    method=SubscriptionPeriodMethod.WALLET.value,
                    reference=idem,
                    status=SubscriptionStatus.ACTIVE.value,
                    metadata={"billing_cycle": sub.billing_cycle, "plan_slug": plan.slug},
                )
                await notification_service.create_dropshipper_notification(
                    db,
                    dropshipper_id,
                    title=f"{plan.name} Plan Auto-Renewed",
                    message=(
                        f"৳{renewal_price} was deducted from your wallet to renew your "
                        f"{plan.name} ({sub.billing_cycle}) plan."
                    ),
                    notif_type="dropshipper_subscription",
                    url="/dropshipper/billing",
                )
                from app.services import storefront_revalidation

                storefront_revalidation.mark_plan_changed(db, dropshipper_id=dropshipper_id)
                await db.commit()
                await db.refresh(sub)
                new_days = max(1, int(((new_end - now_dt).total_seconds() + 86399) // 86400))
                return _finish(
                    _to_plan_read(plan),
                    _to_sub_read(sub, latest_payment_method=SubscriptionPeriodMethod.WALLET.value),
                    False,
                    new_days,
                )
            except IntegrityError:
                pass

    # Case C & D: Grace period or past grace -> unified lifecycle evaluator (notices + optional
    # hold) plus append-only account history for every status transition.
    prev_status = sub.status
    await dropship_expiry_service.evaluate_subscription_lifecycle(db, sub, settings, now=now_dt)
    grace_end = (
        _utc(sub.grace_ends_at) if sub.grace_ends_at else period_end + timedelta(days=grace_days)
    )
    in_grace = now_dt <= grace_end
    target_status = SubscriptionStatus.GRACE.value if in_grace else SubscriptionStatus.EXPIRED.value
    if sub.status != target_status:
        sub.status = target_status
        if in_grace:
            sub.grace_ends_at = grace_end
    if prev_status != sub.status:
        if in_grace:
            await dropship_history_service.record_account_event(
                db,
                dropshipper_id=dropshipper_id,
                event_type=AccountEventType.GRACE_STARTED,
                actor_type=AccountEventActorType.SYSTEM,
                plan_id=plan.id,
                status=SubscriptionStatus.GRACE.value,
                metadata={
                    "plan_slug": plan.slug,
                    "grace_ends_at": grace_end.isoformat(),
                    "grace_days": grace_days,
                },
            )
        else:
            await dropship_history_service.record_account_event(
                db,
                dropshipper_id=dropshipper_id,
                event_type=AccountEventType.EXPIRED,
                actor_type=AccountEventActorType.SYSTEM,
                plan_id=plan.id,
                status=SubscriptionStatus.EXPIRED.value,
                metadata={"plan_slug": plan.slug},
            )
            await dropship_history_service.record_account_event(
                db,
                dropshipper_id=dropshipper_id,
                event_type=AccountEventType.DOWNGRADED,
                actor_type=AccountEventActorType.SYSTEM,
                plan_id=starter.id,
                status=SubscriptionStatus.ACTIVE.value,
                reason="Soft downgrade to Starter after grace period",
                metadata={"from_plan_slug": plan.slug, "to_plan_slug": starter.slug},
            )
    if prev_status != sub.status:
        from app.services import storefront_revalidation

        storefront_revalidation.mark_plan_changed(db, dropshipper_id=dropshipper_id)
    await db.commit()
    await db.refresh(sub)

    if in_grace:
        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            True,
            0,
        )

    hold_active = (
        bool(sub.order_hold_active)
        and not settings.launch_free_mode
        and settings.subscription_expiry_policy == "hold_new_orders"
    )
    return _finish(
        _to_plan_read(starter),
        _to_sub_read(sub, latest_payment_method=latest_method),
        False,
        0,
        hold_active=hold_active,
        hold_started_at=sub.order_hold_started_at,
    )


class CachedStorePlanFeatures(BaseModel):
    """Compact read-only plan feature snapshot cached per store in Redis (A-11)."""

    plan_slug: str
    allow_landing_funnel: bool
    max_landing_pages: int | None = None
    hide_powered_by: bool
    allow_capi_and_gtm: bool
    allow_custom_domain: bool
    allow_incomplete_recovery: bool
    allow_multi_page_templates: bool = False
    max_custom_pages: int = 0
    max_external_products: int | None
    order_hold_active: bool
    in_grace_period: bool
    launch_free_active: bool


def _store_plan_cache_key(store_id: uuid.UUID) -> str:
    return f"store_plan_features:{store_id}"


async def invalidate_store_plan_features_cache(
    db: AsyncSession,
    *,
    store_id: uuid.UUID | None = None,
    dropshipper_id: uuid.UUID | None = None,
) -> None:
    """Best-effort invalidation of the per-store Redis plan feature cache."""
    from app.models.dropshipper_store import DropshipperStore
    from app.services.redis_client import redis_client

    target_store_id = store_id
    if target_store_id is None and dropshipper_id is not None:
        target_store_id = await db.scalar(
            select(DropshipperStore.id).where(DropshipperStore.dropshipper_id == dropshipper_id)
        )
    if target_store_id is not None:
        await redis_client.delete_key(_store_plan_cache_key(target_store_id))


async def try_auto_renew_subscription(
    db: AsyncSession,
    sub: DropshipperSubscription,
    settings_row: DropshippingSettings,
    *,
    now: datetime | None = None,
) -> bool:
    """Attempt idempotent wallet auto-renew for a past-due subscription.

    Shared by `resolve_effective_plan` (dashboard) and the hourly expiry job so
    shopper page views never trigger wallet debits or DB writes (A-11).
    Does NOT commit when called from a batch job unless `commit` is handled by caller —
    here we use a nested savepoint and return True if renewed.
    """
    from app.services import dropship_expiry_service

    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    if not sub.auto_renew or sub.current_period_end is None:
        return False
    period_end = _utc(sub.current_period_end)
    if now_dt <= period_end:
        return False

    plan = sub.plan
    if plan is None:
        plan = await db.get(DropshipperPlan, sub.plan_id)
        if plan is None:
            return False

    renewal_price = _plan_price(plan, sub.billing_cycle)
    if renewal_price <= 0 or _is_price_tbd(plan, sub.billing_cycle):
        return False

    profile = await _lock_profile(db, sub.dropshipper_id)
    if profile is None or profile.available_balance < renewal_price:
        return False

    grace_days = max(0, settings_row.subscription_grace_days)
    idem = f"sub_renew:{sub.id}:{period_end.date().isoformat()}"
    tx = DropshipperWalletTransaction(
        dropshipper_id=sub.dropshipper_id,
        entry_type=WalletEntryType.SUBSCRIPTION_PAYMENT.value,
        amount=-renewal_price,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=idem,
        note=f"Auto-renewed {plan.name} ({sub.billing_cycle}) plan",
    )
    try:
        async with db.begin_nested():
            db.add(tx)
            await db.flush()
            profile.available_balance -= renewal_price
            tx.running_balance = profile.available_balance
            new_end = now_dt + _period_delta(sub.billing_cycle)
            sub.current_period_start = now_dt
            sub.current_period_end = new_end
            sub.grace_ends_at = new_end + timedelta(days=grace_days)
            sub.status = SubscriptionStatus.ACTIVE.value
            sub.warned_7d_at = None
            sub.warned_3d_at = None
            sub.warned_1d_at = None
            await dropship_expiry_service.release_order_hold_if_active(
                db, sub, actor_type="system", reason="Auto-renewed from wallet"
            )
        await dropship_history_service.record_subscription_period(
            db,
            dropshipper_id=sub.dropshipper_id,
            plan_id=plan.id,
            billing_cycle=sub.billing_cycle,
            period_start=now_dt,
            period_end=new_end,
            amount=renewal_price,
            payment_method=SubscriptionPeriodMethod.WALLET,
            payment_reference=idem,
            status=SubscriptionPeriodStatus.ACTIVE,
            reason="Auto-renewed from wallet",
        )
        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=sub.dropshipper_id,
            event_type=AccountEventType.PLAN_AUTO_RENEWED,
            actor_type=AccountEventActorType.SYSTEM,
            plan_id=plan.id,
            amount=renewal_price,
            method=SubscriptionPeriodMethod.WALLET.value,
            reference=idem,
            status=SubscriptionStatus.ACTIVE.value,
            metadata={"billing_cycle": sub.billing_cycle, "plan_slug": plan.slug},
        )
        await notification_service.create_dropshipper_notification(
            db,
            sub.dropshipper_id,
            title=f"{plan.name} Plan Auto-Renewed",
            message=(
                f"৳{renewal_price} was deducted from your wallet to renew your "
                f"{plan.name} ({sub.billing_cycle}) plan."
            ),
            notif_type="dropshipper_subscription",
            url="/dropshipper/billing",
        )
        return True
    except IntegrityError:
        return False


def _default_starter_plan_read() -> DropshipperPlanRead:
    return DropshipperPlanRead(
        id=uuid.UUID(int=0),
        slug="starter",
        name="Starter",
        name_bn="স্টার্টার",
        description="",
        monthly_price=0,
        yearly_price=0,
        max_external_products=0,
        max_monthly_offline_orders=30,
        max_templates=1,
        allow_incomplete_recovery=False,
        allow_landing_funnel=False,
        max_landing_pages=0,
        allow_capi_and_gtm=False,
        allow_custom_domain=False,
        allow_own_courier_api=False,
        hide_powered_by=False,
        is_public=True,
        highlight_badge=None,
        is_active=True,
        is_price_tbd=False,
        sort_order=0,
    )


async def resolve_effective_plan_readonly(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> EffectivePlanResponse:
    """Read-only effective plan calculation for public/anonymous storefront paths (A-11).

    Performs ZERO INSERT/UPDATE/DELETE, ZERO commits, ZERO wallet debits, and skips
    dashboard usage count queries.
    """
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(
            id=1,
            launch_free_mode=False,
            subscription_grace_days=7,
            subscription_expiry_policy="soft_downgrade",
        )
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    grace_days = max(0, int(settings_row.subscription_grace_days or 0))
    launch_active = is_launch_free_active(settings_row, now_dt)
    empty_usage = DropshipperSubscriptionUsage(
        external_products_count=0, monthly_offline_orders_count=0
    )

    def _finish(
        plan_read: DropshipperPlanRead,
        sub_read: DropshipperSubscriptionRead | None,
        in_grace: bool,
        days_rem: int | None,
        *,
        hold_active: bool = False,
        hold_started_at: datetime | None = None,
    ) -> EffectivePlanResponse:
        final_plan = _apply_launch_free_overlay(plan_read) if launch_active else plan_read
        return EffectivePlanResponse(
            plan=final_plan,
            subscription=sub_read,
            in_grace_period=in_grace,
            days_remaining=days_rem,
            usage=empty_usage,
            order_hold_active=hold_active,
            order_hold_started_at=hold_started_at if hold_active else None,
            subscription_expiry_policy=settings_row.subscription_expiry_policy or "soft_downgrade",
            launch_free_mode=bool(settings_row.launch_free_mode),
            launch_free_active=launch_active,
            launch_free_ends_at=settings_row.launch_free_ends_at,
            subscription_grace_days=grace_days,
        )

    async def _starter_read() -> DropshipperPlanRead:
        row = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == "starter"))
        return _to_plan_read(row) if row is not None else _default_starter_plan_read()

    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()

    if sub is None:
        return _finish(await _starter_read(), None, False, None)

    plan = sub.plan
    latest_method = await _latest_period_payment_method(db, dropshipper_id, plan.id)
    hold_active = (
        bool(sub.order_hold_active)
        and not bool(settings_row.launch_free_mode)
        and settings_row.subscription_expiry_policy == "hold_new_orders"
    )
    renewal_price = _plan_price(plan, sub.billing_cycle)
    if (renewal_price <= 0 and plan.slug == "starter") or sub.current_period_end is None:
        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            False,
            None,
            hold_active=hold_active,
            hold_started_at=sub.order_hold_started_at,
        )

    period_end = _utc(sub.current_period_end)
    if now_dt <= period_end:
        rem_sec = (period_end - now_dt).total_seconds()
        days_rem = max(1, int((rem_sec + 86399) // 86400))
        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            False,
            days_rem,
            hold_active=hold_active,
            hold_started_at=sub.order_hold_started_at,
        )

    grace_end = (
        _utc(sub.grace_ends_at) if sub.grace_ends_at else period_end + timedelta(days=grace_days)
    )
    if now_dt <= grace_end:
        return _finish(
            _to_plan_read(plan),
            _to_sub_read(sub, latest_payment_method=latest_method),
            True,
            0,
            hold_active=hold_active,
            hold_started_at=sub.order_hold_started_at,
        )

    return _finish(
        await _starter_read(),
        _to_sub_read(sub, latest_payment_method=latest_method),
        False,
        0,
        hold_active=hold_active,
        hold_started_at=sub.order_hold_started_at,
    )


async def get_cached_store_plan_features(
    db: AsyncSession,
    store_id: uuid.UUID,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> CachedStorePlanFeatures:
    """Return per-store plan features from Redis cache (TTL <= 60s), or compute read-only."""
    from app.core.config import settings as app_settings
    from app.services.redis_client import redis_client

    ttl = int(app_settings.store_plan_features_cache_ttl_seconds)
    cache_key = _store_plan_cache_key(store_id)
    if ttl > 0 and now is None:
        cached = await redis_client.get_json(cache_key)
        if isinstance(cached, dict):
            try:
                return CachedStorePlanFeatures.model_validate(cached)
            except Exception:  # noqa: BLE001
                pass

    eff = await resolve_effective_plan_readonly(db, dropshipper_id, now=now)
    is_business = eff.launch_free_active or (eff.plan.slug or "").lower() == "business"
    features = CachedStorePlanFeatures(
        plan_slug=eff.plan.slug,
        allow_landing_funnel=eff.plan.allow_landing_funnel,
        max_landing_pages=eff.plan.max_landing_pages,
        hide_powered_by=eff.plan.hide_powered_by,
        allow_capi_and_gtm=eff.plan.allow_capi_and_gtm,
        allow_custom_domain=eff.plan.allow_custom_domain,
        allow_incomplete_recovery=eff.plan.allow_incomplete_recovery,
        allow_multi_page_templates=bool(eff.plan.allow_multi_page_templates or is_business),
        max_custom_pages=max(0, int(eff.plan.max_custom_pages or (10 if is_business else 0))),
        max_external_products=eff.plan.max_external_products,
        order_hold_active=eff.order_hold_active,
        in_grace_period=eff.in_grace_period,
        launch_free_active=eff.launch_free_active,
    )
    if ttl > 0 and now is None:
        await redis_client.set_json(cache_key, features.model_dump(), ttl_seconds=ttl)
    return features


async def get_public_store_plan_features(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    store_id: uuid.UUID | None = None,
) -> PublicStorePlanFeatures:
    if store_id is not None:
        cached = await get_cached_store_plan_features(db, store_id, dropshipper_id)
        return PublicStorePlanFeatures(
            allow_landing_funnel=cached.allow_landing_funnel,
            hide_powered_by=cached.hide_powered_by,
        )
    eff = await resolve_effective_plan_readonly(db, dropshipper_id)
    return PublicStorePlanFeatures(
        allow_landing_funnel=eff.plan.allow_landing_funnel,
        hide_powered_by=eff.plan.hide_powered_by,
    )


async def _activate_subscription(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    plan: DropshipperPlan,
    billing_cycle: str,
    auto_renew: bool,
    actor_type: str = "partner",
    actor_user_id: uuid.UUID | None = None,
    duration_days: int | None = None,
) -> tuple[DropshipperSubscription, AccountEventType, datetime, datetime]:
    """Upsert current subscription pointer and return (sub, lifecycle_event_type, start, end)."""
    from app.services import dropship_expiry_service

    settings = await _get_settings(db)
    grace_days = max(0, settings.subscription_grace_days)
    now = datetime.now(UTC)
    delta = (
        timedelta(days=duration_days) if duration_days is not None else _period_delta(billing_cycle)
    )

    sub = await db.scalar(
        select(DropshipperSubscription).where(
            DropshipperSubscription.dropshipper_id == dropshipper_id
        )
    )
    period_start = now
    if (
        sub is not None
        and sub.plan_id == plan.id
        and sub.status in (SubscriptionStatus.ACTIVE.value, SubscriptionStatus.GRACE.value)
        and sub.current_period_end is not None
    ):
        existing_end = (
            sub.current_period_end.replace(tzinfo=UTC)
            if sub.current_period_end.tzinfo is None
            else sub.current_period_end
        )
        period_start = max(now, existing_end)

    period_end = period_start + delta
    grace_end = period_end + timedelta(days=grace_days)

    if sub is None:
        event_type = AccountEventType.PLAN_PURCHASED
        sub = DropshipperSubscription(
            dropshipper_id=dropshipper_id,
            plan_id=plan.id,
            billing_cycle=billing_cycle,
            status=SubscriptionStatus.ACTIVE.value,
            auto_renew=auto_renew,
            current_period_start=now,
            current_period_end=period_end,
            grace_ends_at=grace_end,
        )
        db.add(sub)
    else:
        extending_same_plan = (
            sub.plan_id == plan.id
            and sub.status in (SubscriptionStatus.ACTIVE.value, SubscriptionStatus.GRACE.value)
            and period_start > now
        )
        if sub.plan_id == plan.id:
            event_type = AccountEventType.PLAN_RENEWED
        else:
            event_type = AccountEventType.PLAN_CHANGED
        sub.plan_id = plan.id
        sub.plan = plan
        sub.billing_cycle = billing_cycle
        sub.status = SubscriptionStatus.ACTIVE.value
        sub.auto_renew = auto_renew
        if not extending_same_plan or sub.current_period_start is None:
            sub.current_period_start = now
        sub.current_period_end = period_end
        sub.grace_ends_at = grace_end
        sub.warned_7d_at = None
        sub.warned_3d_at = None
        sub.warned_1d_at = None
        await dropship_expiry_service.release_order_hold_if_active(
            db,
            sub,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            reason="Subscription renewed or payment approved",
        )
    prior_period_status = (
        SubscriptionPeriodStatus.SUPERSEDED.value
        if event_type == AccountEventType.PLAN_CHANGED
        else SubscriptionPeriodStatus.COMPLETED.value
    )
    await db.execute(
        update(DropshipperSubscriptionPeriod)
        .where(
            DropshipperSubscriptionPeriod.dropshipper_id == dropshipper_id,
            DropshipperSubscriptionPeriod.status == SubscriptionPeriodStatus.ACTIVE.value,
        )
        .values(status=prior_period_status)
    )
    await db.flush()
    from app.services import storefront_revalidation

    storefront_revalidation.mark_plan_changed(db, dropshipper_id=dropshipper_id)
    return sub, event_type, period_start, period_end


def compute_upgrade_proration(
    *,
    current_sub: DropshipperSubscription | None,
    current_plan: DropshipperPlan | None,
    target_plan: DropshipperPlan,
    target_cycle: str,
    now: datetime | None = None,
) -> tuple[int, int, int, int, int, bool]:
    """Compute mid-cycle upgrade proration credit and net price.

    Returns (full_price, credit_amount, prorated_price, remaining_days, total_days, is_upgrade).
    Applies a fair remaining-days credit when upgrading mid-cycle from an active
    lower-priced paid plan to a higher-priced plan (e.g. Growth -> Business).
    """
    full_price = _plan_price(target_plan, target_cycle)
    if (
        current_sub is None
        or current_plan is None
        or current_sub.status != SubscriptionStatus.ACTIVE.value
        or current_sub.current_period_end is None
        or current_plan.id == target_plan.id
    ):
        return full_price, 0, full_price, 0, 0, False

    ref_now = now or datetime.now(UTC)
    period_end = current_sub.current_period_end
    if period_end.tzinfo is None:
        period_end = period_end.replace(tzinfo=UTC)
    if period_end <= ref_now:
        return full_price, 0, full_price, 0, 0, False

    current_cycle = current_sub.billing_cycle or BillingCycle.MONTHLY.value
    current_price = _plan_price(current_plan, current_cycle)
    if current_price <= 0 or full_price <= current_price:
        return full_price, 0, full_price, 0, 0, False

    period_start = current_sub.current_period_start
    if period_start is not None:
        if period_start.tzinfo is None:
            period_start = period_start.replace(tzinfo=UTC)
        total_days = max(1, (period_end - period_start).days)
    else:
        total_days = 365 if current_cycle == BillingCycle.YEARLY.value else 30

    remaining_seconds = max(0.0, (period_end - ref_now).total_seconds())
    remaining_days = min(total_days, max(0, math.ceil(remaining_seconds / 86400.0)))
    raw_credit = (Decimal(current_price) * Decimal(remaining_days) / Decimal(total_days)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    credit_amount = min(full_price, max(0, int(raw_credit)))
    prorated_price = max(0, full_price - credit_amount)
    return full_price, credit_amount, prorated_price, remaining_days, total_days, True


async def _load_upgrade_proration(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    target_plan: DropshipperPlan,
    target_cycle: str,
) -> tuple[int, int, int, int, int, bool, DropshipperPlan | None]:
    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()
    current_plan = sub.plan if sub is not None else None
    full_price, credit_amount, prorated_price, remaining_days, total_days, is_upgrade = (
        compute_upgrade_proration(
            current_sub=sub,
            current_plan=current_plan,
            target_plan=target_plan,
            target_cycle=target_cycle,
        )
    )
    return (
        full_price,
        credit_amount,
        prorated_price,
        remaining_days,
        total_days,
        is_upgrade,
        current_plan,
    )


async def get_upgrade_quote(
    db: AsyncSession,
    user: User,
    *,
    plan_id: uuid.UUID,
    billing_cycle: str,
) -> UpgradeQuoteResponse:
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, plan_id)
    if plan is None or not plan.is_active:
        raise NotFoundError("Selected subscription plan not found")
    if _is_price_tbd(plan, billing_cycle):
        raise UnprocessableError(
            "Pricing for this plan is coming soon and cannot be purchased yet",
            code="plan_price_tbd",
        )
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    (
        full_price,
        credit_amount,
        prorated_price,
        remaining_days,
        total_days,
        is_upgrade,
        current_plan,
    ) = await _load_upgrade_proration(db, user.id, plan, billing_cycle)
    cycle_lit: Literal["monthly", "yearly"] = (
        "yearly" if billing_cycle == BillingCycle.YEARLY.value else "monthly"
    )
    return UpgradeQuoteResponse(
        plan_id=plan.id,
        plan_slug=plan.slug,
        plan_name=plan.name,
        billing_cycle=cycle_lit,
        full_price=full_price,
        credit_amount=credit_amount,
        prorated_price=prorated_price,
        remaining_days=remaining_days,
        total_days=total_days,
        is_upgrade=is_upgrade,
        current_plan_name=current_plan.name if current_plan is not None else None,
        available_balance=int(profile.available_balance) if profile is not None else 0,
    )


async def subscribe_with_wallet(
    db: AsyncSession,
    user: User,
    payload: SubscribeWalletRequest,
    *,
    idempotency_key: str | None = None,
) -> EffectivePlanResponse:
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, payload.plan_id)
    if plan is None or not plan.is_active:
        raise NotFoundError("Selected subscription plan not found")

    if _is_price_tbd(plan, payload.billing_cycle):
        raise UnprocessableError(
            "Pricing for this plan is coming soon and cannot be purchased yet",
            code="plan_price_tbd",
        )

    profile = await _lock_profile(db, user.id)
    if profile is None:
        raise PermissionDeniedError("Approved dropshipper profile required")

    (
        full_price,
        credit_amount,
        amount,
        remaining_days,
        total_days,
        is_upgrade,
        _current_plan,
    ) = await _load_upgrade_proration(db, user.id, plan, payload.billing_cycle)

    client_key = (idempotency_key or "").strip()[:80] or None
    idem: str | None = None
    if client_key is not None:
        idem = f"sub_wallet:{user.id}:{plan.id}:{client_key}"
        existing_tx = await db.scalar(
            select(DropshipperWalletTransaction.id).where(
                DropshipperWalletTransaction.dropshipper_id == user.id,
                DropshipperWalletTransaction.idempotency_key == idem,
            )
        )
        existing_period = (
            existing_tx
            if existing_tx is not None
            else await db.scalar(
                select(DropshipperSubscriptionPeriod.id).where(
                    DropshipperSubscriptionPeriod.dropshipper_id == user.id,
                    DropshipperSubscriptionPeriod.payment_reference == idem,
                )
            )
        )
        if existing_period is not None:
            return await resolve_effective_plan(db, user.id)
    else:
        cutoff = datetime.now(UTC) - timedelta(seconds=60)
        recent_period = await db.scalar(
            select(DropshipperSubscriptionPeriod.id).where(
                DropshipperSubscriptionPeriod.dropshipper_id == user.id,
                DropshipperSubscriptionPeriod.plan_id == plan.id,
                DropshipperSubscriptionPeriod.payment_method
                == SubscriptionPeriodMethod.WALLET.value,
                DropshipperSubscriptionPeriod.created_at >= cutoff,
            )
        )
        if recent_period is not None:
            raise ConflictError(
                "A subscription purchase for this plan was just processed. Please wait a moment.",
                code="duplicate_subscription_attempt",
                message_bn="এই প্ল্যানের সাবস্ক্রিপশন পেমেন্ট এইমাত্র সম্পন্ন হয়েছে। অনুগ্রহ করে একটু অপেক্ষা করুন।",
            )
        if amount > 0:
            idem = f"sub_wallet:{user.id}:{plan.id}:{uuid.uuid4().hex[:12]}"

    if amount > 0:
        if profile.available_balance < amount:
            raise UnprocessableError(
                f"Insufficient wallet balance (available: ৳{profile.available_balance}, "
                f"required: ৳{amount}). Top up your wallet or pay via bKash/Bangla QR.",
                code="insufficient_available_balance",
                message_bn=(
                    f"ওয়ালেটে পর্যাপ্ত ব্যালেন্স নেই (আছে: ৳{profile.available_balance}, "
                    f"প্রয়োজন: ৳{amount})। ওয়ালেট টপ-আপ করুন বা bKash/Bangla QR দিয়ে পেমেন্ট করুন।"
                ),
            )
        assert idem is not None
        profile.available_balance -= amount
        wallet_note = (
            f"Upgraded to {plan.name} ({payload.billing_cycle}) — ৳{amount} "
            f"(৳{credit_amount} proration credit, {remaining_days}/{total_days} days)"
            if is_upgrade and credit_amount > 0
            else f"Subscribed to {plan.name} ({payload.billing_cycle}) plan"
        )
        db.add(
            DropshipperWalletTransaction(
                dropshipper_id=user.id,
                entry_type=WalletEntryType.SUBSCRIPTION_PAYMENT.value,
                amount=-amount,
                balance_bucket=WalletBucket.AVAILABLE.value,
                running_balance=profile.available_balance,
                idempotency_key=idem,
                note=wallet_note,
                created_by=user.id,
            )
        )

    _sub, lifecycle_event, period_start, period_end = await _activate_subscription(
        db,
        dropshipper_id=user.id,
        plan=plan,
        billing_cycle=payload.billing_cycle,
        auto_renew=payload.auto_renew,
    )
    event_reason = (
        f"Upgraded to {plan.name} ({payload.billing_cycle}) via wallet — ৳{amount}"
        + (f" (৳{credit_amount} proration credit)" if credit_amount > 0 else "")
        if is_upgrade
        else f"Purchased {plan.name} ({payload.billing_cycle}) via wallet — ৳{amount}"
    )
    await dropship_history_service.record_subscription_period(
        db,
        dropshipper_id=user.id,
        plan_id=plan.id,
        billing_cycle=payload.billing_cycle,
        period_start=period_start,
        period_end=period_end,
        amount=amount,
        payment_method=SubscriptionPeriodMethod.WALLET,
        payment_reference=idem,
        status=SubscriptionPeriodStatus.ACTIVE,
        reason=event_reason,
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=lifecycle_event,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user.id,
        plan_id=plan.id,
        amount=amount,
        method=SubscriptionPeriodMethod.WALLET.value,
        reference=idem,
        status=SubscriptionStatus.ACTIVE.value,
        reason=event_reason,
        metadata={
            "billing_cycle": payload.billing_cycle,
            "plan_slug": plan.slug,
            "plan_name": plan.name,
            "full_price": full_price,
            "credit_amount": credit_amount,
            "prorated_price": amount,
        },
    )
    await notification_service.create_dropshipper_notification(
        db,
        user.id,
        title=f"{plan.name} Plan Activated",
        message=f"Your {plan.name} ({payload.billing_cycle}) plan is now active!",
        notif_type="dropshipper_subscription",
        url="/dropshipper/billing",
    )
    if amount > 0:
        from app.services import dropship_referral_service

        await dropship_referral_service.maybe_credit_first_paid_plan(
            db,
            referee_user_id=user.id,
            paid_amount=amount,
            billing_cycle=payload.billing_cycle,
            trigger_ref=idem,
        )
    await db.commit()
    return await resolve_effective_plan(db, user.id)


async def create_manual_payment_request(
    db: AsyncSession,
    user: User,
    payload: ManualPlanPaymentCreateRequest,
    *,
    idempotency_key: str | None = None,
) -> PlanPaymentRequestRead:
    from app.services import dropship_wallet_service

    user_id = user.id
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, payload.plan_id)
    if plan is None or not plan.is_active:
        raise NotFoundError("Selected subscription plan not found")
    if _is_price_tbd(plan, payload.billing_cycle):
        raise UnprocessableError(
            "Pricing for this plan is coming soon and cannot be purchased yet",
            code="plan_price_tbd",
        )
    # Serialize concurrent submits for the same partner before checking Idempotency-Key,
    # so a same-key double submit replays instead of racing into the TrxID check (409).
    await _lock_profile(db, user_id)

    (
        _full_price,
        _credit_amount,
        amount,
        _rem_days,
        _tot_days,
        _is_up,
        _cur,
    ) = await _load_upgrade_proration(db, user_id, plan, payload.billing_cycle)
    if amount <= 0:
        raise UnprocessableError("Starter plan is free; no payment is required")

    client_key = (idempotency_key or "").strip()[:160] or None
    if client_key is not None:
        existing = (
            await db.execute(
                select(DropshipperPlanPaymentRequest)
                .options(selectinload(DropshipperPlanPaymentRequest.plan))
                .where(
                    DropshipperPlanPaymentRequest.dropshipper_id == user_id,
                    DropshipperPlanPaymentRequest.idempotency_key == client_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return _to_payment_read(existing)

    from app.core.config import settings as app_settings

    pending_payments = int(
        await db.scalar(
            select(func.count(DropshipperPlanPaymentRequest.id)).where(
                DropshipperPlanPaymentRequest.dropshipper_id == user_id,
                DropshipperPlanPaymentRequest.status == PlanPaymentStatus.PENDING.value,
            )
        )
        or 0
    )
    if pending_payments >= app_settings.dropship_max_pending_plan_payments:
        raise ConflictError(
            f"You already have {pending_payments} pending plan payment requests. "
            "Please wait for admin review before submitting another.",
            code="max_pending_plan_payments",
        )

    norm_trx = await dropship_wallet_service.ensure_unique_trx_id(
        db,
        payment_method=payload.payment_method,
        transaction_id=payload.transaction_id,
    )

    req = DropshipperPlanPaymentRequest(
        dropshipper_id=user_id,
        plan_id=plan.id,
        billing_cycle=payload.billing_cycle,
        amount=amount,
        payment_method=payload.payment_method,
        sender_number=payload.sender_number,
        transaction_id=payload.transaction_id,
        trx_id_normalized=norm_trx,
        idempotency_key=client_key,
        status=PlanPaymentStatus.PENDING.value,
    )
    try:
        async with db.begin_nested():
            db.add(req)
            await db.flush()
    except IntegrityError as exc:
        if client_key is not None:
            replayed = (
                await db.execute(
                    select(DropshipperPlanPaymentRequest)
                    .options(selectinload(DropshipperPlanPaymentRequest.plan))
                    .where(
                        DropshipperPlanPaymentRequest.dropshipper_id == user_id,
                        DropshipperPlanPaymentRequest.idempotency_key == client_key,
                    )
                )
            ).scalar_one_or_none()
            if replayed is not None:
                return _to_payment_read(replayed)
        raise ConflictError(
            "এই TrxID ইতিমধ্যে ব্যবহার করা হয়েছে। / This TrxID has already been used.",
            code="duplicate_trx_id",
        ) from exc
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user_id,
        event_type=AccountEventType.PLAN_PAYMENT_SUBMITTED,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user_id,
        plan_id=plan.id,
        amount=amount,
        method=payload.payment_method,
        reference=payload.transaction_id,
        status=PlanPaymentStatus.PENDING.value,
        metadata={
            "payment_request_id": str(req.id),
            "billing_cycle": payload.billing_cycle,
            "plan_slug": plan.slug,
        },
    )
    await db.commit()
    loaded = (
        await db.execute(
            select(DropshipperPlanPaymentRequest)
            .options(selectinload(DropshipperPlanPaymentRequest.plan))
            .where(DropshipperPlanPaymentRequest.id == req.id)
        )
    ).scalar_one()
    from app.services import dropship_notification_service

    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    shop_label = profile.shop_name if profile else user.full_name
    await dropship_notification_service.notify_admin_dropship_event(
        db,
        event_type="plan_payment_submitted",
        title=f"Plan Payment Submitted: ৳{loaded.amount} ({loaded.plan.name})",
        body=(
            f"{shop_label} submitted ৳{loaded.amount} for {loaded.plan.name} "
            f"({loaded.billing_cycle}, TrxID: {loaded.transaction_id})."
        ),
        telegram_lines=[
            f"Shop: {shop_label}",
            f"Plan: {loaded.plan.name} ({loaded.billing_cycle})",
            f"Amount: ৳{loaded.amount} via {loaded.payment_method}",
            f"TrxID: {loaded.transaction_id}",
        ],
        admin_path="/admin/dropshipping/plans",
        entity_id=str(loaded.id),
    )
    return _to_payment_read(loaded)


async def list_my_manual_payments(db: AsyncSession, user: User) -> PlanPaymentRequestListResponse:
    rows = list(
        (
            await db.scalars(
                select(DropshipperPlanPaymentRequest)
                .options(selectinload(DropshipperPlanPaymentRequest.plan))
                .where(DropshipperPlanPaymentRequest.dropshipper_id == user.id)
                .order_by(DropshipperPlanPaymentRequest.created_at.desc())
            )
        ).all()
    )
    return PlanPaymentRequestListResponse(
        items=[_to_payment_read(r) for r in rows],
        total=len(rows),
    )


async def update_auto_renew(
    db: AsyncSession, user: User, auto_renew: bool
) -> EffectivePlanResponse:
    sub = await db.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user.id)
    )
    if sub is None:
        raise NotFoundError("No active subscription found")
    sub.auto_renew = auto_renew
    if not auto_renew:
        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.PLAN_CANCELLED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            plan_id=sub.plan_id,
            status=sub.status,
            reason="Auto-renew disabled by partner",
            metadata={"auto_renew": False},
        )
    await db.commit()
    return await resolve_effective_plan(db, user.id)


async def admin_list_plan_payments(
    db: AsyncSession, *, status_filter: str | None = None
) -> PlanPaymentRequestListResponse:
    from app.services import dropship_wallet_service

    stmt = select(DropshipperPlanPaymentRequest).options(
        selectinload(DropshipperPlanPaymentRequest.plan)
    )
    if status_filter:
        stmt = stmt.where(DropshipperPlanPaymentRequest.status == status_filter)
    rows = list(
        (await db.scalars(stmt.order_by(DropshipperPlanPaymentRequest.created_at.desc()))).all()
    )
    dup_keys = await dropship_wallet_service.find_duplicate_trx_keys(db)
    return PlanPaymentRequestListResponse(
        items=[
            _to_payment_read(
                r,
                has_duplicate_trx_id=(
                    r.status != PlanPaymentStatus.REJECTED.value
                    and (
                        r.payment_method.strip().lower(),
                        dropship_wallet_service.normalize_trx_id(r.transaction_id),
                    )
                    in dup_keys
                ),
            )
            for r in rows
        ],
        total=len(rows),
    )


async def admin_approve_plan_payment(
    db: AsyncSession,
    payment_id: uuid.UUID,
    actor: User,
    admin_note: str = "",
) -> PlanPaymentRequestRead:
    stmt = (
        select(DropshipperPlanPaymentRequest)
        .options(selectinload(DropshipperPlanPaymentRequest.plan))
        .where(DropshipperPlanPaymentRequest.id == payment_id)
    )
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    req = (await db.execute(stmt)).scalar_one_or_none()
    if req is None:
        raise NotFoundError("Plan payment request not found")
    if req.status == PlanPaymentStatus.APPROVED.value:
        return _to_payment_read(req)
    if req.status != PlanPaymentStatus.PENDING.value:
        raise ConflictError("Plan payment request has already been rejected")

    req.status = PlanPaymentStatus.APPROVED.value
    req.admin_note = admin_note.strip()
    req.processed_by = actor.id
    req.processed_at = datetime.now(UTC)

    _sub, lifecycle_event, period_start, period_end = await _activate_subscription(
        db,
        dropshipper_id=req.dropshipper_id,
        plan=req.plan,
        billing_cycle=req.billing_cycle,
        auto_renew=True,
        actor_type="admin",
        actor_user_id=actor.id,
    )
    await dropship_history_service.record_subscription_period(
        db,
        dropshipper_id=req.dropshipper_id,
        plan_id=req.plan_id,
        billing_cycle=req.billing_cycle,
        period_start=period_start,
        period_end=period_end,
        amount=req.amount,
        payment_method=req.payment_method,
        payment_reference=req.transaction_id,
        status=SubscriptionPeriodStatus.ACTIVE,
        approved_by=actor.id,
        reason=req.admin_note or None,
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=req.dropshipper_id,
        event_type=AccountEventType.PLAN_PAYMENT_APPROVED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        plan_id=req.plan_id,
        amount=req.amount,
        method=req.payment_method,
        reference=req.transaction_id,
        status=PlanPaymentStatus.APPROVED.value,
        reason=req.admin_note or None,
        metadata={
            "payment_request_id": str(req.id),
            "billing_cycle": req.billing_cycle,
            "plan_slug": req.plan.slug,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=req.dropshipper_id,
        event_type=lifecycle_event,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        plan_id=req.plan_id,
        amount=req.amount,
        method=req.payment_method,
        reference=req.transaction_id,
        status=SubscriptionStatus.ACTIVE.value,
        reason=req.admin_note or None,
        metadata={"billing_cycle": req.billing_cycle, "plan_slug": req.plan.slug},
    )
    from app.services import dropship_notification_service

    partner_profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == req.dropshipper_id)
    )
    await dropship_notification_service.notify_partner_event(
        db,
        profile=partner_profile,
        user_id=req.dropshipper_id,
        category="money_payouts",
        title=f"{req.plan.name} Plan Payment Approved",
        message=(
            f"Your ৳{req.amount} payment (TrxID: {req.transaction_id}) was approved. "
            f"Your {req.plan.name} ({req.billing_cycle}) plan is now active!"
        ),
        title_bn=f"{req.plan.name} প্ল্যান পেমেন্ট অনুমোদিত হয়েছে",
        message_bn=(
            f"আপনার ৳{req.amount} পেমেন্ট (TrxID: {req.transaction_id}) অনুমোদিত হয়েছে। "
            f"আপনার {req.plan.name} ({req.billing_cycle}) প্ল্যান এখন সক্রিয়!"
        ),
        notif_type="dropshipper_subscription",
        url="/dropshipper/billing",
        is_money_event=True,
        commit=False,
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_TOPUP_APPROVED,
        target_type="dropshipper_plan_payment",
        target_id=req.id,
        metadata={
            "dropshipper_id": str(req.dropshipper_id),
            "amount": req.amount,
            "plan": req.plan.slug,
            "transaction_id": req.transaction_id,
        },
    )
    if req.amount > 0:
        from app.services import dropship_referral_service

        await dropship_referral_service.maybe_credit_first_paid_plan(
            db,
            referee_user_id=req.dropshipper_id,
            paid_amount=req.amount,
            billing_cycle=req.billing_cycle,
            trigger_ref=req.transaction_id,
        )
    await db.commit()
    loaded = (
        await db.execute(
            select(DropshipperPlanPaymentRequest)
            .options(selectinload(DropshipperPlanPaymentRequest.plan))
            .where(DropshipperPlanPaymentRequest.id == req.id)
        )
    ).scalar_one()
    return _to_payment_read(loaded)


async def admin_reject_plan_payment(
    db: AsyncSession,
    payment_id: uuid.UUID,
    actor: User,
    admin_note: str = "",
) -> PlanPaymentRequestRead:
    req = (
        await db.execute(
            select(DropshipperPlanPaymentRequest)
            .options(selectinload(DropshipperPlanPaymentRequest.plan))
            .where(DropshipperPlanPaymentRequest.id == payment_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise NotFoundError("Plan payment request not found")
    if req.status != PlanPaymentStatus.PENDING.value:
        raise ConflictError("Plan payment request has already been processed")

    req.status = PlanPaymentStatus.REJECTED.value
    req.admin_note = admin_note.strip()
    req.processed_by = actor.id
    req.processed_at = datetime.now(UTC)

    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=req.dropshipper_id,
        event_type=AccountEventType.PLAN_PAYMENT_REJECTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        plan_id=req.plan_id,
        amount=req.amount,
        method=req.payment_method,
        reference=req.transaction_id,
        status=PlanPaymentStatus.REJECTED.value,
        reason=req.admin_note or None,
        metadata={"payment_request_id": str(req.id), "plan_slug": req.plan.slug},
    )
    from app.services import dropship_notification_service

    partner_profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == req.dropshipper_id)
    )
    await dropship_notification_service.notify_partner_event(
        db,
        profile=partner_profile,
        user_id=req.dropshipper_id,
        category="money_payouts",
        title="Plan Payment Rejected",
        message=f"Your plan payment (TrxID: {req.transaction_id}) was rejected: {req.admin_note}.",
        title_bn="প্ল্যান পেমেন্ট বাতিল হয়েছে",
        message_bn=(
            f"আপনার প্ল্যান পেমেন্ট (TrxID: {req.transaction_id}) বাতিল করা হয়েছে: {req.admin_note}।"
        ),
        notif_type="dropshipper_subscription",
        url="/dropshipper/billing",
        is_money_event=True,
        commit=False,
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_TOPUP_REJECTED,
        target_type="dropshipper_plan_payment",
        target_id=req.id,
        metadata={
            "dropshipper_id": str(req.dropshipper_id),
            "transaction_id": req.transaction_id,
            "reason": req.admin_note,
        },
    )
    await db.commit()
    loaded = (
        await db.execute(
            select(DropshipperPlanPaymentRequest)
            .options(selectinload(DropshipperPlanPaymentRequest.plan))
            .where(DropshipperPlanPaymentRequest.id == req.id)
        )
    ).scalar_one()
    return _to_payment_read(loaded)


def enforce_plan_grant_policy(actor: User, duration_days: int, reason: str) -> None:
    """B-05: Require a non-empty reason and enforce role-based free plan grant day caps."""
    from app.core.config import settings as app_settings
    from app.models.user import UserRole

    if not reason or len(reason.strip()) < 3:
        raise UnprocessableError("A reason of at least 3 characters is required for plan grants.")
    is_super = actor.role == UserRole.SUPERADMIN
    max_days = (
        app_settings.plan_grant_max_days_superadmin
        if is_super
        else app_settings.plan_grant_max_days_editor
    )
    if duration_days > max_days:
        role_label = "Superadmin" if is_super else "Editor/Admin"
        raise UnprocessableError(
            f"{role_label} can grant at most {max_days} days per free plan grant "
            f"(requested {duration_days} days)."
        )


async def admin_grant_subscription(
    db: AsyncSession,
    *,
    profile_id: uuid.UUID,
    payload: AdminGrantSubscriptionRequest,
    actor: User,
) -> EffectivePlanResponse:
    """Admin manually grants, extends, or changes a partner's subscription with audited reason."""
    enforce_plan_grant_policy(actor, payload.duration_days, payload.reason)
    await ensure_default_plans(db)
    profile = await db.get(DropshipperProfile, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    plan = await db.get(DropshipperPlan, payload.plan_id)
    if plan is None:
        raise NotFoundError("Subscription plan not found")

    _sub, _evt, period_start, period_end = await _activate_subscription(
        db,
        dropshipper_id=profile.user_id,
        plan=plan,
        billing_cycle=payload.billing_cycle,
        auto_renew=False,
        actor_type="admin",
        actor_user_id=actor.id,
        duration_days=payload.duration_days,
    )
    await dropship_history_service.record_subscription_period(
        db,
        dropshipper_id=profile.user_id,
        plan_id=plan.id,
        billing_cycle=payload.billing_cycle,
        period_start=period_start,
        period_end=period_end,
        amount=0,
        payment_method=SubscriptionPeriodMethod.ADMIN_GRANT,
        payment_reference=None,
        status=SubscriptionPeriodStatus.ACTIVE,
        approved_by=actor.id,
        reason=payload.reason,
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=profile.user_id,
        event_type=AccountEventType.PLAN_GRANTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        plan_id=plan.id,
        amount=0,
        method=SubscriptionPeriodMethod.ADMIN_GRANT.value,
        status=SubscriptionStatus.ACTIVE.value,
        reason=payload.reason,
        metadata={
            "profile_id": str(profile.id),
            "plan_slug": plan.slug,
            "billing_cycle": payload.billing_cycle,
            "duration_days": payload.duration_days,
        },
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_PLAN_GRANTED,
        target_type="dropshipper_profile",
        target_id=profile.id,
        metadata={
            "dropshipper_id": str(profile.user_id),
            "plan_id": str(plan.id),
            "plan_slug": plan.slug,
            "billing_cycle": payload.billing_cycle,
            "duration_days": payload.duration_days,
            "reason": payload.reason,
        },
    )
    await notification_service.create_dropshipper_notification(
        db,
        profile.user_id,
        title=f"{plan.name} Plan Granted",
        message=(
            f"Admin granted you the {plan.name} plan for {payload.duration_days} days. "
            f"Reason: {payload.reason}"
        ),
        notif_type="dropshipper_subscription",
        url="/dropshipper/billing",
    )
    await db.commit()
    return await resolve_effective_plan(db, profile.user_id)


async def get_partner_history_response(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    event_type: str | None = None,
) -> PartnerHistoryResponse:
    periods, events, plans_by_id, users_by_id = await dropship_history_service.get_partner_history(
        db, dropshipper_id=dropshipper_id, event_type=event_type
    )

    def _actor_label(uid: uuid.UUID | None) -> str | None:
        if uid is None:
            return None
        u = users_by_id.get(uid)
        if u is None:
            return None
        return u.full_name or u.email or u.phone

    period_reads: list[DropshipperSubscriptionPeriodRead] = []
    for p in periods:
        pl = plans_by_id.get(p.plan_id)
        period_reads.append(
            DropshipperSubscriptionPeriodRead(
                id=p.id,
                dropshipper_id=p.dropshipper_id,
                plan_id=p.plan_id,
                plan_slug=pl.slug if pl else "unknown",
                plan_name=pl.name if pl else "Unknown",
                plan_name_bn=pl.name_bn if pl else "",
                billing_cycle=p.billing_cycle,
                period_start=p.period_start,
                period_end=p.period_end,
                amount=p.amount,
                payment_method=p.payment_method,
                payment_reference=p.payment_reference,
                status=p.status,
                approved_by=p.approved_by,
                approved_by_name=_actor_label(p.approved_by),
                reason=p.reason,
                created_at=p.created_at,
            )
        )

    event_reads: list[DropshipperAccountEventRead] = []
    for e in events:
        pl = plans_by_id.get(e.plan_id) if e.plan_id else None
        event_reads.append(
            DropshipperAccountEventRead(
                id=e.id,
                dropshipper_id=e.dropshipper_id,
                event_type=e.event_type,
                actor_type=e.actor_type,
                actor_user_id=e.actor_user_id,
                actor_name=_actor_label(e.actor_user_id),
                occurred_at=e.occurred_at,
                plan_id=e.plan_id,
                plan_slug=pl.slug if pl else None,
                plan_name=pl.name if pl else None,
                amount=e.amount,
                method=e.method,
                reference=e.reference,
                status=e.status,
                reason=e.reason,
                metadata=e.event_metadata or {},
            )
        )

    return PartnerHistoryResponse(periods=period_reads, events=event_reads)
