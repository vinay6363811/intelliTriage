"""Phase 9 automated security hardening tests (auth, RBAC, HMAC, ReDoS, WS, infra & PG)."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import jwt
import pytest
from httpx import ASGITransport
from pydantic import ValidationError
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.v1.services import ServiceDependencyCreate
from app.core.config import Settings, get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import (
    compute_hmac_signature,
    create_access_token,
    generate_api_key,
    hash_password,
    verify_hmac_signature,
)
from app.core.ws_manager import _MAX_CONNECTIONS_PER_USER, WebSocketManager, ws_manager
from app.db.session import get_db
from app.main import app
from app.models.notification import ApiKey
from app.models.organization import LEGACY_ORG_ID, OrganizationMembership
from app.models.user import User
from app.schemas.auth import ApiKeyCreate
from app.schemas.rules import CorrelationRuleCreate, CorrelationRuleUpdate
from app.services.incident_service import escape_like_pattern


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


def _make_user(role: str = "responder", *, active: bool = True) -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{role}-{uuid.uuid4().hex[:6]}@intellitriage.local",
        password_hash=hash_password("StrongPhase9!Pass"),
        full_name=f"P9 {role.title()}",
        role=role,
        is_active=active,
        timezone="UTC",
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_trusted_host_request_id_sanitization_and_prod_allowed_hosts() -> None:
    """Block untrusted Host headers, sanitize X-Request-ID, and enforce ALLOWED_HOSTS in prod."""
    with pytest.raises(ValidationError, match="ALLOWED_HOSTS"):
        Settings(
            APP_ENV="production",
            CORS_ORIGINS=["https://triage.company.com"],
            ALLOWED_HOSTS=["*"],
            JWT_SECRET_KEY="x" * 64,
            ENCRYPTION_KEY="custom-prod-fernet-override-123456",
            BOOTSTRAP_ADMIN_PASSWORD="UniqueProdPassword123!",
        )

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        evil = await client.get("/health/live", headers={"Host": "evil.attacker.com"})
        assert evil.status_code == 400

        dirty = await client.get(
            "/health/live",
            headers={"X-Request-ID": "bad/req id with spaces;drop"},
        )
        assert dirty.status_code == 200
        assert dirty.headers["X-Request-ID"] != "bad/req id with spaces;drop"
        uuid.UUID(dirty.headers["X-Request-ID"])

        clean = await client.get("/health/live", headers={"X-Request-ID": "req-valid_01.ok"})
        assert clean.status_code == 200
        assert clean.headers["X-Request-ID"] == "req-valid_01.ok"


@pytest.mark.asyncio
async def test_jwt_tamper_wrong_type_refresh_referer_csrf_and_ws_ticket_rate_limit(
    monkeypatch,
) -> None:
    """Reject wrong-type JWTs, cross-origin Referer refresh requests, and WS ticket floods."""
    await rate_limiter.reset()
    settings = get_settings()
    wrong_type_jwt = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "role": "admin",
            "email": "admin@intellitriage.local",
            "type": "refresh",
            "iat": int(datetime.now(UTC).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
        },
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )

    user = _make_user("viewer")
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(user))

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            bad_tok = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {wrong_type_jwt}"},
            )
            assert bad_tok.status_code == 401

            bad_ref = await client.post(
                "/api/v1/auth/refresh",
                headers={"Referer": "https://evil-csrf.example/form.html"},
            )
            assert bad_ref.status_code == 403

            valid_jwt = create_access_token(str(user.id), user.role, user.email)
            for _ in range(30):
                t_res = await client.post(
                    "/api/v1/auth/ws-ticket",
                    headers={"Authorization": f"Bearer {valid_jwt}"},
                )
                assert t_res.status_code == 200
            capped = await client.post(
                "/api/v1/auth/ws-ticket",
                headers={"Authorization": f"Bearer {valid_jwt}"},
            )
            assert capped.status_code == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()


@pytest.mark.asyncio
async def test_webhook_hmac_replay_requires_timestamp_and_early_content_length_cap() -> None:
    """Require timestamp header on HMAC signatures and reject oversized Content-Length early."""
    body = b'{"alert_name":"HighCPU"}'
    sig_no_ts = compute_hmac_signature(body, "super-hmac-secret", None)
    assert verify_hmac_signature(body, sig_no_ts, "super-hmac-secret", None) is False

    # Oversized Content-Length rejected cleanly with 413 without auth/DB needed
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        res = await client.post(
            "/api/v1/alerts/webhook",
            headers={"Content-Length": "999999999", "Content-Type": "application/json"},
            content=b"{}",
        )
        assert res.status_code == 413


@pytest.mark.asyncio
async def test_metrics_production_rejects_expired_or_unscoped_keys_and_inactive_users(
    monkeypatch,
) -> None:
    """Production /metrics rejects expired keys, unscoped keys, and inactive user JWTs."""
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "PROTECT_METRICS_IN_PRODUCTION", True)

    expired_key = ApiKey(
        id=uuid.uuid4(),
        name="expired-prom",
        key_prefix="itk_live_exp1",
        key_hash="h",
        scopes=["metrics:read"],
        is_active=True,
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    unscoped_key = ApiKey(
        id=uuid.uuid4(),
        name="unscoped-key",
        key_prefix="itk_live_bad1",
        key_hash="h",
        scopes=["other:only"],
        is_active=True,
        expires_at=None,
    )
    valid_key = ApiKey(
        id=uuid.uuid4(),
        name="valid-metrics",
        key_prefix="itk_live_ok1",
        key_hash="h",
        scopes=["metrics:read"],
        is_active=True,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    inactive_user = _make_user("viewer", active=False)

    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(expired_key),
            _ScalarResult(unscoped_key),
            _ScalarResult(inactive_user),
            _ScalarResult(valid_key),
        ]
    )

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r1 = await client.get("/metrics", headers={"Authorization": "Bearer key-exp"})
            assert r1.status_code == 401

            r2 = await client.get("/metrics", headers={"Authorization": "Bearer key-unscoped"})
            assert r2.status_code == 401

            inactive_jwt = create_access_token(
                str(inactive_user.id), inactive_user.role, inactive_user.email
            )
            r3 = await client.get("/metrics", headers={"Authorization": f"Bearer {inactive_jwt}"})
            assert r3.status_code == 401

            r4 = await client.get("/metrics", headers={"Authorization": "Bearer key-valid"})
            assert r4.status_code == 200
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_redos_scopes_dependency_types_like_escape_and_seed_demo_prod_guard(
    monkeypatch,
) -> None:
    """Block ReDoS in correlation rules, invalid scopes, and demo seeding in production."""
    with pytest.raises(ValidationError, match="Unsafe nested quantifier"):
        CorrelationRuleCreate(
            name="Bad Rule",
            match_labels={"service": "regex:(a+)+$"},
            group_by_keys=["service"],
        )

    with pytest.raises(ValidationError, match="more than 25"):
        CorrelationRuleUpdate(match_labels={f"k{i}": "v" for i in range(26)})

    with pytest.raises(ValidationError):
        ApiKeyCreate(name="Bad Scope Key", scopes=["admin:superuser"])

    with pytest.raises(ValidationError):
        ServiceDependencyCreate(
            service_id=str(uuid.uuid4()),
            depends_on_service_id=str(uuid.uuid4()),
            dependency_type="arbitrary_type",  # type: ignore[arg-type]
        )

    assert escape_like_pattern(r"100%_test\slice") == r"100\%\_test\\slice"

    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "production")
    from app.cli import seed_demo_data

    with pytest.raises(RuntimeError, match="APP_ENV=production"):
        await seed_demo_data()


@pytest.mark.asyncio
async def test_ws_disconnect_user_connection_cap_and_oversized_frame_rejection() -> None:
    """Enforce per-user WS connection limits, user revocation disconnects, and frame caps."""
    mgr = WebSocketManager()
    u1 = uuid.uuid4()
    u2 = uuid.uuid4()

    closed_sockets: list[tuple[uuid.UUID, int]] = []

    def _fake_ws(uid: uuid.UUID):
        ws = MagicMock()
        ws.accept = AsyncMock()
        ws.close = AsyncMock(
            side_effect=lambda code=1008, reason="": closed_sockets.append((uid, code))
        )
        return ws

    for _ in range(_MAX_CONNECTIONS_PER_USER):
        assert await mgr.can_connect_user(u1) is True
        await mgr.connect(_fake_ws(u1), u1, "responder")
    assert await mgr.can_connect_user(u1) is False

    await mgr.connect(_fake_ws(u2), u2, "viewer")
    disconnected = await mgr.disconnect_user(u1, reason="Password changed")
    assert disconnected == _MAX_CONNECTIONS_PER_USER
    assert all(uid == u1 and code == 1008 for uid, code in closed_sockets)
    assert await mgr.active_count() == 1

    # Verify live WS endpoint closes with 1009 on oversized >4096-byte frame
    ticket, _ = await ws_manager.issue_ticket(uuid.uuid4(), "responder")
    client = TestClient(app)
    with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket}") as socket:
        hello = socket.receive_json()
        assert hello["type"] == "system.connected"
        socket.send_text("x" * 5000)
        with pytest.raises(WebSocketDisconnect):
            socket.receive_text()


def test_nginx_production_security_headers_and_metrics_block_config() -> None:
    """Verify nginx configs include CSP, repeat headers on SW/manifest, and block /metrics."""
    repo_root = Path(__file__).resolve().parents[2]
    prod_conf = (repo_root / "infra" / "nginx" / "nginx.prod.conf").read_text(encoding="utf-8")
    dev_conf = (repo_root / "infra" / "nginx" / "nginx.conf").read_text(encoding="utf-8")

    for conf in (prod_conf, dev_conf):
        assert conf.count("Content-Security-Policy") >= 2
        assert conf.count("X-Content-Type-Options") >= 2
        assert conf.count("X-Frame-Options") >= 2

    assert "location = /metrics" in prod_conf
    assert "return 403;" in prod_conf


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_pg_phase9_rbac_password_rotation_and_like_escape_e2e(pg_db) -> None:
    """PostgreSQL E2E for real login/RBAC, password change cookie revocation, and escaped search."""
    await rate_limiter.reset()
    admin = _make_user("admin")
    responder = _make_user("responder")
    viewer = _make_user("viewer")
    pg_db.add_all([admin, responder, viewer])
    await pg_db.flush()
    pg_db.add_all(
        [
            OrganizationMembership(
                organization_id=LEGACY_ORG_ID,
                user_id=admin.id,
                role="org_admin",
                is_active=True,
            ),
            OrganizationMembership(
                organization_id=LEGACY_ORG_ID,
                user_id=responder.id,
                role="engineer",
                is_active=True,
            ),
            OrganizationMembership(
                organization_id=LEGACY_ORG_ID,
                user_id=viewer.id,
                role="viewer",
                is_active=True,
            ),
        ]
    )

    plaintext_key, prefix, key_hash = generate_api_key()
    pg_db.add(
        ApiKey(
            name="p9-prom",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["ingest:alerts"],
            created_by=admin.id,
            is_active=True,
        )
    )
    await pg_db.commit()

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Real login issues JWT + HttpOnly refresh cookie
            login_res = await client.post(
                "/api/v1/auth/login",
                json={"email": responder.email, "password": "StrongPhase9!Pass"},
            )
            assert login_res.status_code == 200
            resp_jwt = login_res.json()["access_token"]
            refresh_cookie = login_res.cookies.get("intellitriage_refresh")
            assert refresh_cookie

            # 2. Seed one real incident via webhook
            wh_res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {plaintext_key}"},
                json={
                    "version": "4",
                    "status": "firing",
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "ApiErrorRate",
                                "severity": "critical",
                                "service": "checkout-api",
                            },
                            "annotations": {"summary": "Checkout error surge"},
                            "startsAt": datetime.now(UTC).isoformat(),
                        }
                    ],
                },
            )
            assert wh_res.status_code == 201
            inc_id = wh_res.json()["outcomes"][0]["incident_id"]

            # 3. Responder blocked from admin actions (403)
            assert (
                await client.post(
                    "/api/v1/api-keys",
                    headers={"Authorization": f"Bearer {resp_jwt}"},
                    json={"name": "k", "enable_hmac": False},
                )
            ).status_code == 403

            # 4. Viewer blocked from responder actions (403)
            v_login = await client.post(
                "/api/v1/auth/login",
                json={"email": viewer.email, "password": "StrongPhase9!Pass"},
            )
            viewer_jwt = v_login.json()["access_token"]
            assert (
                await client.post(
                    f"/api/v1/incidents/{inc_id}/acknowledge",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                )
            ).status_code == 403

            # 5. Escaped SQL LIKE `%` returns 0 unrelated matches rather than full table
            search_res = await client.get(
                "/api/v1/incidents?q=%25",
                headers={"Authorization": f"Bearer {viewer_jwt}"},
            )
            assert search_res.status_code == 200
            assert search_res.json()["total"] == 0

            # 6. Changing own password clears refresh cookie & revokes DB refresh token
            pwd_res = await client.post(
                "/api/v1/auth/change-password",
                headers={"Authorization": f"Bearer {resp_jwt}"},
                json={
                    "current_password": "StrongPhase9!Pass",
                    "new_password": "RotatedPhase9!Pass2",
                },
            )
            assert pwd_res.status_code == 204
            set_cookie = pwd_res.headers.get("set-cookie", "")
            assert "intellitriage_refresh=" in set_cookie

            client.cookies.set("intellitriage_refresh", refresh_cookie)
            replay_refresh = await client.post("/api/v1/auth/refresh")
            assert replay_refresh.status_code == 401
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
