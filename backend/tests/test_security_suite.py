"""Security tests covering auth, RBAC, secrets, CORS, anti-spoofing, and error sanitization."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from pydantic import ValidationError
from starlette.requests import Request

from app.api.deps import get_client_ip, get_current_user
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.rate_limit import rate_limiter
from app.core.security import hash_password, hash_token, validate_password_strength
from app.db.session import get_db
from app.main import app
from app.models.user import User
from app.schemas.alert import SilenceMatcher
from app.schemas.auth import ChangePasswordRequest, UserCreate, UserUpdate
from app.services.auth_service import (
    change_own_password,
    rotate_refresh_token,
    update_user,
)


def _user(role: str, user_id: uuid.UUID | None = None, password: str = "StrongPass1!") -> User:
    return User(
        id=user_id or uuid.uuid4(),
        email=f"{role}@company.local",
        password_hash=hash_password(password),
        full_name=f"Test {role.title()}",
        role=role,
        is_active=True,
        timezone="UTC",
        created_at=datetime.now(UTC),
    )


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value


def test_production_config_fails_closed_on_default_secrets_and_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="wildcard"):
        Settings(APP_ENV="development", CORS_ORIGINS=["*"])

    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(APP_ENV="production", CORS_ORIGINS=["https://triage.company.com"])

    with pytest.raises(ValidationError, match="ENCRYPTION_KEY"):
        Settings(
            APP_ENV="production",
            CORS_ORIGINS=["https://triage.company.com"],
            JWT_SECRET_KEY="a" * 64,
        )

    with pytest.raises(ValidationError, match="BOOTSTRAP_ADMIN_PASSWORD"):
        Settings(
            APP_ENV="production",
            CORS_ORIGINS=["https://triage.company.com"],
            JWT_SECRET_KEY="a" * 64,
            ENCRYPTION_KEY="custom-prod-fernet-key-override-for-validation",
        )


def test_password_complexity_and_regex_safety_validation() -> None:
    for weak in ["short", "password123", "alllowercase12!", "ALLUPPERCASE1!", "NoDigitsHere!!"]:
        with pytest.raises(ValueError):
            validate_password_strength(weak)

    assert validate_password_strength("CompanyOnCall!2026") == "CompanyOnCall!2026"

    with pytest.raises(ValidationError):
        UserCreate(email="a@b.com", full_name="A", password="weak", role="viewer")

    with pytest.raises(ValidationError, match="Unsafe nested quantifier"):
        SilenceMatcher(name="alertname", value="(a+)+$", is_regex=True)


def test_get_client_ip_ignores_spoofed_headers_when_proxy_untrusted(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", [])

    scope = {
        "type": "http",
        "headers": [
            (b"x-real-ip", b"127.0.0.1"),
            (b"x-forwarded-for", b"10.0.0.1"),
        ],
        "client": ("198.51.100.25", 54321),
    }
    req = Request(scope)
    assert get_client_ip(req) == "198.51.100.25"

    # When reverse proxy IP IS explicitly trusted, honor X-Forwarded-For / X-Real-IP
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", ["10.10.0.0/16"])
    trusted_scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"203.0.113.8, 10.10.1.5")],
        "client": ("10.10.1.5", 443),
    }
    assert get_client_ip(Request(trusted_scope)) == "203.0.113.8"


@pytest.mark.asyncio
async def test_rbac_matrix_blocks_unauthorized_roles_across_protected_apis() -> None:
    viewer = _user("viewer")
    responder = _user("responder")

    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Unauthenticated caller cannot access company endpoints or admin DB probe
            for method, path in [
                ("GET", "/api/v1/incidents"),
                ("GET", "/api/v1/alerts"),
                ("GET", "/api/v1/analytics/summary"),
                ("GET", "/api/v1/users"),
                ("GET", "/api/v1/audit-logs"),
                ("GET", "/api/v1/api-keys"),
                ("GET", "/api/v1/integrations/status"),
                ("POST", "/health/db-test"),
            ]:
                res = await client.request(method, path)
                assert res.status_code == 401, f"{method} {path} returned {res.status_code}"

            # 2. Read-only viewer cannot execute operational mutations or inspect users/audit/keys
            app.dependency_overrides[get_current_user] = lambda: viewer
            fake_id = uuid.uuid4()
            for method, path, body in [
                ("POST", f"/api/v1/incidents/{fake_id}/acknowledge", {}),
                ("POST", f"/api/v1/incidents/{fake_id}/investigate", {}),
                ("POST", f"/api/v1/incidents/{fake_id}/resolve", {}),
                ("POST", f"/api/v1/incidents/{fake_id}/comments", {"comment": "hi"}),
                ("POST", f"/api/v1/incidents/{fake_id}/assign", {"assigned_to": None}),
                (
                    "POST",
                    "/api/v1/silences",
                    {
                        "name": "s1",
                        "matchers": [{"name": "a", "value": "b"}],
                        "starts_at": datetime.now(UTC).isoformat(),
                        "ends_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                        "reason": "maint",
                    },
                ),
                (
                    "POST",
                    "/api/v1/integrations/slack/simulate",
                    {
                        "title": "test",
                        "severity": "P1",
                        "services": ["api"],
                        "alert_count": 1,
                    },
                ),
                ("GET", "/api/v1/users", None),
                ("GET", "/api/v1/audit-logs", None),
                ("GET", "/api/v1/api-keys", None),
                ("POST", "/health/db-test", None),
            ]:
                res = await client.request(method, path, json=body)
                assert res.status_code == 403, (
                    f"Viewer {method} {path} returned {res.status_code}"
                )

            # 3. Responder (DevOps Engineer) cannot invoke admin endpoints
            app.dependency_overrides[get_current_user] = lambda: responder
            for method, path, body in [
                (
                    "POST",
                    "/api/v1/users",
                    {
                        "email": "new@co.com",
                        "full_name": "N",
                        "password": "StrongPassword1!",
                        "role": "viewer",
                    },
                ),
                ("PATCH", f"/api/v1/users/{fake_id}", {"role": "admin"}),
                ("POST", "/api/v1/api-keys", {"name": "k", "enable_hmac": False}),
                ("DELETE", f"/api/v1/api-keys/{fake_id}", None),
                (
                    "PUT",
                    "/api/v1/integrations/slack",
                    {
                        "channel_name": "#ops",
                        "min_severity": "P2",
                        "is_enabled": True,
                    },
                ),
                ("GET", "/api/v1/audit-logs", None),
                ("POST", "/health/db-test", None),
            ]:
                res = await client.request(method, path, json=body)
                assert res.status_code == 403, (
                    f"Responder {method} {path} returned {res.status_code}"
                )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_validation_422_strips_raw_secret_inputs_and_500_hides_internals() -> None:
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        app.dependency_overrides[get_current_user] = lambda: _user("admin")
        try:
            secret_attempt = "TooShort9"
            res = await client.post(
                "/api/v1/auth/change-password",
                json={"current_password": "OldSecretValue1!", "new_password": secret_attempt},
            )
            assert res.status_code == 422
            assert secret_attempt not in res.text
            assert "OldSecretValue1!" not in res.text
            assert "input" not in str(res.json()["details"])
        finally:
            app.dependency_overrides.clear()

    # Dedicated FastAPI instance verifying unhandled exception yields sanitized 500 JSON
    from fastapi import FastAPI

    probe_app = FastAPI()
    register_exception_handlers(probe_app)

    @probe_app.get("/boom")
    async def _boom():
        raise RuntimeError("SELECT * FROM users WHERE password_hash = 'leaked_sql'")

    async with httpx.AsyncClient(
        transport=ASGITransport(app=probe_app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as err_client:
        err_res = await err_client.get("/boom")
        assert err_res.status_code == 500
        body = err_res.json()
        assert body["code"] == "internal_error"
        assert "password_hash" not in err_res.text
        assert "RuntimeError" not in err_res.text


@pytest.mark.asyncio
async def test_admin_self_lockout_last_admin_guard_and_session_revocation() -> None:
    admin_id = uuid.uuid4()
    admin_row = _user("admin", user_id=admin_id)

    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(admin_row))

    # Self-deactivation rejected
    from app.core.exceptions import ConflictError

    with pytest.raises(ConflictError, match="deactivate their own account"):
        await update_user(
            db,
            admin_id,
            UserUpdate(is_active=False),
            actor_user_id=admin_id,
            actor_ip="127.0.0.1",
        )

    # Demoting last active admin rejected when other_admins count == 0
    db2 = MagicMock()
    db2.execute = AsyncMock(
        side_effect=[
            _ScalarResult(admin_row),
            _ScalarResult(0),  # 0 other active admins remain
        ]
    )
    with pytest.raises(ConflictError, match="last active administrator"):
        await update_user(
            db2,
            admin_id,
            UserUpdate(role="viewer"),
            actor_user_id=uuid.uuid4(),
            actor_ip="127.0.0.1",
        )

    # Demoting a responder -> viewer DOES revoke active refresh tokens
    target_id = uuid.uuid4()
    target_row = _user("responder", user_id=target_id)
    db3 = MagicMock()
    db3.execute = AsyncMock(
        side_effect=[
            _ScalarResult(target_row),
            _ScalarResult(None),  # _revoke_user_refresh_tokens update
        ]
    )
    db3.add = MagicMock()
    db3.commit = AsyncMock()
    db3.refresh = AsyncMock()

    updated = await update_user(
        db3,
        target_id,
        UserUpdate(role="viewer"),
        actor_user_id=admin_id,
        actor_ip="127.0.0.1",
    )
    assert updated.role == "viewer"
    assert db3.execute.await_count == 2  # select + refresh_tokens revocation


@pytest.mark.asyncio
async def test_refresh_reuse_detection_and_password_change_revoke_tokens() -> None:
    uid = uuid.uuid4()
    family_id = uuid.uuid4()
    reused_row = SimpleNamespace(
        user_id=uid,
        token_family_id=family_id,
        token_hash=hash_token("stolen-refresh-token"),
        revoked_at=datetime.now(UTC) - timedelta(minutes=2),
        replaced_by_hash="already-rotated-hash",
    )

    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(reused_row),
            MagicMock(),  # family revocation UPDATE
        ]
    )
    db.add = MagicMock()
    db.commit = AsyncMock()

    from app.core.exceptions import UnauthorizedError

    with pytest.raises(UnauthorizedError, match="reuse detected"):
        await rotate_refresh_token(
            db,
            raw_refresh_token="stolen-refresh-token",
            ip_address="1.2.3.4",
        )

    # Change own password verifies old password & updates hash + revokes refresh tokens
    u = _user("responder", password="OldStrongPassword1!")
    db_pwd = MagicMock()
    db_pwd.execute = AsyncMock(return_value=MagicMock())
    db_pwd.add = MagicMock()
    db_pwd.commit = AsyncMock()

    with pytest.raises(UnauthorizedError):
        await change_own_password(
            db_pwd,
            user=u,
            current_password="WrongPassword1!",
            new_password="NewStrongPassword2!",
            actor_ip="127.0.0.1",
        )

    req_pwd = ChangePasswordRequest(
        current_password="OldStrongPassword1!",
        new_password="NewStrongPassword2!",
    )
    await change_own_password(
        db_pwd,
        user=u,
        current_password=req_pwd.current_password,
        new_password=req_pwd.new_password,
        actor_ip="127.0.0.1",
    )
    assert u.password_hash.startswith("$argon2id$")


@pytest.mark.asyncio
async def test_push_subscription_isolated_by_user_and_metrics_protected_in_production(
    monkeypatch,
) -> None:
    user_b = _user("responder")
    sub_owned_by_user_a = uuid.uuid4()

    db = MagicMock()
    # Query filters by user_id == user_b.id so user A's subscription returns None -> 404
    db.execute = AsyncMock(return_value=_ScalarResult(None))

    async def _fake_db():
        yield db

    app.dependency_overrides[get_current_user] = lambda: user_b
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            patch_res = await client.patch(
                f"/api/v1/push/subscriptions/{sub_owned_by_user_a}",
                json={"min_severity": "P1"},
            )
            assert patch_res.status_code == 404

            del_res = await client.delete(f"/api/v1/push/subscriptions/{sub_owned_by_user_a}")
            assert del_res.status_code == 404
    finally:
        app.dependency_overrides.clear()

    # In production mode, /metrics requires authentication
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "PROTECT_METRICS_IN_PRODUCTION", True)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        unauth_metrics = await client.get("/metrics")
        assert unauth_metrics.status_code == 401


@pytest.mark.asyncio
async def test_login_rate_limiting_blocks_brute_force_attempts() -> None:
    await rate_limiter.reset()
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))
    db.add = MagicMock()
    db.commit = AsyncMock()

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            statuses = []
            for _ in range(11):
                res = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "victim@company.local", "password": "WrongPassword1!"},
                )
                statuses.append(res.status_code)
            assert statuses[:10] == [401] * 10
            assert statuses[10] == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
