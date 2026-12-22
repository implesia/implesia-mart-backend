"""Brevo transactional email and bilingual customer order confirmation."""

import logging
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.models.order import Order
from app.services import email_service
from tests.test_orders import SHIPPING, _key, _move
from tests.test_products import _create

pytestmark = pytest.mark.asyncio

_ORDER_CONTEXT = {
    "order_number": "IM-TEST1234",
    "customer_name": "Rina Akter",
    "items": [{"name": "Lifecycle lamp", "quantity": 2, "price": 500}],
    "subtotal": 1000,
    "delivery_charge": 70,
    "total": 1070,
    "payment_method": "cod",
}


def _shipping(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = dict(SHIPPING)
    body.update(overrides)
    return body


class _CapturedSchedule:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured = self

        def _fake_schedule(
            background: object,
            *,
            to_email: str,
            template: str,
            language: str | None = None,
            context: dict[str, Any] | None = None,
            dev_console_link: str | None = None,
        ) -> None:
            captured.calls.append(
                {
                    "background": background,
                    "to_email": to_email,
                    "template": template,
                    "language": language,
                    "context": dict(context or {}),
                    "dev_console_link": dev_console_link,
                }
            )

        monkeypatch.setattr(email_service, "schedule_email", _fake_schedule)


class _BrevoRecorder:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.timeouts: list[object] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        recorder = self

        class _Response:
            def raise_for_status(self) -> None:
                return None

        class _Client:
            def __init__(self, *_args: object, **kwargs: object) -> None:
                recorder.timeouts.append(kwargs.get("timeout"))

            async def __aenter__(self) -> "_Client":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def post(
                self,
                url: str,
                *,
                headers: dict[str, str] | None = None,
                json: dict[str, Any] | None = None,
            ) -> _Response:
                recorder.posts.append({"url": url, "headers": dict(headers or {}), "json": json})
                return _Response()

        monkeypatch.setattr(email_service.httpx, "AsyncClient", _Client)


async def test_order_confirmation_renders_bn_and_en_with_and_without_tracking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "admin_base_url", "https://implesia.com")
    bn = email_service.render_template(
        "order_confirmation", language="bn", context=_ORDER_CONTEXT
    )
    en = email_service.render_template(
        "order_confirmation", language="en", context=_ORDER_CONTEXT
    )
    track = "https://implesia.com/order-status?number=IM-TEST1234"
    for rendered in (bn, en):
        assert "IM-TEST1234" in rendered.subject
        assert "Rina Akter" in rendered.text
        assert "Lifecycle lamp" in rendered.text
        assert "2" in rendered.text
        assert "500 BDT" in rendered.text
        assert "1000 BDT" in rendered.text
        assert "70 BDT" in rendered.text
        assert "1070 BDT" in rendered.text
        assert track in rendered.text
        assert track in rendered.html
        assert "Lifecycle lamp" in rendered.html
    assert "ক্যাশ অন ডেলিভারি" in bn.text
    assert "Cash on Delivery" in en.text
    assert "অর্ডার" in bn.subject
    assert "confirmed" in en.subject.lower()

    monkeypatch.setattr(settings, "admin_base_url", "")
    bn_plain = email_service.render_template(
        "order_confirmation", language="bn", context=_ORDER_CONTEXT
    )
    en_plain = email_service.render_template(
        "order_confirmation", language="en", context=_ORDER_CONTEXT
    )
    for rendered in (bn_plain, en_plain):
        assert "order-status" not in rendered.text
        assert "order-status" not in rendered.html
        assert "1070 BDT" in rendered.text
        assert "Lifecycle lamp" in rendered.text


