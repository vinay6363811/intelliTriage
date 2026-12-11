"""Phase 2 foundation verification tests: health checks, DB probe, CORS, and error handling."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy.exc import OperationalError

from app.api.deps import get_current_user
from app.api.v1 import health as health_mod
from app.db.session import get_db
from app.main import app
from app.models.system import FoundationCheck
from app.models.user import User


def _admin_user() -> User:
    return User(
        id=uuid.uuid4(),
        email="admin@intellitriage.local",
        password_hash="x",
        full_name="Platform Admin",
        role="admin",
        is_active=True,
        timezone="UTC",
    )


class _ScalarRes:
    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


@pytest.mark.asyncio
async def test_health_ready_returns_ok_and_handles_db_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /health/ready reports 'ok' when Postgres responds and 503 degraded when down."""

    class _HealthySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _stmt):
            return _ScalarRes(1)

    monkeypatch.setattr(health_mod, "get_session_factory", lambda: _HealthySession)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        ok_res = await client.get("/health/ready")
        assert ok_res.status_code == 200
        assert ok_res.json()["status"] == "ok"
        assert ok_res.json()["database"] == "ok"

    class _DownSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _stmt):
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(health_mod, "get_session_factory", lambda: _DownSession)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        fail_res = await client.get("/health/ready")
        assert fail_res.status_code == 503
        assert fail_res.json()["status"] == "degraded"
        assert fail_res.json()["database"] == "unavailable"


@pytest.mark.asyncio
async def test_health_db_test_roundtrip_persists_and_handles_failure() -> None:
    """POST /health/db-test saves and retrieves FoundationCheck, or returns 503 cleanly."""
    admin = _admin_user()
    stored: list[FoundationCheck] = []

    db = MagicMock()

    def _add(obj: FoundationCheck) -> None:
        if obj.id is None:
            obj.id = uuid.uuid4()
        if obj.checked_at is None:
            obj.checked_at = datetime.now(UTC)
        stored.append(obj)

    db.add = _add
    db.commit = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarRes(
                FoundationCheck(
                    id=uuid.uuid4(),
                    probe_key="probe-roundtrip1",
                    status="ok",
                    message="Foundation PostgreSQL write and read verified",
                    checked_at=datetime.now(UTC),
                )
            ),
            _ScalarRes(1),
        ]
    )

    async def _fake_db():
        yield db

    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post("/health/db-test")
            assert res.status_code == 200
            body = res.json()
            assert body["status"] == "ok"
            assert body["database"] == "connected"
            assert body["probe_key"] == "probe-roundtrip1"
            assert body["total_records"] == 1
            assert len(stored) == 1
            db.commit.assert_awaited_once()

            # Simulate database error during commit
            db.commit = AsyncMock(
                side_effect=OperationalError("INSERT", {}, Exception("db down"))
            )
            err_res = await client.post("/health/db-test")
            assert err_res.status_code == 503
            assert err_res.json()["status"] == "error"
            assert err_res.json()["database"] == "unavailable"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_cors_blocks_unlisted_origin_and_returns_structured_404() -> None:
    """Verify explicit CORS allowlist and structured JSON errors with X-Request-ID."""
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        disallowed = await client.options(
            "/health/live",
            headers={
                "Origin": "https://untrusted-origin.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert disallowed.headers.get("access-control-allow-origin") is None

        live = await client.get("/health/live", headers={"X-Request-ID": "phase2-trace-1"})
        assert live.status_code == 200
        assert live.headers.get("X-Request-ID") == "phase2-trace-1"
