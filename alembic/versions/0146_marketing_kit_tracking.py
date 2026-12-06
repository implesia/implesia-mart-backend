"""Additive marketing kit plan flag, partner footer, order UTM columns & marketing events table.

Revision ID: 0146
Revises: 0145
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0146"
down_revision: str | None = "0145"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_plans",
        sa.Column("allow_marketing_kit", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("marketing_footer", sa.String(length=300), nullable=False, server_default=""),
    )

    op.add_column("orders", sa.Column("utm_source", sa.String(length=64), nullable=True))
    op.add_column("orders", sa.Column("utm_medium", sa.String(length=64), nullable=True))
    op.add_column("orders", sa.Column("utm_campaign", sa.String(length=64), nullable=True))
    op.add_column("orders", sa.Column("utm_content", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_orders_dropshipper_utm_campaign",
        "orders",
        ["dropshipper_id", "utm_campaign"],
    )

    op.create_table(
        "dropshipper_marketing_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dropshipper_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False, server_default="direct"),
        sa.Column("session_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('share', 'visit')",
            name="ck_ds_mkt_events_type_known",
        ),
        sa.ForeignKeyConstraint(["dropshipper_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ds_mkt_events_ds_prod_type",
        "dropshipper_marketing_events",
        ["dropshipper_id", "product_id", "event_type", "created_at"],
    )
    op.create_index(
        "ix_ds_mkt_events_product_id",
        "dropshipper_marketing_events",
        ["product_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_ds_mkt_events_product_id", table_name="dropshipper_marketing_events")
    op.drop_index("ix_ds_mkt_events_ds_prod_type", table_name="dropshipper_marketing_events")
    op.drop_table("dropshipper_marketing_events")

    op.drop_index("ix_orders_dropshipper_utm_campaign", table_name="orders")
    op.drop_column("orders", "utm_content")
    op.drop_column("orders", "utm_campaign")
    op.drop_column("orders", "utm_medium")
    op.drop_column("orders", "utm_source")

    op.drop_column("dropshipper_profiles", "marketing_footer")
    op.drop_column("dropshipper_plans", "allow_marketing_kit")
