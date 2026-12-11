"""Async sliding-window rate limiter for auth and webhook endpoints."""

import asyncio
import time
from collections import defaultdict, deque

from app.core.exceptions import RateLimitError


class SlidingWindowRateLimiter:
    """Thread/async-safe per-key sliding-window rate limiter."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, key: str, limit: int, window_seconds: int) -> None:
        """Raise RateLimitError if key exceeded `limit` calls within `window_seconds`."""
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
        """Clear tracked buckets (primarily for test isolation)."""
        async with self._lock:
            self._events.clear()


rate_limiter = SlidingWindowRateLimiter()
