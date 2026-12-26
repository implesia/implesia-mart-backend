import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, Request, UploadFile, status

from app.api.deps import CurrentUser, DbSession, client_ip, no_store
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.rate_limit import (
    customer_login_account_key,
    limiter,
    password_reset_identifier_key,
    refresh_account_key,
)
from app.schemas.auth import (
    LanguagePreferencesRead,
    LanguagePreferencesUpdate,
    RefreshRequest,
    TokenPair,
    WSTicketResponse,
)
from app.schemas.cart import CartRead
from app.schemas.common import Message
from app.schemas.customer import (
    CartMergeRequest,
    CustomerAddressCreate,
    CustomerAddressList,
    CustomerAddressRead,
    CustomerAddressUpdate,
    CustomerLoginRequest,
    CustomerPasswordChangeRequest,
    CustomerProfileRead,
    CustomerProfileUpdate,
    CustomerRegisterRequest,
    EmailVerificationSendResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    NotificationDetailRead,
    NotificationListResponse,
    NotificationRead,
    NotificationReadStateUpdate,
    ResetPasswordRequest,
    ResetTokenValidationResponse,
    VerifyEmailRequest,
)
from app.services import (
    auth_token_service,
    cart_service,
    customer_address_service,
    customer_auth_service,
    delivery_service,
    image_storage,
    notification_service,
    pricing_service,
    refresh_token_service,
    turnstile,
    user_service,
)
from app.services.cart_service import Shopper
from app.services.ws_manager import ws_manager

router = APIRouter(dependencies=[Depends(no_store)])


@router.post("/ws-ticket", response_model=WSTicketResponse)
async def issue_customer_ws_ticket(user: CurrentUser) -> WSTicketResponse:
    """Issue a 30-second single-use WebSocket ticket for an authenticated customer."""
    return await ws_manager.issue_customer_ticket(user)


@router.post("/auth/register", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_register)
async def register(
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    payload: CustomerRegisterRequest,
) -> TokenPair:
    from app.services import turnstile

    await turnstile.verify_checkout(request, payload.turnstile_token)
    user = await customer_auth_service.register_customer(db, payload)
    if user.email:
        await auth_token_service.request_email_verification(
            db,
            background,
            user=user,
            requested_ip=client_ip(request),
        )
    return await refresh_token_service.issue_session(db, user)


@router.post("/auth/login", response_model=TokenPair)
@limiter.limit(settings.rate_limit_login_ip)
@limiter.limit(settings.rate_limit_login_account, key_func=customer_login_account_key)
async def login(
    request: Request,
    db: DbSession,
    payload: CustomerLoginRequest,
) -> TokenPair:
    del request
    user = await customer_auth_service.authenticate_customer(
        db, payload.identifier, payload.password
    )
    return await refresh_token_service.issue_session(db, user)


@router.post("/auth/refresh", response_model=TokenPair)
@limiter.limit(settings.rate_limit_refresh_ip)
@limiter.limit(settings.rate_limit_refresh_account, key_func=refresh_account_key)
async def refresh(
    request: Request,
    db: DbSession,
    payload: RefreshRequest,
) -> TokenPair:
    del request
    return await refresh_token_service.rotate_session(db, payload.refresh_token)


@router.post("/auth/logout", response_model=Message)
async def logout(
    db: DbSession,
    payload: RefreshRequest,
) -> Message:
    await refresh_token_service.logout_session(db, payload.refresh_token)
    return Message(message="Signed out")


@router.post("/auth/forgot-password", response_model=ForgotPasswordResponse)
@limiter.limit(settings.rate_limit_password_reset_ip)
@limiter.limit(
    settings.rate_limit_password_reset_identifier,
    key_func=password_reset_identifier_key,
)
async def forgot_password(
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    payload: ForgotPasswordRequest,
) -> ForgotPasswordResponse:
    """Request a password reset email. Always returns the same generic response."""
    await turnstile.verify_checkout(request, payload.turnstile_token)
    message = await auth_token_service.request_password_reset(
        db,
        background,
        identifier=payload.identifier,
        requested_ip=client_ip(request),
    )
    return ForgotPasswordResponse(message=message)


