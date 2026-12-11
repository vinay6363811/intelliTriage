"""WebSocket connection registry, ticket auth, stale detection, and real-time fan-out."""

import asyncio
import contextlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import structlog
from fastapi import WebSocket
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.exceptions import ServiceUnavailableError
from app.core.metrics import WS_ACTIVE_CONNECTIONS
from app.core.redis_client import get_redis_client
from app.models.organization import LEGACY_ORG_ID

logger = structlog.get_logger(__name__)

# Atomic single-use read-and-delete script for WebSocket handshake tickets
_CONSUME_TICKET_LUA = """
local val = redis.call('GET', KEYS[1])
if val then
    redis.call('DEL', KEYS[1])
end
return val
"""

_SEVERITY_RANK = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}
_MAX_CONNECTIONS_PER_USER = 20
_ALLOWED_WS_ROLES = {"admin", "responder", "viewer", "org_admin", "engineer"}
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
    organization_id: uuid.UUID = LEGACY_ORG_ID


@dataclass
class _ClientConnection:
    websocket: WebSocket
    user_id: uuid.UUID
    role: str
    organization_id: uuid.UUID = LEGACY_ORG_ID
    min_severity: str | None = None
    service_id: str | None = None
    last_seen_at: float = field(default_factory=time.monotonic)


