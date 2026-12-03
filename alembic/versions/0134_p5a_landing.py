"""Phase 5A: public dropshipping landing settings & plan TBD price flag.

Revision ID: 0134
Revises: 0133
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0134"
down_revision = "0133"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "launch_mode_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "launch_mode_note_bn",
            sa.String(length=300),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "launch_mode_note_en",
            sa.String(length=300),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "calc_example_title_bn",
            sa.String(length=160),
            nullable=False,
            server_default="ওয়্যারলেস ইয়ারবাডস / স্মার্টওয়াচ",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "calc_example_title_en",
            sa.String(length=160),
            nullable=False,
            server_default="Wireless Earbuds / Smartwatch",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "calc_example_retail_price",
            sa.Integer(),
            nullable=False,
            server_default="1290",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "calc_example_profit_min",
            sa.Integer(),
            nullable=False,
            server_default="220",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "calc_example_profit_max",
            sa.Integer(),
            nullable=False,
            server_default="350",
        ),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column(
            "is_price_tbd",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("dropshipper_plans", "is_price_tbd")
    op.drop_column("dropshipping_settings", "calc_example_profit_max")
    op.drop_column("dropshipping_settings", "calc_example_profit_min")
    op.drop_column("dropshipping_settings", "calc_example_retail_price")
    op.drop_column("dropshipping_settings", "calc_example_title_en")
    op.drop_column("dropshipping_settings", "calc_example_title_bn")
    op.drop_column("dropshipping_settings", "launch_mode_note_en")
    op.drop_column("dropshipping_settings", "launch_mode_note_bn")
    op.drop_column("dropshipping_settings", "launch_mode_enabled")
    op.drop_column("dropshipping_settings", "approval_review_time_en")
    op.drop_column("dropshipping_settings", "approval_review_time_bn")
