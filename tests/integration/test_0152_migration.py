"""Postgres integration test for migration 0152 (dropshipper_stores.default_language)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.postgres

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _load_0152():
    path = BACKEND_ROOT / "alembic" / "versions" / "0152_store_default_language.py"
    spec = importlib.util.spec_from_file_location("mig_0152_pg", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_0152_upgrade_downgrade_upgrade_postgres(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    mig = _load_0152()
    async with pg() as session:
        conn = await session.connection()

        def _check_cycle(sync_conn: sa.Connection) -> None:
            inspector = sa.inspect(sync_conn)
            cols = {c["name"] for c in inspector.get_columns("dropshipper_stores")}
            assert "default_language" in cols

            with Operations.context(MigrationContext.configure(sync_conn)):
                mig.downgrade()
            cols_down = {c["name"] for c in sa.inspect(sync_conn).get_columns("dropshipper_stores")}
            assert "default_language" not in cols_down

            with Operations.context(MigrationContext.configure(sync_conn)):
                mig.upgrade()
            cols_up = {c["name"] for c in sa.inspect(sync_conn).get_columns("dropshipper_stores")}
            assert "default_language" in cols_up

        await conn.run_sync(_check_cycle)
        await session.commit()
