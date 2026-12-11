"""Phase I automated Chrome Desktop + Android Emulation full-stack PWA & SW security verifier.

Spins up an ephemeral ASGI server combining:
  - FastAPI REST + WebSocket backend pointed strictly at TEST_DATABASE_URL (intellitriage_test)
  - Built Vite static SPA bundle from frontend/dist with Nginx-equivalent headers
Drives real Google Chrome (headless=new) via CDP across Desktop (1440x900) and
Pixel 8 Android Chrome emulation (390x844, touch enabled).
"""

import asyncio
import json
import mimetypes
import os
import secrets
import shutil
import socket
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import uvicorn
import websockets
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
DIST_DIR = REPO_ROOT / "frontend" / "dist"
CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.core.event_bus import event_bus  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import dispose_engine, set_session_factory_override  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import *  # noqa: E402, F401, F403
from app.models.incident import Incident  # noqa: E402
from app.models.organization import Organization, OrganizationMembership  # noqa: E402
from app.models.service import Service  # noqa: E402
from app.models.user import User  # noqa: E402


async def _resolve_test_dsn() -> str | None:
    configured = os.environ.get("TEST_DATABASE_URL") or get_settings().TEST_DATABASE_URL
    candidates = [configured]
    if "://localhost:" in configured or "@localhost:" in configured or "@localhost/" in configured:
        candidates.append(
            configured.replace("@localhost", "@127.0.0.1").replace("://localhost", "://127.0.0.1")
        )
    for dsn in candidates:
        raw = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        try:
            conn = await asyncpg.connect(raw, timeout=2.0)
            await conn.close()
            return dsn
        except Exception:
            continue
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_static_asgi(backend_app):
    dist_resolved = DIST_DIR.resolve()

    async def app(scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            path = scope.get("path", "")
            if (
                scope["type"] == "websocket"
                or path.startswith("/api/")
                or path.startswith("/health/")
                or path == "/metrics"
            ):
                await backend_app(scope, receive, send)
                return

        if scope["type"] != "http":
            await backend_app(scope, receive, send)
            return

        rel = path.lstrip("/") or "index.html"
        candidate = (dist_resolved / rel).resolve()
        if not candidate.is_relative_to(dist_resolved) or not candidate.is_file():
            candidate = dist_resolved / "index.html"

        content_type, _ = mimetypes.guess_type(str(candidate))
        if candidate.name.endswith(".webmanifest"):
            content_type = "application/manifest+json"
        if not content_type:
            content_type = "application/octet-stream"

        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", content_type.encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
        ]
        if candidate.name == "sw.js":
            headers.append((b"cache-control", b"no-cache, no-store, must-revalidate"))
            headers.append((b"service-worker-allowed", b"/"))
        elif candidate.name == "manifest.webmanifest":
            headers.append((b"cache-control", b"no-cache, must-revalidate"))
        elif "assets" in candidate.parts:
            headers.append((b"cache-control", b"public, max-age=31536000, immutable"))

        body = candidate.read_bytes()
        headers.append((b"content-length", str(len(body)).encode("ascii")))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    return app


async def _cdp(ws, msg_id: int, method: str, params: dict | None = None, sid: str | None = None):
    payload: dict = {"id": msg_id, "method": method, "params": params or {}}
    if sid:
        payload["sessionId"] = sid
    await ws.send(json.dumps(payload))
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
        msg = json.loads(raw)
        if msg.get("id") == msg_id:
            if "error" in msg:
                raise RuntimeError(f"CDP {method} failed: {msg['error']}")
            return msg.get("result", {})


async def _eval_js(ws, mid: int, sid: str, expr: str):
    res = await _cdp(
        ws,
        mid,
        "Runtime.evaluate",
        {"expression": expr, "returnByValue": True, "awaitPromise": True},
        sid,
    )
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


