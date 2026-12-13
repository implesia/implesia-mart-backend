"""Dropship demand-vs-stock reports, held stock, catalog Excel import/undo & low-stock alerts."""

from __future__ import annotations

import contextlib
import json
import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import (
    DropshipCatalogImportBatch,
    DropshipperProfile,
    DropshippingSettings,
)
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product, ProductVariant
from app.models.user import User
from app.schemas.dropship_inventory import (
    CatalogImportBatchListResponse,
    CatalogImportBatchRead,
    CatalogImportConfirmPayload,
    CatalogImportPreviewResponse,
    CatalogImportPreviewRow,
    CatalogImportRowValues,
    DemandVsStockListResponse,
    DemandVsStockRow,
    HeldAwaitingPartnerOrderRow,
    HeldOrderItemLine,
    HeldOrdersListResponse,
    PartnerProductReportListResponse,
    PartnerProductReportRow,
)
from app.services import audit_service, notification_service
from app.services.realtime_hub import realtime_hub

DHAKA_TZ = ZoneInfo("Asia/Dhaka")
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_XLSX_PREFIX = b"PK\x03\x04"
_MAX_IMPORT_BYTES = 2 * 1024 * 1024
_MAX_IMPORT_ROWS = 2000

CATALOG_IMPORT_COLUMNS = (
    "sku",
    "allow_dropshipping",
    "dropship_price",
    "min_sell_price",
    "max_sell_price",
)


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _fmt_dhaka(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return _utc(dt).astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H:%M")


def _safe_cell(value: object) -> object:
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIXES:
        return "'" + value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return _fmt_dhaka(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _build_xlsx(title: str, headers: Sequence[str], rows: Sequence[Sequence[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = title[:31]
    ws.append([_safe_cell(h) for h in headers])
    for r in rows:
        ws.append([_safe_cell(v) for v in r])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_bool(val: object) -> bool | None:
    if isinstance(val, bool):
        return val
    if val is None or str(val).strip() == "":
        return None
    s = str(val).strip().lower()
    if s in ("true", "yes", "1", "y", "on"):
        return True
    if s in ("false", "no", "0", "n", "off"):
        return False
    return None


def _parse_opt_int(val: object) -> tuple[int | None, bool]:
    """Return (parsed_int_or_None, is_valid)."""
    if val is None or str(val).strip() == "":
        return None, True
    if isinstance(val, bool):
        return None, False
    if isinstance(val, int):
        return val, True
    if isinstance(val, float):
        if not val.is_integer():
            return None, False
        return int(val), True
    s = str(val).strip().replace(",", "")
    if s.isdigit():
        return int(s), True
    return None, False


async def _get_settings(db: AsyncSession) -> DropshippingSettings:
    row = await db.get(DropshippingSettings, 1)
    if row is None:
        row = DropshippingSettings(id=1)
        db.add(row)
        await db.flush()
    return row


# ---------------------------------------------------------------------------
# 1. Dropship Demand vs Stock Report
# ---------------------------------------------------------------------------


async def _collect_demand_vs_stock(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
    partner_id: uuid.UUID | None = None,
    dropship_only: bool = False,
    lead_days: int | None = None,
    q: str | None = None,
    now: datetime | None = None,
) -> tuple[int, int, list[DemandVsStockRow]]:
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    settings_row = await _get_settings(db)
    eff_lead = lead_days if lead_days is not None else int(settings_row.default_reorder_lead_days)
    low_thresh = int(settings_row.low_stock_threshold)

    # Resolve partner_id (could be profile_id or user_id)
    partner_user_id: uuid.UUID | None = None
    if partner_id is not None:
        prof = await db.get(DropshipperProfile, partner_id)
        partner_user_id = prof.user_id if prof is not None else partner_id

    prod_stmt = select(Product).order_by(Product.title)
    if dropship_only:
        prod_stmt = prod_stmt.where(Product.allow_dropshipping.is_(True))
    if category and category != "all":
        prod_stmt = prod_stmt.where(Product.category == category)
    products = list((await db.scalars(prod_stmt)).all())

    q_norm = (q or "").strip().lower()
    if q_norm:
        products = [
            p
            for p in products
            if q_norm in (p.title or "").lower() or q_norm in (p.slug or "").lower()
        ]

    if not products:
        return eff_lead, low_thresh, []

    prod_ids = [p.id for p in products]

    # Partners listing each product (active store products)
    listing_rows = (
        await db.execute(
            select(
                DropshipperStoreProduct.product_id,
                func.count(func.distinct(DropshipperStoreProduct.store_id)),
            )
            .where(
                DropshipperStoreProduct.product_id.in_(prod_ids),
                DropshipperStoreProduct.is_active.is_(True),
            )
            .group_by(DropshipperStoreProduct.product_id)
        )
    ).all()
    listing_counts: dict[uuid.UUID, int] = {r[0]: int(r[1] or 0) for r in listing_rows}

    # Primary variant SKU lookup (first active variant SKU or product.slug)
    variants = list(
        (
            await db.scalars(select(ProductVariant).where(ProductVariant.product_id.in_(prod_ids)))
        ).all()
    )
    sku_by_prod: dict[uuid.UUID, str] = {}
    for v in variants:
        if v.product_id not in sku_by_prod and v.sku:
            sku_by_prod[v.product_id] = v.sku

    # Period dropship orders for these products
    ds_stmt = (
        select(
            OrderItem.product_id,
            OrderItem.quantity,
            Order.status,
            Order.partner_fulfillment_status,
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            OrderItem.product_id.in_(prod_ids),
            Order.dropshipper_id.is_not(None),
        )
    )
    if partner_user_id is not None:
        ds_stmt = ds_stmt.where(Order.dropshipper_id == partner_user_id)
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        ds_stmt = ds_stmt.where(Order.created_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        ds_stmt = ds_stmt.where(Order.created_at < end_utc)

    awaiting_map: dict[uuid.UUID, int] = defaultdict(int)
    sent_map: dict[uuid.UUID, int] = defaultdict(int)
    deliv_map: dict[uuid.UUID, int] = defaultdict(int)
    ret_map: dict[uuid.UUID, int] = defaultdict(int)
    total_map: dict[uuid.UUID, int] = defaultdict(int)

    for pid, qty, st, pf_st in (await db.execute(ds_stmt)).all():
        if pid is None:
            continue
        q_int = int(qty or 0)
        if st == OrderStatus.CANCELLED.value:
            continue
        total_map[pid] += q_int
        if st == OrderStatus.DELIVERED.value:
            deliv_map[pid] += q_int
        elif st == OrderStatus.RETURNED.value:
            ret_map[pid] += q_int
        elif pf_st == "pending_partner" and st == OrderStatus.NEW.value:
            awaiting_map[pid] += q_int
        else:
            sent_map[pid] += q_int

    # Currently held stock by awaiting-partner orders (live snapshot)
    held_rows = (
        await db.execute(
            select(OrderItem.product_id, func.coalesce(func.sum(OrderItem.quantity), 0))
            .join(Order, Order.id == OrderItem.order_id)
            .where(
                OrderItem.product_id.in_(prod_ids),
                Order.dropshipper_id.is_not(None),
                Order.partner_fulfillment_status == "pending_partner",
                Order.status == OrderStatus.NEW.value,
                Order.inventory_held.is_(True),
            )
            .group_by(OrderItem.product_id)
        )
    ).all()
    held_map: dict[uuid.UUID, int] = {r[0]: int(r[1] or 0) for r in held_rows if r[0] is not None}

    # Combined (dropship + retail) velocity over last 7d and 30d
    since_30d = now_dt - timedelta(days=30)
    since_7d = now_dt - timedelta(days=7)
    vel_rows = (
        await db.execute(
            select(OrderItem.product_id, OrderItem.quantity, Order.created_at)
            .join(Order, Order.id == OrderItem.order_id)
            .where(
                OrderItem.product_id.in_(prod_ids),
                Order.created_at >= since_30d,
                Order.status.not_in((OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value)),
            )
        )
    ).all()
    units_7d: dict[uuid.UUID, int] = defaultdict(int)
    units_30d: dict[uuid.UUID, int] = defaultdict(int)
    for pid, qty, created_at in vel_rows:
        if pid is None:
            continue
        q_int = int(qty or 0)
        units_30d[pid] += q_int
        if _utc(created_at) >= since_7d:
            units_7d[pid] += q_int

    result: list[DemandVsStockRow] = []
    for p in products:
        if partner_user_id is not None and total_map[p.id] == 0:
            continue
        cur_stock = p.quantity
        held = held_map.get(p.id, 0)
        avail = max(0, cur_stock - held) if cur_stock is not None else None
        v7 = round(units_7d[p.id] / 7.0, 2)
        v30 = round(units_30d[p.id] / 30.0, 2)
        doc7 = round(avail / v7, 1) if (avail is not None and v7 > 0) else None
        doc30 = round(avail / v30, 1) if (avail is not None and v30 > 0) else None
        vel_ref = max(v7, v30)
        target_stock = math.ceil(vel_ref * eff_lead)
        reorder = max(0, target_stock - avail) if avail is not None else 0
        low_flag = bool(
            avail is not None and (avail <= low_thresh or (doc7 is not None and doc7 < eff_lead))
        )
        result.append(
            DemandVsStockRow(
                product_id=p.id,
                variant_id=None,
                sku=sku_by_prod.get(p.id, p.slug),
                title=p.title,
                category=p.category,
                allow_dropshipping=bool(p.allow_dropshipping),
                dropship_price=p.dropship_price,
                suggested_retail_price=p.price,
                suggested_retail_below_wholesale=bool(
                    p.dropship_price is not None and p.price < p.dropship_price
                ),
                partners_listing_count=listing_counts.get(p.id, 0),
                units_awaiting_partner=awaiting_map[p.id],
                units_sent=sent_map[p.id],
                units_delivered=deliv_map[p.id],
                units_returned=ret_map[p.id],
                units_ordered_total=total_map[p.id],
                current_stock=cur_stock,
                stock_held_awaiting_partner=held,
                available_stock=avail,
                daily_velocity_7d=v7,
                daily_velocity_30d=v30,
                days_of_cover_7d=doc7,
                days_of_cover_30d=doc30,
                low_stock_flag=low_flag,
                suggested_reorder_qty=reorder,
            )
        )

    # Sort highest demand / reorder urgency first
    result.sort(
        key=lambda r: (r.low_stock_flag, r.units_ordered_total, r.suggested_reorder_qty),
        reverse=True,
    )
    return eff_lead, low_thresh, result


async def get_demand_vs_stock_report(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
    partner_id: uuid.UUID | None = None,
    dropship_only: bool = False,
    lead_days: int | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
    now: datetime | None = None,
) -> DemandVsStockListResponse:
    eff_lead, low_thresh, rows = await _collect_demand_vs_stock(
        db,
        date_from=date_from,
        date_to=date_to,
        category=category,
        partner_id=partner_id,
        dropship_only=dropship_only,
        lead_days=lead_days,
        q=q,
        now=now,
    )
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return DemandVsStockListResponse(
        lead_days=eff_lead,
        low_stock_threshold=low_thresh,
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_demand_vs_stock_xlsx(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
    partner_id: uuid.UUID | None = None,
    dropship_only: bool = False,
    lead_days: int | None = None,
    q: str | None = None,
) -> bytes:
    _lead, _thresh, rows = await _collect_demand_vs_stock(
        db,
        date_from=date_from,
        date_to=date_to,
        category=category,
        partner_id=partner_id,
        dropship_only=dropship_only,
        lead_days=lead_days,
        q=q,
    )
    headers = (
        "SKU",
        "Product Title",
        "Category",
        "Dropship Enabled",
        "Dropship Price (BDT)",
        "Partners Listing",
        "Awaiting Partner Units",
        "Sent Units",
        "Delivered Units",
        "Returned Units",
        "Total Ordered Units",
        "Current Stock",
        "Held (Awaiting Partner)",
        "Available Stock",
        "Velocity 7d/day",
        "Velocity 30d/day",
        "Days Cover (7d)",
        "Days Cover (30d)",
        "Low Stock",
        "Suggested Reorder Qty",
    )
    data = [
        (
            r.sku,
            r.title,
            r.category or "",
            "Yes" if r.allow_dropshipping else "No",
            r.dropship_price if r.dropship_price is not None else "",
            r.partners_listing_count,
            r.units_awaiting_partner,
            r.units_sent,
            r.units_delivered,
            r.units_returned,
            r.units_ordered_total,
            r.current_stock if r.current_stock is not None else "",
            r.stock_held_awaiting_partner,
            r.available_stock if r.available_stock is not None else "",
            r.daily_velocity_7d,
            r.daily_velocity_30d,
            r.days_of_cover_7d if r.days_of_cover_7d is not None else "",
            r.days_of_cover_30d if r.days_of_cover_30d is not None else "",
            "YES" if r.low_stock_flag else "No",
            r.suggested_reorder_qty,
        )
        for r in rows
    ]
    return _build_xlsx("Demand vs Stock", headers, data)


# ---------------------------------------------------------------------------
# 2. Per-Partner Product Report
# ---------------------------------------------------------------------------


async def _collect_partner_products(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    partner_id: uuid.UUID | None = None,
    q: str | None = None,
) -> list[PartnerProductReportRow]:
    partner_user_id: uuid.UUID | None = None
    if partner_id is not None:
        prof = await db.get(DropshipperProfile, partner_id)
        partner_user_id = prof.user_id if prof is not None else partner_id

    stmt = (
        select(
            Order.dropshipper_id,
            OrderItem.product_id,
            OrderItem.sku,
            OrderItem.title,
            OrderItem.quantity,
            OrderItem.line_total,
            Order.status,
            Product.dropship_price,
        )
        .join(Order, Order.id == OrderItem.order_id)
        .outerjoin(Product, Product.id == OrderItem.product_id)
        .where(
            Order.dropshipper_id.is_not(None),
            Order.status != OrderStatus.CANCELLED.value,
        )
    )
    if partner_user_id is not None:
        stmt = stmt.where(Order.dropshipper_id == partner_user_id)
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at < end_utc)

    raw_rows = (await db.execute(stmt)).all()
    if not raw_rows:
        return []

    ds_ids = {r[0] for r in raw_rows if r[0] is not None}
    prof_map: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    for pid, uid, sname in (
        await db.execute(
            select(
                DropshipperProfile.id,
                DropshipperProfile.user_id,
                DropshipperProfile.shop_name,
            ).where(DropshipperProfile.user_id.in_(ds_ids))
        )
    ).all():
        prof_map[uid] = (pid, sname)

    grouped: dict[tuple[uuid.UUID, uuid.UUID | None, str], dict[str, Any]] = {}
    for ds_id, prod_id, sku, title, qty, line_total, st, ws_unit in raw_rows:
        if ds_id is None:
            continue
        key = (ds_id, prod_id, sku or title)
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "ds_id": ds_id,
                "prod_id": prod_id,
                "sku": sku or "",
                "title": title,
                "units": 0,
                "rev": 0,
                "wholesale": 0,
                "rto_units": 0,
            }
            grouped[key] = entry
        q_int = int(qty or 0)
        lt_int = int(line_total or 0)
        ws_int = int(ws_unit or 0) * q_int
        entry["units"] += q_int
        if st == OrderStatus.RETURNED.value:
            entry["rto_units"] += q_int
        else:
            entry["rev"] += lt_int
            entry["wholesale"] += ws_int

    q_norm = (q or "").strip().lower()
    out: list[PartnerProductReportRow] = []
    for entry in grouped.values():
        prof_info = prof_map.get(entry["ds_id"])
        sname = prof_info[1] if prof_info else ""
        if q_norm and (
            q_norm not in sname.lower()
            and q_norm not in (entry["title"] or "").lower()
            and q_norm not in (entry["sku"] or "").lower()
        ):
            continue
        units = entry["units"]
        rto_u = entry["rto_units"]
        profit = max(0, entry["rev"] - entry["wholesale"])
        out.append(
            PartnerProductReportRow(
                profile_id=prof_info[0] if prof_info else None,
                dropshipper_id=entry["ds_id"],
                shop_name=sname,
                product_id=entry["prod_id"],
                sku=entry["sku"],
                title=entry["title"],
                units_ordered=units,
                customer_revenue=entry["rev"],
                wholesale_total=entry["wholesale"],
                partner_profit=profit,
                rto_units=rto_u,
                rto_rate=round((rto_u / units) * 100.0, 2) if units > 0 else 0.0,
            )
        )

    out.sort(key=lambda r: (r.units_ordered, r.customer_revenue), reverse=True)
    return out


async def get_partner_products_report(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    partner_id: uuid.UUID | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> PartnerProductReportListResponse:
    rows = await _collect_partner_products(
        db, date_from=date_from, date_to=date_to, partner_id=partner_id, q=q
    )
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return PartnerProductReportListResponse(
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_partner_products_xlsx(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    partner_id: uuid.UUID | None = None,
    q: str | None = None,
) -> bytes:
    rows = await _collect_partner_products(
        db, date_from=date_from, date_to=date_to, partner_id=partner_id, q=q
    )
    headers = (
        "Partner Shop",
        "SKU",
        "Product Title",
        "Units Ordered",
        "Customer Revenue (BDT)",
        "Wholesale Total (BDT)",
        "Partner Profit (BDT)",
        "RTO Units",
        "RTO %",
    )
    data = [
        (
            r.shop_name,
            r.sku,
            r.title,
            r.units_ordered,
            r.customer_revenue,
            r.wholesale_total,
            r.partner_profit,
            r.rto_units,
            r.rto_rate,
        )
        for r in rows
    ]
    return _build_xlsx("Partner Products", headers, data)


# ---------------------------------------------------------------------------
# 3. Stock Held by Awaiting-Partner Orders
# ---------------------------------------------------------------------------


async def _collect_held_orders(
    db: AsyncSession,
    *,
    q: str | None = None,
) -> list[HeldAwaitingPartnerOrderRow]:
    orders = list(
        (
            await db.scalars(
                select(Order)
                .where(
                    Order.dropshipper_id.is_not(None),
                    Order.partner_fulfillment_status == "pending_partner",
                    Order.status == OrderStatus.NEW.value,
                    Order.inventory_held.is_(True),
                )
                .order_by(desc(Order.created_at))
            )
        ).all()
    )
    if not orders:
        return []

    ord_ids = [o.id for o in orders]
    ds_ids = {o.dropshipper_id for o in orders if o.dropshipper_id is not None}

    items_by_order: dict[uuid.UUID, list[HeldOrderItemLine]] = defaultdict(list)
    for it in (await db.scalars(select(OrderItem).where(OrderItem.order_id.in_(ord_ids)))).all():
        items_by_order[it.order_id].append(
            HeldOrderItemLine(
                product_id=it.product_id,
                sku=it.sku or it.slug,
                title=it.title,
                quantity=int(it.quantity or 0),
            )
        )

    prof_map: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    for pid, uid, sname in (
        await db.execute(
            select(
                DropshipperProfile.id,
                DropshipperProfile.user_id,
                DropshipperProfile.shop_name,
            ).where(DropshipperProfile.user_id.in_(ds_ids))
        )
    ).all():
        prof_map[uid] = (pid, sname)

    q_norm = (q or "").strip().lower()
    out: list[HeldAwaitingPartnerOrderRow] = []
    for o in orders:
        if o.dropshipper_id is None:
            continue
        prof_info = prof_map.get(o.dropshipper_id)
        sname = prof_info[1] if prof_info else ""
        if q_norm and (
            q_norm not in o.number.lower()
            and q_norm not in sname.lower()
            and q_norm not in (o.customer_name or "").lower()
        ):
            continue
        lines = items_by_order.get(o.id, [])
        out.append(
            HeldAwaitingPartnerOrderRow(
                order_id=o.id,
                order_number=o.number,
                dropshipper_id=o.dropshipper_id,
                profile_id=prof_info[0] if prof_info else None,
                shop_name=sname,
                customer_name=o.customer_name,
                phone=o.phone,
                total_units_held=sum(x.quantity for x in lines),
                items=lines,
                created_at=o.created_at,
            )
        )
    return out


async def get_held_orders_report(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> HeldOrdersListResponse:
    rows = await _collect_held_orders(db, q=q)
    total_units = sum(r.total_units_held for r in rows)
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return HeldOrdersListResponse(
        total_units_held_all=total_units,
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_held_orders_xlsx(db: AsyncSession, *, q: str | None = None) -> bytes:
    rows = await _collect_held_orders(db, q=q)
    headers = (
        "Order #",
        "Date (Dhaka)",
        "Partner Shop",
        "Customer",
        "Phone",
        "Units Held",
        "Items",
    )
    data = [
        (
            r.order_number,
            r.created_at,
            r.shop_name,
            r.customer_name,
            r.phone,
            r.total_units_held,
            "; ".join(f"{it.title} x {it.quantity}" for it in r.items),
        )
        for r in rows
    ]
    return _build_xlsx("Held Awaiting Partner", headers, data)


# ---------------------------------------------------------------------------
# 4. Dropship Catalog Excel Import (Template + Preview + Confirm + Undo)
# ---------------------------------------------------------------------------


def build_catalog_import_template_xlsx() -> bytes:
    return _build_xlsx(
        "Dropship Catalog",
        CATALOG_IMPORT_COLUMNS,
        [],
    )


async def preview_catalog_import(
    db: AsyncSession,
    *,
    filename: str,
    raw_bytes: bytes,
) -> CatalogImportPreviewResponse:
    if len(raw_bytes) > _MAX_IMPORT_BYTES:
        raise UnprocessableError("File exceeds maximum size of 2 MB.")
    if not raw_bytes.startswith(_XLSX_PREFIX):
        raise UnprocessableError("Invalid .xlsx file format.")

    try:
        wb = load_workbook(BytesIO(raw_bytes), data_only=True, read_only=True)
        ws = wb.active
        assert ws is not None
        all_rows = list(ws.iter_rows(values_only=True))
    except Exception as exc:
        raise UnprocessableError("Could not parse Excel workbook.") from exc

    if not all_rows:
        raise UnprocessableError("Workbook is empty.")

    header_row = [str(c).strip().lower() if c is not None else "" for c in all_rows[0]]
    col_idx: dict[str, int] = {}
    for col in CATALOG_IMPORT_COLUMNS:
        if col not in header_row:
            raise UnprocessableError(f"Missing required column: {col}")
        col_idx[col] = header_row.index(col)

    data_rows = all_rows[1:]
    if len(data_rows) > _MAX_IMPORT_ROWS:
        raise UnprocessableError(f"Workbook exceeds maximum of {_MAX_IMPORT_ROWS} rows.")

    # Build lookup by Product.slug and ProductVariant.sku (case-insensitive)
    products = list((await db.scalars(select(Product))).all())
    by_slug: dict[str, Product] = {p.slug.lower(): p for p in products}
    by_id: dict[uuid.UUID, Product] = {p.id: p for p in products}

    variants = list((await db.scalars(select(ProductVariant))).all())
    by_variant_sku: dict[str, Product] = {}
    for v in variants:
        if v.sku and v.product_id in by_id:
            by_variant_sku[v.sku.lower()] = by_id[v.product_id]

    preview_rows: list[CatalogImportPreviewRow] = []
    valid_count = 0
    invalid_count = 0

    for idx, r in enumerate(data_rows, start=2):
        # Skip completely blank rows
        if all(c is None or str(c).strip() == "" for c in r):
            continue

        def _cell(name: str, row_vals: tuple[object, ...] = r) -> object:
            i = col_idx[name]
            return row_vals[i] if i < len(row_vals) else None

        sku_raw = str(_cell("sku") or "").strip()
        errs: list[str] = []
        if not sku_raw:
            errs.append("SKU is required.")

        prod = by_variant_sku.get(sku_raw.lower()) or by_slug.get(sku_raw.lower())
        if sku_raw and prod is None:
            errs.append(f"Unknown SKU: {sku_raw}")

        allow_val = _parse_bool(_cell("allow_dropshipping"))
        if allow_val is None:
            errs.append("allow_dropshipping must be true/false (or yes/no, 1/0).")

        ds_price, ds_ok = _parse_opt_int(_cell("dropship_price"))
        min_price, min_ok = _parse_opt_int(_cell("min_sell_price"))
        max_price, max_ok = _parse_opt_int(_cell("max_sell_price"))

        if not ds_ok or (ds_price is not None and ds_price < 0):
            errs.append("dropship_price must be a non-negative integer.")
        if not min_ok or (min_price is not None and min_price < 0):
            errs.append("min_sell_price must be a non-negative integer.")
        if not max_ok or (max_price is not None and max_price < 0):
            errs.append("max_sell_price must be a non-negative integer.")

        if min_price is not None and max_price is not None and min_price > max_price:
            errs.append("min_sell_price cannot exceed max_sell_price.")

        if ds_price is not None and min_price is not None and min_price < ds_price:
            errs.append("min_sell_price cannot be below dropship_price.")

        if (
            prod is not None
            and ds_price is not None
            and prod.cost_price is not None
            and Decimal(ds_price) < prod.cost_price
        ):
            errs.append(
                f"dropship_price ({ds_price}) is below cost_price ({float(prod.cost_price):.2f})."
            )

        is_valid = len(errs) == 0 and prod is not None and allow_val is not None
        if is_valid:
            valid_count += 1
        else:
            invalid_count += 1

        before_vals = (
            CatalogImportRowValues(
                allow_dropshipping=bool(prod.allow_dropshipping),
                dropship_price=prod.dropship_price,
                min_sell_price=prod.min_sell_price,
                max_sell_price=prod.max_sell_price,
            )
            if prod is not None
            else None
        )
        after_vals = (
            CatalogImportRowValues(
                allow_dropshipping=allow_val,
                dropship_price=ds_price,
                min_sell_price=min_price,
                max_sell_price=max_price,
            )
            if allow_val is not None
            else None
        )

        preview_rows.append(
            CatalogImportPreviewRow(
                row_number=idx,
                sku=sku_raw,
                product_id=prod.id if prod is not None else None,
                title=prod.title if prod is not None else None,
                valid=is_valid,
                errors=errs,
                before=before_vals,
                after=after_vals,
            )
        )

    return CatalogImportPreviewResponse(
        filename=filename,
        total_rows=len(preview_rows),
        valid_rows=valid_count,
        invalid_rows=invalid_count,
        rows=preview_rows,
    )


async def confirm_catalog_import(
    db: AsyncSession,
    payload: CatalogImportConfirmPayload,
    *,
    actor: User,
) -> CatalogImportBatchRead:
    prod_ids = list({r.product_id for r in payload.rows})
    prods = {
        p.id: p for p in (await db.scalars(select(Product).where(Product.id.in_(prod_ids)))).all()
    }

    snapshot: list[dict[str, Any]] = []
    for item in payload.rows:
        prod = prods.get(item.product_id)
        if prod is None:
            raise UnprocessableError(f"Unknown product_id for SKU {item.sku}.")
        if (
            item.min_sell_price is not None
            and item.max_sell_price is not None
            and item.min_sell_price > item.max_sell_price
        ):
            raise UnprocessableError(f"SKU {item.sku}: min_sell_price > max_sell_price.")
        if (
            item.dropship_price is not None
            and prod.cost_price is not None
            and Decimal(item.dropship_price) < prod.cost_price
        ):
            raise UnprocessableError(f"SKU {item.sku}: dropship_price below cost_price.")

        before = {
            "allow_dropshipping": bool(prod.allow_dropshipping),
            "dropship_price": prod.dropship_price,
            "min_sell_price": prod.min_sell_price,
            "max_sell_price": prod.max_sell_price,
        }
        prod.allow_dropshipping = item.allow_dropshipping
        prod.dropship_price = item.dropship_price
        prod.min_sell_price = item.min_sell_price
        prod.max_sell_price = item.max_sell_price
        after = {
            "allow_dropshipping": bool(prod.allow_dropshipping),
            "dropship_price": prod.dropship_price,
            "min_sell_price": prod.min_sell_price,
            "max_sell_price": prod.max_sell_price,
        }
        snapshot.append(
            {
                "product_id": str(prod.id),
                "sku": item.sku,
                "before": before,
                "after": after,
            }
        )

    batch = DropshipCatalogImportBatch(
        filename=payload.filename[:255],
        actor_id=actor.id,
        rows_updated=len(snapshot),
        snapshot_json=json.dumps(snapshot),
    )
    db.add(batch)
    await db.flush()

    await audit_service.record(
        db,
        actor_id=actor.id,
        action="dropship_catalog.excel_import_confirmed",
        target_type="dropship_catalog_import_batch",
        target_id=batch.id,
        metadata={"filename": batch.filename, "rows_updated": batch.rows_updated},
    )
    await db.commit()
    return CatalogImportBatchRead(
        id=batch.id,
        filename=batch.filename,
        actor_name=actor.full_name or actor.email,
        rows_updated=batch.rows_updated,
        undone_at=batch.undone_at,
        can_undo=True,
        created_at=batch.created_at,
    )


async def list_catalog_import_batches(
    db: AsyncSession, *, limit: int = 20
) -> CatalogImportBatchListResponse:
    batches = list(
        (
            await db.scalars(
                select(DropshipCatalogImportBatch)
                .order_by(desc(DropshipCatalogImportBatch.created_at))
                .limit(limit)
            )
        ).all()
    )
    actor_ids = {b.actor_id for b in batches if b.actor_id is not None}
    actors: dict[uuid.UUID, str] = {}
    if actor_ids:
        for u in (await db.scalars(select(User).where(User.id.in_(actor_ids)))).all():
            actors[u.id] = u.full_name or u.email or str(u.id)
    return CatalogImportBatchListResponse(
        items=[
            CatalogImportBatchRead(
                id=b.id,
                filename=b.filename,
                actor_name=actors.get(b.actor_id) if b.actor_id else None,
                rows_updated=b.rows_updated,
                undone_at=b.undone_at,
                can_undo=b.undone_at is None,
                created_at=b.created_at,
            )
            for b in batches
        ],
        total=len(batches),
    )


async def undo_catalog_import_batch(
    db: AsyncSession, batch_id: uuid.UUID, *, actor: User
) -> CatalogImportBatchRead:
    batch = await db.get(DropshipCatalogImportBatch, batch_id)
    if batch is None:
        raise NotFoundError("Import batch not found.")
    if batch.undone_at is not None:
        raise ConflictError("This import batch has already been undone.")

    entries = json.loads(batch.snapshot_json or "[]")
    prod_ids = [uuid.UUID(e["product_id"]) for e in entries if e.get("product_id")]
    prods = {
        p.id: p for p in (await db.scalars(select(Product).where(Product.id.in_(prod_ids)))).all()
    }
    for entry in entries:
        pid = uuid.UUID(entry["product_id"])
        prod = prods.get(pid)
        before = entry.get("before") or {}
        if prod is not None:
            prod.allow_dropshipping = bool(before.get("allow_dropshipping", False))
            prod.dropship_price = before.get("dropship_price")
            prod.min_sell_price = before.get("min_sell_price")
            prod.max_sell_price = before.get("max_sell_price")

    batch.undone_at = datetime.now(UTC)
    batch.undone_by = actor.id

    await audit_service.record(
        db,
        actor_id=actor.id,
        action="dropship_catalog.excel_import_undone",
        target_type="dropship_catalog_import_batch",
        target_id=batch.id,
        metadata={"filename": batch.filename, "rows_reverted": len(entries)},
    )
    await db.commit()
    return CatalogImportBatchRead(
        id=batch.id,
        filename=batch.filename,
        actor_name=actor.full_name or actor.email,
        rows_updated=batch.rows_updated,
        undone_at=batch.undone_at,
        can_undo=False,
        created_at=batch.created_at,
    )


# ---------------------------------------------------------------------------
# 5. Optional Low / Out-of-Stock Partner Notifications (Default OFF)
# ---------------------------------------------------------------------------


async def notify_partners_low_stock_if_enabled(
    db: AsyncSession,
    product: Product,
) -> int:
    """If enabled in settings, notify partners listing `product` when stock <= threshold."""
    settings_row = await _get_settings(db)
    if not settings_row.notify_partners_on_low_stock:
        return 0
    if product.quantity is None:
        return 0
    thresh = int(settings_row.low_stock_threshold)
    if product.quantity > thresh:
        return 0

    partner_ids = list(
        (
            await db.scalars(
                select(DropshipperStore.dropshipper_id)
                .distinct()
                .join(
                    DropshipperStoreProduct,
                    DropshipperStoreProduct.store_id == DropshipperStore.id,
                )
                .where(
                    DropshipperStoreProduct.product_id == product.id,
                    DropshipperStoreProduct.is_active.is_(True),
                )
            )
        ).all()
    )
    if not partner_ids:
        return 0

    users = {
        u.id: u for u in (await db.scalars(select(User).where(User.id.in_(partner_ids)))).all()
    }
    is_oos = product.quantity <= 0
    sent = 0
    for uid in partner_ids:
        u = users.get(uid)
        lang = u.preferred_language if (u and u.preferred_language in ("bn", "en")) else "bn"
        if is_oos:
            title = (
                f"স্টক শেষ: {product.title}" if lang == "bn" else f"Out of Stock: {product.title}"
            )
            msg = (
                f"আপনার স্টোরে থাকা '{product.title}' পণ্যটির স্টক শেষ হয়ে গেছে। "
                "নতুন অর্ডার সাময়িকভাবে বন্ধ থাকবে।"
                if lang == "bn"
                else f"'{product.title}' in your store is now out of stock and cannot be ordered."
            )
        else:
            title = (
                f"স্টক কম: {product.title}" if lang == "bn" else f"Low Stock Alert: {product.title}"
            )
            msg = (
                f"'{product.title}' এর মাত্র {product.quantity} টি স্টক বাকি আছে।"
                if lang == "bn"
                else f"'{product.title}' has only {product.quantity} unit(s) remaining in stock."
            )
        await notification_service.create_dropshipper_notification(
            db,
            uid,
            title=title,
            message=msg,
            notif_type="dropshipper_stock_alert",
            url="/dropshipper/catalog",
            commit=False,
        )
        with contextlib.suppress(Exception):
            await realtime_hub.publish(
                f"user:{uid}",
                "notification.new",
                {"title": title, "message": msg, "type": "dropshipper_stock_alert"},
            )
        sent += 1
    return sent
