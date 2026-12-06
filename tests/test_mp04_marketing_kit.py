"""Tests for Phase 4 / F2 — Marketing Kit per Product (captions, zip, tracking, UTM, 0139)."""

from __future__ import annotations

import importlib.util
import io
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import (
    DropshipperMarketingEvent,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
)
from app.models.order import Order
from app.models.product import Product
from app.models.user import User, UserRole
from app.services.dropship_marketing_kit_service import (
    build_store_base_url,
    build_store_product_utm_url,
    generate_bangla_captions,
)
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0139_PATH = BACKEND_ROOT / "alembic" / "versions" / "0146_marketing_kit_tracking.py"


def _load_0139() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0139_marketing_kit", MIGRATION_0139_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _seed_partner_store_and_product(
    db: AsyncSession,
    *,
    is_published: bool = True,
    selling_price: int | None = 1450,
    image_src: str = "",
) -> tuple[User, str, DropshipperStore, Product]:
    uid = uuid.uuid4().hex[:8]
    email = f"mkt-{uid}@example.com"
    digits_suffix = "".join(str(int(c, 16) % 10) for c in uid[:8])
    user = User(
        email=email,
        full_name="Marketing Partner",
        phone=f"017{digits_suffix}",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=f"shop-{uid}",
        shop_name=f"Tech Shop {uid}",
        shop_phone="01711223344",
        available_balance=5000,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"shop-{uid}",
        brand_config={"shop_name": f"Tech Shop {uid}"},
        is_published=is_published,
    )
    db.add(store)
    await db.flush()

    product = Product(
        title=f"Smart Earbuds Pro {uid}",
        slug=f"smart-earbuds-pro-{uid}",
        price=1500,
        dropship_price=950,
        min_sell_price=1200,
        quantity=50,
        status="available",
        published=True,
        allow_dropshipping=True,
        image_src=image_src,
        content={
            "highlights": [
                "Active Noise Cancellation (ANC)",
                "30 Hours Battery Backup",
                "Type-C Fast Charging",
            ],
            "gallery": [image_src] if image_src else [],
        },
    )
    db.add(product)
    await db.flush()

    if selling_price is not None:
        db.add(
            DropshipperStoreProduct(
                store_id=store.id,
                product_id=product.id,
                selling_price=selling_price,
            )
        )
    await db.commit()
    return user, email, store, product


async def _login_partner(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_migration_0139_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "mig0139.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id CHAR(36) PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE products (id CHAR(36) PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_plans (id CHAR(36) PRIMARY KEY, code VARCHAR(32))"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_profiles (id CHAR(36) PRIMARY KEY, user_id CHAR(36))"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE orders ("
                "id CHAR(36) PRIMARY KEY, number VARCHAR(32), dropshipper_id CHAR(36))"
            )
        )

        mod = _load_0139()
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        assert "dropshipper_marketing_events" in insp.get_table_names()
        plan_cols = {c["name"] for c in insp.get_columns("dropshipper_plans")}
        assert "allow_marketing_kit" in plan_cols
        prof_cols = {c["name"] for c in insp.get_columns("dropshipper_profiles")}
        assert "marketing_footer" in prof_cols
        order_cols = {c["name"] for c in insp.get_columns("orders")}
        assert {"utm_source", "utm_medium", "utm_campaign", "utm_content"} <= order_cols

        with Operations.context(ctx):
            mod.downgrade()

        insp_after = sa.inspect(conn)
        assert "dropshipper_marketing_events" not in insp_after.get_table_names()
    engine.dispose()


