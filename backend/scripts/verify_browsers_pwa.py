"""Headless Chromium (Chrome & Edge) CDP verification for PWA & responsive layouts."""

import asyncio
import functools
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import websockets

DIST_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"
CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def send_error(self, code, message=None, explain=None):
        # Mirror SPA fallback for client routes (e.g. /login, /incidents)
        if code == 404 and not self.path.startswith("/api/"):
            index_file = Path(self.directory) / "index.html"
            if index_file.exists():
                content = index_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
        super().send_error(code, message, explain)


async def _cdp_call(
    ws,
    msg_id: int,
    method: str,
    params: dict | None = None,
    session_id: str | None = None,
) -> dict:
    req: dict = {"id": msg_id, "method": method, "params": params or {}}
    if session_id:
        req["sessionId"] = session_id
    await ws.send(json.dumps(req))
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        msg = json.loads(raw)
        if msg.get("id") == msg_id:
            if "error" in msg:
                raise RuntimeError(f"CDP {method} error: {msg['error']}")
            return msg.get("result", {})


async def _audit_browser(browser_name: str, exe_path: str, base_url: str) -> dict:
    if not Path(exe_path).exists():
        return {"browser": browser_name, "available": False, "passed": False}

    user_data = tempfile.mkdtemp(prefix=f"it_cdp_{browser_name.lower()}_")
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
    }
    proc = subprocess.Popen(
        [
            exe_path,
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
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=clean_env,
    )

    debug_port = None
    browser_ws_path = None
    active_port_file = Path(user_data) / "DevToolsActivePort"
    for _ in range(50):
        if active_port_file.exists():
            lines = active_port_file.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2 and lines[0].strip().isdigit():
                debug_port = int(lines[0].strip())
                browser_ws_path = lines[1].strip()
                break
        await asyncio.sleep(0.15)

    try:
        if debug_port is None or not browser_ws_path:
            raise RuntimeError("DevToolsActivePort file not created")

        ws_url = f"ws://127.0.0.1:{debug_port}{browser_ws_path}"
        async with websockets.connect(
            ws_url,
            max_size=4 * 1024 * 1024,
            proxy=None,
        ) as ws:
            mid = 1
            targets_res = await _cdp_call(ws, mid, "Target.getTargets")
            mid += 1
            existing_page = next(
                (t for t in targets_res.get("targetInfos", []) if t.get("type") == "page"),
                None,
            )
            if existing_page is not None:
                target_id = existing_page["targetId"]
            else:
                created = await _cdp_call(ws, mid, "Target.createTarget", {"url": "about:blank"})
                mid += 1
                target_id = created["targetId"]
            attached = await _cdp_call(
                ws,
                mid,
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
            )
            mid += 1
            sid = attached["sessionId"]

            await _cdp_call(ws, mid, "Page.enable", session_id=sid)
            mid += 1
            await _cdp_call(ws, mid, "Runtime.enable", session_id=sid)
            mid += 1
            await _cdp_call(ws, mid, "Network.enable", session_id=sid)
            mid += 1

            # 1. Desktop Viewport 1440x900
            await _cdp_call(
                ws,
                mid,
                "Emulation.setDeviceMetricsOverride",
                {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
                session_id=sid,
            )
            mid += 1
            await _cdp_call(ws, mid, "Page.navigate", {"url": f"{base_url}/login"}, session_id=sid)
            mid += 1
            await asyncio.sleep(2.2)

            desktop_eval = await _cdp_call(
                ws,
                mid,
                "Runtime.evaluate",
                {
                    "returnByValue": True,
                    "awaitPromise": True,
                    "expression": """(async () => {
                      const title = document.title;
                      const bodyLen = document.body.innerText.trim().length;
                      const overflow = document.documentElement.scrollWidth > window.innerWidth;
                      const manifestLink = document.querySelector('link[rel="manifest"]')?.getAttribute('href');
                      const swRegs = 'serviceWorker' in navigator ? (await navigator.serviceWorker.getRegistrations()).length : -1;
                      const mRes = await fetch('/manifest.webmanifest');
                      const mJson = await mRes.json();
                      return { title, bodyLen, overflow, manifestLink, swRegs, display: mJson.display, iconsCount: mJson.icons.length };
                    })()""",
                },
                session_id=sid,
            )
            mid += 1
            desktop_data = desktop_eval["result"]["value"]

            manifest_cdp = await _cdp_call(ws, mid, "Page.getAppManifest", session_id=sid)
            mid += 1
            try:
                install_cdp = await _cdp_call(
                    ws, mid, "Page.getInstallabilityErrors", session_id=sid
                )
                mid += 1
                installability_errors = install_cdp.get("installabilityErrors", [])
            except Exception as cdp_err:
                installability_errors = [{"errorId": f"cdp_unavailable:{cdp_err}"}]

            desktop_data["manifestUrl"] = manifest_cdp.get("url")
            desktop_data["manifestParseErrors"] = manifest_cdp.get("errors", [])
            desktop_data["installabilityErrors"] = installability_errors

            # 2. Android Chrome Mobile Viewport Emulation (390x844, touch enabled)
            await _cdp_call(
                ws,
                mid,
                "Emulation.setUserAgentOverride",
                {
                    "userAgent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
                },
                session_id=sid,
            )
            mid += 1
            await _cdp_call(
                ws,
                mid,
                "Emulation.setDeviceMetricsOverride",
                {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True},
                session_id=sid,
            )
            mid += 1
            await _cdp_call(ws, mid, "Page.reload", {"ignoreCache": False}, session_id=sid)
            mid += 1
            await asyncio.sleep(1.5)

            mobile_eval = await _cdp_call(
                ws,
                mid,
                "Runtime.evaluate",
                {
                    "returnByValue": True,
                    "awaitPromise": True,
                    "expression": """(async () => {
                      const mobileOverflow = document.documentElement.scrollWidth > window.innerWidth;
                      const mobileHasHeading = document.body.innerText.includes('IntelliTriage');
                      const offRes = await fetch('/offline.html');
                      const offText = await offRes.text();
                      return { mobileOverflow, mobileHasHeading, offlinePageStatus: offRes.status, offlineHasText: offText.includes('Offline') };
                    })()""",
                },
                session_id=sid,
            )
            mid += 1
            mobile_data = mobile_eval["result"]["value"]

            # 3. Verify Offline Service Worker fallback when browser emulates offline network
            await _cdp_call(
                ws,
                mid,
                "Network.emulateNetworkConditions",
                {"offline": True, "latency": 0, "downloadThroughput": 0, "uploadThroughput": 0},
                session_id=sid,
            )
            mid += 1
            await _cdp_call(ws, mid, "Page.reload", {"ignoreCache": False}, session_id=sid)
            mid += 1
            await asyncio.sleep(1.5)
            offline_eval = await _cdp_call(
                ws,
                mid,
                "Runtime.evaluate",
                {
                    "returnByValue": True,
                    "awaitPromise": True,
                    "expression": "({ navigatorOnLine: navigator.onLine, renderedOfflineBody: document.body.innerText.trim().length > 0 })",
                },
                session_id=sid,
            )
            offline_data = offline_eval["result"]["value"]

            passed = (
                desktop_data["bodyLen"] > 20
                and not desktop_data["overflow"]
                and desktop_data["swRegs"] >= 1
                and desktop_data["display"] == "standalone"
                and not desktop_data["manifestParseErrors"]
                and len(desktop_data["installabilityErrors"]) == 0
                and not mobile_data["mobileOverflow"]
                and mobile_data["mobileHasHeading"]
                and mobile_data["offlinePageStatus"] == 200
                and offline_data["renderedOfflineBody"]
            )
            return {
                "browser": browser_name,
                "available": True,
                "passed": passed,
                "desktop": desktop_data,
                "mobile_emulated": mobile_data,
                "offline_sw": offline_data,
            }
    except Exception as exc:
        return {
            "browser": browser_name,
            "available": True,
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        shutil.rmtree(user_data, ignore_errors=True)


async def main() -> None:
    if not DIST_DIR.exists():
        print("frontend/dist missing; run npm run build first", file=sys.stderr)
        sys.exit(1)

    handler = functools.partial(_QuietHandler, directory=str(DIST_DIR))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    base_url = f"http://localhost:{port}"  # localhost treated as Secure Context for SW/PWA
    try:
        results = []
        for name, exe in [("Desktop Chrome", CHROME_PATH), ("Desktop Edge", EDGE_PATH)]:
            res = await _audit_browser(name, exe, base_url)
            results.append(res)
            print(json.dumps(res, indent=2))
        if not all(r["passed"] for r in results if r["available"]):
            sys.exit(1)
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    asyncio.run(main())
