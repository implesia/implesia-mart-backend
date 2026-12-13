"""Postgres integration test for full Phase 1-7 migration chain (0147 -> 0152 -> 0147 -> 0152)."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import quote_plus

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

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


def _db_url(db_name: str) -> str:
    user = quote_plus(settings.postgres_user)
    password = quote_plus(settings.postgres_password)
    return (
        f"postgresql+asyncpg://{user}:{password}"
        f"@{settings.postgres_host}:{settings.postgres_port}/{db_name}"
    )


async def _get_columns(db_url: str, table_name: str) -> set[str]:
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(
                lambda sync_conn: {c["name"] for c in sa.inspect(sync_conn).get_columns(table_name)}
            )
    finally:
        await engine.dispose()


async def test_phase8_pg_migration_chain_0147_to_0152_round_trip(
    integration_database: str,
) -> None:
    """Run 0001 -> 0152 -> downgrade 0147 -> upgrade 0152 on an isolated throwaway Postgres DB."""
    # `integration_database` ensures PostgreSQL is available (or skips cleanly when unavailable).
    assert integration_database

    isolated_db = f"implesia_mart_p8_mig_{uuid.uuid4().hex[:8]}"
    admin_conn = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password,
        database=settings.postgres_db,
        timeout=5,
    )
    try:
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{isolated_db}" WITH (FORCE)')
        await admin_conn.execute(f'CREATE DATABASE "{isolated_db}"')
    finally:
        await admin_conn.close()

    isolated_url = _db_url(isolated_db)
    try:
        # 1. Fresh full upgrade from empty DB -> head (0152)
        _run_alembic(isolated_url, "upgrade", "head")
        assert "default_language" in await _get_columns(isolated_url, "dropshipper_stores")
        assert {"contact_email", "nid_number_normalized"}.issubset(
            await _get_columns(isolated_url, "dropshipper_profiles")
        )
        assert {"trx_id_normalized", "idempotency_key"}.issubset(
            await _get_columns(isolated_url, "dropshipper_topup_requests")
        )

        # 2. Downgrade all Phase 1–7 migrations back to Phase 0 baseline (0147)
        _run_alembic(isolated_url, "downgrade", "0147")
        assert "default_language" not in await _get_columns(isolated_url, "dropshipper_stores")
        assert "contact_email" not in await _get_columns(isolated_url, "dropshipper_profiles")
        assert "nid_number_normalized" not in await _get_columns(
            isolated_url, "dropshipper_profiles"
        )
        assert "trx_id_normalized" not in await _get_columns(
            isolated_url, "dropshipper_topup_requests"
        )

        # 3. Re-upgrade cleanly back to head (0152)
        _run_alembic(isolated_url, "upgrade", "head")
        assert "default_language" in await _get_columns(isolated_url, "dropshipper_stores")
        assert {"contact_email", "nid_number_normalized"}.issubset(
            await _get_columns(isolated_url, "dropshipper_profiles")
        )
        assert {"trx_id_normalized", "idempotency_key"}.issubset(
            await _get_columns(isolated_url, "dropshipper_topup_requests")
        )
    finally:
        cleanup_conn = await asyncpg.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            user=settings.postgres_user,
            password=settings.postgres_password,
            database=settings.postgres_db,
            timeout=5,
        )
        try:
            await cleanup_conn.execute(f'DROP DATABASE IF EXISTS "{isolated_db}" WITH (FORCE)')
        finally:
            await cleanup_conn.close()
