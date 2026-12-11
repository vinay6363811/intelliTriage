"""Phase E PostgreSQL integration tests for multi-tenant Prometheus integration portal."""

import json
import time
from datetime import UTC, datetime

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import compute_hmac_signature
from app.db.session import get_db
from app.main import app
from app.models.alert import Alert
from app.models.notification import ApiKey, AuditLog, IntegrationDeliveryLog
from app.models.organization import LEGACY_ORG_ID


async def _register_verify_login(
    client: httpx.AsyncClient,
    *,
    company_name: str,
    email: str,
    admin_name: str,
    password: str,
) -> tuple[str, dict]:
    reg = await client.post(
        "/api/v1/auth/register-company",
        json={
            "company_name": company_name,
            "official_email": email,
            "admin_name": admin_name,
            "password": password,
        },
    )
    assert reg.status_code == 202, reg.text
    token = reg.json()["dev_verification_token"]
    verify = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert verify.status_code == 200, verify.text

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return login.json()["access_token"], login.json()


async def _invite_and_accept_member(
    admin_client: httpx.AsyncClient,
    admin_jwt: str,
    *,
    email: str,
    full_name: str,
    role: str,
    password: str,
) -> str:
    inv = await admin_client.post(
        "/api/v1/organizations/current/invitations",
        headers={"Authorization": f"Bearer {admin_jwt}"},
        json={"email": email, "role": role},
    )
    assert inv.status_code == 201, inv.text
    inv_token = inv.json()["dev_invitation_token"]
    accept = await admin_client.post(
        "/api/v1/auth/invitations/accept",
        json={"token": inv_token, "full_name": full_name, "password": password},
    )
    assert accept.status_code == 200, accept.text
    login = await admin_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


