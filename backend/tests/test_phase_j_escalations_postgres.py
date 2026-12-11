"""Phase J Stage J.1 PostgreSQL E2E tests: escalation engine, catalog CRUD & isolation."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import generate_api_key
from app.db.session import get_db
from app.main import app
from app.models.incident import Incident, IncidentTimeline
from app.models.notification import (
    ApiKey,
    AuditLog,
    IntegrationConfig,
    NotificationLog,
    PushSubscription,
)
from app.models.service import EscalationStep
from app.services import notification_service
from app.services.escalation_service import execute_due_escalations
from app.workers.supervisor import supervisor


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
    verify = await client.post(
        "/api/v1/auth/verify-email",
        json={"token": reg.json()["dev_verification_token"]},
    )
    assert verify.status_code == 200, verify.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return login.json()["access_token"], login.json()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_catalog_crud_and_cross_tenant_isolation_postgres(
    pg_session_factory, monkeypatch
) -> None:
    """Verify full Service/Team/Member/Dep/Escalation CRUD, DB constraints & org isolation."""
    await rate_limiter.reset()

    async def override_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            tok_a, login_a = await _register_verify_login(
                client,
                company_name="Acme Ops",
                email="admin@acme.test",
                admin_name="Acme Admin",
                password="StrongPassword!123",
            )
            tok_b, login_b = await _register_verify_login(
                client,
                company_name="Beta Cloud",
                email="admin@beta.test",
                admin_name="Beta Admin",
                password="StrongPassword!123",
            )
            org_a = uuid.UUID(login_a["organization"]["id"])
            user_a = uuid.UUID(login_a["user"]["id"])
            user_b = uuid.UUID(login_b["user"]["id"])
            h_a = {"Authorization": f"Bearer {tok_a}"}
            h_b = {"Authorization": f"Bearer {tok_b}"}

            # Beta creates a team & policy that Acme must NEVER reference
            team_b = (
                await client.post(
                    "/api/v1/teams",
                    headers=h_b,
                    json={"name": "Beta SRE", "slug": "beta-sre"},
                )
            ).json()
            pol_b = (
                await client.post(
                    "/api/v1/escalation-policies",
                    headers=h_b,
                    json={
                        "name": "Beta Policy",
                        "steps": [
                            {"step_order": 1, "delay_minutes": 0, "target_type": "all_responders"}
                        ],
                    },
                )
            ).json()

            # Acme creates Team, binds TeamMember, creates EscalationPolicy, Services & Dep edge
            team_a = await client.post(
                "/api/v1/teams",
                headers=h_a,
                json={"name": "Acme Core SRE", "slug": "acme-sre"},
            )
            assert team_a.status_code == 201, team_a.text
            team_a_id = team_a.json()["id"]

            add_mem_cross = await client.post(
                f"/api/v1/teams/{team_a_id}/members",
                headers=h_a,
                json={"user_id": str(user_b), "team_role": "member"},
            )
            assert add_mem_cross.status_code == 404

            add_mem_ok = await client.post(
                f"/api/v1/teams/{team_a_id}/members",
                headers=h_a,
                json={"user_id": str(user_a), "team_role": "lead"},
            )
            assert add_mem_ok.status_code == 201, add_mem_ok.text

            pol_cross = await client.post(
                "/api/v1/escalation-policies",
                headers=h_a,
                json={
                    "name": "Cross Leak",
                    "steps": [
                        {
                            "step_order": 1,
                            "delay_minutes": 0,
                            "target_type": "team",
                            "target_id": team_b["id"],
                        }
                    ],
                },
            )
            assert pol_cross.status_code == 404

            pol_a = await client.post(
                "/api/v1/escalation-policies",
                headers=h_a,
                json={
                    "name": "Acme P1 Policy",
                    "description": "Primary SLA escalation",
                    "steps": [
                        {
                            "step_order": 1,
                            "delay_minutes": 0,
                            "target_type": "team",
                            "target_id": team_a_id,
                        },
                        {
                            "step_order": 2,
                            "delay_minutes": 10,
                            "target_type": "all_responders",
                        },
                    ],
                },
            )
            assert pol_a.status_code == 201, pol_a.text
            pol_a_id = pol_a.json()["id"]

            svc_a = (
                await client.post(
                    "/api/v1/services",
                    headers=h_a,
                    json={
                        "slug": "checkout-api",
                        "name": "Checkout API",
                        "owner_team_id": team_a_id,
                        "escalation_policy_id": pol_a_id,
                        "default_severity": "P1",
                    },
                )
            ).json()
            svc_a2 = (
                await client.post(
                    "/api/v1/services",
                    headers=h_a,
                    json={"slug": "postgres-primary", "name": "Postgres", "default_severity": "P1"},
                )
            ).json()

            # Cross-tenant PATCH rejected
            bad_patch = await client.patch(
                f"/api/v1/services/{svc_a['id']}",
                headers=h_a,
                json={"escalation_policy_id": pol_b["id"]},
            )
            assert bad_patch.status_code == 404

            # Valid PATCH + dependency link/unlink + policy update/delete
            dep = (
                await client.post(
                    "/api/v1/services/dependencies",
                    headers=h_a,
                    json={
                        "service_id": svc_a["id"],
                        "depends_on_service_id": svc_a2["id"],
                        "dependency_type": "hard",
                    },
                )
            ).json()
            assert (
                await client.delete(f"/api/v1/services/dependencies/{dep['id']}", headers=h_a)
            ).status_code == 204
            assert (
                await client.delete(f"/api/v1/services/dependencies/{dep['id']}", headers=h_b)
            ).status_code == 404

            upd_pol = await client.patch(
                f"/api/v1/escalation-policies/{pol_a_id}",
                headers=h_a,
                json={
                    "name": "Acme Updated Policy",
                    "steps": [
                        {"step_order": 1, "delay_minutes": 5, "target_type": "all_responders"}
                    ],
                },
            )
            assert upd_pol.status_code == 200
            assert len(upd_pol.json()["steps"]) == 1

            upd_team = await client.patch(
                f"/api/v1/teams/{team_a_id}",
                headers=h_a,
                json={"name": "Acme Reliability Team"},
            )
            assert upd_team.status_code == 200
            assert upd_team.json()["name"] == "Acme Reliability Team"

            assert (
                await client.delete(f"/api/v1/teams/{team_a_id}/members/{user_a}", headers=h_a)
            ).status_code == 204
            assert (
                await client.delete(f"/api/v1/escalation-policies/{pol_a_id}", headers=h_a)
            ).status_code == 204
            assert (
                await client.delete(f"/api/v1/services/{svc_a2['id']}", headers=h_a)
            ).status_code == 204
            assert (
                await client.delete(f"/api/v1/teams/{team_a_id}", headers=h_a)
            ).status_code == 204

        # Verify SQL constraints + AuditLog records inside PostgreSQL
        async with pg_session_factory() as db:
            logs = (
                await db.execute(
                    select(AuditLog.action).where(AuditLog.organization_id == org_a)
                )
            ).scalars().all()
            for expected_action in (
                "team.created",
                "team.updated",
                "team.deleted",
                "team_member.added",
                "team_member.removed",
                "escalation_policy.created",
                "escalation_policy.updated",
                "escalation_policy.deleted",
                "service_dependency.deleted",
                "service.deleted",
            ):
                assert expected_action in logs

            # Ensure unique constraint uq_escalation_steps_policy_order rejects duplicate step
            with pytest.raises(IntegrityError):
                db.add(
                    EscalationStep(
                        organization_id=org_a,
                        policy_id=uuid.UUID(pol_b["id"]),
                        step_order=1,
                        delay_minutes=0,
                        target_type="all_responders",
                    )
                )
                await db.commit()
            await db.rollback()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_timed_escalation_progression_dedup_ack_halt_and_concurrency_postgres(
    pg_session_factory, monkeypatch
) -> None:
    """Verify live supervisor step progression, duplicate protection, ack halt & SKIP LOCKED."""
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test-pub-key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "test-priv-key")

    delivered_push_endpoints: list[str] = []

    def _fake_send_webpush(sub_info, *_args, **_kwargs) -> int:
        delivered_push_endpoints.append(sub_info["endpoint"])
        return 201

    monkeypatch.setattr(
        notification_service,
        "_send_single_webpush",
        _fake_send_webpush,
    )

    async def override_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            tok_a, login_a = await _register_verify_login(
                client,
                company_name="Escalate Corp",
                email="admin@escalate.test",
                admin_name="Escalate Admin",
                password="StrongPassword!123",
            )
            tok_b, login_b = await _register_verify_login(
                client,
                company_name="Other Org",
                email="admin@other.test",
                admin_name="Other Admin",
                password="StrongPassword!123",
            )
            org_a = uuid.UUID(login_a["organization"]["id"])
            org_b = uuid.UUID(login_b["organization"]["id"])
            user_a = uuid.UUID(login_a["user"]["id"])
            user_b = uuid.UUID(login_b["user"]["id"])
            h_a = {"Authorization": f"Bearer {tok_a}"}

            # Register team, member, 2-step policy (step 1=0m team, step 2=15m all), service
            team_a = (
                await client.post(
                    "/api/v1/teams",
                    headers=h_a,
                    json={"name": "Primary OnCall", "slug": "primary-oncall"},
                )
            ).json()
            await client.post(
                f"/api/v1/teams/{team_a['id']}/members",
                headers=h_a,
                json={"user_id": str(user_a), "team_role": "lead"},
            )
            pol_a = (
                await client.post(
                    "/api/v1/escalation-policies",
                    headers=h_a,
                    json={
                        "name": "Two Step SLA",
                        "steps": [
                            {
                                "step_order": 1,
                                "delay_minutes": 0,
                                "target_type": "team",
                                "target_id": team_a["id"],
                            },
                            {
                                "step_order": 2,
                                "delay_minutes": 15,
                                "target_type": "all_responders",
                            },
                        ],
                    },
                )
            ).json()
            await client.post(
                "/api/v1/services",
                headers=h_a,
                json={
                    "slug": "payments-api",
                    "name": "Payments API",
                    "owner_team_id": team_a["id"],
                    "escalation_policy_id": pol_a["id"],
                    "default_severity": "P1",
                },
            )

            # Seed active push subscriptions for user_a (in org_a) & user_b (in org_b)
            # + webhook key for org_a
            raw_key, key_prefix, key_hash = generate_api_key()
            async with pg_session_factory() as db:
                db.add(
                    ApiKey(
                        organization_id=org_a,
                        name="Escalate Prom Key",
                        key_prefix=key_prefix,
                        key_hash=key_hash,
                        scopes=["ingest:alerts"],
                        is_active=True,
                        created_by=user_a,
                    )
                )
                db.add(
                    IntegrationConfig(
                        organization_id=org_a,
                        provider="prometheus",
                        is_enabled=True,
                    )
                )
                db.add(
                    PushSubscription(
                        organization_id=org_a,
                        user_id=user_a,
                        endpoint="https://fcm.googleapis.com/fcm/send/org-a-lead",
                        p256dh="p256dh-a",
                        auth="auth-a",
                        platform="android_pwa",
                        min_severity="P2",
                        is_active=True,
                    )
                )
                db.add(
                    PushSubscription(
                        organization_id=org_b,
                        user_id=user_b,
                        endpoint="https://fcm.googleapis.com/fcm/send/org-b-leak-check",
                        p256dh="p256dh-b",
                        auth="auth-b",
                        platform="android_pwa",
                        min_severity="P1",
                        is_active=True,
                    )
                )
                await db.commit()

            # Ingest P1 firing alert for payments-api -> incident created with escalation timer
            wh = await client.post(
                "/api/v1/webhooks/prometheus/escalate-corp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={
                    "version": "4",
                    "status": "firing",
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "Payments5xxOutage",
                                "severity": "critical",
                                "service": "payments-api",
                                "env": "prod",
                            },
                            "startsAt": datetime.now(UTC).isoformat(),
                        }
                    ],
                },
            )
            assert wh.status_code == 201, wh.text
            inc_id = uuid.UUID(wh.json()["outcomes"][0]["incident_id"])

            async with pg_session_factory() as db:
                inc = (
                    await db.execute(select(Incident).where(Incident.id == inc_id))
                ).scalar_one()
                assert inc.escalation_step == 0
                assert inc.next_escalation_at is not None

            # Concurrent execute_due_escalations check (SKIP LOCKED -> only 1 runner claims step 1)
            async def run_claim() -> list[dict]:
                async with pg_session_factory() as db_worker:
                    res = await execute_due_escalations(
                        db_worker, now=datetime.now(UTC) + timedelta(seconds=5)
                    )
                    await db_worker.commit()
                    return res

            claim_a, claim_b = await asyncio.gather(run_claim(), run_claim())
            claimed = claim_a + claim_b
            assert len(claimed) == 1
            assert claimed[0]["step_order"] == 1
            assert claimed[0]["target_user_ids"] == [user_a]

            # Dispatch post-commit notification for step 1 & confirm supervisor loop won't duplicate
            from app.services.escalation_service import dispatch_escalation_notifications

            delivered_push_endpoints.clear()
            await dispatch_escalation_notifications(claimed)
            # Re-running dispatch for identical step-1 must be deduplicated cleanly
            await dispatch_escalation_notifications(claimed)
            assert delivered_push_endpoints == ["https://fcm.googleapis.com/fcm/send/org-a-lead"]

            # Running supervisor.run_once before step 2 (+15m) must do nothing
            await supervisor.run_once()
            async with pg_session_factory() as db:
                inc = (await db.execute(select(Incident).where(Incident.id == inc_id))).scalar_one()
                assert inc.escalation_step == 1
                assert inc.next_escalation_at is not None

                # Force step 2 due cleanly and run sweep -> verify step 2 delivers independently
                inc.next_escalation_at = datetime.now(UTC) - timedelta(seconds=1)
                await db.commit()

            await supervisor.run_once()
            async with pg_session_factory() as db:
                inc = (await db.execute(select(Incident).where(Incident.id == inc_id))).scalar_one()
                assert inc.escalation_step == 2
                assert inc.next_escalation_at is None
                timeline_actions = (
                    await db.execute(
                        select(IncidentTimeline.action).where(
                            IncidentTimeline.incident_id == inc_id
                        )
                    )
                ).scalars().all()
                assert timeline_actions.count("policy_escalated") == 2

                push_logs = (
                    await db.execute(
                        select(NotificationLog.dedup_tag, NotificationLog.user_id)
                        .where(NotificationLog.incident_id == inc_id)
                        .where(NotificationLog.channel == "webpush")
                        .where(NotificationLog.status == "sent")
                    )
                ).all()
                esc_logs = [row for row in push_logs if ":escalated:" in (row[0] or "")]
                assert len(esc_logs) == 2
                assert all(uid == user_a for _, uid in push_logs)
                assert any("step-1" in (tag or "") for tag, _ in esc_logs)
                assert any("step-2" in (tag or "") for tag, _ in esc_logs)

            # Verify acknowledging stops further scheduled escalation on a fresh incident
            wh2 = await client.post(
                "/api/v1/webhooks/prometheus/escalate-corp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={
                    "version": "4",
                    "status": "firing",
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "PaymentsLatencyBurst",
                                "severity": "critical",
                                "service": "payments-api",
                                "env": "staging",
                            },
                            "startsAt": datetime.now(UTC).isoformat(),
                        }
                    ],
                },
            )
            assert wh2.status_code == 201
            inc2_id = wh2.json()["outcomes"][0]["incident_id"]
            # Move step 1 timer slightly into the future, then acknowledge before firing
            async with pg_session_factory() as db:
                await db.execute(
                    text(
                        "UPDATE incidents SET next_escalation_at = NOW() + interval '2 minutes' "
                        "WHERE id = :id"
                    ),
                    {"id": uuid.UUID(inc2_id)},
                )
                await db.commit()

            ack_res = await client.post(f"/api/v1/incidents/{inc2_id}/acknowledge", headers=h_a)
            assert ack_res.status_code == 200
            assert ack_res.json()["next_escalation_at"] is None
    finally:
        app.dependency_overrides.clear()