async def test_brevo_http_send_and_smtp_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    api_key = "brevo-test-key-must-never-log"
    recorder = _BrevoRecorder()
    recorder.install(monkeypatch)
    smtp_calls: list[object] = []

    async def _smtp_should_not_run(*_args: object, **_kwargs: object) -> None:
        smtp_calls.append(True)
        raise AssertionError("SMTP must not run when BREVO_API_KEY is set")

    monkeypatch.setattr(email_service.aiosmtplib, "send", _smtp_should_not_run)
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr(api_key))
    monkeypatch.setattr(settings, "brevo_api_url", "https://api.brevo.com/v3/smtp/email")
    monkeypatch.setattr(settings, "smtp_host", "smtp-relay.brevo.com")
    monkeypatch.setattr(settings, "smtp_timeout_seconds", 10.0)

    with caplog.at_level(logging.DEBUG):
        ok = await email_service.send_email(
            to_email="buyer@example.com",
            template="order_confirmation",
            language="en",
            context=_ORDER_CONTEXT,
        )
    assert ok is True
    assert smtp_calls == []
    assert len(recorder.posts) == 1
    post = recorder.posts[0]
    assert post["url"] == "https://api.brevo.com/v3/smtp/email"
    assert post["headers"]["api-key"] == api_key
    assert post["json"]["to"] == [{"email": "buyer@example.com"}]
    assert "IM-TEST1234" in post["json"]["subject"]
    assert api_key not in caplog.text

    recorder.posts.clear()
    smtp_sent: list[dict[str, Any]] = []

    async def _smtp_ok(*_args: object, **kwargs: object) -> None:
        smtp_sent.append(dict(kwargs))

    monkeypatch.setattr(settings, "brevo_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "smtp_host", "smtp-relay.brevo.com")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(email_service.aiosmtplib, "send", _smtp_ok)

    ok_smtp = await email_service.send_email(
        to_email="buyer@example.com",
        template="order_confirmation",
        language="bn",
        context=_ORDER_CONTEXT,
    )
    assert ok_smtp is True
    assert recorder.posts == []
    assert len(smtp_sent) == 1
    assert smtp_sent[0]["hostname"] == "smtp-relay.brevo.com"
    assert smtp_sent[0]["port"] == 587


async def test_is_configured_and_emails_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr(""))
    assert email_service.is_configured() is False
    assert settings.emails_enabled is False

    monkeypatch.setattr(settings, "smtp_host", "smtp-relay.brevo.com")
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr(""))
    assert email_service.is_configured() is True
    assert settings.emails_enabled is True

    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr("brevo-key"))
    assert email_service.is_configured() is True
    assert settings.emails_enabled is True

    fresh = Settings(
        smtp_host="",
        brevo_api_key=SecretStr(""),
        _env_file=None,  # type: ignore[call-arg]
    )
    assert fresh.emails_enabled is False
    fresh_brevo = Settings(
        smtp_host="",
        brevo_api_key=SecretStr("abc"),
        _env_file=None,  # type: ignore[call-arg]
    )
    assert fresh_brevo.emails_enabled is True


async def test_order_creation_schedules_confirmation_only_when_eligible(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedSchedule()
    captured.install(monkeypatch)
    monkeypatch.setattr(settings, "email_order_confirmation_enabled", True)
    product = await _create(client, auth_headers, title="Confirm lamp", price=800, quantity=8)

    placed = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": _key()},
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            **_shipping(email="rina@example.com", district="ঢাকা"),
        },
    )
    assert placed.status_code == 201, placed.text
    confirmations = [call for call in captured.calls if call["template"] == "order_confirmation"]
    assert len(confirmations) == 1
    assert confirmations[0]["to_email"] == "rina@example.com"
    ctx = confirmations[0]["context"]
    assert ctx["order_number"] == placed.json()["number"]
    assert ctx["customer_name"] == "Rina Akter"
    assert ctx["items"][0]["name"] == "Confirm lamp"
    assert ctx["payment_method"] == "cod"
    assert ctx["total"] == placed.json()["total"]

    captured.calls.clear()
    no_email = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": _key()},
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            **_shipping(email="", district="ঢাকা"),
        },
    )
    assert no_email.status_code == 201, no_email.text
    assert [call for call in captured.calls if call["template"] == "order_confirmation"] == []

    captured.calls.clear()
    monkeypatch.setattr(settings, "email_order_confirmation_enabled", False)
    disabled = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": _key()},
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            **_shipping(email="rina@example.com", district="ঢাকা"),
        },
    )
    assert disabled.status_code == 201, disabled.text
    assert [call for call in captured.calls if call["template"] == "order_confirmation"] == []

    monkeypatch.setattr(settings, "email_order_confirmation_enabled", True)
    order_id = placed.json()["id"]
    captured.calls.clear()
    moved = await _move(client, auth_headers, order_id, "confirmed")
    assert moved.status_code == 200, moved.text
    assert [call for call in captured.calls if call["template"] == "order_confirmation"] == []
    packed = await _move(client, auth_headers, order_id, "packed")
    assert packed.status_code == 200, packed.text
    shipped = await _move(client, auth_headers, order_id, "shipped")
    assert shipped.status_code == 200, shipped.text
    assert captured.calls == []

    stored = await db_session.scalar(select(Order).where(Order.id == uuid.UUID(order_id)))
    assert stored is not None
    assert stored.email == "rina@example.com"


async def test_order_creation_survives_confirmation_schedule_failure(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("schedule exploded")

    monkeypatch.setattr(email_service, "schedule_email", _boom)
    monkeypatch.setattr(settings, "email_order_confirmation_enabled", True)
    product = await _create(client, auth_headers, title="Safe lamp", price=400, quantity=2)
    placed = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": _key()},
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            **_shipping(email="safe@example.com", district="ঢাকা"),
        },
    )
    assert placed.status_code == 201, placed.text
    assert placed.json()["number"].startswith("IM-")
