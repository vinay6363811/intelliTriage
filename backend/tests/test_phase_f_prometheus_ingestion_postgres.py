"""Phase F PostgreSQL integration tests for multi-org Alertmanager ingestion."""

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import compute_hmac_signature
from app.db.session import get_db
from app.main import app
from app.models.alert import Alert, AlertEvent
from app.models.incident import Incident
from app.models.notification import IntegrationDeliveryLog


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


def _signed_headers(raw_key: str, hmac_secret: str | None, body: bytes, **extra: str) -> dict:
    hdrs: dict[str, str] = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {raw_key}",
        **extra,
    }
    if hmac_secret:
        ts = str(int(time.time()))
        hdrs["X-IntelliTriage-Signature"] = compute_hmac_signature(body, hmac_secret, ts)
        hdrs["X-IntelliTriage-Timestamp"] = ts
    return hdrs


def _am_v4_bytes(
    *,
    alertname: str,
    service: str,
    severity: str = "warning",
    status: str = "firing",
    instance: str = "pod-01",
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    extra_top: dict | None = None,
    extra_labels: dict | None = None,
) -> bytes:
    start_dt = starts_at or datetime.now(UTC)
    payload: dict = {
        "version": "4",
        "groupKey": f"grp-{service}-{alertname}",
        "status": status,
        "receiver": "intellitriage",
        "commonLabels": {
            "service": service,
            "env": "production",
            "cluster": "us-east-1",
            **(extra_labels or {}),
        },
        "alerts": [
            {
                "status": status,
                "labels": {
                    "alertname": alertname,
                    "service": service,
                    "env": "production",
                    "cluster": "us-east-1",
                    "instance": instance,
                    "severity": severity,
                },
                "annotations": {
                    "summary": f"{alertname} on {service}",
                    "description": "Multi-tenant Prometheus v4 payload",
                },
                "startsAt": start_dt.isoformat(),
                "endsAt": (
                    ends_at.isoformat() if ends_at else "0001-01-01T00:00:00Z"
                ),
            }
        ],
    }
    if extra_top:
        payload.update(extra_top)
    return json.dumps(payload).encode("utf-8")


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_phase_f_multi_org_ingestion_isolation_dedup_correlation_and_concurrency(
    pg_session_factory, monkeypatch
) -> None:
    """End-to-end PostgreSQL verification of Phase F multi-org Prometheus ingestion."""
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
            # 1. Onboard Company Alpha & Company Beta + credentials
            alpha_jwt, alpha_login = await _register_verify_login(
                alpha_client,
                company_name="Alpha Payments Inc",
                email="alice@alpha-f.io",
                admin_name="Alice Alpha",
                password="AlphaStrong!Password1",
            )
            alpha_org_id = uuid.UUID(alpha_login["organization"]["id"])
            alpha_slug = alpha_login["organization"]["slug"]

            beta_jwt, beta_login = await _register_verify_login(
                beta_client,
                company_name="Beta Logistics Corp",
                email="bob@beta-f.io",
                admin_name="Bob Beta",
                password="BetaStrong!Password1",
            )
            beta_org_id = uuid.UUID(beta_login["organization"]["id"])
            beta_slug = beta_login["organization"]["slug"]

            alpha_hdr = {"Authorization": f"Bearer {alpha_jwt}"}
            beta_hdr = {"Authorization": f"Bearer {beta_jwt}"}

            a_cred = (
                await alpha_client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    headers=alpha_hdr,
                    json={"name": "Alpha AM", "enable_hmac": True},
                )
            ).json()
            alpha_key = a_cred["plaintext_key"]
            alpha_hmac = a_cred["hmac_secret"]

            b_cred = (
                await beta_client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    headers=beta_hdr,
                    json={"name": "Beta AM", "enable_hmac": False},
                )
            ).json()
            beta_key = b_cred["plaintext_key"]

            # Create identical service slugs & dependency edge in BOTH orgs independently
            for cli, hdr in ((alpha_client, alpha_hdr), (beta_client, beta_hdr)):
                s_checkout = await cli.post(
                    "/api/v1/services",
                    headers=hdr,
                    json={"slug": "checkout-api", "name": "Checkout API", "default_severity": "P2"},
                )
                assert s_checkout.status_code == 201
                s_ledger = await cli.post(
                    "/api/v1/services",
                    headers=hdr,
                    json={"slug": "ledger-db", "name": "Ledger DB", "default_severity": "P1"},
                )
                assert s_ledger.status_code == 201
                dep = await cli.post(
                    "/api/v1/services/dependencies",
                    headers=hdr,
                    json={
                        "service_id": s_checkout.json()["id"],
                        "depends_on_service_id": s_ledger.json()["id"],
                        "dependency_type": "hard",
                    },
                )
                assert dep.status_code == 201

            # Alpha creates a Silence rule for MaintSilenced (must NEVER suppress Beta!)
            now = datetime.now(UTC)
            sil_res = await alpha_client.post(
                "/api/v1/silences",
                headers=alpha_hdr,
                json={
                    "name": "Alpha Maintenance",
                    "matchers": [
                        {"name": "alertname", "value": "MaintSilenced", "is_regex": False}
                    ],
                    "starts_at": (now - timedelta(minutes=5)).isoformat(),
                    "ends_at": (now + timedelta(minutes=30)).isoformat(),
                    "reason": "Alpha planned deploy",
                },
            )
            assert sil_res.status_code == 201

            # 2. Spoofed client org header/query/payload routes strictly by Alpha credential
            spoof_body = _am_v4_bytes(
                alertname="HighCPU",
                service="checkout-api",
                severity="warning",
                starts_at=now,
                extra_top={"organization_id": str(beta_org_id)},
                extra_labels={"organization_id": str(beta_org_id)},
            )
            spoof_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}?organization_id={beta_org_id}",
                content=spoof_body,
                headers=_signed_headers(
                    alpha_key,
                    alpha_hmac,
                    spoof_body,
                    **{"X-Organization-Id": str(beta_org_id)},
                ),
            )
            assert spoof_res.status_code == 201, spoof_res.text
            assert spoof_res.json()["created_incidents"] == 1
            alpha_inc_id = spoof_res.json()["outcomes"][0]["incident_id"]
            alpha_alert_id = spoof_res.json()["outcomes"][0]["alert_id"]

            # Beta has zero alerts or incidents and gets 404 on Alpha IDs
            assert (
                await beta_client.get("/api/v1/alerts", headers=beta_hdr)
            ).json()["total"] == 0
            assert (
                await beta_client.get(f"/api/v1/alerts/{alpha_alert_id}", headers=beta_hdr)
            ).status_code == 404
            assert (
                await beta_client.get(f"/api/v1/incidents/{alpha_inc_id}", headers=beta_hdr)
            ).status_code == 404

            # Cross-tenant slug mismatch fails 403 and logs rejection in Alpha only
            cross_url_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                content=spoof_body,
                headers=_signed_headers(alpha_key, alpha_hmac, spoof_body),
            )
            assert cross_url_res.status_code == 403
            assert (
                await beta_client.get(
                    "/api/v1/integrations/prometheus/deliveries", headers=beta_hdr
                )
            ).json()["total"] == 0

            # 3. Enable/disable isolation: disable Alpha -> 403, Beta unaffected (201)
            dis_alpha = await alpha_client.put(
                "/api/v1/integrations/prometheus",
                headers=alpha_hdr,
                json={"is_enabled": False},
            )
            assert dis_alpha.status_code == 200
            assert (
                await hook_client.post(
                    f"/api/v1/webhooks/prometheus/{alpha_slug}",
                    content=spoof_body,
                    headers=_signed_headers(alpha_key, alpha_hmac, spoof_body),
                )
            ).status_code == 403

            beta_cpu_body = _am_v4_bytes(
                alertname="HighCPU",
                service="checkout-api",
                severity="warning",
                starts_at=now,
            )
            beta_first = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                content=beta_cpu_body,
                headers=_signed_headers(beta_key, None, beta_cpu_body),
            )
            assert beta_first.status_code == 201
            beta_inc_id = beta_first.json()["outcomes"][0]["incident_id"]
            assert beta_inc_id != alpha_inc_id

            # Re-enable Alpha cleanly
            assert (
                await alpha_client.put(
                    "/api/v1/integrations/prometheus",
                    headers=alpha_hdr,
                    json={"is_enabled": True},
                )
            ).status_code == 200

            # 4. Dependency correlation & severity escalation isolated per organization
            alpha_dep_body = _am_v4_bytes(
                alertname="DBPoolExhausted",
                service="ledger-db",
                severity="critical",
                starts_at=now + timedelta(seconds=30),
            )
            alpha_dep_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=alpha_dep_body,
                headers=_signed_headers(alpha_key, alpha_hmac, alpha_dep_body),
            )
            assert alpha_dep_res.status_code == 201
            assert alpha_dep_res.json()["attached_alerts"] == 1
            assert alpha_dep_res.json()["outcomes"][0]["incident_id"] == alpha_inc_id

            alpha_inc_detail = (
                await alpha_client.get(f"/api/v1/incidents/{alpha_inc_id}", headers=alpha_hdr)
            ).json()
            assert alpha_inc_detail["severity"] == "P1"
            assert alpha_inc_detail["alert_count"] == 2

            beta_inc_detail = (
                await beta_client.get(f"/api/v1/incidents/{beta_inc_id}", headers=beta_hdr)
            ).json()
            assert beta_inc_detail["severity"] == "P3"
            assert beta_inc_detail["alert_count"] == 1

            # Silence isolation: MaintSilenced suppressed in Alpha, fires incident in Beta
            maint_body = _am_v4_bytes(
                alertname="MaintSilenced",
                service="checkout-api",
                severity="high",
                starts_at=now,
            )
            a_sil = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=maint_body,
                headers=_signed_headers(alpha_key, alpha_hmac, maint_body),
            )
            assert a_sil.status_code == 200
            assert a_sil.json()["suppressed_alerts"] == 1

            b_sil = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                content=maint_body,
                headers=_signed_headers(beta_key, None, maint_body),
            )
            assert b_sil.status_code == 201
            assert b_sil.json()["suppressed_alerts"] == 0
            assert b_sil.json()["attached_alerts"] == 1

            # 5. Idempotency replay (same key -> 200, different payload -> 409) & retries
            idem_body = _am_v4_bytes(
                alertname="LatencySpike",
                service="checkout-api",
                severity="high",
                starts_at=now + timedelta(seconds=60),
            )
            r1 = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=idem_body,
                headers=_signed_headers(
                    alpha_key, alpha_hmac, idem_body, **{"Idempotency-Key": "am-retry-001"}
                ),
            )
            assert r1.status_code == 201
            r2 = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=idem_body,
                headers=_signed_headers(
                    alpha_key, alpha_hmac, idem_body, **{"Idempotency-Key": "am-retry-001"}
                ),
            )
            assert r2.status_code == 200
            assert r2.json()["idempotent_replay"] is True

            diff_body = _am_v4_bytes(
                alertname="DifferentPayload",
                service="checkout-api",
                severity="high",
                starts_at=now + timedelta(seconds=60),
            )
            r_conflict = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=diff_body,
                headers=_signed_headers(
                    alpha_key, alpha_hmac, diff_body, **{"Idempotency-Key": "am-retry-001"}
                ),
            )
            assert r_conflict.status_code == 409

            # Retried delivery without Idempotency-Key deduplicates in place
            r_dup = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=idem_body,
                headers=_signed_headers(alpha_key, alpha_hmac, idem_body),
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["deduplicated_alerts"] == 1

            # Generic JSON webhook compatibility under /api/v1/alerts/webhook
            gen_bytes = json.dumps(
                {
                    "alert_name": "CustomWorkerStall",
                    "status": "firing",
                    "severity": "high",
                    "source": "custom-monitor",
                    "service": "checkout-api",
                    "env": "production",
                }
            ).encode("utf-8")
            gen_res = await hook_client.post(
                "/api/v1/alerts/webhook",
                content=gen_bytes,
                headers=_signed_headers(beta_key, None, gen_bytes),
            )
            assert gen_res.status_code == 201
            assert gen_res.json()["source"] == "custom-monitor"

            # 6. Out-of-order intra-batch [resolved@T+3m, firing@T] resolves cleanly
            t_start = now + timedelta(minutes=1)
            t_end = t_start + timedelta(minutes=3)
            ooo_batch = json.dumps(
                {
                    "version": "4",
                    "status": "resolved",
                    "commonLabels": {
                        "service": "checkout-api",
                        "env": "production",
                        "cluster": "us-east-1",
                    },
                    "alerts": [
                        {
                            "status": "resolved",
                            "labels": {
                                "alertname": "OutOfOrderFlap",
                                "service": "checkout-api",
                                "severity": "warning",
                                "instance": "pod-ooo",
                            },
                            "startsAt": t_start.isoformat(),
                            "endsAt": t_end.isoformat(),
                        },
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "OutOfOrderFlap",
                                "service": "checkout-api",
                                "severity": "warning",
                                "instance": "pod-ooo",
                            },
                            "startsAt": t_start.isoformat(),
                            "endsAt": "0001-01-01T00:00:00Z",
                        },
                    ],
                }
            ).encode("utf-8")
            ooo_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=ooo_batch,
                headers=_signed_headers(alpha_key, alpha_hmac, ooo_batch),
            )
            assert ooo_res.status_code == 201
            assert ooo_res.json()["resolved_alerts"] == 1
            ooo_alert_id = ooo_res.json()["outcomes"][0]["alert_id"]
            ooo_fetched = (
                await alpha_client.get(f"/api/v1/alerts/{ooo_alert_id}", headers=alpha_hdr)
            ).json()
            assert ooo_fetched["status"] == "resolved"

            # 7. Concurrent identical multi-org burst (5x Alpha + 5x Beta simultaneously)
            burst_alpha_bytes = _am_v4_bytes(
                alertname="ConcurrentBurst",
                service="checkout-api",
                severity="critical",
                instance="pod-burst",
                starts_at=now + timedelta(minutes=2),
            )
            burst_beta_bytes = _am_v4_bytes(
                alertname="ConcurrentBurst",
                service="checkout-api",
                severity="critical",
                instance="pod-burst",
                starts_at=now + timedelta(minutes=2),
            )

            async def _send_alpha_burst():
                return await hook_client.post(
                    f"/api/v1/webhooks/prometheus/{alpha_slug}",
                    content=burst_alpha_bytes,
                    headers=_signed_headers(alpha_key, alpha_hmac, burst_alpha_bytes),
                )

            async def _send_beta_burst():
                return await hook_client.post(
                    f"/api/v1/webhooks/prometheus/{beta_slug}",
                    content=burst_beta_bytes,
                    headers=_signed_headers(beta_key, None, burst_beta_bytes),
                )

            burst_results = await asyncio.gather(
                *[_send_alpha_burst() for _ in range(5)],
                *[_send_beta_burst() for _ in range(5)],
            )
            assert all(r.status_code in (200, 201) for r in burst_results)

            # Verify exact occurrence_count == 5 per org and distinct rows per org
            async with pg_session_factory() as verify_session:
                alpha_burst = (
                    await verify_session.execute(
                        select(Alert).where(
                            Alert.organization_id == alpha_org_id,
                            Alert.alert_name == "ConcurrentBurst",
                        )
                    )
                ).scalars().all()
                beta_burst = (
                    await verify_session.execute(
                        select(Alert).where(
                            Alert.organization_id == beta_org_id,
                            Alert.alert_name == "ConcurrentBurst",
                        )
                    )
                ).scalars().all()
                assert len(alpha_burst) == 1
                assert len(beta_burst) == 1
                assert alpha_burst[0].occurrence_count == 5
                assert beta_burst[0].occurrence_count == 5

                alpha_events = (
                    await verify_session.execute(
                        select(AlertEvent).where(
                            AlertEvent.organization_id == alpha_org_id,
                            AlertEvent.alert_id == alpha_burst[0].id,
                        )
                    )
                ).scalars().all()
                assert len(alpha_events) == 5

                # Telemetry records idempotent_replay and 409 rejection safely
                alpha_deliv = (
                    await verify_session.execute(
                        select(IntegrationDeliveryLog).where(
                            IntegrationDeliveryLog.organization_id == alpha_org_id
                        )
                    )
                ).scalars().all()
                assert any(row.idempotent_replay is True for row in alpha_deliv)
                assert any(
                    row.http_status == 409 and row.status == "rejected" for row in alpha_deliv
                )
                for row in alpha_deliv:
                    assert alpha_key not in (row.error_message or "")

                alpha_inc_cnt = len(
                    (
                        await verify_session.execute(
                            select(Incident).where(Incident.organization_id == alpha_org_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert alpha_inc_cnt == 1

            # Unrelated service in Alpha creates a distinct second incident
            unrel_body = _am_v4_bytes(
                alertname="SearchQueueLag",
                service="search-api",
                severity="high",
                starts_at=now + timedelta(minutes=3),
            )
            unrel_res = await hook_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                content=unrel_body,
                headers=_signed_headers(alpha_key, alpha_hmac, unrel_body),
            )
            assert unrel_res.status_code == 201
            assert unrel_res.json()["created_incidents"] == 1

            # 8. Workspace alert counts & ingestion status endpoints
            a_portal = (
                await alpha_client.get("/api/v1/integrations/prometheus", headers=alpha_hdr)
            ).json()
            b_portal = (
                await beta_client.get("/api/v1/integrations/prometheus", headers=beta_hdr)
            ).json()
            assert a_portal["status"] == "connected"
            assert a_portal["total_alert_occurrences"] > a_portal["ingested_alerts"]
            assert a_portal["duplicate_alerts_suppressed"] >= 5
            assert a_portal["open_incidents"] == 2
            assert a_portal["firing_alerts"] >= 1
            assert b_portal["duplicate_alerts_suppressed"] >= 4
            assert a_portal["organization_slug"] == alpha_slug
            assert b_portal["organization_slug"] == beta_slug

            a_status = (
                await alpha_client.get("/api/v1/integrations/status", headers=alpha_hdr)
            ).json()
            assert (
                a_status["prometheus"]["total_alert_occurrences"]
                == a_portal["total_alert_occurrences"]
            )
            assert a_status["prometheus"]["open_incidents"] == a_portal["open_incidents"]
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
