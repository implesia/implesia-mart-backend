"""Phase 10E regression tests: admin_grant subscription metadata, payout-method 204 delete,
default ৳500 RTO reserve unchanged, and top-up realtime alert."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import DropshipperPlan


async def _create_approved_partner(
    client: AsyncClient,
    auth_headers: dict[str, str],
    *,
    phone: str,
    email: str,
) -> tuple[dict[str, str], str]:
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Phase10E Partner",
            "phone": phone,
            "email": email,
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    apply_res = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Phase10E Shop",
            "shop_phone": phone,
            "shop_address": "House 12, Dhanmondi, Dhaka",
            "business_url": "https://facebook.com/phase10e",
            "nid_number": "1234567890",
            **nid_tokens,
            "payout_method": "bkash",
            "payout_account_number": phone,
            "policy_accepted": True,
            "payout_account_name": "Phase10E Partner",
        },
    )
    assert apply_res.status_code == 201, apply_res.text
    profile_id = apply_res.json()["id"]
    appr = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
        headers=auth_headers,
    )
    assert appr.status_code == 200, appr.text
    return headers, profile_id


async def test_phase10e_admin_grant_metadata_payout_method_delete_and_alerts(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    partner_headers, profile_id = await _create_approved_partner(
        client,
        auth_headers,
        phone="01710500001",
        email="p10e_partner@example.com",
    )

    # 1. Admin grants Business plan at ৳0 -> /subscription exposes admin_grant metadata
    plans_res = await client.get("/api/v1/public/dropshipping/plans")
    assert plans_res.status_code == 200, plans_res.text
    business = (
        await db_session.execute(select(DropshipperPlan).where(DropshipperPlan.slug == "business"))
    ).scalar_one()

    grant_res = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/subscription/grant",
        headers=auth_headers,
        json={
            "plan_id": str(business.id),
            "billing_cycle": "monthly",
            "duration_days": 30,
            "reason": "QA complimentary grant",
        },
    )
    assert grant_res.status_code == 200, grant_res.text
    sub_res = await client.get("/api/v1/dropshipper/billing/subscription", headers=partner_headers)
    assert sub_res.status_code == 200, sub_res.text
    sub_body = sub_res.json()
    assert sub_body["plan"]["slug"] == "business"
    assert sub_body["subscription"]["payment_method"] == "admin_grant"
    assert sub_body["subscription"]["is_admin_granted"] is True

    # 2. Wallet default RTO reserve stays ৳500
    wallet_res = await client.get("/api/v1/dropshipper/wallet", headers=partner_headers)
    assert wallet_res.status_code == 200, wallet_res.text
    assert wallet_res.json()["rto_reserve_configured"] == 500

    # 3. Saved payout method create + DELETE returns 204 No Content with empty body
    add_pm = await client.post(
        "/api/v1/dropshipper/payout-methods",
        headers=partner_headers,
        json={
            "method": "nagad",
            "account_name": "Phase10E Nagad",
            "account_number": "01810500002",
            "is_default": False,
        },
    )
    assert add_pm.status_code == 201, add_pm.text
    pm_id = add_pm.json()["id"]

    del_pm = await client.delete(
        f"/api/v1/dropshipper/payout-methods/{pm_id}",
        headers=partner_headers,
    )
    assert del_pm.status_code == 204
    assert del_pm.content == b""

    list_pm = await client.get("/api/v1/dropshipper/payout-methods", headers=partner_headers)
    assert list_pm.status_code == 200
    assert all(item["id"] != pm_id for item in list_pm.json()["items"])

    # 4. Top-up request still fires dropshipping.alert realtime event
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        topup_res = await client.post(
            "/api/v1/dropshipper/topups",
            headers=partner_headers,
            json={
                "amount": 500,
                "payment_method": "bkash",
                "sender_number": "01710500001",
                "transaction_id": "P10ETRX1001",
            },
        )
        assert topup_res.status_code == 201, topup_res.text
        events = [call.args[1] for call in mock_publish.call_args_list]
        assert "dropshipping.alert" in events
