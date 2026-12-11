"""Unit tests for Argon2id, JWT, HMAC verification, rate limiting, and URL sanitization."""

import time
from datetime import timedelta

import pytest

from app.core.exceptions import RateLimitError
from app.core.rate_limit import SlidingWindowRateLimiter
from app.core.security import (
    compute_hmac_signature,
    create_access_token,
    decode_access_token,
    decrypt_secret,
    encrypt_secret,
    generate_api_key,
    hash_password,
    verify_hmac_signature,
    verify_password,
)
from app.utils.urls import sanitize_http_url


def test_password_hashing_roundtrip() -> None:
    hashed = hash_password("S3cur3-Inc!dent-Pass")
    assert hashed != "S3cur3-Inc!dent-Pass"
    assert verify_password("S3cur3-Inc!dent-Pass", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_jwt_access_token_lifecycle() -> None:
    token = create_access_token("user-123", "responder", "oncall@example.com")
    payload = decode_access_token(token)
    assert payload is not None
    assert payload["sub"] == "user-123"
    assert payload["role"] == "responder"

    expired = create_access_token(
        "user-123",
        "responder",
        "oncall@example.com",
        expires_delta=timedelta(seconds=-5),
    )
    assert decode_access_token(expired) is None
    assert decode_access_token(token + "tamper") is None


def test_fernet_secret_encryption_roundtrip() -> None:
    cipher = encrypt_secret("hmac-super-secret")
    assert cipher != "hmac-super-secret"
    assert decrypt_secret(cipher) == "hmac-super-secret"
    assert decrypt_secret("invalid-cipher") is None


def test_api_key_generation_and_hmac_verification() -> None:
    full_key, prefix, key_hash = generate_api_key()
    assert full_key.startswith(prefix)
    assert len(key_hash) == 64

    body = b'{"status":"firing","alerts":[]}'
    ts = str(int(time.time()))
    sig = compute_hmac_signature(body, "webhook-secret", ts)
    assert verify_hmac_signature(body, sig, "webhook-secret", ts, max_skew_seconds=300) is True
    assert verify_hmac_signature(body, sig, "wrong-secret", ts, max_skew_seconds=300) is False

    stale_ts = str(int(time.time()) - 1000)
    stale_sig = compute_hmac_signature(body, "webhook-secret", stale_ts)
    assert (
        verify_hmac_signature(body, stale_sig, "webhook-secret", stale_ts, max_skew_seconds=300)
        is False
    )


def test_runbook_url_sanitization_blocks_xss() -> None:
    assert sanitize_http_url("https://runbooks.internal/5xx") == "https://runbooks.internal/5xx"
    assert sanitize_http_url("http://localhost:9090/alerts") == "http://localhost:9090/alerts"
    assert sanitize_http_url("javascript:alert(1)") is None
    assert sanitize_http_url("data:text/html,<script>alert(1)</script>") is None
    assert sanitize_http_url("not-a-url") is None


@pytest.mark.asyncio
async def test_sliding_window_rate_limiter() -> None:
    limiter = SlidingWindowRateLimiter()
    await limiter.check("ip:1.2.3.4", limit=2, window_seconds=60)
    await limiter.check("ip:1.2.3.4", limit=2, window_seconds=60)
    with pytest.raises(RateLimitError):
        await limiter.check("ip:1.2.3.4", limit=2, window_seconds=60)
