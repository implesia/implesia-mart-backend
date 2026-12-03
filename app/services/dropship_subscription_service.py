"""Phase 39 SaaS subscriptions: auto-renew, 7/3/1-day warnings, 3-day grace & soft downgrade."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import func, select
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
    BillingCycle,
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    PlanPaymentStatus,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperWalletTransaction,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order, OrderOrigin
from app.models.user import User
from app.schemas.dropshipper_subscription import (
    AdminDropshipperPlanUpdate,
    DropshipperPlanListResponse,
    DropshipperPlanRead,
    DropshipperSubscriptionRead,
    DropshipperSubscriptionUsage,
    EffectivePlanResponse,
    ManualPlanPaymentCreateRequest,
    PlanPaymentRequestListResponse,
    PlanPaymentRequestRead,
    PublicStorePlanFeatures,
    SubscribeWalletRequest,
)
from app.services import audit_service, notification_service, public_cache

GRACE_DAYS = 3

_DEFAULT_PLANS = (
    {
        "slug": "starter",
        "name": "Starter",
        "description": (
            "Free forever for Implesia Mart dropshipping with essential storefront tools."
        ),
        "monthly_price": 0,
        "yearly_price": 0,
        "max_external_products": 5,
        "max_monthly_offline_orders": 30,
        "allow_landing_funnel": False,
        "allow_incomplete_recovery": False,
        "allow_capi_and_gtm": False,
        "allow_custom_domain": False,
        "allow_own_courier_api": False,
        "hide_powered_by": False,
        "is_active": True,
        "sort_order": 1,
    },
    {
        "slug": "growth",
        "name": "Growth",
        "description": (
            "High-converting landing funnels, incomplete checkout recovery, Meta CAPI & GTM."
        ),
        "monthly_price": 499,
        "yearly_price": 4990,
        "max_external_products": 100,
        "max_monthly_offline_orders": None,
        "allow_landing_funnel": True,
        "allow_incomplete_recovery": True,
        "allow_capi_and_gtm": True,
        "allow_custom_domain": False,
        "allow_own_courier_api": False,
        "hide_powered_by": True,
        "is_active": True,
        "sort_order": 2,
    },
    {
        "slug": "business",
        "name": "Business",
        "description": (
            "Unlimited external products, custom domain, own courier API & full white-label."
        ),
        "monthly_price": 999,
        "yearly_price": 9990,
        "max_external_products": None,
        "max_monthly_offline_orders": None,
        "allow_landing_funnel": True,
        "allow_incomplete_recovery": True,
        "allow_capi_and_gtm": True,
        "allow_custom_domain": True,
        "allow_own_courier_api": True,
        "hide_powered_by": True,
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


def _period_delta(billing_cycle: str) -> timedelta:
    return timedelta(days=365) if billing_cycle == BillingCycle.YEARLY.value else timedelta(days=30)


def _to_plan_read(plan: DropshipperPlan) -> DropshipperPlanRead:
    return DropshipperPlanRead(
        id=plan.id,
        slug=plan.slug,
        name=plan.name,
        description=plan.description,
        monthly_price=plan.monthly_price,
        yearly_price=plan.yearly_price,
        max_external_products=plan.max_external_products,
        max_monthly_offline_orders=plan.max_monthly_offline_orders,
        allow_landing_funnel=plan.allow_landing_funnel,
        allow_incomplete_recovery=plan.allow_incomplete_recovery,
        allow_capi_and_gtm=plan.allow_capi_and_gtm,
        allow_custom_domain=plan.allow_custom_domain,
        allow_own_courier_api=plan.allow_own_courier_api,
        hide_powered_by=plan.hide_powered_by,
        is_active=plan.is_active,
        sort_order=plan.sort_order,
    )


def _to_sub_read(sub: DropshipperSubscription) -> DropshipperSubscriptionRead:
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
    )


def _to_payment_read(req: DropshipperPlanPaymentRequest) -> PlanPaymentRequestRead:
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
    active = [p for p in plans if p.is_active]
    return DropshipperPlanListResponse(items=[_to_plan_read(p) for p in active])


async def list_admin_plans(db: AsyncSession) -> DropshipperPlanListResponse:
    plans = await ensure_default_plans(db)
    return DropshipperPlanListResponse(items=[_to_plan_read(p) for p in plans])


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
    for field, val in data.items():
        setattr(plan, field, val)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPING_SETTINGS_UPDATED,
        target_type="dropshipper_plan",
        target_id=plan.id,
        metadata={"plan_slug": plan.slug, **data},
    )
    await db.commit()
    await db.refresh(plan)
    await public_cache.invalidate_dropshipping_plans()
    return _to_plan_read(plan)


async def _usage_counts(
    db: AsyncSession, dropshipper_id: uuid.UUID
) -> DropshipperSubscriptionUsage:
    ext_count = int(
        await db.scalar(
            select(func.count(DropshipperExternalProduct.id)).where(
                DropshipperExternalProduct.dropshipper_id == dropshipper_id
            )
        )
        or 0
    )
    now = datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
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
    """Resolve effective plan with unified reminders, wallet auto-renew, grace & expiry policy."""
    from app.models.dropshipping import DropshippingSettings
    from app.services import dropship_expiry_service

    starter = await _get_starter_plan(db)
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1)
        db.add(settings_row)
        await db.flush()
    grace_days = max(0, settings_row.subscription_grace_days)
    usage = await _usage_counts(db, dropshipper_id)
    now_dt = _utc(now) if now is not None else datetime.now(UTC)

    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()

    if sub is None:
        return EffectivePlanResponse(
            plan=_to_plan_read(starter),
            subscription=None,
            in_grace_period=False,
            days_remaining=None,
            usage=usage,
            order_hold_active=False,
            order_hold_started_at=None,
            subscription_expiry_policy=settings_row.subscription_expiry_policy,
            subscription_grace_days=grace_days,
        )

    plan = sub.plan
    renewal_price = _plan_price(plan, sub.billing_cycle)
    if renewal_price <= 0 or sub.current_period_end is None:
        return EffectivePlanResponse(
            plan=_to_plan_read(plan),
            subscription=_to_sub_read(sub),
            in_grace_period=False,
            days_remaining=None,
            usage=usage,
            order_hold_active=False,
            order_hold_started_at=None,
            subscription_expiry_policy=settings_row.subscription_expiry_policy,
            subscription_grace_days=grace_days,
        )

    period_end = _utc(sub.current_period_end)

    # Case A: Active period — delegate to shared lifecycle evaluator so nothing is sent twice
    if now_dt <= period_end:
        rem_sec = (period_end - now_dt).total_seconds()
        days_rem = max(1, int((rem_sec + 86399) // 86400))
        res = await dropship_expiry_service.evaluate_subscription_lifecycle(
            db, sub, settings_row, now=now_dt
        )
        dirty = res["reminders_sent"] > 0
        if sub.status != SubscriptionStatus.ACTIVE.value:
            sub.status = SubscriptionStatus.ACTIVE.value
            dirty = True
        if dirty:
            await db.commit()
            await db.refresh(sub)

        return EffectivePlanResponse(
            plan=_to_plan_read(plan),
            subscription=_to_sub_read(sub),
            in_grace_period=False,
            days_remaining=days_rem,
            usage=usage,
            order_hold_active=False,
            order_hold_started_at=None,
            subscription_expiry_policy=settings_row.subscription_expiry_policy,
            subscription_grace_days=grace_days,
        )

    # Case B: Past current_period_end — attempt atomic wallet auto-renew first
    if sub.auto_renew:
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
                await db.commit()
                await db.refresh(sub)
                new_days = max(1, int(((new_end - now_dt).total_seconds() + 86399) // 86400))
                return EffectivePlanResponse(
                    plan=_to_plan_read(plan),
                    subscription=_to_sub_read(sub),
                    in_grace_period=False,
                    days_remaining=new_days,
                    usage=usage,
                    order_hold_active=False,
                    order_hold_started_at=None,
                    subscription_expiry_policy=settings_row.subscription_expiry_policy,
                    subscription_grace_days=grace_days,
                )
            except IntegrityError:
                pass

    # Case C & D: Grace period or past grace -> evaluate unified lifecycle (notices + optional hold)
    await dropship_expiry_service.evaluate_subscription_lifecycle(db, sub, settings_row, now=now_dt)
    await db.commit()
    await db.refresh(sub)

    grace_end = (
        _utc(sub.grace_ends_at) if sub.grace_ends_at else period_end + timedelta(days=grace_days)
    )
    if now_dt <= grace_end:
        return EffectivePlanResponse(
            plan=_to_plan_read(plan),
            subscription=_to_sub_read(sub),
            in_grace_period=True,
            days_remaining=0,
            usage=usage,
            order_hold_active=False,
            order_hold_started_at=None,
            subscription_expiry_policy=settings_row.subscription_expiry_policy,
            subscription_grace_days=grace_days,
        )

    hold_active = bool(sub.order_hold_active) and not settings_row.launch_free_mode
    return EffectivePlanResponse(
        plan=_to_plan_read(starter),
        subscription=_to_sub_read(sub),
        in_grace_period=False,
        days_remaining=0,
        usage=usage,
        order_hold_active=hold_active,
        order_hold_started_at=sub.order_hold_started_at if hold_active else None,
        subscription_expiry_policy=settings_row.subscription_expiry_policy,
        subscription_grace_days=grace_days,
    )


async def get_public_store_plan_features(
    db: AsyncSession, dropshipper_id: uuid.UUID
) -> PublicStorePlanFeatures:
    eff = await resolve_effective_plan(db, dropshipper_id)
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
) -> DropshipperSubscription:
    from app.models.dropshipping import DropshippingSettings
    from app.services import dropship_expiry_service

    settings_row = await db.get(DropshippingSettings, 1)
    grace_days = max(0, settings_row.subscription_grace_days if settings_row else GRACE_DAYS)
    now = datetime.now(UTC)
    period_end = now + _period_delta(billing_cycle)
    grace_end = period_end + timedelta(days=grace_days)

    sub = await db.scalar(
        select(DropshipperSubscription).where(
            DropshipperSubscription.dropshipper_id == dropshipper_id
        )
    )
    if sub is None:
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
        sub.plan_id = plan.id
        sub.billing_cycle = billing_cycle
        sub.status = SubscriptionStatus.ACTIVE.value
        sub.auto_renew = auto_renew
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
    await db.flush()
    return sub


async def subscribe_with_wallet(
    db: AsyncSession,
    user: User,
    payload: SubscribeWalletRequest,
) -> EffectivePlanResponse:
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, payload.plan_id)
    if plan is None or not plan.is_active:
        raise NotFoundError("Selected subscription plan not found")

    amount = _plan_price(plan, payload.billing_cycle)
    profile = await _lock_profile(db, user.id)
    if profile is None:
        raise PermissionDeniedError("Approved dropshipper profile required")

    if amount > 0:
        if profile.available_balance < amount:
            raise UnprocessableError(
                f"Insufficient wallet balance (available: ৳{profile.available_balance}, "
                f"required: ৳{amount}). Top up your wallet or pay via bKash/Bangla QR."
            )
        idem = f"sub_wallet:{user.id}:{plan.id}:{uuid.uuid4().hex[:12]}"
        db.add(
            DropshipperWalletTransaction(
                dropshipper_id=user.id,
                entry_type=WalletEntryType.SUBSCRIPTION_PAYMENT.value,
                amount=-amount,
                balance_bucket=WalletBucket.AVAILABLE.value,
                idempotency_key=idem,
                note=f"Subscribed to {plan.name} ({payload.billing_cycle}) plan",
                created_by=user.id,
            )
        )
        profile.available_balance -= amount

    await _activate_subscription(
        db,
        dropshipper_id=user.id,
        plan=plan,
        billing_cycle=payload.billing_cycle,
        auto_renew=payload.auto_renew,
    )
    await notification_service.create_dropshipper_notification(
        db,
        user.id,
        title=f"{plan.name} Plan Activated",
        message=f"Your {plan.name} ({payload.billing_cycle}) plan is now active!",
        notif_type="dropshipper_subscription",
        url="/dropshipper/billing",
    )
    await db.commit()
    return await resolve_effective_plan(db, user.id)


async def create_manual_payment_request(
    db: AsyncSession,
    user: User,
    payload: ManualPlanPaymentCreateRequest,
) -> PlanPaymentRequestRead:
    await ensure_default_plans(db)
    plan = await db.get(DropshipperPlan, payload.plan_id)
    if plan is None or not plan.is_active:
        raise NotFoundError("Selected subscription plan not found")
    amount = _plan_price(plan, payload.billing_cycle)
    if amount <= 0:
        raise UnprocessableError("Starter plan is free; no payment is required")

    req = DropshipperPlanPaymentRequest(
        dropshipper_id=user.id,
        plan_id=plan.id,
        billing_cycle=payload.billing_cycle,
        amount=amount,
        payment_method=payload.payment_method,
        sender_number=payload.sender_number,
        transaction_id=payload.transaction_id,
        status=PlanPaymentStatus.PENDING.value,
    )
    db.add(req)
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
    await db.commit()
    return await resolve_effective_plan(db, user.id)


async def admin_list_plan_payments(
    db: AsyncSession, *, status_filter: str | None = None
) -> PlanPaymentRequestListResponse:
    stmt = select(DropshipperPlanPaymentRequest).options(
        selectinload(DropshipperPlanPaymentRequest.plan)
    )
    if status_filter:
        stmt = stmt.where(DropshipperPlanPaymentRequest.status == status_filter)
    rows = list(
        (await db.scalars(stmt.order_by(DropshipperPlanPaymentRequest.created_at.desc()))).all()
    )
    return PlanPaymentRequestListResponse(
        items=[_to_payment_read(r) for r in rows],
        total=len(rows),
    )


async def admin_approve_plan_payment(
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

    req.status = PlanPaymentStatus.APPROVED.value
    req.admin_note = admin_note.strip()
    req.processed_by = actor.id
    req.processed_at = datetime.now(UTC)

    await _activate_subscription(
        db,
        dropshipper_id=req.dropshipper_id,
        plan=req.plan,
        billing_cycle=req.billing_cycle,
        auto_renew=True,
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