def test_store_url_and_bangla_captions_helpers() -> None:
    assert (
        build_store_base_url("my-shop", origin="https://implesiamart.com")
        == "https://implesiamart.com/s/my-shop"
    )
    assert (
        build_store_base_url("my-shop", custom_domain="shop.example.com")
        == "https://shop.example.com"
    )
    utm_url = build_store_product_utm_url(
        "my-shop",
        "earbuds-x",
        channel="whatsapp",
        origin="https://implesiamart.com",
    )
    assert utm_url.startswith("https://implesiamart.com/s/my-shop/products/earbuds-x?")
    assert "utm_source=whatsapp" in utm_url
    assert "utm_medium=share" in utm_url
    assert "utm_campaign=kit" in utm_url
    assert "utm_content=whatsapp" in utm_url

    captions = generate_bangla_captions(
        title="Wireless Neckband Pro",
        price=1450,
        highlights=["ANC Support", "30h Battery", "Fast Charge"],
        delivery_line_bn="সারা বাংলাদেশে ক্যাশ অন ডেলিভারি",
        store_url=utm_url,
        shop_name="Dhaka Tech Hub",
        shop_phone="01711223344",
        footer="অর্ডার করতে ইনবক্স করুন!",
    )
    assert [c.style for c in captions] == ["short", "detailed", "offer"]
    for cap in captions:
        assert "Wireless Neckband Pro" in cap.text
        assert "৳1,450" in cap.text
        assert "অর্ডার করতে ইনবক্স করুন!" in cap.text
        # Never leaks wholesale/supplier internal terminology
        assert "wholesale" not in cap.text.lower()
        assert "supplier" not in cap.text.lower()


@pytest.mark.anyio
async def test_marketing_kit_detail_footer_zip_and_warnings(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed a local media image in MEDIA_ROOT so zip download streams real image bytes
    monkeypatch.setattr(settings, "media_root", str(tmp_path))
    img_dir = tmp_path / "products"
    img_dir.mkdir(parents=True, exist_ok=True)
    img_file = img_dir / "earbuds.jpg"
    img_file.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEGDATA1234567890")

    _user, email, _store, product = await _seed_partner_store_and_product(
        db_session,
        is_published=True,
        selling_price=1450,
        image_src="/media/products/earbuds.jpg",
    )
    headers = await _login_partner(client, email)

    # 1. Fetch marketing kit detail
    res = await client.get(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}",
        headers=headers,
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["selling_price"] == 1450
    assert data["store_published"] is True
    assert data["store_disabled_reason"] is None
    assert data["price_warning"] is None
    assert len(data["captions"]) == 3
    assert len(data["media"]) >= 1
    assert data["ai_generation_enabled"] is False

    # 2. Save custom marketing footer & verify it appears in captions
    footer_res = await client.patch(
        "/api/v1/dropshipper/marketing-kit/footer",
        json={"marketing_footer": "ক্যাশ অন ডেলিভারি সারা বাংলাদেশে!"},
        headers=headers,
    )
    assert footer_res.status_code == 200
    assert footer_res.json()["marketing_footer"] == "ক্যাশ অন ডেলিভারি সারা বাংলাদেশে!"

    res2 = await client.get(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}",
        headers=headers,
    )
    assert res2.status_code == 200
    assert "ক্যাশ অন ডেলিভারি সারা বাংলাদেশে!" in res2.json()["captions"][0]["text"]

    # 3. Download streaming zip (contains UTF-8 caption.txt + clean image filename)
    zip_res = await client.get(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}/download.zip",
        headers=headers,
    )
    assert zip_res.status_code == 200, zip_res.text
    assert zip_res.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
        names = zf.namelist()
        assert "caption.txt" in names
        caption_txt = zf.read("caption.txt").decode("utf-8-sig")
        assert product.title in caption_txt
        assert "ক্যাশ অন ডেলিভারি সারা বাংলাদেশে!" in caption_txt
        image_entries = [n for n in names if n.endswith(".jpg")]
        assert len(image_entries) == 1
        assert zf.read(image_entries[0]) == b"\xff\xd8\xff\xe0FAKEJPEGDATA1234567890"

    # 4. Record explicit share event
    share_res = await client.post(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}/share",
        json={"channel": "facebook"},
        headers=headers,
    )
    assert share_res.status_code == 202, share_res.text
    assert share_res.json()["shares"] >= 2  # 1 zip_download + 1 facebook


