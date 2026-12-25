"""Phase 10D regression tests: apply/resubmit timestamps, deterministic NID OCR preservation,
private HTTPS KYC upload previews, admin notifications + badge sync, and rejection notes."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile

_VALID_1X1_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _png_bytes() -> bytes:
    return _VALID_1X1_PNG


async def _register_customer(client: AsyncClient, *, phone: str, email: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Phase10D Applicant",
            "phone": phone,
            "email": email,
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_phase10d_apply_reject_resubmit_approve_flow(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    cust_headers = await _register_customer(
        client, phone="01710400001", email="p10d_applicant@example.com"
    )

    # 1. Private NID upload ignores arbitrary X-Forwarded-Host and never exposes a public url
    spoof_res = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers={
            **cust_headers,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "evil.attacker.example",
        },
        data={"field": "nid_front"},
        files={"file": ("nid-front.png", _png_bytes(), "image/png")},
    )
    assert spoof_res.status_code == 200, spoof_res.text
    spoof_body = spoof_res.json()
    assert spoof_body["url"] is None
    assert "evil.attacker.example" not in spoof_body["preview_url"]
    assert spoof_body["preview_url"].startswith("https://")

    # Configured trusted host IS accepted, and invalid X-Forwarded-Proto is rejected
    with patch(
        "app.api.v1.endpoints.dropshipper.settings.admin_base_url", "https://api.example.com"
    ):
        upload_res = await client.post(
            "/api/v1/dropshipper/profile/upload",
            headers={
                **cust_headers,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "api.example.com",
            },
            data={"field": "nid_front"},
            files={"file": ("nid-front.png", _png_bytes(), "image/png")},
        )
        assert upload_res.status_code == 200, upload_res.text
        up_body = upload_res.json()
        assert up_body["url"] is None
        assert up_body["upload_token"]
        assert up_body["preview_url"].startswith("https://api.example.com/")

        bad_proto_res = await client.post(
            "/api/v1/dropshipper/profile/upload",
            headers={
                **cust_headers,
                "X-Forwarded-Proto": "javascript",
                "X-Forwarded-Host": "api.example.com",
            },
            data={"field": "nid_front"},
            files={"file": ("nid-front.png", _png_bytes(), "image/png")},
        )
        assert bad_proto_res.status_code == 200, bad_proto_res.text
        assert not bad_proto_res.json()["preview_url"].startswith("javascript:")

    # 2. First submit with passed NID OCR emits admin alert + badges broadcast
    from tests.test_site_footer import JPEG

    up_back_res = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=cust_headers,
        data={"field": "nid_back"},
        files={"file": ("nid-back.jpg", JPEG, "image/jpeg")},
    )
    assert up_back_res.status_code == 200, up_back_res.text
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        apply_res = await client.post(
            "/api/v1/dropshipper/apply",
            headers=cust_headers,
            json={
                "shop_name": "Phase10D Test Shop",
                "shop_phone": "01710400001",
                "shop_address": "House 10, Mirpur, Dhaka",
                "business_url": "https://facebook.com/phase10d",
                "nid_number": "1234567890",
                "nid_front_token": up_body["upload_token"],
                "nid_back_token": up_back_res.json()["upload_token"],
                "nid_check_status": "passed",
                "nid_check_details": {
                    "keyword_match": True,
                    "number_match": True,
                    "extracted_numbers": ["1234567890"],
                    "confidence": 88,
                    "typed_nid_length": 10,
                    "checked_at": "2026-12-24T05:00:00Z",
                },
                "payout_method": "bkash",
                "payout_account_number": "01710400001",
                "policy_accepted": True,
                "payout_account_name": "Phase10D Applicant",
            },
        )
        assert apply_res.status_code == 201, apply_res.text
        first_profile = apply_res.json()
        assert first_profile["status"] == "pending"
        assert first_profile["resubmitted_at"] is None
        original_created_at = first_profile["created_at"]
        profile_id = first_profile["id"]

        events = [call.args[1] for call in mock_publish.call_args_list]
        assert "dropshipping.alert" in events
        assert "dropshipping.badges" in events

    # 3. Admin rejects -> rejection reason appears in Notes tab & badges broadcast fires
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as mock_reject_pub:
        rej_res = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile_id}/reject",
            headers=auth_headers,
            json={"reason": "NID back photo is missing"},
        )
        assert rej_res.status_code == 200, rej_res.text
        assert rej_res.json()["status"] == "rejected"
        assert any(call.args[1] == "dropshipping.badges" for call in mock_reject_pub.call_args_list)

    notes_res = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{profile_id}/notes",
        headers=auth_headers,
    )
    assert notes_res.status_code == 200, notes_res.text
    note_bodies = [item["body"] for item in notes_res.json()["items"]]
    assert any("NID back photo is missing" in body for body in note_bodies)

    # 4. Resubmit with same existing NID images & same NID number (no new OCR payload):
    #    - keeps original created_at, sets resubmitted_at
    #    - deterministically preserves nid_check_status == "passed"
    #    - emits dropshipping.alert AND dropshipping.badges
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as mock_resubmit_pub:
        resubmit_res = await client.post(
            "/api/v1/dropshipper/apply",
            headers=cust_headers,
            json={
                "shop_name": "Phase10D Test Shop",
                "shop_phone": "01710400001",
                "shop_address": "House 10, Mirpur, Dhaka",
                "business_url": "https://facebook.com/phase10d",
                "nid_number": "1234567890",
                "payout_method": "bkash",
                "payout_account_number": "01710400001",
                "policy_accepted": True,
                "payout_account_name": "Phase10D Applicant",
            },
        )
        assert resubmit_res.status_code == 201, resubmit_res.text
        resub_profile = resubmit_res.json()
        assert resub_profile["status"] == "pending"
        assert resub_profile["rejection_reason"] is None
        assert resub_profile["created_at"] == original_created_at
        assert resub_profile["resubmitted_at"] is not None

        resub_events = [call.args[1] for call in mock_resubmit_pub.call_args_list]
        assert "dropshipping.alert" in resub_events
        assert "dropshipping.badges" in resub_events

    db_profile = (
        await db_session.execute(
            select(DropshipperProfile).where(
                DropshipperProfile.shop_slug == resub_profile["shop_slug"]
            )
        )
    ).scalar_one()
    assert db_profile.nid_check_status == "passed"

    # 5. Admin approves -> badges broadcast fires
    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as mock_approve_pub:
        approve_res = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
            headers=auth_headers,
        )
        assert approve_res.status_code == 200, approve_res.text
        assert approve_res.json()["status"] == "approved"
        assert any(
            call.args[1] == "dropshipping.badges" for call in mock_approve_pub.call_args_list
        )
