from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Notification Service"
    APP_ENV: Literal["development", "testing", "production"] = "development"
    LOG_LEVEL: str = "INFO"

    # Database
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/notifications"
    DB_POOL_SIZE: int = Field(default=10, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0)
    DB_POOL_TIMEOUT: int = Field(default=30, ge=1)
    DB_POOL_RECYCLE: int = Field(default=1800, ge=30)
    DB_ECHO: bool = False

    # Redis & Celery
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_SOCKET_TIMEOUT: float = Field(default=5.0, gt=0)
    REDIS_SOCKET_CONNECT_TIMEOUT: float = Field(default=5.0, gt=0)
    CELERY_BROKER_URL: str | None = None
    CELERY_RESULT_BACKEND: str | None = None
    CELERY_TASK_SOFT_TIME_LIMIT: int = Field(default=30, ge=1)
    CELERY_TASK_TIME_LIMIT: int = Field(default=60, ge=2)
    CELERY_WORKER_PREFETCH_MULTIPLIER: int = Field(default=1, ge=1)
    CELERY_WORKER_CONCURRENCY: int = Field(default=4, ge=1)
    CELERY_BROKER_VISIBILITY_TIMEOUT: int = Field(default=300, ge=30)
    CELERY_TASK_ACKS_LATE: bool = True

    # Authentication & Authorization
    AUTH_ENABLED: bool = True
    JWT_SECRET_KEY: str = "dev-insecure-jwt-secret-change-in-production-32chars"
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "notification-service"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=60, ge=1)
    BOOTSTRAP_API_KEYS: str = ""

    # Request limits & validation
    MAX_REQUEST_BODY_BYTES: int = Field(default=65536, ge=1024)
    MAX_PAYLOAD_BYTES: int = Field(default=32768, ge=512)
    MAX_CHANNELS_PER_REQUEST: int = Field(default=10, ge=1)
    MAX_IDEMPOTENCY_KEY_LENGTH: int = Field(default=128, ge=8)

    # Providers
    EMAIL_PROVIDER: Literal["mock", "smtp"] = "mock"
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USE_TLS: bool = True
    SMTP_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0)
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM_EMAIL: str | None = None
    PUSH_PROVIDER_ENABLED: bool = False

    # Delivery, Retry & Lease
    DELIVERY_MAX_RETRIES: int = Field(default=5, ge=0)
    DELIVERY_MAX_RETRY_AGE_SECONDS: int = Field(default=3600, ge=1)
    DELIVERY_BASE_BACKOFF_SECONDS: float = Field(default=2.0, gt=0)
    DELIVERY_MAX_BACKOFF_SECONDS: float = Field(default=300.0, gt=0)
    DELIVERY_LEASE_SECONDS: int = Field(default=60, ge=5)

    # Outbox
    OUTBOX_BATCH_SIZE: int = Field(default=50, ge=1, le=500)
    OUTBOX_POLL_INTERVAL_SECONDS: float = Field(default=1.0, gt=0)
    OUTBOX_MAX_PUBLISH_ATTEMPTS: int = Field(default=20, ge=1)
    OUTBOX_CLAIM_LEASE_SECONDS: int = Field(default=30, ge=5)
    OUTBOX_BASE_BACKOFF_SECONDS: float = Field(default=2.0, gt=0)
    OUTBOX_MAX_BACKOFF_SECONDS: float = Field(default=120.0, gt=0)

    # Rate Limiting
    RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, ge=1)
    RATE_LIMIT_INGEST_PER_USER: int = Field(default=60, ge=1)
    RATE_LIMIT_EMAIL_PER_USER: int = Field(default=5, ge=1)
    RATE_LIMIT_PUSH_PER_USER: int = Field(default=20, ge=1)
    RATE_LIMIT_INAPP_PER_USER: int = Field(default=60, ge=1)
    RATE_LIMIT_RETRY_DELAY_SECONDS: int = Field(default=30, ge=1)

    # Circuit Breaker & Retention
    CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = Field(default=5, ge=1)
    CIRCUIT_BREAKER_RECOVERY_SECONDS: int = Field(default=60, ge=1)
    RETENTION_DAYS: int = Field(default=30, ge=1)

    @field_validator("EMAIL_PROVIDER", mode="before")
    @classmethod
    def normalize_email_provider(cls, value: Any) -> str:
        return str(value).strip().lower()

    @property
    def effective_celery_broker_url(self) -> str:
        return self.CELERY_BROKER_URL or self.REDIS_URL

    @property
    def effective_celery_result_backend(self) -> str:
        return self.CELERY_RESULT_BACKEND or self.REDIS_URL

    def parse_bootstrap_api_keys(self) -> list[dict[str, Any]]:
        if not self.BOOTSTRAP_API_KEYS.strip():
            return []
        parsed = json.loads(self.BOOTSTRAP_API_KEYS)
        if not isinstance(parsed, list):
            raise ValueError("BOOTSTRAP_API_KEYS must be a JSON array")
        return parsed

    def validate_startup_configuration(self) -> None:
        """Fail fast when production settings are insecure or incomplete."""
        if self.APP_ENV != "production":
            return

        errors: list[str] = []
        if not self.AUTH_ENABLED:
            errors.append("AUTH_ENABLED must be true in production")
        if (
            self.JWT_SECRET_KEY.startswith("dev-")
            or len(self.JWT_SECRET_KEY) < 32
        ):
            errors.append("JWT_SECRET_KEY must be set to a strong >=32 char secret in production")
        if self.DATABASE_URL.startswith("sqlite"):
            errors.append("DATABASE_URL must point to PostgreSQL in production")
        if self.EMAIL_PROVIDER == "smtp":
            if not all([self.SMTP_USERNAME, self.SMTP_PASSWORD, self.SMTP_FROM_EMAIL]):
                errors.append(
                    "SMTP_USERNAME, SMTP_PASSWORD, and SMTP_FROM_EMAIL are required when EMAIL_PROVIDER=smtp"
                )
        if errors:
            raise RuntimeError("Invalid production configuration: " + "; ".join(errors))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