@router.get("/auth/reset-password/validate", response_model=ResetTokenValidationResponse)
async def validate_reset_token(
    db: DbSession,
    token: str = Query(..., min_length=1, max_length=256),
) -> ResetTokenValidationResponse:
    valid, expires_at = await auth_token_service.validate_password_reset_token(db, token)
    return ResetTokenValidationResponse(valid=valid, expires_at=expires_at)


@router.post("/auth/reset-password", response_model=Message)
@limiter.limit(settings.rate_limit_password_reset_ip)
async def reset_password(
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    payload: ResetPasswordRequest,
) -> Message:
    del request
    await auth_token_service.reset_password_with_token(
        db,
        background,
        raw_token=payload.token,
        new_password=payload.new_password,
    )
    return Message(message="Password has been reset. Please sign in again.")


@router.post("/email/send-verification", response_model=EmailVerificationSendResponse)
@limiter.limit(settings.rate_limit_email_verify)
async def send_email_verification(
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    user: CurrentUser,
) -> EmailVerificationSendResponse:
    sent = await auth_token_service.request_email_verification(
        db,
        background,
        user=user,
        requested_ip=client_ip(request),
    )
    if not sent:
        return EmailVerificationSendResponse(
            sent=False,
            already_verified=True,
            message="Email is already verified.",
        )
    return EmailVerificationSendResponse(
        sent=True,
        already_verified=False,
        message="Verification link sent to your email.",
    )


@router.post("/auth/verify-email", response_model=Message)
async def verify_email(
    db: DbSession,
    payload: VerifyEmailRequest,
) -> Message:
    await auth_token_service.verify_email_with_token(db, raw_token=payload.token)
    return Message(message="Email address verified.")


@router.get("/preferences", response_model=LanguagePreferencesRead)
async def read_customer_preferences(user: CurrentUser) -> LanguagePreferencesRead:
    return LanguagePreferencesRead.model_validate(user)


@router.patch("/preferences", response_model=LanguagePreferencesRead)
async def update_customer_preferences(
    db: DbSession,
    user: CurrentUser,
    payload: LanguagePreferencesUpdate,
) -> LanguagePreferencesRead:
    updated = await user_service.update_language_preferences(db, user, payload)
    return LanguagePreferencesRead.model_validate(updated)


@router.get("/profile", response_model=CustomerProfileRead)
async def read_profile(
    user: CurrentUser,
) -> CustomerProfileRead:
    return CustomerProfileRead.model_validate(user)


@router.patch("/profile", response_model=CustomerProfileRead)
async def update_profile(
    db: DbSession,
    user: CurrentUser,
    payload: CustomerProfileUpdate,
) -> CustomerProfileRead:
    updated = await customer_auth_service.update_profile(db, user, payload)
    return CustomerProfileRead.model_validate(updated)


@router.post("/change-password", response_model=Message, status_code=status.HTTP_200_OK)
async def change_password(
    db: DbSession,
    user: CurrentUser,
    payload: CustomerPasswordChangeRequest,
) -> Message:
    await customer_auth_service.change_password(
        db, user, payload.current_password, payload.new_password
    )
    return Message(message="Password updated")


