"""Phase 13 (Template Phase 6): 7-day premium downgrade grace, sweep job, and admin controls."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_engine import (
    StorePage,
    StorePageType,
    StoreTemplate,
    StoreTemplateTier,
    StoreVersion,
)
from app.models.user import User
from app.services import audit_service
from app.services import storefront_engine_service as engine_svc

GRACE_DAYS = 7
PREMIUM_TEMPLATE_KEYS: frozenset[str] = frozenset({"mega_store", "brand_showcase"})
FREE_TEMPLATE_KEYS: frozenset[str] = frozenset({"modern_tech", "minimal_boutique", "flash_deal"})


class PartnerGraceStatusRead(BaseModel):
    in_grace: bool
    grace_ends_at: datetime | None = None
    days_remaining: int = 0
    current_template_key: str
    downgraded_from_template_key: str | None = None
    can_use_premium: bool


class AdminPartnerStorefrontStatusRead(BaseModel):
    dropshipper_id: str
    store_slug: str
    template_key: str
    is_published: bool
    pages_count: int
    custom_pages_count: int
    in_grace: bool
    grace_ends_at: datetime | None = None
    downgraded_from_template_key: str | None = None
    can_use_premium: bool


class AdminGraceOverrideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extend_days: int | None = Field(default=None, ge=1, le=90)
    clear: bool = False
    reason: str = Field(default="", max_length=240)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def _is_template_premium(db: AsyncSession, template_key: str) -> bool:
    if template_key in PREMIUM_TEMPLATE_KEYS:
        return True
    tpl = await db.get(StoreTemplate, template_key)
    return bool(tpl is not None and tpl.tier == StoreTemplateTier.BUSINESS.value)


async def evaluate_store_premium_grace(
    db: AsyncSession,
    store: DropshipperStore,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently evaluate 7-day premium downgrade grace or restore on re-upgrade.

    - Re-upgraded to Business: restores `downgraded_from_template_key` and clears grace.
    - Lost Business while on premium template: starts 7-day grace; tracks 7/3/1-day reminders.
    - After grace expires: switches template_key to `last_free_template_key` (default `modern_tech`)
      while keeping ALL pages, sections, and versions intact (zero data loss).
    """
    ts = _as_utc(now) or datetime.now(UTC)
    ent = await engine_svc.resolve_storefront_entitlements(db, store.dropshipper_id)
    has_premium = bool(ent.allow_multi_page_templates)

    pub_ver = (
        await db.get(StoreVersion, store.published_version_id)
        if store.published_version_id
        else None
    )
    draft_ver = (
        await db.get(StoreVersion, store.draft_version_id) if store.draft_version_id else None
    )
    active_key = (
        pub_ver.template_key
        if pub_ver
        else (draft_ver.template_key if draft_ver else store.template_id)
    )

    from app.services import storefront_domain_service as domain_svc
    from app.services import storefront_revalidation

    if has_premium:
        restored = False
        if store.downgraded_from_template_key:
            restore_key = store.downgraded_from_template_key
            if pub_ver is not None:
                pub_ver.template_key = restore_key
            if draft_ver is not None:
                draft_ver.template_key = restore_key
            store.downgraded_from_template_key = None
            restored = True
        reactivated_domains = await domain_svc.reactivate_store_custom_domains(db, store.id)
        if reactivated_domains > 0:
            restored = True
        store.premium_grace_ends_at = None
        store.premium_grace_reminded_day = None
        if restored:
            storefront_revalidation.mark_plan_changed(db, store_id=store.id, slug=store.slug)
        await db.flush()
        return {
            "action": "restored" if restored else "entitled",
            "template_key": active_key,
            "reactivated_domains": reactivated_domains,
        }

    is_premium_tpl = await _is_template_premium(db, active_key)
    has_active_domains = await domain_svc.store_has_active_custom_domains(db, store.id)
    if not is_premium_tpl and not has_active_domains:
        return {"action": "free_template", "template_key": active_key}

    grace_end = _as_utc(store.premium_grace_ends_at)
    if grace_end is None:
        store.premium_grace_ends_at = ts + timedelta(days=GRACE_DAYS)
        store.premium_grace_reminded_day = 7
        storefront_revalidation.mark_plan_changed(db, store_id=store.id, slug=store.slug)
        await db.flush()
        return {
            "action": "grace_started",
            "grace_ends_at": store.premium_grace_ends_at.isoformat(),
            "reminder_day": 7,
        }

    if ts < grace_end:
        remaining = max(1, int(-(-(grace_end - ts).total_seconds() // 86400)))
        sent_day: int | None = None
        for milestone in (7, 3, 1):
            if remaining <= milestone and (
                store.premium_grace_reminded_day is None
                or store.premium_grace_reminded_day > milestone
            ):
                store.premium_grace_reminded_day = milestone
                sent_day = milestone
                break
        await db.flush()
        return {
            "action": "in_grace",
            "days_remaining": remaining,
            "reminder_day": sent_day,
        }

    # Grace expired -> safely switch to last_free_template_key & suspend custom domains
    fallback_key = (
        store.last_free_template_key
        if store.last_free_template_key in FREE_TEMPLATE_KEYS
        else "modern_tech"
    )
    if is_premium_tpl:
        store.downgraded_from_template_key = active_key
        store.template_id = fallback_key
        if pub_ver is not None:
            pub_ver.template_key = fallback_key
        if draft_ver is not None:
            draft_ver.template_key = fallback_key
    suspended_domains = await domain_svc.suspend_store_custom_domains(db, store.id, now=ts)
    store.premium_grace_ends_at = None
    store.premium_grace_reminded_day = None
    storefront_revalidation.mark_plan_changed(db, store_id=store.id, slug=store.slug)
    await db.flush()
    return {
        "action": "downgraded_to_free",
        "from_template": active_key,
        "to_template": fallback_key if is_premium_tpl else active_key,
        "suspended_domains": suspended_domains,
    }


async def run_premium_grace_sweep(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    batch_size: int = 500,
) -> dict[str, int]:
    """Idempotent scheduler job sweeping candidate partner stores for premium grace transitions.

    Candidate stores: premium template applied (on store or published/draft version),
    active grace timestamp, downgraded template pointer, or any custom domain row.
    Uses keyset pagination (DropshipperStore.id > last_id) with a commit per batch (A-12).
    """
    from sqlalchemy import exists, or_

    from app.models.storefront_domain import StorefrontCustomDomain

    step = max(1, int(batch_size))
    has_domain = exists(
        select(StorefrontCustomDomain.id).where(
            StorefrontCustomDomain.store_id == DropshipperStore.id
        )
    )
    has_premium_version = exists(
        select(StoreVersion.id).where(
            StoreVersion.store_id == DropshipperStore.id,
            StoreVersion.template_key.notin_(FREE_TEMPLATE_KEYS),
        )
    )
    candidate_cond = or_(
        DropshipperStore.template_id.notin_(FREE_TEMPLATE_KEYS),
        DropshipperStore.premium_grace_ends_at.is_not(None),
        DropshipperStore.downgraded_from_template_key.is_not(None),
        has_domain,
        has_premium_version,
    )
    counts = {
        "scanned": 0,
        "batches": 0,
        "grace_started": 0,
        "in_grace": 0,
        "downgraded_to_free": 0,
        "restored": 0,
    }
    last_id: uuid.UUID | None = None
    while True:
        stmt = (
            select(DropshipperStore)
            .where(candidate_cond)
            .order_by(DropshipperStore.id.asc())
            .limit(step)
        )
        if last_id is not None:
            stmt = stmt.where(DropshipperStore.id > last_id)
        batch = list((await db.scalars(stmt)).all())
        if not batch:
            break
        counts["batches"] += 1
        changed_store_ids: list[uuid.UUID] = []
        for store in batch:
            last_id = store.id
            counts["scanned"] += 1
            res = await evaluate_store_premium_grace(db, store, now=now)
            action = str(res.get("action") or "")
            if action in counts:
                counts[action] += 1
            if action in ("grace_started", "downgraded_to_free", "restored"):
                changed_store_ids.append(store.id)
        if changed_store_ids:
            from app.services import storefront_revalidation

            for sid in changed_store_ids:
                storefront_revalidation.mark_plan_changed(db, store_id=sid)
        await db.commit()
        if len(batch) < step:
            break
    return counts


async def get_partner_grace_status(
    db: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> PartnerGraceStatusRead:
    store = await engine_svc._get_partner_store(db, user)
    await evaluate_store_premium_grace(db, store, now=now)
    await db.commit()
    await db.refresh(store)

    ent = await engine_svc.resolve_storefront_entitlements(db, user.id)
    ts = _as_utc(now) or datetime.now(UTC)
    grace_end = _as_utc(store.premium_grace_ends_at)
    in_grace = bool(grace_end is not None and ts < grace_end)
    days_rem = (
        max(0, int((grace_end - ts).total_seconds() // 86400) + 1) if in_grace and grace_end else 0
    )

    pub_ver = (
        await db.get(StoreVersion, store.published_version_id)
        if store.published_version_id
        else None
    )
    current_key = pub_ver.template_key if pub_ver else store.template_id
    return PartnerGraceStatusRead(
        in_grace=in_grace,
        grace_ends_at=grace_end,
        days_remaining=days_rem,
        current_template_key=current_key,
        downgraded_from_template_key=store.downgraded_from_template_key,
        can_use_premium=bool(ent.allow_multi_page_templates),
    )


async def get_admin_partner_storefront_status(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
) -> AdminPartnerStorefrontStatusRead:
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == dropshipper_id)
    )
    if store is None:
        raise NotFoundError("Partner storefront not found.")

    ent = await engine_svc.resolve_storefront_entitlements(db, dropshipper_id)
    ver_id = store.published_version_id or store.draft_version_id
    pages = (
        (await db.scalars(select(StorePage).where(StorePage.version_id == ver_id))).all()
        if ver_id
        else []
    )
    custom_count = sum(1 for p in pages if p.page_type == StorePageType.CUSTOM.value)
    ver = await db.get(StoreVersion, ver_id) if ver_id else None
    grace_end = _as_utc(store.premium_grace_ends_at)
    in_grace = bool(grace_end is not None and datetime.now(UTC) < grace_end)

    return AdminPartnerStorefrontStatusRead(
        dropshipper_id=str(dropshipper_id),
        store_slug=store.slug,
        template_key=ver.template_key if ver else store.template_id,
        is_published=store.is_published,
        pages_count=len(pages),
        custom_pages_count=custom_count,
        in_grace=in_grace,
        grace_ends_at=grace_end,
        downgraded_from_template_key=store.downgraded_from_template_key,
        can_use_premium=bool(ent.allow_multi_page_templates),
    )


async def admin_override_storefront_grace(
    db: AsyncSession,
    admin_user: User,
    dropshipper_id: uuid.UUID,
    payload: AdminGraceOverrideRequest,
) -> AdminPartnerStorefrontStatusRead:
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == dropshipper_id)
    )
    if store is None:
        raise NotFoundError("Partner storefront not found.")

    before = store.premium_grace_ends_at.isoformat() if store.premium_grace_ends_at else None
    if payload.clear:
        store.premium_grace_ends_at = None
        store.premium_grace_reminded_day = None
    elif payload.extend_days is not None:
        base = _as_utc(store.premium_grace_ends_at) or datetime.now(UTC)
        if base < datetime.now(UTC):
            base = datetime.now(UTC)
        store.premium_grace_ends_at = base + timedelta(days=payload.extend_days)

    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="dropshipper.storefront_grace.override",
        target_type="dropshipper_store",
        target_id=str(store.id),
        metadata={
            "before_grace_ends_at": before,
            "after_grace_ends_at": (
                store.premium_grace_ends_at.isoformat() if store.premium_grace_ends_at else None
            ),
            "clear": payload.clear,
            "extend_days": payload.extend_days,
            "reason": payload.reason.strip(),
        },
    )
    await db.commit()
    return await get_admin_partner_storefront_status(db, dropshipper_id)
