"""Add per-user language preference columns (portal/customer and admin surfaces).

Revision ID: 0123
Revises: 0122
Create Date: 2026-11-29

Additive-only:
* ``users.preferred_language`` — nullable portal/customer/dropshipper choice (``bn`` or ``en``).
* ``users.admin_preferred_language`` — nullable admin-dashboard choice (``bn`` or ``en``).
* Check constraints ``ck_users_preferred_language_known`` and
  ``ck_users_admin_preferred_language_known`` (PostgreSQL). Names are passed
  through ``op.f()`` so the naming convention does not prefix them again.

Existing rows stay intact: both columns are nullable and are not backfilled.
``customer_notifications.language`` already stores the language a notification
was rendered in, so this revision does not add a second notification column.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0123"
down_revision: str | None = "0122"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PORTAL_CHECK = "preferred_language IS NULL OR preferred_language IN ('bn', 'en')"
_ADMIN_CHECK = "admin_preferred_language IS NULL OR admin_preferred_language IN ('bn', 'en')"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("preferred_language", sa.String(length=8), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("admin_preferred_language", sa.String(length=8), nullable=True),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.create_check_constraint(
            op.f("ck_users_preferred_language_known"),
            "users",
            _PORTAL_CHECK,
        )
        op.create_check_constraint(
            op.f("ck_users_admin_preferred_language_known"),
            "users",
            _ADMIN_CHECK,
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint(op.f("ck_users_admin_preferred_language_known"), "users", type_="check")
        op.drop_constraint(op.f("ck_users_preferred_language_known"), "users", type_="check")
    op.drop_column("users", "admin_preferred_language")
    op.drop_column("users", "preferred_language")
