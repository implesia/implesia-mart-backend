import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

_BD_PHONE_RE = re.compile(r"^01[3-9]\d{8}$")


def normalize_bd_phone(value: str) -> str:
    """Normalize a Bangladeshi mobile number to standard 11 digits: 01XXXXXXXXX."""
    cleaned = re.sub(r"[\s\-\(\)\.]", "", value.strip())
    if cleaned.startswith("+880"):
        cleaned = cleaned[3:]
    elif cleaned.startswith("880"):
        cleaned = cleaned[2:]
    if not _BD_PHONE_RE.match(cleaned):
        raise ValueError("Enter a valid 11-digit Bangladeshi mobile number (e.g. 01712345678)")
    return cleaned


class CustomerRegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    phone: str
    email: EmailStr | None = None
    password: str = Field(min_length=6, max_length=72)
    turnstile_token: str | None = Field(default=None, max_length=2048)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        return normalize_bd_phone(v)

    @field_validator("email", mode="before")
    @classmethod
    def clean_email(cls, v: object) -> str | None:
        if v is None:
            return None
        text = str(v).strip().lower()
        return text if text else None


class CustomerLoginRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=72)


class CustomerProfileRead(BaseModel):
    id: uuid.UUID
    full_name: str
    phone: str | None = None
    email: str | None = None
    email_verified_at: datetime | None = None
    district: str | None = None
    area: str | None = None
    address: str | None = None
    avatar_url: str | None = None
    preferred_language: Literal["bn", "en"] | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CustomerProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    phone: str | None = None
    email: EmailStr | None = None
    district: str | None = Field(default=None, max_length=80)
    area: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    avatar_url: str | None = Field(default=None, max_length=500)

    @field_validator("phone")
    @classmethod
    def validate_phone_if_provided(cls, v: str | None) -> str | None:
        if v is None or not str(v).strip():
            return None
        return normalize_bd_phone(str(v))

    @field_validator("email", mode="before")
    @classmethod
    def clean_email_if_provided(cls, v: object) -> str | None:
        if v is None:
            return None
        text = str(v).strip().lower()
        return text if text else None

    @field_validator("district", "area", "address", mode="before")
    @classmethod
    def clean_optional_text(cls, v: object) -> object:
        if v is None:
            return None
        if isinstance(v, str):
            text = v.strip()
            return text if text else None
        return v


class CustomerPasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=6, max_length=72)


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=320)
    turnstile_token: str | None = Field(default=None, max_length=2048)

    @field_validator("identifier")
    @classmethod
    def _clean_identifier(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 3:
            raise ValueError("Enter a valid phone number or email address")
        return cleaned


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetTokenValidationResponse(BaseModel):
    valid: bool
    expires_at: datetime | None = None


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=20, max_length=256)
    new_password: str = Field(min_length=6, max_length=72)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=20, max_length=256)


class EmailVerificationSendResponse(BaseModel):
    sent: bool
    already_verified: bool = False
    message: str


class CustomerOrderItemSummary(BaseModel):
    title: str
    slug: str
    image_src: str
    unit_price: int
    quantity: int
    line_total: int
    sku: str

    model_config = ConfigDict(from_attributes=True)


class CustomerOrderSummary(BaseModel):
    id: uuid.UUID
    number: str
    status: str
    created_at: datetime
    total: int
    payment_method: str
    items_count: int
    courier_name: str
    tracking_number: str
    first_item_image: str | None = None
    first_item_title: str | None = None

    model_config = ConfigDict(from_attributes=True)


class CustomerOrderDetail(BaseModel):
    id: uuid.UUID
    number: str
    status: str
    created_at: datetime
    delivered_at: datetime | None = None
    customer_name: str
    phone: str
    district: str
    area: str
    address: str
    subtotal: int
    shipping: int
    total: int
    coupon_discount: int | None = None
    manual_discount: int = 0
    paid_amount: int = 0
    due_amount: int | None = None
    payment_method: str
    courier_name: str
    tracking_number: str
    items: list[CustomerOrderItemSummary]

    model_config = ConfigDict(from_attributes=True)


class CustomerDashboardStats(BaseModel):
    total_orders: int
    active_orders: int
    delivered_orders: int = 0
    cancelled_orders: int = 0
    total_products_purchased: int = 0
    unread_notifications: int = 0
    total_spent: int
    customer_name: str
    phone: str | None = None
    email: str | None = None
    email_verified_at: datetime | None = None


class NotificationRead(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    order_id: uuid.UUID | None = None
    type: str
    title: str
    message: str
    is_read: bool
    language: str
    action_url: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NotificationDetailRead(NotificationRead):
    order_number: str | None = None
    order_status: str | None = None
    courier_name: str | None = None
    tracking_number: str | None = None


class NotificationReadStateUpdate(BaseModel):
    is_read: bool


class NotificationListResponse(BaseModel):
    items: list[NotificationRead]
    unread_count: int


class MarkNotificationReadRequest(BaseModel):
    notification_id: uuid.UUID | None = None


class PurchasedProductItem(BaseModel):
    product_id: uuid.UUID
    title: str
    slug: str
    image_url: str | None = None
    price: int
    quantity: int = 1
    line_total: int = 0
    purchased_at: datetime
    order_number: str
    order_status: str = ""
    payment_method: str
    paid_amount: int = 0
    due_amount: int = 0
    payment_status: str = "cod_due"
    can_review: bool


class TrackingTimelineStep(BaseModel):
    status: str
    label: str
    description: str
    timestamp: datetime | None = None
    completed: bool


class OrderTrackingDetail(BaseModel):
    order_number: str
    status: str
    courier_name: str
    tracking_number: str
    tracking_url: str | None = None
    live_events: list[dict[str, Any]] = Field(default_factory=list)
    timeline: list[TrackingTimelineStep]


class CartMergeRequest(BaseModel):
    guest_token: str


class CustomerAddressCreate(BaseModel):
    label: str = Field(default="Home", min_length=1, max_length=40)
    recipient_name: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=32)
    district: str = Field(min_length=1, max_length=80)
    area: str = Field(default="", max_length=120)
    address: str = Field(min_length=3, max_length=500)
    is_default: bool = False

    @field_validator("label", "recipient_name", "phone", "district", "area", "address")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class CustomerAddressUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=40)
    recipient_name: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    district: str | None = Field(default=None, min_length=1, max_length=80)
    area: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, min_length=3, max_length=500)
    is_default: bool | None = None

    @field_validator("label", "recipient_name", "phone", "district", "area", "address")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class CustomerAddressRead(BaseModel):
    id: uuid.UUID
    label: str
    recipient_name: str
    phone: str
    district: str
    area: str
    address: str
    is_default: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CustomerAddressList(BaseModel):
    items: list[CustomerAddressRead]
