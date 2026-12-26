"""Pydantic schemas for Dropshipper Funnels and Storefront Newsletter Lead Capture."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.dropshipper_store import PublicStorefrontRead, PublicStoreProductRead


class FunnelHeroConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    badge: str = Field(default="", max_length=80)
    headline: str = Field(default="", max_length=200)
    subheadline: str = Field(default="", max_length=500)
    cta_text: str = Field(default="অর্ডার করুন (ক্যাশ অন ডেলিভারি)", max_length=80)
    image_url: str = Field(default="", max_length=500)
    video_url: str = Field(default="", max_length=500)


class FunnelBenefitItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=320)
    icon: str = Field(default="check_circle", max_length=40)


class FunnelReviewItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    author: str = Field(min_length=1, max_length=80)
    rating: int = Field(default=5, ge=1, le=5)
    comment: str = Field(min_length=1, max_length=500)


class FunnelFaqItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=600)


class FunnelCheckoutConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heading: str = Field(default="ক্যাশ অন ডেলিভারিতে অর্ডার করুন", max_length=140)
    cta_label: str = Field(default="অর্ডার কনফার্ম করুন", max_length=80)
    cod_badge_text: str = Field(default="পণ্য হাতে পেয়ে টাকা পরিশোধ করুন", max_length=120)
    show_notes: bool = True


class FunnelThankYouConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    headline: str = Field(default="ধন্যবাদ! আপনার অর্ডার সফলভাবে গৃহীত হয়েছে", max_length=180)
    message: str = Field(
        default="আমাদের প্রতিনিধি শীঘ্রই আপনার নম্বরে কল করে অর্ডারটি কনফার্ম করবেন।",
        max_length=500,
    )
    whatsapp_cta_label: str = Field(default="হোয়াটসঅ্যাপে যোগাযোগ করুন", max_length=80)
    continue_label: str = Field(default="স্টোরে ফিরে যান", max_length=80)


class FunnelSeoConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    meta_title: str = Field(default="", max_length=160)
    meta_description: str = Field(default="", max_length=320)
    og_image_url: str = Field(default="", max_length=500)


class FunnelConfigPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    hero: FunnelHeroConfig = Field(default_factory=FunnelHeroConfig)
    benefits: list[FunnelBenefitItem] = Field(default_factory=list, max_length=12)
    reviews: list[FunnelReviewItem] = Field(default_factory=list, max_length=12)
    faq: list[FunnelFaqItem] = Field(default_factory=list, max_length=15)
    checkout: FunnelCheckoutConfig = Field(default_factory=FunnelCheckoutConfig)
    thank_you: FunnelThankYouConfig = Field(default_factory=FunnelThankYouConfig)
    seo: FunnelSeoConfig = Field(default_factory=FunnelSeoConfig)


class FunnelCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    slug: str | None = Field(default=None, max_length=80)
    product_id: uuid.UUID | None = None
    product_source_type: Literal["implesia", "external"] = "implesia"
    status: Literal["draft", "published"] = "draft"
    config: FunnelConfigPayload = Field(default_factory=FunnelConfigPayload)


class FunnelUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=160)
    slug: str | None = Field(default=None, max_length=80)
    product_id: uuid.UUID | None = None
    product_source_type: Literal["implesia", "external"] | None = None
    status: Literal["draft", "published"] | None = None
    config: FunnelConfigPayload | None = None


class FunnelRead(BaseModel):
    id: uuid.UUID
    store_id: uuid.UUID
    dropshipper_id: uuid.UUID
    slug: str
    title: str
    status: Literal["draft", "published"]
    product_id: uuid.UUID | None
    product_source_type: Literal["implesia", "external"]
    config: FunnelConfigPayload
    public_path: str
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime


class FunnelListResponse(BaseModel):
    items: list[FunnelRead]
    total: int
    allow_landing_funnel: bool
    max_landing_pages: int | None
    remaining: int | None
    plan_slug: str
    store_slug: str


class PublicFunnelRead(BaseModel):
    funnel: FunnelRead
    store: PublicStorefrontRead
    product: PublicStoreProductRead


class StorefrontNewsletterSubscribeRequest(BaseModel):
    name: str = Field(default="", max_length=120)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    source_page: str = Field(default="/", max_length=120)

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        v = value.strip().lower()
        return v or None

    @field_validator("phone")
    @classmethod
    def _clean_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        v = value.strip()
        return v or None


class StorefrontNewsletterSubscribeResponse(BaseModel):
    subscribed: bool
    message: str


class StorefrontNewsletterSubscriberRead(BaseModel):
    id: uuid.UUID
    name: str
    email: str | None
    phone: str | None
    source_page: str
    created_at: datetime


class StorefrontNewsletterSubscriberListResponse(BaseModel):
    items: list[StorefrontNewsletterSubscriberRead]
    total: int
