from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbSession, no_store
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models.order import Order
from app.rate_limit import limiter
from app.schemas.common import Page, page_count
from app.schemas.customer import (
    CustomerDashboardStats,
    CustomerOrderDetail,
    CustomerOrderItemSummary,
    CustomerOrderSummary,
    OrderTrackingDetail,
    PurchasedProductItem,
)
from app.schemas.customer_self_service import (
    CustomerReorderResponse,
    CustomerReturnCreateRequest,
    CustomerReturnListResponse,
    CustomerReturnPhotoUploadResponse,
    CustomerReturnRead,
    CustomerSelfCancelRequest,
    CustomerSelfCancelResponse,
)
from app.services import customer_purchased_service, customer_self_service

router = APIRouter(dependencies=[Depends(no_store)])


@router.get("/orders", response_model=Page[CustomerOrderSummary])
async def list_customer_orders(
    db: DbSession,
    user: CurrentUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> Page[CustomerOrderSummary]:
    count_stmt = select(func.count(Order.id)).where(Order.user_id == user.id)
    total = (await db.scalar(count_stmt)) or 0

    offset = (page - 1) * page_size
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    result = await db.execute(stmt)
    orders = result.scalars().all()

    items = [
        CustomerOrderSummary(
            id=order.id,
            number=order.number,
            status=order.status,
            created_at=order.created_at,
            total=order.total,
            payment_method=order.payment_method,
            items_count=sum(item.quantity for item in order.items) or len(order.items),
            courier_name=order.courier_name,
            tracking_number=order.tracking_number,
            first_item_image=order.items[0].image_src if order.items else None,
            first_item_title=order.items[0].title if order.items else None,
        )
        for order in orders
    ]

    return Page(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


@router.get("/orders/{order_number}", response_model=CustomerOrderDetail)
async def get_customer_order(
    db: DbSession,
    user: CurrentUser,
    order_number: str,
) -> CustomerOrderDetail:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.number == order_number, Order.user_id == user.id)
    )
    result = await db.execute(stmt)
    order = result.scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    return CustomerOrderDetail(
        id=order.id,
        number=order.number,
        status=order.status,
        created_at=order.created_at,
        delivered_at=order.delivered_at,
        customer_name=order.customer_name,
        phone=order.phone,
        district=order.district,
        area=order.area,
        address=order.address,
        subtotal=order.subtotal,
        shipping=order.shipping,
        total=order.total,
        coupon_discount=order.coupon_discount,
        manual_discount=order.manual_discount,
        paid_amount=order.paid_amount,
        due_amount=order.due_amount,
        payment_method=order.payment_method,
        courier_name=order.courier_name,
        tracking_number=order.tracking_number,
        items=[
            CustomerOrderItemSummary(
                title=item.title,
                slug=item.slug,
                image_src=item.image_src,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=item.line_total,
                sku=item.sku,
            )
            for item in order.items
        ],
    )


@router.get("/dashboard-summary", response_model=CustomerDashboardStats)
async def get_dashboard_summary(
    db: DbSession,
    user: CurrentUser,
) -> CustomerDashboardStats:
    return await customer_purchased_service.get_dashboard_summary(db, user)


@router.get("/purchased-products", response_model=list[PurchasedProductItem])
async def get_purchased_products(
    db: DbSession,
    user: CurrentUser,
) -> list[PurchasedProductItem]:
    return await customer_purchased_service.get_purchased_products(db, user.id)


@router.get("/orders/{order_number}/tracking", response_model=OrderTrackingDetail)
async def get_order_tracking(
    db: DbSession,
    user: CurrentUser,
    order_number: str,
) -> OrderTrackingDetail:
    return await customer_purchased_service.get_order_tracking(db, user.id, order_number)


@router.post("/orders/{order_number}/cancel", response_model=CustomerSelfCancelResponse)
@limiter.limit(settings.rate_limit_orders)
async def self_cancel_customer_order(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    order_number: str,
    payload: CustomerSelfCancelRequest,
    background: BackgroundTasks,
) -> CustomerSelfCancelResponse:
    del request
    return await customer_self_service.self_cancel_order(
        db,
        user=user,
        order_number=order_number,
        reason=payload.reason,
        background=background,
    )


@router.post("/orders/{order_number}/reorder", response_model=CustomerReorderResponse)
@limiter.limit(settings.rate_limit_cart_writes)
async def reorder_customer_order(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    order_number: str,
) -> CustomerReorderResponse:
    del request
    return await customer_self_service.reorder_past_order(
        db,
        user=user,
        order_number=order_number,
    )


@router.post("/returns/upload-photo", response_model=CustomerReturnPhotoUploadResponse)
@limiter.limit(settings.rate_limit_kyc_uploads)
async def upload_customer_return_photo(
    request: Request,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> CustomerReturnPhotoUploadResponse:
    return await customer_self_service.upload_return_photo(
        user=user,
        upload=file,
        api_base_url=str(request.base_url).rstrip("/"),
    )


@router.post(
    "/orders/{order_number}/return",
    response_model=CustomerReturnRead,
    status_code=201,
)
@limiter.limit(settings.rate_limit_orders)
async def create_customer_return_request(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    order_number: str,
    payload: CustomerReturnCreateRequest,
    background: BackgroundTasks,
) -> CustomerReturnRead:
    return await customer_self_service.create_return_request(
        db,
        user=user,
        order_number=order_number,
        payload=payload,
        background=background,
        api_base_url=str(request.base_url).rstrip("/"),
    )


@router.get("/returns", response_model=CustomerReturnListResponse)
async def list_customer_return_requests(
    request: Request,
    db: DbSession,
    user: CurrentUser,
) -> CustomerReturnListResponse:
    return await customer_self_service.list_my_return_requests(
        db,
        user=user,
        api_base_url=str(request.base_url).rstrip("/"),
    )
