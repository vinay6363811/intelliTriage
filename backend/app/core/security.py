"""Cryptographic utilities: Argon2id passwords, JWTs, API keys, HMAC & Fernet."""

import base64
import hashlib
import hmac
import re
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from cryptography.fernet import Fernet, InvalidToken
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import get_settings

_password_hasher = PasswordHash((Argon2Hasher(),))

_COMMON_WEAK_PASSWORDS = {
    "password",
    "password123",
    "admin123",
    "adminadmin",
    "changeme",
    "qwerty1234",
    "1234567890",
    "intellitriage",
}

_ORG_ROLE_ALIASES = {
    "admin": "org_admin",
    "org_admin": "org_admin",
    "responder": "engineer",
    "engineer": "engineer",
    "viewer": "viewer",
}

_LEGACY_USER_ROLE_MAP = {
    "org_admin": "admin",
    "admin": "admin",
    "engineer": "responder",
    "responder": "responder",
    "viewer": "viewer",
}


def normalize_org_role(role: str | None, *, strict: bool = False) -> str:
    """Normalize legacy ('admin', 'responder') and org roles ('org_admin', 'engineer', 'viewer')."""
    if not role:
        if strict:
            raise ValueError("Role is required")
        return "viewer"
    cleaned = role.strip().lower()
    mapped = _ORG_ROLE_ALIASES.get(cleaned)
    if mapped is not None:
        return mapped
    if strict:
        raise ValueError(f"Unsupported organization role: {role}")
    return cleaned


def to_legacy_user_role(role: str | None) -> str:
    """Map canonical org role ('org_admin', 'engineer', 'viewer') to User.role values."""
    cleaned = (role or "viewer").strip().lower()
    return _LEGACY_USER_ROLE_MAP.get(cleaned, "viewer")


def validate_password_strength(password: str) -> str:
    """Enforce enterprise password complexity requirements before Argon2id hashing."""
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters long")
    if password.lower().strip() in _COMMON_WEAK_PASSWORDS:
        raise ValueError("Password is too common; choose a stronger secret")
    has_upper = any(ch.isupper() for ch in password)
    has_lower = any(ch.islower() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_special = bool(re.search(r"[^A-Za-z0-9]", password))
    if not (has_upper and has_lower and has_digit):
        raise ValueError(
            "Password must include at least one uppercase letter, lowercase letter, and digit"
        )
    if not has_special and len(password) < 14:
        raise ValueError(
            "Password must include a special character or be at least 14 characters long"
        )
    return password


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id digest."""
    try:
        return _password_hasher.verify(plain_password, password_hash)
    except Exception:
        return False


def hash_token(token: str) -> str:
    """Return hex SHA-256 digest for opaque refresh tokens or API keys."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_opaque_token(nbytes: int = 32) -> str:
    """Return URL-safe cryptographic random token."""
    return secrets.token_urlsafe(nbytes)


def generate_api_key() -> tuple[str, str, str]:
    """Generate (full_plaintext_key, prefix, sha256_hash) for Prometheus/webhooks."""
    prefix = secrets.token_hex(4)
    secret_part = secrets.token_urlsafe(32)
    full_key = f"itk_live_{prefix}_{secret_part}"
    return full_key, f"itk_live_{prefix}", hash_token(full_key)


def _get_fernet() -> Fernet:
    settings = get_settings()
    raw = settings.ENCRYPTION_KEY.encode("utf-8")
    try:
        return Fernet(raw)
    except Exception as exc:
        if settings.is_production:
            raise ValueError("Invalid Fernet ENCRYPTION_KEY configured for production") from exc
        # Derive a valid 32-byte urlsafe key deterministically for local dev customization
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
        return Fernet(derived)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt sensitive integration secrets at rest using Fernet."""
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str | None:
    """Decrypt integration secret; returns None on invalid ciphertext."""
    try:
        return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def create_access_token(
    subject: str,
    role: str,
    email: str,
    expires_delta: timedelta | None = None,
    org_id: str | None = None,
    org_role: str | None = None,
) -> str:
    """Create a short-lived signed JWT access token bound to a user and organization."""
    settings = get_settings()
    now = datetime.now(UTC)
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "email": email,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    if org_id is not None:
        payload["org_id"] = org_id
    if org_role is not None:
        payload["org_role"] = normalize_org_role(org_role, strict=False)
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """Decode and verify a JWT access token; returns None if invalid or expired."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
        if payload.get("type") != "access":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def compute_hmac_signature(raw_body: bytes, secret: str, timestamp: str | None = None) -> str:
    """Compute sha256=<hex> HMAC over optional '<timestamp>.' prefix and raw body."""
    signed_payload = (
        f"{timestamp}.".encode() + raw_body if timestamp else raw_body
    )
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_hmac_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
    timestamp_header: str | None = None,
    max_skew_seconds: int = 300,
    *,
    require_timestamp: bool = True,
) -> bool:
    """Verify X-IntelliTriage-Signature in constant time with timestamp anti-replay skew guard."""
    if not signature_header or not secret:
        return False

    if require_timestamp and not timestamp_header:
        return False

    if timestamp_header is not None:
        try:
            ts = int(timestamp_header)
        except ValueError:
            return False
        if abs(int(time.time()) - ts) > max_skew_seconds:
            return False

    expected = compute_hmac_signature(raw_body, secret, timestamp_header)
    return hmac.compare_digest(expected, signature_header.strip())
