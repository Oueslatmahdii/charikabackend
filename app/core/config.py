"""Application settings, loaded from environment variables and the `.env` file.

Every setting is declared once here with its type. Pydantic validates the
values when the app starts, so a missing or invalid setting fails fast with
a clear error instead of breaking later in the middle of a request.

Usage anywhere in the app:
    from app.core.config import settings
    settings.database_url
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # ignore unrelated variables in .env / the environment
    )

    # --- Application ---
    app_name: str = "CharikaIA API"
    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # "text" = human-readable (local), "json" = one JSON object per line (production)
    log_format: Literal["text", "json"] = "text"

    # --- PostgreSQL ---
    # No defaults for credentials: the app must not start without them.
    postgres_user: str
    postgres_password: SecretStr  # hidden when printed or logged
    postgres_db: str
    # 127.0.0.1, not "localhost": on Windows "localhost" tries IPv6 first and
    # waits ~2s per connection before falling back to IPv4.
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432

    # --- Authentication ---
    # Signs JWT access tokens. Anyone who knows it can forge a login for any
    # user, so: required, long, never committed, different per environment.
    jwt_secret_key: SecretStr = Field(min_length=32)
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_expire_days: int = Field(default=30, ge=1, le=90)
    password_reset_token_expire_minutes: int = Field(default=30, ge=5, le=120)
    login_max_failed_attempts: int = Field(default=5, ge=1)
    login_lockout_minutes: int = Field(default=15, ge=1)
    # A rotated refresh token reused within this window is treated as a race
    # (e.g. two browser tabs refreshing at the same moment), not as theft.
    refresh_token_reuse_grace_seconds: int = Field(default=10, ge=0, le=60)

    # --- Organizations ---
    invitation_expire_days: int = Field(default=7, ge=1, le=30)

    # --- Documents ---
    # Local folder for uploaded files (development). Production: S3 (see services/storage.py).
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: str = "storage"  # local backend
    # S3 backend (Phase 15). Credentials: IAM role / AWS_* environment variables.
    s3_bucket: str | None = None
    s3_prefix: str = "documents/"
    aws_region: str | None = None
    s3_endpoint_url: str | None = None  # e.g. MinIO for local tests; empty on AWS
    max_upload_size_mb: int = Field(default=25, ge=1, le=200)

    # --- Security (Phase 14) ---
    # Rate limits are counted in Redis (see app/core/rate_limit.py).
    rate_limit_enabled: bool = True
    # Browser origins allowed to call the API directly. Empty = no CORS at all:
    # only the Next.js server (BFF) calls the API, browsers never do.
    cors_origins: list[str] = []
    # Data retention (days), applied by the daily cleanup task.
    retention_notifications_days: int = Field(default=90, ge=1)
    retention_sent_emails_days: int = Field(default=30, ge=1)
    retention_audit_days: int = Field(default=365, ge=30)
    retention_deleted_org_days: int = Field(default=30, ge=1)

    # --- Background processing (Phase 7) ---
    # Redis: Celery's message broker (the job queue).
    redis_url: str = "redis://127.0.0.1:6379/0"
    # Automatic retries for unexpected (temporary) processing errors.
    processing_max_retries: int = Field(default=3, ge=0, le=10)
    # Safety limits: a 10,000-page PDF must not occupy a worker for hours.
    processing_max_pages: int = Field(default=1000, ge=1)
    # OCR for scanned pages (needs Tesseract + Poppler: installed in the worker image).
    ocr_enabled: bool = True
    ocr_languages: str = "eng+fra+ara"
    ocr_max_pages: int = Field(default=100, ge=1)

    # --- AI (Phase 8: chosen after measuring, see docs/ai-architecture.md) ---
    # Ollama runs the models locally (Windows app). The worker container reaches
    # it through host.docker.internal (see docker-compose.yml).
    ollama_url: str = "http://127.0.0.1:11434"
    embedding_model: str = "bge-m3"
    # Must match the embedding model (bge-m3 → 1024). Changing the model
    # means re-embedding every document.
    embedding_dimensions: int = Field(default=1024, ge=64, le=4096)
    llm_provider: Literal["ollama"] = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_timeout_seconds: int = Field(default=120, ge=5, le=600)
    # Context window of the LLM. Measured on the 4 GB GPU: with 8192, the LLM
    # and the embedding model no longer fit together, Ollama swaps them on
    # every question (~9 s before the first word); with 4096 both stay
    # loaded (~1.4 s). Prompts are sized to fit (5 sources + short history).
    llm_context_tokens: int = Field(default=4096, ge=1024, le=131072)
    # Keep models in (GPU) memory between questions (Ollama's default is 5 min).
    ollama_keep_alive: str = "30m"
    # Retrieval. The threshold only drops CLEARLY unrelated passages: a real
    # cross-language passage scored 0.49 in testing (a 0.5 cut-off lost it), so
    # deciding "not found" is left to the model, which refused correctly in every
    # test. See docs/ai-architecture.md §5.
    rag_top_k: int = Field(default=5, ge=1, le=20)
    rag_min_similarity: float = Field(default=0.35, ge=0.0, le=1.0)

    # --- Email (Phase 12) ---
    # console: log only (development). smtp: outbox + delivery by the worker.
    email_backend: Literal["console", "smtp"] = "console"
    email_from: str = "CharikaIA <no-reply@charika.local>"
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1025  # Mailpit (local mail catcher)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False
    smtp_ssl: bool = False
    email_verification_expire_hours: int = Field(default=48, ge=1, le=168)
    email_max_attempts: int = Field(default=5, ge=1, le=20)

    # --- Billing (Phase 13) ---
    # "dev": built-in test provider (simulated checkout, signed webhooks).
    # A real provider (Konnect, Stripe, Paddle...) = one PaymentProvider class.
    billing_provider: Literal["dev"] = "dev"
    billing_currency: str = Field(default="EUR", min_length=3, max_length=3)
    # Shared secret used to sign/verify billing webhooks (HMAC-SHA256).
    billing_webhook_secret: SecretStr = SecretStr("dev-billing-webhook-secret-change-me-32+chars")
    billing_grace_days: int = Field(default=7, ge=0, le=30)

    # --- Frontend ---
    # Used to build links sent by email (e.g. the password-reset page).
    frontend_url: str = "http://localhost:3000"

    @model_validator(mode="after")
    def _production_safety(self) -> "Settings":
        """Production must not start with development defaults (fail fast)."""
        if self.environment == "production":
            problems = []
            if self.billing_webhook_secret.get_secret_value().startswith("dev-"):
                problems.append("BILLING_WEBHOOK_SECRET still has the development value")
            if not self.frontend_url.startswith("https://"):
                problems.append("FRONTEND_URL must be https:// (links in emails, secure cookies)")
            if self.email_backend != "smtp":
                problems.append("EMAIL_BACKEND must be smtp")
            if self.log_format != "json":
                problems.append("LOG_FORMAT must be json (CloudWatch)")
            if problems:
                raise ValueError("Unsafe production settings: " + "; ".join(problems))
        return self

    @computed_field
    @property
    def database_url(self) -> URL:
        """Async SQLAlchemy connection URL (driver: asyncpg).

        Built with URL.create() so special characters in the password
        are escaped correctly.
        """
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    """Create the Settings object once and reuse it everywhere."""
    return Settings()


settings = get_settings()
