"""
Application configuration using Pydantic settings.
All sensitive values must come from environment variables.
"""

import os
from functools import lru_cache
from typing import Annotated, List

from pydantic import Field, PostgresDsn, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

#: SECRET_KEY values that must never be used in production. The first is the
#: shipped default; it is public knowledge (it is in this repository), so
#: anyone could forge session / CSRF tokens signed with it.
_INSECURE_SECRET_KEYS = {"", "change-me-in-production"}


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        # The shared root .env also carries frontend-only keys (NEXT_PUBLIC_*)
        # consumed by the Next.js builds.  They must not crash backend config
        # loading for host-side tooling (alembic, scripts).
        extra="ignore",
    )

    # Application
    ENVIRONMENT: str = Field(default="development")
    DEBUG: bool = Field(default=False)
    SECRET_KEY: str = Field(default="change-me-in-production")

    # Database
    DATABASE_URL: PostgresDsn = Field(
        default="postgresql+asyncpg://gadgeto:gadgeto@localhost:5432/gadgeto"
    )

    # CORS
    #
    # Accepts BOTH the JSON-array form used by the compose files / .env
    # (`["https://gadgeto.com.ua","https://admin.gadgeto.com.ua"]`) AND the
    # comma-separated form documented in docs/ENVIRONMENT.md
    # (`https://gadgeto.com.ua,https://admin.gadgeto.com.ua`). Without
    # `NoDecode`, pydantic-settings tries to `json.loads` the raw value and the
    # plain form raises SettingsError at startup.
    CORS_ORIGINS: Annotated[List[str], NoDecode] = Field(
        default=["http://localhost:3000"]
    )

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        """Normalise a CORS_ORIGINS env value into a list of origins."""
        if value is None or isinstance(value, (list, tuple)):
            return value
        if not isinstance(value, str):
            return value
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            import json

            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:  # pragma: no cover - malformed env
                raise ValueError(
                    "CORS_ORIGINS looks like a JSON array but could not be parsed"
                ) from exc
            if not isinstance(parsed, list):
                raise ValueError("CORS_ORIGINS JSON value must be an array")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]

    # Frontend
    FRONTEND_URL: str = Field(default="http://localhost:3000")
    # Admin panel base URL (order notification deep links). Defaults to local
    # docker-compose admin (host port 3001 → container 3000).
    ADMIN_URL: str = Field(default="http://localhost:3001")

    # LiqPay
    LIQPAY_PUBLIC_KEY: str = Field(default="")
    LIQPAY_PRIVATE_KEY: str = Field(default="")
    LIQPAY_TEST_MODE: bool = Field(default=True)
    LIQPAY_TEST_PUBLIC_KEY: str = Field(default="")
    LIQPAY_TEST_PRIVATE_KEY: str = Field(default="")

    # Nova Poshta
    NOVAPOSHTA_API_KEY: str = Field(default="")
    NOVAPOSHTA_API_URL: str = Field(
        default="https://api.novaposhta.ua/v2.0/json/"
    )

    # Email (Brevo)
    BREVO_API_KEY: str = Field(default="")
    BREVO_SENDER_EMAIL: str = Field(default="noreply@gadgeto.com.ua")
    BREVO_SENDER_NAME: str = Field(default="Gadgeto")
    # Admin failure-notification recipients (catalog sync alerts). Accepts a
    # JSON array or a comma-separated list — parsed in app.services.email.
    # Empty string disables the notifications.
    ADMIN_NOTIFICATION_EMAILS: str = Field(default="")
    SMTP_HOST: str = Field(default="")
    SMTP_PORT: int = Field(default=587)
    SMTP_USERNAME: str = Field(default="")
    SMTP_PASSWORD: str = Field(default="")
    SMTP_FROM: str = Field(default="noreply@gadgeto.com.ua")

    # Google OAuth (customer sign-in / registration). Kept empty by default so
    # the feature is opt-in: set GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET /
    # GOOGLE_REDIRECT_URI in the environment to enable it.
    GOOGLE_CLIENT_ID: str = Field(default="")
    GOOGLE_CLIENT_SECRET: str = Field(default="")
    # Public callback URL Google redirects to after the user signs in, e.g.
    # https://gadgeto.com.ua/api/v1/auth/google/callback (production) or
    # http://localhost:8000/api/v1/auth/google/callback (local development).
    GOOGLE_REDIRECT_URI: str = Field(default="")

    # Media
    MEDIA_DIR: str = Field(default="./media")
    MEDIA_BASE_URL: str = Field(default="/media")
    # Host path for locally stored product images (supplier downloads when the
    # supplier's admin image_storage_mode is "local", and manual admin uploads).
    # Overrides MEDIA_DIR for filesystem storage (public URLs still use
    # MEDIA_BASE_URL). The per-supplier storage mode is set in the admin cabinet
    # (suppliers.config_json.image_storage_mode) — see
    # app.services.image_storage_mode.effective_image_storage_mode.
    PRODUCT_IMAGES_STORAGE_PATH: str = Field(default="")

    def resolved_media_dir(self) -> str:
        """Absolute filesystem root for uploaded product images."""
        raw = (self.PRODUCT_IMAGES_STORAGE_PATH or "").strip()
        if raw:
            return os.path.abspath(raw)
        return os.path.abspath(self.MEDIA_DIR)

    # Royal Toys (royaltoys.com.ua) price-list export — no API, pure browser-driven
    # XML export flow.  Credentials are the email/password used to sign in to
    # the supplier's account (not a separate app password).
    # Naming follows the task spec: ROYALTOYS_LOGIN / ROYALTOYS_PASSWORD.
    ROYALTOYS_LOGIN: str = Field(default="")
    ROYALTOYS_PASSWORD: str = Field(default="")
    # Headless mode for the Royal Toys Playwright browser (default True).
    ROYALTOYS_HEADLESS: bool = Field(default=True)

    # Supplier credentials (never commit real values)
    SUPPLIER_ITLINK_USERNAME: str = Field(default="")
    SUPPLIER_ITLINK_PASSWORD: str = Field(default="")
    SUPPLIER_ITLINK_PRICE_ID: str = Field(default="")
    SUPPLIER_ITLINK_CUSTOMER_ID: str = Field(default="")
    SUPPLIER_DCLINK_LOGIN: str = Field(default="")
    SUPPLIER_DCLINK_PASSWORD: str = Field(default="")

    # BRAIN (brain.com.ua) supplier API. The password is MD5-hashed by the
    # client before sending; it is never logged or exposed.
    SUPPLIER_BRAIN_LOGIN: str = Field(default="")
    SUPPLIER_BRAIN_PASSWORD: str = Field(default="")
    # Legacy variable names already present in some deployments' .env —
    # supported as read-only fallbacks by app.imports.brain.
    BRAIN_LOGIN: str = Field(default="")
    BRAIN_PASSWORD: str = Field(default="")
    BRAIN_API_URL: str = Field(default="https://api.brain.com.ua")

    # ERC (connect.erc.ua) supplier API. The same Email/Pass are sent on
    # every documented read request; credentials are never logged.
    ERC_LOGIN: str = Field(default="")
    ERC_PASSWORD: str = Field(default="")
    ERC_API_URL: str = Field(default="https://connect.erc.ua")

    # ERC Content API (api.erc.ua) — the separate product-content service that
    # publishes technical characteristics, descriptions and photos.  It has its
    # OWN account (ERC_CONTENT_LOGIN / ERC_CONTENT_PASSWORD): exchanging them
    # for a short-lived X-AUTH-TOKEN via POST /v1/auth.  These credentials are
    # deliberately NOT the connect.erc.ua Email/Pass above and are never logged.
    ERC_CONTENT_LOGIN: str = Field(default="")
    ERC_CONTENT_PASSWORD: str = Field(default="")
    ERC_CONTENT_API_URL: str = Field(default="https://api.erc.ua")

    # YUGCONTRACT (yugcontract.ua) supplier API credentials.
    YUG_CONTRACT_KEY: str = Field(default="")
    YUG_CONTRACT_SECRET: str = Field(default="")
    YUG_CONTRACT_API_URL: str = Field(default="https://b2b.yugcontract.ua")
    YUG_CONTRACT_AUTH_URL: str = Field(default="https://auth.yugcontract.ua")
    # Optional: comma-separated product status filter (new/du/priceoff).
    YUG_CONTRACT_TYPE_PROD: str = Field(default="")
    # Products per /products page: 100 for regular accounts, up to 1000
    # for OWN_MODE accounts (the client lowers it automatically on error 20).
    BRAIN_PAGE_LIMIT: int = Field(default=100, ge=1, le=1000)

    # Rozetka Marketplace API
    ROZETKA_API_URL: str = Field(default="https://api-seller.rozetka.com.ua")
    ROZETKA_SELLER_USERNAME: str = Field(default="")
    ROZETKA_SELLER_PASSWORD: str = Field(default="")

    # ── Prom.ua Marketplace API ──────────────────────────────────────────────
    # Bearer token for the Prom.ua Public API.  Set PROM_TOKEN in .env.
    # The integration is considered configured when PROM_TOKEN is non-empty.
    PROM_TOKEN: str = Field(default="")
    # Public YML URL Prom.ua should fetch. Empty →
    # ``{CATALOG_SYNC_PUBLIC_BASE_URL}/static/exports/prom.xml``.
    PROM_FEED_PUBLIC_URL: str = Field(default="")
    PROM_IMPORT_POLL_INTERVAL_SEC: int = Field(default=5, ge=1, le=120)
    PROM_IMPORT_POLL_TIMEOUT_SEC: int = Field(default=900, ge=30, le=6 * 3600)

    # ── Google Merchant Center (optional fetch of the existing URL feed) ──
    # When all three are set, catalog-sync calls datasources.fetch on the
    # EXISTING Merchant data source after rewriting the feed file.  Empty
    # values keep the URL-feed integration (Google's own scheduled fetch).
    GOOGLE_MERCHANT_ACCOUNT_ID: str = Field(default="")
    GOOGLE_MERCHANT_DATASOURCE_ID: str = Field(default="")
    GOOGLE_MERCHANT_ACCESS_TOKEN: str = Field(default="")

    # Supplier feeds (temporary working storage path)
    SUPPLIER_FEEDS_DIR: str = Field(default="/data/feeds")

    # ── Celery / Redis (catalog automation) ──────────────────────────────────
    # Broker/backend URLs. In docker-compose they point at the `redis` service.
    CELERY_BROKER_URL: str = Field(default="redis://localhost:6379/0")
    CELERY_RESULT_BACKEND: str = Field(default="redis://localhost:6379/1")
    # Lock/status inspection uses the same Redis instance.
    CATALOG_SYNC_REDIS_URL: str = Field(default="redis://localhost:6379/0")

    # ── Catalog automation (Celery Beat orchestrated) ────────────────────────
    # Master switch. Beat always fires the scheduled task; the task itself
    # checks this flag (env default, overridable at runtime via the `settings`
    # DB table through the admin "Автоматизація" enable/disable API).
    CATALOG_SYNC_ENABLED: bool = Field(default=False)
    # Beat cadence: run the full catalog sync every N hours (crontab hour=*/N).
    CATALOG_SYNC_INTERVAL_HOURS: int = Field(default=4, ge=1)
    # Anchor hour (0-23) for the cadence. anchor=2, interval=4 → 02/06/10/14/18/22.
    CATALOG_SYNC_ANCHOR_HOUR: int = Field(default=0, ge=0, le=23)
    # Distributed lock TTL (seconds) — must comfortably exceed the longest
    # realistic sync so overlapping runs are blocked, not the lock.
    CATALOG_SYNC_LOCK_TIMEOUT: int = Field(default=6 * 3600, ge=60)
    # Max automatic retries for transient supplier/export failures.
    CATALOG_SYNC_MAX_RETRIES: int = Field(default=3, ge=0)
    # Base countdown (seconds) for exponential backoff: 60, 120, 240, ...
    CATALOG_SYNC_RETRY_BACKOFF: int = Field(default=60, ge=1)
    # Redis broker visibility (seconds). Must exceed longest expected Celery task
    # runtime; heartbeat-based recovery handles real worker crashes sooner.
    CELERY_VISIBILITY_TIMEOUT: int = Field(default=12 * 3600, ge=3600)
    # Release gate: max wait for idle pipeline (Coolify pre-deploy hook).
    DEPLOY_GATE_WAIT_TIMEOUT_SEC: int = Field(default=6 * 3600, ge=60)
    DEPLOY_GATE_POLL_INTERVAL_SEC: int = Field(default=30, ge=5)
    # Celery warm shutdown budget (seconds); Docker stop_grace_period should exceed this.
    CELERY_WORKER_SHUTDOWN_TIMEOUT: int = Field(default=900, ge=60)
    # Production Celery worker concurrency (supplier/marketplace tasks are separate
    # Celery messages; this bounds parallel tasks per worker process).
    CELERY_WORKER_CONCURRENCY: int = Field(default=1, ge=1, le=16)
    # Optional public base URL baked into exported image URLs. When empty the
    # existing manual-export behaviour is preserved (URLs passed through).
    CATALOG_SYNC_PUBLIC_BASE_URL: str = Field(default="")

    @model_validator(mode="after")
    def _validate_product_image_storage(self) -> "Settings":
        root = self.resolved_media_dir()
        if not os.path.isabs(root):
            raise ValueError(
                "Product image storage path must be absolute; "
                "set PRODUCT_IMAGES_STORAGE_PATH or MEDIA_DIR to an absolute path"
            )
        return self

    @model_validator(mode="after")
    def _require_real_secret_key_in_production(self) -> "Settings":
        """Fail fast rather than boot production with a public SECRET_KEY.

        ``SECRET_KEY`` signs JWTs (see ``app.core.security``). Letting the
        committed default through in production would make every session /
        password-reset token forgeable. Development and test environments are
        intentionally unaffected.
        """
        if (
            self.ENVIRONMENT.strip().lower() == "production"
            and self.SECRET_KEY.strip() in _INSECURE_SECRET_KEYS
        ):
            raise ValueError(
                "SECRET_KEY must be set to a strong random value when "
                "ENVIRONMENT=production (the built-in "
                "'change-me-in-production' default is not allowed)."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
