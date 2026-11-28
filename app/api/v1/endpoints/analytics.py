"""Public lightweight Meta Conversions API funnel relay (`/api/v1/analytics/capi-event`).

Accepts ViewContent, AddToCart, and InitiateCheckout events from the storefront with
the exact `event_id` fired to the browser Pixel (`fbq`) so Meta Events Manager
deduplicates Browser + Server events (`Multiple`) and receives high `fbc`/`fbp`/IP coverage.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.rate_limit import limiter
from app.services import meta_capi

router = APIRouter()


class MetaCapiFunnelEventRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_name: Literal["ViewContent", "AddToCart", "InitiateCheckout"]
    event_id: str = Field(min_length=4, max_length=128)
    event_source_url: str | None = Field(default=None, max_length=1000)
    fbc: str | None = Field(default=None, max_length=255)
    fbp: str | None = Field(default=None, max_length=255)
    content_ids: list[str] = Field(default_factory=list, max_length=50)
    value: float | None = Field(default=None, ge=0, le=100_000_000)
    num_items: int | None = Field(default=None, ge=0, le=10_000)
    email: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    customer_name: str | None = Field(default=None, max_length=120)

    @field_validator("event_source_url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            return None
        return cleaned


class MetaCapiFunnelEventResponse(BaseModel):
    accepted: bool = True


@router.post(
    "/capi-event",
    response_model=MetaCapiFunnelEventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("60/minute")
async def relay_meta_capi_event(
    request: Request,
    payload: MetaCapiFunnelEventRequest,
    background: BackgroundTasks,
) -> MetaCapiFunnelEventResponse:
    """Queue a funnel CAPI event in the background; always responds 202 immediately."""
    if meta_capi.enabled():
        meta_capi.schedule_funnel_event(
            background,
            event_name=payload.event_name,
            event_id=payload.event_id,
            event_source_url=payload.event_source_url,
            fbc=payload.fbc,
            fbp=payload.fbp,
            client_ip=meta_capi.client_ip_address(request),
            user_agent=meta_capi.client_user_agent(request),
            content_ids=payload.content_ids,
            value=payload.value,
            num_items=payload.num_items,
            email=payload.email,
            phone=payload.phone,
            customer_name=payload.customer_name,
        )
    return MetaCapiFunnelEventResponse(accepted=True)
