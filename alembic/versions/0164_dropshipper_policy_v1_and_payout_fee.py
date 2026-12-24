"""Dropshipper Policy v1.0 defaults, Trusted RTO guard, policy acceptance & MFS payout fee.

Revision ID: 0164
Revises: 0163
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0164"
down_revision: str | Sequence[str] | None = "0163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. dropshipping_settings: additive columns
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "trusted_max_rto_percent",
            sa.Integer(),
            nullable=False,
            server_default="30",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "mfs_payout_fee_type",
            sa.String(length=16),
            nullable=False,
            server_default="percent",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "mfs_payout_fee_value",
            sa.Numeric(precision=6, scale=2),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "bank_payout_fee_flat",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_check_constraint(
        "ck_dropshipping_settings_trusted_max_rto_percent_range",
        "dropshipping_settings",
        "trusted_max_rto_percent >= 0 AND trusted_max_rto_percent <= 100",
    )
    op.create_check_constraint(
        "ck_dropshipping_settings_mfs_payout_fee_type_known",
        "dropshipping_settings",
        "mfs_payout_fee_type IN ('percent', 'flat')",
    )
    op.create_check_constraint(
        "ck_dropshipping_settings_mfs_payout_fee_value_non_negative",
        "dropshipping_settings",
        "mfs_payout_fee_value >= 0",
    )
    op.create_check_constraint(
        "ck_dropshipping_settings_bank_payout_fee_flat_non_negative",
        "dropshipping_settings",
        "bank_payout_fee_flat >= 0",
    )

    # Align server defaults for new installations
    op.alter_column("dropshipping_settings", "new_seller_max_active_orders", server_default="5")
    op.alter_column("dropshipping_settings", "negative_wallet_limit", server_default="-300")
    op.alter_column("dropshipping_settings", "subscription_grace_days", server_default="7")
    op.alter_column("dropshipping_settings", "auto_suspend_min_orders", server_default="15")

    # Align singleton row ONLY where values still match previous built-in defaults
    # (never overwrite custom admin-configured values)
    op.execute(
        sa.text(
            "UPDATE dropshipping_settings SET new_seller_max_active_orders = 5 "
            "WHERE id = 1 AND new_seller_max_active_orders = 3"
        )
    )
    op.execute(
        sa.text(
            "UPDATE dropshipping_settings SET negative_wallet_limit = -300 "
            "WHERE id = 1 AND negative_wallet_limit = -200"
        )
    )
    op.execute(
        sa.text(
            "UPDATE dropshipping_settings SET subscription_grace_days = 7 "
            "WHERE id = 1 AND subscription_grace_days = 3"
        )
    )
    op.execute(
        sa.text(
            "UPDATE dropshipping_settings SET auto_suspend_min_orders = 15 "
            "WHERE id = 1 AND auto_suspend_min_orders = 10"
        )
    )

    # 2. dropshipper_profiles: nullable policy acceptance metadata
    op.add_column(
        "dropshipper_profiles",
        sa.Column("policy_version", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("policy_accepted_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 3. dropshipper_payout_requests: fee snapshot & net payout
    op.add_column(
        "dropshipper_payout_requests",
        sa.Column(
            "payout_fee_amount",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "dropshipper_payout_requests",
        sa.Column("net_payout_amount", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "ck_dropshipper_payout_requests_payout_fee_non_negative",
        "dropshipper_payout_requests",
        "payout_fee_amount >= 0",
    )

    # 4. Align Business plan row to locked Policy v1.0 caps (idempotent, no row deletes)
    op.execute(
        sa.text(
            "UPDATE dropshipper_plans "
            "SET max_external_products = 100, "
            "    max_templates = 5, "
            "    max_landing_pages = NULL, "
            "    monthly_price = 999, "
            "    yearly_price = 9990, "
            "    allow_priority_support = FALSE, "
            "    allow_own_courier_api = FALSE "
            "WHERE slug = 'business'"
        )
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_dropshipper_payout_requests_payout_fee_non_negative",
        "dropshipper_payout_requests",
        type_="check",
    )
    op.drop_column("dropshipper_payout_requests", "net_payout_amount")
    op.drop_column("dropshipper_payout_requests", "payout_fee_amount")

    op.drop_column("dropshipper_profiles", "policy_accepted_at")
    op.drop_column("dropshipper_profiles", "policy_version")

    op.alter_column("dropshipping_settings", "auto_suspend_min_orders", server_default="10")
    op.alter_column("dropshipping_settings", "subscription_grace_days", server_default="3")
    op.alter_column("dropshipping_settings", "negative_wallet_limit", server_default="-200")
    op.alter_column("dropshipping_settings", "new_seller_max_active_orders", server_default="3")

    op.drop_constraint(
        "ck_dropshipping_settings_bank_payout_fee_flat_non_negative",
        "dropshipping_settings",
        type_="check",
    )
    op.drop_constraint(
        "ck_dropshipping_settings_mfs_payout_fee_value_non_negative",
        "dropshipping_settings",
        type_="check",
    )
    op.drop_constraint(
        "ck_dropshipping_settings_mfs_payout_fee_type_known",
        "dropshipping_settings",
        type_="check",
    )
    op.drop_constraint(
        "ck_dropshipping_settings_trusted_max_rto_percent_range",
        "dropshipping_settings",
        type_="check",
    )
    op.drop_column("dropshipping_settings", "bank_payout_fee_flat")
    op.drop_column("dropshipping_settings", "mfs_payout_fee_value")
    op.drop_column("dropshipping_settings", "mfs_payout_fee_type")
    op.drop_column("dropshipping_settings", "trusted_max_rto_percent")
