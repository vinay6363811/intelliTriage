# IntelliTriage Real-Time WebSocket Architecture

## How WebSockets Work End-to-End

1. **Ticket-Based Authentication (`POST /api/v1/auth/ws-ticket`)**:
   - Browser WebSocket APIs do not reliably transmit custom `Authorization` headers.
   - Before opening `WSS /api/v1/ws/incidents?ticket=<token>`, the React app requests a **30-second single-use opaque ticket** over authenticated HTTPS REST.
   - The server validates and atomically burns the ticket in `ws_manager.consume_ticket()`, so JWTs never appear in URLs or reverse-proxy access logs.

2. **Database-Backed Event Emission (`PostgresEventBus`)**:
   - Real-time frames are **never** generated on timers or from fake client state.
   - Every incident or alert mutation (`ingestion_service.py`, `incident_service.py`, `supervisor.py`) calls `event_bus.publish_in_tx(db, event_type, payload)` inside the PostgreSQL ACID transaction via `pg_notify('intellitriage_events', ...)`.
   - PostgreSQL holds the notification until `COMMIT` succeeds (and discards it on rollback), delivering it to all FastAPI workers listening on `LISTEN intellitriage_events`.

3. **Stale Connection Cleanup & Keepalive**:
   - Clients send `"ping"` every `20s`; `ws.py` responds `"pong"` and refreshes `last_seen_at` in `WebSocketManager`.
   - Every `20s` the server checks `is_stale(conn_id, max_idle_seconds=65.0)` and closes half-open mobile/desktop sockets with `1001 Going Away`.
   - On the client (`useRealtimeEvents.ts`), a `10s` watchdog closes the socket if no frame arrives within `50s`.

4. **Automatic Reconnection, Android Wake-Up & Duplicate Prevention**:
   - On disconnect, `useRealtimeEvents` reconnects with exponential backoff + jitter (`1s..30s`) and listens to `online` + `visibilitychange` (waking sleeping Android PWA tabs immediately on screen unlock).
   - Upon reconnect, the client queries `GET /api/v1/incidents?updated_after=<lastSync>` and invalidates `["incidents"]`, `["alerts"]`, and `["analytics"]`.
   - Every server envelope carries a unique `event_id` (UUIDv4); `useRealtimeEvents` deduplicates incoming frames using a bounded `Set` (500 IDs) and `uiStore.pushToast` deduplicates toasts by `eventId`.
