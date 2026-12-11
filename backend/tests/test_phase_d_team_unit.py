"""Phase D unit tests for invitation SMTP honesty, rate limits, RBAC & org-switch guards."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.exceptions import ServiceUnavailableError
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.main import app
from app.models.organization import LEGACY_ORG_ID
from app.models.user import User
from app.schemas.team import OrganizationInvitationCreateRequest
from app.services import email_service, team_service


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
async def test_member_invitation_email_honest_unconfigured_and_smtp_dispatch(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    res = await email_service.send_member_invitation_email(
        recipient="sre@acme.io",
        organization_name="Acme Ops",
        inviter_name="Alice Admin",
        role="engineer",
        invitation_token="inv-tok-secret",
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
    monkeypatch.setattr(settings, "SMTP_USE_TLS", True)
    monkeypatch.setattr(email_service.smtplib, "SMTP", _FakeSMTP)

    sent = await email_service.send_member_invitation_email(
        recipient="sre@acme.io",
        organization_name="Acme Ops",
        inviter_name="Alice Admin",
        role="engineer",
        invitation_token="inv-tok-secret",
    )
    assert sent.sent is True
    assert sent.mode == "smtp"
    assert len(sent_messages) == 1
    assert "/accept-invite?token=inv-tok-secret" in sent_messages[0].get_content()


@pytest.mark.asyncio
async def test_create_invitation_production_fails_closed_without_smtp(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    payload = OrganizationInvitationCreateRequest(email="sre@prod.io", role="engineer")
    with pytest.raises(ServiceUnavailableError):
        await team_service.create_organization_invitation(
            _mock_db_empty(),
            organization_id=LEGACY_ORG_ID,
            payload=payload,
            actor_user_id=uuid.uuid4(),
            actor_ip="127.0.0.1",
        )


@pytest.mark.asyncio
async def test_phase_d_invitation_and_org_routes_enforce_rbac_and_rate_limits() -> None:
    await rate_limiter.reset()
    viewer = User(
        id=uuid.uuid4(),
        email="viewer@acme.io",
        full_name="Viewer",
        password_hash="x",
        role="viewer",
        default_organization_id=LEGACY_ORG_ID,
        is_active=True,
    )
    engineer = User(
        id=uuid.uuid4(),
        email="eng@acme.io",
        full_name="Engineer",
        password_hash="x",
        role="responder",
        default_organization_id=LEGACY_ORG_ID,
        is_active=True,
    )

    async def _fake_db():
        yield _mock_db_empty()

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Viewer denied listing members or managing invitations (403)
            app.dependency_overrides[get_current_user] = lambda: viewer
            assert (await client.get("/api/v1/organizations/current/members")).status_code == 403
            assert (
                await client.get("/api/v1/organizations/current/invitations")
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/organizations/current/invitations",
                    json={"email": "x@acme.io", "role": "engineer"},
                )
            ).status_code == 403

            # Engineer denied creating/revoking invites or modifying members (403)
            app.dependency_overrides[get_current_user] = lambda: engineer
            assert (
                await client.get("/api/v1/organizations/current/invitations")
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/organizations/current/invitations",
                    json={"email": "x@acme.io", "role": "engineer"},
                )
            ).status_code == 403
            assert (
                await client.patch(
                    f"/api/v1/organizations/current/members/{uuid.uuid4()}",
                    json={"role": "viewer"},
                )
            ).status_code == 403
            assert (
                await client.delete(f"/api/v1/organizations/current/members/{uuid.uuid4()}")
            ).status_code == 403

            # Public invitation preview & accept rate limiting
            app.dependency_overrides.pop(get_current_user, None)
            tok_prefix_statuses = []
            for _ in range(11):
                res = await client.post(
                    "/api/v1/auth/invitations/preview",
                    json={"token": "a" * 32},
                )
                tok_prefix_statuses.append(res.status_code)
            assert tok_prefix_statuses[:10] == [401] * 10
            assert tok_prefix_statuses[10] == 429

            accept_statuses = []
            for _ in range(9):
                res = await client.post(
                    "/api/v1/auth/invitations/accept",
                    json={"token": "b" * 32, "full_name": "Test User"},
                )
                accept_statuses.append(res.status_code)
            assert accept_statuses[:8] == [401] * 8
            assert accept_statuses[8] == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
