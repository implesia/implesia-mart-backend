"""Phase 14: Business custom domain management, DNS verification, sync job & host lookup."""

from __future__ import annotations

import ipaddress
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_domain import (
    CustomDomainStatus,
    StorefrontCustomDomain,
)
from app.models.user import User
from app.services import audit_service, dropship_subscription_service
from app.services import storefront_engine_service as engine_svc
from app.services.cf_saas_provider import (
    CustomHostnameProvider,
    get_custom_hostname_provider,
)

_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MULTI_PART_TLDS: frozenset[str] = frozenset(
    {
        "com.bd",
        "net.bd",
        "org.bd",
        "edu.bd",
        "gov.bd",
        "ac.bd",
        "co.uk",
        "org.uk",
        "com.au",
        "co.in",
    }
)
_BLOCKED_SUFFIXES: tuple[str, ...] = (".local", ".internal", ".localhost", ".invalid", ".test")
_MAX_DOMAINS_PER_STORE = 5


class CustomDomainCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(min_length=3, max_length=253)


class AdminCustomDomainCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(min_length=3, max_length=253)
    override_plan: bool = False


class DnsRecordRead(BaseModel):
    type: str
    name: str
    value: str
    purpose: str = "routing"


class CustomDomainRead(BaseModel):
    id: uuid.UUID
    hostname: str
    status: str
    ssl_status: str
    is_primary: bool
    is_apex: bool
    apex_warning: str | None = None
    validation_records: list[DnsRecordRead] = Field(default_factory=list)
    last_checked_at: datetime | None = None
    verified_at: datetime | None = None
    suspended_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime


class PublicHostResolveResponse(BaseModel):
    host: str
    slug: str
    status: Literal["active", "suspended"]
    fallback_path: str


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def normalize_and_validate_hostname(raw: str) -> tuple[str, bool]:
    """Validate and normalize a custom hostname.

    Returns ``(normalized_hostname, is_apex)``.
    Raises ``UnprocessableError`` for IPs, invalid syntax, schemes/paths, or reserved domains.
    """
    value = raw.strip().lower().rstrip(".")
    if not value:
        raise UnprocessableError(
            "Hostname is required.",
            code="invalid_hostname",
            message_bn="ডোমেইন নাম খালি রাখা যাবে না।",
        )

    if "://" in value or "/" in value or ":" in value or " " in value or "@" in value:
        raise UnprocessableError(
            "Enter only the domain name, e.g. shop.yourbrand.com (without https:// or path).",
            code="invalid_hostname",
            message_bn="শুধু ডোমেইন নাম দিন, যেমন shop.yourbrand.com (https:// বা path ছাড়া)।",
        )

    if len(value) > 253:
        raise UnprocessableError(
            "Hostname exceeds 253 characters.",
            code="invalid_hostname",
            message_bn="ডোমেইন নাম ২৫৩ অক্ষরের বেশি হতে পারবে না।",
        )

    # Reject IPv4 / IPv6 addresses
    try:
        ipaddress.ip_address(value.strip("[]"))
        raise UnprocessableError(
            "IP addresses are not allowed. Enter a valid domain name.",
            code="invalid_hostname",
            message_bn="IP অ্যাড্রেস ব্যবহার করা যাবে না। একটি বৈধ ডোমেইন নাম দিন।",
        )
    except ValueError:
        pass

    labels = value.split(".")
    if len(labels) < 2:
        raise UnprocessableError(
            "Enter a valid domain name, e.g. shop.yourbrand.com.",
            code="invalid_hostname",
            message_bn="সঠিক ডোমেইন নাম দিন, যেমন shop.yourbrand.com।",
        )

    if any(not _HOSTNAME_LABEL_RE.fullmatch(label) for label in labels):
        raise UnprocessableError(
            "Domain name may only contain lowercase letters, numbers, and hyphens (-).",
            code="invalid_hostname",
            message_bn="ডোমেইন নামে শুধু ছোট হাতের অক্ষর, সংখ্যা এবং হাইফেন (-) ব্যবহার করা যাবে।",
        )

    tld = labels[-1]
    if tld.isdigit() or len(tld) < 2:
        raise UnprocessableError(
            "Enter a valid top-level domain (e.g. .com, .com.bd).",
            code="invalid_hostname",
            message_bn="বৈধ টপ-লেভেল ডোমেইন (যেমন .com, .com.bd) দিন।",
        )

    for suffix in _BLOCKED_SUFFIXES:
        if value.endswith(suffix):
            raise UnprocessableError(
                "This domain cannot be used as a custom domain.",
                code="invalid_hostname",
                message_bn="এই ডোমেইনটি কাস্টম ডোমেইন হিসেবে ব্যবহার করা যাবে না।",
            )

    reserved = {
        d.strip().lower().rstrip(".") for d in settings.cf_saas_reserved_domains if d.strip()
    }
    for own in reserved:
        if value == own or value.endswith(f".{own}"):
            raise UnprocessableError(
                "Implesia Mart's own domain cannot be added as a custom domain.",
                code="invalid_hostname",
                message_bn="Implesia Mart-এর নিজস্ব ডোমেইন কাস্টম ডোমেইন হিসেবে যোগ করা যাবে না।",
            )

    last_two = ".".join(labels[-2:])
    is_apex = len(labels) == 3 if last_two in _MULTI_PART_TLDS else len(labels) == 2

    return value, is_apex


