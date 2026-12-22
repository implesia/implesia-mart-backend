from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["local", "test", "staging", "production"]

# HS256 needs a 256-bit key. The placeholder is rejected on its own so a longer
# copy of it still cannot sign production tokens.
DEFAULT_SECRET_KEY = "change-me-in-production"
MIN_PRODUCTION_SECRET_KEY_LENGTH = 32

# Products have no reorder column. Same cutoff as report_service.LOW_STOCK_AT
# and the storefront low-stock mark. Not an environment variable.
LOW_STOCK_THRESHOLD = 5

# NoDecode stops pydantic-settings from JSON-parsing the raw env value, so the
# "before" validator below can accept a plain comma separated string.
CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Application
    environment: Environment = "local"
    debug: bool = False
    # Separate from debug: echoing every statement drowns out the request logs.
    sql_echo: bool = False
    project_name: str = "Implesia Mart Backend"
    api_v1_prefix: str = "/api/v1"
    media_root: Path = Path("media")
    # Cloudflare R2 (S3-compatible). All five empty: files stay on media_root.
    # A partial set is refused so a deploy cannot quietly write to the
    # container disk and lose the files on the next restart.
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    media_public_base_url: str = ""
    # Private Cloudflare R2 bucket for sensitive KYC (NID) files. Never attached
    # to a public domain. Optional separate KYC credentials fall back to S3_*.
    s3_private_bucket: str = ""
    kyc_s3_endpoint_url: str = ""
    kyc_s3_access_key_id: SecretStr = SecretStr("")
    kyc_s3_secret_access_key: SecretStr = SecretStr("")
    # Non-public local folder outside media_root used only in local dev / tests.
    private_media_root: Path = Path("private_media")
    # Short-lived signed URL lifetime for NID viewing (strictly capped at 10 min).
    kyc_signed_url_ttl_seconds: int = Field(default=300, ge=30, le=600)
    cors_origins: CsvList = Field(default_factory=list)

    # Security
    secret_key: str = DEFAULT_SECRET_KEY
    # IPs or CIDRs of reverse proxies allowed to set the client address.
    # A direct caller is never trusted, even if it sends forwarding headers.
    trusted_proxies: CsvList = Field(default_factory=list)
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 14
    # Bearer token a scraper must send to read /metrics. Empty: /metrics is disabled
    # (404) in every environment. SecretStr keeps it out of reprs and logs.
    metrics_token: SecretStr = SecretStr("")

    # Database
    postgres_host: str = "localhost"
    postgres_port: int = 5434
    postgres_user: str = "implesia_mart"
    postgres_password: str = "implesia_mart"
    postgres_db: str = "implesia_mart"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout: int = Field(default=15, ge=1, le=120)
    db_pool_recycle: int = Field(default=1800, ge=60, le=86400)
    public_storefront_statement_timeout_ms: int = Field(default=5000, ge=500, le=60000)
    public_storefront_lock_timeout_ms: int = Field(default=5000, ge=500, le=60000)
    public_storefront_idle_in_tx_timeout_ms: int = Field(default=60000, ge=1000, le=300000)
    store_plan_features_cache_ttl_seconds: int = Field(default=60, ge=0, le=60)
    frontend_revalidate_url: str = ""
    frontend_revalidate_secret: SecretStr = SecretStr("")
    edge_revalidate_flush_seconds: int = Field(default=30, ge=5, le=300)
    # Cloudflare Workers Cache allows ~5 purge requests/min per account (shared by prod & staging).
    # Each batch of <=100 tags triggers 1 purge call; with a 30s flusher interval, capping at 100
    # tags/cycle keeps purge traffic <=2 calls/min per environment.
    edge_revalidate_max_tags_per_cycle: int = Field(default=100, ge=1, le=100)
    edge_revalidate_request_timeout_seconds: float = Field(default=8.0, ge=1.0, le=20.0)
    database_url_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL_OVERRIDE", "DATABASE_URL"),
    )

    # Redis
    redis_url: str = "redis://localhost:6381/0"

    # Rate limiting
    rate_limit_default: str = "200/minute"
    rate_limit_login_ip: str = "10/minute"
    rate_limit_login_account: str = "10/minute"
    rate_limit_refresh_ip: str = "10/minute"
    rate_limit_refresh_account: str = "10/minute"
    rate_limit_orders: str = "30/hour"
    rate_limit_register: str = "5/hour"
    rate_limit_partner_upload: str = "10/minute"
    rate_limit_incomplete_checkout: str = "10/hour"
    rate_limit_store_order_per_phone_hour: int = Field(default=3, ge=1, le=100)
    rate_limit_order_lookup: str = "30/minute"
    rate_limit_search: str = "120/minute"
    rate_limit_product_writes: str = "30/minute"
    rate_limit_cart_writes: str = "60/minute"
    rate_limit_inquiries: str = "10/hour"
    rate_limit_kyc_uploads: str = "20/hour"
    rate_limit_password_reset_ip: str = "5/hour"
    rate_limit_password_reset_identifier: str = "3/hour"
    rate_limit_email_verify: str = "5/hour"
    dropship_max_pending_topups: int = Field(default=3, ge=1, le=50)
    dropship_max_pending_plan_payments: int = Field(default=3, ge=1, le=50)
    dropship_slug_change_max_per_30d: int = Field(default=3, ge=1, le=100)
    dropship_slug_redirect_max_keep: int | None = None
    dropship_slug_redirect_ttl_days: int | None = None
    login_lockout_max_attempts: int = Field(default=10, ge=3, le=100)
    login_lockout_minutes: int = Field(default=15, ge=1, le=1440)
    dropship_require_kyc_for_payout: bool = False
    dropship_fraud_refresh_per_day: int = Field(default=3, ge=1, le=100)
    dropship_fraud_check_own_phones_only: bool = True
    dropship_incomplete_notify_cooldown_seconds: int = Field(default=600, ge=0, le=86400)
    telegram_mask_customer_phones: bool = True
    max_image_bytes: int = 5 * 1024 * 1024
    max_kyc_image_bytes: int = 5 * 1024 * 1024
    max_video_bytes: int = 50 * 1024 * 1024

    # Bootstrap superuser
    first_superuser_email: str = "admin@implesia.com"
    first_superuser_password: str = "change-me-too"

    # Email (Gmail SMTP + App Password; ~500 emails/day limit on free Gmail).
    # Brevo SMTP relay stays on SMTP_* (smtp-relay.brevo.com:587). When
    # BREVO_API_KEY is set, outbound mail uses the Brevo HTTP API instead.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_tls: bool = True
    smtp_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    brevo_api_key: SecretStr = SecretStr("")
    brevo_api_url: str = "https://api.brevo.com/v3/smtp/email"
    email_from: str = "no-reply@implesia.com"
    email_from_name: str = "Implesia Mart"
    password_reset_token_ttl_minutes: int = Field(default=30, ge=5, le=120)
    email_verification_token_ttl_minutes: int = Field(default=1440, ge=15, le=4320)
    order_notification_recipients: CsvList = Field(default_factory=list)
    email_order_confirmation_enabled: bool = True
    email_order_status_updates_enabled: bool = False

    # Cloudflare Turnstile. Empty outside production skips checkout verification.
    # Empty in production refuses public POST /orders. Never log the value.
    turnstile_secret_key: str = ""

    # Meta Conversions API. Both the pixel id and the token must be set or Purchase
    # events are not sent. The test code is optional and only used while testing.
    meta_pixel_id: str = ""
    meta_capi_token: SecretStr = SecretStr("")
    meta_test_event_code: str = ""

    # Telegram. An empty token or an empty chat list leaves alerts off.
    # Chat ids are comma-separated. Group ids are negative.
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_ids: CsvList = Field(default_factory=list)
    telegram_notify_order_cancelled: bool = False
    telegram_notify_low_stock: bool = False
    telegram_chat_fallback_enabled: bool = False
    telegram_chat_fallback_delay_seconds: int = Field(default=120, ge=1, le=3600)
    # Unanswered-chat alerts only. Empty uses telegram_chat_ids. Same bot token.
    telegram_chat_fallback_chat_ids: CsvList = Field(default_factory=list)
    # Dropshipping admin alerts only. Empty falls back to telegram_chat_ids.
    telegram_dropship_chat_ids: CsvList = Field(default_factory=list)
    # A-15: claw back unlocked dropship profit when an order is returned/refunded after T+3.
    # Default False until product/policy decision on negative balance is confirmed.
    dropship_profit_clawback_enabled: bool = False
    # B-01: soft low-profit warning threshold (BDT) on partner quotes/orders (0 <= profit < thr).
    dropship_low_profit_warning_threshold: int = Field(default=20, ge=0)
    # UX-01: default margin % added over (wholesale + fees) when suggested retail <= wholesale+fees.
    dropship_default_catalog_margin_percent: int = Field(default=20, ge=0, le=200)
    # UX-06: window (days) to auto-link open/contacted incomplete checkouts on order creation.
    dropship_incomplete_recovery_window_days: int = Field(default=7, ge=1, le=90)
    # B-05: role-based free plan grant duration caps (days).
    plan_grant_max_days_editor: int = Field(default=90, ge=1, le=3650)
    plan_grant_max_days_superadmin: int = Field(default=365, ge=1, le=3650)
    # Partner RTO alert threshold (% of returned / (delivered + returned)) once
    # a partner reaches at least partner_rto_alert_min_orders resolved orders.
    partner_rto_alert_threshold_pct: int = Field(default=35, ge=5, le=100)
    partner_rto_alert_min_orders: int = Field(default=5, ge=1, le=100)
    # Storefront origin, no path. The order link is {ADMIN_BASE_URL}/admin/orders/{id}.
    # The customer status link is {ADMIN_BASE_URL}/order-status?number={order number}.
    admin_base_url: str = ""

    # 100% Free W3C Web Push (VAPID). When public/private keys are unset, push
    # dispatch is a clean no-op so local dev and tests never require keys.
    vapid_public_key: str = ""
    vapid_private_key: SecretStr = SecretStr("")
    vapid_subject: str = "mailto:support@implesia.com"

    # Customer SMS when an order is confirmed or shipped. Off until the master
    # flag is true. provider is only "log" (write the text to the log) or
    # "noop" (do nothing). There is no live SMS or WhatsApp gateway in this
    # process. See .env.example for the account a real send would need.
    customer_sms_enabled: bool = False
    customer_sms_provider: Literal["log", "noop"] = "log"
    customer_sms_on_confirmed: bool = True
    customer_sms_on_shipped: bool = True
    # Added to the order date when a packing slip asks for an estimated
    # delivery date. inside covers the city and Dhaka-suburban zones.
    # The date is computed on read. It is not stored on the order.
    delivery_days_inside_dhaka: int = Field(default=2, ge=0, le=60)
    delivery_days_outside_dhaka: int = Field(default=5, ge=0, le=60)
    # Days after delivery during which a customer can submit a return/replacement request.
    return_window_days: int = Field(default=3, ge=1, le=30)

    # Courier fraud check. Off until COURIER_CHECK_ENABLED is true. Each
    # provider also stays quiet until its own keys are set. See .env.example.
    courier_check_enabled: bool = False
    courier_check_cache_hours: int = Field(default=24, ge=1, le=720)
    courier_check_timeout_seconds: float = Field(default=8, ge=1, le=60)
    # Success rate is a ratio from 0 to 1, not a percent. Below high → high,
    # below medium → medium, otherwise low. A null rate stays unknown.
    courier_check_risk_high_below: float = Field(default=0.5, ge=0, le=1)
    courier_check_risk_medium_below: float = Field(default=0.8, ge=0, le=1)
    rate_limit_courier_check: str = "10/hour"
    steadfast_api_key: SecretStr = SecretStr("")
    steadfast_secret_key: SecretStr = SecretStr("")
    steadfast_base_url: str = "https://portal.packzy.com/api/v1"
    steadfast_webhook_secret: SecretStr = SecretStr("")
    steadfast_pickup_address: str = ""
    steadfast_pickup_phone: str = ""
    pathao_username: str = ""
    pathao_password: SecretStr = SecretStr("")
    pathao_base_url: str = "https://merchant.pathao.com"
    pathao_auth_header: str = "Authorization"
    redx_api_token: SecretStr = SecretStr("")
    redx_phone: str = ""
    redx_password: SecretStr = SecretStr("")
    redx_base_url: str = "https://redx.com.bd"
    redx_auth_url: str = "https://api.redx.com.bd/v4/auth/login"
    redx_auth_header: str = "Authorization"
    courier_check_generic_url: str = ""
    courier_check_generic_api_key: SecretStr = SecretStr("")
    courier_check_generic_auth_header: str = "Authorization"

    # Phase 14: Business custom domains via Cloudflare for SaaS.
    # Default "mock" provider works locally and in tests without external API calls.
    # Never print or log CF_SAAS_API_TOKEN.
    cf_saas_provider: Literal["mock", "cloudflare"] = "mock"
    cf_saas_zone_id: str = ""
    cf_saas_api_token: SecretStr = SecretStr("")
    cf_saas_cname_target: str = "shops.implesiamart.com"
    cf_saas_fallback_origin: str = ""
    cf_saas_reserved_domains: CsvList = Field(
        default_factory=lambda: [
            "implesia.com",
            "implesiamart.com",
            "implesiamart.com.bd",
            "localhost",
        ]
    )
    cf_saas_pending_retention_days: int = Field(default=14, ge=1, le=90)
    rate_limit_domain_writes: str = "15/hour"
    rate_limit_domain_check: str = "30/hour"
    rate_limit_domain_lookup: str = "300/minute"

    @model_validator(mode="after")
    def _production_secret_key(self) -> Self:
        if self.environment != "production":
            return self
        secret = self.secret_key.strip()
        if not secret:
            raise ValueError("SECRET_KEY is required in production")
        if secret == DEFAULT_SECRET_KEY:
            raise ValueError("SECRET_KEY must not use the default value in production")
        if len(secret) < MIN_PRODUCTION_SECRET_KEY_LENGTH:
            raise ValueError(
                "SECRET_KEY must be at least "
                f"{MIN_PRODUCTION_SECRET_KEY_LENGTH} characters in production"
            )
        return self

    @model_validator(mode="after")
    def _object_storage_config(self) -> Self:
        endpoint = self.s3_endpoint_url.strip()
        bucket = self.s3_bucket.strip()
        access = self.s3_access_key_id.get_secret_value().strip()
        secret = self.s3_secret_access_key.get_secret_value().strip()
        public = self.media_public_base_url.strip()
        filled = (endpoint, bucket, access, secret, public)
        if not any(filled):
            return self
        if not all(filled):
            raise ValueError(
                "Object storage needs S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY_ID, "
                "S3_SECRET_ACCESS_KEY, and MEDIA_PUBLIC_BASE_URL set together"
            )
        if "/" in bucket or "\\" in bucket or ".." in bucket:
            raise ValueError("S3_BUCKET must be a single bucket name")
        _require_origin(endpoint, "S3_ENDPOINT_URL", production=self.environment == "production")
        _require_origin(
            public, "MEDIA_PUBLIC_BASE_URL", production=self.environment == "production"
        )
        return self

    @model_validator(mode="after")
    def _private_kyc_storage_config(self) -> Self:
        private_bucket = self.s3_private_bucket.strip()
        if private_bucket:
            if "/" in private_bucket or "\\" in private_bucket or ".." in private_bucket:
                raise ValueError("S3_PRIVATE_BUCKET must be a single bucket name")
            if self.s3_bucket.strip() and private_bucket == self.s3_bucket.strip():
                raise ValueError("S3_PRIVATE_BUCKET must be separate from public S3_BUCKET")
        kyc_endpoint = self.kyc_s3_endpoint_url.strip()
        if kyc_endpoint:
            _require_origin(
                kyc_endpoint,
                "KYC_S3_ENDPOINT_URL",
                production=self.environment == "production",
            )
        # Ensure local private_media_root can never reside inside the public media_root.
        media_resolved = self.media_root.resolve()
        private_resolved = self.private_media_root.resolve()
        if private_resolved == media_resolved or media_resolved in private_resolved.parents:
            raise ValueError("PRIVATE_MEDIA_ROOT must be outside MEDIA_ROOT")
        return self

    @model_validator(mode="after")
    def _admin_base_url_origin(self) -> Self:
        raw = self.admin_base_url.strip().rstrip("/")
        if not raw:
            self.admin_base_url = ""
            return self
        _require_origin(raw, "ADMIN_BASE_URL", production=self.environment == "production")
        self.admin_base_url = raw
        return self

    @field_validator("customer_sms_provider", mode="before")
    @classmethod
    def _sms_provider(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "log"
        return value

    @field_validator(
        "cors_origins",
        "order_notification_recipients",
        "trusted_proxies",
        "telegram_chat_ids",
        "telegram_chat_fallback_chat_ids",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return _asyncpg_url(self.database_url_override)
        return _asyncpg_url(
            str(
                PostgresDsn.build(
                    scheme="postgresql+asyncpg",
                    username=self.postgres_user,
                    password=self.postgres_password,
                    host=self.postgres_host,
                    port=self.postgres_port,
                    path=self.postgres_db,
                )
            )
        )

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def openapi_docs_enabled(self) -> bool:
        """Interactive docs stay on only in local and test environments."""
        return self.environment in {"local", "test"}

    @property
    def emails_enabled(self) -> bool:
        return bool(self.smtp_host) or bool(self.brevo_api_key.get_secret_value().strip())

    @property
    def turnstile_enabled(self) -> bool:
        return bool(self.turnstile_secret_key.strip())

    @property
    def meta_capi_enabled(self) -> bool:
        """True only when both the pixel id and the access token are set."""
        return bool(self.meta_pixel_id.strip() and self.meta_capi_token.get_secret_value().strip())

    @property
    def telegram_enabled(self) -> bool:
        """True only when a bot token and at least one chat id are set."""
        return bool(self.telegram_bot_token.get_secret_value().strip() and self.telegram_chat_ids)

    @property
    def object_storage_enabled(self) -> bool:
        """True only when every R2 setting is present. Otherwise files stay on disk."""
        return bool(
            self.s3_endpoint_url.strip()
            and self.s3_bucket.strip()
            and self.s3_access_key_id.get_secret_value().strip()
            and self.s3_secret_access_key.get_secret_value().strip()
            and self.media_public_base_url.strip()
        )

    @property
    def kyc_s3_effective_endpoint(self) -> str:
        return (self.kyc_s3_endpoint_url or self.s3_endpoint_url).strip()

    @property
    def kyc_s3_effective_access_key_id(self) -> str:
        return (
            self.kyc_s3_access_key_id.get_secret_value().strip()
            or self.s3_access_key_id.get_secret_value().strip()
        )

    @property
    def kyc_s3_effective_secret_access_key(self) -> str:
        return (
            self.kyc_s3_secret_access_key.get_secret_value().strip()
            or self.s3_secret_access_key.get_secret_value().strip()
        )

    @property
    def private_object_storage_enabled(self) -> bool:
        """True when private KYC R2 bucket + endpoint + credentials are configured."""
        return bool(
            self.s3_private_bucket.strip()
            and self.kyc_s3_effective_endpoint
            and self.kyc_s3_effective_access_key_id
            and self.kyc_s3_effective_secret_access_key
        )


def _require_origin(url: str, name: str, *, production: bool) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"https", "http"} or not parts.hostname:
        raise ValueError(f"{name} must be an http(s) origin")
    if parts.username or parts.password:
        raise ValueError(f"{name} must not include credentials")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError(f"{name} must not include a path, query, or fragment")
    if production and parts.scheme != "https":
        raise ValueError(f"{name} must use https in production")


def _asyncpg_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url.removeprefix("postgres://")
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url.removeprefix("postgresql://")
    if url.startswith("sqlite"):
        return url
    if not url.startswith("postgresql+asyncpg://"):
        return url

    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    if "ssl" not in query:
        host = (parts.hostname or "").lower()
        # A single-label host is private DNS (compose "postgres", Slasher "db").
        # Those servers do not speak TLS. Public hosts still require it.
        private = "." not in host or host in {"localhost", "127.0.0.1"}
        if sslmode not in {"disable", "allow"} and not private:
            query["ssl"] = "require"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
