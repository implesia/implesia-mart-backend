"""Step 1 tests: storefront publish readiness, owner preview, 301 redirects & diagnostics."""

from __future__ import annotations

import importlib.util
import inspect as py_inspect
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_event import AuditAction, AuditEvent
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import DropshipperSubscription, SubscriptionStatus
from app.services.dropshipper_store_service import to_ascii_store_slug
from tests.conftest import TEST_PASSWORD


async def _register_customer(
    client: AsyncClient, *, phone: str, email: str, full_name: str = "Partner User"
) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": full_name,
            "phone": phone,
            "email": email,
            "password": TEST_PASSWORD,
        },
    )
    assert reg.status_code == 201, reg.text
    return {"Authorization": f"Bearer {reg.json()['access_token']}"}


async def _create_partner(
    client: AsyncClient,
    auth_headers: dict[str, str],
    *,
    phone: str,
    email: str,
    shop_name: str = "Bangla Bazar",
    approve: bool = True,
) -> tuple[dict[str, str], str]:
    headers = await _register_customer(client, phone=phone, email=email, full_name=shop_name)
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    apply_res = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": shop_name,
            "shop_phone": phone,
            "shop_address": "Mirpur, Dhaka",
            "nid_number": "1234567890",
            **nid_tokens,
            "payout_method": "bkash",
            "payout_account_number": phone,
            "policy_accepted": True,
            "payout_account_name": shop_name,
        },
    )
    assert apply_res.status_code == 201, apply_res.text
    profile_id = apply_res.json()["id"]
    if approve:
        appr = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
            headers=auth_headers,
        )
        assert appr.status_code == 200, appr.text
    return headers, profile_id


async def _create_dropship_product(
    client: AsyncClient,
    auth_headers: dict[str, str],
    *,
    title: str = "Electric Kettle Pro",
) -> dict[str, Any]:
    cat = await client.post(
        "/api/v1/admin/categories",
        headers=auth_headers,
        data={"payload": json.dumps({"name": f"Elec-{uuid.uuid4().hex[:6]}"})},
    )
    assert cat.status_code == 201, cat.text
    prod = await client.post(
        "/api/v1/admin/products",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": title,
                    "subtitle": "Fast boil",
                    "category_id": cat.json()["id"],
                    "price": 1500,
                    "cost_price": 700,
                    "quantity": 20,
                    "weight_grams": 800,
                    "image_src": "/media/products/kettle.jpg",
                    "published": True,
                    "allow_dropshipping": True,
                    "dropship_price": 900,
                    "min_sell_price": 1000,
                    "max_sell_price": 2500,
                }
            )
        },
    )
    assert prod.status_code == 201, prod.text
    return dict(prod.json())


def test_migration_0124_is_single_head_and_upgrade_downgrade_safe(tmp_path: Path) -> None:
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {r.revision for r in script.walk_revisions(head=heads[0], base="base")}
    assert "0124" in ancestors
    rev = script.get_revision("0124")
    assert rev is not None
    assert rev.down_revision == "0123"

    mig_path = backend_root / "alembic" / "versions" / "0124_storefront_publish_and_slug_history.py"
    spec = importlib.util.spec_from_file_location("mig_0124", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    src = py_inspect.getsource(mod.upgrade)
    assert "drop_table" not in src
    assert "drop_column" not in src
    assert "rename_" not in src

    # Test upgrade & downgrade on both an empty table and a table with existing rows
    for with_data in (False, True):
        db_file = tmp_path / f"mig_0124_{'data' if with_data else 'empty'}.db"
        engine = create_engine(f"sqlite:///{db_file}")
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TABLE dropshipper_stores ("
                        "id VARCHAR(36) PRIMARY KEY, "
                        "slug VARCHAR(80) NOT NULL, "
                        "is_published BOOLEAN NOT NULL DEFAULT 0)"
                    )
                )
                if with_data:
                    conn.execute(
                        text(
                            "INSERT INTO dropshipper_stores (id, slug, is_published) "
                            "VALUES ('11111111-1111-1111-1111-111111111111', 'existing-shop', 1)"
                        )
                    )

                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    mod.upgrade()

                insp = inspect(conn)
                cols = {c["name"] for c in insp.get_columns("dropshipper_stores")}
                assert "published_at" in cols
                assert "dropshipper_store_slug_redirects" in insp.get_table_names()

                if with_data:
                    row = conn.execute(
                        text("SELECT slug, is_published, published_at FROM dropshipper_stores")
                    ).one()
                    assert row[0] == "existing-shop"
                    assert bool(row[1]) is True
                    assert row[2] is None

                ctx_down = MigrationContext.configure(conn)
                with Operations.context(ctx_down):
                    mod.downgrade()

                insp_after = inspect(conn)
                assert "dropshipper_store_slug_redirects" not in insp_after.get_table_names()
                cols_after = {c["name"] for c in insp_after.get_columns("dropshipper_stores")}
                assert "published_at" not in cols_after
                if with_data:
                    row_after = conn.execute(text("SELECT slug FROM dropshipper_stores")).one()
                    assert row_after[0] == "existing-shop"
        finally:
            engine.dispose()