def _apex_warning_text(hostname: str, is_apex: bool) -> str | None:
    if not is_apex:
        return None
    return (
        f"'{hostname}' একটি রুট (apex) ডোমেইন। অনেক রেজিস্ট্রার রুট ডোমেইনে CNAME সমর্থন করে না — "
        f"'www.{hostname}' বা 'shop.{hostname}' ব্যবহার করা সবচেয়ে নিরাপদ।"
    )


def _to_read(row: StorefrontCustomDomain) -> CustomDomainRead:
    raw_recs = row.validation_records if isinstance(row.validation_records, list) else []
    records = [
        DnsRecordRead(
            type=str(r.get("type") or "CNAME"),
            name=str(r.get("name") or row.hostname),
            value=str(r.get("value") or ""),
            purpose=str(r.get("purpose") or "routing"),
        )
        for r in raw_recs
        if isinstance(r, dict)
    ]
    return CustomDomainRead(
        id=row.id,
        hostname=row.hostname,
        status=row.status,
        ssl_status=row.ssl_status,
        is_primary=row.is_primary,
        is_apex=row.is_apex,
        apex_warning=_apex_warning_text(row.hostname, row.is_apex),
        validation_records=records,
        last_checked_at=row.last_checked_at,
        verified_at=row.verified_at,
        suspended_at=row.suspended_at,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _require_business_custom_domain(db: AsyncSession, user: User) -> DropshipperStore:
    from app.core.exceptions import PlanLimitError

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if not eff.plan.allow_custom_domain:
        raise PlanLimitError(
            "Custom domain requires the Business plan. Please upgrade to Business.",
            message_bn="কাস্টম ডোমেইন শুধু Business প্ল্যানে চালু আছে। অনুগ্রহ করে Business প্ল্যানে আপগ্রেড করুন।",
            required_plan="business",
            current_plan=eff.plan.slug,
            limit=None,
        )
    return await engine_svc._get_partner_store(db, user)


async def _get_owned_domain(
    db: AsyncSession, store_id: uuid.UUID, domain_id: uuid.UUID
) -> StorefrontCustomDomain:
    row = await db.scalar(
        select(StorefrontCustomDomain).where(
            StorefrontCustomDomain.id == domain_id,
            StorefrontCustomDomain.store_id == store_id,
            StorefrontCustomDomain.status != CustomDomainStatus.REMOVED.value,
        )
    )
    if row is None:
        raise NotFoundError(
            "Domain not found.",
            code="domain_not_found",
            message_bn="ডোমেইনটি পাওয়া যায়নি।",
        )
    return row


async def _ensure_single_primary_when_active(
    db: AsyncSession, store_id: uuid.UUID, domain: StorefrontCustomDomain
) -> None:
    if domain.status != CustomDomainStatus.ACTIVE.value:
        return
    existing_primary = await db.scalar(
        select(StorefrontCustomDomain).where(
            StorefrontCustomDomain.store_id == store_id,
            StorefrontCustomDomain.is_primary.is_(True),
            StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            StorefrontCustomDomain.id != domain.id,
        )
    )
    if existing_primary is None:
        domain.is_primary = True


async def list_partner_domains(db: AsyncSession, user: User) -> list[CustomDomainRead]:
    store = await _require_business_custom_domain(db, user)
    rows = (
        await db.scalars(
            select(StorefrontCustomDomain)
            .where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.status != CustomDomainStatus.REMOVED.value,
            )
            .order_by(
                StorefrontCustomDomain.is_primary.desc(),
                StorefrontCustomDomain.created_at.desc(),
            )
        )
    ).all()
    return [_to_read(r) for r in rows]


