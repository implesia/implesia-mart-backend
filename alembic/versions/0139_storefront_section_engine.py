"""Additive migration for Phase 6 storefront section engine, templates, versions, and pages.

Revision ID: 0139
Revises: 0138
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0139"
down_revision = "0138"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _uuid_type() -> sa.types.TypeEngine[object]:
    return sa.Uuid(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "store_templates",
        sa.Column("key", sa.String(length=48), primary_key=True, nullable=False),
        sa.Column("name_bn", sa.String(length=120), nullable=False),
        sa.Column("name_en", sa.String(length=120), nullable=False),
        sa.Column("description_bn", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("description_en", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("preview_image_url", sa.String(length=500), nullable=True),
        sa.Column("tier", sa.String(length=16), nullable=False, server_default="free"),
        sa.Column("is_multi_page", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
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
        sa.CheckConstraint("tier IN ('free', 'business')", name="store_templates_tier_valid"),
    )
    op.create_index(
        "ix_store_templates_active_sort",
        "store_templates",
        ["is_active", "sort_order"],
    )

    op.create_table(
        "store_versions",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column(
            "store_id",
            _uuid_type(),
            sa.ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "template_key", sa.String(length=48), nullable=False, server_default="modern_tech"
        ),
        sa.Column("style_tokens", _json_type(), nullable=False),
        sa.Column("header_config", _json_type(), nullable=False),
        sa.Column("footer_config", _json_type(), nullable=False),
        sa.Column("menus_config", _json_type(), nullable=False),
        sa.Column("note", sa.String(length=240), nullable=False, server_default=""),
        sa.Column(
            "created_by",
            _uuid_type(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="store_versions_status_valid",
        ),
        sa.CheckConstraint("version_number >= 1", name="store_versions_number_positive"),
        sa.UniqueConstraint("store_id", "version_number", name="uq_store_versions_store_number"),
    )
    op.create_index(
        "ix_store_versions_store_status",
        "store_versions",
        ["store_id", "status"],
    )

    op.create_table(
        "store_pages",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column(
            "version_id",
            _uuid_type(),
            sa.ForeignKey("store_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("page_key", sa.String(length=64), nullable=False),
        sa.Column("page_type", sa.String(length=24), nullable=False),
        sa.Column("path", sa.String(length=160), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seo_config", _json_type(), nullable=False),
        sa.Column("sections", _json_type(), nullable=False),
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
        sa.CheckConstraint(
            "page_type IN ('home', 'products', 'about', 'contact', 'policy', 'custom')",
            name="store_pages_type_valid",
        ),
        sa.UniqueConstraint("version_id", "page_key", name="uq_store_pages_version_key"),
        sa.UniqueConstraint("version_id", "path", name="uq_store_pages_version_path"),
    )
    op.create_index(
        "ix_store_pages_version_order",
        "store_pages",
        ["version_id", "sort_order"],
    )

    op.add_column(
        "dropshipper_stores",
        sa.Column("published_version_id", _uuid_type(), nullable=True),
    )
    op.add_column(
        "dropshipper_stores",
        sa.Column("draft_version_id", _uuid_type(), nullable=True),
    )
    op.create_index(
        "ix_dropshipper_stores_published_version_id",
        "dropshipper_stores",
        ["published_version_id"],
    )
    op.create_index(
        "ix_dropshipper_stores_draft_version_id",
        "dropshipper_stores",
        ["draft_version_id"],
    )

    op.add_column(
        "dropshipper_plans",
        sa.Column("max_custom_pages", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column(
            "allow_multi_page_templates",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("max_sections_per_page", sa.Integer(), nullable=False, server_default="12"),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("max_published_versions", sa.Integer(), nullable=False, server_default="10"),
    )

    # Seed the 3 existing templates as free (idempotent)
    conn = op.get_bind()
    templates_table = sa.table(
        "store_templates",
        sa.column("key", sa.String),
        sa.column("name_bn", sa.String),
        sa.column("name_en", sa.String),
        sa.column("description_bn", sa.String),
        sa.column("description_en", sa.String),
        sa.column("tier", sa.String),
        sa.column("is_multi_page", sa.Boolean),
        sa.column("is_active", sa.Boolean),
        sa.column("sort_order", sa.Integer),
    )
    seed_rows = [
        {
            "key": "modern_tech",
            "name_bn": "মডার্ন টেক",
            "name_en": "Modern Tech",
            "description_bn": "গ্যাজেট ও ইলেকট্রনিক্সের জন্য পরিচ্ছন্ন আধুনিক স্টোর।",
            "description_en": "Clean modern storefront tailored for gadgets & electronics.",
            "tier": "free",
            "is_multi_page": False,
            "is_active": True,
            "sort_order": 0,
        },
        {
            "key": "minimal_boutique",
            "name_bn": "মিনিমাল বুটিক",
            "name_en": "Minimal Boutique",
            "description_bn": "লাইফস্টাইল ও এলিগ্যান্ট প্রোডাক্টের জন্য মিনিমাল লেআউট।",
            "description_en": "Minimal editorial layout for lifestyle & boutique catalogs.",
            "tier": "free",
            "is_multi_page": False,
            "is_active": True,
            "sort_order": 1,
        },
        {
            "key": "flash_deal",
            "name_bn": "ফ্ল্যাশ ডিল",
            "name_en": "Flash Deal",
            "description_bn": "অফার ও দ্রুত কনভার্সনের জন্য হাই-ইমপ্যাক্ট ডিল স্টোর।",
            "description_en": "High-conversion deal-focused layout for promotional campaigns.",
            "tier": "free",
            "is_multi_page": False,
            "is_active": True,
            "sort_order": 2,
        },
    ]
    existing_keys = {
        row[0] for row in conn.execute(sa.text("SELECT key FROM store_templates")).fetchall()
    }
    to_insert = [r for r in seed_rows if r["key"] not in existing_keys]
    if to_insert:
        op.bulk_insert(templates_table, to_insert)


def downgrade() -> None:
    op.drop_column("dropshipper_plans", "max_published_versions")
    op.drop_column("dropshipper_plans", "max_sections_per_page")
    op.drop_column("dropshipper_plans", "allow_multi_page_templates")
    op.drop_column("dropshipper_plans", "max_custom_pages")

    op.drop_index("ix_dropshipper_stores_draft_version_id", table_name="dropshipper_stores")
    op.drop_index("ix_dropshipper_stores_published_version_id", table_name="dropshipper_stores")
    op.drop_column("dropshipper_stores", "draft_version_id")
    op.drop_column("dropshipper_stores", "published_version_id")

    op.drop_index("ix_store_pages_version_order", table_name="store_pages")
    op.drop_table("store_pages")

    op.drop_index("ix_store_versions_store_status", table_name="store_versions")
    op.drop_table("store_versions")

    op.drop_index("ix_store_templates_active_sort", table_name="store_templates")
    op.drop_table("store_templates")
