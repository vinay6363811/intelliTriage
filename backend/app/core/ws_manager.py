"""WebSocket connection registry, ticket auth, stale detection, and real-time fan-out."""

import asyncio
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import structlog
from fastapi import WebSocket

from app.core.config import get_settings
from app.core.metrics import WS_ACTIVE_CONNECTIONS

logger = structlog.get_logger(__name__)

_SEVERITY_RANK = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}
_MAX_CONNECTIONS_PER_USER = 20
_ALLOWED_WS_ROLES = {"admin", "responder", "viewer"}
_ALLOWED_WS_EVENT_TYPES = {
    "alert.created",
    "alert.updated",
    "alert.deduplicated",
    "alert.resolved",
    "alert.attached",
    "incident.created",
    "incident.updated",
    "incident.acknowledged",
    "incident.resolved",
    "incident.escalated",
    "service.health.updated",
    "slack.delivery.updated",
    "timeline.added",
}
_SENSITIVE_PAYLOAD_KEYS = {
    "password",
    "password_hash",
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "x_api_key",
    "plaintext_key",
    "key_hash",
    "secret",
    "hmac_secret",
    "webhook_secret",
    "private_key",
    "authorization",
    "webhook_url",
    "slack_webhook_url",
}


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _sanitize_value(v)
            for k, v in value.items()
            if str(k).lower() not in _SENSITIVE_PAYLOAD_KEYS
        }
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    return value


def _sanitize_event_payload(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = _sanitize_value(payload)
    return sanitized if isinstance(sanitized, dict) else {}


@dataclass
class _WSTicket:
    user_id: uuid.UUID
    role: str
    expires_at: float


@dataclass
class _ClientConnection:
    websocket: WebSocket
    user_id: uuid.UUID
    role: str
    min_severity: str | None = None
    service_id: str | None = None
    last_seen_at: float = field(default_factory=time.monotonic)


class WebSocketManager:
    """Manages short-lived WebSocket tickets, stale cleanup, and active subscriptions."""

    def __init__(self) -> None:
        self._tickets: dict[str, _WSTicket] = {}
        self._clients: dict[str, _ClientConnection] = {}
        self._lock = asyncio.Lock()

    async def issue_ticket(self, user_id: uuid.UUID, role: str) -> tuple[str, int]:
        """Issue a single-use short-lived ticket so JWTs never appear in WS URLs."""
        settings = get_settings()
        ttl = settings.WS_TICKET_EXPIRE_SECONDS
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()

        async with self._lock:
            expired = [k for k, v in self._tickets.items() if v.expires_at <= now]
            for key in expired:
                self._tickets.pop(key, None)
            self._tickets[ticket] = _WSTicket(
                user_id=user_id,
                role=role,
                expires_at=now + ttl,
            )
        return ticket, ttl

    async def consume_ticket(self, ticket: str) -> tuple[uuid.UUID, str] | None:
        """Validate and atomically burn a single-use WebSocket handshake ticket."""
        now = time.monotonic()
        async with self._lock:
            record = self._tickets.pop(ticket, None)
        if record is None or record.expires_at <= now:
            return None
        return record.user_id, record.role

    async def connect(
        self,
        websocket: WebSocket,
        user_id: uuid.UUID,
        role: str,
        min_severity: str | None = None,
        service_id: str | None = None,
    ) -> str:
        """Accept WebSocket and register client subscription filters."""
        await websocket.accept()
        conn_id = str(uuid.uuid4())
        async with self._lock:
            self._clients[conn_id] = _ClientConnection(
                websocket=websocket,
                user_id=user_id,
                role=role,
                min_severity=min_severity,
                service_id=service_id,
                last_seen_at=time.monotonic(),
            )
            WS_ACTIVE_CONNECTIONS.set(len(self._clients))
        logger.info("ws_client_connected", conn_id=conn_id, user_id=str(user_id))
        return conn_id

    async def touch_connection(self, conn_id: str) -> None:
        """Update last-seen monotonic timestamp on client ping/pong or message."""
        async with self._lock:
            client = self._clients.get(conn_id)
            if client is not None:
                client.last_seen_at = time.monotonic()

    async def is_stale(self, conn_id: str, max_idle_seconds: float = 65.0) -> bool:
        """Return True if a client socket has been silent beyond `max_idle_seconds`."""
        async with self._lock:
            client = self._clients.get(conn_id)
            if client is None:
                return True
            return (time.monotonic() - client.last_seen_at) > max_idle_seconds

    async def can_connect_user(self, user_id: uuid.UUID) -> bool:
        """Enforce per-user WebSocket concurrency limit to prevent resource exhaustion."""
        async with self._lock:
            active_for_user = sum(1 for c in self._clients.values() if c.user_id == user_id)
            return active_for_user < _MAX_CONNECTIONS_PER_USER

    async def disconnect_user(self, user_id: uuid.UUID, reason: str = "Session revoked") -> int:
        """Force-close and purge all active WebSockets for a deactivated or updated user."""
        async with self._lock:
            target_ids = [cid for cid, c in self._clients.items() if c.user_id == user_id]
            targets = [self._clients.pop(cid) for cid in target_ids]
            WS_ACTIVE_CONNECTIONS.set(len(self._clients))

        for client in targets:
            try:
                await client.websocket.close(code=1008, reason=reason)
            except Exception:
                pass
        return len(targets)

    async def disconnect(self, conn_id: str) -> None:
        """Remove WebSocket connection from registry."""
        async with self._lock:
            self._clients.pop(conn_id, None)
            WS_ACTIVE_CONNECTIONS.set(len(self._clients))
        logger.info("ws_client_disconnected", conn_id=conn_id)

    async def broadcast_event(self, event: dict[str, Any]) -> None:
        """Deliver a validated real-time event frame to matching subscribed WebSocket clients."""
        ev_type = str(event.get("type") or "")
        if not ev_type.startswith("system.") and ev_type not in _ALLOWED_WS_EVENT_TYPES:
            return

        async with self._lock:
            snapshot = list(self._clients.items())

        if not snapshot:
            return

        raw_payload = event.get("payload")
        payload = _sanitize_event_payload(raw_payload) if isinstance(raw_payload, dict) else {}
        safe_event = {**event, "payload": payload}
        ev_severity = payload.get("severity")
        ev_service = payload.get("service_id")

        stale_ids: list[str] = []
        for conn_id, client in snapshot:
            if client.min_severity and ev_severity:
                if _SEVERITY_RANK.get(ev_severity, 0) < _SEVERITY_RANK.get(client.min_severity, 0):
                    continue
            if client.service_id and not ev_type.startswith("system."):
                if not ev_service or str(ev_service) != client.service_id:
                    continue

            try:
                await client.websocket.send_json(safe_event)
            except Exception:
                stale_ids.append(conn_id)

        for stale_id in stale_ids:
            await self.disconnect(stale_id)

    @staticmethod
    def is_role_allowed(role: str) -> bool:
        return role in _ALLOWED_WS_ROLES

    async def active_count(self) -> int:
        async with self._lock:
            return len(self._clients)


ws_manager = WebSocketManager()
