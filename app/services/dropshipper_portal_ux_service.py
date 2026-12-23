"""Service logic for Phase 4B Dropshipper Portal UX (onboarding, bulk actions, billing history)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import BackgroundTasks
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, ConflictError, PermissionDeniedError
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
)
from app.models.dropshipping import (
    DropshipperPayoutAccountChangeRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    WalletEntryType,
)
from app.models.order import Order
from app.models.product import Product
from app.models.user import User
from app.schemas.dropshipper_portal_ux import (
    BulkAddCatalogResponse,
    BulkConfirmOrderFailure,
    BulkConfirmOrdersResponse,
    OnboardingChecklistResponse,
    OnboardingStepRead,
    PartnerBillingHistoryItem,
    PartnerBillingHistoryResponse,
    PayoutAccountChangeCreate,
    PayoutAccountChangeListResponse,
    PayoutAccountChangeRead,
)
from app.services import dropshipper_hybrid_service, dropshipping_service


async def _require_approved_profile(db: AsyncSession, user: User) -> DropshipperProfile:
    prof = await db.scalar(select(DropshipperProfile).where(DropshipperProfile.user_id == user.id))
    if prof is None or prof.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Approved dropshipper account required.")
    return prof


async def get_onboarding_checklist(db: AsyncSession, user: User) -> OnboardingChecklistResponse:
    prof = await _require_approved_profile(db, user)
    settings_row = await db.get(DropshippingSettings, 1)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )

    product_count = 0
    priced_count = 0
    if store is not None:
        product_count = int(
            await db.scalar(
                select(func.count(DropshipperStoreProduct.id)).where(
                    DropshipperStoreProduct.store_id == store.id,
                    DropshipperStoreProduct.is_active.is_(True),
                )
            )
            or 0
        )
        priced_count = int(
            await db.scalar(
                select(func.count(DropshipperStoreProduct.id)).where(
                    DropshipperStoreProduct.store_id == store.id,
                    DropshipperStoreProduct.is_active.is_(True),
                    DropshipperStoreProduct.selling_price > 0,
                )
            )
            or 0
        )

    order_count = int(
        await db.scalar(select(func.count(Order.id)).where(Order.dropshipper_id == user.id)) or 0
    )

    steps = [
        OnboardingStepRead(
            key="add_email",
            completed=bool(user.email and user.email.strip()),
            href="/dashboard/profile",
        ),
        OnboardingStepRead(
            key="verified_payout",
            completed=bool(prof.payout_account_number and prof.payout_account_number.strip()),
            href="/dropshipper/wallet",
        ),
        OnboardingStepRead(
            key="first_product",
            completed=product_count > 0,
            href="/dropshipper/catalog",
        ),
        OnboardingStepRead(
            key="set_prices",
            completed=priced_count > 0,
            href="/dropshipper/products",
        ),
        OnboardingStepRead(
            key="go_live",
            completed=bool(store and store.is_published),
            href="/dropshipper/storefront",
        ),
        OnboardingStepRead(
            key="share_store_link",
            completed=prof.onboarding_store_shared_at is not None,
            href="/dropshipper/storefront",
        ),
        OnboardingStepRead(
            key="first_order",
            completed=order_count > 0,
            href="/dropshipper/orders",
        ),
    ]
    completed = sum(1 for s in steps if s.completed)
    total = len(steps)
    pct = round((completed / total) * 100) if total else 0

    return OnboardingChecklistResponse(
        steps=steps,
        completed_count=completed,
        total_count=total,
        percent=pct,
        dismissed=prof.onboarding_dismissed_at is not None,
        help_video_url=settings_row.onboarding_help_video_url if settings_row else None,
        store_slug=store.slug if store else None,
    )


async def dismiss_onboarding(db: AsyncSession, user: User) -> OnboardingChecklistResponse:
    prof = await _require_approved_profile(db, user)
    prof.onboarding_dismissed_at = datetime.now(UTC)
    await db.commit()
    return await get_onboarding_checklist(db, user)


async def mark_store_shared(db: AsyncSession, user: User) -> OnboardingChecklistResponse:
    prof = await _require_approved_profile(db, user)
    if prof.onboarding_store_shared_at is None:
        prof.onboarding_store_shared_at = datetime.now(UTC)
        await db.commit()
    return await get_onboarding_checklist(db, user)


async def bulk_add_catalog_products(
    db: AsyncSession, user: User, product_ids: list[uuid.UUID]
) -> BulkAddCatalogResponse:
    prof = await _require_approved_profile(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        store = DropshipperStore(
            dropshipper_id=user.id,
            profile_id=prof.id,
            slug=prof.shop_slug,
            is_published=False,
            brand_config={"shop_name": prof.shop_name, "phone": prof.shop_phone},
        )
        db.add(store)
        await db.flush()

    existing_ids = set(
        (
            await db.scalars(
                select(DropshipperStoreProduct.product_id).where(
                    DropshipperStoreProduct.store_id == store.id
                )
            )
        ).all()
    )
    prods = list(
        (
            await db.scalars(
                select(Product).where(
                    Product.id.in_(list(set(product_ids))),
                    Product.allow_dropshipping.is_(True),
                    Product.published.is_(True),
                )
            )
        ).all()
    )

    ds_settings = await dropshipping_service.get_settings_row(db)
    added = 0
    skipped = 0
    for p in prods:
        if p.id in existing_ids:
            skipped += 1
            continue
        wholesale = int(p.dropship_price) if p.dropship_price is not None else int(p.price or 0)
        default_sell, _, _, _ = dropshipping_service.compute_default_catalog_selling_price(
            wholesale,
            suggested_retail=p.price,
            dropship_suggested_price=p.dropship_suggested_price,
            min_sell_price=p.min_sell_price,
            platform_fee_percent=ds_settings.platform_fee_percent,
            packaging_fee_flat=ds_settings.packaging_fee_flat,
        )
        db.add(
            DropshipperStoreProduct(
                store_id=store.id,
                product_id=p.id,
                selling_price=int(default_sell),
                is_active=True,
            )
        )
        added += 1

    skipped += max(0, len(set(product_ids)) - len(prods))
    if added > 0:
        from app.services import storefront_revalidation

        storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    return BulkAddCatalogResponse(added=added, skipped=skipped)


async def bulk_confirm_orders(
    db: AsyncSession,
    user: User,
    order_numbers: list[str],
    *,
    background: BackgroundTasks | None = None,
) -> BulkConfirmOrdersResponse:
    await _require_approved_profile(db, user)
    confirmed: list[str] = []
    failed: list[BulkConfirmOrderFailure] = []
    for num in order_numbers:
        cleaned = num.strip()
        if not cleaned:
            continue
        try:
            await dropshipper_hybrid_service.send_order_to_implesia(
                db, user, cleaned, background=background
            )
            confirmed.append(cleaned)
        except AppError as exc:
            failed.append(BulkConfirmOrderFailure(order_number=cleaned, reason=exc.message))
        except Exception:
            import structlog

            structlog.get_logger(__name__).exception(
                "bulk_confirm_order_unexpected_error",
                order_number=cleaned,
                user_id=str(user.id),
            )
            failed.append(
                BulkConfirmOrderFailure(
                    order_number=cleaned,
                    reason="Could not confirm this order",
                )
            )
    return BulkConfirmOrdersResponse(confirmed=confirmed, failed=failed)


async def get_partner_billing_history(
    db: AsyncSession, user: User
) -> PartnerBillingHistoryResponse:
    await _require_approved_profile(db, user)
    plans = {p.id: p.name for p in (await db.scalars(select(DropshipperPlan))).all()}
    reqs = list(
        (
            await db.scalars(
                select(DropshipperPlanPaymentRequest)
                .where(DropshipperPlanPaymentRequest.dropshipper_id == user.id)
                .order_by(desc(DropshipperPlanPaymentRequest.created_at))
            )
        ).all()
    )
    wallet_txs = list(
        (
            await db.scalars(
                select(DropshipperWalletTransaction)
                .where(
                    DropshipperWalletTransaction.dropshipper_id == user.id,
                    DropshipperWalletTransaction.entry_type
                    == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
                )
                .order_by(desc(DropshipperWalletTransaction.created_at))
            )
        ).all()
    )

    items: list[PartnerBillingHistoryItem] = []
    for r in reqs:
        items.append(
            PartnerBillingHistoryItem(
                id=r.id,
                source="manual_payment",
                plan_name=plans.get(r.plan_id, "Plan"),
                billing_cycle=r.billing_cycle,
                amount=int(r.amount or 0),
                payment_method=r.payment_method,
                transaction_id=r.transaction_id,
                status=r.status,
                created_at=r.created_at,
                processed_at=r.processed_at,
                note=r.admin_note,
            )
        )
    for tx in wallet_txs:
        items.append(
            PartnerBillingHistoryItem(
                id=tx.id,
                source="wallet_payment",
                plan_name=tx.note or "Wallet Subscription",
                billing_cycle="monthly",
                amount=abs(int(tx.amount or 0)),
                payment_method="wallet",
                transaction_id=tx.idempotency_key[:32],
                status="approved",
                created_at=tx.created_at,
                processed_at=tx.created_at,
                note=tx.note,
            )
        )
    items.sort(key=lambda x: x.created_at, reverse=True)
    return PartnerBillingHistoryResponse(items=items, total=len(items))


async def list_payout_account_change_requests(
    db: AsyncSession, user: User
) -> PayoutAccountChangeListResponse:
    await _require_approved_profile(db, user)
    rows = list(
        (
            await db.scalars(
                select(DropshipperPayoutAccountChangeRequest)
                .where(DropshipperPayoutAccountChangeRequest.dropshipper_id == user.id)
                .order_by(desc(DropshipperPayoutAccountChangeRequest.created_at))
            )
        ).all()
    )
    return PayoutAccountChangeListResponse(
        items=[
            PayoutAccountChangeRead(
                id=r.id,
                payout_method=r.payout_method,
                payout_account_number=r.payout_account_number,
                payout_account_name=r.payout_account_name,
                bank_name=r.bank_name,
                bank_branch=r.bank_branch,
                reason=r.reason,
                status=r.status,
                admin_note=r.admin_note,
                created_at=r.created_at,
                processed_at=r.processed_at,
            )
            for r in rows
        ],
        total=len(rows),
    )


async def create_payout_account_change_request(
    db: AsyncSession, user: User, payload: PayoutAccountChangeCreate
) -> PayoutAccountChangeRead:
    prof = await _require_approved_profile(db, user)
    pending = await db.scalar(
        select(DropshipperPayoutAccountChangeRequest).where(
            DropshipperPayoutAccountChangeRequest.dropshipper_id == user.id,
            DropshipperPayoutAccountChangeRequest.status == "pending",
        )
    )
    if pending is not None:
        raise ConflictError("You already have a pending payout account change request.")
    req = DropshipperPayoutAccountChangeRequest(
        dropshipper_id=user.id,
        profile_id=prof.id,
        payout_method=payload.payout_method,
        payout_account_number=payload.payout_account_number.strip(),
        payout_account_name=payload.payout_account_name.strip(),
        bank_name=payload.bank_name.strip() if payload.bank_name else None,
        bank_branch=payload.bank_branch.strip() if payload.bank_branch else None,
        reason=payload.reason.strip(),
        status="pending",
    )
    db.add(req)
    await db.commit()
    await db.refresh(req)
    return PayoutAccountChangeRead(
        id=req.id,
        payout_method=req.payout_method,
        payout_account_number=req.payout_account_number,
        payout_account_name=req.payout_account_name,
        bank_name=req.bank_name,
        bank_branch=req.bank_branch,
        reason=req.reason,
        status=req.status,
        admin_note=req.admin_note,
        created_at=req.created_at,
        processed_at=req.processed_at,
    )
