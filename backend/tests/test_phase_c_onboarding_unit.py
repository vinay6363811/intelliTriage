"""Phase C unit tests for honest SMTP handling, anti-enumeration, rate limits & isolation."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.core.config import get_settings
from app.core.exceptions import ServiceUnavailableError
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.main import app
from app.services import email_service, onboarding_service


class _ScalarResult:
    def __init__(self, value=None) -> None:
        self._value = value

    def scalar_one_or_none(self):
        return self._value


def _mock_db_empty() -> MagicMock:
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.rollback = AsyncMock()
    db.add = MagicMock()
    db.get_bind = MagicMock(side_effect=RuntimeError("mock"))
    return db


@pytest.mark.asyncio
async def test_email_service_honest_unconfigured_and_smtp_dispatch(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    res = await email_service.send_company_verification_email(
        recipient="founder@acme.io",
        company_name="Acme Ops",
        verification_token="tok-123",
    )
    assert res.sent is False
    assert res.mode == "not_configured"
    assert "no verification email was sent" in res.message.lower()

    sent_messages = []

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def send_message(self, msg) -> None:
            sent_messages.append(msg)

    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_PORT", 587)
    monkeypatch.setattr(settings, "SMTP_USE_TLS", True)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "")
    monkeypatch.setattr(email_service.smtplib, "SMTP", _FakeSMTP)

    smtp_res = await email_service.send_password_reset_email(
        recipient="founder@acme.io",
        reset_token="secret-reset-tok",
    )
    assert smtp_res.sent is True
    assert smtp_res.mode == "smtp"
    assert len(sent_messages) == 1
    assert "secret-reset-tok" in sent_messages[0].get_content()


@pytest.mark.asyncio
async def test_register_company_production_fails_closed_without_smtp(monkeypatch) -> None:
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    from app.schemas.organization import CompanyRegisterRequest

    payload = CompanyRegisterRequest(
        company_name="Prod Ops Co",
        official_email="admin@prodops.io",
        admin_name="Prod Admin",
        password="StrongPassword!123",
    )
    with pytest.raises(ServiceUnavailableError):
        await onboarding_service.register_company(
            _mock_db_empty(),
            payload=payload,
            actor_ip="127.0.0.1",
        )


@pytest.mark.asyncio
async def test_register_and_password_reset_suppress_email_enumeration(monkeypatch) -> None:
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    # Case 1: User email already exists -> 202 with NO dev token or slug leaked
    db_existing = MagicMock()
    db_existing.execute = AsyncMock(
        side_effect=[
            _ScalarResult(None),  # existing org name/slug check
            _ScalarResult(None),  # pending registration slug check
            _ScalarResult(uuid.uuid4()),  # existing User found for email
        ]
    )
    db_existing.commit = AsyncMock()
    db_existing.add = MagicMock()
    db_existing.get_bind = MagicMock(side_effect=RuntimeError("mock"))

    async def _fake_db_existing():
        yield db_existing

    app.dependency_overrides[get_db] = _fake_db_existing
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            reg_res = await client.post(
                "/api/v1/auth/register-company",
                json={
                    "company_name": "Brand New Name",
                    "official_email": "existing.user@company.io",
                    "admin_name": "Someone",
                    "password": "StrongPassword!123",
                },
            )
            assert reg_res.status_code == 202
            body = reg_res.json()
            assert body["accepted"] is True
            assert body["email_sent"] is False
            assert body["delivery_mode"] == "not_configured"
            assert body["dev_verification_token"] is None
            assert body["company_slug"] is None

            # Password reset never returns raw reset tokens or discloses account existence
            db_empty = _mock_db_empty()

            async def _fake_db_empty():
                yield db_empty

            app.dependency_overrides[get_db] = _fake_db_empty
            reset_res = await client.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "unknown@company.io"},
            )
            assert reset_res.status_code == 202
            rbody = reset_res.json()
            assert rbody["accepted"] is True
            assert rbody["email_sent"] is False
            assert rbody["delivery_mode"] == "not_configured"
            assert "token" not in reset_res.text.lower() or "smtp" in reset_res.text.lower()
            assert "issued_raw_token" not in rbody
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()


@pytest.mark.asyncio
async def test_phase_c_auth_endpoints_enforce_rate_limits(monkeypatch) -> None:
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    async def _fake_db():
        yield _mock_db_empty()

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Resend verification: email limit = 4 -> 5th returns 429
            resend_statuses = []
            for _ in range(5):
                r = await client.post(
                    "/api/v1/auth/verify-email/resend",
                    json={"official_email": "probe@acme.io"},
                )
                resend_statuses.append(r.status_code)
            assert resend_statuses[:4] == [202] * 4
            assert resend_statuses[4] == 429

            # Password reset request: email limit = 5 -> 6th returns 429
            reset_req_statuses = []
            for _ in range(6):
                r = await client.post(
                    "/api/v1/auth/password-reset/request",
                    json={"email": "resetprobe@acme.io"},
                )
                reset_req_statuses.append(r.status_code)
            assert reset_req_statuses[:5] == [202] * 5
            assert reset_req_statuses[5] == 429

            # Verify email token brute force: token prefix limit = 8 -> 9th returns 429
            verify_statuses = []
            for _ in range(9):
                r = await client.post(
                    "/api/v1/auth/verify-email",
                    json={"token": "x" * 32},
                )
                verify_statuses.append(r.status_code)
            assert verify_statuses[:8] == [401] * 8
            assert verify_statuses[8] == 429

            # Password reset confirm: IP limit = 10 -> 11th returns 429
            confirm_statuses = []
            for _ in range(11):
                r = await client.post(
                    "/api/v1/auth/password-reset/confirm",
                    json={"token": "y" * 32, "new_password": "StrongPassword!123"},
                )
                confirm_statuses.append(r.status_code)
            assert confirm_statuses[:10] == [401] * 10
            assert confirm_statuses[10] == 429

            # Company registration: email limit = 5 -> 6th returns 429
            await rate_limiter.reset()
            reg_statuses = []
            for idx in range(6):
                r = await client.post(
                    "/api/v1/auth/register-company",
                    json={
                        "company_name": f"RateLimit Co {idx}",
                        "official_email": "same-applicant@rate.io",
                        "admin_name": "Tester",
                        "password": "StrongPassword!123",
                    },
                )
                reg_statuses.append(r.status_code)
            assert reg_statuses[:5] == [202] * 5
            assert reg_statuses[5] == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