@router.post("/profile/avatar", response_model=CustomerProfileRead)
async def upload_avatar(
    db: DbSession,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> CustomerProfileRead:
    image_bytes = await image_storage.read_image(file)
    url = image_storage.store_image(image_bytes, folder="avatars")
    updated = await customer_auth_service.set_avatar(db, user, url)
    return CustomerProfileRead.model_validate(updated)


@router.delete("/profile/avatar", response_model=CustomerProfileRead)
async def delete_avatar(
    db: DbSession,
    user: CurrentUser,
) -> CustomerProfileRead:
    updated = await customer_auth_service.remove_avatar(db, user)
    return CustomerProfileRead.model_validate(updated)


@router.post("/cart/merge", response_model=CartRead)
async def merge_cart(
    db: DbSession,
    user: CurrentUser,
    payload: CartMergeRequest,
) -> CartRead:
    shopper = Shopper(user=user, guest_token=payload.guest_token)
    cart, _ = await cart_service._open(db, shopper, create=True)
    fees = await delivery_service.fees(db)
    rules = await pricing_service.store_rules(db)
    assert cart is not None
    return cart_service._read(cart, None, fees, rules)


@router.get("/notifications", response_model=NotificationListResponse)
async def list_notifications(
    db: DbSession,
    user: CurrentUser,
    limit: int = Query(50, ge=1, le=100),
) -> NotificationListResponse:
    items, unread_count = await notification_service.get_user_notifications(
        db, user.id, limit=limit
    )
    return NotificationListResponse(
        items=[NotificationRead.model_validate(n) for n in items],
        unread_count=unread_count,
    )


@router.get("/notifications/{notification_id}", response_model=NotificationDetailRead)
async def get_notification_detail(
    db: DbSession,
    user: CurrentUser,
    notification_id: uuid.UUID,
) -> NotificationDetailRead:
    found = await notification_service.get_notification_detail(db, notification_id, user.id)
    if found is None:
        raise NotFoundError("Notification not found")
    notif, order = found
    return NotificationDetailRead(
        id=notif.id,
        user_id=notif.user_id,
        order_id=notif.order_id,
        type=notif.type,
        title=notif.title,
        message=notif.message,
        is_read=notif.is_read,
        language=notif.language,
        action_url=notif.action_url,
        created_at=notif.created_at,
        updated_at=notif.updated_at,
        order_number=order.number if order else None,
        order_status=order.status if order else None,
        courier_name=(order.courier_name or None) if order else None,
        tracking_number=(order.tracking_number or None) if order else None,
    )


@router.patch("/notifications/{notification_id}", response_model=NotificationRead)
async def update_notification_read_state(
    db: DbSession,
    user: CurrentUser,
    notification_id: uuid.UUID,
    payload: NotificationReadStateUpdate,
) -> NotificationRead:
    updated = await notification_service.set_read_state(
        db, notification_id, user.id, is_read=payload.is_read
    )
    if updated is None:
        raise NotFoundError("Notification not found")
    return NotificationRead.model_validate(updated)


@router.patch("/notifications/{notification_id}/read", response_model=Message)
async def mark_notification_read(
    db: DbSession,
    user: CurrentUser,
    notification_id: uuid.UUID,
) -> Message:
    ok = await notification_service.mark_read(db, notification_id, user.id)
    if not ok:
        raise NotFoundError("Notification not found")
    return Message(message="Notification marked as read")


@router.patch("/notifications/{notification_id}/unread", response_model=Message)
async def mark_notification_unread(
    db: DbSession,
    user: CurrentUser,
    notification_id: uuid.UUID,
) -> Message:
    ok = await notification_service.mark_unread(db, notification_id, user.id)
    if not ok:
        raise NotFoundError("Notification not found")
    return Message(message="Notification marked as unread")


@router.post("/notifications/mark-all-read", response_model=Message)
async def mark_all_notifications_read(
    db: DbSession,
    user: CurrentUser,
) -> Message:
    count = await notification_service.mark_all_read(db, user.id)
    return Message(message=f"{count} notifications marked as read")


@router.get("/addresses", response_model=CustomerAddressList)
async def list_customer_addresses(
    db: DbSession,
    user: CurrentUser,
) -> CustomerAddressList:
    return await customer_address_service.list_addresses(db, user)


@router.post("/addresses", response_model=CustomerAddressRead, status_code=status.HTTP_201_CREATED)
async def create_customer_address(
    db: DbSession,
    user: CurrentUser,
    payload: CustomerAddressCreate,
) -> CustomerAddressRead:
    return await customer_address_service.create_address(db, user, payload)


@router.patch("/addresses/{address_id}", response_model=CustomerAddressRead)
async def update_customer_address(
    db: DbSession,
    user: CurrentUser,
    address_id: uuid.UUID,
    payload: CustomerAddressUpdate,
) -> CustomerAddressRead:
    return await customer_address_service.update_address(db, user, address_id, payload)


@router.post("/addresses/{address_id}/default", response_model=CustomerAddressRead)
async def set_default_customer_address(
    db: DbSession,
    user: CurrentUser,
    address_id: uuid.UUID,
) -> CustomerAddressRead:
    return await customer_address_service.set_default_address(db, user, address_id)


@router.delete("/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_customer_address(
    db: DbSession,
    user: CurrentUser,
    address_id: uuid.UUID,
) -> None:
    await customer_address_service.delete_address(db, user, address_id)
