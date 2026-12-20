"""QA Phase 8 — Regression tests for migration chain 0147..0152 and audit TC-12/13/14/17/18."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.exceptions import AppError
from app.db.base import Base
from app.models.dropshipper_hybrid import DropshipperExternalProduct, DropshipperIncompleteOrder
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile
from app.models.user import User
from app.schemas.dropshipping import DropshipperPayoutCreateRequest
from app.services import (
    dropship_wallet_service,
    dropshipper_hybrid_service,
    dropshipper_store_service,
)
from app.services.turnstile import verify_checkout


async def _make_partner(
    db: AsyncSession,
    *,
    status: str = "approved",
    slug_prefix: str = "p8",
) -> tuple[User, DropshipperProfile, DropshipperStore]:
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"{slug_prefix}-{uid}@example.com",
        password_hash="x",
        full_name=f"Partner {uid}",
        phone=f"017{uuid.uuid4().int % 100_000_000:08d}",
        role="customer",
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        shop_slug=f"{slug_prefix}-{uid}",
        shop_name=f"Shop {uid}",
        shop_phone="01700000000",
        status=status,
        payout_method="bkash",
        payout_account_number="01700000000",
        payout_account_name="Partner",
        available_balance=2000,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"{slug_prefix}-{uid}",
        is_published=True,
        brand_config={"shop_name": f"Shop {uid}", "phone": "01700000000"},
    )
    db.add(store)
    await db.flush()
    return user, profile, store


def test_phase8_alembic_single_head_and_0147_to_0152_chain_sqlite(tmp_path: Path) -> None:
    """Task 3: single Alembic head and full 0152 -> downgrade 0147 -> upgrade 0152 chain."""
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))

    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    assert "0152" in ancestors
    chain = [rev.revision for rev in script.iterate_revisions("0152", "0147")]
    assert chain == ["0152", "0151", "0150", "0149", "0148"]

    revisions = [script.get_revision(rev_id) for rev_id in ("0148", "0149", "0150", "0151", "0152")]
    modules = [rev.module for rev in revisions if rev is not None]
    assert len(modules) == 5

    db_file = tmp_path / "phase8_chain.sqlite3"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    try:
        Base.metadata.create_all(engine)

        # Verify head columns exist
        assert "default_language" in {
            c["name"] for c in sa.inspect(engine).get_columns("dropshipper_stores")
        }
        assert {"contact_email", "nid_number_normalized"}.issubset(
            {c["name"] for c in sa.inspect(engine).get_columns("dropshipper_profiles")}
        )
        assert {"trx_id_normalized", "idempotency_key"}.issubset(
            {c["name"] for c in sa.inspect(engine).get_columns("dropshipper_topup_requests")}
        )

        # Downgrade 0152 -> 0151 -> 0150 -> 0149 -> 0148 (back to 0147 baseline)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in reversed(modules):
                    mod.downgrade()

        assert "default_language" not in {
            c["name"] for c in sa.inspect(engine).get_columns("dropshipper_stores")
        }
        assert "contact_email" not in {
            c["name"] for c in sa.inspect(engine).get_columns("dropshipper_profiles")
        }
        assert "trx_id_normalized" not in {
            c["name"] for c in sa.inspect(engine).get_columns("dropshipper_topup_requests")
        }

        # Re-upgrade 0148 -> 0149 -> 0150 -> 0151 -> 0152 cleanly
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        assert "default_language" in {
            c["name"] for c in sa.inspect(engine).get_columns("dropshipper_stores")
        }
        assert {"contact_email", "nid_number_normalized"}.issubset(
            {c["name"] for c in sa.inspect(engine).get_columns("dropshipper_profiles")}
        )
        assert {"trx_id_normalized", "idempotency_key"}.issubset(
            {c["name"] for c in sa.inspect(engine).get_columns("dropshipper_topup_requests")}
        )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_tc12_idor_partner_cannot_access_other_partners_resources(
    db_session: AsyncSession,
) -> None:
    """Audit TC-12: Partner A cannot access Partner B's external product or incomplete order."""
    user_a, _prof_a, _store_a = await _make_partner(db_session, slug_prefix="idora")
    user_b, _prof_b, store_b = await _make_partner(db_session, slug_prefix="idorb")

    ext_b = DropshipperExternalProduct(
        dropshipper_id=user_b.id,
        store_id=store_b.id,
        slug=f"ext-b-{uuid.uuid4().hex[:6]}",
        title="Partner B Secret Product",
        price=900,
        cost_price=400,
        stock=10,
        is_active=True,
    )
    inc_b = DropshipperIncompleteOrder(
        dropshipper_id=user_b.id,
        store_id=store_b.id,
        customer_name="Shopper B",
        phone="01711111111",
        district="Dhaka",
        items_json=[{"title": "Item B", "quantity": 1, "unit_price": 900}],
        estimated_total=900,
        status="open",
    )
    db_session.add_all([ext_b, inc_b])
    await db_session.flush()

    with pytest.raises(AppError) as ext_err:
        await dropshipper_hybrid_service.get_external_product(db_session, user_a, ext_b.id)
    assert ext_err.value.status_code == 404

    with pytest.raises(AppError) as inc_err:
        await dropshipper_hybrid_service.get_incomplete_order(db_session, user_a, inc_b.id)
    assert inc_err.value.status_code in (403, 404)


@pytest.mark.asyncio
async def test_tc13_pending_partner_gets_403_on_partner_actions(
    db_session: AsyncSession,
) -> None:
    """Audit TC-13: Pending (unapproved) partner is blocked with 403 on payout/store actions."""
    pending_user, _prof, _store = await _make_partner(
        db_session, status="pending", slug_prefix="pend"
    )

    with pytest.raises(AppError) as err:
        await dropship_wallet_service.create_payout_request(
            db_session,
            pending_user,
            DropshipperPayoutCreateRequest(amount=500),
        )
    assert err.value.status_code == 403


@pytest.mark.asyncio
async def test_tc14_payout_edge_values_rejected(
    db_session: AsyncSession,
) -> None:
    """Audit TC-14: Payout amounts <= 0 or below minimum threshold are rejected."""
    user, _prof, _store = await _make_partner(db_session, slug_prefix="payedge")

    for bad_amount in (0, -100, 100):
        with pytest.raises((AppError, ValueError)):
            payload = DropshipperPayoutCreateRequest(amount=bad_amount)
            await dropship_wallet_service.create_payout_request(db_session, user, payload)


@pytest.mark.asyncio
async def test_tc17_draft_preview_requires_valid_token(
    db_session: AsyncSession,
    client: AsyncClient,
) -> None:
    """Audit TC-17: Public draft-preview rejects missing or forged tokens (no draft leak)."""
    _user, _prof, store = await _make_partner(db_session, slug_prefix="draftleak")
    await db_session.commit()

    resp_missing = await client.get(f"/api/v1/public/stores/{store.slug}/draft-preview")
    assert resp_missing.status_code in (401, 403, 422)

    with pytest.raises(AppError) as err:
        await dropshipper_store_service.public_get_draft_preview(
            db_session, store.slug, "forged-invalid-token"
        )
    assert err.value.status_code in (401, 403, 404)


@pytest.mark.asyncio
async def test_tc18_turnstile_missing_token_rejected_with_bilingual_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit TC-18: Turnstile enforcement rejects missing token with bilingual error."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "turnstile_secret_key", "test-secret-key")
    req = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 12345)})
    with pytest.raises(AppError) as err:
        await verify_checkout(req, None)
    assert err.value.status_code == 400
    assert err.value.code == "turnstile_failed"
    assert err.value.message
    assert err.value.message_bn
