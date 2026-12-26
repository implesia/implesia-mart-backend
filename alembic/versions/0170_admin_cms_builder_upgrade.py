"""Add Admin Website CMS Builder tables (cms_revisions, cms_custom_pages, home_layout_config)
and site_header announcement bar columns.

Revision ID: 0170
Revises: 0169
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0170"
down_revision = "0169"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_text",
            sa.String(length=240),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_text_bn",
            sa.String(length=240),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_href",
            sa.String(length=255),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_bg",
            sa.String(length=24),
            nullable=False,
            server_default="#0b5e56",
        ),
    )
    op.add_column(
        "site_header",
        sa.Column(
            "announcement_text_color",
            sa.String(length=24),
            nullable=False,
            server_default="#ffffff",
        ),
    )

    op.create_table(
        "cms_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("target_key", sa.String(length=80), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("payload", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("note", sa.String(length=240), nullable=False, server_default=""),
        sa.Column(
            "created_by_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_cms_revisions_target_key", "cms_revisions", ["target_key"])
    op.create_index(
        "ix_cms_revisions_target_status_ver",
        "cms_revisions",
        ["target_key", "status", "version_number"],
    )

    op.create_table(
        "cms_custom_pages",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("title_bn", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("seo_title", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("seo_description", sa.String(length=320), nullable=False, server_default=""),
        sa.Column("og_image_url", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("sections", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("draft_payload", _json_type(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_cms_custom_pages_slug", "cms_custom_pages", ["slug"], unique=True)

    op.create_table(
        "home_layout_config",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("slug", sa.String(length=40), nullable=False),
        sa.Column(
            "published_sections", _json_type(), nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("draft_sections", _json_type(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_home_layout_config_slug", "home_layout_config", ["slug"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_home_layout_config_slug", table_name="home_layout_config")
    op.drop_table("home_layout_config")

    op.drop_index("ix_cms_custom_pages_slug", table_name="cms_custom_pages")
    op.drop_table("cms_custom_pages")

    op.drop_index("ix_cms_revisions_target_status_ver", table_name="cms_revisions")
    op.drop_index("ix_cms_revisions_target_key", table_name="cms_revisions")
    op.drop_table("cms_revisions")

    op.drop_column("site_header", "announcement_text_color")
    op.drop_column("site_header", "announcement_bg")
    op.drop_column("site_header", "announcement_href")
    op.drop_column("site_header", "announcement_text_bn")
    op.drop_column("site_header", "announcement_text")
    op.drop_column("site_header", "announcement_enabled")
