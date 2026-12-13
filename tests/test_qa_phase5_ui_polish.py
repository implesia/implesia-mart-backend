"""Phase 5 UI P0 polish: 422 field messages (UI-05) and plan defaults (UI-06)."""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.dropshipper_subscription import (
    AdminDropshipperPlanUpdate,
    DropshipperPlanRead,
)
from app.services.dropship_subscription_service import _DEFAULT_PLANS, ensure_default_plans

_LOC_ROOTS = frozenset({"body", "query", "path", "header", "cookie"})


def _field_label(loc: list[object]) -> str:
    parts = list(loc)
    if parts and str(parts[0]) in _LOC_ROOTS:
        parts = parts[1:]
    if not parts:
        return "request"
    label = ""
    for part in parts:
        if isinstance(part, int):
            label = f"{label}[{part}]"
            continue
        text = str(part)
        label = f"{label}.{text}" if label else text
    return label or "request"


async def test_ui05_validation_message_names_each_field(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "not-an-email", "password": ""},
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["message"] != "Request payload is invalid"
    assert "Request payload is invalid" not in error["message"]

    details = error["details"]
    assert isinstance(details, list)
    assert len(details) >= 2
    fields: set[str] = set()
    pieces: list[str] = []
    for item in details:
        assert isinstance(item, dict)
        assert {"type", "loc", "msg", "input"} <= set(item)
        loc = item["loc"]
        assert isinstance(loc, list)
        assert loc
        assert loc[0] == "body"
        assert isinstance(item["msg"], str) and item["msg"]
        field = _field_label(loc)
        fields.add(field)
        piece = f"{field}: {item['msg']}"
        pieces.append(piece)
        assert piece in error["message"]
        assert item["msg"] in error["message"]
    assert fields == {"email", "password"}
    assert error["message"] == "; ".join(pieces)


async def test_ui06_seeded_plan_entitlements_and_badge(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    by_slug = {spec["slug"]: spec for spec in _DEFAULT_PLANS}
    assert set(by_slug) == {"starter", "growth", "business"}
    assert by_slug["starter"]["allow_ad_profit_analytics"] is False
    assert by_slug["growth"]["allow_ad_profit_analytics"] is True
    assert by_slug["business"]["allow_ad_profit_analytics"] is True
    assert by_slug["starter"]["highlight_badge"] is None
    assert by_slug["growth"]["highlight_badge"] == "Popular"
    assert by_slug["business"]["highlight_badge"] == "Best value"
    for spec in _DEFAULT_PLANS:
        assert spec["highlight_badge"] != "Pro"
        for value in spec.values():
            if isinstance(value, str):
                assert value != "Pro"

    plans = await ensure_default_plans(db_session)
    rows = {plan.slug: plan for plan in plans}
    assert rows["starter"].allow_ad_profit_analytics is False
    assert rows["growth"].allow_ad_profit_analytics is True
    assert rows["business"].allow_ad_profit_analytics is True
    assert rows["starter"].highlight_badge is None
    assert rows["growth"].highlight_badge == "Popular"
    assert rows["business"].highlight_badge == "Best value"
    assert all(plan.highlight_badge != "Pro" for plan in plans)

    response = await client.get("/api/v1/public/dropshipping/plans")
    assert response.status_code == 200, response.text
    items = {item["slug"]: item for item in response.json()["items"]}
    assert items["starter"]["allow_ad_profit_analytics"] is False
    assert items["growth"]["allow_ad_profit_analytics"] is True
    assert items["business"]["allow_ad_profit_analytics"] is True
    assert items["business"]["highlight_badge"] == "Best value"
    assert items["growth"]["highlight_badge"] == "Popular"
    assert items["starter"]["highlight_badge"] is None
    assert all(item["highlight_badge"] != "Pro" for item in items.values())

    # Omitted schema fields stay locked / unset. Per-plan values come from the seed above.
    assert DropshipperPlanRead.model_fields["allow_ad_profit_analytics"].default is False
    assert DropshipperPlanRead.model_fields["highlight_badge"].default is None
    assert AdminDropshipperPlanUpdate.model_fields["highlight_badge"].default is None
    assert AdminDropshipperPlanUpdate.model_fields["allow_ad_profit_analytics"].default is None
