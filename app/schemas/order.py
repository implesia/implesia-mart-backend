import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.order import CallStatus, OrderStatus
from app.schemas.auth import LanguageCode
from app.schemas.common import page_count
from app.schemas.inquiry import normalize_phone
from app.schemas.payment import (
    ADVANCE_PERCENTS,
    AdvanceOption,
    AnyPaymentMethod,
    OfflinePaymentMethod,
    PaymentMethod,
)
from app.schemas.pricing import QUANTITY_CEILING, Percent
from app.schemas.product import OptionChoice, SelectedOption
from app.schemas.report import ReportMoney

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_REFERENCE = re.compile(r"^[A-Za-z0-9+\-]{4,64}$")
OrderSourceName = Literal["cart", "direct"]
DeliveryZone = Literal["inside", "suburban", "outside"]
_TRACKING_LIMIT = 500
_MONEY_CAP = 2_000_000_000


def purchase_event_id(order_number: str) -> str:
    """Shared with the browser Pixel so Meta can deduplicate the Purchase."""
    return f"purchase_{order_number}"


class OrderTracking(BaseModel):
    """Optional browser context for the Purchase event. Invalid values are dropped."""

    model_config = ConfigDict(extra="ignore")

    fbp: str | None = None
    fbc: str | None = None
    event_source_url: str | None = None

    @field_validator("fbp", "fbc", "event_source_url", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text or len(text) > _TRACKING_LIMIT:
            return None
        return text


class OrderLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=QUANTITY_CEILING)
    selection: list[OptionChoice] = Field(default_factory=list, max_length=6)


class CouponQuoteRead(BaseModel):
    """The coupon on a quote. An invalid code does not fail the quote."""

    code: str
    valid: bool
    discount: int = 0
    free_delivery: bool = False
    error_code: str | None = None
    message: str | None = None


