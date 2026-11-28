"""Index the dropshipping foreign-key columns that lacked a leading index.

Additive only (indexes on brand-new, empty-by-default tables); no data changes.

Revision ID: 0122
Revises: 0121
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0122"
down_revision: str | None = "0121"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES: tuple[tuple[str, str], ...] = (
    ("dropshipper_profiles", "approved_by"),
    ("dropshipper_wallet_transactions", "order_id"),
    ("dropshipper_wallet_transactions", "created_by"),
    ("dropshipper_payout_requests", "processed_by"),
    ("dropshipper_topup_requests", "processed_by"),
    ("dropshipper_subscriptions", "plan_id"),
    ("dropshipper_plan_payment_requests", "plan_id"),
    ("dropshipper_plan_payment_requests", "processed_by"),
)


def upgrade() -> None:
    for table, column in _INDEXES:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column], unique=False)


def downgrade() -> None:
    for table, column in reversed(_INDEXES):
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
