"""Postgres integration test for full Phase 1-7 migration chain (0147 -> 0152 -> 0147 -> 0152)."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from tests.integration.conftest import make_alembic_config


@pytest.mark.integration
def test_phase8_pg_migration_chain_0147_to_0152_round_trip(
    pg_url: str,
) -> None:
    """Upgrade to head (0152), downgrade back to Phase 0 baseline (0147), and re-upgrade to head."""
    repo_root = Path(__file__).resolve().parents[2]
    cfg: Config = make_alembic_config(repo_root, pg_url)

    command.upgrade(cfg, "head")
    engine = sa.create_engine(pg_url)
    try:
        insp = sa.inspect(engine)
        assert "default_language" in {c["name"] for c in insp.get_columns("dropshipper_stores")}
        assert "contact_email" in {c["name"] for c in insp.get_columns("dropshipper_profiles")}
        assert "trx_id_normalized" in {
            c["name"] for c in insp.get_columns("dropshipper_topup_requests")
        }

        command.downgrade(cfg, "0147")
        insp_down = sa.inspect(engine)
        assert "default_language" not in {
            c["name"] for c in insp_down.get_columns("dropshipper_stores")
        }
        assert "contact_email" not in {
            c["name"] for c in insp_down.get_columns("dropshipper_profiles")
        }
        assert "trx_id_normalized" not in {
            c["name"] for c in insp_down.get_columns("dropshipper_topup_requests")
        }

        command.upgrade(cfg, "head")
        insp_reup = sa.inspect(engine)
        assert "default_language" in {
            c["name"] for c in insp_reup.get_columns("dropshipper_stores")
        }
    finally:
        engine.dispose()
