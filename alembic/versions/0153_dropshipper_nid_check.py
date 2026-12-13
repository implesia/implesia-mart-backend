"""Add nullable NID soft-check columns on dropshipper_profiles.

Additive only. Stores the browser OCR result the applicant sends
(``nid_check_status``, ``nid_check_details``). Existing rows stay NULL.
No backfill, no drops, no renames.

Do not apply until the owner approves it against a verified backup.

Revision ID: 0153
Revises: 0152
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0153"
down_revision: str | None = "0152"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK_NAME = "ck_dropshipper_profiles_nid_check_status_known"
_CHECK_SQL = "nid_check_status IS NULL OR nid_check_status IN ('passed', 'needs_review')"
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _column_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {col["name"] for col in inspector.get_columns("dropshipper_profiles")}


def _check_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {ck["name"] for ck in inspector.get_check_constraints("dropshipper_profiles")}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    checks = _check_names()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("dropshipper_profiles") as batch_op:
            if "nid_check_status" not in cols:
                batch_op.add_column(
                    sa.Column("nid_check_status", sa.String(length=32), nullable=True)
                )
            if "nid_check_details" not in cols:
                batch_op.add_column(sa.Column("nid_check_details", _JSON, nullable=True))
            if _CHECK_NAME not in checks:
                batch_op.create_check_constraint(_CHECK_NAME, _CHECK_SQL)
        return

    if "nid_check_status" not in cols:
        op.add_column(
            "dropshipper_profiles",
            sa.Column("nid_check_status", sa.String(length=32), nullable=True),
        )
    if "nid_check_details" not in cols:
        op.add_column(
            "dropshipper_profiles",
            sa.Column("nid_check_details", _JSON, nullable=True),
        )
    if _CHECK_NAME not in checks:
        op.create_check_constraint(_CHECK_NAME, "dropshipper_profiles", _CHECK_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    checks = _check_names()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("dropshipper_profiles") as batch_op:
            if _CHECK_NAME in checks:
                batch_op.drop_constraint(_CHECK_NAME, type_="check")
            if "nid_check_details" in cols:
                batch_op.drop_column("nid_check_details")
            if "nid_check_status" in cols:
                batch_op.drop_column("nid_check_status")
        return

    if _CHECK_NAME in checks:
        op.drop_constraint(_CHECK_NAME, "dropshipper_profiles", type_="check")
    if "nid_check_details" in cols:
        op.drop_column("dropshipper_profiles", "nid_check_details")
    if "nid_check_status" in cols:
        op.drop_column("dropshipper_profiles", "nid_check_status")
