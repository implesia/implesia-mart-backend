"""Add customer_wishlists, customer_wallets, customer_wallet_transactions tables
and orders.wallet_amount_used column.

Revision ID: 0171
Revises: 0170
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0171"
down_revision = "0170"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_wishlists",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "product_id",
            sa.Uuid(),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "variant_id",
            sa.Uuid(),
            sa.ForeignKey("product_variants.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_customer_wishlists_user_id", "customer_wishlists", ["user_id"])
    op.create_index("ix_customer_wishlists_product_id", "customer_wishlists", ["product_id"])
    op.create_index(
        "uq_customer_wishlist_user_prod_novar",
        "customer_wishlists",
        ["user_id", "product_id"],
        unique=True,
        sqlite_where=sa.text("variant_id IS NULL"),
        postgresql_where=sa.text("variant_id IS NULL"),
    )
    op.create_index(
        "uq_customer_wishlist_user_prod_var",
        "customer_wishlists",
        ["user_id", "product_id", "variant_id"],
        unique=True,
        sqlite_where=sa.text("variant_id IS NOT NULL"),
        postgresql_where=sa.text("variant_id IS NOT NULL"),
    )

    op.create_table(
        "customer_wallets",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("balance", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_credited", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_debited", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("balance >= 0", name="ck_customer_wallets_balance_non_negative"),
        sa.CheckConstraint(
            "total_credited >= 0 AND total_debited >= 0",
            name="ck_customer_wallets_totals_non_negative",
        ),
    )
    op.create_index("ix_customer_wallets_user_id", "customer_wallets", ["user_id"], unique=True)

    op.create_table(
        "customer_wallet_transactions",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "wallet_id",
            sa.Uuid(),
            sa.ForeignKey("customer_wallets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column(
            "order_id",
            sa.Uuid(),
            sa.ForeignKey("orders.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("order_number", sa.String(length=40), nullable=False, server_default=""),
        sa.Column(
            "actor_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_name", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("note", sa.String(length=300), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "entry_type IN ('credit', 'debit', 'order_payment', 'refund', 'admin_adjustment')",
            name="ck_customer_wallet_tx_type",
        ),
        sa.CheckConstraint(
            "balance_after >= 0", name="ck_customer_wallet_tx_balance_after_non_negative"
        ),
    )
    op.create_index(
        "ix_customer_wallet_transactions_wallet_id", "customer_wallet_transactions", ["wallet_id"]
    )
    op.create_index(
        "ix_customer_wallet_transactions_user_id", "customer_wallet_transactions", ["user_id"]
    )
    op.create_index(
        "ix_customer_wallet_transactions_order_id", "customer_wallet_transactions", ["order_id"]
    )
    op.create_index(
        "ix_customer_wallet_tx_user_created",
        "customer_wallet_transactions",
        ["user_id", "created_at"],
    )
    op.create_index(
        "ix_customer_wallet_tx_order_type",
        "customer_wallet_transactions",
        ["order_id", "entry_type"],
    )

    op.add_column(
        "orders",
        sa.Column("wallet_amount_used", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("orders", "wallet_amount_used")

    op.drop_index("ix_customer_wallet_tx_order_type", table_name="customer_wallet_transactions")
    op.drop_index("ix_customer_wallet_tx_user_created", table_name="customer_wallet_transactions")
    op.drop_index(
        "ix_customer_wallet_transactions_order_id", table_name="customer_wallet_transactions"
    )
    op.drop_index(
        "ix_customer_wallet_transactions_user_id", table_name="customer_wallet_transactions"
    )
    op.drop_index(
        "ix_customer_wallet_transactions_wallet_id", table_name="customer_wallet_transactions"
    )
    op.drop_table("customer_wallet_transactions")

    op.drop_index("ix_customer_wallets_user_id", table_name="customer_wallets")
    op.drop_table("customer_wallets")

    op.drop_index("uq_customer_wishlist_user_prod_var", table_name="customer_wishlists")
    op.drop_index("uq_customer_wishlist_user_prod_novar", table_name="customer_wishlists")
    op.drop_index("ix_customer_wishlists_product_id", table_name="customer_wishlists")
    op.drop_index("ix_customer_wishlists_user_id", table_name="customer_wishlists")
    op.drop_table("customer_wishlists")
