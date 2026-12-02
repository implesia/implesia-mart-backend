"""Phase 5B: home dual strip toggle & approval review time on dropshipping_settings.

Revision ID: 0128
Revises: 0127
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0128"
down_revision = "0127"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "show_home_dual_strip",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "approval_review_time_bn",
            sa.String(length=160),
            nullable=False,
            server_default="২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "approval_review_time_en",
            sa.String(length=160),
            nullable=False,
            server_default="Admin review within 24–48 hours",
        ),
    )


def downgrade() -> None:
    op.drop_column("dropshipping_settings", "approval_review_time_en")
    op.drop_column("dropshipping_settings", "approval_review_time_bn")
    op.drop_column("dropshipping_settings", "show_home_dual_strip")