def _alertmanager_v4_bytes(service: str, alert_name: str) -> bytes:
    now = datetime.now(UTC).isoformat()
    payload = {
        "version": "4",
        "groupKey": f"group-{service}-{alert_name}",
        "status": "firing",
        "receiver": "intellitriage",
        "groupLabels": {"alertname": alert_name, "service": service},
        "commonLabels": {
            "alertname": alert_name,
            "service": service,
            "env": "production",
            "cluster": "us-east-1",
            "severity": "critical",
        },
        "commonAnnotations": {
            "summary": f"{alert_name} on {service}",
            "description": "Phase E end-to-end PostgreSQL webhook verification.",
        },
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": alert_name,
                    "service": service,
                    "env": "production",
                    "cluster": "us-east-1",
                    "instance": f"{service}-01:9090",
                    "severity": "critical",
                },
                "annotations": {
                    "summary": f"{alert_name} on {service}",
                },
                "startsAt": now,
                "endsAt": "0001-01-01T00:00:00Z",
                "fingerprint": f"fp_{service}_{alert_name}",
            }
        ],
    }
    return json.dumps(payload).encode("utf-8")


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_phase_e_multi_org_prometheus_credentials_rotation_and_isolation(
    pg_session_factory, monkeypatch
) -> None:
    """Full PostgreSQL E2E test for two companies, credential lifecycle, webhooks & isolation."""
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    async def _pg_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _pg_get_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as alpha_client, httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as beta_client, httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as hook_client:
            # 1. Onboard Company Alpha & Company Beta
            alpha_jwt, alpha_login = await _register_verify_login(
                alpha_client,
                company_name="Alpha Telemetry Inc",
                email="alice@alpha-e.io",
                admin_name="Alice Admin",
                password="AlphaStrong!Password1",
            )
            alpha_org_id = alpha_login["organization"]["id"]
            alpha_slug = alpha_login["organization"]["slug"]

            beta_jwt, beta_login = await _register_verify_login(
                beta_client,
                company_name="Beta Telemetry Co",
                email="bob@beta-e.io",
                admin_name="Bob Admin",
                password="BetaStrong!Password1",
            )
            beta_org_id = beta_login["organization"]["id"]
            beta_slug = beta_login["organization"]["slug"]
            assert alpha_org_id != beta_org_id

            # Invite engineer & viewer in Company Alpha
            eng_jwt = await _invite_and_accept_member(
                alpha_client,
                alpha_jwt,
                email="eng@alpha-e.io",
                full_name="Evan Engineer",
                role="engineer",
                password="EngStrong!Password1",
            )
            viewer_jwt = await _invite_and_accept_member(
                alpha_client,
                alpha_jwt,
                email="view@alpha-e.io",
                full_name="Vera Viewer",
                role="viewer",
                password="ViewStrong!Password1",
            )

            # 2. Initial overview before credentials
            init_alpha = await alpha_client.get(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert init_alpha.status_code == 200
            init_body = init_alpha.json()
            assert init_body["status"] == "unconfigured"
            assert init_body["organization_slug"] == alpha_slug
            assert init_body["webhook_url"].endswith(
                f"/api/v1/webhooks/prometheus/{alpha_slug}"
            )
            assert init_body["active_credentials_count"] == 0

            # 3. Issue Alpha credential (with HMAC) and Beta credential
            alpha_cred_res = await alpha_client.post(
                "/api/v1/integrations/prometheus/credentials",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"name": "Alpha Prod Cluster", "enable_hmac": True},
            )
            assert alpha_cred_res.status_code == 201, alpha_cred_res.text
            alpha_cred = alpha_cred_res.json()
            alpha_key = alpha_cred["plaintext_key"]
            alpha_hmac = alpha_cred["hmac_secret"]
            assert alpha_key.startswith("itk_live_")
            assert alpha_hmac
            assert alpha_cred["masked_key"].endswith("***")

            # Subsequent GET overview must NOT contain raw plaintext secrets or hashes
            alpha_overview_after = await alpha_client.get(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert alpha_overview_after.status_code == 200
            assert alpha_overview_after.json()["status"] == "ready"
            assert alpha_overview_after.json()["active_credentials_count"] == 1
            assert alpha_key not in alpha_overview_after.text
            assert alpha_hmac not in alpha_overview_after.text

            beta_cred_res = await beta_client.post(
                "/api/v1/integrations/prometheus/credentials",
                headers={"Authorization": f"Bearer {beta_jwt}"},
                json={"name": "Beta Prod Cluster", "enable_hmac": False},
            )
            assert beta_cred_res.status_code == 201, beta_cred_res.text
            beta_key = beta_cred_res.json()["plaintext_key"]

            # 4. Deliver signed Alertmanager v4 alert to Alpha's org-specific URL
            body_bytes = _alertmanager_v4_bytes("alpha-checkout", "High5xxRate")
            ts_header = str(int(time.time()))
            sig = compute_hmac_signature(body_bytes, alpha_hmac, ts_header)
            hmac_headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {alpha_key}",
                "X-IntelliTriage-Signature": sig,
                "X-IntelliTriage-Timestamp": ts_header,
            }
            hook_ok = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=body_bytes,
                headers=hmac_headers,
            )
            assert hook_ok.status_code == 201, hook_ok.text
            assert hook_ok.json()["created_incidents"] == 1

            alpha_connected = await alpha_client.get(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert alpha_connected.status_code == 200
            assert alpha_connected.json()["status"] == "connected"
            assert alpha_connected.json()["ingested_alerts"] == 1
            assert alpha_connected.json()["last_delivery_status"] == "succeeded"

            # Verify Beta sees ZERO Alpha alerts or deliveries
            beta_deliveries = await beta_client.get(
                "/api/v1/integrations/prometheus/deliveries",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert beta_deliveries.status_code == 200
            assert beta_deliveries.json()["total"] == 0

            # Cross-org credential management attempt -> 404 (isolated)
            cross_del = await beta_client.delete(
                f"/api/v1/integrations/prometheus/credentials/{alpha_cred['id']}",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert cross_del.status_code == 404

            # 5. Cross-org webhook attempt: Alpha key sent to Beta URL -> 403
            bad_cross_hook = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                content=body_bytes,
                headers=hmac_headers,
            )
            assert bad_cross_hook.status_code == 403
            beta_deliveries_after_attack = await beta_client.get(
                "/api/v1/integrations/prometheus/deliveries",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert beta_deliveries_after_attack.json()["total"] == 0

            # 6. Disable Alpha integration -> rejects webhooks 403 -> re-enable
            dis_cfg = await alpha_client.put(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"is_enabled": False},
            )
            assert dis_cfg.status_code == 200
            assert dis_cfg.json()["is_enabled"] is False
            assert dis_cfg.json()["status"] == "disabled"

            blocked_disabled = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=body_bytes,
                headers=hmac_headers,
            )
            assert blocked_disabled.status_code == 403

            en_cfg = await alpha_client.put(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"is_enabled": True},
            )
            assert en_cfg.status_code == 200
            assert en_cfg.json()["is_enabled"] is True

            # 7. Credential toggle disable -> 401 -> enable -> rotate -> old revoked
            dis_key = await alpha_client.patch(
                f"/api/v1/integrations/prometheus/credentials/{alpha_cred['id']}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"is_active": False},
            )
            assert dis_key.status_code == 200
            assert dis_key.json()["is_active"] is False

            unauth_disabled_key = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=body_bytes,
                headers=hmac_headers,
            )
            assert unauth_disabled_key.status_code == 401

            re_en_key = await alpha_client.patch(
                f"/api/v1/integrations/prometheus/credentials/{alpha_cred['id']}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"is_active": True},
            )
            assert re_en_key.status_code == 200
            assert re_en_key.json()["is_active"] is True

            rot_res = await alpha_client.post(
                f"/api/v1/integrations/prometheus/credentials/{alpha_cred['id']}/rotate",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"revoke_old_immediately": True, "enable_hmac": False},
            )
            assert rot_res.status_code == 200, rot_res.text
            rot_cred = rot_res.json()
            rot_key = rot_cred["plaintext_key"]
            assert rot_cred["rotated_from_id"] == alpha_cred["id"]
            assert rot_key != alpha_key

            # Old rotated key fails 401 and cannot be re-enabled (409)
            assert (
                await hook_client.post(
                    f"/api/v1/webhooks/prometheus/{alpha_slug}",
                    content=body_bytes,
                    headers=hmac_headers,
                )
            ).status_code == 401
            assert (
                await alpha_client.patch(
                    f"/api/v1/integrations/prometheus/credentials/{alpha_cred['id']}",
                    headers={"Authorization": f"Bearer {alpha_jwt}"},
                    json={"is_active": True},
                )
            ).status_code == 409

            # New rotated key works cleanly
            rot_hook = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=_alertmanager_v4_bytes("alpha-billing", "WorkerQueueFull"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {rot_key}",
                },
            )
            assert rot_hook.status_code == 201, rot_hook.text

            # Permanent revoke on rotated key
            rev_res = await alpha_client.delete(
                f"/api/v1/integrations/prometheus/credentials/{rot_cred['id']}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert rev_res.status_code == 204
            assert (
                await hook_client.post(
                    f"/api/v1/webhooks/prometheus/{alpha_slug}",
                    content=body_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {rot_key}",
                    },
                )
            ).status_code == 401

            # 8. Invalid JSON to Beta records failed delivery + last_error_message
            bad_json_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                content=b"{not-valid-json",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {beta_key}",
                },
            )
            assert bad_json_res.status_code == 400
            beta_after_err = await beta_client.get(
                "/api/v1/integrations/prometheus",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert beta_after_err.status_code == 200
            assert beta_after_err.json()["last_error_at"] is not None
            assert beta_after_err.json()["last_error_message"]

            # 9. Engineer & Viewer RBAC against PostgreSQL
            eng_test = await alpha_client.post(
                "/api/v1/integrations/prometheus/test",
                headers={"Authorization": f"Bearer {eng_jwt}"},
                json={"mode": "verify"},
            )
            assert eng_test.status_code == 200
            assert eng_test.json()["is_enabled"] is True

            assert (
                await alpha_client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                    json={"name": "Nope", "scopes": ["ingest:alerts"]},
                )
            ).status_code == 403

            assert (
                await alpha_client.get(
                    "/api/v1/integrations/prometheus",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                )
            ).status_code == 200
            assert (
                await alpha_client.post(
                    "/api/v1/integrations/prometheus/test",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                    json={"mode": "verify"},
                )
            ).status_code == 403

            # 10. Direct DB verification of tenant-scoped alerts, deliveries & audit logs
            async with pg_session_factory() as verify_session:
                beta_alerts = (
                    await verify_session.execute(
                        select(Alert).where(Alert.organization_id == beta_org_id)
                    )
                ).scalars().all()
                assert len(beta_alerts) == 0

                alpha_logs = (
                    await verify_session.execute(
                        select(IntegrationDeliveryLog).where(
                            IntegrationDeliveryLog.organization_id == alpha_org_id
                        )
                    )
                ).scalars().all()
                assert any(row.status == "succeeded" for row in alpha_logs)
                assert any(
                    row.error_code == "cross_tenant_credential_mismatch" for row in alpha_logs
                )
                assert any(row.is_test is True for row in alpha_logs)

                # Confirm key_hash / hmac secrets untouched by legacy org
                legacy_keys = (
                    await verify_session.execute(
                        select(ApiKey).where(ApiKey.organization_id == LEGACY_ORG_ID)
                    )
                ).scalars().all()
                assert len(legacy_keys) == 0

                audit_actions = {
                    row.action
                    for row in (
                        await verify_session.execute(
                            select(AuditLog).where(AuditLog.organization_id == alpha_org_id)
                        )
                    )
                    .scalars()
                    .all()
                }
                assert {
                    "api_key.created",
                    "api_key.toggled",
                    "api_key.rotated",
                    "api_key.revoked",
                    "integration.prometheus.updated",
                    "integration.prometheus.tested",
                }.issubset(audit_actions)
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