async def add_partner_domain(
    db: AsyncSession,
    user: User,
    payload: CustomDomainCreateRequest,
    *,
    provider: CustomHostnameProvider | None = None,
) -> CustomDomainRead:
    store = await _require_business_custom_domain(db, user)
    hostname, is_apex = normalize_and_validate_hostname(payload.hostname)

    active_count = len(
        (
            await db.scalars(
                select(StorefrontCustomDomain.id).where(
                    StorefrontCustomDomain.store_id == store.id,
                    StorefrontCustomDomain.status != CustomDomainStatus.REMOVED.value,
                )
            )
        ).all()
    )
    if active_count >= _MAX_DOMAINS_PER_STORE:
        raise UnprocessableError(
            f"You can connect up to {_MAX_DOMAINS_PER_STORE} custom domains per store.",
            code="max_domains_reached",
            message_bn=f"সর্বোচ্চ {_MAX_DOMAINS_PER_STORE}টি কাস্টম ডোমেইন যুক্ত করা যাবে।",
        )

    existing = await db.scalar(
        select(StorefrontCustomDomain).where(StorefrontCustomDomain.hostname == hostname)
    )
    if existing is not None and existing.status != CustomDomainStatus.REMOVED.value:
        raise ConflictError(
            "This domain is already connected to a store.",
            code="domain_already_in_use",
            message_bn="এই ডোমেইনটি ইতিমধ্যেই অন্য একটি স্টোরে বা আপনার স্টোরে যুক্ত আছে।",
        )

    prov = provider or get_custom_hostname_provider()
    res = await prov.create_custom_hostname(hostname)
    now = datetime.now(UTC)

    if existing is not None:
        # Re-attaching a previously removed hostname
        existing.store_id = store.id
        existing.status = res.status.value
        existing.ssl_status = res.ssl_status.value
        existing.provider_hostname_id = res.provider_hostname_id
        existing.validation_records = [r.to_dict() for r in res.validation_records]
        existing.is_primary = False
        existing.is_apex = is_apex
        existing.last_checked_at = now
        existing.verified_at = now if res.status == CustomDomainStatus.ACTIVE else None
        existing.suspended_at = None
        existing.removed_at = None
        existing.last_error = res.last_error
        row = existing
    else:
        row = StorefrontCustomDomain(
            store_id=store.id,
            hostname=hostname,
            status=res.status.value,
            ssl_status=res.ssl_status.value,
            provider_hostname_id=res.provider_hostname_id,
            validation_records=[r.to_dict() for r in res.validation_records],
            is_primary=False,
            is_apex=is_apex,
            last_checked_at=now,
            verified_at=now if res.status == CustomDomainStatus.ACTIVE else None,
            last_error=res.last_error,
        )
        db.add(row)

    await db.flush()
    await _ensure_single_primary_when_active(db, store.id, row)
    await audit_service.record(
        db,
        actor_id=user.id,
        action="storefront_custom_domain_add",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"store_id": str(store.id), "hostname": hostname, "is_apex": is_apex},
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def check_partner_domain_now(
    db: AsyncSession,
    user: User,
    domain_id: uuid.UUID,
    *,
    provider: CustomHostnameProvider | None = None,
) -> CustomDomainRead:
    store = await _require_business_custom_domain(db, user)
    row = await _get_owned_domain(db, store.id, domain_id)
    if row.status == CustomDomainStatus.SUSPENDED.value:
        raise UnprocessableError(
            "This domain is suspended and will reactivate once your Business plan is active.",
            code="domain_suspended",
            message_bn="ডোমেইনটি স্থগিত আছে। প্ল্যান সক্রিয় হলে এটি পুনরায় চালু হবে।",
        )

    prov = provider or get_custom_hostname_provider()
    res = await prov.get_custom_hostname(row.provider_hostname_id or "", row.hostname)
    now = datetime.now(UTC)

    row.provider_hostname_id = res.provider_hostname_id or row.provider_hostname_id
    row.status = res.status.value
    row.ssl_status = res.ssl_status.value
    if res.validation_records:
        row.validation_records = [r.to_dict() for r in res.validation_records]
    row.last_checked_at = now
    row.last_error = res.last_error
    if res.status == CustomDomainStatus.ACTIVE and row.verified_at is None:
        row.verified_at = now

    await _ensure_single_primary_when_active(db, store.id, row)
    await audit_service.record(
        db,
        actor_id=user.id,
        action="storefront_custom_domain_check",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"hostname": row.hostname, "status": row.status, "ssl_status": row.ssl_status},
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def set_partner_primary_domain(
    db: AsyncSession,
    user: User,
    domain_id: uuid.UUID,
) -> CustomDomainRead:
    store = await _require_business_custom_domain(db, user)
    row = await _get_owned_domain(db, store.id, domain_id)
    if row.status != CustomDomainStatus.ACTIVE.value:
        raise UnprocessableError(
            "Only a Live (active) domain can be set as primary.",
            code="domain_not_live",
            message_bn="শুধু সক্রিয় (Live) ডোমেইনকে প্রাইমারি হিসেবে সেট করা যাবে।",
        )

    others = (
        await db.scalars(
            select(StorefrontCustomDomain).where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.id != row.id,
                StorefrontCustomDomain.is_primary.is_(True),
            )
        )
    ).all()
    for other in others:
        other.is_primary = False

    row.is_primary = True
    await audit_service.record(
        db,
        actor_id=user.id,
        action="storefront_custom_domain_set_primary",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"store_id": str(store.id), "hostname": row.hostname},
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def remove_partner_domain(
    db: AsyncSession,
    user: User,
    domain_id: uuid.UUID,
    *,
    provider: CustomHostnameProvider | None = None,
) -> dict[str, bool]:
    store = await _require_business_custom_domain(db, user)
    row = await _get_owned_domain(db, store.id, domain_id)

    prov = provider or get_custom_hostname_provider()
    if row.provider_hostname_id:
        await prov.delete_custom_hostname(row.provider_hostname_id)

    now = datetime.now(UTC)
    was_primary = row.is_primary
    row.status = CustomDomainStatus.REMOVED.value
    row.is_primary = False
    row.removed_at = now
    row.last_error = None

    if was_primary:
        replacement = await db.scalar(
            select(StorefrontCustomDomain)
            .where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.id != row.id,
                StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            )
            .order_by(StorefrontCustomDomain.verified_at.asc())
        )
        if replacement is not None:
            replacement.is_primary = True

    await audit_service.record(
        db,
        actor_id=user.id,
        action="storefront_custom_domain_remove",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"store_id": str(store.id), "hostname": row.hostname},
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    return {"removed": True}


