from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import CurrentUser, DbSession, no_store
from app.schemas.customer_wishlist_wallet import (
    CustomerWalletRead,
    WishlistCheckRequest,
    WishlistCheckResponse,
    WishlistItemInput,
    WishlistItemRead,
    WishlistListResponse,
    WishlistToggleResponse,
)
from app.services import customer_wallet_service, customer_wishlist_service

router = APIRouter(dependencies=[Depends(no_store)])


# ---------------------------------------------------------------------------
# Customer Wishlist
# ---------------------------------------------------------------------------


@router.get("/wishlist", response_model=WishlistListResponse)
async def list_my_wishlist(
    db: DbSession, customer: CurrentUser
) -> WishlistListResponse:
    return await customer_wishlist_service.list_wishlist(db, customer.id)


@router.post("/wishlist", response_model=WishlistItemRead, status_code=status.HTTP_201_CREATED)
async def add_to_my_wishlist(
    db: DbSession, customer: CurrentUser, payload: WishlistItemInput
) -> WishlistItemRead:
    return await customer_wishlist_service.add_wishlist_item(db, customer.id, payload)


@router.delete("/wishlist/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_from_my_wishlist(
    item_id: UUID, db: DbSession, customer: CurrentUser
) -> Response:
    await customer_wishlist_service.remove_wishlist_item(db, customer.id, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/wishlist/toggle", response_model=WishlistToggleResponse)
async def toggle_my_wishlist(
    db: DbSession, customer: CurrentUser, payload: WishlistItemInput
) -> WishlistToggleResponse:
    return await customer_wishlist_service.toggle_wishlist_item(db, customer.id, payload)


@router.post("/wishlist/check", response_model=WishlistCheckResponse)
async def check_my_wishlist(
    db: DbSession, customer: CurrentUser, payload: WishlistCheckRequest
) -> WishlistCheckResponse:
    return await customer_wishlist_service.check_wishlist_products(
        db, customer.id, payload.product_ids
    )


# ---------------------------------------------------------------------------
# Customer Wallet
# ---------------------------------------------------------------------------


@router.get("/wallet", response_model=CustomerWalletRead)
async def read_my_wallet(
    db: DbSession,
    customer: CurrentUser,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> CustomerWalletRead:
    return await customer_wallet_service.get_customer_wallet(
        db, customer.id, page=page, page_size=page_size
    )