def test_bangla_and_non_ascii_shop_names_produce_valid_ascii_slug() -> None:
    bn_slug = to_ascii_store_slug("বাংলা বাজার")
    assert bn_slug.isascii()
    assert len(bn_slug) >= 3
    assert all(ch.islower() or ch.isdigit() or ch == "-" for ch in bn_slug)

    emoji_slug = to_ascii_store_slug("🛒✨")
    assert emoji_slug.startswith("shop-")
    assert emoji_slug.isascii()

    reserved_slug = to_ascii_store_slug("admin")
    assert reserved_slug.startswith("shop-")


async def test_publish_readiness_explicit_publish_unpublish_audit_and_preview(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    ds_headers, profile_id = await _create_partner(
        client,
        auth_headers,
        phone="01744100001",
        email="bb1@example.com",
        shop_name="Bangla Bazar",
        approve=True,
    )
    other_headers, _other_pid = await _create_partner(
        client,
        auth_headers,
        phone="01744100002",
        email="other1@example.com",
        shop_name="Other Store BD",
        approve=True,
    )

    # First load provisions draft store
    store_res = await client.get("/api/v1/dropshipper/store", headers=ds_headers)
    assert store_res.status_code == 200, store_res.text
    store = store_res.json()
    slug = store["slug"]
    assert slug == "bangla-bazar"
    assert store["is_published"] is False
    assert store["published_at"] is None
    assert store["publish_readiness"]["can_publish"] is False
    blocker_codes = [b["code"] for b in store["publish_readiness"]["blockers"]]
    assert "no_products" in blocker_codes

    # Draft is 404 for the public
    pub_draft = await client.get(f"/api/v1/public/stores/{slug}")
    assert pub_draft.status_code == 404

    # Owner preview works on draft; unauth gets 401; other partner cannot see this store
    preview_ok = await client.get("/api/v1/dropshipper/store/preview", headers=ds_headers)
    assert preview_ok.status_code == 200, preview_ok.text
    assert preview_ok.json()["slug"] == slug

    preview_unauth = await client.get("/api/v1/dropshipper/store/preview")
    assert preview_unauth.status_code == 401

    preview_other = await client.get("/api/v1/dropshipper/store/preview", headers=other_headers)
    assert preview_other.status_code == 200, preview_other.text
    assert preview_other.json()["slug"] != slug  # cross-partner isolation: only own draft store

    # Explicit publish fails with no_products + translated Bangla message (default)
    pub_blocked = await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    assert pub_blocked.status_code == 422, pub_blocked.text
    err = pub_blocked.json()["error"]
    assert err["code"] == "no_products"
    assert err["details"]["blockers"][0]["message_bn"]

    # Missing shop name and phone blockers
    clear_brand = await client.patch(
        "/api/v1/dropshipper/store",
        headers=ds_headers,
        json={"brand_config": {"shop_name": "", "phone": ""}},
    )
    assert clear_brand.status_code == 200, clear_brand.text
    readiness = (await client.get("/api/v1/dropshipper/store/readiness", headers=ds_headers)).json()
    codes = {b["code"] for b in readiness["blockers"]}
    assert {"no_products", "shop_name_missing", "shop_phone_missing"}.issubset(codes)

    # Restore shop name & phone and import a product
    restore = await client.patch(
        "/api/v1/dropshipper/store",
        headers=ds_headers,
        json={"brand_config": {"shop_name": "Bangla Bazar", "phone": "01744100001"}},
    )
    assert restore.status_code == 200
    product = await _create_dropship_product(client, auth_headers)
    imp = await client.post(
        "/api/v1/dropshipper/store/products",
        headers=ds_headers,
        json={"items": [{"product_id": product["id"], "selling_price": 1350}]},
    )
    assert imp.status_code == 201, imp.text

    # Owner preview lists draft products before publishing
    prev_prods = await client.get("/api/v1/dropshipper/store/preview/products", headers=ds_headers)
    assert prev_prods.status_code == 200
    assert prev_prods.json()["total"] == 1

    # Explicit publish now succeeds, sets published_at, logs audit event, and public resolves 200!
    pub_ok = await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    assert pub_ok.status_code == 200, pub_ok.text
    pub_store = pub_ok.json()
    assert pub_store["is_published"] is True
    assert pub_store["published_at"] is not None

    pub_live = await client.get(f"/api/v1/public/stores/{slug}")
    assert pub_live.status_code == 200, pub_live.text
    assert pub_live.json()["slug"] == slug
    assert pub_live.headers["cache-control"] == "private, no-store"
    assert "s-maxage" not in pub_live.headers["cache-control"]
    assert "stale-while-revalidate" not in pub_live.headers["cache-control"]
    assert pub_live.headers["cdn-cache-control"] == "no-store"
    assert pub_live.headers["cloudflare-cdn-cache-control"] == "no-store"

    pub_products = await client.get(f"/api/v1/public/stores/{slug}/products")
    assert pub_products.status_code == 200, pub_products.text
    assert pub_products.headers["cache-control"] == "private, no-store"

    pub_routing = await client.get(f"/api/v1/public/stores/{slug}/routing")
    assert pub_routing.status_code == 200, pub_routing.text
    assert pub_routing.headers["cache-control"] == "private, no-store"

    # Explicit unpublish returns to draft, clears published_at, public returns 404, audit recorded
    unpub = await client.post("/api/v1/dropshipper/store/unpublish", headers=ds_headers)
    assert unpub.status_code == 200, unpub.text
    assert unpub.json()["is_published"] is False
    assert unpub.json()["published_at"] is None
    unpublished = await client.get(f"/api/v1/public/stores/{slug}")
    assert unpublished.status_code == 404
    assert unpublished.headers["cache-control"] == "private, no-store"
    assert unpublished.headers["cdn-cache-control"] == "no-store"
    unpublished_routing = await client.get(f"/api/v1/public/stores/{slug}/routing")
    assert unpublished_routing.status_code == 404
    assert unpublished_routing.headers["cache-control"] == "private, no-store"

    audit_actions = list(
        (
            await db_session.scalars(
                select(AuditEvent.action).where(AuditEvent.target_id == store["id"])
            )
        ).all()
    )
    assert AuditAction.DROPSHIPPER_STORE_PUBLISHED.value in audit_actions
    assert AuditAction.DROPSHIPPER_STORE_UNPUBLISHED.value in audit_actions

    # Admin partner list & 360 overview expose store_slug, store_published, store_published_at
    await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    p_list = await client.get(f"/api/v1/admin/dropshipping/partners?q={slug}", headers=auth_headers)
    assert p_list.status_code == 200, p_list.text
    matched = [p for p in p_list.json()["items"] if p["id"] == profile_id][0]
    assert matched["store_slug"] == slug
    assert matched["store_published"] is True
    assert matched["store_published_at"] is not None

    ov = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/overview", headers=auth_headers
    )
    assert ov.status_code == 200
    assert ov.json()["store_published_at"] is not None


