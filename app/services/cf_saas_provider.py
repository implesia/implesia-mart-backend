"""Cloudflare for SaaS custom hostname provider interface + mock & real adapters.

All external Cloudflare calls go through ``CustomHostnameProvider``.
Local development and tests use ``MockCustomHostnameProvider`` (zero network calls).
Never log ``CF_SAAS_API_TOKEN``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.models.storefront_domain import CustomDomainSslStatus, CustomDomainStatus

logger = get_logger("cf_saas_provider")

CF_API_BASE = "https://api.cloudflare.com/client/v4"
CF_HTTP_TIMEOUT = httpx.Timeout(10.0)


@dataclass
class DnsValidationRecord:
    type: str
    name: str
    value: str
    purpose: str = "routing"

    def to_dict(self) -> dict[str, str]:
        return {
            "type": self.type,
            "name": self.name,
            "value": self.value,
            "purpose": self.purpose,
        }


@dataclass
class ProviderHostnameResult:
    provider_hostname_id: str
    hostname: str
    status: CustomDomainStatus
    ssl_status: CustomDomainSslStatus
    validation_records: list[DnsValidationRecord] = field(default_factory=list)
    last_error: str | None = None


class CustomHostnameProvider(Protocol):
    async def create_custom_hostname(self, hostname: str) -> ProviderHostnameResult: ...

    async def get_custom_hostname(
        self, provider_hostname_id: str, hostname: str
    ) -> ProviderHostnameResult: ...

    async def delete_custom_hostname(self, provider_hostname_id: str) -> None: ...


def _default_dns_records(hostname: str) -> list[DnsValidationRecord]:
    cname_target = settings.cf_saas_cname_target.strip() or "shops.implesiamart.com"
    digest = hashlib.sha256(hostname.encode("utf-8")).hexdigest()[:16]
    return [
        DnsValidationRecord(
            type="CNAME",
            name=hostname,
            value=cname_target,
            purpose="routing",
        ),
        DnsValidationRecord(
            type="TXT",
            name=f"_cf-custom-hostname.{hostname}",
            value=f"implesia-verify={digest}",
            purpose="ownership_verification",
        ),
    ]


class MockCustomHostnameProvider:
    """Deterministic in-memory provider for local development and tests.

    Default progression per hostname:
    - ``create_custom_hostname`` -> ``pending_dns`` / ``pending``
    - 1st ``get_custom_hostname`` -> ``verifying`` / ``initializing``
    - 2nd+ ``get_custom_hostname`` -> ``active`` / ``active``
    Hostnames starting with ``fail.`` transition to ``failed`` on check.
    Tests can also override state directly via ``set_state()``.
    """

    _state: dict[str, dict[str, Any]] = {}

    @classmethod
    def reset(cls) -> None:
        cls._state.clear()

    @classmethod
    def set_state(
        cls,
        hostname: str,
        *,
        status: CustomDomainStatus,
        ssl_status: CustomDomainSslStatus,
        last_error: str | None = None,
    ) -> None:
        key = hostname.strip().lower()
        existing = cls._state.get(key) or {}
        cls._state[key] = {
            **existing,
            "forced": True,
            "status": status,
            "ssl_status": ssl_status,
            "last_error": last_error,
        }

    async def create_custom_hostname(self, hostname: str) -> ProviderHostnameResult:
        key = hostname.strip().lower()
        pid = f"mock_cf_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}"
        records = _default_dns_records(key)
        self._state[key] = {
            "provider_hostname_id": pid,
            "checks": 0,
            "forced": False,
            "status": CustomDomainStatus.PENDING_DNS,
            "ssl_status": CustomDomainSslStatus.PENDING,
            "last_error": None,
        }
        return ProviderHostnameResult(
            provider_hostname_id=pid,
            hostname=key,
            status=CustomDomainStatus.PENDING_DNS,
            ssl_status=CustomDomainSslStatus.PENDING,
            validation_records=records,
            last_error=None,
        )

    async def get_custom_hostname(
        self, provider_hostname_id: str, hostname: str
    ) -> ProviderHostnameResult:
        key = hostname.strip().lower()
        records = _default_dns_records(key)
        entry = self._state.get(key)
        if entry is None:
            entry = {
                "provider_hostname_id": provider_hostname_id
                or f"mock_cf_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}",
                "checks": 0,
                "forced": False,
                "status": CustomDomainStatus.PENDING_DNS,
                "ssl_status": CustomDomainSslStatus.PENDING,
                "last_error": None,
            }
            self._state[key] = entry

        if entry.get("forced"):
            return ProviderHostnameResult(
                provider_hostname_id=str(
                    entry.get("provider_hostname_id") or provider_hostname_id
                ),
                hostname=key,
                status=entry["status"],
                ssl_status=entry["ssl_status"],
                validation_records=records,
                last_error=entry.get("last_error"),
            )

        checks = int(entry.get("checks", 0)) + 1
        entry["checks"] = checks

        if key.startswith("fail."):
            entry["status"] = CustomDomainStatus.FAILED
            entry["ssl_status"] = CustomDomainSslStatus.FAILED
            entry["last_error"] = (
                "DNS CNAME record not found. Point your domain to "
                f"{settings.cf_saas_cname_target} and try again."
            )
        elif checks == 1:
            entry["status"] = CustomDomainStatus.VERIFYING
            entry["ssl_status"] = CustomDomainSslStatus.INITIALIZING
            entry["last_error"] = None
        else:
            entry["status"] = CustomDomainStatus.ACTIVE
            entry["ssl_status"] = CustomDomainSslStatus.ACTIVE
            entry["last_error"] = None

        return ProviderHostnameResult(
            provider_hostname_id=str(entry.get("provider_hostname_id") or provider_hostname_id),
            hostname=key,
            status=entry["status"],
            ssl_status=entry["ssl_status"],
            validation_records=records,
            last_error=entry.get("last_error"),
        )

    async def delete_custom_hostname(self, provider_hostname_id: str) -> None:
        to_remove = [
            k
            for k, v in self._state.items()
            if v.get("provider_hostname_id") == provider_hostname_id
        ]
        for k in to_remove:
            self._state.pop(k, None)


class CloudflareSaaSProvider:
    """Real Cloudflare for SaaS Custom Hostnames API v4 adapter."""

    def __init__(self, zone_id: str, api_token: str) -> None:
        self._zone_id = zone_id.strip()
        self._api_token = api_token.strip()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _parse_response(self, hostname: str, result: dict[str, Any]) -> ProviderHostnameResult:
        pid = str(result.get("id") or "")
        raw_status = str(result.get("status") or "pending").lower()
        raw_ssl_obj = result.get("ssl")
        ssl_obj: dict[str, Any] = raw_ssl_obj if isinstance(raw_ssl_obj, dict) else {}
        raw_ssl = str(ssl_obj.get("status") or "pending_validation").lower()

        records: list[DnsValidationRecord] = [
            DnsValidationRecord(
                type="CNAME",
                name=hostname,
                value=settings.cf_saas_cname_target.strip() or "shops.implesiamart.com",
                purpose="routing",
            )
        ]

        ownership = result.get("ownership_verification")
        if isinstance(ownership, dict) and ownership.get("name") and ownership.get("value"):
            records.append(
                DnsValidationRecord(
                    type=str(ownership.get("type") or "TXT").upper(),
                    name=str(ownership["name"]),
                    value=str(ownership["value"]),
                    purpose="ownership_verification",
                )
            )

        validation_recs = ssl_obj.get("validation_records")
        if isinstance(validation_recs, list):
            for rec in validation_recs:
                if not isinstance(rec, dict):
                    continue
                txt_name = rec.get("txt_name")
                txt_value = rec.get("txt_value")
                if txt_name and txt_value:
                    records.append(
                        DnsValidationRecord(
                            type="TXT",
                            name=str(txt_name),
                            value=str(txt_value),
                            purpose="ssl_validation",
                        )
                    )

        errors: list[str] = []
        for err_key in ("verification_errors",):
            vals = result.get(err_key)
            if isinstance(vals, list):
                errors.extend(str(e) for e in vals if e)
        ssl_errs = ssl_obj.get("validation_errors")
        if isinstance(ssl_errs, list):
            for item in ssl_errs:
                if isinstance(item, dict) and item.get("message"):
                    errors.append(str(item["message"]))
                elif item:
                    errors.append(str(item))
        last_error = "; ".join(errors)[:500] if errors else None

        if raw_ssl == "active":
            ssl_status = CustomDomainSslStatus.ACTIVE
        elif raw_ssl in {"initializing", "pending_issuance", "pending_deployment"}:
            ssl_status = CustomDomainSslStatus.INITIALIZING
        elif raw_ssl in {"pending_validation"}:
            ssl_status = CustomDomainSslStatus.PENDING_VALIDATION
        elif raw_ssl in {"validation_timed_out", "deleted", "failed"}:
            ssl_status = CustomDomainSslStatus.FAILED
        else:
            ssl_status = CustomDomainSslStatus.PENDING

        if raw_status == "active" and ssl_status == CustomDomainSslStatus.ACTIVE:
            status = CustomDomainStatus.ACTIVE
        elif raw_status in {"active", "pending_migration"}:
            status = CustomDomainStatus.VERIFYING
        elif (
            raw_status in {"blocked", "moved", "deleted"}
            or ssl_status == CustomDomainSslStatus.FAILED
        ):
            status = CustomDomainStatus.FAILED
        else:
            status = CustomDomainStatus.PENDING_DNS

        return ProviderHostnameResult(
            provider_hostname_id=pid,
            hostname=hostname,
            status=status,
            ssl_status=ssl_status,
            validation_records=records,
            last_error=last_error,
        )

    async def create_custom_hostname(self, hostname: str) -> ProviderHostnameResult:
        url = f"{CF_API_BASE}/zones/{self._zone_id}/custom_hostnames"
        payload = {
            "hostname": hostname,
            "ssl": {
                "method": "txt",
                "type": "dv",
                "settings": {"min_tls_version": "1.2"},
            },
        }
        async with httpx.AsyncClient(timeout=CF_HTTP_TIMEOUT) as client:
            res = await client.post(url, json=payload, headers=self._headers())
            data = res.json()
        if res.status_code >= 400 or not data.get("success"):
            logger.error("cf_saas_create_failed", status_code=res.status_code)
            raise RuntimeError("Cloudflare custom hostname creation failed.")
        return self._parse_response(hostname, data.get("result") or {})

    async def get_custom_hostname(
        self, provider_hostname_id: str, hostname: str
    ) -> ProviderHostnameResult:
        url = f"{CF_API_BASE}/zones/{self._zone_id}/custom_hostnames/{provider_hostname_id}"
        async with httpx.AsyncClient(timeout=CF_HTTP_TIMEOUT) as client:
            res = await client.get(url, headers=self._headers())
            data = res.json()
        if res.status_code >= 400 or not data.get("success"):
            logger.error("cf_saas_get_failed", status_code=res.status_code)
            raise RuntimeError("Cloudflare custom hostname lookup failed.")
        return self._parse_response(hostname, data.get("result") or {})

    async def delete_custom_hostname(self, provider_hostname_id: str) -> None:
        url = f"{CF_API_BASE}/zones/{self._zone_id}/custom_hostnames/{provider_hostname_id}"
        async with httpx.AsyncClient(timeout=CF_HTTP_TIMEOUT) as client:
            res = await client.delete(url, headers=self._headers())
        if res.status_code >= 400 and res.status_code != 404:
            logger.error("cf_saas_delete_failed", status_code=res.status_code)


def get_custom_hostname_provider() -> CustomHostnameProvider:
    if (
        settings.cf_saas_provider == "cloudflare"
        and settings.cf_saas_zone_id.strip()
        and settings.cf_saas_api_token.get_secret_value().strip()
    ):
        return CloudflareSaaSProvider(
            zone_id=settings.cf_saas_zone_id,
            api_token=settings.cf_saas_api_token.get_secret_value(),
        )
    return MockCustomHostnameProvider()
