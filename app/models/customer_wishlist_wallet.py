from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class CustomerWalletEntryType(StrEnum):
    CREDIT = "credit"
    DEBIT = "debit"
    ORDER_PAYMENT = "order_payment"
    REFUND = "refund"
    ADMIN_ADJUSTMENT = "admin_adjustment"


class CustomerWishlistItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Saved product (and optional variant) in an authenticated customer's wishlist."""

    __tablename__ = "customer_wishlists"
    __table_args__ = (
        Index(
            "uq_customer_wishlist_user_prod_novar",
            "user_id",
            "product_id",
            unique=True,
            sqlite_where=text("variant_id IS NULL"),
            postgresql_where=text("variant_id IS NULL"),
        ),
        Index(
            "uq_customer_wishlist_user_prod_var",
            "user_id",
            "product_id",
            "variant_id",
            unique=True,
            sqlite_where=text("variant_id IS NOT NULL"),
            postgresql_where=text("variant_id IS NOT NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("product_variants.id", ondelete="CASCADE"), index=True, nullable=True
    )


class CustomerWallet(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer store credit & refund balance (whole BDT). Balance is never negative."""

    __tablename__ = "customer_wallets"
    __table_args__ = (
        CheckConstraint("balance >= 0", name="ck_customer_wallets_balance_non_negative"),
        CheckConstraint(
            "total_credited >= 0 AND total_debited >= 0",
            name="ck_customer_wallets_totals_non_negative",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )
    balance: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    total_credited: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_debited: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )


class CustomerWalletTransaction(UUIDPrimaryKeyMixin, Base):
    """Immutable append-only ledger of every customer wallet balance movement."""

    __tablename__ = "customer_wallet_transactions"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('credit', 'debit', 'order_payment', 'refund', 'admin_adjustment')",
            name="ck_customer_wallet_tx_type",
        ),
        CheckConstraint(
            "balance_after >= 0", name="ck_customer_wallet_tx_balance_after_non_negative"
        ),
        Index("ix_customer_wallet_tx_user_created", "user_id", "created_at"),
        Index("ix_customer_wallet_tx_order_type", "order_id", "entry_type"),
    )

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customer_wallets.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="SET NULL"), index=True, nullable=True
    )
    order_number: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    actor_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