async def suspend_store_custom_domains(
    db: AsyncSession,
    store_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> int:
    """Suspend active custom domains after Phase 13 downgrade grace expires (records kept)."""
    ts = _as_utc(now) or datetime.now(UTC)
    rows = (
        await db.scalars(
            select(StorefrontCustomDomain).where(
                StorefrontCustomDomain.store_id == store_id,
                StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            )
        )
    ).all()
    for row in rows:
        row.status = CustomDomainStatus.SUSPENDED.value
        row.suspended_at = ts
        row.last_error = "Suspended after Business plan downgrade grace period ended."
    await db.flush()
    return len(rows)


async def reactivate_store_custom_domains(
    db: AsyncSession,
    store_id: uuid.UUID,
) -> int:
    """Reactivate suspended custom domains when partner re-upgrades to Business."""
    rows = (
        await db.scalars(
            select(StorefrontCustomDomain).where(
                StorefrontCustomDomain.store_id == store_id,
                StorefrontCustomDomain.status == CustomDomainStatus.SUSPENDED.value,
            )
        )
    ).all()
    for row in rows:
        row.status = CustomDomainStatus.ACTIVE.value
        row.suspended_at = None
        row.last_error = None
    await db.flush()
    return len(rows)


async def store_has_active_custom_domains(db: AsyncSession, store_id: uuid.UUID) -> bool:
    found = await db.scalar(
        select(StorefrontCustomDomain.id).where(
            StorefrontCustomDomain.store_id == store_id,
            StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
        )
    )
    return found is not None


async def get_primary_active_domain_for_store(db: AsyncSession, store_id: uuid.UUID) -> str | None:
    hostname = await db.scalar(
        select(StorefrontCustomDomain.hostname)
        .where(
            StorefrontCustomDomain.store_id == store_id,
            StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            StorefrontCustomDomain.is_primary.is_(True),
        )
        .limit(1)
    )
    return hostname


async def run_custom_domain_sync(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    provider: CustomHostnameProvider | None = None,
) -> dict[str, int]:
    """Idempotent background job: poll pending/verifying hostnames & prune abandoned ones."""
    ts = _as_utc(now) or datetime.now(UTC)
    retention_cutoff = ts - timedelta(days=settings.cf_saas_pending_retention_days)
    prov = provider or get_custom_hostname_provider()

    pending_rows = (
        await db.scalars(
            select(StorefrontCustomDomain).where(
                StorefrontCustomDomain.status.in_(
                    [
                        CustomDomainStatus.PENDING_DNS.value,
                        CustomDomainStatus.VERIFYING.value,
                    ]
                )
            )
        )
    ).all()

    counts = {
        "scanned": 0,
        "activated": 0,
        "still_pending": 0,
        "failed": 0,
        "cleaned_up": 0,
    }

    for row in pending_rows:
        counts["scanned"] += 1
        created = _as_utc(row.created_at) or ts
        if created < retention_cutoff:
            if row.provider_hostname_id:
                await prov.delete_custom_hostname(row.provider_hostname_id)
            row.status = CustomDomainStatus.REMOVED.value
            row.is_primary = False
            row.removed_at = ts
            row.last_error = (
                f"Removed automatically after {settings.cf_saas_pending_retention_days} days "
                "without DNS verification."
            )
            counts["cleaned_up"] += 1
            continue

        try:
            res = await prov.get_custom_hostname(row.provider_hostname_id or "", row.hostname)
        except Exception:
            row.last_checked_at = ts
            row.last_error = "Temporary DNS verification check error; will retry."
            counts["still_pending"] += 1
            continue

        row.provider_hostname_id = res.provider_hostname_id or row.provider_hostname_id
        row.status = res.status.value
        row.ssl_status = res.ssl_status.value
        if res.validation_records:
            row.validation_records = [r.to_dict() for r in res.validation_records]
        row.last_checked_at = ts
        row.last_error = res.last_error

        if res.status == CustomDomainStatus.ACTIVE:
            if row.verified_at is None:
                row.verified_at = ts
            await _ensure_single_primary_when_active(db, row.store_id, row)
            counts["activated"] += 1
        elif res.status == CustomDomainStatus.FAILED:
            counts["failed"] += 1
        else:
            counts["still_pending"] += 1

    await db.commit()
    return counts


async def public_resolve_host(db: AsyncSession, raw_host: str) -> PublicHostResolveResponse:
    """Public host -> store slug resolver for Cloudflare Worker / proxy.ts.

    Returns only non-sensitive routing fields (no internal IDs, tokens, or PII).
    """
    host = raw_host.strip().lower().split(":", 1)[0].rstrip(".")
    if not host or len(host) > 253:
        raise NotFoundError("Host not found")

    row = await db.scalar(
        select(StorefrontCustomDomain).where(
            StorefrontCustomDomain.hostname == host,
            StorefrontCustomDomain.status.in_(
                [CustomDomainStatus.ACTIVE.value, CustomDomainStatus.SUSPENDED.value]
            ),
        )
    )
    if row is None:
        raise NotFoundError("Host not found")

    store = await db.get(DropshipperStore, row.store_id)
    if store is None:
        raise NotFoundError("Host not found")

    if row.status == CustomDomainStatus.ACTIVE.value:
        if not store.is_published:
            raise NotFoundError("Host not found")
        return PublicHostResolveResponse(
            host=row.hostname,
            slug=store.slug,
            status="active",
            fallback_path=f"/s/{store.slug}",
        )

    return PublicHostResolveResponse(
        host=row.hostname,
        slug=store.slug,
        status="suspended",
        fallback_path=f"/s/{store.slug}",
    )


async def _get_store_for_admin_partner_ref(
    db: AsyncSession, partner_ref_id: uuid.UUID
) -> DropshipperStore:
    store = await db.scalar(
        select(DropshipperStore).where(
            or_(
                DropshipperStore.dropshipper_id == partner_ref_id,
                DropshipperStore.profile_id == partner_ref_id,
            )
        )
    )
    if store is None:
        raise NotFoundError("Partner storefront not found.")
    return store


async def admin_list_partner_domains(
    db: AsyncSession, partner_ref_id: uuid.UUID
) -> list[CustomDomainRead]:
    store = await _get_store_for_admin_partner_ref(db, partner_ref_id)
    rows = (
        await db.scalars(
            select(StorefrontCustomDomain)
            .where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.status != CustomDomainStatus.REMOVED.value,
            )
            .order_by(
                StorefrontCustomDomain.is_primary.desc(),
                StorefrontCustomDomain.created_at.desc(),
            )
        )
    ).all()
    return [_to_read(r) for r in rows]


