"""Phase K tests: Redis multi-worker WS tickets, rate limiting, fail-closed checks & readiness."""

import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio
import redis.asyncio as redis_async
from httpx import ASGITransport
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.v1 import health as health_mod
from app.core.config import Settings, get_settings
from app.core.exceptions import RateLimitError, ServiceUnavailableError
from app.core.logging import _redact_sensitive_processor
from app.core.rate_limit import SlidingWindowRateLimiter
from app.core.redis_client import ping_redis, redact_redis_url, set_redis_url_override
from app.core.ws_manager import WebSocketManager
from app.main import app


def _resolve_redis_url() -> str:
    return (os.environ.get("TEST_REDIS_URL") or get_settings().TEST_REDIS_URL).strip()


@pytest_asyncio.fixture
async def live_redis_url():
    """Connect to TEST_REDIS_URL or skip cleanly if no Redis server is reachable."""
    url = _resolve_redis_url()
    candidates = [url]
    if "://localhost:" in url or "@localhost:" in url or "@localhost/" in url:
        candidates.append(
            url.replace("://localhost", "://127.0.0.1").replace("@localhost", "@127.0.0.1")
        )

    chosen: str | None = None
    for candidate in candidates:
        probe = redis_async.from_url(candidate, decode_responses=True, socket_connect_timeout=1.5)
        try:
            if await probe.ping():
                chosen = candidate
                break
        except Exception:
            continue
        finally:
            await probe.aclose()

    if chosen is None:
        pytest.skip("Live Redis server is not reachable on TEST_REDIS_URL")

    prev = set_redis_url_override(chosen)
    cleanup = redis_async.from_url(chosen, decode_responses=True)
    try:
        # Flush only IntelliTriage test keys under our prefix
        prefix = f"{get_settings().REDIS_KEY_PREFIX}:*"
        keys = [k async for k in cleanup.scan_iter(match=prefix, count=200)]
        if keys:
            await cleanup.delete(*keys)
        yield chosen
    finally:
        cleanup_prefix = f"{get_settings().REDIS_KEY_PREFIX}:*"
        keys = [k async for k in cleanup.scan_iter(match=cleanup_prefix, count=200)]
        if keys:
            await cleanup.delete(*keys)
        await cleanup.aclose()
        set_redis_url_override(prev)


def test_redis_settings_validation_and_dsn_redaction() -> None:
    """Block multi-worker startup without REDIS_URL and redact Redis passwords in logs."""
    # Enforced in BOTH development and production
    with pytest.raises(ValidationError, match="REDIS_URL"):
        Settings(APP_ENV="development", UVICORN_WORKERS=2, REDIS_URL="")

    with pytest.raises(ValidationError, match="scheme"):
        Settings(APP_ENV="development", UVICORN_WORKERS=1, REDIS_URL="http://redis:6379/0")

    valid_dev = Settings(
        APP_ENV="development",
        UVICORN_WORKERS=4,
        REDIS_URL="redis://:secretpass@127.0.0.1:6379/0",
    )
    assert valid_dev.UVICORN_WORKERS == 4

    assert (
        redact_redis_url("rediss://user:SuperSecret99@redis.internal:6380/0")
        == "rediss://***:***@redis.internal:6380/0"
    )
    assert (
        redact_redis_url("redis://:SuperSecret99@redis.internal:6379/0")
        == "redis://***:***@redis.internal:6379/0"
    )

    event = _redact_sensitive_processor(
        None,
        "info",
        {
            "event": "redis_config",
            "redis_url": "redis://:VerySecretPw@redis.internal:6379/0",
            "msg": "Connected to redis://default:VerySecretPw@redis.internal:6379/0 cleanly",
        },
    )
    assert event["redis_url"] == "[REDACTED]"
    assert "VerySecretPw" not in str(event)


