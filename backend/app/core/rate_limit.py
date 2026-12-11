"""Async sliding-window rate limiter with atomic Redis support for multi-worker setups."""

import asyncio
import time
import uuid
from collections import defaultdict, deque

import structlog
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.exceptions import RateLimitError, ServiceUnavailableError
from app.core.redis_client import get_redis_client

logger = structlog.get_logger(__name__)

# Atomic sorted-set sliding window executed server-side in Redis:
# KEYS[1] = bucket key
# ARGV[1] = now_ms, ARGV[2] = window_ms, ARGV[3] = limit, ARGV[4] = unique_member
# Returns {allowed (1|0), retry_after_seconds}
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = 1
    if oldest[2] then
        local elapsed_ms = now_ms - tonumber(oldest[2])
        retry_after = math.max(1, math.ceil((window_ms - elapsed_ms) / 1000))
    end
    return {0, retry_after}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, 0}
"""


class SlidingWindowRateLimiter:
    """Thread/async-safe per-key sliding-window rate limiter (Redis + single-worker memory)."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, key: str, limit: int, window_seconds: int) -> None:
        """Raise RateLimitError if key exceeded `limit` calls within `window_seconds`.

        When REDIS_URL is configured, enforcement uses an atomic Redis Lua sliding window
        and fails closed (503 ServiceUnavailableError) if Redis is unreachable rather
        than falling back to unsafe per-worker memory.
        """
        redis_client = get_redis_client()
        if redis_client is not None:
            settings = get_settings()
            redis_key = f"{settings.REDIS_KEY_PREFIX}:rl:{key}"
            now_ms = int(time.time() * 1000)
            window_ms = max(1, int(window_seconds)) * 1000
            member = f"{now_ms}:{uuid.uuid4().hex}"
            try:
                res = await redis_client.eval(  # type: ignore[misc]
                    _SLIDING_WINDOW_LUA,
                    1,
                    redis_key,
                    str(now_ms),
                    str(window_ms),
                    str(limit),
                    member,
                )
            except (RedisError, OSError, TimeoutError) as exc:
                logger.error(
                    "redis_rate_limit_unavailable",
                    error_type=type(exc).__name__,
                )
                raise ServiceUnavailableError(
                    "Shared rate-limiting store temporarily unavailable"
                ) from exc

            allowed = int(res[0]) if isinstance(res, list | tuple) and len(res) >= 2 else 0
            retry_after = int(res[1]) if isinstance(res, list | tuple) and len(res) >= 2 else 1
            if not allowed:
                raise RateLimitError(
                    "Rate limit exceeded. Retry shortly.",
                    details={"retry_after_seconds": max(1, retry_after)},
                )
            return

        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])))
                raise RateLimitError(
                    "Rate limit exceeded. Retry shortly.",
                    details={"retry_after_seconds": retry_after},
                )
            bucket.append(now)

    async def reset(self) -> None:
        """Clear tracked buckets in memory and in Redis when configured (test isolation)."""
        async with self._lock:
            self._events.clear()
        redis_client = get_redis_client()
        if redis_client is not None:
            settings = get_settings()
            prefix = f"{settings.REDIS_KEY_PREFIX}:rl:*"
            keys = [k async for k in redis_client.scan_iter(match=prefix, count=200)]
            if keys:
                await redis_client.delete(*keys)


rate_limiter = SlidingWindowRateLimiter()
