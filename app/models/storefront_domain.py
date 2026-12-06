"""Phase 14: Business partner custom domain model (Cloudflare for SaaS)."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class CustomDomainStatus(StrEnum):
    PENDING_DNS = "pending_dns"
    VERIFYING = "verifying"
    ACTIVE = "active"
    FAILED = "failed"
    SUSPENDED = "suspended"
    REMOVED = "removed"


class CustomDomainSslStatus(StrEnum):
    PENDING = "pending"
    INITIALIZING = "initializing"
    PENDING_VALIDATION = "pending_validation"
    ACTIVE = "active"
    FAILED = "failed"


def _json_col() -> Any:
    return JSON().with_variant(JSONB(), "postgresql")


class StorefrontCustomDomain(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Custom hostname attached to a Business partner's storefront."""

    __tablename__ = "storefront_custom_domains"
    __table_args__ = (
        UniqueConstraint("hostname", name="uq_storefront_custom_domains_hostname"),
        Index("ix_storefront_custom_domains_store_id", "store_id"),
        Index("ix_storefront_custom_domains_status", "status"),
        Index("ix_storefront_custom_domains_hostname", "hostname"),
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
        nullable=False,
    )
    hostname: Mapped[str] = mapped_column(String(253), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=CustomDomainStatus.PENDING_DNS.value,
        server_default=CustomDomainStatus.PENDING_DNS.value,
    )
    provider_hostname_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ssl_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=CustomDomainSslStatus.PENDING.value,
        server_default=CustomDomainSslStatus.PENDING.value,
    )
    validation_records: Mapped[list[dict[str, Any]]] = mapped_column(
        _json_col(),
        nullable=False,
        default=list,
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    is_apex: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    suspended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
