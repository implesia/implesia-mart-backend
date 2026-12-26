"""Shared KYC upload helper for dropshipper apply tests."""

from __future__ import annotations

import uuid

from httpx import AsyncClient

from app.services import private_kyc_storage
from tests.test_site_footer import JPEG


def mint_service_nid_tokens(user_id: uuid.UUID) -> dict[str, str]:
    """Store valid front/back test KYC images and mint signed upload tokens for service tests."""
    front_key = private_kyc_storage.store_kyc_image(JPEG, user_id=user_id, side="nid_front")
    back_key = private_kyc_storage.store_kyc_image(JPEG, user_id=user_id, side="nid_back")
    return {
        "nid_front_token": private_kyc_storage.create_upload_token(
            front_key, user_id=user_id, side="nid_front"
        ),
        "nid_back_token": private_kyc_storage.create_upload_token(
            back_key, user_id=user_id, side="nid_back"
        ),
    }


async def upload_test_nid_tokens(
    client: AsyncClient, headers: dict[str, str]
) -> dict[str, str]:
    """Upload valid front and back NID test images and return apply payload tokens."""
    up_front = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        data={"field": "nid_front"},
        files={"file": ("nid-front.jpg", JPEG, "image/jpeg")},
    )
    assert up_front.status_code == 200, up_front.text
    up_back = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        data={"field": "nid_back"},
        files={"file": ("nid-back.jpg", JPEG, "image/jpeg")},
    )
    assert up_back.status_code == 200, up_back.text
    return {
        "nid_front_token": up_front.json()["upload_token"],
        "nid_back_token": up_back.json()["upload_token"],
    }