@pytest.mark.anyio
async def test_marketing_kit_unpublished_store_and_missing_price_warnings(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _user, email, _store, product = await _seed_partner_store_and_product(
        db_session,
        is_published=False,
        selling_price=None,
        image_src="",
    )
    headers = await _login_partner(client, email)

    res = await client.get(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}",
        headers=headers,
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["store_published"] is False
    assert data["store_disabled_reason"] is not None
    assert data["price_warning"] is not None
    assert data["media"] == []


@pytest.mark.anyio
async def test_public_visit_beacon_dedupe_bot_filter_and_order_utm_attribution(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, email, store, product = await _seed_partner_store_and_product(
        db_session,
        is_published=True,
        selling_price=1600,
    )
    headers = await _login_partner(client, email)

    # 1. Bot user-agent is ignored
    bot_res = await client.post(
        f"/api/v1/public/stores/{store.slug}/marketing-visit",
        json={
            "product_slug": product.slug,
            "channel": "facebook",
            "session_key": "sess-bot-1",
        },
        headers={"User-Agent": "facebookexternalhit/1.1"},
    )
    assert bot_res.status_code == 202
    assert bot_res.json()["recorded"] is False

    # 2. Real browser visit is recorded once and deduped for same session_key
    human_ua = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0"
    v1 = await client.post(
        f"/api/v1/public/stores/{store.slug}/marketing-visit",
        json={
            "product_slug": product.slug,
            "channel": "facebook",
            "session_key": "sess-human-abc",
        },
        headers={"User-Agent": human_ua},
    )
    assert v1.status_code == 202
    assert v1.json()["recorded"] is True

    v2 = await client.post(
        f"/api/v1/public/stores/{store.slug}/marketing-visit",
        json={
            "product_slug": product.slug,
            "channel": "facebook",
            "session_key": "sess-human-abc",
        },
        headers={"User-Agent": human_ua},
    )
    assert v2.status_code == 202
    assert v2.json()["recorded"] is False

    # Verify zero PII stored on event row
    events = (
        await db_session.scalars(
            select(DropshipperMarketingEvent).where(
                DropshipperMarketingEvent.dropshipper_id == user.id,
                DropshipperMarketingEvent.event_type == "visit",
            )
        )
    ).all()
    assert len(events) == 1
    assert events[0].session_hash is not None
    assert "sess-human-abc" not in events[0].session_hash

    # 3. Record a share so product appears in "Most Shared"
    await client.post(
        f"/api/v1/dropshipper/marketing-kit/products/{product.id}/share",
        json={"channel": "whatsapp"},
        headers=headers,
    )

    # 4. Place storefront order with first-touch UTM params
    order_res = await client.post(
        f"/api/v1/public/stores/{store.slug}/orders",
        json={
            "items": [{"product_id": str(product.id), "quantity": 1}],
            "district": "Dhaka",
            "area": "Dhanmondi",
            "delivery_zone": "inside",
            "customer_name": "Rafiqul Islam",
            "phone": "01712345678",
            "address": "House 12, Road 5, Dhanmondi",
            "utm_source": "facebook",
            "utm_medium": "share",
            "utm_campaign": "kit",
            "utm_content": "facebook",
        },
        headers={"Idempotency-Key": f"mkt-order-{uuid.uuid4().hex[:8]}"},
    )
    assert order_res.status_code == 201, order_res.text
    order_number = order_res.json()["order_number"]

    order_row = await db_session.scalar(select(Order).where(Order.number == order_number))
    assert order_row is not None
    assert order_row.utm_source == "facebook"
    assert order_row.utm_medium == "share"
    assert order_row.utm_campaign == "kit"
    assert order_row.utm_content == "facebook"

    # 5. Partner dashboard marketing stats shows shares, visits, attributed orders, and most_shared
    stats_res = await client.get(
        "/api/v1/dropshipper/marketing-kit/stats",
        headers=headers,
    )
    assert stats_res.status_code == 200, stats_res.text
    st = stats_res.json()
    assert st["total_shares"] >= 1
    assert st["total_visits"] == 1
    assert st["total_attributed_orders"] == 1
    assert len(st["most_shared"]) == 1
    assert st["most_shared"][0]["product_id"] == str(product.id)
    assert st["most_shared"][0]["attributed_orders"] == 1
