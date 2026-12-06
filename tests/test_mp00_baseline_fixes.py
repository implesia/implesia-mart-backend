"""Phase 0 (MP00) baseline fixes tests:
1. Money & data safety:
   - Payouts only go to partner's verified payout account (mismatch/pending/missing rejected)
   - Dropship orders cannot be hard-deleted (superadmin impact-delete); retail unchanged
   - WebSocket rejects unknown Origin headers and accepts allowed Origins
2. One-click CMS Dropshipping link (header/mobile + footer):
   - Idempotent, append-only, preserves saved order, detects existing link under any label (bn/en),
     handles empty footer sections, undoable, audited
3. Read-only smoke check assertions:
   - No public /media NID URLs in admin/partner dropshipping APIs
   - Published store returns 200, unpublished store returns 404
   - Admin Orders filters (status, date, search) return expected results
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.v1.endpoints.ws import _is_allowed_ws_origin
from app.core.config import settings
from app.core.security import hash_password
from app.main import app
from app.models.audit_event import AuditEvent
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order, OrderStatus
from app.models.site_footer import SiteFooter
from app.models.site_header import SiteHeader
from app.models.user import User, UserRole
from scripts.smoke_check_readonly import find_public_media_nid_urls
from tests.conftest import TEST_PASSWORD


async def _seed_superadmin_and_partner(
    db: AsyncSession,
    *,
    suffix: str,
    available_balance: int = 2000,
    payout_number: str = "01711002233",
    payout_change_pending: bool = False,
) -> tuple[User, User, DropshipperProfile]:
    admin = User(
        email=f"mp00-admin-{suffix}@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        full_name="MP00 SuperAdmin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        email=f"mp00-partner-{suffix}@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        full_name="MP00 Partner",
        phone=f"017{uuid.uuid4().int % 10**8:08d}",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_name=f"MP00 Shop {suffix}",
        shop_slug=f"mp00-shop-{suffix}",
        shop_phone="01711223344",
        shop_address="Dhaka",
        nid_number="1234567890",
        nid_front_url="",
        nid_back_url="",
        nid_front_key=f"kyc/{partner.id}/front.jpg",
        nid_back_key=f"kyc/{partner.id}/back.jpg",
        payout_method="bkash",
        payout_account_number=payout_number,
        payout_account_name="MP00 Partner",
        payout_account_change_pending=payout_change_pending,
        available_balance=available_balance,
    )
    db.add(profile)
    await db.commit()
    return admin, partner, profile


async def _admin_headers(client: AsyncClient, admin: User) -> dict[str, str]:
    r = await client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": TEST_PASSWORD},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _partner_headers(client: AsyncClient, partner: User) -> dict[str, str]:
    r = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": partner.email, "password": TEST_PASSWORD},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.asyncio
async def test_payout_only_to_verified_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _admin, partner, profile = await _seed_superadmin_and_partner(
        db_session, suffix="pay1", available_balance=2000, payout_number="01711002233"
    )
    hdrs = await _partner_headers(client, partner)

    r_mismatch = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 500, "payout_account_number": "01999888777"},
        headers=hdrs,
    )
    assert r_mismatch.status_code == 422, r_mismatch.text
    assert r_mismatch.json()["error"]["code"] in {
        "payout_account_mismatch",
        "payout_account_not_verified",
    }

    r_method = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 500, "payout_method": "nagad"},
        headers=hdrs,
    )
    assert r_method.status_code == 422, r_method.text
    assert r_method.json()["error"]["code"] in {
        "payout_account_mismatch",
        "payout_account_not_verified",
    }

    r_ok = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 500},
        headers=hdrs,
    )
    assert r_ok.status_code == 201, r_ok.text
    assert r_ok.json()["payout_account_number"] == "01711002233"
    assert r_ok.json()["payout_method"] == "bkash"

    profile.payout_account_change_pending = True
    await db_session.commit()
    r_pending = await client.post(
        "/api/v1/dropshipper/payouts",
        json={"amount": 500},
        headers=hdrs,
    )
    assert r_pending.status_code == 422, r_pending.text
    assert r_pending.json()["error"]["code"] == "payout_account_pending_verification"


@pytest.mark.asyncio
async def test_dropship_order_cannot_be_hard_deleted_retail_still_works(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    admin, partner, _profile = await _seed_superadmin_and_partner(db_session, suffix="ord1")
    admin_hdrs = await _admin_headers(client, admin)

    ds_order = Order(
        number=f"IMP-DS-{uuid.uuid4().hex[:6].upper()}",
        customer_name="DS Buyer",
        phone="01711112222",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
        delivery_zone="inside",
        source="direct",
        channel="dropship",
        origin="online",
        dropshipper_id=partner.id,
        status=OrderStatus.CONFIRMED.value,
        subtotal=1000,
        shipping=60,
        total=1060,
        due_amount=1060,
    )
    retail_order = Order(
        number=f"IMP-RT-{uuid.uuid4().hex[:6].upper()}",
        customer_name="Retail Buyer",
        phone="01733334444",
        district="Dhaka",
        area="Uttara",
        address="House 2",
        delivery_zone="inside",
        source="cart",
        channel="web",
        origin="online",
        status=OrderStatus.CONFIRMED.value,
        subtotal=800,
        shipping=60,
        total=860,
        due_amount=860,
    )
    db_session.add_all([ds_order, retail_order])
    await db_session.commit()
    ds_order_id = ds_order.id
    retail_order_id = retail_order.id

    r_imp = await client.get(
        f"/api/v1/admin/orders/{ds_order_id}/delete-impact",
        headers=admin_hdrs,
    )
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["can_delete"] is False
    assert r_imp.json()["delete_blocked_reason"]

    r_del = await client.request(
        "DELETE",
        f"/api/v1/admin/orders/{ds_order_id}",
        json={"confirm": True, "reconcile_stock": True, "reason": "Testing guard"},
        headers=admin_hdrs,
    )
    assert r_del.status_code == 422, r_del.text
    assert r_del.json()["error"]["code"] == "dropship_order_hard_delete_forbidden"
    assert await db_session.get(Order, ds_order_id) is not None

    r_rt_imp = await client.get(
        f"/api/v1/admin/orders/{retail_order_id}/delete-impact",
        headers=admin_hdrs,
    )
    assert r_rt_imp.status_code == 200
    assert r_rt_imp.json()["can_delete"] is True

    r_rt_del = await client.request(
        "DELETE",
        f"/api/v1/admin/orders/{retail_order_id}",
        json={"confirm": True, "reconcile_stock": True, "reason": "Duplicate test order"},
        headers=admin_hdrs,
    )
    assert r_rt_del.status_code == 200, r_rt_del.text


def test_websocket_rejects_unknown_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "cors_origins", ["https://mart.implesia.com"])
    monkeypatch.setattr(settings, "admin_base_url", "https://mart.implesia.com")

    assert _is_allowed_ws_origin("https://mart.implesia.com") is True
    assert _is_allowed_ws_origin("https://mart.implesia.com/") is True
    assert _is_allowed_ws_origin("https://evil.example.com") is False

    ticket = "mp00-test-ticket"
    with (
        TestClient(app) as tc,
        pytest.raises((WebSocketDisconnect, Exception)),
        tc.websocket_connect(
            f"/api/v1/ws?ticket={ticket}",
            headers={"origin": "https://evil.example.com"},
        ),
    ):
        pass


@pytest.mark.asyncio
async def test_one_click_add_and_undo_dropshipping_link_cms(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    admin, _partner, _profile = await _seed_superadmin_and_partner(db_session, suffix="cms1")
    hdrs = await _admin_headers(client, admin)

    db_session.add(
        SiteHeader(
            slug="main",
            items=[
                {"label": "Home", "href": "/", "enabled": True},
                {"label": "Products", "href": "/products", "enabled": True},
            ],
            logo_src="",
            logo_alt="",
        )
    )
    db_session.add(
        SiteFooter(
            slug="main",
            brand_name="Implesia Mart",
            description="Test",
            logo_src="",
            logo_alt="",
            address="Dhaka",
            copyright_text="© Implesia Mart",
            show_contact=True,
            show_social=True,
            show_whatsapp_cta=True,
            sections=[
                {
                    "title": "Quick Links",
                    "enabled": True,
                    "links": [{"label": "Products", "href": "/products", "enabled": True}],
                }
            ],
            trust_points=[],
            legal_links=[],
        )
    )
    await db_session.commit()

    r_st = await client.get("/api/v1/admin/site/header/dropshipping-status", headers=hdrs)
    assert r_st.status_code == 200, r_st.text
    st = r_st.json()
    assert st["header_has_link"] is False
    assert st["footer_has_link"] is False

    r_h1 = await client.post(
        "/api/v1/admin/site/header/add-dropshipping-link",
        json={"label": "ড্রপশিপিং"},
        headers=hdrs,
    )
    assert r_h1.status_code == 200, r_h1.text
    d_h1 = r_h1.json()
    assert d_h1["added"] is True
    assert d_h1["already_present"] is False
    assert [i["href"] for i in d_h1["header"]["items"]] == ["/", "/products", "/dropshipping"]
    assert d_h1["header"]["items"][-1]["label"] == "ড্রপশিপিং"

    r_h2 = await client.post(
        "/api/v1/admin/site/header/add-dropshipping-link",
        json={"label": "Dropshipping"},
        headers=hdrs,
    )
    assert r_h2.status_code == 200
    assert r_h2.json()["added"] is False
    assert r_h2.json()["already_present"] is True
    assert len(r_h2.json()["header"]["items"]) == 3

    r_f1 = await client.post(
        "/api/v1/admin/site/footer/add-dropshipping-link",
        json={"label": "Dropshipping"},
        headers=hdrs,
    )
    assert r_f1.status_code == 200, r_f1.text
    assert r_f1.json()["added"] is True
    links = r_f1.json()["footer"]["sections"][0]["links"]
    assert [lnk["href"] for lnk in links] == ["/products", "/dropshipping"]

    r_f2 = await client.post(
        "/api/v1/admin/site/footer/add-dropshipping-link",
        json={"label": "ড্রপশিপিং"},
        headers=hdrs,
    )
    assert r_f2.status_code == 200
    assert r_f2.json()["added"] is False
    assert r_f2.json()["already_present"] is True

    audits = list(
        (
            await db_session.scalars(
                select(AuditEvent).where(
                    AuditEvent.action.in_(
                        [
                            "site_header.dropshipping_link_added",
                            "site_footer.dropshipping_link_added",
                        ]
                    )
                )
            )
        ).all()
    )
    assert len(audits) == 2

    r_uh = await client.post(
        "/api/v1/admin/site/header/undo-dropshipping-link",
        json={"restore_default": False},
        headers=hdrs,
    )
    assert r_uh.status_code == 200
    assert [i["href"] for i in r_uh.json()["items"]] == ["/", "/products"]

    r_uf = await client.post(
        "/api/v1/admin/site/footer/undo-dropshipping-link",
        json={"restore_default": False},
        headers=hdrs,
    )
    assert r_uf.status_code == 200
    assert [lnk["href"] for lnk in r_uf.json()["sections"][0]["links"]] == ["/products"]


@pytest.mark.asyncio
async def test_readonly_smoke_checks_local(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    admin, partner, profile = await _seed_superadmin_and_partner(db_session, suffix="smk1")
    admin_hdrs = await _admin_headers(client, admin)
    partner_hdrs = await _partner_headers(client, partner)

    pub_store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="mp00-live-store",
        is_published=True,
    )
    unpub_partner = User(
        email="mp00-unpub@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        full_name="Unpub Partner",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(unpub_partner)
    await db_session.flush()
    unpub_prof = DropshipperProfile(
        user_id=unpub_partner.id,
        status=DropshipperStatus.APPROVED.value,
        shop_name="Unpub Shop",
        shop_slug="mp00-unpub-store",
        shop_phone="01700001111",
        shop_address="Dhaka",
        nid_number="9988776655",
        payout_method="bkash",
        payout_account_number="01700001111",
        payout_account_name="Unpub",
    )
    db_session.add(unpub_prof)
    await db_session.flush()
    unpub_store = DropshipperStore(
        dropshipper_id=unpub_partner.id,
        profile_id=unpub_prof.id,
        slug="mp00-unpub-store",
        is_published=False,
    )
    order = Order(
        number="IMP-SMK-9001",
        customer_name="Smoke Customer",
        phone="01755556666",
        district="Dhaka",
        area="Banani",
        address="Road 11",
        delivery_zone="inside",
        source="cart",
        channel="web",
        origin="online",
        status=OrderStatus.CONFIRMED.value,
        subtotal=1200,
        shipping=60,
        total=1260,
        due_amount=1260,
    )
    db_session.add_all([pub_store, unpub_store, order])
    await db_session.commit()

    r_adm_p = await client.get("/api/v1/admin/dropshipping/partners", headers=admin_hdrs)
    assert r_adm_p.status_code == 200
    assert find_public_media_nid_urls(r_adm_p.json()) == []

    r_me = await client.get("/api/v1/dropshipper/me", headers=partner_hdrs)
    assert r_me.status_code == 200
    assert find_public_media_nid_urls(r_me.json()) == []

    r_live = await client.get("/api/v1/public/stores/mp00-live-store")
    assert r_live.status_code == 200, r_live.text
    r_draft = await client.get("/api/v1/public/stores/mp00-unpub-store")
    assert r_draft.status_code == 404

    today = datetime.now(UTC).date()
    r_st = await client.get(
        "/api/v1/admin/orders",
        params={"status": "confirmed"},
        headers=admin_hdrs,
    )
    assert r_st.status_code == 200
    assert any(o["number"] == "IMP-SMK-9001" for o in r_st.json()["items"])

    r_dt = await client.get(
        "/api/v1/admin/orders",
        params={
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=1)).isoformat(),
        },
        headers=admin_hdrs,
    )
    assert r_dt.status_code == 200
    assert any(o["number"] == "IMP-SMK-9001" for o in r_dt.json()["items"])

    r_q = await client.get(
        "/api/v1/admin/orders",
        params={"search": "IMP-SMK-9001"},
        headers=admin_hdrs,
    )
    assert r_q.status_code == 200
    assert [o["number"] for o in r_q.json()["items"]] == ["IMP-SMK-9001"]
