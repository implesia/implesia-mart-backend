"""1-Level Direct Dropshipper Referral Program engine.

Features:
- 100% dynamic admin-controlled thresholds & reward rates (from `dropshipping_settings`).
- On-demand unique `referral_code` generation for approved partners (no broken legacy rows).
- Strict anti-fraud check (same user_id, normalized NID, phone, or payout account).
- Trigger 1 (Delivery Milestone): auto-credits referrer & referee `available_balance` when a
  referred partner reaches `referral_min_delivered_orders` settled (T+3 unlocked, non-returned)
  deliveries.
- Trigger 2 (First Paid Plan Upgrade): auto-credits referrer `floor(paid_amount * pct / 100)`
  on a referred partner's first paid Growth/Business subscription (monthly or yearly).
- Strictly idempotent via DB unique constraint `(referrer_id, referee_id, reward_type)` and
  wallet transaction `idempotency_key`; wrapped in savepoints so edge cases never crash
  order unlock or subscription activation.
"""

from __future__ import annotations

import re
import secrets
import uuid
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperReferralReward,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    ReferralRewardStatus,
    ReferralRewardType,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.schemas.dropshipping import (
    AdminReferralOverviewResponse,
    AdminReferralRelationshipRead,
    AdminReferralRewardRead,
    PartnerReferralItemRead,
    PartnerReferralSummaryResponse,
    PublicReferralCodeCheckResponse,
    ReferralConfigSummary,
)

