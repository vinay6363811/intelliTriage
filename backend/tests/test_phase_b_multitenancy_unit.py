"""Phase B unit tests for TenantContext derivation, anti-spoofing, RBAC & WS/Slack isolation."""

import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.security import (
    create_access_token,
    hash_token,
    normalize_org_role,
    to_legacy_user_role,
)
from app.core.ws_manager import WebSocketManager
from app.db.session import get_db
from app.main import app
from app.models.organization import LEGACY_ORG_ID, Organization, OrganizationMembership
from app.models.user import User
from app.services.slack_service import resolve_slack_runtime_config


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value

    def scalars(self):
        return self

    def all(self):
        return self._value if isinstance(self._value, list) else []


class _FakeWS:
    def __init__(self) -> None:
        self.sent_texts: list[str] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, data: dict) -> None:
        self.sent_texts.append(json.dumps(data))

    async def send_text(self, text: str) -> None:
        self.sent_texts.append(text)


def test_role_normalization_and_backward_compat_mapping() -> None:
    """Verify org roles and legacy roles map cleanly while rejecting unknown roles cleanly."""
    assert normalize_org_role("admin", strict=True) == "org_admin"
    assert normalize_org_role("org_admin", strict=True) == "org_admin"
    assert normalize_org_role("responder", strict=True) == "engineer"
    assert normalize_org_role("engineer", strict=True) == "engineer"
    assert normalize_org_role("viewer", strict=True) == "viewer"
    assert to_legacy_user_role("org_admin") == "admin"
    assert to_legacy_user_role("engineer") == "responder"
    assert to_legacy_user_role("viewer") == "viewer"

    with pytest.raises(ValueError):
        normalize_org_role("superadmin", strict=True)
    assert normalize_org_role("guest", strict=False) == "guest"


