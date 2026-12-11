"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DEV_JWT_DEFAULTS = {
    "dev-only-change-this-secret-key-to-64-characters-minimum-00000000",
    "replace-with-64-char-random-hex-secret-in-production-0123456789abcdef",
}
_DEV_ENCRYPTION_DEFAULT = "ZmFrZS1kZXYtZmVybmV0LWtleS0zMi1ieXRlcy1sb25nISE="
_DEV_ADMIN_PASSWORD = "ChangeMe123!Strong"


class Settings(BaseSettings):
    """Validated runtime settings for IntelliTriage backend."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "IntelliTriage"
    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = (
        "postgresql+asyncpg://intellitriage:intellitriage_dev_pass@localhost:5432/intellitriage"
    )
    TEST_DATABASE_URL: str = (
        "postgresql+asyncpg://intellitriage:intellitriage_dev_pass@localhost:5432/intellitriage_test"
    )
    DB_POOL_SIZE: int = 15
    DB_MAX_OVERFLOW: int = 10

    JWT_SECRET_KEY: str = Field(
        default="dev-only-change-this-secret-key-to-64-characters-minimum-00000000"
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    WS_TICKET_EXPIRE_SECONDS: int = 30

    ENCRYPTION_KEY: str = "ZmFrZS1kZXYtZmVybmV0LWtleS0zMi1ieXRlcy1sb25nISE="

    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "backend", "testserver", "test"]
    )

    WEBHOOK_REQUIRE_HMAC: bool = False
    WEBHOOK_MAX_BODY_BYTES: int = 2_097_152
    WEBHOOK_HMAC_MAX_SKEW_SECONDS: int = 300
    WEBHOOK_RATE_LIMIT_PER_MIN: int = 2000
    WEBHOOK_ALLOWED_CIDRS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    TRUSTED_PROXY_CIDRS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    PROTECT_METRICS_IN_PRODUCTION: bool = True

    DASHBOARD_BASE_URL: str = "http://localhost:5173"
    SLACK_WEBHOOK_URL: str = ""
    SLACK_DEFAULT_CHANNEL: str = "#incidents"
    SLACK_NOTIFY_MIN_SEVERITY: str = "P2"
    SLACK_ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["hooks.slack.com", "hooks.slack-gov.com"]
    )

    DEDUP_IGNORED_LABELS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "prometheus_replica",
            "replica",
            "receive",
            "__replica__",
            "alertmanager_replica",
        ]
    )
    DEDUP_WINDOW_SECONDS: int = 3600
    DEDUP_FLAP_WINDOW_SECONDS: int = 300
    CORRELATION_DEFAULT_WINDOW_SECONDS: int = 1800
    AUTO_RESOLVE_GRACE_SECONDS: int = 60
    ALERT_EVENTS_RETENTION_DAYS: int = 30

    VAPID_PUBLIC_KEY: str = ""
    VAPID_PRIVATE_KEY: str = ""
    VAPID_SUBJECT: str = "mailto:oncall@intellitriage.local"

    BOOTSTRAP_ADMIN_EMAIL: str = "admin@intellitriage.local"
    BOOTSTRAP_ADMIN_NAME: str = "Platform Admin"
    BOOTSTRAP_ADMIN_PASSWORD: str = "ChangeMe123!Strong"

    @field_validator(
        "CORS_ORIGINS",
        "ALLOWED_HOSTS",
        "WEBHOOK_ALLOWED_CIDRS",
        "TRUSTED_PROXY_CIDRS",
        "DEDUP_IGNORED_LABELS",
        "SLACK_ALLOWED_HOSTS",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []

    @model_validator(mode="after")
    def _validate_security_posture(self) -> "Settings":
        if "*" in self.CORS_ORIGINS:
            raise ValueError(
                "CORS_ORIGINS must never contain wildcard '*' with credentials enabled"
            )
        if not self.ALLOWED_HOSTS:
            raise ValueError("ALLOWED_HOSTS must contain at least one permitted host")
        if self.is_production:
            if "*" in self.ALLOWED_HOSTS:
                raise ValueError("Production ALLOWED_HOSTS must never contain wildcard '*'")
            if len(self.JWT_SECRET_KEY) < 32 or self.JWT_SECRET_KEY in _DEV_JWT_DEFAULTS:
                raise ValueError("Production requires a unique JWT_SECRET_KEY (>= 32 chars)")
            if self.ENCRYPTION_KEY == _DEV_ENCRYPTION_DEFAULT:
                raise ValueError("Production requires a non-default Fernet ENCRYPTION_KEY")
            if self.BOOTSTRAP_ADMIN_PASSWORD == _DEV_ADMIN_PASSWORD:
                raise ValueError("Production requires changing BOOTSTRAP_ADMIN_PASSWORD")
        return self

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