logger = get_logger(__name__)

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _is_sqlite(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "sqlite"


def _norm_digits(value: str | None) -> str:
    return re.sub(r"\D+", "", value or "")


def _norm_phone(value: str | None) -> str:
    digits = _norm_digits(value)
    if len(digits) >= 11:
        return digits[-11:]
    return digits


def _norm_account(value: str | None) -> str:
    return re.sub(r"[\s\-]+", "", (value or "").strip()).lower()


def _config_summary(settings_row: DropshippingSettings) -> ReferralConfigSummary:
    return ReferralConfigSummary(
        referral_enabled=bool(getattr(settings_row, "referral_enabled", True)),
        referral_min_delivered_orders=max(
            1, int(getattr(settings_row, "referral_min_delivered_orders", 5) or 5)
        ),
        referral_delivery_bonus_referrer=max(
            0, int(getattr(settings_row, "referral_delivery_bonus_referrer", 250) or 0)
        ),
        referral_delivery_bonus_referee=max(
            0, int(getattr(settings_row, "referral_delivery_bonus_referee", 100) or 0)
        ),
        referral_plan_bonus_monthly_pct=max(
            0, min(100, int(getattr(settings_row, "referral_plan_bonus_monthly_pct", 20) or 0))
        ),
        referral_plan_bonus_yearly_pct=max(
            0, min(100, int(getattr(settings_row, "referral_plan_bonus_yearly_pct", 10) or 0))
        ),
    )


async def _get_settings(db: AsyncSession) -> DropshippingSettings:
    row = await db.get(DropshippingSettings, 1)
    if row is None:
        row = DropshippingSettings(id=1)
        db.add(row)
        await db.flush()
    return row


async def ensure_partner_referral_code(
    db: AsyncSession,
    profile: DropshipperProfile,
    *,
    commit: bool = False,
) -> str:
    """Return existing `profile.referral_code` or generate and persist a clean unique code."""
    if profile.referral_code:
        return profile.referral_code
    for _ in range(12):
        suffix = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
        candidate = f"IMP-{suffix}"
        exists = await db.scalar(
            select(DropshipperProfile.id).where(DropshipperProfile.referral_code == candidate)
        )
        if exists is None:
            profile.referral_code = candidate
            await db.flush()
            if commit:
                await db.commit()
            return candidate
    # Ultra-rare fallback with UUID hex
    fallback = f"IMP-{uuid.uuid4().hex[:8].upper()}"
    profile.referral_code = fallback
    await db.flush()
    if commit:
        await db.commit()
    return fallback


async def resolve_referrer_by_code(
    db: AsyncSession,
    raw_code: str | None,
    *,
    applicant_user_id: uuid.UUID,
) -> uuid.UUID | None:
    """Resolve an optional referral code to an approved referrer `user_id`.

    Gracefully returns None for blank, invalid, unapproved, or self-referral codes
    so partner signup is never blocked.
    """
    code = (raw_code or "").strip().upper()
    if not code:
        return None
    referrer = await db.scalar(
        select(DropshipperProfile).where(
            func.upper(DropshipperProfile.referral_code) == code,
            DropshipperProfile.status == DropshipperStatus.APPROVED.value,
        )
    )
    if referrer is None or referrer.user_id == applicant_user_id:
        return None
    return referrer.user_id


def check_referral_fraud(
    referrer_profile: DropshipperProfile,
    referrer_user: User | None,
    referee_profile: DropshipperProfile,
    referee_user: User | None,
) -> str | None:
    """Return a fraud reason string if referrer and referee share identity/payout signals."""
    if referrer_profile.user_id == referee_profile.user_id:
        return "same_user_id"

    ref_nid = _norm_digits(referrer_profile.nid_number_normalized or referrer_profile.nid_number)
    new_nid = _norm_digits(referee_profile.nid_number_normalized or referee_profile.nid_number)
    if ref_nid and new_nid and ref_nid == new_nid:
        return "shared_nid"

    ref_phones = {
        p
        for p in (
            _norm_phone(referrer_profile.shop_phone),
            _norm_phone(referrer_user.phone if referrer_user else None),
        )
        if p
    }
    new_phones = {
        p
        for p in (
            _norm_phone(referee_profile.shop_phone),
            _norm_phone(referee_user.phone if referee_user else None),
        )
        if p
    }
    if ref_phones and new_phones and (ref_phones & new_phones):
        return "shared_phone"

    ref_acct = _norm_account(referrer_profile.payout_account_number)
    new_acct = _norm_account(referee_profile.payout_account_number)
    if ref_acct and new_acct and ref_acct == new_acct:
        return "shared_payout_account"

    return None


async def _count_settled_delivered_orders(db: AsyncSession, dropshipper_id: uuid.UUID) -> int:
    """Count distinct delivered orders with matured/unlocked profit."""
    cnt = await db.scalar(
        select(func.count(func.distinct(DropshipperWalletTransaction.order_id)))
        .join(Order, Order.id == DropshipperWalletTransaction.order_id)
        .where(
            DropshipperWalletTransaction.dropshipper_id == dropshipper_id,
            DropshipperWalletTransaction.entry_type == WalletEntryType.UNLOCK_AVAILABLE.value,
            DropshipperWalletTransaction.order_id.is_not(None),
            Order.status == OrderStatus.DELIVERED.value,
        )
    )
    return int(cnt or 0)


async def _lock_profiles_ordered(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, DropshipperProfile]:
    ordered = sorted(set(user_ids), key=lambda u: str(u))
    stmt = (
        select(DropshipperProfile)
        .where(DropshipperProfile.user_id.in_(ordered))
        .order_by(DropshipperProfile.user_id.asc())
    )
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    rows = (await db.scalars(stmt)).all()
    return {p.user_id: p for p in rows}


async def _credit_wallet_bonus(
    db: AsyncSession,
    *,
    profile: DropshipperProfile,
    amount_bdt: int,
    idempotency_key: str,
    note: str,
) -> DropshipperWalletTransaction | None:
    if amount_bdt <= 0:
        return None
    existing = await db.scalar(
        select(DropshipperWalletTransaction).where(
            DropshipperWalletTransaction.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        return None
    profile.available_balance += amount_bdt
    profile.total_earned += amount_bdt
    tx = DropshipperWalletTransaction(
        dropshipper_id=profile.user_id,
        entry_type=WalletEntryType.REFERRAL_BONUS.value,
        amount=amount_bdt,
        balance_bucket=WalletBucket.AVAILABLE.value,
        running_balance=profile.available_balance,
        idempotency_key=idempotency_key,
        note=note[:400],
    )
    db.add(tx)
    await db.flush()
    return tx


async def maybe_credit_delivery_milestone(
    db: AsyncSession,
    referee_user_id: uuid.UUID,
    *,
    trigger_ref: str = "",
) -> bool:
    """Trigger 1: Auto-credit referrer & referee when settled deliveries reach threshold.

    Runs inside a nested savepoint and catches unexpected errors so T+3 profit unlock
    never fails. Returns True if newly processed (credited or fraud-blocked).
    """
    from app.services import notification_service

    try:
        async with db.begin_nested():
            settings_row = await _get_settings(db)
            cfg = _config_summary(settings_row)
            if not cfg.referral_enabled:
                return False

            referee_profile = await db.scalar(
                select(DropshipperProfile).where(DropshipperProfile.user_id == referee_user_id)
            )
            if referee_profile is None or referee_profile.referred_by_id is None:
                return False

            referrer_id = referee_profile.referred_by_id
            # Idempotency check before heavy work
            already = await db.scalar(
                select(DropshipperReferralReward.id).where(
                    DropshipperReferralReward.referrer_id == referrer_id,
                    DropshipperReferralReward.referee_id == referee_user_id,
                    DropshipperReferralReward.reward_type
                    == ReferralRewardType.DELIVERY_MILESTONE_REFERRER.value,
                )
            )
            if already is not None:
                return False

            settled_count = await _count_settled_delivered_orders(db, referee_user_id)
            if settled_count < cfg.referral_min_delivered_orders:
                return False

            profiles = await _lock_profiles_ordered(db, [referrer_id, referee_user_id])
            referrer_prof = profiles.get(referrer_id)
            referee_prof = profiles.get(referee_user_id)
            if referrer_prof is None or referee_prof is None:
                return False
            if referrer_prof.status in (
                DropshipperStatus.SUSPENDED.value,
                DropshipperStatus.REJECTED.value,
            ):
                return False

            referrer_user = await db.get(User, referrer_id)
            referee_user = await db.get(User, referee_user_id)
            fraud_reason = check_referral_fraud(
                referrer_prof, referrer_user, referee_prof, referee_user
            )

            ref_label = trigger_ref or f"settled_deliveries:{settled_count}"
            if fraud_reason:
                db.add(
                    DropshipperReferralReward(
                        referrer_id=referrer_id,
                        referee_id=referee_user_id,
                        reward_type=ReferralRewardType.DELIVERY_MILESTONE_REFERRER.value,
                        amount_bdt=0,
                        trigger_ref=ref_label[:120],
                        status=ReferralRewardStatus.BLOCKED_FRAUD.value,
                        fraud_reason=fraud_reason,
                    )
                )
                db.add(
                    DropshipperReferralReward(
                        referrer_id=referrer_id,
                        referee_id=referee_user_id,
                        reward_type=ReferralRewardType.DELIVERY_MILESTONE_REFEREE.value,
                        amount_bdt=0,
                        trigger_ref=ref_label[:120],
                        status=ReferralRewardStatus.BLOCKED_FRAUD.value,
                        fraud_reason=fraud_reason,
                    )
                )
                await db.flush()
                return False

            # Credit Referrer
            r_amt = cfg.referral_delivery_bonus_referrer
            r_tx = await _credit_wallet_bonus(
                db,
                profile=referrer_prof,
                amount_bdt=r_amt,
                idempotency_key=f"ref:deliv:referrer:{referrer_id}:{referee_user_id}",
                note=(
                    f"Referral delivery milestone bonus ({settled_count} settled deliveries "
                    f"by {referee_prof.shop_name})"
                ),
            )
            db.add(
                DropshipperReferralReward(
                    referrer_id=referrer_id,
                    referee_id=referee_user_id,
                    reward_type=ReferralRewardType.DELIVERY_MILESTONE_REFERRER.value,
                    amount_bdt=r_amt if r_tx is not None else 0,
                    trigger_ref=ref_label[:120],
                    status=(
                        ReferralRewardStatus.CREDITED.value
                        if r_tx is not None
                        else ReferralRewardStatus.SKIPPED.value
                    ),
                    wallet_tx_id=r_tx.id if r_tx is not None else None,
                )
            )

            # Credit Referee
            f_amt = cfg.referral_delivery_bonus_referee
            f_tx = await _credit_wallet_bonus(
                db,
                profile=referee_prof,
                amount_bdt=f_amt,
                idempotency_key=f"ref:deliv:referee:{referrer_id}:{referee_user_id}",
                note=(
                    f"Referral welcome milestone bonus ({settled_count} settled deliveries "
                    f"completed)"
                ),
            )
            db.add(
                DropshipperReferralReward(
                    referrer_id=referrer_id,
                    referee_id=referee_user_id,
                    reward_type=ReferralRewardType.DELIVERY_MILESTONE_REFEREE.value,
                    amount_bdt=f_amt if f_tx is not None else 0,
                    trigger_ref=ref_label[:120],
                    status=(
                        ReferralRewardStatus.CREDITED.value
                        if f_tx is not None
                        else ReferralRewardStatus.SKIPPED.value
                    ),
                    wallet_tx_id=f_tx.id if f_tx is not None else None,
                )
            )
            await db.flush()

            if r_tx is not None and r_amt > 0:
                await notification_service.create_dropshipper_notification(
                    db,
                    referrer_id,
                    title=f"Referral Bonus Credited: ৳{r_amt}",
                    message=(
                        f"{referee_prof.shop_name} completed {cfg.referral_min_delivered_orders} "
                        f"settled deliveries. ৳{r_amt} has been added to your available wallet!"
                    ),
                    title_bn=f"রেফারেল বোনাস যোগ হয়েছে: ৳{r_amt}",
                    message_bn=(
                        f"{referee_prof.shop_name} সফলভাবে {cfg.referral_min_delivered_orders}টি "
                        f"ডেলিভারি সম্পন্ন করেছে। আপনার ওয়ালেটে ৳{r_amt} যোগ করা হয়েছে!"
                    ),
                    notif_type="dropshipper_referral",
                    url="/dropshipper/referrals",
                    commit=False,
                )
            if f_tx is not None and f_amt > 0:
                await notification_service.create_dropshipper_notification(
                    db,
                    referee_user_id,
                    title=f"Welcome Milestone Bonus Credited: ৳{f_amt}",
                    message=(
                        f"Congrats on {cfg.referral_min_delivered_orders} settled deliveries! "
                        f"৳{f_amt} referral bonus has been added to your available wallet."
                    ),
                    title_bn=f"ওয়েলকাম মাইলস্টোন বোনাস যোগ হয়েছে: ৳{f_amt}",
                    message_bn=(
                        f"{cfg.referral_min_delivered_orders}টি সফল ডেলিভারির জন্য অভিনন্দন! "
                        f"আপনার ওয়ালেটে ৳{f_amt} রেফারেল বোনাস যোগ করা হয়েছে।"
                    ),
                    notif_type="dropshipper_referral",
                    url="/dropshipper/wallet",
                    commit=False,
                )
            return True
    except IntegrityError:
        return False
    except Exception as exc:
        logger.warning(
            "referral_delivery_milestone_failed",
            referee_id=str(referee_user_id),
            error_type=type(exc).__name__,
        )
        return False


async def maybe_credit_first_paid_plan(
    db: AsyncSession,
    *,
    referee_user_id: uuid.UUID,
    paid_amount: int,
    billing_cycle: str,
    trigger_ref: str | None = None,
) -> bool:
    """Trigger 2: Auto-credit referrer on a referred partner's FIRST paid plan upgrade.

    Computes `floor(paid_amount * pct / 100)` using monthly or yearly %.
    Guarded in a savepoint so subscription approval/activation never crashes.
    """
    from app.services import notification_service

    if paid_amount <= 0:
        return False

    try:
        async with db.begin_nested():
            settings_row = await _get_settings(db)
            cfg = _config_summary(settings_row)
            if not cfg.referral_enabled:
                return False

            referee_profile = await db.scalar(
                select(DropshipperProfile).where(DropshipperProfile.user_id == referee_user_id)
            )
            if referee_profile is None or referee_profile.referred_by_id is None:
                return False

            referrer_id = referee_profile.referred_by_id
            already = await db.scalar(
                select(DropshipperReferralReward.id).where(
                    DropshipperReferralReward.referrer_id == referrer_id,
                    DropshipperReferralReward.referee_id == referee_user_id,
                    DropshipperReferralReward.reward_type
                    == ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value,
                )
            )
            if already is not None:
                return False

            profiles = await _lock_profiles_ordered(db, [referrer_id, referee_user_id])
            referrer_prof = profiles.get(referrer_id)
            referee_prof = profiles.get(referee_user_id)
            if referrer_prof is None or referee_prof is None:
                return False
            if referrer_prof.status in (
                DropshipperStatus.SUSPENDED.value,
                DropshipperStatus.REJECTED.value,
            ):
                return False

            referrer_user = await db.get(User, referrer_id)
            referee_user = await db.get(User, referee_user_id)
            fraud_reason = check_referral_fraud(
                referrer_prof, referrer_user, referee_prof, referee_user
            )

            cycle_norm = (billing_cycle or "monthly").strip().lower()
            pct = (
                cfg.referral_plan_bonus_yearly_pct
                if cycle_norm == "yearly"
                else cfg.referral_plan_bonus_monthly_pct
            )
            from decimal import ROUND_HALF_UP, Decimal

            # Explicit HALF_UP rounding to nearest whole BDT (e.g. 499 * 20% = 99.80 -> 100)
            bonus_bdt = int(
                (Decimal(paid_amount) * Decimal(pct) / Decimal(100)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            ref_label = trigger_ref or f"plan:{cycle_norm}:{paid_amount}"

            if fraud_reason:
                db.add(
                    DropshipperReferralReward(
                        referrer_id=referrer_id,
                        referee_id=referee_user_id,
                        reward_type=ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value,
                        amount_bdt=0,
                        trigger_ref=ref_label[:120],
                        status=ReferralRewardStatus.BLOCKED_FRAUD.value,
                        fraud_reason=fraud_reason,
                    )
                )
                await db.flush()
                return False

            if bonus_bdt <= 0:
                db.add(
                    DropshipperReferralReward(
                        referrer_id=referrer_id,
                        referee_id=referee_user_id,
                        reward_type=ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value,
                        amount_bdt=0,
                        trigger_ref=ref_label[:120],
                        status=ReferralRewardStatus.SKIPPED.value,
                    )
                )
                await db.flush()
                return False

            tx = await _credit_wallet_bonus(
                db,
                profile=referrer_prof,
                amount_bdt=bonus_bdt,
                idempotency_key=f"ref:plan:referrer:{referrer_id}:{referee_user_id}",
                note=(
                    f"Referral first paid plan bonus ({pct}% of ৳{paid_amount} {cycle_norm} "
                    f"by {referee_prof.shop_name})"
                ),
            )
            db.add(
                DropshipperReferralReward(
                    referrer_id=referrer_id,
                    referee_id=referee_user_id,
                    reward_type=ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value,
                    amount_bdt=bonus_bdt if tx is not None else 0,
                    trigger_ref=ref_label[:120],
                    status=(
                        ReferralRewardStatus.CREDITED.value
                        if tx is not None
                        else ReferralRewardStatus.SKIPPED.value
                    ),
                    wallet_tx_id=tx.id if tx is not None else None,
                )
            )
            await db.flush()

            if tx is not None:
                await notification_service.create_dropshipper_notification(
                    db,
                    referrer_id,
                    title=f"Plan Referral Bonus Credited: ৳{bonus_bdt}",
                    message=(
                        f"{referee_prof.shop_name} upgraded to a paid {cycle_norm} plan. "
                        f"Your {pct}% referral bonus (৳{bonus_bdt}) is now in your wallet!"
                    ),
                    title_bn=f"প্ল্যান রেফারেল বোনাস যোগ হয়েছে: ৳{bonus_bdt}",
                    message_bn=(
                        f"{referee_prof.shop_name} পেইড প্ল্যানে আপগ্রেড করেছে। "
                        f"আপনার {pct}% রেফারেল বোনাস (৳{bonus_bdt}) ওয়ালেটে যোগ হয়েছে!"
                    ),
                    notif_type="dropshipper_referral",
                    url="/dropshipper/referrals",
                    commit=False,
                )
            return True
    except IntegrityError:
        return False
    except Exception as exc:
        logger.warning(
            "referral_first_paid_plan_failed",
            referee_id=str(referee_user_id),
            error_type=type(exc).__name__,
        )
        return False


async def check_public_referral_code(
    db: AsyncSession, raw_code: str
) -> PublicReferralCodeCheckResponse:
    settings_row = await _get_settings(db)
    cfg = _config_summary(settings_row)
    code = (raw_code or "").strip().upper()
    if not code or not cfg.referral_enabled:
        return PublicReferralCodeCheckResponse(
            valid=False,
            referrer_shop_name=None,
            referee_bonus_bdt=cfg.referral_delivery_bonus_referee,
            min_delivered_orders=cfg.referral_min_delivered_orders,
            referral_enabled=cfg.referral_enabled,
        )
    referrer = await db.scalar(
        select(DropshipperProfile).where(
            func.upper(DropshipperProfile.referral_code) == code,
            DropshipperProfile.status == DropshipperStatus.APPROVED.value,
        )
    )
    return PublicReferralCodeCheckResponse(
        valid=referrer is not None,
        referrer_shop_name=referrer.shop_name if referrer is not None else None,
        referee_bonus_bdt=cfg.referral_delivery_bonus_referee,
        min_delivered_orders=cfg.referral_min_delivered_orders,
        referral_enabled=cfg.referral_enabled,
    )


async def get_partner_referral_summary(
    db: AsyncSession, user: User
) -> PartnerReferralSummaryResponse:
    settings_row = await _get_settings(db)
    cfg = _config_summary(settings_row)

    my_profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    my_code: str | None = None
    if my_profile is not None and my_profile.status == DropshipperStatus.APPROVED.value:
        my_code = await ensure_partner_referral_code(db, my_profile, commit=True)

    referees = (
        await db.scalars(
            select(DropshipperProfile)
            .where(DropshipperProfile.referred_by_id == user.id)
            .order_by(DropshipperProfile.created_at.desc())
        )
    ).all()

    rewards = (
        await db.scalars(
            select(DropshipperReferralReward).where(
                DropshipperReferralReward.referrer_id == user.id
            )
        )
    ).all()
    rewards_by_key: dict[tuple[uuid.UUID, str], DropshipperReferralReward] = {
        (r.referee_id, r.reward_type): r for r in rewards
    }

    items: list[PartnerReferralItemRead] = []
    qualified_count = 0
    pending_count = 0
    total_earned = 0

    for ref_prof in referees:
        settled = await _count_settled_delivered_orders(db, ref_prof.user_id)
        deliv_rew = rewards_by_key.get(
            (ref_prof.user_id, ReferralRewardType.DELIVERY_MILESTONE_REFERRER.value)
        )
        plan_rew = rewards_by_key.get(
            (ref_prof.user_id, ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value)
        )

        deliv_status = deliv_rew.status if deliv_rew is not None else "in_progress"
        deliv_amt = deliv_rew.amount_bdt if deliv_rew is not None else 0
        plan_status = plan_rew.status if plan_rew is not None else "pending"
        plan_amt = plan_rew.amount_bdt if plan_rew is not None else 0

        overall: str
        if deliv_status == ReferralRewardStatus.BLOCKED_FRAUD.value or (
            plan_status == ReferralRewardStatus.BLOCKED_FRAUD.value
        ):
            overall = "flagged"
        elif deliv_status == ReferralRewardStatus.CREDITED.value or (
            plan_status == ReferralRewardStatus.CREDITED.value
        ):
            overall = "credited"
            qualified_count += 1
        else:
            overall = "in_progress"
            pending_count += 1

        if deliv_status == ReferralRewardStatus.CREDITED.value:
            total_earned += deliv_amt
        if plan_status == ReferralRewardStatus.CREDITED.value:
            total_earned += plan_amt

        items.append(
            PartnerReferralItemRead(
                referee_id=ref_prof.user_id,
                referee_shop_name=ref_prof.shop_name,
                referee_status=ref_prof.status,
                joined_at=ref_prof.created_at,
                settled_delivered_orders=settled,
                required_delivered_orders=cfg.referral_min_delivered_orders,
                delivery_bonus_status=deliv_status,
                delivery_bonus_amount=deliv_amt,
                plan_bonus_status=plan_status,
                plan_bonus_amount=plan_amt,
                fraud_reason=(
                    (deliv_rew.fraud_reason if deliv_rew else None)
                    or (plan_rew.fraud_reason if plan_rew else None)
                ),
                overall_status=(
                    "flagged"
                    if overall == "flagged"
                    else "credited"
                    if overall == "credited"
                    else "in_progress"
                ),
            )
        )

    return PartnerReferralSummaryResponse(
        referral_code=my_code,
        config=cfg,
        total_invited=len(referees),
        qualified_partners=qualified_count,
        pending_progress=pending_count,
        total_earned_bdt=total_earned,
        items=items,
    )


async def get_admin_referral_overview(
    db: AsyncSession,
    *,
    status_filter: str | None = None,
    profile_id: uuid.UUID | None = None,
    limit: int = 50,
) -> AdminReferralOverviewResponse:
    settings_row = await _get_settings(db)
    cfg = _config_summary(settings_row)

    scope_user_id: uuid.UUID | None = None
    if profile_id is not None:
        scoped_prof = await db.get(DropshipperProfile, profile_id)
        if scoped_prof is not None:
            scope_user_id = scoped_prof.user_id

    reward_scope_clause = (
        or_(
            DropshipperReferralReward.referrer_id == scope_user_id,
            DropshipperReferralReward.referee_id == scope_user_id,
        )
        if scope_user_id is not None
        else None
    )

    total_credited_stmt = select(
        func.coalesce(func.sum(DropshipperReferralReward.amount_bdt), 0)
    ).where(DropshipperReferralReward.status == ReferralRewardStatus.CREDITED.value)
    credited_count_stmt = select(func.count(DropshipperReferralReward.id)).where(
        DropshipperReferralReward.status == ReferralRewardStatus.CREDITED.value
    )
    blocked_count_stmt = select(func.count(DropshipperReferralReward.id)).where(
        DropshipperReferralReward.status == ReferralRewardStatus.BLOCKED_FRAUD.value
    )
    if reward_scope_clause is not None:
        total_credited_stmt = total_credited_stmt.where(reward_scope_clause)
        credited_count_stmt = credited_count_stmt.where(reward_scope_clause)
        blocked_count_stmt = blocked_count_stmt.where(reward_scope_clause)

    total_credited_bdt = int(await db.scalar(total_credited_stmt) or 0)
    credited_count = int(await db.scalar(credited_count_stmt) or 0)
    blocked_fraud_count = int(await db.scalar(blocked_count_stmt) or 0)

    # 1. Reward / fraud event rows
    capped_limit = max(1, min(limit, 100))
    stmt = select(DropshipperReferralReward).order_by(DropshipperReferralReward.created_at.desc())
    if reward_scope_clause is not None:
        stmt = stmt.where(reward_scope_clause)
    if status_filter in ("credited", "blocked_fraud", "skipped"):
        stmt = stmt.where(DropshipperReferralReward.status == status_filter)
    elif status_filter == "in_progress":
        # In-progress filter focuses on referral relationships without credited/blocked reward rows
        stmt = stmt.where(DropshipperReferralReward.id.is_(None))
    rows = (await db.scalars(stmt.limit(capped_limit))).all()

    # 2. All referral relationships (including in-progress 0/5 deliveries)
    rel_stmt = (
        select(DropshipperProfile)
        .where(DropshipperProfile.referred_by_id.is_not(None))
        .order_by(DropshipperProfile.created_at.desc())
    )
    if scope_user_id is not None:
        rel_stmt = rel_stmt.where(
            or_(
                DropshipperProfile.referred_by_id == scope_user_id,
                DropshipperProfile.user_id == scope_user_id,
            )
        )
    referred_profiles = list((await db.scalars(rel_stmt.limit(capped_limit))).all())

    user_ids = (
        {r.referrer_id for r in rows}
        | {r.referee_id for r in rows}
        | {p.referred_by_id for p in referred_profiles if p.referred_by_id is not None}
        | {p.user_id for p in referred_profiles}
    )
    shop_map: dict[uuid.UUID, str] = {}
    profile_id_map: dict[uuid.UUID, uuid.UUID] = {}
    if user_ids:
        prof_rows = (
            await db.execute(
                select(
                    DropshipperProfile.id,
                    DropshipperProfile.user_id,
                    DropshipperProfile.shop_name,
                ).where(DropshipperProfile.user_id.in_(user_ids))
            )
        ).all()
        for pid, uid, sname in prof_rows:
            shop_map[uid] = sname
            profile_id_map[uid] = pid

    # Load all reward rows for the referred profiles so relationship statuses are exact
    rel_rewards_by_key: dict[tuple[uuid.UUID, uuid.UUID, str], DropshipperReferralReward] = {}
    if referred_profiles:
        referee_uids = [p.user_id for p in referred_profiles]
        rel_rewards = (
            await db.scalars(
                select(DropshipperReferralReward).where(
                    DropshipperReferralReward.referee_id.in_(referee_uids)
                )
            )
        ).all()
        for rw in rel_rewards:
            rel_rewards_by_key[(rw.referrer_id, rw.referee_id, rw.reward_type)] = rw

    relationships_all: list[AdminReferralRelationshipRead] = []
    in_progress_count = 0
    for ref_prof in referred_profiles:
        referrer_uid = ref_prof.referred_by_id
        if referrer_uid is None:
            continue
        settled = await _count_settled_delivered_orders(db, ref_prof.user_id)
        deliv_rew = rel_rewards_by_key.get(
            (referrer_uid, ref_prof.user_id, ReferralRewardType.DELIVERY_MILESTONE_REFERRER.value)
        )
        plan_rew = rel_rewards_by_key.get(
            (referrer_uid, ref_prof.user_id, ReferralRewardType.FIRST_PAID_PLAN_REFERRER.value)
        )

        deliv_status = deliv_rew.status if deliv_rew is not None else "in_progress"
        deliv_amt = deliv_rew.amount_bdt if deliv_rew is not None else 0
        plan_status = plan_rew.status if plan_rew is not None else "pending"
        plan_amt = plan_rew.amount_bdt if plan_rew is not None else 0

        overall: str
        if deliv_status == ReferralRewardStatus.BLOCKED_FRAUD.value or (
            plan_status == ReferralRewardStatus.BLOCKED_FRAUD.value
        ):
            overall = "flagged"
        elif deliv_status == ReferralRewardStatus.CREDITED.value or (
            plan_status == ReferralRewardStatus.CREDITED.value
        ):
            overall = "credited"
        else:
            overall = "in_progress"
            in_progress_count += 1

        relationships_all.append(
            AdminReferralRelationshipRead(
                referrer_id=referrer_uid,
                referrer_profile_id=profile_id_map.get(referrer_uid),
                referrer_shop_name=shop_map.get(referrer_uid, ""),
                referee_id=ref_prof.user_id,
                referee_profile_id=ref_prof.id,
                referee_shop_name=ref_prof.shop_name,
                referee_status=ref_prof.status,
                joined_at=ref_prof.created_at,
                settled_delivered_orders=settled,
                required_delivered_orders=cfg.referral_min_delivered_orders,
                delivery_bonus_status=deliv_status,
                delivery_bonus_amount=deliv_amt,
                plan_bonus_status=plan_status,
                plan_bonus_amount=plan_amt,
                fraud_reason=(
                    (deliv_rew.fraud_reason if deliv_rew else None)
                    or (plan_rew.fraud_reason if plan_rew else None)
                ),
                overall_status=(
                    "flagged"
                    if overall == "flagged"
                    else "credited"
                    if overall == "credited"
                    else "in_progress"
                ),
            )
        )

    if status_filter == "in_progress":
        relationships = [r for r in relationships_all if r.overall_status == "in_progress"]
    elif status_filter == "credited":
        relationships = [r for r in relationships_all if r.overall_status == "credited"]
    elif status_filter == "blocked_fraud":
        relationships = [r for r in relationships_all if r.overall_status == "flagged"]
    else:
        relationships = relationships_all

    items = [
        AdminReferralRewardRead(
            id=r.id,
            referrer_id=r.referrer_id,
            referrer_shop_name=shop_map.get(r.referrer_id, ""),
            referee_id=r.referee_id,
            referee_shop_name=shop_map.get(r.referee_id, ""),
            reward_type=r.reward_type,
            amount_bdt=r.amount_bdt,
            trigger_ref=r.trigger_ref,
            status=r.status,
            fraud_reason=r.fraud_reason,
            wallet_tx_id=r.wallet_tx_id,
            created_at=r.created_at if isinstance(r.created_at, datetime) else datetime.now(),
        )
        for r in rows
    ]

    return AdminReferralOverviewResponse(
        config=cfg,
        total_credited_bdt=total_credited_bdt,
        credited_count=credited_count,
        blocked_fraud_count=blocked_fraud_count,
        in_progress_count=in_progress_count,
        items=items,
        relationships=relationships,
    )
