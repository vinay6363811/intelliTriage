"""Phase H production readiness tests: config fail-closed posture, DB TLS URLs, logs & headers."""

import ssl
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.logging import _redact_sensitive_processor
from app.db.url import normalize_asyncpg_target
from app.main import create_app


def _valid_prod_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "APP_ENV": "production",
        "DEBUG": False,
        "DATABASE_URL": "postgresql+asyncpg://intellitriage_app:StrongProdPass99@db.internal:5432/intellitriage?sslmode=require",
        "JWT_SECRET_KEY": "p" * 64,
        "ENCRYPTION_KEY": "prod-fernet-override-key-value-32b",
        "BOOTSTRAP_ADMIN_PASSWORD": "UniqueProdAdmin!Password2026",
        "CORS_ORIGINS": ["https://triage.company.com"],
        "ALLOWED_HOSTS": ["api.company.com", "triage.company.com"],
        "DASHBOARD_BASE_URL": "https://triage.company.com",
        "UVICORN_WORKERS": 1,
    }
    base.update(overrides)
    return base


def test_phase_h_production_settings_fail_closed_matrix() -> None:
    """Production fails closed on debug, dev DB pass, HTTP CORS/links & multi-worker w/o Redis."""
    valid = Settings(**_valid_prod_kwargs())  # type: ignore[arg-type]
    assert valid.is_production is True
    assert valid.DEBUG is False

    bad_cases: list[tuple[dict[str, object], str]] = [
        ({"DEBUG": True}, "DEBUG"),
        (
            {
                "DATABASE_URL": "postgresql+asyncpg://intellitriage:intellitriage_dev_pass@db:5432/intellitriage"
            },
            "DATABASE_URL",
        ),
        ({"CORS_ORIGINS": ["http://triage.company.com"]}, "CORS_ORIGINS"),
        ({"CORS_ORIGINS": []}, "CORS_ORIGINS"),
        ({"DASHBOARD_BASE_URL": "http://triage.company.com"}, "DASHBOARD_BASE_URL"),
        ({"UVICORN_WORKERS": 4, "REDIS_URL": ""}, "REDIS_URL"),
        ({"APP_ENV": "development", "COOKIE_SAMESITE": "none"}, "COOKIE_SAMESITE"),
    ]
    for overrides, pattern in bad_cases:
        with pytest.raises(ValidationError, match=pattern):
            Settings(**_valid_prod_kwargs(**overrides))  # type: ignore[arg-type]

    # Multi-worker production IS permitted when REDIS_URL is configured
    multi = Settings(
        **_valid_prod_kwargs(
            UVICORN_WORKERS=4,
            REDIS_URL="redis://redis.internal:6379/0",
            COOKIE_SAMESITE="none",
        )  # type: ignore[arg-type]
    )
    assert multi.UVICORN_WORKERS == 4
    assert multi.COOKIE_SAMESITE == "none"


def test_phase_h_asyncpg_url_ssl_and_pooling_normalization() -> None:
    """Managed Postgres URLs with sslmode/channel_binding convert cleanly for asyncpg."""
    sa_url, sa_args = normalize_asyncpg_target(
        "postgres://appuser:s3cr3t@ep-host.neon.tech/intellitriage?sslmode=require&channel_binding=require",
        for_sqlalchemy=True,
        connect_timeout=7,
        command_timeout=20,
    )
    assert sa_url == "postgresql+asyncpg://appuser:s3cr3t@ep-host.neon.tech/intellitriage"
    assert sa_args["ssl"] == "require"
    assert sa_args["timeout"] == 7
    assert sa_args["command_timeout"] == 20

    raw_url, raw_args = normalize_asyncpg_target(
        "postgresql+asyncpg://appuser:s3cr3t@rds.internal:5432/intellitriage?sslmode=verify-full",
        for_sqlalchemy=False,
        connect_timeout=5,
    )
    assert raw_url == "postgresql://appuser:s3cr3t@rds.internal:5432/intellitriage"
    assert isinstance(raw_args["ssl"], ssl.SSLContext)
    assert "command_timeout" not in raw_args