async def test_slug_change_301_redirect_suspended_404_and_other_store_unaffected(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    ds1_headers, pid1 = await _create_partner(
        client,
        auth_headers,
        phone="01744200001",
        email="slug1@example.com",
        shop_name="Alpha Mart",
    )
    ds2_headers, _pid2 = await _create_partner(
        client,
        auth_headers,
        phone="01744200002",
        email="slug2@example.com",
        shop_name="Beta Mart",
    )
    product = await _create_dropship_product(client, auth_headers, title="Heater X1")

    for hdrs in (ds1_headers, ds2_headers):
        await client.get("/api/v1/dropshipper/store", headers=hdrs)
        imp = await client.post(
            "/api/v1/dropshipper/store/products",
            headers=hdrs,
            json={"items": [{"product_id": product["id"], "selling_price": 1400}]},
        )
        assert imp.status_code == 201
        pub = await client.post("/api/v1/dropshipper/store/publish", headers=hdrs)
        assert pub.status_code == 200

    # Rename Alpha Mart slug -> alpha-electronics
    ren = await client.patch(
        "/api/v1/dropshipper/store",
        headers=ds1_headers,
        json={"slug": "alpha-electronics"},
    )
    assert ren.status_code == 200, ren.text
    assert ren.json()["slug"] == "alpha-electronics"

    # Old slug returns 301 permanent redirect with Location and X-Store-Redirect-Slug
    old_res = await client.get("/api/v1/public/stores/alpha-mart", follow_redirects=False)
    assert old_res.status_code == 301, old_res.text
    assert old_res.headers["x-store-redirect-slug"] == "alpha-electronics"
    assert old_res.headers["location"].endswith("/api/v1/public/stores/alpha-electronics")

    # New slug resolves 200
    new_res = await client.get("/api/v1/public/stores/alpha-electronics")
    assert new_res.status_code == 200

    # Other partner cannot hijack the historical slug
    hijack = await client.patch(
        "/api/v1/dropshipper/store",
        headers=ds2_headers,
        json={"slug": "alpha-mart"},
    )
    assert hijack.status_code == 409

    # Other store stays unaffected
    beta_res = await client.get("/api/v1/public/stores/beta-mart")
    assert beta_res.status_code == 200

    # Suspending partner 1 makes current, old redirect, and incomplete-checkout return 404
    susp = await client.post(
        f"/api/v1/admin/dropshipping/partners/{pid1}/suspend",
        headers=auth_headers,
        json={"reason": "Verification hold"},
    )
    assert susp.status_code == 200
    assert (await client.get("/api/v1/public/stores/alpha-electronics")).status_code == 404
    assert (
        await client.get("/api/v1/public/stores/alpha-mart", follow_redirects=False)
    ).status_code == 404
    ic = await client.post(
        "/api/v1/public/stores/alpha-electronics/incomplete-checkout",
        json={"phone": "01711223344", "customer_name": "Test"},
    )
    assert ic.status_code == 404

    # Suspended partner's Studio store GET still loads read-only with partner_suspended blocker
    susp_studio = await client.get("/api/v1/dropshipper/store", headers=ds1_headers)
    assert susp_studio.status_code == 200
    assert any(
        b["code"] == "partner_suspended"
        for b in susp_studio.json()["publish_readiness"]["blockers"]
    )
    susp_pub = await client.post("/api/v1/dropshipper/store/publish", headers=ds1_headers)
    assert susp_pub.status_code == 422
    assert susp_pub.json()["error"]["code"] == "partner_suspended"

    # Beta Mart is still live and unaffected
    assert (await client.get("/api/v1/public/stores/beta-mart")).status_code == 200


async def test_plan_hold_blocker_and_admin_store_diagnostic(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Pending partner diagnostic shows partner_not_approved + store_missing
    pending_headers, pending_pid = await _create_partner(
        client,
        auth_headers,
        phone="01744300001",
        email="pend1@example.com",
        shop_name="Pending Shop BD",
        approve=False,
    )
    diag_pending = await client.get(
        "/api/v1/admin/dropshipping/store-diagnostic?slug=pending-shop-bd",
        headers=auth_headers,
    )
    assert diag_pending.status_code == 200, diag_pending.text
    dp = diag_pending.json()
    assert dp["matched_by"] == "profile_shop_slug"
    assert dp["store_exists"] is False
    assert dp["public_visible"] is False
    assert "partner_not_approved" in dp["failing_conditions"]
    assert "store_missing" in dp["failing_conditions"]

    # Non-admin customer gets 403 on diagnostic
    forbidden = await client.get(
        f"/api/v1/admin/dropshipping/store-diagnostic?profile_id={pending_pid}",
        headers=pending_headers,
    )
    assert forbidden.status_code == 403

    # Approved partner with expired paid subscription gets plan_hold blocker
    ds_headers, pid = await _create_partner(
        client,
        auth_headers,
        phone="01744300002",
        email="planhold@example.com",
        shop_name="Plan Hold Shop",
        approve=True,
    )
    product = await _create_dropship_product(client, auth_headers, title="Stove M1")
    await client.get("/api/v1/dropshipper/store", headers=ds_headers)
    await client.post(
        "/api/v1/dropshipper/store/products",
        headers=ds_headers,
        json={"items": [{"product_id": product["id"], "selling_price": 1200}]},
    )

    plans = (await client.get("/api/v1/public/dropshipping/plans")).json()["items"]
    growth_id = next(p["id"] for p in plans if p["slug"] == "growth")
    store_row = await db_session.scalar(
        select(DropshipperStore).where(DropshipperStore.slug == "plan-hold-shop")
    )
    assert store_row is not None
    past_end = datetime.now(UTC) - timedelta(days=10)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=store_row.dropshipper_id,
            plan_id=uuid.UUID(growth_id),
            billing_cycle="monthly",
            status=SubscriptionStatus.EXPIRED.value,
            auto_renew=False,
            current_period_start=past_end - timedelta(days=30),
            current_period_end=past_end,
            grace_ends_at=past_end + timedelta(days=3),
        )
    )
    await db_session.commit()

    pub_hold = await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    assert pub_hold.status_code == 422, pub_hold.text
    assert pub_hold.json()["error"]["code"] == "plan_hold"

    # Admin diagnostic on draft store reports not_published
    diag_draft = await client.get(
        f"/api/v1/admin/dropshipping/store-diagnostic?profile_id={pid}",
        headers=auth_headers,
    )
    assert diag_draft.status_code == 200
    dd = diag_draft.json()
    assert dd["store_exists"] is True
    assert dd["store_slug"] == "plan-hold-shop"
    assert dd["is_published"] is False
    assert dd["public_visible"] is False
    assert "not_published" in dd["failing_conditions"]
