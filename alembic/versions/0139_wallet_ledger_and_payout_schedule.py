"""Additive wallet ledger running_balance and fixed payout schedule fields.

Revision ID: 0139
Revises: 0138
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0139"
down_revision: str | None = "0138"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "payout_weekdays", sa.String(length=32), nullable=False, server_default="mon,thu"
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("payout_cutoff_hour_dhaka", sa.Integer(), nullable=False, server_default="14"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("payout_holidays", sa.String(length=500), nullable=False, server_default=""),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "payout_account_change_cooldown_hours",
            sa.Integer(),
            nullable=False,
            server_default="48",
        ),
    )

    op.add_column(
        "dropshipper_plans",
        sa.Column("min_withdrawal_amount", sa.Integer(), nullable=True),
    )

    op.add_column(
        "dropshipper_wallet_transactions",
        sa.Column("running_balance", sa.Integer(), nullable=True),
    )

    op.add_column(
        "dropshipper_payout_requests",
        sa.Column("scheduled_payout_date", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "dropshipper_payout_requests",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_payout_requests",
        sa.Column("cancel_reason", sa.String(length=300), nullable=True),
    )
    op.add_column(
        "dropshipper_payout_requests",
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
    )
    op.create_index(
        "ix_dropshipper_payout_requests_scheduled_date",
        "dropshipper_payout_requests",
        ["scheduled_payout_date"],
    )
    op.create_index(
        "ix_dropshipper_payout_requests_idempotency_key",
        "dropshipper_payout_requests",
        ["dropshipper_id", "idempotency_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dropshipper_payout_requests_idempotency_key",
        table_name="dropshipper_payout_requests",
    )
    op.drop_index(
        "ix_dropshipper_payout_requests_scheduled_date",
        table_name="dropshipper_payout_requests",
    )
    op.drop_column("dropshipper_payout_requests", "idempotency_key")
    op.drop_column("dropshipper_payout_requests", "cancel_reason")
    op.drop_column("dropshipper_payout_requests", "cancelled_at")
    op.drop_column("dropshipper_payout_requests", "scheduled_payout_date")

    op.drop_column("dropshipper_wallet_transactions", "running_balance")

    op.drop_column("dropshipper_plans", "min_withdrawal_amount")

    op.drop_column("dropshipping_settings", "payout_account_change_cooldown_hours")
    op.drop_column("dropshipping_settings", "payout_holidays")
    op.drop_column("dropshipping_settings", "payout_cutoff_hour_dhaka")
    op.drop_column("dropshipping_settings", "payout_weekdays")
