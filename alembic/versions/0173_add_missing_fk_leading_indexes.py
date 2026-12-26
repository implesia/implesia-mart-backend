"""Add missing leading indexes on new FK columns (0170/0171 tables).

Revision ID: 0173
Revises: 0172
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0173"
down_revision: str | None = "0172"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Idempotently add leading indexes for FK columns added in 0170 and 0171."""
    op.create_index(
        "ix_cms_revisions_created_by_id",
        "cms_revisions",
        ["created_by_id"],
        unique=False,
        if_not_exists=True,
    )
    op.create_index(
        "ix_customer_wishlists_variant_id",
        "customer_wishlists",
        ["variant_id"],
        unique=False,
        if_not_exists=True,
    )
    op.create_index(
        "ix_customer_wallet_transactions_actor_id",
        "customer_wallet_transactions",
        ["actor_id"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    """Drop the 3 additive FK leading indexes."""
    op.drop_index(
        "ix_customer_wallet_transactions_actor_id",
        table_name="customer_wallet_transactions",
        if_exists=True,
    )
    op.drop_index(
        "ix_customer_wishlists_variant_id",
        table_name="customer_wishlists",
        if_exists=True,
    )
    op.drop_index(
        "ix_cms_revisions_created_by_id",
        table_name="cms_revisions",
        if_exists=True,
    )
