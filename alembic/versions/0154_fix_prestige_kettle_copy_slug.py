"""Fix Prestige kettle stale -copy slug and keep redirect from old slug.

Revision ID: 0154
Revises: 0153
Create Date: 2026-12-14
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0154"
down_revision: str | Sequence[str] | None = "0153"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_SLUG = "vision-room-heater-easy-2000w-black-white-copy"
_SLUG_SAFE = re.compile(r"[^a-z0-9]+")


def _slugify(title: str) -> str:
    cleaned = _SLUG_SAFE.sub("-", title.strip().lower()).strip("-")
    return (cleaned[:140].strip("-")) or "product"


def upgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(
        sa.text("SELECT id, title FROM products WHERE slug = :slug"),
        {"slug": _OLD_SLUG},
    ).fetchone()
    if row is None:
        return

    product_id, title = row[0], str(row[1] or "")
    title_lower = title.lower()
    # Only rewrite if this row was renamed away from the Vision Room Heater source
    # (e.g. Prestige kettle). Never touch an actual Vision Room Heater product.
    if "vision" in title_lower and "heater" in title_lower:
        return

    base = _slugify(title)
    new_slug = base
    for number in range(2, 100):
        taken = conn.execute(
            sa.text("SELECT id FROM products WHERE slug = :slug AND id != :pid LIMIT 1"),
            {"slug": new_slug, "pid": product_id},
        ).fetchone()
        if taken is None:
            break
        suffix = f"-{number}"
        new_slug = f"{base[: 160 - len(suffix)]}{suffix}".strip("-")
    else:
        new_slug = f"product-{uuid.uuid4().hex[:10]}"

    if new_slug == _OLD_SLUG:
        return

    # Clear any stale redirect claiming the new slug.
    conn.execute(
        sa.text("DELETE FROM product_slug_redirects WHERE slug = :slug"),
        {"slug": new_slug},
    )
    # Record/update redirect from the old -copy slug to this product.
    existing_redir = conn.execute(
        sa.text("SELECT slug FROM product_slug_redirects WHERE slug = :slug"),
        {"slug": _OLD_SLUG},
    ).fetchone()
    if existing_redir is None:
        conn.execute(
            sa.text("INSERT INTO product_slug_redirects (slug, product_id) VALUES (:slug, :pid)"),
            {"slug": _OLD_SLUG, "pid": product_id},
        )
    else:
        conn.execute(
            sa.text("UPDATE product_slug_redirects SET product_id = :pid WHERE slug = :slug"),
            {"slug": _OLD_SLUG, "pid": product_id},
        )

    conn.execute(
        sa.text("UPDATE products SET slug = :new_slug WHERE id = :pid"),
        {"new_slug": new_slug, "pid": product_id},
    )


def downgrade() -> None:
    # Additive-only data migration: never drop or revert slug redirects.
    pass
