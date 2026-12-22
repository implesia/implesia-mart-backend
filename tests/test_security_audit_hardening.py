"""Security audit hardening: marketing-kit media fetch and OpenAPI docs gating."""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.main import app, openapi_docs_urls
from app.services import dropship_marketing_kit_service as kit
from tests.test_mp04_marketing_kit import _login_partner, _seed_partner_store_and_product

_PUBLIC_MEDIA_HOST = "media.implesia.test"
_PUBLIC_MEDIA_BASE = f"https://{_PUBLIC_MEDIA_HOST}"
_IMAGE_BYTES = b"\xff\xd8\xff\xe0FAKEJPEGDATA1234567890"
_MAX_BYTES = 1024 * 1024


def _public_dns(_host: str) -> list[str]:
    return ["8.8.8.8"]


def _install_http_mock(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    transport = httpx.MockTransport(handler)

    def _client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=15.0, follow_redirects=False)

    monkeypatch.setattr(kit, "_media_http_client", _client)


def _docs_probe_app() -> FastAPI:
    docs_url, redoc_url, openapi_url = openapi_docs_urls()
    return FastAPI(docs_url=docs_url, redoc_url=redoc_url, openapi_url=openapi_url)


async def _zip_image_bytes(
    client: AsyncClient, headers: dict[str, str], product_id: uuid.UUID
) -> bytes:
    zip_res = await client.get(
        f"/api/v1/dropshipper/marketing-kit/products/{product_id}/download.zip",
        headers=headers,
    )
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
        image_entries = [name for name in zf.namelist() if name.endswith(".jpg")]
        assert len(image_entries) == 1
        return zf.read(image_entries[0])


@pytest.mark.anyio
async def test_marketing_kit_zip_includes_local_media_path(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_root", tmp_path)
    img_dir = tmp_path / "products"
    img_dir.mkdir(parents=True, exist_ok=True)
    (img_dir / "earbuds.jpg").write_bytes(_IMAGE_BYTES)

    _user, email, _store, product = await _seed_partner_store_and_product(
        db_session,
        image_src="/media/products/earbuds.jpg",
    )
    headers = await _login_partner(client, email)
    assert await _zip_image_bytes(client, headers, product.id) == _IMAGE_BYTES


@pytest.mark.anyio
async def test_marketing_kit_zip_includes_configured_public_media_host(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_root", tmp_path)
    monkeypatch.setattr(settings, "media_public_base_url", _PUBLIC_MEDIA_BASE)
    monkeypatch.setattr(kit, "_resolve_host_ips_sync", _public_dns)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == _PUBLIC_MEDIA_HOST
        assert request.url.path == "/products/earbuds.jpg"
        return httpx.Response(200, content=_IMAGE_BYTES)

    _install_http_mock(monkeypatch, handler)

    _user, email, _store, product = await _seed_partner_store_and_product(
        db_session,
        image_src="/media/products/earbuds.jpg",
    )
    headers = await _login_partner(client, email)
    assert await _zip_image_bytes(client, headers, product.id) == _IMAGE_BYTES


@pytest.mark.anyio
async def test_read_media_allows_configured_public_https_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_public_base_url", _PUBLIC_MEDIA_BASE)
    monkeypatch.setattr(kit, "_resolve_host_ips_sync", _public_dns)
    _install_http_mock(
        monkeypatch,
        lambda _request: httpx.Response(200, content=_IMAGE_BYTES),
    )
    data = await kit._read_media_bytes_bounded(
        f"{_PUBLIC_MEDIA_BASE}/products/earbuds.jpg",
        _MAX_BYTES,
    )
    assert data == _IMAGE_BYTES


@pytest.mark.anyio
@pytest.mark.parametrize(
    "src",
    [
        "https://evil.example/products/earbuds.jpg",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1/secret.jpg",
        "http://10.0.0.8/secret.jpg",
        "http://192.168.1.20/secret.jpg",
        "http://[::1]/secret.jpg",
        "http://[fe80::1]/secret.jpg",
        "/media/../etc/passwd",
        "/media/products/%2e%2e/secret.jpg",
    ],
)
async def test_read_media_blocks_disallowed_hosts_and_private_targets(
    src: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_public_base_url", _PUBLIC_MEDIA_BASE)
    monkeypatch.setattr(kit, "_resolve_host_ips_sync", _public_dns)

    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("blocked media URL must not be fetched")

    _install_http_mock(monkeypatch, handler)
    assert await kit._read_media_bytes_bounded(src, _MAX_BYTES) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "resolved_ip",
    ["127.0.0.1", "10.1.2.3", "192.168.0.9", "169.254.169.254", "169.254.1.1", "::1", "fe80::abcd"],
)
async def test_read_media_blocks_allowlisted_host_resolving_to_private_ip(
    resolved_ip: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_public_base_url", _PUBLIC_MEDIA_BASE)
    monkeypatch.setattr(kit, "_resolve_host_ips_sync", lambda _host: [resolved_ip])

    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("private DNS result must not be fetched")

    _install_http_mock(monkeypatch, handler)
    data = await kit._read_media_bytes_bounded(
        f"{_PUBLIC_MEDIA_BASE}/products/earbuds.jpg",
        _MAX_BYTES,
    )
    assert data is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1/latest/meta-data/",
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example/steal.jpg",
        "http://10.0.0.5/internal.jpg",
    ],
)
async def test_read_media_blocks_redirects_to_internal_or_disallowed_hosts(
    location: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "media_public_base_url", _PUBLIC_MEDIA_BASE)
    monkeypatch.setattr(kit, "_resolve_host_ips_sync", _public_dns)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == _PUBLIC_MEDIA_HOST:
            return httpx.Response(302, headers={"Location": location})
        raise AssertionError(f"redirect target must not be fetched: {request.url}")

    _install_http_mock(monkeypatch, handler)
    data = await kit._read_media_bytes_bounded(
        f"{_PUBLIC_MEDIA_BASE}/products/earbuds.jpg",
        _MAX_BYTES,
    )
    assert data is None
    assert seen == [f"{_PUBLIC_MEDIA_BASE}/products/earbuds.jpg"]


@pytest.mark.anyio
async def test_docs_enabled_in_test_environment(client: AsyncClient) -> None:
    assert settings.environment == "test"
    assert settings.openapi_docs_enabled is True
    assert app.docs_url == "/docs"
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = await client.get(path)
        assert response.status_code == 200, path


@pytest.mark.anyio
@pytest.mark.parametrize("environment", ["local", "test"])
async def test_docs_enabled_in_local_and_test(
    environment: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", environment)
    assert settings.openapi_docs_enabled is True
    probe = _docs_probe_app()
    transport = ASGITransport(app=probe)
    async with AsyncClient(transport=transport, base_url="http://testserver") as probe_client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = await probe_client.get(path)
            assert response.status_code == 200, path


@pytest.mark.anyio
@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_docs_disabled_in_staging_and_production(
    environment: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", environment)
    assert settings.openapi_docs_enabled is False
    assert openapi_docs_urls() == (None, None, None)
    probe = _docs_probe_app()
    transport = ASGITransport(app=probe)
    async with AsyncClient(transport=transport, base_url="http://testserver") as probe_client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = await probe_client.get(path)
            assert response.status_code == 404, path
