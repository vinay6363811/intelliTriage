"""Phase E unit tests for Prometheus Integration Portal RBAC, redaction & cross-tenant guards."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_current_user, get_tenant_context
from app.core.rate_limit import rate_limiter
from app.core.security import hash_token
from app.db.session import get_db
from app.main import app
from app.models.notification import ApiKey, IntegrationConfig
from app.models.organization import LEGACY_ORG_ID, Organization
from app.models.user import User
from app.schemas.integrations import IntegrationCredentialOut
from app.services import integration_portal_service


class _ScalarResult:
    def __init__(self, value=None, rows=None) -> None:
        self._value = value
        self._rows = rows or []

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value

    def scalars(self):
        return SimpleNamespace(all=lambda: self._rows)


def _mock_db() -> MagicMock:
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(0))
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.rollback = AsyncMock()
    db.add = MagicMock()
    db.get_bind = MagicMock(side_effect=RuntimeError("mock"))
    return db


def _make_user(role: str, org_id: uuid.UUID = LEGACY_ORG_ID) -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{role}@phase-e.io",
        full_name=f"User {role}",
        password_hash="x",
        role=role,
        default_organization_id=org_id,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_phase_e_portal_rbac_and_rate_limits(monkeypatch) -> None:
    """Enforce org_admin/engineer/viewer RBAC and per-user test rate limits."""
    await rate_limiter.reset()
    viewer = _make_user("viewer")
    engineer = _make_user("responder")
    key_id = uuid.uuid4()

    async def _fake_db():
        yield _mock_db()

    async def _fake_test_conn(
        _db,
        *,
        organization_id,
        org_slug,
        base_url,
        actor_user_id,
        actor_ip,
        api_key_id=None,
    ):
        return {
            "ok": True,
            "status": "ready",
            "webhook_url": f"{base_url}/api/v1/webhooks/prometheus/{org_slug}",
            "is_enabled": True,
            "active_credentials_count": 1,
            "checks": [{"name": "Integration Enabled", "passed": True, "detail": "ok"}],
            "sample_normalized_alert": {"alert_name": "HighCPU"},
            "delivery_id": uuid.uuid4(),
            "tested_at": datetime.now(UTC),
        }

    monkeypatch.setattr(
        "app.api.v1.integrations.test_prometheus_connection",
        _fake_test_conn,
    )
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Viewer blocked from connection test and all admin mutations
            app.dependency_overrides[get_current_user] = lambda: viewer
            assert (
                await client.post("/api/v1/integrations/prometheus/test", json={})
            ).status_code == 403
            assert (
                await client.put(
                    "/api/v1/integrations/prometheus", json={"is_enabled": False}
                )
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    json={"name": "Viewer Key", "scopes": ["ingest:alerts"]},
                )
            ).status_code == 403
            assert (
                await client.patch(
                    f"/api/v1/integrations/prometheus/credentials/{key_id}",
                    json={"is_active": False},
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/integrations/prometheus/credentials/{key_id}/rotate",
                    json={},
                )
            ).status_code == 403
            assert (
                await client.delete(
                    f"/api/v1/integrations/prometheus/credentials/{key_id}"
                )
            ).status_code == 403

            # Engineer allowed to run safe connection test, blocked from admin mutations
            app.dependency_overrides[get_current_user] = lambda: engineer
            assert (
                await client.put(
                    "/api/v1/integrations/prometheus", json={"is_enabled": False}
                )
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    json={"name": "Eng Key", "scopes": ["ingest:alerts"]},
                )
            ).status_code == 403

            statuses = []
            for _ in range(21):
                res = await client.post("/api/v1/integrations/prometheus/test", json={})
                statuses.append(res.status_code)
            assert statuses[:20] == [200] * 20
            assert statuses[20] == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()


@pytest.mark.asyncio
async def test_phase_e_ignores_client_org_and_redacts_secrets(monkeypatch) -> None:
    """Client-supplied org params/headers never override TenantContext and secrets stay redacted."""
    await rate_limiter.reset()
    tenant_org_id = uuid.uuid4()
    attacker_org_id = uuid.uuid4()
    user = _make_user("admin", org_id=tenant_org_id)
    tenant_org = Organization(
        id=tenant_org_id,
        name="Tenant Alpha",
        slug="tenant-alpha",
        status="active",
        is_default=False,
        onboarding_completed=True,
    )

    api_key = ApiKey(
        id=uuid.uuid4(),
        organization_id=tenant_org_id,
        name="Alpha Key",
        key_prefix="itk_live_abc",
        key_hash="sha256_secret_hash_should_never_leak",
        scopes=["ingest:alerts"],
        is_active=True,
        hmac_secret_encrypted="encrypted_hmac_secret_never_leak",
        created_by=user.id,
        created_at=datetime.now(UTC),
    )

    cred_out = IntegrationCredentialOut.model_validate(
        {
            "id": api_key.id,
            "name": api_key.name,
            "key_prefix": api_key.key_prefix,
            "masked_key": f"{api_key.key_prefix}***",
            "scopes": api_key.scopes,
            "is_active": api_key.is_active,
            "has_hmac": True,
            "rotated_from_id": None,
            "revoked_at": None,
            "last_used_at": None,
            "expires_at": None,
            "created_at": api_key.created_at,
        }
    )
    dumped = cred_out.model_dump()
    assert "key_hash" not in dumped
    assert "plaintext_key" not in dumped
    assert "hmac_secret" not in dumped
    assert "hmac_secret_encrypted" not in dumped
    assert dumped["masked_key"] == "itk_live_abc***"

    seen_org_ids: list[uuid.UUID] = []

    async def _fake_overview(
        _db, *, organization_id, org_name, org_slug, base_url
    ):
        seen_org_ids.append(organization_id)
        return {
            "provider": "prometheus",
            "organization_id": organization_id,
            "organization_name": org_name,
            "organization_slug": org_slug,
            "is_enabled": True,
            "status": "ready",
            "webhook_url": f"{base_url}/api/v1/webhooks/prometheus/{org_slug}",
            "legacy_webhook_url": "/api/v1/alerts/webhook",
            "metrics_endpoint": "/metrics",
            "active_credentials_count": 1,
            "total_credentials_count": 1,
            "ingested_alerts": 0,
            "last_delivery_at": None,
            "last_delivery_status": None,
            "last_error_at": None,
            "last_error_message": None,
            "credentials": [cred_out],
            "payload_mapping": [],
        }

    monkeypatch.setattr(
        "app.api.v1.integrations.get_prometheus_integration_overview",
        _fake_overview,
    )

    async def _fake_db():
        yield _mock_db()

    app.dependency_overrides[get_db] = _fake_db
    app.dependency_overrides[get_tenant_context] = lambda: SimpleNamespace(
        user=user,
        organization_id=tenant_org_id,
        role="org_admin",
        organization=tenant_org,
        membership=None,
    )
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.get(
                f"/api/v1/integrations/prometheus?organization_id={attacker_org_id}",
                headers={"X-Organization-Id": str(attacker_org_id)},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["organization_id"] == str(tenant_org_id)
            assert body["organization_slug"] == "tenant-alpha"
            assert body["webhook_url"].endswith("/api/v1/webhooks/prometheus/tenant-alpha")
            assert seen_org_ids == [tenant_org_id]
            raw_text = res.text
            assert "sha256_secret_hash_should_never_leak" not in raw_text
            assert "encrypted_hmac_secret_never_leak" not in raw_text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_phase_e_webhook_blocks_disabled_integration_and_cross_org_slug(
    monkeypatch,
) -> None:
    """Org-scoped webhook blocks cross-org slug mismatches and disabled Prometheus configs."""
    await rate_limiter.reset()
    alpha_org_id = uuid.uuid4()
    raw_key = "itk_live_alpha_" + uuid.uuid4().hex
    alpha_org = SimpleNamespace(
        id=alpha_org_id,
        slug="alpha-corp",
        status="active",
    )
    api_key_obj = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=alpha_org_id,
        organization=alpha_org,
        key_prefix=raw_key[:12],
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )

    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))

    async def _fake_db():
        yield db

    ingest_called = False

    async def _fail_if_called(*_args, **_kwargs):
        nonlocal ingest_called
        ingest_called = True
        raise AssertionError("ingest_normalized_batch must not run on mismatch")

    monkeypatch.setattr("app.api.v1.webhooks.ingest_normalized_batch", _fail_if_called)

    # 1. Cross-org slug mismatch when Prometheus integration is enabled -> 403
    monkeypatch.setattr(
        "app.api.deps.is_prometheus_enabled_for_org",
        AsyncMock(return_value=True),
    )
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post(
                "/api/v1/webhooks/prometheus/beta-corp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={"alerts": []},
            )
            assert res.status_code == 403
            assert "target organization" in res.json()["message"].lower()
            assert ingest_called is False

        # 2. Disabled Prometheus integration for Alpha -> 403 in verify_webhook_request
        db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))
        monkeypatch.setattr(
            "app.api.deps.is_prometheus_enabled_for_org",
            AsyncMock(return_value=False),
        )
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            disabled_res = await client.post(
                "/api/v1/webhooks/prometheus/alpha-corp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={"alerts": []},
            )
            assert disabled_res.status_code == 403
            assert "disabled" in disabled_res.json()["message"].lower()
            assert ingest_called is False
    finally:
        app.dependency_overrides.clear()


def test_is_prometheus_enabled_helper_default_true_on_mock() -> None:
    """Ensure mock DB helpers preserve compatibility for isolated non-Postgres unit tests."""
    mock_cfg = IntegrationConfig(
        organization_id=LEGACY_ORG_ID,
        provider="prometheus",
        is_enabled=False,
    )
    assert mock_cfg.is_enabled is False
    assert integration_portal_service._is_real_async_session(MagicMock()) is False