class OrderQuoteRequest(BaseModel):
    """A price check. The client never sends a price, a discount, or a fee.

    `coupon_code` is the only coupon input. A client-sent discount or total is
    rejected (unknown field), and the server computes the taka itself.
    Optional `phone` lets the quote check the per-phone limit and first-order
    rule. Order create always has a phone, so those two are always checked there.
    """

    model_config = ConfigDict(extra="forbid")

    source: OrderSourceName
    district: str = Field("", max_length=80)
    area: str = Field("", max_length=120)
    delivery_zone: DeliveryZone | None = None
    items: list[OrderLineInput] = Field(default_factory=list, max_length=12)
    coupon_code: str | None = Field(default=None, max_length=40)
    phone: str | None = Field(default=None, max_length=20)
    use_wallet: bool = False
    wallet_amount: int | None = Field(default=None, ge=0, le=_MONEY_CAP)

    @field_validator("coupon_code", "phone")
    @classmethod
    def _blank_coupon(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @model_validator(mode="after")
    def items_match_source(self) -> "OrderQuoteRequest":
        if self.source == "direct" and not self.items:
            raise ValueError("Add at least one product")
        if self.source == "cart" and self.items:
            raise ValueError("A cart order does not accept a product list")
        return self


class OrderCreate(OrderQuoteRequest):
    customer_name: str = Field(min_length=2, max_length=160)
    phone: str = Field(min_length=11, max_length=20)
    email: str = Field("", max_length=320)
    district: str = Field("", max_length=80)
    area: str = Field("", max_length=120)
    address: str = Field(min_length=8, max_length=500)
    notes: str = Field("", max_length=500)
    # "bangla_qr": pay advance_percent now by the admin's QR, the rest on delivery. The
    # amounts are always computed by the server from the order total.
    payment_method: PaymentMethod = "cod"
    advance_percent: int | None = None
    payment_reference: str = Field("", max_length=80)
    # Browser Pixel cookies and the page URL. Omitted by older clients.
    tracking: OrderTracking | None = None
    # Widget token for public checkout only. Blank is treated as missing.
    # Checked by siteverify when TURNSTILE_SECRET_KEY is set. Not stored.
    turnstile_token: str | None = Field(default=None, max_length=2048)

    @field_validator("payment_reference")
    @classmethod
    def _reference(cls, value: str) -> str:
        return re.sub(r"\s+", "", value)

    @model_validator(mode="after")
    def payment_fields(self) -> "OrderCreate":
        if self.payment_method == "cod":
            if self.advance_percent is not None or self.payment_reference:
                raise ValueError("ক্যাশ অন ডেলিভারিতে অগ্রিম বা ট্রানজেকশন আইডি লাগে না")
            return self
        if self.advance_percent not in ADVANCE_PERCENTS:
            raise ValueError("অগ্রিম ২৫%, ৫০%, ৭৫% বা ১০০% বেছে নিন")
        if not _REFERENCE.fullmatch(self.payment_reference):
            raise ValueError(
                "ট্রানজেকশন আইডি বা যে নম্বর থেকে পাঠিয়েছেন সেটি লিখুন (৪–৬৪ অক্ষর, ইংরেজি অক্ষর/সংখ্যা)"
            )
        return self

    @field_validator("customer_name", "district", "area", "address", "notes", "email")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        phone = normalize_phone(value)
        if phone is None:
            raise ValueError("Phone must be an 11-digit Bangladesh mobile number")
        return phone

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if value and not _EMAIL.fullmatch(value):
            raise ValueError("Email is invalid")
        return value

    @field_validator("tracking", mode="before")
    @classmethod
    def _tracking(cls, value: object) -> object:
        if value is None or isinstance(value, dict | OrderTracking):
            return value
        return None

    @field_validator("turnstile_token", mode="before")
    @classmethod
    def _turnstile_token(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        text = value.strip()
        return text or None


class QuoteLineRead(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    sku: str = ""
    cart_item_id: uuid.UUID | None = None
    title: str
    slug: str
    image_src: str
    unit_price: int
    quantity: int
    line_total: int
    available: bool
    max_quantity: int
    selection: list[SelectedOption] = Field(default_factory=list)
    regular_price: int = 0
    base_discount_percent: Percent = Decimal("0.00")
    quantity_discount_percent: Percent = Decimal("0.00")
    total_discount_percent: Percent = Decimal("0.00")
    unit_weight_grams: int = 0


class QuoteRead(BaseModel):
    items: list[QuoteLineRead]
    item_count: int
    subtotal: int
    shipping: int
    base_shipping: int = 0
    extra_weight_shipping: int = 0
    extra_weight_steps: int = 0
    total_weight_grams: int = 0
    total: int
    delivery_zone: DeliveryZone
    delivery_available: bool
    # Bangla QR advance choices for this total (empty when no QR is set or nothing to pay).
    # Computed from the total after a valid coupon.
    bangla_qr_options: list[AdvanceOption] = Field(default_factory=list)
    # Null when the shopper did not send a code. Invalid codes stay on this object.
    coupon: CouponQuoteRead | None = None
    wallet_balance_available: int = 0
    wallet_amount_used: int = 0
    payable_total: int = 0


class OrderItemRead(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None = None
    sku: str = ""
    title: str
    slug: str
    image_src: str
    unit_price: int
    quantity: int
    line_total: int
    unit_weight_grams: int | None = None
    selection: list[SelectedOption] = Field(default_factory=list)
    # Price snapshot from when the order was placed. None on orders placed before it existed.
    regular_price: int | None = None
    base_discount_percent: Percent | None = None
    quantity_discount_percent: Percent | None = None
    total_discount_percent: Percent | None = None


class OrderLookup(BaseModel):
    """Public status check. The number alone is not enough.

    Send the order number or the courier tracking id, plus the phone.
    Both pieces are required. Sending neither, or sending both, is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    number: str | None = Field(default=None, max_length=32)
    tracking_number: str | None = Field(default=None, max_length=120)
    phone: str = Field(min_length=11, max_length=20)

    @field_validator("number", mode="before")
    @classmethod
    def _number(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        number = re.sub(r"\s+", "", value).upper()
        if not number:
            return None
        if not re.fullmatch(r"IM-[0-9A-F]{8}", number):
            raise ValueError("Order number looks wrong")
        return number

    @field_validator("tracking_number", mode="before")
    @classmethod
    def _tracking(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        return cleaned or None

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        phone = normalize_phone(value)
        if phone is None:
            raise ValueError("Phone must be an 11-digit Bangladesh mobile number")
        return phone

    @model_validator(mode="after")
    def _one_identifier(self) -> "OrderLookup":
        if (self.number is None) == (self.tracking_number is None):
            raise ValueError("Send the order number or the tracking number, and the phone")
        return self


class PublicOrderItemRead(BaseModel):
    title: str
    slug: str
    # Lets the tracking page link to the canonical /products/{id}. None once the product is deleted.
    product_id: uuid.UUID | None = None
    image_src: str
    unit_price: int
    quantity: int
    line_total: int
    # Option labels joined with " / ". Empty when the line has no options.
    variant_label: str = ""
    selection: list[SelectedOption] = Field(default_factory=list)


class PublicTimelineEvent(BaseModel):
    """One status the customer can see, with the time we actually know.

    No actor, note, or other staff field.
    """

    status: str
    at: datetime


class PublicOrderRead(BaseModel):
    """Status, money, and tracking. No street address, area, or notes."""

    number: str
    status: str
    customer_name: str
    phone: str
    delivery_zone: DeliveryZone
    subtotal: int
    shipping: int
    total: int
    total_weight_grams: int | None = None
    # Null on orders placed with no coupon, including every order from before coupons.
    coupon_code: str | None = None
    coupon_discount: int | None = None
    courier_name: str
    tracking_number: str
    tracking_url: str | None = None
    live_events: list[dict[str, Any]] = Field(default_factory=list)
    payment_method: AnyPaymentMethod
    advance_percent: int | None = None
    advance_amount: int = 0
    # Cash still to collect. For COD this is the amount due on delivery.
    due_amount: int = 0
    items: list[PublicOrderItemRead]
    # Known status times only. Older orders may have just the placed event.
    timeline: list[PublicTimelineEvent] = Field(default_factory=list)
    created_at: datetime


class OrderPartnerSummary(BaseModel):
    """Compact dropshipping partner summary for admin order ops (1-click call/profile)."""

    profile_id: uuid.UUID
    user_id: uuid.UUID
    partner_name: str
    shop_name: str
    shop_slug: str
    partner_phone: str
    partner_plan: str = "Starter"
    partner_plan_slug: str = "starter"
    partner_status: str = "pending"
    kyc_verified: bool = False
    profile_url: str


class OrderWalletSettlement(BaseModel):
    """Per-order dropshipper wallet settlement & pricing-review status."""

    status: Literal["unsettled", "pending", "credited", "clawed_back"] = "unsettled"
    pricing_review_required: bool = False
    pricing_review_reason: str | None = None
    ledger_entry_id: uuid.UUID | None = None
    amount: int | None = None
    unlock_at: datetime | None = None
    unlocked_at: datetime | None = None
    note: str | None = None


class OrderCourierProviderStat(BaseModel):
    """Cached per-courier delivery outcome counts for a customer phone."""

    name: str
    total: int = 0
    delivered: int = 0
    cancelled: int = 0
    success_rate: float | None = None


class OrderCourierRiskSummary(BaseModel):
    """Cached cross-courier delivery ratio summary from F1 risk checks (read-only)."""

    risk_level: Literal["low", "medium", "high", "unknown"] = "unknown"
    overall_success_rate: float | None = None
    total_parcels: int = 0
    delivered_parcels: int = 0
    cancelled_parcels: int = 0
    checked_at: datetime | None = None
    stale: bool = False
    providers: list[OrderCourierProviderStat] = Field(default_factory=list)


class OrderClosureReason(BaseModel):
    """Highlighted return or cancellation reason shown above the activity timeline."""

    type: Literal["cancelled", "returned"]
    code: str = ""
    label: str
    reported_by: str | None = None
    reported_at: datetime | None = None


class OrderRead(BaseModel):
    id: uuid.UUID
    number: str
    source: OrderSourceName
    # online: checkout. offline: entered by staff. Not `source` (cart vs direct).
    origin: Literal["online", "offline"] = "online"
    status: str
    call_status: CallStatus = CallStatus.NOT_CALLED
    payment_method: AnyPaymentMethod
    payment_status: Literal["unpaid", "partial", "paid"] = "unpaid"
    advance_percent: int | None = None
    advance_amount: int = 0
    due_amount: int = 0
    payment_reference: str = ""
    anonymous: bool
    customer_name: str
    phone: str
    email: str
    district: str
    area: str
    address: str
    notes: str
    delivery_zone: DeliveryZone
    subtotal: int
    shipping: int
    total: int
    total_weight_grams: int | None = None
    coupon_code: str | None = None
    coupon_discount: int | None = None
    # Staff discount, whole taka. 0 on checkout orders. Already taken off `total`.
    manual_discount: int = 0
    paid_amount: int = 0
    wallet_amount_used: int = 0
    courier_name: str
    tracking_number: str
    printed_at: datetime | None = None
    ordered_at: datetime | None = None
    items: list[OrderItemRead]
    created_at: datetime
    customer_history: "CustomerHistory" = Field(default_factory=lambda: CustomerHistory(phone=""))
    duplicate_warning: bool = False
    activity: list["OrderActivityRead"] = Field(default_factory=list)
    # First time the order was delivered or returned. Null until that happens, and on orders
    # whose change was never recorded. Public order lookup does not include these.
    delivered_at: datetime | None = None
    returned_at: datetime | None = None
    next_statuses: list[str] = Field(default_factory=list)
    # Same string as ``number``. Present so the storefront contract can read ``order_number``.
    order_number: str
    analytics_event_id: str
    dropshipper_id: uuid.UUID | None = None
    channel: str | None = None
    fulfillment_owner: str | None = None
    partner_fulfillment_status: str | None = None
    call_to_confirm_flag: bool = False
    needs_admin_review: bool = False
    sent_to_implesia_at: datetime | None = None
    forwarded_source: str | None = None
    dropship_wholesale_total: int | None = None
    dropship_profit_amount: int | None = None
    dropship_platform_fee: int | None = None
    white_label_shop_name: str | None = None
    white_label_shop_phone: str | None = None
    white_label_logo_url: str | None = None
    partner_summary: OrderPartnerSummary | None = None
    wallet_settlement: OrderWalletSettlement | None = None
    courier_risk_summary: OrderCourierRiskSummary | None = None
    closure_reason: OrderClosureReason | None = None


class OrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus | None = None
    status_reason: str | None = Field(default=None, max_length=300)
    call_status: CallStatus | None = None
    courier_name: str | None = Field(default=None, max_length=120)
    tracking_number: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=500)
    paid_amount: int | None = Field(default=None, ge=0, le=_MONEY_CAP)
    payment_reference: str | None = Field(default=None, max_length=80)
    notify_customer: bool = True
    # Omitted or null: render the notification in the customer's saved language.
    notification_language: LanguageCode | None = None

    @model_validator(mode="after")
    def at_least_one(self) -> "OrderUpdate":
        if (
            self.status is None
            and self.call_status is None
            and self.courier_name is None
            and self.tracking_number is None
            and self.notes is None
            and self.paid_amount is None
            and self.payment_reference is None
        ):
            raise ValueError("Nothing to update")
        return self

    @field_validator("courier_name", "tracking_number", "notes", "status_reason")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @field_validator("payment_reference")
    @classmethod
    def _strip_payment_reference(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = re.sub(r"\s+", "", value)
        if cleaned and not _REFERENCE.fullmatch(cleaned):
            raise ValueError("Payment reference must be 4–64 letters, digits, + or -")
        return cleaned


class OrderPaymentCreate(BaseModel):
    """Record an additional payment collected against an order (due/partial offline or COD)."""

    model_config = ConfigDict(extra="forbid")

    amount: int = Field(gt=0, le=_MONEY_CAP)
    payment_method: AnyPaymentMethod | None = None
    payment_reference: str = Field("", max_length=80)
    note: str = Field("", max_length=200)

    @field_validator("payment_reference")
    @classmethod
    def _reference(cls, value: str) -> str:
        cleaned = re.sub(r"\s+", "", value)
        if cleaned and not _REFERENCE.fullmatch(cleaned):
            raise ValueError("Payment reference must be 4–64 letters, digits, + or -")
        return cleaned

    @field_validator("note")
    @classmethod
    def _note(cls, value: str) -> str:
        return value.strip()


class AdminOrderMetrics(BaseModel):
    orders: int
    new: int
    confirmed: int
    packed: int = 0
    shipped: int
    delivered: int
    cancelled: int
    returned: int
    in_transit: int
    revenue: int


class StatusCounts(BaseModel):
    new: int = 0
    confirmed: int = 0
    packed: int = 0
    shipped: int = 0
    delivered: int = 0
    cancelled: int = 0
    returned: int = 0


class AdminOrderQuery(BaseModel):
    q: str | None = Field(default=None, max_length=80)
    status: OrderStatus | None = None
    origin: Literal["online", "offline"] | None = None
    channel: Literal["retail", "dropship"] | None = None
    shop: str | None = Field(default=None, max_length=120)
    partner_status: Literal["pending_partner", "sent_to_implesia", "self_fulfilled"] | None = None
    payment_method: AnyPaymentMethod | None = None
    payment_status: Literal["unpaid", "partial", "paid"] | None = None
    call_status: CallStatus | None = None
    courier: str | None = Field(default=None, max_length=120)
    date_from: date | None = None
    date_to: date | None = None
    scope: Literal["all", "transit"] = "all"
    sort: Literal["newest", "oldest", "high", "low"] = "newest"
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(10, ge=1, le=50)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @field_validator("courier")
    @classmethod
    def _courier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _dates(self) -> "AdminOrderQuery":
        if self.date_from is not None and self.date_to is not None:
            if self.date_from > self.date_to:
                raise ValueError("date_from is after date_to")
            if (self.date_to - self.date_from).days > 366:
                raise ValueError("Date range is longer than 366 days")
        return self


class AdminOrderList(BaseModel):
    items: list[OrderRead]
    total: int
    page: int
    page_size: int
    pages: int
    metrics: AdminOrderMetrics
    # Counts for the current filters, ignoring the status filter so the tabs stay filled.
    status_counts: StatusCounts = Field(default_factory=StatusCounts)


def order_page_count(total: int, page_size: int) -> int:
    return page_count(total, page_size)


class NewOrderQuery(BaseModel):
    """Cursor for the staff new-order feed. This is not a page of the order list."""

    since: datetime | None = None
    limit: int = Field(20, ge=1, le=50)

    @field_validator("since")
    @classmethod
    def _since_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class NewOrderItem(BaseModel):
    id: uuid.UUID
    number: str
    customer_name: str
    total: int
    payment_method: AnyPaymentMethod
    created_at: datetime


class NewOrderFeed(BaseModel):
    now: datetime
    items: list[NewOrderItem]


class CustomerHistory(BaseModel):
    phone: str
    total_orders: int = 0
    delivered: int = 0
    # Returned plus cancelled. One number, as the fraud screen asks for both together.
    returned_cancelled: int = 0


class OrderActivityRead(BaseModel):
    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_name: str | None = None
    action: str
    summary: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AdminOrderLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=QUANTITY_CEILING)
    selection: list[OptionChoice] = Field(default_factory=list, max_length=6)
    # Omitted: the server uses the current selling price, including quantity tiers.
    # Set: this whole-taka unit price is charged and line_total is price × quantity.
    unit_price: int | None = Field(default=None, ge=0, le=_MONEY_CAP)


class OfflineOrderCreate(BaseModel):
    """An order typed by staff. Totals are computed on the server."""

    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(min_length=2, max_length=160)
    phone: str = Field(min_length=11, max_length=20)
    email: str = Field("", max_length=320)
    district: str = Field(min_length=2, max_length=80)
    area: str = Field(min_length=2, max_length=120)
    address: str = Field(min_length=8, max_length=500)
    notes: str = Field("", max_length=500)
    items: list[AdminOrderLineInput] = Field(min_length=1, max_length=12)
    manual_discount: int = Field(0, ge=0, le=_MONEY_CAP)
    # Omitted: the delivery-zone fee. Set: this whole-taka charge, including 0.
    delivery_charge: int | None = Field(default=None, ge=0, le=_MONEY_CAP)
    payment_method: OfflinePaymentMethod
    paid_amount: int = Field(ge=0, le=_MONEY_CAP)
    payment_reference: str = Field("", max_length=80)
    order_date: date | None = None
    initial_status: Literal["new", "confirmed", "delivered"] = "new"
    mark_delivered: bool = False

    @field_validator("payment_reference")
    @classmethod
    def _reference(cls, value: str) -> str:
        return re.sub(r"\s+", "", value)

    @field_validator("customer_name", "district", "area", "address", "notes", "email")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        phone = normalize_phone(value)
        if phone is None:
            raise ValueError("Phone must be an 11-digit Bangladesh mobile number")
        return phone

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if value and not _EMAIL.fullmatch(value):
            raise ValueError("Email is invalid")
        return value

    @model_validator(mode="after")
    def _reference_shape(self) -> "OfflineOrderCreate":
        if self.payment_reference and not _REFERENCE.fullmatch(self.payment_reference):
            raise ValueError("Payment reference must be 4–64 letters, digits, + or -")
        if self.mark_delivered:
            if self.initial_status == "confirmed":
                raise ValueError("Cannot set mark_delivered=true with initial_status='confirmed'")
            self.initial_status = "delivered"
        return self


class OrderItemsUpdate(BaseModel):
    """Replace the lines of an order that is still new. Totals are recomputed."""

    model_config = ConfigDict(extra="forbid")

    items: list[AdminOrderLineInput] = Field(min_length=1, max_length=12)
    manual_discount: int | None = Field(default=None, ge=0, le=_MONEY_CAP)
    delivery_charge: int | None = Field(default=None, ge=0, le=_MONEY_CAP)


class OrderIdList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _unique(self) -> "OrderIdList":
        self.ids = list(dict.fromkeys(self.ids))
        return self


class BulkStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus
    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    notify_customer: bool = True
    notification_language: LanguageCode | None = None

    @model_validator(mode="after")
    def _unique(self) -> "BulkStatusRequest":
        self.ids = list(dict.fromkeys(self.ids))
        return self


class BulkStatusItem(BaseModel):
    id: uuid.UUID
    ok: bool
    status: str | None = None
    error: str | None = None


class BulkStatusResult(BaseModel):
    results: list[BulkStatusItem]


class PrintedResult(BaseModel):
    printed: list[uuid.UUID]
    missing: list[uuid.UUID]


class PrintLine(BaseModel):
    # Product name, as snapshotted on the line (`title`).
    title: str
    # Option labels joined with " / ". Empty when the line has no options.
    variant_label: str = ""
    sku: str
    # First 8 hex characters of the product UUID. Empty when the product was deleted.
    product_id_short: str = ""
    quantity: int
    unit_price: int
    line_total: int
    selection: list[SelectedOption] = Field(default_factory=list)


class PrintOrder(BaseModel):
    id: uuid.UUID
    # INV- plus the order number's hex body. Derived. Not a separate sequence.
    invoice_id: str
    number: str
    # Same string as `number`.
    order_number: str
    status: str
    origin: Literal["online", "offline"]
    ordered_at: datetime | None
    created_at: datetime
    # Order date in Asia/Dhaka plus the zone's day count. Not stored on the order.
    estimated_delivery_date: date
    customer_name: str
    phone: str
    # Empty when the order has no email.
    email: str = ""
    district: str
    area: str
    address: str
    # address, area, district, skipping blanks.
    full_address: str
    notes: str
    courier_name: str
    tracking_number: str
    tracking_url: str | None = None
    live_events: list[dict[str, Any]] = Field(default_factory=list)
    payment_method: AnyPaymentMethod
    payment_status: Literal["unpaid", "partial", "paid"]
    subtotal: int
    manual_discount: int
    coupon_discount: int | None
    shipping: int
    total: int
    paid_amount: int
    due_amount: int
    items: list[PrintLine]
    dropshipper_id: uuid.UUID | None = None
    white_label_shop_name: str | None = None
    white_label_shop_phone: str | None = None
    white_label_logo_url: str | None = None
    white_label_shop_address: str | None = None
    white_label_store_slug: str | None = None
    hide_powered_by: bool = False
    tracking_page_url: str | None = None


class PrintData(BaseModel):
    orders: list[PrintOrder]
    missing: list[uuid.UUID]


class PeriodTotals(BaseModel):
    orders: int
    revenue: int


class OriginSplit(BaseModel):
    origin: Literal["online", "offline"]
    orders: int
    revenue: int


class OverviewOrder(BaseModel):
    id: uuid.UUID
    number: str
    status: str
    origin: Literal["online", "offline"]
    total: int
    customer_name: str
    phone: str
    created_at: datetime
    ordered_at: datetime | None


class OrderOverview(BaseModel):
    timezone: Literal["Asia/Dhaka"] = "Asia/Dhaka"
    today: PeriodTotals
    week: PeriodTotals
    month: PeriodTotals
    pending_confirm: int
    ready_to_pack: int
    shipped: int
    return_rate_percent: ReportMoney | None
    cancel_rate_percent: ReportMoney | None
    origins: list[OriginSplit]
    status_counts: StatusCounts
    recent: list[OverviewOrder]


class CustomerMatch(BaseModel):
    phone: str
    customer_name: str
    email: str
    district: str
    area: str
    address: str
    orders: int
    last_ordered_at: datetime


class CustomerSearchQuery(BaseModel):
    q: str = Field(min_length=2, max_length=80)


class CustomerSearch(BaseModel):
    items: list[CustomerMatch]


class OrderStockRestoreItem(BaseModel):
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None
    title: str
    quantity: int


class OrderDeleteImpact(BaseModel):
    order_number: str
    status: str
    origin: str
    total: int
    paid_amount: int
    due_amount: int
    inventory_held: bool
    stock_restore_items: list[OrderStockRestoreItem]
    stock_movements_count: int
    coupon_redemption_code: str | None = None
    reviews_count: int
    notifications_count: int
    report_impact_warning: str
    can_delete: bool = True
    delete_blocked_reason: str | None = None


class OrderDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool
    reconcile_stock: bool = True
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Reason must be at least 3 characters")
        return cleaned


class OrderDeleteResult(BaseModel):
    deleted_order_number: str
    stock_restored_units: int
    coupon_released: bool
    reports_synced: bool = True


OrderRead.model_rebuild()
