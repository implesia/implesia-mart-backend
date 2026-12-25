"""Phase 6A admin automation: bulk pricing rules + undo, payout batches, eligibility & risk."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models.audit_event import AuditAction
from app.models.dropshipping import (
    DropshipCatalogChangeBatch,
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
    PayoutRequestStatus,
)
from app.models.notification import CustomerNotification
from app.models.product import Product
from app.models.user import User
from app.schemas.dropship_admin_automation import (
    AutoSuspendEvaluateResponse,
    BulkPricingPreviewResponse,
    BulkPricingPreviewRow,
    BulkPricingRuleRequest,
    BulkToggleDropshippingRequest,
    CatalogBatchApplyResponse,
    CatalogBatchListResponse,
    CatalogBatchRead,
    PayoutBatchImportPreviewResponse,
    PayoutBatchImportPreviewRow,
    PayoutBulkMarkPaidFailure,
    PayoutBulkMarkPaidItem,
    PayoutBulkMarkPaidResponse,
)
from app.schemas.dropshipping import AdminPayoutMarkPaidRequest
from app.services import audit_service, dropship_wallet_service, dropshipping_service

DHAKA_TZ = ZoneInfo("Asia/Dhaka")


def _round_price(raw: float, round_to: int) -> int:
    if raw <= 0:
        return 0
    step = max(1, int(round_to))
    return max(0, int(round(raw / step) * step))


def compute_partner_rto_percent(delivered_count: int, returned_count: int) -> float:
    total = max(0, delivered_count) + max(0, returned_count)
    if total == 0:
        return 0.0
    return round((returned_count / total) * 100.0, 2)


def is_partner_auto_forward_eligible(
    profile: DropshipperProfile,
    settings: DropshippingSettings,
) -> bool:
    """Advisory eligibility indicator ONLY. Never turns auto_forward_orders ON automatically."""
    if profile.status != DropshipperStatus.APPROVED.value:
        return False
    if profile.auto_forward_locked:
        return False
    rto_pct = compute_partner_rto_percent(profile.delivered_count, profile.returned_count)
    return (
        profile.delivered_count >= settings.auto_forward_eligible_min_delivered
        and rto_pct < float(settings.auto_forward_eligible_max_rto_percent)
    )


async def _load_target_products(
    db: AsyncSession,
    *,
    product_ids: list[uuid.UUID] | None,
    category_id: uuid.UUID | None,
) -> list[Product]:
    if not product_ids and category_id is None:
        raise UnprocessableError("Select at least one product or a category.")
    stmt = select(Product)
    if product_ids:
        stmt = stmt.where(Product.id.in_(product_ids))
    if category_id is not None:
        stmt = stmt.where(Product.category_id == category_id)
    stmt = stmt.order_by(Product.title.asc()).limit(500)
    return list((await db.scalars(stmt)).all())


def _compute_rule_row(product: Product, rule: BulkPricingRuleRequest) -> BulkPricingPreviewRow:
    cost = float(product.cost_price) if product.cost_price is not None else None
    retail = int(product.price)
    missing_cost = cost is None or cost <= 0

    new_dropship: int | None = product.dropship_price
    skipped_reason: str | None = None

    if rule.wholesale_mode == "cost_plus_percent":
        if missing_cost or cost is None:
            skipped_reason = "missing_cost_price"
        else:
            new_dropship = _round_price(
                cost * (1.0 + rule.wholesale_percent / 100.0), rule.round_to
            )
    else:
        if retail <= 0:
            skipped_reason = "missing_retail_price"
        else:
            factor = max(0.0, 1.0 - rule.wholesale_percent / 100.0)
            new_dropship = _round_price(retail * factor, rule.round_to)

    new_min_sell: int | None = product.min_sell_price
    if skipped_reason is None and rule.min_sell_percent_of_retail is not None and retail > 0:
        computed_min = _round_price(
            retail * (rule.min_sell_percent_of_retail / 100.0), rule.round_to
        )
        if new_dropship is not None:
            computed_min = max(computed_min, new_dropship)
        new_min_sell = computed_min

    new_allow = (
        rule.enable_dropshipping
        if rule.enable_dropshipping is not None
        else product.allow_dropshipping
    )
    if skipped_reason is not None:
        new_dropship = product.dropship_price
        new_min_sell = product.min_sell_price
        new_allow = product.allow_dropshipping

    return BulkPricingPreviewRow(
        product_id=product.id,
        title=product.title,
        retail_price=retail,
        cost_price=cost,
        old_allow_dropshipping=product.allow_dropshipping,
        new_allow_dropshipping=new_allow,
        old_dropship_price=product.dropship_price,
        new_dropship_price=new_dropship,
        old_min_sell_price=product.min_sell_price,
        new_min_sell_price=new_min_sell,
        missing_cost_warning=missing_cost,
        skipped_reason=skipped_reason,
    )


async def preview_bulk_pricing_rule(
    db: AsyncSession,
    rule: BulkPricingRuleRequest,
) -> BulkPricingPreviewResponse:
    products = await _load_target_products(
        db, product_ids=rule.product_ids, category_id=rule.category_id
    )
    rows = [_compute_rule_row(p, rule) for p in products]
    affected = sum(
        1
        for r in rows
        if r.skipped_reason is None
        and (
            r.old_dropship_price != r.new_dropship_price
            or r.old_min_sell_price != r.new_min_sell_price
            or r.old_allow_dropshipping != r.new_allow_dropshipping
        )
    )
    missing_cost = sum(1 for r in rows if r.missing_cost_warning)
    return BulkPricingPreviewResponse(
        total_matched=len(rows),
        affected_count=affected,
        missing_cost_count=missing_cost,
        rows=rows,
    )


async def apply_bulk_pricing_rule(
    db: AsyncSession,
    rule: BulkPricingRuleRequest,
    actor: User,
) -> CatalogBatchApplyResponse:
    products = await _load_target_products(
        db, product_ids=rule.product_ids, category_id=rule.category_id
    )
    by_id = {p.id: p for p in products}
    changes: list[dict[str, object]] = []
    skipped = 0
    missing_cost = 0

    for p in products:
        row = _compute_rule_row(p, rule)
        if row.missing_cost_warning:
            missing_cost += 1
        if row.skipped_reason is not None:
            skipped += 1
            continue
        changed = (
            row.old_dropship_price != row.new_dropship_price
            or row.old_min_sell_price != row.new_min_sell_price
            or row.old_allow_dropshipping != row.new_allow_dropshipping
        )
        if not changed:
            continue
        target = by_id[p.id]
        changes.append(
            {
                "product_id": str(target.id),
                "prev_allow_dropshipping": target.allow_dropshipping,
                "prev_dropship_price": target.dropship_price,
                "prev_min_sell_price": target.min_sell_price,
                "new_allow_dropshipping": row.new_allow_dropshipping,
                "new_dropship_price": row.new_dropship_price,
                "new_min_sell_price": row.new_min_sell_price,
            }
        )
        target.allow_dropshipping = row.new_allow_dropshipping
        target.dropship_price = row.new_dropship_price
        target.min_sell_price = row.new_min_sell_price

    if not changes:
        return CatalogBatchApplyResponse(
            batch_id=None,
            updated_count=0,
            skipped_count=skipped,
            missing_cost_count=missing_cost,
        )

    batch = DropshipCatalogChangeBatch(
        actor_id=actor.id,
        action_type="pricing_rule",
        summary=(
            f"Bulk pricing ({rule.wholesale_mode} {rule.wholesale_percent}%, "
            f"round {rule.round_to}): {len(changes)} product(s)"
        ),
        changes_json=changes,
    )
    db.add(batch)
    await db.flush()
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPING_SETTINGS_UPDATED,
        target_type="dropship_catalog_change_batch",
        target_id=str(batch.id),
        metadata={
            "event": "bulk_pricing_rule_applied",
            "updated_count": len(changes),
            "skipped_count": skipped,
        },
    )
    await db.commit()
    return CatalogBatchApplyResponse(
        batch_id=batch.id,
        updated_count=len(changes),
        skipped_count=skipped,
        missing_cost_count=missing_cost,
    )


async def apply_bulk_toggle_dropshipping(
    db: AsyncSession,
    payload: BulkToggleDropshippingRequest,
    actor: User,
) -> CatalogBatchApplyResponse:
    products = await _load_target_products(
        db, product_ids=payload.product_ids, category_id=payload.category_id
    )
    changes: list[dict[str, object]] = []
    for p in products:
        if p.allow_dropshipping == payload.allow_dropshipping:
            continue
        changes.append(
            {
                "product_id": str(p.id),
                "prev_allow_dropshipping": p.allow_dropshipping,
                "prev_dropship_price": p.dropship_price,
                "prev_min_sell_price": p.min_sell_price,
                "new_allow_dropshipping": payload.allow_dropshipping,
                "new_dropship_price": p.dropship_price,
                "new_min_sell_price": p.min_sell_price,
            }
        )
        p.allow_dropshipping = payload.allow_dropshipping

    if not changes:
        return CatalogBatchApplyResponse(batch_id=None, updated_count=0, skipped_count=0)

    batch = DropshipCatalogChangeBatch(
        actor_id=actor.id,
        action_type="bulk_toggle",
        summary=(
            f"Bulk {'enable' if payload.allow_dropshipping else 'disable'} dropshipping: "
            f"{len(changes)} product(s)"
        ),
        changes_json=changes,
    )
    db.add(batch)
    await db.flush()
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPING_SETTINGS_UPDATED,
        target_type="dropship_catalog_change_batch",
        target_id=str(batch.id),
        metadata={
            "event": "bulk_toggle_dropshipping",
            "allow_dropshipping": payload.allow_dropshipping,
            "updated_count": len(changes),
        },
    )
    await db.commit()
    return CatalogBatchApplyResponse(batch_id=batch.id, updated_count=len(changes), skipped_count=0)


async def list_catalog_batches(db: AsyncSession, *, limit: int = 20) -> CatalogBatchListResponse:
    rows = list(
        (
            await db.scalars(
                select(DropshipCatalogChangeBatch)
                .order_by(DropshipCatalogChangeBatch.created_at.desc())
                .limit(max(1, min(limit, 50)))
            )
        ).all()
    )
    return CatalogBatchListResponse(
        items=[
            CatalogBatchRead(
                id=r.id,
                action_type=r.action_type,
                summary=r.summary,
                affected_count=len(r.changes_json or []),
                undone_at=r.undone_at,
                created_at=r.created_at,
            )
            for r in rows
        ]
    )


async def undo_catalog_batch(
    db: AsyncSession,
    batch_id: uuid.UUID,
    actor: User,
) -> CatalogBatchApplyResponse:
    batch = await db.get(DropshipCatalogChangeBatch, batch_id)
    if batch is None:
        raise NotFoundError("Catalog change batch not found.")
    if batch.undone_at is not None:
        raise ConflictError("This catalog change batch has already been undone.")

    restored = 0
    for entry in batch.changes_json or []:
        raw_pid = entry.get("product_id")
        if not isinstance(raw_pid, str):
            continue
        try:
            pid = uuid.UUID(raw_pid)
        except ValueError:
            continue
        prod = await db.get(Product, pid)
        if prod is None:
            continue
        prod.allow_dropshipping = bool(
            entry.get("prev_allow_dropshipping", prod.allow_dropshipping)
        )
        prev_ds = entry.get("prev_dropship_price")
        prod.dropship_price = int(prev_ds) if isinstance(prev_ds, int) else None
        prev_min = entry.get("prev_min_sell_price")
        prod.min_sell_price = int(prev_min) if isinstance(prev_min, int) else None
        restored += 1

    batch.undone_at = datetime.now(UTC)
    batch.undone_by = actor.id
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPING_SETTINGS_UPDATED,
        target_type="dropship_catalog_change_batch",
        target_id=str(batch.id),
        metadata={"event": "catalog_batch_undone", "restored_count": restored},
    )
    await db.commit()
    return CatalogBatchApplyResponse(
        batch_id=batch.id,
        updated_count=restored,
        skipped_count=0,
    )


# ---------------------------------------------------------------------------
# Payout Batch Export (.xlsx) & Bulk Mark Paid (Manual or .xlsx with preview)
# ---------------------------------------------------------------------------

PAYOUT_EXPORT_HEADERS = [
    "payout_id",
    "shop_name",
    "shop_phone",
    "payout_method",
    "bkash_number",
    "nagad_number",
    "rocket_number",
    "bank_name",
    "bank_branch",
    "bank_account_number",
    "account_holder_name",
    "amount_bdt",
    "requested_at_dhaka",
    "trx_id",
    "admin_note",
]


async def export_pending_payouts_xlsx(
    db: AsyncSession,
    *,
    status_filter: str = PayoutRequestStatus.PENDING.value,
) -> bytes:
    rows = (
        await db.execute(
            select(DropshipperPayoutRequest, DropshipperProfile)
            .outerjoin(
                DropshipperProfile,
                DropshipperProfile.user_id == DropshipperPayoutRequest.dropshipper_id,
            )
            .where(DropshipperPayoutRequest.status == status_filter)
            .order_by(DropshipperPayoutRequest.created_at.asc())
        )
    ).all()

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Payout Batch"
    ws.append(PAYOUT_EXPORT_HEADERS)

    for req, prof in rows:
        method = (req.payout_method or "").lower()
        acct = req.payout_account_number or ""
        req_dt = req.created_at
        if req_dt.tzinfo is None:
            req_dt = req_dt.replace(tzinfo=UTC)
        dhaka_str = req_dt.astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H:%M")

        ws.append(
            [
                str(req.id),
                prof.shop_name if prof else "",
                prof.shop_phone if prof else "",
                method,
                acct if method == "bkash" else "",
                acct if method == "nagad" else "",
                acct if method == "rocket" else "",
                req.bank_name or "",
                req.bank_branch or "",
                acct if method == "bank" else "",
                req.payout_account_name or "",
                int(req.amount),
                dhaka_str,
                req.transaction_id or "",
                req.admin_note or "",
            ]
        )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def preview_payout_batch_xlsx(
    db: AsyncSession,
    file_bytes: bytes,
) -> PayoutBatchImportPreviewResponse:
    try:
        wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise UnprocessableError("Invalid .xlsx file.") from exc

    ws = wb.active
    if ws is None:
        raise UnprocessableError("Workbook has no active sheet.")

    raw_rows = list(ws.iter_rows(values_only=True))
    if not raw_rows:
        return PayoutBatchImportPreviewResponse(
            total_rows=0, valid_count=0, invalid_count=0, rows=[]
        )

    headers = [str(c or "").strip().lower() for c in raw_rows[0]]
    if "payout_id" not in headers or "trx_id" not in headers:
        raise UnprocessableError("Missing required columns: payout_id, trx_id.")

    pid_idx = headers.index("payout_id")
    trx_idx = headers.index("trx_id")
    note_idx = headers.index("admin_note") if "admin_note" in headers else None

    seen: set[str] = set()
    preview_rows: list[PayoutBatchImportPreviewRow] = []

    for row_num, cells in enumerate(raw_rows[1:], start=2):
        raw_pid = str(cells[pid_idx] or "").strip() if pid_idx < len(cells) else ""
        trx_id = str(cells[trx_idx] or "").strip() if trx_idx < len(cells) else ""
        note = (
            str(cells[note_idx] or "").strip()
            if note_idx is not None and note_idx < len(cells)
            else ""
        )
        if not raw_pid and not trx_id:
            continue

        error: str | None = None
        shop_name = ""
        amount: int | None = None

        if raw_pid in seen:
            error = "Duplicate payout_id in file."
        else:
            seen.add(raw_pid)
            try:
                parsed_id = uuid.UUID(raw_pid)
            except ValueError:
                parsed_id = None
                error = "Invalid payout_id UUID."

            if parsed_id is not None:
                payout = await db.get(DropshipperPayoutRequest, parsed_id)
                if payout is None:
                    error = "Payout request not found."
                else:
                    amount = int(payout.amount)
                    prof = await db.scalar(
                        select(DropshipperProfile).where(
                            DropshipperProfile.user_id == payout.dropshipper_id
                        )
                    )
                    shop_name = prof.shop_name if prof else ""
                    if payout.status != PayoutRequestStatus.PENDING.value:
                        error = f"Payout is already {payout.status}."
                    elif len(trx_id) < 2:
                        error = "Missing TrxID (trx_id)."

        preview_rows.append(
            PayoutBatchImportPreviewRow(
                row_number=row_num,
                payout_id=raw_pid,
                shop_name=shop_name,
                amount=amount,
                payment_reference=trx_id,
                admin_note=note,
                valid=error is None,
                error=error,
            )
        )

    valid_count = sum(1 for r in preview_rows if r.valid)
    return PayoutBatchImportPreviewResponse(
        total_rows=len(preview_rows),
        valid_count=valid_count,
        invalid_count=len(preview_rows) - valid_count,
        rows=preview_rows,
    )


async def bulk_mark_payouts_paid(
    db: AsyncSession,
    items: list[PayoutBulkMarkPaidItem],
    actor: User,
) -> PayoutBulkMarkPaidResponse:
    paid_count = 0
    failed: list[PayoutBulkMarkPaidFailure] = []
    for item in items:
        try:
            await dropship_wallet_service.admin_mark_payout_paid(
                db,
                item.payout_id,
                AdminPayoutMarkPaidRequest(
                    transaction_id=item.payment_reference.strip(),
                    admin_note=item.admin_note.strip(),
                ),
                actor,
            )
            paid_count += 1
        except Exception as exc:
            failed.append(
                PayoutBulkMarkPaidFailure(
                    payout_id=str(item.payout_id),
                    reason=str(exc),
                )
            )
    return PayoutBulkMarkPaidResponse(paid_count=paid_count, failed=failed)


# ---------------------------------------------------------------------------
# Auto-Suspend Risk Evaluator (Default OFF)
# ---------------------------------------------------------------------------


async def evaluate_auto_suspend_risk(
    db: AsyncSession,
    *,
    actor: User | None = None,
    dry_run: bool = False,
) -> AutoSuspendEvaluateResponse:
    from app.schemas.dropship_admin_automation import AutoSuspendSimulatedPartner

    settings = await dropshipping_service.get_settings_row(db)
    is_enabled = bool(settings.auto_suspend_enabled)
    if not is_enabled and not dry_run:
        return AutoSuspendEvaluateResponse(
            enabled=False,
            dry_run=False,
            simulation_only=False,
            evaluated_count=0,
            suspended_partner_ids=[],
            affected_partners=[],
        )

    profiles = list(
        (
            await db.scalars(
                select(DropshipperProfile).where(
                    DropshipperProfile.status == DropshipperStatus.APPROVED.value
                )
            )
        ).all()
    )
    suspended_ids: list[uuid.UUID] = []
    affected_partners: list[AutoSuspendSimulatedPartner] = []
    for prof in profiles:
        total_completed = prof.delivered_count + prof.returned_count
        if total_completed < settings.auto_suspend_min_orders:
            continue
        rto_pct = compute_partner_rto_percent(prof.delivered_count, prof.returned_count)
        if rto_pct < float(settings.auto_suspend_max_rto_percent):
            continue
        suspended_ids.append(prof.id)
        affected_partners.append(
            AutoSuspendSimulatedPartner(
                profile_id=prof.id,
                shop_name=prof.shop_name,
                delivered_count=prof.delivered_count,
                returned_count=prof.returned_count,
                rto_percent=rto_pct,
            )
        )
        if dry_run or not is_enabled:
            continue
        reason = (
            f"Auto-suspended: RTO {rto_pct:.1f}% >= {settings.auto_suspend_max_rto_percent}% "
            f"across {total_completed} completed orders."
        )
        prof.status = DropshipperStatus.SUSPENDED.value
        prof.rejection_reason = reason
        prof.auto_forward_orders = False
        prof.auto_forward_locked = True
        prof.auto_forward_lock_reason = reason
        prof.auto_forward_locked_at = datetime.now(UTC)
        db.add(
            CustomerNotification(
                user_id=prof.user_id,
                order_id=None,
                type="dropshipper_suspended",
                title="Dropshipper Account Suspended",
                message=reason[:1000],
                language="bn",
                is_read=False,
                action_url="/dropshipper",
            )
        )
        await audit_service.record(
            db,
            actor_id=actor.id if actor else None,
            action=AuditAction.DROPSHIPPING_SETTINGS_UPDATED,
            target_type="dropshipper_profile",
            target_id=str(prof.id),
            metadata={"event": "auto_suspend_rto_threshold", "rto_pct": rto_pct},
        )

        from app.services import storefront_revalidation

        storefront_revalidation.mark_plan_changed(db, dropshipper_id=prof.user_id)

    if suspended_ids and not dry_run and is_enabled:
        await db.commit()

    return AutoSuspendEvaluateResponse(
        enabled=is_enabled,
        dry_run=dry_run,
        simulation_only=bool(dry_run and not is_enabled),
        evaluated_count=len(profiles),
        suspended_partner_ids=suspended_ids,
        affected_partners=affected_partners,
    )


def get_partner_order_call_confirm_flag(
    *,
    is_dropship_order: bool,
    partner_delivered_count: int | None,
    threshold: int,
) -> bool:
    """True for the first N orders of a new dropshipper so order desk calls to confirm."""
    if not is_dropship_order or threshold <= 0:
        return False
    if partner_delivered_count is None:
        return True
    return partner_delivered_count < threshold


__all__: list[Any] = [
    "apply_bulk_pricing_rule",
    "apply_bulk_toggle_dropshipping",
    "bulk_mark_payouts_paid",
    "compute_partner_rto_percent",
    "evaluate_auto_suspend_risk",
    "export_pending_payouts_xlsx",
    "get_partner_order_call_confirm_flag",
    "is_partner_auto_forward_eligible",
    "list_catalog_batches",
    "preview_bulk_pricing_rule",
    "preview_payout_batch_xlsx",
    "undo_catalog_batch",
]
