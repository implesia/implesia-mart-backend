"""Additive migration for Phase 9 (F4): Verified badge, product warranty terms, and warranty claims.

Revision ID: 0140
Revises: 0139
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0140"
down_revision = "0139"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _uuid_type() -> sa.types.TypeEngine[object]:
    return sa.Uuid(as_uuid=True)


def upgrade() -> None:
    # 1. Verified badge & warranty columns on products (all additive with safe defaults)
    op.add_column(
        "products",
        sa.Column(
            "is_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "products",
        sa.Column("verified_checklist", _json_type(), nullable=True),
    )
    op.add_column(
        "products",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "products",
        sa.Column(
            "verified_by",
            _uuid_type(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "products",
        sa.Column("warranty_months", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_type",
            sa.String(length=24),
            nullable=False,
            server_default="none",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_covered_bn",
            sa.String(length=1000),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_covered_en",
            sa.String(length=1000),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_excluded_bn",
            sa.String(length=1000),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_excluded_en",
            sa.String(length=1000),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_claim_window_days",
            sa.Integer(),
            nullable=False,
            server_default="7",
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_required_proof",
            _json_type(),
            nullable=False,
            server_default='["photo"]',
        ),
    )
    op.add_column(
        "products",
        sa.Column(
            "warranty_handler",
            sa.String(length=32),
            nullable=False,
            server_default="implesia",
        ),
    )
    op.create_index("ix_products_is_verified", "products", ["is_verified"])
    op.create_index("ix_products_verified_by", "products", ["verified_by"])

    # 2. Store-level verified badge branding mode ('neutral' default | 'implesia')
    op.add_column(
        "dropshipper_stores",
        sa.Column(
            "verified_badge_mode",
            sa.String(length=24),
            nullable=False,
            server_default="neutral",
        ),
    )

    # 3. Warranty claims table (additive; supports both guest storefront & logged-in orders)
    op.create_table(
        "warranty_claims",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column("claim_number", sa.String(length=32), nullable=False, unique=True),
        sa.Column(
            "order_id",
            _uuid_type(),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "order_item_id",
            _uuid_type(),
            sa.ForeignKey("order_items.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "product_id",
            _uuid_type(),
            sa.ForeignKey("products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "dropshipper_id",
            _uuid_type(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column(
            "proof_keys_json",
            _json_type(),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "partner_note",
            sa.String(length=500),
            nullable=False,
            server_default="",
        ),
        sa.Column("partner_forwarded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "admin_note",
            sa.String(length=500),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "rejection_reason",
            sa.String(length=500),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "reviewed_by",
            _uuid_type(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warranty_expires_at", sa.DateTime(timezone=True), nullable=True),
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
    )
    op.create_index("ix_warranty_claims_order_id", "warranty_claims", ["order_id"])
    op.create_index("ix_warranty_claims_order_item_id", "warranty_claims", ["order_item_id"])
    op.create_index("ix_warranty_claims_product_id", "warranty_claims", ["product_id"])
    op.create_index("ix_warranty_claims_dropshipper_id", "warranty_claims", ["dropshipper_id"])
    op.create_index("ix_warranty_claims_status", "warranty_claims", ["status"])
    op.create_index("ix_warranty_claims_reviewed_by", "warranty_claims", ["reviewed_by"])


def downgrade() -> None:
    op.drop_index("ix_warranty_claims_reviewed_by", table_name="warranty_claims")
    op.drop_index("ix_warranty_claims_status", table_name="warranty_claims")
    op.drop_index("ix_warranty_claims_dropshipper_id", table_name="warranty_claims")
    op.drop_index("ix_warranty_claims_product_id", table_name="warranty_claims")
    op.drop_index("ix_warranty_claims_order_item_id", table_name="warranty_claims")
    op.drop_index("ix_warranty_claims_order_id", table_name="warranty_claims")
    op.drop_table("warranty_claims")

    op.drop_column("dropshipper_stores", "verified_badge_mode")

    op.drop_index("ix_products_verified_by", table_name="products")
    op.drop_index("ix_products_is_verified", table_name="products")
    op.drop_column("products", "warranty_handler")
    op.drop_column("products", "warranty_required_proof")
    op.drop_column("products", "warranty_claim_window_days")
    op.drop_column("products", "warranty_excluded_en")
    op.drop_column("products", "warranty_excluded_bn")
    op.drop_column("products", "warranty_covered_en")
    op.drop_column("products", "warranty_covered_bn")
    op.drop_column("products", "warranty_type")
    op.drop_column("products", "warranty_months")
    op.drop_column("products", "verified_by")
    op.drop_column("products", "verified_at")
    op.drop_column("products", "verified_checklist")
    op.drop_column("products", "is_verified")
