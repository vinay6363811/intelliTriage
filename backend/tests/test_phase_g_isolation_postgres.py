"""Phase G Postgres E2E: multi-tenant incident, analytics, WS, Slack & push isolation."""

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.rate_limit import rate_limiter
from app.core.security import compute_hmac_signature
from app.core.ws_manager import WebSocketManager, ws_manager
from app.db.session import get_db
from app.main import app
from app.models.notification import PushSubscription
from app.services import notification_service, slack_service
from app.services.notification_service import dispatch_push_for_incident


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


def _prom_payload(
    *,
    alertname: str,
    service: str,
    severity: str = "critical",
    status: str = "firing",
    starts_at: datetime | None = None,
) -> bytes:
    ts = (starts_at or datetime.now(UTC)).isoformat()
    return json.dumps(
        {
            "version": "4",
            "groupKey": f"grp-{service}-{alertname}",
            "status": status,
            "receiver": "intellitriage",
            "commonLabels": {
                "service": service,
                "env": "production",
                "cluster": "us-east-1",
            },
            "alerts": [
                {
                    "status": status,
                    "labels": {
                        "alertname": alertname,
                        "service": service,
                        "env": "production",
                        "cluster": "us-east-1",
                        "instance": "pod-01",
                        "severity": severity,
                    },
                    "annotations": {"summary": f"{alertname} on {service}"},
                    "startsAt": ts,
                    "endsAt": "0001-01-01T00:00:00Z",
                }
            ],
        }
    ).encode("utf-8")


def _signed_headers(raw_key: str, hmac_secret: str | None, body: bytes) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {raw_key}"}
    if hmac_secret:
        ts = str(int(time.time()))
        headers["X-IntelliTriage-Signature"] = compute_hmac_signature(body, hmac_secret, ts)
        headers["X-IntelliTriage-Timestamp"] = ts
    return headers


