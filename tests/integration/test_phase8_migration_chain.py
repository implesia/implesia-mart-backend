"""Postgres integration test for full Phase 1-7 migration chain (0147 -> 0152 -> 0147 -> 0152)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.postgres

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(db_url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL_OVERRIDE": db_url}
    res = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(
            f"alembic {' '.join(args)} failed (rc={res.returncode}):\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )


def test_phase8_pg_migration_chain_0147_to_0152_round_trip(
    integration_database: str,
) -> None:
    """Downgrade all Phase 1-7 migrations back to 0147, then re-upgrade cleanly to 0152 (head)."""
    sync_url = integration_database.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    if sync_url == integration_database:
        sync_url = integration_database.replace("+asyncpg", "")

    _run_alembic(integration_database, "upgrade", "head")

    engine = sa.create_engine(sync_url)
    try:
        insp = sa.inspect(engine)
        assert "default_language" in {c["name"] for c in insp.get_columns("dropshipper_stores")}
        assert "contact_email" in {c["name"] for c in insp.get_columns("dropshipper_profiles")}
        assert "trx_id_normalized" in {
            c["name"] for c in insp.get_columns("dropshipper_topup_requests")
        }

        _run_alembic(integration_database, "downgrade", "0147")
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

        _run_alembic(integration_database, "upgrade", "head")
        insp_reup = sa.inspect(engine)
        assert "default_language" in {
            c["name"] for c in insp_reup.get_columns("dropshipper_stores")
        }
        assert "contact_email" in {c["name"] for c in insp_reup.get_columns("dropshipper_profiles")}
        assert "trx_id_normalized" in {
            c["name"] for c in insp_reup.get_columns("dropshipper_topup_requests")
        }
    finally:
        engine.dispose()