async def admin_add_partner_domain(
    db: AsyncSession,
    admin_user: User,
    partner_ref_id: uuid.UUID,
    payload: AdminCustomDomainCreateRequest,
    *,
    provider: CustomHostnameProvider | None = None,
) -> CustomDomainRead:
    store = await _get_store_for_admin_partner_ref(db, partner_ref_id)
    if not payload.override_plan:
        eff = await dropship_subscription_service.resolve_effective_plan(db, store.dropshipper_id)
        if not eff.plan.allow_custom_domain:
            raise PermissionDeniedError(
                "Partner is not on a Business plan. Enable override_plan to add manually."
            )

    hostname, is_apex = normalize_and_validate_hostname(payload.hostname)
    active_count = len(
        (
            await db.scalars(
                select(StorefrontCustomDomain.id).where(
                    StorefrontCustomDomain.store_id == store.id,
                    StorefrontCustomDomain.status != CustomDomainStatus.REMOVED.value,
                )
            )
        ).all()
    )
    if active_count >= _MAX_DOMAINS_PER_STORE:
        raise UnprocessableError(f"সর্বোচ্চ {_MAX_DOMAINS_PER_STORE}টি কাস্টম ডোমেইন যুক্ত করা যাবে।")

    existing = await db.scalar(
        select(StorefrontCustomDomain).where(StorefrontCustomDomain.hostname == hostname)
    )
    if existing is not None and existing.status != CustomDomainStatus.REMOVED.value:
        raise ConflictError("এই ডোমেইনটি ইতিমধ্যেই অন্য একটি স্টোরে বা এই স্টোরে যুক্ত আছে।")

    prov = provider or get_custom_hostname_provider()
    res = await prov.create_custom_hostname(hostname)
    now = datetime.now(UTC)

    if existing is not None:
        existing.store_id = store.id
        existing.status = res.status.value
        existing.ssl_status = res.ssl_status.value
        existing.provider_hostname_id = res.provider_hostname_id
        existing.validation_records = [r.to_dict() for r in res.validation_records]
        existing.is_primary = False
        existing.is_apex = is_apex
        existing.last_checked_at = now
        existing.verified_at = now if res.status == CustomDomainStatus.ACTIVE else None
        existing.suspended_at = None
        existing.removed_at = None
        existing.last_error = res.last_error
        row = existing
    else:
        row = StorefrontCustomDomain(
            store_id=store.id,
            hostname=hostname,
            status=res.status.value,
            ssl_status=res.ssl_status.value,
            provider_hostname_id=res.provider_hostname_id,
            validation_records=[r.to_dict() for r in res.validation_records],
            is_primary=False,
            is_apex=is_apex,
            last_checked_at=now,
            verified_at=now if res.status == CustomDomainStatus.ACTIVE else None,
            last_error=res.last_error,
        )
        db.add(row)

    await db.flush()
    await _ensure_single_primary_when_active(db, store.id, row)
    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="admin_storefront_custom_domain_add",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={
            "store_id": str(store.id),
            "dropshipper_id": str(store.dropshipper_id),
            "hostname": hostname,
            "override_plan": payload.override_plan,
        },
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def admin_check_partner_domain(
    db: AsyncSession,
    admin_user: User,
    partner_ref_id: uuid.UUID,
    domain_id: uuid.UUID,
    *,
    provider: CustomHostnameProvider | None = None,
) -> CustomDomainRead:
    store = await _get_store_for_admin_partner_ref(db, partner_ref_id)
    row = await _get_owned_domain(db, store.id, domain_id)
    prov = provider or get_custom_hostname_provider()
    res = await prov.get_custom_hostname(row.provider_hostname_id or "", row.hostname)
    now = datetime.now(UTC)

    row.provider_hostname_id = res.provider_hostname_id or row.provider_hostname_id
    row.status = res.status.value
    row.ssl_status = res.ssl_status.value
    if res.validation_records:
        row.validation_records = [r.to_dict() for r in res.validation_records]
    row.last_checked_at = now
    row.last_error = res.last_error
    if res.status == CustomDomainStatus.ACTIVE and row.verified_at is None:
        row.verified_at = now

    await _ensure_single_primary_when_active(db, store.id, row)
    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="admin_storefront_custom_domain_check",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"hostname": row.hostname, "status": row.status, "ssl_status": row.ssl_status},
    )
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def admin_set_partner_primary_domain(
    db: AsyncSession,
    admin_user: User,
    partner_ref_id: uuid.UUID,
    domain_id: uuid.UUID,
) -> CustomDomainRead:
    store = await _get_store_for_admin_partner_ref(db, partner_ref_id)
    row = await _get_owned_domain(db, store.id, domain_id)
    if row.status != CustomDomainStatus.ACTIVE.value:
        raise UnprocessableError("শুধু সক্রিয় (Live) ডোমেইনকে প্রাইমারি হিসেবে সেট করা যাবে।")

    others = (
        await db.scalars(
            select(StorefrontCustomDomain).where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.id != row.id,
                StorefrontCustomDomain.is_primary.is_(True),
            )
        )
    ).all()
    for other in others:
        other.is_primary = False

    row.is_primary = True
    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="admin_storefront_custom_domain_set_primary",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"store_id": str(store.id), "hostname": row.hostname},
    )
    await db.commit()
    await db.refresh(row)
    return _to_read(row)


