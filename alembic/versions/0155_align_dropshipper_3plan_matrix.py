"""Align Dropshipper 3-plan matrix (Starter / Growth / Business) & add max_landing_pages.

Additive-only schema migration:
- Adds nullable `max_landing_pages` column on `dropshipper_plans`.
- Updates only the 3 plan configuration rows (`starter`, `growth`, `business`)
  in `dropshipper_plans` to match the finalized 3-plan matrix.
- Never modifies or deletes any user, store, product, or order data.

Revision ID: 0155
Revises: 0154
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0155"
down_revision: str | None = "0154"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_plans",
        sa.Column("max_landing_pages", sa.Integer(), nullable=True),
    )

    # Align the 3 plan rows with the finalized 3-plan matrix (Starter / Growth / Business).
    op.execute(
        sa.text(
            """
            UPDATE dropshipper_plans
            SET
                max_templates = 1,
                max_external_products = 0,
                allow_landing_funnel = FALSE,
                max_landing_pages = 0,
                allow_incomplete_recovery = FALSE,
                allow_capi_and_gtm = FALSE,
                allow_ad_profit_analytics = FALSE,
                allow_custom_domain = FALSE,
                hide_powered_by = FALSE,
                allow_multi_page_templates = FALSE
            WHERE slug = 'starter'
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE dropshipper_plans
            SET
                max_templates = 3,
                max_external_products = 15,
                allow_landing_funnel = TRUE,
                max_landing_pages = 5,
                allow_incomplete_recovery = TRUE,
                allow_capi_and_gtm = TRUE,
                allow_ad_profit_analytics = TRUE,
                allow_custom_domain = FALSE,
                hide_powered_by = FALSE,
                allow_multi_page_templates = FALSE
            WHERE slug = 'growth'
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE dropshipper_plans
            SET
                max_templates = NULL,
                max_external_products = NULL,
                allow_landing_funnel = TRUE,
                max_landing_pages = NULL,
                allow_incomplete_recovery = TRUE,
                allow_capi_and_gtm = TRUE,
                allow_ad_profit_analytics = TRUE,
                allow_custom_domain = TRUE,
                hide_powered_by = TRUE,
                allow_multi_page_templates = TRUE
            WHERE slug = 'business'
            """
        )
    )


def downgrade() -> None:
    op.drop_column("dropshipper_plans", "max_landing_pages")