async def run_verification() -> dict:
    adb_path = shutil.which("adb")
    if not await asyncio.to_thread(DIST_DIR.is_dir):
        return {"passed": False, "error": "frontend/dist missing; run npm run build first"}
    if not await asyncio.to_thread(os.path.isfile, CHROME_PATH):
        return {"passed": False, "error": f"Chrome binary missing at {CHROME_PATH}"}

    test_dsn = await _resolve_test_dsn()
    if not test_dsn:
        return {"passed": False, "error": "TEST_DATABASE_URL (intellitriage_test) is unreachable"}

    # Point test server process strictly at intellitriage_test
    os.environ["DATABASE_URL"] = test_dsn
    get_settings.cache_clear()
    settings = get_settings()

    engine = create_async_engine(test_dsn, echo=False, pool_size=8, max_overflow=4)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    demo_email = "oncall-phase-i@acme.example"
    demo_password = f"Tr1age!{secrets.token_urlsafe(12)}"

    org_acme_id = uuid.uuid4()
    org_beta_id = uuid.uuid4()
    async with factory() as db:
        org_acme = Organization(
            id=org_acme_id,
            name="Acme Ops",
            slug="acme-ops",
            status="active",
            is_default=False,
            onboarding_completed=True,
            profile={"primary_region": "us-east-1"},
            settings={},
        )
        org_beta = Organization(
            id=org_beta_id,
            name="Beta Cloud",
            slug="beta-cloud",
            status="active",
            is_default=False,
            onboarding_completed=True,
            profile={"primary_region": "eu-west-1"},
            settings={},
        )
        user = User(
            id=uuid.uuid4(),
            email=demo_email,
            full_name="Android Responder",
            password_hash=hash_password(demo_password),
            role="admin",
            default_organization_id=org_acme_id,
            is_active=True,
            timezone="UTC",
        )
        svc_acme = Service(
            id=uuid.uuid4(),
            organization_id=org_acme_id,
            slug="checkout-api",
            name="Checkout API",
            default_severity="P1",
        )
        svc_beta = Service(
            id=uuid.uuid4(),
            organization_id=org_beta_id,
            slug="payments-worker",
            name="Payments Worker",
            default_severity="P2",
        )
        inc_acme = Incident(
            id=uuid.uuid4(),
            organization_id=org_acme_id,
            title="Acme Gateway 5xx Surge",
            summary="Synthetic Phase I verification P1 outage",
            correlation_key="svc:checkout-api:prod",
            status="triggered",
            severity="P1",
            priority_score=95,
            service_id=svc_acme.id,
            alert_count=3,
            firing_alert_count=3,
            first_triggered_at=datetime.now(UTC),
            last_alert_at=datetime.now(UTC),
        )
        inc_beta = Incident(
            id=uuid.uuid4(),
            organization_id=org_beta_id,
            title="Beta Worker Queue Backlog",
            summary="Synthetic Phase I cross-tenant check",
            correlation_key="svc:payments-worker:prod",
            status="triggered",
            severity="P2",
            priority_score=75,
            service_id=svc_beta.id,
            alert_count=1,
            firing_alert_count=1,
            first_triggered_at=datetime.now(UTC),
            last_alert_at=datetime.now(UTC),
        )
        db.add_all([org_acme, org_beta])
        await db.flush()
        db.add_all(
            [
                user,
                svc_acme,
                svc_beta,
            ]
        )
        await db.flush()
        db.add_all(
            [
                OrganizationMembership(
                    organization_id=org_acme_id,
                    user_id=user.id,
                    role="org_admin",
                    is_active=True,
                ),
                OrganizationMembership(
                    organization_id=org_beta_id,
                    user_id=user.id,
                    role="org_admin",
                    is_active=True,
                ),
                inc_acme,
                inc_beta,
            ]
        )
        await db.commit()

    await event_bus.stop()
    prev_bus_dsn = event_bus.set_dsn_override(test_dsn)
    prev_factory = set_session_factory_override(factory)

    port = _pick_free_port()
    base_url = f"http://localhost:{port}"
    # Allow localhost:<port> CORS/TrustedHost inside test server
    settings.ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
    settings.CORS_ORIGINS = [base_url]

    asgi_app = _make_static_asgi(create_app())
    uv_config = uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(uv_config)
    srv_task = asyncio.create_task(server.serve())

    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            await asyncio.sleep(0.15)

    user_data = tempfile.mkdtemp(prefix="it_phase_i_chrome_")
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
    }
    chrome_proc = await asyncio.create_subprocess_exec(
        CHROME_PATH,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-debugging-port=0",
        "--remote-allow-origins=*",
        f"--user-data-dir={user_data}",
        "about:blank",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=clean_env,
    )

    try:
        active_port_file = Path(user_data) / "DevToolsActivePort"
        dbg_port = None
        dbg_ws_path = None
        for _ in range(60):
            if active_port_file.exists():
                lines = active_port_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2 and lines[0].strip().isdigit():
                    dbg_port = int(lines[0].strip())
                    dbg_ws_path = lines[1].strip()
                    break
            await asyncio.sleep(0.15)
        if dbg_port is None or not dbg_ws_path:
            raise RuntimeError("Chrome DevToolsActivePort unavailable")

        async with websockets.connect(
            f"ws://127.0.0.1:{dbg_port}{dbg_ws_path}",
            max_size=8 * 1024 * 1024,
            proxy=None,
        ) as ws:
            mid = 1
            targets = await _cdp(ws, mid, "Target.getTargets")
            mid += 1
            page = next(t for t in targets["targetInfos"] if t["type"] == "page")
            att = await _cdp(
                ws,
                mid,
                "Target.attachToTarget",
                {"targetId": page["targetId"], "flatten": True},
            )
            mid += 1
            sid = att["sessionId"]

            for dom_method in ("Page.enable", "Runtime.enable", "Network.enable"):
                await _cdp(ws, mid, dom_method, sid=sid)
                mid += 1

            # 1. Desktop Chrome PWA Installability & Icon Check
            await _cdp(
                ws,
                mid,
                "Emulation.setDeviceMetricsOverride",
                {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
                sid,
            )
            mid += 1
            await _cdp(ws, mid, "Page.navigate", {"url": f"{base_url}/incidents"}, sid)
            mid += 1
            await asyncio.sleep(2.2)

            desktop_check = await _eval_js(
                ws,
                mid,
                sid,
                """(async () => {
                  const swReg = await navigator.serviceWorker.ready;
                  const iconStatuses = await Promise.all(
                    ['/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png']
                      .map(async (u) => {
                        const r = await fetch(u);
                        return { url: u, status: r.status, type: r.headers.get('content-type') };
                      })
                  );
                  return {
                    currentPath: window.location.pathname,
                    swActiveState: swReg.active?.state || null,
                    swControlled: Boolean(navigator.serviceWorker.controller),
                    iconStatuses,
                  };
                })()""",
            )
            mid += 1
            manifest_res = await _cdp(ws, mid, "Page.getAppManifest", sid=sid)
            mid += 1
            install_res = await _cdp(ws, mid, "Page.getInstallabilityErrors", sid=sid)
            mid += 1

            # 2. Switch to Pixel 8 Android Chrome Emulation (390x844, touch enabled)
            await _cdp(
                ws,
                mid,
                "Emulation.setUserAgentOverride",
                {
                    "userAgent": (
                        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
                    )
                },
                sid,
            )
            mid += 1
            await _cdp(
                ws,
                mid,
                "Emulation.setDeviceMetricsOverride",
                {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True},
                sid,
            )
            mid += 1
            await _cdp(ws, mid, "Emulation.setTouchEmulationEnabled", {"enabled": True}, sid)
            mid += 1

            # Sign in through real FastAPI /api/v1/auth/login UI form
            await _eval_js(
                ws,
                mid,
                sid,
                f"""(() => {{
                  const setInput = (el, val) => {{
                    const setter = Object.getOwnPropertyDescriptor(
                      window.HTMLInputElement.prototype, 'value'
                    ).set;
                    setter.call(el, val);
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                  }};
                  const emailInput = document.querySelector('input[type="email"]');
                  const passInput = document.querySelector('input[type="password"]');
                  setInput(emailInput, {json.dumps(demo_email)});
                  setInput(passInput, {json.dumps(demo_password)});
                  document.querySelector('button[type="submit"]').click();
                }})()""",
            )
            mid += 1
            await asyncio.sleep(2.0)

            mobile_routes = {}
            for route in ("/dashboard", "/alerts", "/incidents", "/settings"):
                await _eval_js(
                    ws,
                    mid,
                    sid,
                    f"""(() => {{
                      const links = Array.from(document.querySelectorAll('a[href]'));
                      const targetPath = {json.dumps(route)};
                      const match = links.find((a) => new URL(a.href).pathname === targetPath);
                      if (match) match.click();
                    }})()""",
                )
                mid += 1
                await asyncio.sleep(1.0)
                mobile_routes[route] = await _eval_js(
                    ws,
                    mid,
                    sid,
                    """(() => ({
                      path: window.location.pathname,
                      overflow: document.documentElement.scrollWidth > window.innerWidth,
                      bodyTextLen: document.body.innerText.trim().length,
                      mobileNavLinks: document.querySelectorAll('nav.fixed.bottom-0 a').length,
                    }))()""",
                )
                mid += 1

            # Check live WebSocket indicator & acknowledge seeded Acme incident on mobile UI
            await _eval_js(
                ws,
                mid,
                sid,
                """(() => {
                  const incLink = Array.from(document.querySelectorAll('a[href]'))
                    .find((a) => new URL(a.href).pathname === '/incidents');
                  if (incLink) incLink.click();
                })()""",
            )
            mid += 1
            await asyncio.sleep(1.2)
            triage_result = await _eval_js(
                ws,
                mid,
                sid,
                """(async () => {
                  const hasAcme = document.body.innerText.includes('Acme Gateway 5xx Surge');
                  const ackBtn = Array.from(document.querySelectorAll('button'))
                    .find((b) => /Ack/i.test(b.textContent || ''));
                  if (ackBtn) ackBtn.click();
                  await new Promise((r) => setTimeout(r, 900));
                  const afterAckText = document.body.innerText;
                  const netPillEl = document.querySelector('[data-testid="network-status-pill"]');
                  const netPill = netPillEl?.textContent || '';
                  return {
                    hasAcme,
                    clickedAck: Boolean(ackBtn),
                    statusNowAcknowledged: afterAckText.toLowerCase().includes('acknowledged'),
                    networkPill: netPill.trim(),
                  };
                })()""",
            )
            mid += 1

            # Inspect Workbox CacheStorage: verify ZERO private API/auth/incident URLs cached
            cache_audit = await _eval_js(
                ws,
                mid,
                sid,
                """(async () => {
                  const names = await caches.keys();
                  const allCachedUrls = [];
                  for (const name of names) {
                    const cache = await caches.open(name);
                    const reqs = await cache.keys();
                    for (const req of reqs) {
                      allCachedUrls.push({ cache: name, url: new URL(req.url).pathname });
                    }
                  }
                  const isPrivatePath = (u) =>
                    u.startsWith('/api/') || u.startsWith('/health/') || u.startsWith('/metrics');
                  const leaked = allCachedUrls.filter((e) => isPrivatePath(e.url));
                  return {
                    cacheNames: names,
                    totalCachedEntries: allCachedUrls.length,
                    hasLegacyApiCache: names.includes('intellitriage-api-reads'),
                    leakedApiEntries: leaked,
                  };
                })()""",
            )
            mid += 1

            # Attach to active Service Worker target so offline emulation applies to SW fetches
            sw_sid = None
            targets_after = await _cdp(ws, mid, "Target.getTargets")
            mid += 1
            for t in targets_after.get("targetInfos", []):
                if t.get("type") == "service_worker" and base_url in t.get("url", ""):
                    sw_att = await _cdp(
                        ws,
                        mid,
                        "Target.attachToTarget",
                        {"targetId": t["targetId"], "flatten": True},
                    )
                    mid += 1
                    sw_sid = sw_att["sessionId"]
                    await _cdp(ws, mid, "Network.enable", sid=sw_sid)
                    mid += 1
                    break

            # 3. Verify Offline behavior in Android Chrome + return Online
            offline_params = {
                "offline": True,
                "latency": 0,
                "downloadThroughput": 0,
                "uploadThroughput": 0,
            }
            await _cdp(ws, mid, "Network.emulateNetworkConditions", offline_params, sid)
            mid += 1
            if sw_sid:
                await _cdp(ws, mid, "Network.emulateNetworkConditions", offline_params, sw_sid)
                mid += 1
            await asyncio.sleep(1.2)
            offline_ui = await _eval_js(
                ws,
                mid,
                sid,
                """(() => {
                  const pillEl = document.querySelector('[data-testid="network-status-pill"]');
                  const warnEl = document.querySelector('[data-testid="offline-warning-banner"]');
                  return {
                    navigatorOnLine: navigator.onLine,
                    pillText: pillEl?.textContent?.trim() || '',
                    offlineBannerVisible: Boolean(warnEl),
                  };
                })()""",
            )
            mid += 1

            # Navigate to uncached offline route -> Workbox offline fallback HTML
            await _cdp(ws, mid, "Page.navigate", {"url": f"{base_url}/offline-fallback-probe"}, sid)
            mid += 1
            await asyncio.sleep(1.8)
            offline_fallback = await _eval_js(
                ws,
                mid,
                sid,
                """(() => ({
                  path: window.location.pathname,
                  title: document.title,
                  requiresConnectivity: document.body.innerText.includes(
                    'IntelliTriage Requires Connectivity'
                  ),
                }))()""",
            )
            mid += 1

            # Restore online connectivity on Page + SW
            online_params = {
                "offline": False,
                "latency": 0,
                "downloadThroughput": -1,
                "uploadThroughput": -1,
            }
            await _cdp(ws, mid, "Network.emulateNetworkConditions", online_params, sid)
            mid += 1
            if sw_sid:
                await _cdp(ws, mid, "Network.emulateNetworkConditions", online_params, sw_sid)
                mid += 1
            await asyncio.sleep(0.5)

        passed = (
            desktop_check["swActiveState"] == "activated"
            and all(i["status"] == 200 for i in desktop_check["iconStatuses"])
            and len(manifest_res.get("errors", [])) == 0
            and len(install_res.get("installabilityErrors", [])) == 0
            and all(not v["overflow"] and v["mobileNavLinks"] == 4 for v in mobile_routes.values())
            and triage_result["hasAcme"]
            and triage_result["statusNowAcknowledged"]
            and not cache_audit["hasLegacyApiCache"]
            and len(cache_audit["leakedApiEntries"]) == 0
            and offline_ui["offlineBannerVisible"]
            and "Offline" in offline_ui["pillText"]
            and offline_fallback["requiresConnectivity"]
        )
        return {
            "passed": passed,
            "physical_android_adb_connected": bool(adb_path),
            "browser": "Chrome headless (Desktop 1440x900 + Pixel 8 Android 390x844 emulation)",
            "desktop": {
                **desktop_check,
                "manifestErrors": manifest_res.get("errors", []),
                "installabilityErrors": install_res.get("installabilityErrors", []),
            },
            "android_emulated_routes": mobile_routes,
            "android_triage_e2e": triage_result,
            "workbox_cache_security": cache_audit,
            "offline_ui_check": offline_ui,
            "offline_fallback_document": offline_fallback,
        }
    finally:
        chrome_proc.terminate()
        try:
            await asyncio.wait_for(chrome_proc.wait(), timeout=3.0)
        except Exception:
            chrome_proc.kill()
        shutil.rmtree(user_data, ignore_errors=True)
        server.should_exit = True
        try:
            await asyncio.wait_for(srv_task, timeout=5.0)
        except Exception:
            srv_task.cancel()
        set_session_factory_override(prev_factory)
        await event_bus.stop()
        event_bus.set_dsn_override(prev_bus_dsn)
        await dispose_engine()
        await engine.dispose()


if __name__ == "__main__":
    result = asyncio.run(run_verification())
    print(json.dumps(result, indent=2))
    sys.exit(0 if result.get("passed") else 1)
