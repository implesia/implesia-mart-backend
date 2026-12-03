"""Add notification_preferences, payout_account_change_pending, and rto_alert_last_sent_at.

Revision ID: 0128
Revises: 0127
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0128"
down_revision: str | None = "0127"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_profiles",
        sa.Column(
            "notification_preferences",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column(
            "payout_account_change_pending",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column(
            "rto_alert_last_sent_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("dropshipper_profiles", "rto_alert_last_sent_at")
    op.drop_column("dropshipper_profiles", "payout_account_change_pending")
    op.drop_column("dropshipper_profiles", "notification_preferences")