@pytest.mark.asyncio
async def test_jwt_org_claim_mismatch_inactive_membership_and_suspended_org_denied() -> None:
    """Reject tokens claiming an unauthorized org_id or belonging to inactive/suspended orgs."""
    org_a_id = uuid.uuid4()
    org_b_id = uuid.uuid4()
    user_id = uuid.uuid4()

    org_a_active = Organization(
        id=org_a_id, name="Org A", slug="org-a", status="active", is_default=False
    )
    org_a_suspended = Organization(
        id=org_a_id, name="Org A", slug="org-a", status="suspended", is_default=False
    )

    def _build_user(org: Organization, *, active_mem: bool = True) -> User:
        u = User(
            id=user_id,
            email="sec@org-a.example",
            full_name="Org A Eng",
            password_hash="x",
            role="responder",
            default_organization_id=org_a_id,
            is_active=True,
        )
        m = OrganizationMembership(
            organization_id=org_a_id,
            user_id=user_id,
            role="engineer",
            is_active=active_mem,
        )
        m.organization = org
        u.memberships = [m]
        return u

    user_ref = {"obj": _build_user(org_a_active, active_mem=True)}
    db = MagicMock()
    db.execute = AsyncMock(side_effect=lambda *_args, **_kwargs: _ScalarResult(user_ref["obj"]))

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Tampered JWT claiming Org B must fail 403 even if DB execute is mocked
            tampered_token = create_access_token(
                subject=str(user_id),
                role="responder",
                email="sec@org-a.example",
                org_id=str(org_b_id),
                org_role="org_admin",
            )
            res_cross = await client.get(
                "/api/v1/services",
                headers={"Authorization": f"Bearer {tampered_token}"},
            )
            assert res_cross.status_code == 403

            # 2. Suspended organization -> 403 even with valid Org A token
            valid_a_token = create_access_token(
                subject=str(user_id),
                role="responder",
                email="sec@org-a.example",
                org_id=str(org_a_id),
                org_role="engineer",
            )
            user_ref["obj"] = _build_user(org_a_suspended, active_mem=True)
            res_susp = await client.get(
                "/api/v1/services",
                headers={"Authorization": f"Bearer {valid_a_token}"},
            )
            assert res_susp.status_code == 403

            # 3. Inactive membership -> 403
            user_ref["obj"] = _build_user(org_a_active, active_mem=False)
            res_inact = await client.get(
                "/api/v1/services",
                headers={"Authorization": f"Bearer {valid_a_token}"},
            )
            assert res_inact.status_code == 403
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_client_supplied_org_headers_query_and_payload_are_ignored(monkeypatch) -> None:
    """Spoofed X-Organization-ID headers, query params & payload fields never switch tenants."""
    from app.api.v1 import webhooks as webhooks_mod

    org_a_id = uuid.uuid4()
    org_b_id = uuid.uuid4()
    user_id = uuid.uuid4()

    org_a = Organization(
        id=org_a_id, name="Org A", slug="org-a", status="active", is_default=False
    )
    user_a = User(
        id=user_id,
        email="eng@org-a.example",
        full_name="Eng A",
        password_hash="x",
        role="responder",
        default_organization_id=org_a_id,
        is_active=True,
    )
    mem_a = OrganizationMembership(
        organization_id=org_a_id, user_id=user_id, role="engineer", is_active=True
    )
    mem_a.organization = org_a
    user_a.memberships = [mem_a]

    token_a = create_access_token(
        subject=str(user_id),
        role="responder",
        email="eng@org-a.example",
        org_id=str(org_a_id),
        org_role="engineer",
    )

    captured_list_org_ids: list[uuid.UUID] = []
    captured_ingest_org_ids: list[uuid.UUID] = []

    async def _fake_list_incidents(_db, *, organization_id, **_kwargs):
        captured_list_org_ids.append(organization_id)
        return [], 0

    raw_key = "itk_org_a_" + uuid.uuid4().hex
    key_a = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        organization=SimpleNamespace(id=org_a_id, status="active"),
        key_prefix="itk_org_a",
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )

    async def _fake_ingest(_db, batch, *, organization_id, idempotency_key=None):
        from app.schemas.webhook import IngestSummaryResponse

        captured_ingest_org_ids.append(organization_id)
        return (
            IngestSummaryResponse(
                received=len(batch.alerts),
                source=batch.source,
                idempotent_replay=False,
                created_incidents=0,
                attached_alerts=0,
                deduplicated_alerts=0,
                resolved_alerts=0,
                suppressed_alerts=0,
                noop_alerts=len(batch.alerts),
                outcomes=[],
            ),
            [],
            200,
        )

    async def _db_dispatch(stmt, *_args, **_kwargs):
        stmt_text = str(stmt)
        if "FROM api_keys" in stmt_text:
            return _ScalarResult(key_a)
        return _ScalarResult(user_a)

    db = MagicMock()
    db.execute = AsyncMock(side_effect=_db_dispatch)

    async def _fake_db():
        yield db

    monkeypatch.setattr("app.api.v1.incidents.list_incidents", _fake_list_incidents)
    monkeypatch.setattr(webhooks_mod, "ingest_normalized_batch", _fake_ingest)
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.get(
                f"/api/v1/incidents?organization_id={org_b_id}",
                headers={
                    "Authorization": f"Bearer {token_a}",
                    "X-Organization-ID": str(org_b_id),
                    "X-Tenant-ID": str(org_b_id),
                },
            )
            assert res.status_code == 200
            assert captured_list_org_ids == [org_a_id]

            wh_res = await client.post(
                f"/api/v1/alerts/webhook?organization_id={org_b_id}",
                headers={
                    "Authorization": f"Bearer {raw_key}",
                    "X-Organization-ID": str(org_b_id),
                },
                json={
                    "alert_name": "SpoofedOrgTest",
                    "severity": "critical",
                    "organization_id": str(org_b_id),
                },
            )
            assert wh_res.status_code == 200
            assert captured_ingest_org_ids == [org_a_id]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_suspended_org_api_key_rejected_403_and_rbac_tiers() -> None:
    """Suspended-org webhook key returns 403 and require_tenant_roles enforces engineer/admin."""
    org_id = uuid.uuid4()
    raw_key = "itk_susp_" + uuid.uuid4().hex
    susp_key = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_id,
        organization=SimpleNamespace(id=org_id, status="suspended"),
        key_prefix="itk_susp",
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(susp_key))

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={"alert_name": "Test", "severity": "critical"},
            )
            assert res.status_code == 403

            # RBAC: viewer denied engineer/admin mutation, engineer denied org_admin route
            viewer = User(
                email="v@x.local",
                full_name="Viewer",
                password_hash="x",
                role="viewer",
                is_active=True,
            )
            app.dependency_overrides[get_current_user] = lambda: viewer
            ack_v = await client.post(f"/api/v1/incidents/{uuid.uuid4()}/acknowledge")
            assert ack_v.status_code == 403

            engineer = User(
                email="e@x.local",
                full_name="Engineer",
                password_hash="x",
                role="responder",
                is_active=True,
            )
            app.dependency_overrides[get_current_user] = lambda: engineer
            svc_e = await client.post(
                "/api/v1/services",
                json={"slug": "test-svc", "name": "Test Svc", "default_severity": "P2"},
            )
            assert svc_e.status_code == 403
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ws_manager_fail_closed_tenant_isolation_and_slack_env_restriction(
    monkeypatch,
) -> None:
    """WS broadcast never crosses orgs or leaks unscoped events; env Slack stays legacy."""
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    mgr = WebSocketManager()

    ws_a = _FakeWS()
    ws_b = _FakeWS()
    t_a, _ = await mgr.issue_ticket(uuid.uuid4(), "engineer", organization_id=org_a)
    t_b, _ = await mgr.issue_ticket(uuid.uuid4(), "org_admin", organization_id=org_b)
    consumed_a = await mgr.consume_ticket(t_a)
    consumed_b = await mgr.consume_ticket(t_b)
    assert consumed_a is not None and consumed_a[2] == org_a
    assert consumed_b is not None and consumed_b[2] == org_b

    cid_a = await mgr.connect(ws_a, consumed_a[0], consumed_a[1], organization_id=org_a)  # type: ignore[arg-type]
    cid_b = await mgr.connect(ws_b, consumed_b[0], consumed_b[1], organization_id=org_b)  # type: ignore[arg-type]

    try:
        # Missing organization_id -> fail-closed (dropped for both)
        await mgr.broadcast_event(
            {
                "event_id": "missing-org",
                "type": "incident.created",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {"severity": "P1"},
            }
        )
        assert ws_a.sent_texts == []
        assert ws_b.sent_texts == []

        # Org A event goes ONLY to Org A client
        await mgr.broadcast_event(
            {
                "event_id": "evt-a",
                "type": "incident.created",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {"organization_id": str(org_a), "severity": "P1"},
            }
        )
        assert len(ws_a.sent_texts) == 1
        assert json.loads(ws_a.sent_texts[0])["event_id"] == "evt-a"
        assert ws_b.sent_texts == []
    finally:
        await mgr.disconnect(cid_a)
        await mgr.disconnect(cid_b)

    # Env Slack fallback only applies to LEGACY_ORG_ID, never to Org B
    settings = get_settings()
    monkeypatch.setattr(
        settings, "SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T1/B1/LEGACYONLY"
    )
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))

    legacy_cfg = await resolve_slack_runtime_config(db, organization_id=LEGACY_ORG_ID)
    org_b_cfg = await resolve_slack_runtime_config(db, organization_id=org_b)
    assert legacy_cfg["configured"] is True
    assert legacy_cfg["source"] == "environment"
    assert org_b_cfg["configured"] is False
    assert org_b_cfg["source"] == "none"


def test_audit_log_out_coerces_postgres_inet_addresses() -> None:
    """Ensure asyncpg IPv4Address/IPv6Address values serialize cleanly into AuditLogOut."""
    import ipaddress

    from app.schemas.push import AuditLogOut

    v4_out = AuditLogOut.model_validate(
        {
            "id": uuid.uuid4(),
            "actor_user_id": uuid.uuid4(),
            "actor_ip": ipaddress.IPv4Address("127.0.0.1"),
            "action": "auth.login_succeeded",
            "resource_type": "user",
            "resource_id": "u-1",
            "changes": {},
            "created_at": datetime.now(UTC),
        }
    )
    assert v4_out.actor_ip == "127.0.0.1"

    v6_out = AuditLogOut.model_validate(
        {
            "id": uuid.uuid4(),
            "actor_user_id": None,
            "actor_ip": ipaddress.IPv6Address("::1"),
            "action": "auth.login_succeeded",
            "resource_type": "user",
            "resource_id": None,
            "changes": {},
            "created_at": datetime.now(UTC),
        }
    )
    assert v6_out.actor_ip == "::1"
