"""Phase 5B: home dual strip toggle on dropshipping_settings.

`approval_review_time_bn` and `approval_review_time_en` are already added in 0134.

Revision ID: 0135
Revises: 0134
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0135"
down_revision = "0134"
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


def downgrade() -> None:
    op.drop_column("dropshipping_settings", "show_home_dual_strip")
