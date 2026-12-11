"""Authenticated real-time WebSocket stream with heartbeat & stale-connection cleanup."""

import asyncio
import contextlib
import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from app.core.ws_manager import ws_manager

router = APIRouter(prefix="/ws", tags=["websocket"])

_HEARTBEAT_INTERVAL_SECONDS = 20.0
_STALE_TIMEOUT_SECONDS = 65.0


@router.websocket("/incidents")
async def incidents_websocket(
    websocket: WebSocket,
    ticket: str = Query(..., min_length=8),
    min_severity: str | None = Query(default=None),
    service_id: str | None = Query(default=None),
) -> None:
    """Authenticate via single-use ticket and stream live incident/alert events."""
    identity = await ws_manager.consume_ticket(ticket)
    if identity is None:
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Invalid or expired ticket",
        )
        return

    user_id, role, org_id = identity
    if not ws_manager.is_role_allowed(role):
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Unauthorized role for event stream",
        )
        return

    normalized_severity: str | None = None
    if min_severity is not None and min_severity.strip():
        candidate_sev = min_severity.strip().upper()
        if candidate_sev not in {"P1", "P2", "P3", "P4"}:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Invalid min_severity filter; expected P1, P2, P3, or P4",
            )
            return
        normalized_severity = candidate_sev

    normalized_service_id: str | None = None
    if service_id is not None and service_id.strip():
        try:
            normalized_service_id = str(uuid.UUID(service_id.strip()))
        except ValueError:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Invalid service_id filter; expected UUID",
            )
            return

    if not await ws_manager.can_connect_user(user_id):
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Too many active WebSocket connections for user",
        )
        return

    conn_id = await ws_manager.connect(
        websocket,
        user_id=user_id,
        role=role,
        min_severity=normalized_severity,
        service_id=normalized_service_id,
        organization_id=org_id,
    )

    await websocket.send_json(
        {
            "event_id": str(uuid.uuid4()),
            "type": "system.connected",
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": {"conn_id": conn_id},
        }
    )

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
            if await ws_manager.is_stale(conn_id, max_idle_seconds=_STALE_TIMEOUT_SECONDS):
                with contextlib.suppress(Exception):
                    await websocket.close(
                        code=status.WS_1001_GOING_AWAY,
                        reason="Stale connection timeout",
                    )
                break
            await websocket.send_json(
                {
                    "event_id": str(uuid.uuid4()),
                    "type": "system.heartbeat",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "payload": {},
                }
            )

    hb_task = asyncio.create_task(_heartbeat())
    try:
        while True:
            msg = await websocket.receive_text()
            if len(msg) > 4096:
                await websocket.close(
                    code=status.WS_1009_MESSAGE_TOO_BIG,
                    reason="WebSocket frame exceeds maximum size",
                )
                break
            await ws_manager.touch_connection(conn_id)
            if msg == "ping":
                await websocket.send_text("pong")
            else:
                try:
                    parsed = json.loads(msg)
                    if isinstance(parsed, dict) and parsed.get("type") == "ping":
                        await websocket.send_json(
                            {
                                "event_id": str(uuid.uuid4()),
                                "type": "system.pong",
                                "timestamp": datetime.now(UTC).isoformat(),
                                "payload": {},
                            }
                        )
                except json.JSONDecodeError:
                    pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task
        await ws_manager.disconnect(conn_id)