class WebSocketManager:
    """Manages short-lived WebSocket tickets, stale cleanup, and tenant-isolated subscriptions."""

    def __init__(self) -> None:
        self._tickets: dict[str, _WSTicket] = {}
        self._clients: dict[str, _ClientConnection] = {}
        self._lock = asyncio.Lock()
        self._instance_id = uuid.uuid4().hex
        self._control_task: asyncio.Task[None] | None = None
        self._control_stop = asyncio.Event()

    async def start_control_listener(self) -> None:
        """Subscribe to cross-worker WS control events when Redis is configured."""
        if get_redis_client() is None or self._control_task is not None:
            return
        self._control_stop.clear()
        self._control_task = asyncio.create_task(self._control_loop())

    async def stop_control_listener(self) -> None:
        """Stop background Redis WS control listener cleanly."""
        self._control_stop.set()
        if self._control_task is not None:
            self._control_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._control_task
            self._control_task = None

    async def _control_loop(self) -> None:
        settings = get_settings()
        channel = f"{settings.REDIS_KEY_PREFIX}:ws_control"
        while not self._control_stop.is_set():
            client = get_redis_client()
            if client is None:
                return
            pubsub = client.pubsub()
            try:
                await pubsub.subscribe(channel)
                while not self._control_stop.is_set():
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if not msg or not isinstance(msg.get("data"), str):
                        continue
                    try:
                        data = json.loads(msg["data"])
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict) or data.get("origin") == self._instance_id:
                        continue
                    if data.get("action") == "disconnect_user":
                        try:
                            target_uid = uuid.UUID(str(data["user_id"]))
                            org_raw = data.get("organization_id")
                            target_org = uuid.UUID(str(org_raw)) if org_raw else None
                        except (KeyError, ValueError, TypeError):
                            continue
                        reason = str(data.get("reason") or "Session revoked")
                        await self._disconnect_local_user(
                            target_uid, reason=reason, organization_id=target_org
                        )
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError, TimeoutError) as exc:
                logger.warning(
                    "ws_redis_control_reconnect",
                    error_type=type(exc).__name__,
                )
                await asyncio.sleep(1.0)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.unsubscribe(channel)
                    await pubsub.aclose()

    async def issue_ticket(
        self,
        user_id: uuid.UUID,
        role: str,
        organization_id: uuid.UUID = LEGACY_ORG_ID,
    ) -> tuple[str, int]:
        """Issue a single-use short-lived ticket bound to user and organization.

        Uses Redis EX storage when REDIS_URL is set (failing closed on Redis failure);
        otherwise keeps tickets in single-worker process memory.
        """
        settings = get_settings()
        ttl = settings.WS_TICKET_EXPIRE_SECONDS
        ticket = secrets.token_urlsafe(32)
        redis_client = get_redis_client()
        if redis_client is not None:
            redis_key = f"{settings.REDIS_KEY_PREFIX}:ws_ticket:{ticket}"
            payload = json.dumps(
                {
                    "user_id": str(user_id),
                    "role": role,
                    "organization_id": str(organization_id),
                }
            )
            try:
                await redis_client.set(redis_key, payload, ex=ttl)
            except (RedisError, OSError, TimeoutError) as exc:
                logger.error("redis_ws_ticket_issue_failed", error_type=type(exc).__name__)
                raise ServiceUnavailableError(
                    "Shared WebSocket ticket store temporarily unavailable"
                ) from exc
            return ticket, ttl

        now = time.monotonic()
        async with self._lock:
            expired = [k for k, v in self._tickets.items() if v.expires_at <= now]
            for key in expired:
                self._tickets.pop(key, None)
            self._tickets[ticket] = _WSTicket(
                user_id=user_id,
                role=role,
                expires_at=now + ttl,
                organization_id=organization_id,
            )
        return ticket, ttl

    async def consume_ticket(self, ticket: str) -> tuple[uuid.UUID, str, uuid.UUID] | None:
        """Validate and atomically burn a single-use WebSocket handshake ticket."""
        redis_client = get_redis_client()
        if redis_client is not None:
            settings = get_settings()
            redis_key = f"{settings.REDIS_KEY_PREFIX}:ws_ticket:{ticket}"
            try:
                raw = await redis_client.eval(_CONSUME_TICKET_LUA, 1, redis_key)  # type: ignore[misc]
            except (RedisError, OSError, TimeoutError) as exc:
                logger.error("redis_ws_ticket_consume_failed", error_type=type(exc).__name__)
                return None
            if not isinstance(raw, str):
                return None
            try:
                data = json.loads(raw)
                return (
                    uuid.UUID(str(data["user_id"])),
                    str(data["role"]),
                    uuid.UUID(str(data["organization_id"])),
                )
            except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                return None

        now = time.monotonic()
        async with self._lock:
            record = self._tickets.pop(ticket, None)
        if record is None or record.expires_at <= now:
            return None
        return record.user_id, record.role, record.organization_id

    async def connect(
        self,
        websocket: WebSocket,
        user_id: uuid.UUID,
        role: str,
        min_severity: str | None = None,
        service_id: str | None = None,
        organization_id: uuid.UUID = LEGACY_ORG_ID,
    ) -> str:
        """Accept WebSocket and register organization-scoped client subscription filters."""
        await websocket.accept()
        conn_id = str(uuid.uuid4())
        async with self._lock:
            self._clients[conn_id] = _ClientConnection(
                websocket=websocket,
                user_id=user_id,
                role=role,
                organization_id=organization_id,
                min_severity=min_severity,
                service_id=service_id,
                last_seen_at=time.monotonic(),
            )
            WS_ACTIVE_CONNECTIONS.set(len(self._clients))
        logger.info(
            "ws_client_connected",
            conn_id=conn_id,
            user_id=str(user_id),
            organization_id=str(organization_id),
        )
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

    async def _disconnect_local_user(
        self,
        user_id: uuid.UUID,
        reason: str = "Session revoked",
        organization_id: uuid.UUID | None = None,
    ) -> int:
        async with self._lock:
            target_ids = [
                cid
                for cid, c in self._clients.items()
                if c.user_id == user_id
                and (organization_id is None or c.organization_id == organization_id)
            ]
            targets = [self._clients.pop(cid) for cid in target_ids]
            WS_ACTIVE_CONNECTIONS.set(len(self._clients))

        for client in targets:
            try:
                await client.websocket.close(code=1008, reason=reason)
            except Exception:
                pass
        return len(targets)

    async def disconnect_user(
        self,
        user_id: uuid.UUID,
        reason: str = "Session revoked",
        organization_id: uuid.UUID | None = None,
    ) -> int:
        """Force-close active WebSockets locally and notify peer workers via Redis."""
        closed_local = await self._disconnect_local_user(
            user_id, reason=reason, organization_id=organization_id
        )
        redis_client = get_redis_client()
        if redis_client is not None:
            settings = get_settings()
            channel = f"{settings.REDIS_KEY_PREFIX}:ws_control"
            msg = json.dumps(
                {
                    "action": "disconnect_user",
                    "origin": self._instance_id,
                    "user_id": str(user_id),
                    "organization_id": str(organization_id) if organization_id else None,
                    "reason": reason,
                }
            )
            try:
                await redis_client.publish(channel, msg)
            except (RedisError, OSError, TimeoutError) as exc:
                logger.warning(
                    "ws_redis_control_publish_failed",
                    error_type=type(exc).__name__,
                )
        return closed_local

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
        ev_org_id = payload.get("organization_id")
        if not ev_type.startswith("system.") and not ev_org_id:
            # Fail closed: never broadcast tenant domain events lacking explicit organization_id
            return
        ev_severity = payload.get("severity")
        ev_service = payload.get("service_id")

        stale_ids: list[str] = []
        for conn_id, client in snapshot:
            if not ev_type.startswith("system.") and str(ev_org_id) != str(client.organization_id):
                continue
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
