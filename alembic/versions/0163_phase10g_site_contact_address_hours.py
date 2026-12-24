"""Phase 10G: add admin-editable address and opening_hours to site_contact.

Revision ID: 0163
Revises: 0162
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0163"
down_revision: str | Sequence[str] | None = "0162"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "site_contact",
        sa.Column("address", sa.String(length=400), nullable=False, server_default=""),
    )
    op.add_column(
        "site_contact",
        sa.Column("opening_hours", sa.String(length=240), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("site_contact", "opening_hours")
    op.drop_column("site_contact", "address")