class _FakeWS:
    def __init__(self) -> None:
        self.sent_texts: list[str] = []
        self.closed_codes: list[int] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, data: dict) -> None:
        self.sent_texts.append(json.dumps(data))

    async def close(self, code: int = 1000, **_kwargs) -> None:
        self.closed_codes.append(code)


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_phase_g_end_to_end_multi_tenant_incidents_analytics_ws_slack_and_push(
    pg_session_factory,
    monkeypatch,
) -> None:
    """Real PostgreSQL verification across 2 orgs with overlapping identifiers and shared users."""
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "phaseg-vapid-public-key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "phaseg-vapid-private-secret")

    async def _pg_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _pg_get_db
    monkeypatch.setattr(notification_service, "get_session_factory", lambda: pg_session_factory)
    monkeypatch.setattr(slack_service, "get_session_factory", lambda: pg_session_factory)

    # Mock external Web Push and Slack HTTP transports safely offline
    delivered_pushes: list[tuple[str, dict]] = []

    def _fake_webpush(sub_info: dict, payload_json: str, *_args) -> int:
        delivered_pushes.append((sub_info["endpoint"], json.loads(payload_json)))
        return 201

    class _FakeSlackClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, *_args, **_kwargs):
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(notification_service, "_send_single_webpush", _fake_webpush)
    monkeypatch.setattr(
        slack_service,
        "httpx",
        SimpleNamespace(
            AsyncClient=_FakeSlackClient,
            HTTPError=httpx.HTTPError,
        ),
    )

    try:
        async with (
            httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
                cookies=httpx.Cookies(),
            ) as alpha_client,
            httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
                cookies=httpx.Cookies(),
            ) as beta_client,
            httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
                cookies=httpx.Cookies(),
            ) as multi_client,
        ):
            # 1. Onboard Company Alpha & Company Beta
            alpha_jwt, alpha_login = await _register_verify_login(
                alpha_client,
                company_name="Alpha Telemetry Corp",
                email="maya@alpha-g.io",
                admin_name="Maya Multi",
                password="AlphaStrong!Password1",
            )
            alpha_org_id = uuid.UUID(alpha_login["organization"]["id"])
            alpha_slug = alpha_login["organization"]["slug"]
            maya_user_id = uuid.UUID(alpha_login["user"]["id"])

            beta_jwt, beta_login = await _register_verify_login(
                beta_client,
                company_name="Beta Payments Inc",
                email="bob@beta-g.io",
                admin_name="Bob Beta",
                password="BetaStrong!Password1",
            )
            beta_org_id = uuid.UUID(beta_login["organization"]["id"])
            beta_slug = beta_login["organization"]["slug"]

            alpha_hdr = {"Authorization": f"Bearer {alpha_jwt}"}
            beta_hdr = {"Authorization": f"Bearer {beta_jwt}"}

            # Invite Alpha Engineer & Beta assigns Maya as Viewer (shared multi-org user!)
            eng_inv = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers=alpha_hdr,
                json={"email": "eng@alpha-g.io", "role": "engineer"},
            )
            assert eng_inv.status_code == 201
            await alpha_client.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": eng_inv.json()["dev_invitation_token"],
                    "full_name": "Alex Alpha Engineer",
                    "password": "EngStrong!Password1",
                },
            )
            eng_login = await alpha_client.post(
                "/api/v1/auth/login",
                json={"email": "eng@alpha-g.io", "password": "EngStrong!Password1"},
            )
            assert eng_login.status_code == 200
            alpha_eng_jwt = eng_login.json()["access_token"]
            alpha_eng_id = uuid.UUID(eng_login.json()["user"]["id"])
            alpha_eng_hdr = {"Authorization": f"Bearer {alpha_eng_jwt}"}

            maya_beta_inv = await beta_client.post(
                "/api/v1/organizations/current/invitations",
                headers=beta_hdr,
                json={"email": "maya@alpha-g.io", "role": "viewer"},
            )
            assert maya_beta_inv.status_code == 201
            maya_accept = await alpha_client.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": maya_beta_inv.json()["dev_invitation_token"],
                    "password": "AlphaStrong!Password1",
                },
            )
            assert maya_accept.status_code == 200
            assert maya_accept.json()["linked_existing_user"] is True

            # Login Maya independently on multi_client (active org = Alpha as org_admin)
            maya_login_res = await multi_client.post(
                "/api/v1/auth/login",
                json={"email": "maya@alpha-g.io", "password": "AlphaStrong!Password1"},
            )
            assert maya_login_res.status_code == 200
            maya_alpha_jwt = maya_login_res.json()["access_token"]
            maya_alpha_hdr = {"Authorization": f"Bearer {maya_alpha_jwt}"}

            # 2. Both organizations create OVERLAPPING service slug 'checkout-api'
            svc_alpha = await alpha_client.post(
                "/api/v1/services",
                headers=alpha_hdr,
                json={"slug": "checkout-api", "name": "Checkout API", "default_severity": "P1"},
            )
            assert svc_alpha.status_code == 201
            svc_beta = await beta_client.post(
                "/api/v1/services",
                headers=beta_hdr,
                json={"slug": "checkout-api", "name": "Checkout API", "default_severity": "P2"},
            )
            assert svc_beta.status_code == 201
            assert svc_alpha.json()["id"] != svc_beta.json()["id"]

            # 3. Configure Slack cleanly inside Org Alpha ONLY -> secret stays redacted!
            alpha_secret_url = "https://hooks.slack.com/services/T100/B100/ALPHA_SECRET_TOKEN"
            put_slack = await alpha_client.put(
                "/api/v1/integrations/slack",
                headers=alpha_hdr,
                json={
                    "webhook_url": alpha_secret_url,
                    "channel_name": "#alpha-incidents",
                    "min_severity": "P2",
                    "is_enabled": True,
                },
            )
            assert put_slack.status_code == 200
            assert "ALPHA_SECRET_TOKEN" not in put_slack.text
            assert put_slack.json()["configured"] is True

            beta_int_status = await beta_client.get("/api/v1/integrations/status", headers=beta_hdr)
            assert beta_int_status.status_code == 200
            assert beta_int_status.json()["slack"]["configured"] is False

            # 4. Provision Prometheus credentials and ingest OVERLAPPING alerts into BOTH orgs
            key_alpha = (
                await alpha_client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    headers=alpha_hdr,
                    json={"name": "alpha-prom", "scopes": ["ingest:alerts"], "enable_hmac": True},
                )
            ).json()
            key_beta = (
                await beta_client.post(
                    "/api/v1/integrations/prometheus/credentials",
                    headers=beta_hdr,
                    json={"name": "beta-prom", "scopes": ["ingest:alerts"], "enable_hmac": True},
                )
            ).json()

            # Register push subscriptions for Maya using the SAME browser endpoint in BOTH orgs
            shared_device_endpoint = "https://fcm.googleapis.com/fcm/send/maya-shared-device-g"
            sub_alpha_res = await multi_client.post(
                "/api/v1/push/subscriptions",
                headers=maya_alpha_hdr,
                json={
                    "endpoint": shared_device_endpoint,
                    "keys": {"p256dh": "alpha-p256dh-k", "auth": "alpha-auth-k"},
                    "platform": "desktop_pwa",
                    "min_severity": "P2",
                    "notify_on_resolved": True,
                },
            )
            assert sub_alpha_res.status_code == 201

            # Switch Maya into Beta (role becomes viewer!) and subscribe same endpoint with P1-only
            sw_to_beta = await multi_client.post(
                "/api/v1/auth/switch-organization",
                headers=maya_alpha_hdr,
                json={"organization_id": str(beta_org_id)},
            )
            assert sw_to_beta.status_code == 200
            assert sw_to_beta.json()["organization"]["my_role"] == "viewer"
            assert sw_to_beta.json()["user"]["role"] == "viewer"
            maya_beta_jwt = sw_to_beta.json()["access_token"]
            maya_beta_hdr = {"Authorization": f"Bearer {maya_beta_jwt}"}

            sub_beta_res = await multi_client.post(
                "/api/v1/push/subscriptions",
                headers=maya_beta_hdr,
                json={
                    "endpoint": shared_device_endpoint,
                    "keys": {"p256dh": "beta-p256dh-k", "auth": "beta-auth-k"},
                    "platform": "desktop_pwa",
                    "min_severity": "P1",
                    "notify_on_resolved": False,
                },
            )
            assert sub_beta_res.status_code == 201

            # Maya as Viewer in Org Beta MUST get 403 on Slack config mutation
            assert (
                await multi_client.put(
                    "/api/v1/integrations/slack",
                    headers=maya_beta_hdr,
                    json={"channel_name": "#forbidden", "min_severity": "P1", "is_enabled": True},
                )
            ).status_code == 403

            # 5. Ingest alerts into Alpha & Beta (correlate + create recurring issue cluster)
            b_lat = _prom_payload(
                alertname="CheckoutLatencyHigh",
                service="checkout-api",
                severity="critical",
            )
            ing_a1 = await alpha_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                headers=_signed_headers(
                    key_alpha["plaintext_key"], key_alpha["hmac_secret"], b_lat
                ),
                content=b_lat,
            )
            assert ing_a1.status_code == 201
            inc_a1_id = ing_a1.json()["outcomes"][0]["incident_id"]

            b_cpu = _prom_payload(
                alertname="HighCPUUsage",
                service="checkout-api",
                severity="high",
            )
            ing_a2 = await alpha_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                headers=_signed_headers(
                    key_alpha["plaintext_key"], key_alpha["hmac_secret"], b_cpu
                ),
                content=b_cpu,
            )
            assert ing_a2.status_code == 201
            assert ing_a2.json()["attached_alerts"] == 1
            assert ing_a2.json()["outcomes"][0]["incident_id"] == inc_a1_id

            # Ingest identical service/alertname in Org Beta (warning -> P3)
            b_beta = _prom_payload(
                alertname="CheckoutLatencyHigh",
                service="checkout-api",
                severity="warning",
            )
            ing_b1 = await beta_client.post(
                f"/api/v1/webhooks/prometheus/{beta_slug}",
                headers=_signed_headers(key_beta["plaintext_key"], key_beta["hmac_secret"], b_beta),
                content=b_beta,
            )
            assert ing_b1.status_code == 201
            inc_b1_id = ing_b1.json()["outcomes"][0]["incident_id"]
            assert inc_b1_id != inc_a1_id

            # 6. Full Incident Lifecycle + RBAC + Cross-Org Denial
            # Beta Viewer (Maya) cannot ack/assign/comment/resolve/reopen/split Beta incidents
            assert (
                await multi_client.post(
                    f"/api/v1/incidents/{inc_b1_id}/acknowledge",
                    headers=maya_beta_hdr,
                    json={"note": "viewer denied"},
                )
            ).status_code == 403
            assert (
                await multi_client.post(
                    f"/api/v1/incidents/{inc_b1_id}/comments",
                    headers=maya_beta_hdr,
                    json={"comment": "viewer denied"},
                )
            ).status_code == 403

            # Beta Admin CANNOT touch Alpha's incident (404 across every endpoint!)
            for method, path, body in [
                ("GET", f"/api/v1/incidents/{inc_a1_id}", None),
                ("GET", f"/api/v1/incidents/{inc_a1_id}/timeline", None),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/acknowledge", {"note": "x"}),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/investigate", {"note": "x"}),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/resolve", {"resolution_note": "x"}),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/reopen", None),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/comments", {"comment": "x"}),
                ("POST", f"/api/v1/incidents/{inc_a1_id}/assign", {"assigned_to": None}),
                (
                    "POST",
                    f"/api/v1/incidents/{inc_a1_id}/split",
                    {"alert_ids": [str(uuid.uuid4())]},
                ),
                (
                    "POST",
                    f"/api/v1/incidents/{inc_b1_id}/merge",
                    {"source_incident_ids": [inc_a1_id]},
                ),
            ]:
                resp = await beta_client.request(method, path, headers=beta_hdr, json=body)
                assert resp.status_code == 404, f"{method} {path} returned {resp.status_code}"

            # Alpha Engineer cannot assign Org Beta's admin Bob onto Alpha's incident
            beta_user_id = uuid.UUID(beta_login["user"]["id"])
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/assign",
                    headers=alpha_eng_hdr,
                    json={"assigned_to": str(beta_user_id)},
                )
            ).status_code == 404

            # Alpha Engineer lifecycle: assign -> ack -> investigate -> comment -> split -> resolve
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/assign",
                    headers=alpha_eng_hdr,
                    json={"assigned_to": str(alpha_eng_id)},
                )
            ).status_code == 200
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/acknowledge",
                    headers=alpha_eng_hdr,
                    json={"note": "Alpha engineer acknowledging"},
                )
            ).status_code == 200
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/investigate",
                    headers=alpha_eng_hdr,
                    json={"note": "Checking checkout-api pods"},
                )
            ).status_code == 200
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/comments",
                    headers=alpha_eng_hdr,
                    json={"comment": "CPU spike correlated with latency"},
                )
            ).status_code == 200

            det_a1 = (
                await alpha_client.get(f"/api/v1/incidents/{inc_a1_id}", headers=alpha_eng_hdr)
            ).json()
            assert len(det_a1["alerts"]) == 2
            cpu_alert_id = next(
                a["id"] for a in det_a1["alerts"] if a["alert_name"] == "HighCPUUsage"
            )
            split_res = await alpha_client.post(
                f"/api/v1/incidents/{inc_a1_id}/split",
                headers=alpha_eng_hdr,
                json={"alert_ids": [cpu_alert_id], "new_title": "Checkout CPU Split"},
            )
            assert split_res.status_code == 200
            split_inc_id = split_res.json()["id"]

            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/resolve",
                    headers=alpha_eng_hdr,
                    json={"resolution_note": "Mitigated rollout"},
                )
            ).status_code == 200

            # Second CheckoutLatencyHigh incident in Alpha forms a recurring issue cluster
            b_lat_2 = _prom_payload(
                alertname="CheckoutLatencyHigh",
                service="checkout-api",
                severity="critical",
                starts_at=datetime.now(UTC) + timedelta(seconds=1),
            )
            ing_a3 = await alpha_client.post(
                f"/api/v1/webhooks/prometheus/{alpha_slug}",
                headers=_signed_headers(
                    key_alpha["plaintext_key"], key_alpha["hmac_secret"], b_lat_2
                ),
                content=b_lat_2,
            )
            assert ing_a3.status_code == 201
            assert ing_a3.json()["outcomes"][0]["incident_id"] != inc_a1_id

            # Reopen + merge verification inside Alpha
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{inc_a1_id}/reopen",
                    headers=alpha_eng_hdr,
                )
            ).status_code == 409  # active correlation key already owns new incident!
            assert (
                await alpha_client.post(
                    f"/api/v1/incidents/{split_inc_id}/resolve",
                    headers=alpha_eng_hdr,
                    json={"resolution_note": "Resolved split"},
                )
            ).status_code == 200

            # 7. Analytics & Reporting Isolation (recurring issues, severity trends, RCA summary)
            a_analytics = (
                await alpha_client.get("/api/v1/analytics/summary", headers=alpha_hdr)
            ).json()
            b_analytics = (
                await beta_client.get("/api/v1/analytics/summary", headers=beta_hdr)
            ).json()

            assert a_analytics["total_incidents"] >= 3
            assert len(a_analytics["recurring_issues"]) >= 1
            assert a_analytics["recurring_issues"][0]["incident_count"] >= 2
            assert len(a_analytics["severity_trends"]) >= 1
            assert len(a_analytics["root_cause_summaries"]) >= 1
            assert a_analytics["root_cause_summaries"][0]["methodology"] == "rule_based_heuristic"
            # Org Beta sees ONLY its single P3 warning incident, zero Alpha recurring or P1 counts
            assert b_analytics["total_incidents"] == 1
            assert b_analytics["critical_incidents"] == 0
            assert b_analytics["recurring_issues"][0]["incident_count"] == 1

            # Timeline & audit log isolation: Beta sees ZERO Alpha comments/events
            a_timeline = (
                await alpha_client.get(f"/api/v1/incidents/{inc_a1_id}/timeline", headers=alpha_hdr)
            ).json()
            assert any(e["comment"] == "CPU spike correlated with latency" for e in a_timeline)
            b_audit = (await beta_client.get("/api/v1/audit-logs", headers=beta_hdr)).json()
            assert not any(item["resource_id"] == str(inc_a1_id) for item in b_audit["items"])

            # 8. WebSocket Ticket & PostgreSQL Event Bus Cross-Org Isolation on Workspace Switch
            ws_beta_ticket = await multi_client.post(
                "/api/v1/auth/ws-ticket", headers=maya_beta_hdr
            )
            assert ws_beta_ticket.status_code == 200
            consumed_beta = await ws_manager.consume_ticket(ws_beta_ticket.json()["ticket"])
            assert consumed_beta == (maya_user_id, "viewer", beta_org_id)

            sw_back_alpha = await multi_client.post(
                "/api/v1/auth/switch-organization",
                headers=maya_beta_hdr,
                json={"organization_id": str(alpha_org_id)},
            )
            assert sw_back_alpha.status_code == 200
            maya_alpha_hdr_2 = {"Authorization": f"Bearer {sw_back_alpha.json()['access_token']}"}
            ws_alpha_ticket = await multi_client.post(
                "/api/v1/auth/ws-ticket",
                headers=maya_alpha_hdr_2,
            )
            assert ws_alpha_ticket.status_code == 200
            consumed_alpha = await ws_manager.consume_ticket(ws_alpha_ticket.json()["ticket"])
            assert consumed_alpha == (maya_user_id, "org_admin", alpha_org_id)

            # Real PG NOTIFY routes Beta incident updates to Beta sockets, never Alpha sockets
            mgr = WebSocketManager()
            ws_a = _FakeWS()
            ws_b = _FakeWS()
            cid_a = await mgr.connect(ws_a, maya_user_id, "org_admin", organization_id=alpha_org_id)  # type: ignore[arg-type]
            cid_b = await mgr.connect(ws_b, maya_user_id, "viewer", organization_id=beta_org_id)  # type: ignore[arg-type]

            async def _forward(env: dict) -> None:
                await mgr.broadcast_event(env)

            event_bus.subscribe(_forward)
            await event_bus.start()
            try:
                async with asyncio.timeout(5.0):
                    assert await event_bus.wait_connected()

                assert (
                    await beta_client.post(
                        f"/api/v1/incidents/{inc_b1_id}/acknowledge",
                        headers=beta_hdr,
                        json={"note": "Beta real-time ack"},
                    )
                ).status_code == 200

                for _ in range(30):
                    if len(ws_b.sent_texts) >= 1:
                        break
                    await asyncio.sleep(0.05)

                assert len(ws_b.sent_texts) >= 1
                assert ws_a.sent_texts == []
                assert all(
                    json.loads(raw)["payload"]["organization_id"] == str(beta_org_id)
                    for raw in ws_b.sent_texts
                )
            finally:
                if _forward in event_bus._callbacks:
                    event_bus._callbacks.remove(_forward)
                await mgr.disconnect(cid_a)
                await mgr.disconnect(cid_b)
                await event_bus.stop()

            # 9. Slack & Web Push Delivery History + Ex-Member Isolation
            a_slack_logs = (
                await alpha_client.get("/api/v1/integrations/slack/deliveries", headers=alpha_hdr)
            ).json()
            b_slack_logs = (
                await beta_client.get("/api/v1/integrations/slack/deliveries", headers=beta_hdr)
            ).json()
            assert len(a_slack_logs["items"]) >= 1
            assert any(item["status"] == "sent" for item in a_slack_logs["items"])
            assert b_slack_logs["items"] == []
            assert "ALPHA_SECRET_TOKEN" not in json.dumps(a_slack_logs)

            a_push_del = (
                await alpha_client.get("/api/v1/push/deliveries", headers=alpha_hdr)
            ).json()
            b_push_del = (await beta_client.get("/api/v1/push/deliveries", headers=beta_hdr)).json()
            assert len(a_push_del) >= 1
            # Maya's Beta push sub is P1-only so P3 Beta incident generated 0 Beta push deliveries
            assert b_push_del == []

            # Cross-org incident_id in POST /api/v1/push/test -> 404
            assert (
                await beta_client.post(
                    "/api/v1/push/test",
                    headers=beta_hdr,
                    json={"severity": "P1", "incident_id": str(inc_a1_id)},
                )
            ).status_code == 404

            # When Beta removes Maya's membership: Beta push sub deleted immediately, Alpha intact!
            beta_members = (
                await beta_client.get("/api/v1/organizations/current/members", headers=beta_hdr)
            ).json()
            maya_beta_mem_id = next(
                m["id"] for m in beta_members if m["email"] == "maya@alpha-g.io"
            )
            assert (
                await beta_client.delete(
                    f"/api/v1/organizations/current/members/{maya_beta_mem_id}",
                    headers=beta_hdr,
                )
            ).status_code == 204

            # dispatch_push_for_incident skips removed Maya in Beta while Alpha succeeds
            delivered_pushes.clear()
            async with pg_session_factory() as check_db:
                sent_beta_after_rm = await dispatch_push_for_incident(
                    check_db,
                    organization_id=beta_org_id,
                    incident_id=uuid.UUID(inc_b1_id),
                    title="Beta Critical Check",
                    body="After member removal",
                    severity="P1",
                    event_type="escalated",
                    dedup_enabled=False,
                )
                assert sent_beta_after_rm == 0

                beta_subs_left = (
                    (
                        await check_db.execute(
                            select(PushSubscription).where(
                                PushSubscription.organization_id == beta_org_id,
                                PushSubscription.user_id == maya_user_id,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert beta_subs_left == []

                sent_alpha_still_works = await dispatch_push_for_incident(
                    check_db,
                    organization_id=alpha_org_id,
                    incident_id=uuid.UUID(inc_a1_id),
                    title="Alpha Critical Still Routed",
                    body="Maya remains active org_admin in Alpha",
                    severity="P1",
                    event_type="escalated",
                    dedup_enabled=False,
                )
                assert sent_alpha_still_works == 1

            # Verify switching into suspended/removed org fails cleanly with 403
            assert (
                await multi_client.post(
                    "/api/v1/auth/switch-organization",
                    headers=maya_alpha_hdr_2,
                    json={"organization_id": str(beta_org_id)},
                )
            ).status_code == 403
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