@pytest.mark.asyncio
async def test_redis_ws_tickets_and_rate_limiter_fail_closed_on_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured Redis outages fail closed (503 / None) without falling back to RAM."""
    prev = set_redis_url_override("redis://127.0.0.1:6379/15")
    try:
        mgr = WebSocketManager()
        limiter = SlidingWindowRateLimiter()
        user_id = uuid.uuid4()
        org_id = uuid.uuid4()

        class _BrokenRedis:
            async def set(self, *_args, **_kwargs):
                raise RedisConnectionError("redis connection refused")

            async def eval(self, *_args, **_kwargs):
                raise RedisConnectionError("redis connection refused")

            async def ping(self):
                raise RedisConnectionError("redis connection refused")

        with patch("app.core.ws_manager.get_redis_client", return_value=_BrokenRedis()):
            with pytest.raises(ServiceUnavailableError, match="ticket store"):
                await mgr.issue_ticket(user_id=user_id, role="org_admin", organization_id=org_id)
            # Local memory dict must remain untouched cleanly
            assert mgr._tickets == {}
            assert await mgr.consume_ticket("any-ticket-value-123456") is None

        with patch("app.core.rate_limit.get_redis_client", return_value=_BrokenRedis()):
            with pytest.raises(ServiceUnavailableError, match="rate-limiting store"):
                await limiter.check("login:10.0.0.1", limit=5, window_seconds=60)
            # Never fell back to in-memory sliding window
            assert limiter._events == {}

        # Readiness probe reports 503 degraded when configured Redis fails ping
        class _HealthySession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def execute(self, _stmt):
                return SimpleNamespace(scalar_one=lambda: 1)

        monkeypatch.setattr(health_mod, "get_session_factory", lambda: _HealthySession)
        with patch(
            "app.api.v1.health.ping_redis", side_effect=RedisConnectionError("redis down")
        ):
            async with httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                res = await client.get("/health/ready")
                assert res.status_code == 503
                body = res.json()
                assert body["status"] == "degraded"
                assert body["database"] == "ok"
                assert body["redis"] == "unavailable"
    finally:
        set_redis_url_override(prev)


@pytest.mark.redis
@pytest.mark.asyncio
async def test_redis_live_multi_worker_tickets_expiration_and_revocation(
    live_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cross-worker WS tickets, atomic single-use, TTL expiry, and WS revocation."""
    assert await ping_redis() is True
    worker_a = WebSocketManager()
    worker_b = WebSocketManager()

    uid = uuid.uuid4()
    org_id = uuid.uuid4()
    other_org = uuid.uuid4()

    # 1. Ticket issued by Worker A is consumed cleanly by Worker B and rejected on replay
    ticket, ttl = await worker_a.issue_ticket(uid, "org_admin", organization_id=org_id)
    assert ttl == get_settings().WS_TICKET_EXPIRE_SECONDS
    assert worker_a._tickets == {}
    assert worker_b._tickets == {}

    identity = await worker_b.consume_ticket(ticket)
    assert identity == (uid, "org_admin", org_id)
    # Single-use: second consume across either worker returns None
    assert await worker_a.consume_ticket(ticket) is None
    assert await worker_b.consume_ticket(ticket) is None

    # 2. Concurrent multi-worker consume burst: strictly 1 succeeds across 5 parallel attempts
    race_ticket, _ = await worker_a.issue_ticket(uid, "engineer", organization_id=org_id)
    workers = [WebSocketManager() for _ in range(5)]
    results = await asyncio.gather(*(w.consume_ticket(race_ticket) for w in workers))
    successes = [r for r in results if r is not None]
    assert len(successes) == 1
    assert successes[0] == (uid, "engineer", org_id)

    # 3. Short TTL expiration enforced server-side in Redis
    monkeypatch.setattr(get_settings(), "WS_TICKET_EXPIRE_SECONDS", 1)
    exp_ticket, exp_ttl = await worker_a.issue_ticket(uid, "viewer", organization_id=org_id)
    assert exp_ttl == 1
    await asyncio.sleep(1.3)
    assert await worker_b.consume_ticket(exp_ticket) is None

    # 4. Cross-worker disconnect_user over Redis Pub/Sub closes Worker B socket cleanly
    class _FakeWS:
        def __init__(self) -> None:
            self.closed_codes: list[int] = []
            self.closed_event = asyncio.Event()

        async def accept(self) -> None:
            return None

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed_codes.append(code)
            self.closed_event.set()

    ws_target = _FakeWS()
    ws_other_org = _FakeWS()
    await worker_b.connect(ws_target, uid, "engineer", organization_id=org_id)  # type: ignore[arg-type]
    await worker_b.connect(ws_other_org, uid, "engineer", organization_id=other_org)  # type: ignore[arg-type]
    await worker_b.start_control_listener()
    try:
        # Give Pub/Sub subscription a brief moment to establish on live Redis
        await asyncio.sleep(0.15)
        closed_on_a = await worker_a.disconnect_user(
            uid, reason="Revoked by org admin", organization_id=org_id
        )
        assert closed_on_a == 0

        await asyncio.wait_for(ws_target.closed_event.wait(), timeout=3.0)
        assert ws_target.closed_codes == [1008]
        assert ws_other_org.closed_codes == []
    finally:
        await worker_b.stop_control_listener()


@pytest.mark.redis
@pytest.mark.asyncio
async def test_redis_live_multi_worker_rate_limit_and_health_readiness(
    live_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify shared atomic Redis sliding-window rate limits across workers and /health/ready."""
    limiter_w1 = SlidingWindowRateLimiter()
    limiter_w2 = SlidingWindowRateLimiter()
    key = f"phase-k-rl:{uuid.uuid4().hex}"

    # Limit of 4 over 2s shared cleanly across alternating workers
    await limiter_w1.check(key, limit=4, window_seconds=2)
    await limiter_w2.check(key, limit=4, window_seconds=2)
    await limiter_w1.check(key, limit=4, window_seconds=2)
    await limiter_w2.check(key, limit=4, window_seconds=2)

    with pytest.raises(RateLimitError) as exc_info:
        await limiter_w1.check(key, limit=4, window_seconds=2)
    assert exc_info.value.details["retry_after_seconds"] >= 1

    # Sliding window expiration allows requests again cleanly
    await asyncio.sleep(2.15)
    await limiter_w2.check(key, limit=4, window_seconds=2)

    # Concurrent multi-worker burst strictly enforces atomic cap
    burst_key = f"phase-k-burst:{uuid.uuid4().hex}"

    async def _try_one(lim: SlidingWindowRateLimiter) -> bool:
        try:
            await lim.check(burst_key, limit=5, window_seconds=10)
            return True
        except RateLimitError:
            return False

    burst_outcomes = await asyncio.gather(
        *[_try_one(limiter_w1 if idx % 2 == 0 else limiter_w2) for idx in range(12)]
    )
    assert sum(1 for ok in burst_outcomes if ok) == 5

    # Readiness returns 200 ok + redis="ok" when Redis responds
    class _HealthySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(scalar_one=lambda: 1)

    monkeypatch.setattr(health_mod, "get_session_factory", lambda: _HealthySession)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        ok_res = await client.get("/health/ready")
        assert ok_res.status_code == 200
        assert ok_res.json()["redis"] == "ok"
