"""Phase 38: Hybrid Dropshipping SaaS (External Products, Incomplete Checkout, Ad Spend, Store CMS).

Revision ID: 0120
Revises: 0119
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0120"
down_revision: str | None = "0119"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.types.TypeEngine[object]:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    # 1. Additive column on `dropshipper_profiles`
    op.add_column(
        "dropshipper_profiles",
        sa.Column(
            "auto_forward_orders",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    # 2. Additive CMS JSON columns on `dropshipper_stores`
    op.add_column("dropshipper_stores", sa.Column("navbar_config", _json_type(), nullable=True))
    op.add_column("dropshipper_stores", sa.Column("footer_config", _json_type(), nullable=True))
    op.add_column("dropshipper_stores", sa.Column("pages_config", _json_type(), nullable=True))

    # 3. Additive nullable columns on `orders` (retail/legacy rows stay NULL)
    op.add_column("orders", sa.Column("fulfillment_owner", sa.String(length=16), nullable=True))
    op.add_column(
        "orders", sa.Column("partner_fulfillment_status", sa.String(length=24), nullable=True)
    )
    op.add_column(
        "orders", sa.Column("sent_to_implesia_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        op.f("ix_orders_partner_fulfillment_status"),
        "orders",
        ["partner_fulfillment_status"],
        unique=False,
    )

    # 4. Create `dropshipper_external_products`
    op.create_table(
        "dropshipper_external_products",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropshipper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("store_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=220), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("compare_at_price", sa.Integer(), nullable=True),
        sa.Column("cost_price", sa.Integer(), nullable=True),
        sa.Column("stock", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("weight_grams", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("sku", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("image_urls", _json_type(), nullable=False, server_default="[]"),
        sa.Column("variants_json", _json_type(), nullable=False, server_default="[]"),
        sa.Column("is_featured", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_external_products")),
        sa.ForeignKeyConstraint(
            ["dropshipper_id"],
            ["users.id"],
            name=op.f("fk_dropshipper_external_products_dropshipper_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["dropshipper_stores.id"],
            name=op.f("fk_dropshipper_external_products_store_id_dropshipper_stores"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "store_id",
            "slug",
            name=op.f("uq_dropshipper_external_products_store_slug"),
        ),
        sa.CheckConstraint(
            "price >= 0",
            name=op.f("ck_dropshipper_external_products_price_non_negative"),
        ),
        sa.CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= 0",
            name=op.f("ck_dropshipper_external_products_compare_at_non_negative"),
        ),
        sa.CheckConstraint(
            "cost_price IS NULL OR cost_price >= 0",
            name=op.f("ck_dropshipper_external_products_cost_price_non_negative"),
        ),
        sa.CheckConstraint(
            "stock >= 0",
            name=op.f("ck_dropshipper_external_products_stock_non_negative"),
        ),
        sa.CheckConstraint(
            "weight_grams >= 0",
            name=op.f("ck_dropshipper_external_products_weight_non_negative"),
        ),
    )
    op.create_index(
        op.f("ix_dropshipper_external_products_dropshipper_id"),
        "dropshipper_external_products",
        ["dropshipper_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_dropshipper_external_products_store_id"),
        "dropshipper_external_products",
        ["store_id"],
        unique=False,
    )

    # 5. Create `dropshipper_incomplete_orders`
    op.create_table(
        "dropshipper_incomplete_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("store_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropshipper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_name", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("phone", sa.String(length=24), nullable=False),
        sa.Column("district", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("area", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("address", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("items_json", _json_type(), nullable=False, server_default="[]"),
        sa.Column("estimated_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_path", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="open"),
        sa.Column("converted_order_number", sa.String(length=32), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_incomplete_orders")),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["dropshipper_stores.id"],
            name=op.f("fk_dropshipper_incomplete_orders_store_id_dropshipper_stores"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dropshipper_id"],
            ["users.id"],
            name=op.f("fk_dropshipper_incomplete_orders_dropshipper_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'contacted', 'converted', 'dismissed')",
            name=op.f("ck_dropshipper_incomplete_orders_status_known"),
        ),
        sa.CheckConstraint(
            "estimated_total >= 0",
            name=op.f("ck_dropshipper_incomplete_orders_estimated_total_non_negative"),
        ),
    )
    op.create_index(
        op.f("ix_dropshipper_incomplete_orders_store_id"),
        "dropshipper_incomplete_orders",
        ["store_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_dropshipper_incomplete_orders_dropshipper_id"),
        "dropshipper_incomplete_orders",
        ["dropshipper_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_dropshipper_incomplete_orders_phone"),
        "dropshipper_incomplete_orders",
        ["phone"],
        unique=False,
    )

    # 6. Create `dropshipper_ad_spends`
    op.create_table(
        "dropshipper_ad_spends",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropshipper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("spend_date", sa.Date(), nullable=False),
        sa.Column("platform", sa.String(length=24), nullable=False, server_default="meta"),
        sa.Column("amount_bdt", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(length=250), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_ad_spends")),
        sa.ForeignKeyConstraint(
            ["dropshipper_id"],
            ["users.id"],
            name=op.f("fk_dropshipper_ad_spends_dropshipper_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "platform IN ('meta', 'tiktok', 'google', 'other')",
            name=op.f("ck_dropshipper_ad_spends_platform_known"),
        ),
        sa.CheckConstraint(
            "amount_bdt >= 0",
            name=op.f("ck_dropshipper_ad_spends_amount_non_negative"),
        ),
    )
    op.create_index(
        op.f("ix_dropshipper_ad_spends_dropshipper_id"),
        "dropshipper_ad_spends",
        ["dropshipper_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_dropshipper_ad_spends_spend_date"),
        "dropshipper_ad_spends",
        ["spend_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_dropshipper_ad_spends_spend_date"), table_name="dropshipper_ad_spends")
    op.drop_index(
        op.f("ix_dropshipper_ad_spends_dropshipper_id"), table_name="dropshipper_ad_spends"
    )
    op.drop_table("dropshipper_ad_spends")

    op.drop_index(
        op.f("ix_dropshipper_incomplete_orders_phone"), table_name="dropshipper_incomplete_orders"
    )
    op.drop_index(
        op.f("ix_dropshipper_incomplete_orders_dropshipper_id"),
        table_name="dropshipper_incomplete_orders",
    )
    op.drop_index(
        op.f("ix_dropshipper_incomplete_orders_store_id"),
        table_name="dropshipper_incomplete_orders",
    )
    op.drop_table("dropshipper_incomplete_orders")

    op.drop_index(
        op.f("ix_dropshipper_external_products_store_id"),
        table_name="dropshipper_external_products",
    )
    op.drop_index(
        op.f("ix_dropshipper_external_products_dropshipper_id"),
        table_name="dropshipper_external_products",
    )
    op.drop_table("dropshipper_external_products")

    op.drop_index(op.f("ix_orders_partner_fulfillment_status"), table_name="orders")
    op.drop_column("orders", "sent_to_implesia_at")
    op.drop_column("orders", "partner_fulfillment_status")
    op.drop_column("orders", "fulfillment_owner")

    op.drop_column("dropshipper_stores", "pages_config")
    op.drop_column("dropshipper_stores", "footer_config")
    op.drop_column("dropshipper_stores", "navbar_config")

    op.drop_column("dropshipper_profiles", "auto_forward_orders")
