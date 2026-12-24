"""Phase 10F: add additive categories.seo_content and blog_posts.related_category_slugs.

Revision ID: 0160
Revises: 0159
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0160"
down_revision: str | None = "0159"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "categories",
        sa.Column(
            "seo_content",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "blog_posts",
        sa.Column(
            "related_category_slugs",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("blog_posts", "related_category_slugs")
    op.drop_column("categories", "seo_content")