async def admin_remove_partner_domain(
    db: AsyncSession,
    admin_user: User,
    partner_ref_id: uuid.UUID,
    domain_id: uuid.UUID,
    *,
    provider: CustomHostnameProvider | None = None,
) -> dict[str, bool]:
    store = await _get_store_for_admin_partner_ref(db, partner_ref_id)
    row = await _get_owned_domain(db, store.id, domain_id)

    prov = provider or get_custom_hostname_provider()
    if row.provider_hostname_id:
        await prov.delete_custom_hostname(row.provider_hostname_id)

    now = datetime.now(UTC)
    was_primary = row.is_primary
    row.status = CustomDomainStatus.REMOVED.value
    row.is_primary = False
    row.removed_at = now
    row.last_error = None

    if was_primary:
        replacement = await db.scalar(
            select(StorefrontCustomDomain)
            .where(
                StorefrontCustomDomain.store_id == store.id,
                StorefrontCustomDomain.id != row.id,
                StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            )
            .order_by(StorefrontCustomDomain.verified_at.asc())
        )
        if replacement is not None:
            replacement.is_primary = True

    await audit_service.record(
        db,
        actor_id=admin_user.id,
        action="admin_storefront_custom_domain_remove",
        target_type="storefront_custom_domain",
        target_id=str(row.id),
        metadata={"store_id": str(store.id), "hostname": row.hostname},
    )
    await db.commit()
    return {"removed": True}