def test_phase_h_structlog_redacts_secrets_and_db_passwords() -> None:
    """Global structlog processor strips sensitive keys and embedded PostgreSQL DSN passwords."""
    event = {
        "event": "startup_probe",
        "password": "ClearTextPassword123",
        "authorization": "Bearer secret_bearer_token",
        "nested": {
            "webhook_url": "https://hooks.slack.com/services/T1/B1/SECRET",
            "api_key": "itk_live_topsecret",
        },
        "message": "Connecting postgresql+asyncpg://intellitriage:SuperDbPass99@db.internal:5432/prod",
    }
    redacted = _redact_sensitive_processor(None, "info", dict(event))
    assert redacted["password"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["nested"]["webhook_url"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert "SuperDbPass99" not in redacted["message"]
    assert "ClearTextPassword123" not in str(redacted)
    assert "itk_live_topsecret" not in str(redacted)


@pytest.mark.asyncio
async def test_phase_h_production_app_security_headers_docs_and_metrics() -> None:
    """FastAPI under production Settings disables OpenAPI, adds HSTS & locks metrics."""
    prod_settings = Settings(
        **_valid_prod_kwargs(
            ALLOWED_HOSTS=["api.company.com", "testserver"],
            CORS_ORIGINS=["https://triage.company.com"],
        )  # type: ignore[arg-type]
    )
    get_settings.cache_clear()
    try:
        with patch("app.main.get_settings", return_value=prod_settings):
            prod_app = create_app()
        assert prod_app.docs_url is None
        assert prod_app.openapi_url is None
        assert prod_app.redoc_url is None

        async with httpx.AsyncClient(
            transport=ASGITransport(app=prod_app),
            base_url="https://api.company.com",
        ) as client:
            assert (await client.get("/docs")).status_code == 404
            assert (await client.get("/openapi.json")).status_code == 404

            live = await client.get("/health/live")
            assert live.status_code == 200
            assert "max-age=63072000" in live.headers["Strict-Transport-Security"]
            assert live.headers["X-Content-Type-Options"] == "nosniff"
            assert live.headers["X-Frame-Options"] == "DENY"

            unauth_inc = await client.get("/api/v1/incidents")
            assert unauth_inc.status_code == 401
            assert unauth_inc.headers["Cache-Control"] == "no-store"

        with patch("app.api.deps.get_settings", return_value=prod_settings):
            async with httpx.AsyncClient(
                transport=ASGITransport(app=prod_app),
                base_url="https://api.company.com",
            ) as metrics_client:
                m_res = await metrics_client.get("/metrics")
                assert m_res.status_code == 401
    finally:
        get_settings.cache_clear()


def test_phase_h_production_infrastructure_artifacts_valid() -> None:
    """Confirm deployment Dockerfiles, Nginx configs, backup scripts, and gitignore invariants."""
    repo_root = Path(__file__).resolve().parents[2]
    gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore
    assert "*.dump" in gitignore or "backups/" in gitignore

    entrypoint = (repo_root / "backend" / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "--forwarded-allow-ips" in entrypoint
    assert "--timeout-graceful-shutdown" in entrypoint

    prod_compose = (repo_root / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "internal: true" in prod_compose
    assert 'RUN_DEMO_SEED: "false"' in prod_compose
    assert "redis:" in prod_compose
    assert "REDIS_URL:" in prod_compose
    assert "UVICORN_WORKERS:" in prod_compose

    prod_nginx = (repo_root / "infra" / "nginx" / "nginx.prod.conf").read_text(encoding="utf-8")
    assert "/.well-known/acme-challenge/" in prod_nginx
    assert "X-Forwarded-Host" in prod_nginx
    assert "location = /metrics" in prod_nginx

    backup_sh = (repo_root / "infra" / "scripts" / "backup_postgres.sh").read_text(encoding="utf-8")
    restore_sh = (repo_root / "infra" / "scripts" / "restore_postgres.sh").read_text(
        encoding="utf-8"
    )
    assert "pg_dump" in backup_sh
    assert "pg_restore --list" in backup_sh
    assert "pg_restore" in restore_sh
