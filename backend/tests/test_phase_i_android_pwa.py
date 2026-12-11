"""Phase I Android PWA manifest, PNG icon, safe-area CSS, and nginx header checks."""

import json
import struct
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_ROOT = REPO_ROOT / "frontend"


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    raw = png_path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG header in {png_path}"
    width, height = struct.unpack(">II", raw[16:24])
    return width, height


def test_android_pwa_manifest_and_png_icons() -> None:
    """Verify Android WebAPK manifest fields, canonical app id, and real PNG icon geometry."""
    manifest_path = FRONTEND_ROOT / "public" / "manifest.webmanifest"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["id"] == "/"
    assert "IntelliTriage" in manifest["name"]
    assert manifest["short_name"] == "IntelliTriage"
    assert manifest["start_url"] == "/incidents"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert "standalone" in manifest.get("display_override", [])
    assert manifest["theme_color"] == "#0f172a"
    assert manifest["background_color"] == "#020617"

    purposes = {(icon["sizes"], icon.get("purpose", "any")) for icon in manifest["icons"]}
    assert ("192x192", "any") in purposes
    assert ("512x512", "any") in purposes
    assert ("512x512", "maskable") in purposes

    for icon in manifest["icons"]:
        icon_file = FRONTEND_ROOT / "public" / icon["src"].lstrip("/")
        assert icon_file.is_file()
        expected_w, expected_h = map(int, icon["sizes"].split("x"))
        assert _read_png_dimensions(icon_file) == (expected_w, expected_h)


def test_android_viewport_meta_safe_areas_and_offline_fallback() -> None:
    """Verify Android viewport-fit=cover, safe-area CSS insets, and honest offline.html."""
    index_html = (FRONTEND_ROOT / "index.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in index_html
    assert '<meta name="mobile-web-app-capable" content="yes" />' in index_html
    assert '<link rel="manifest" href="/manifest.webmanifest" />' in index_html
    assert '<link rel="apple-touch-icon" href="/icons/icon-192.png" />' in index_html

    index_css = (FRONTEND_ROOT / "src" / "index.css").read_text(encoding="utf-8")
    assert "overscroll-behavior-y: contain;" in index_css
    assert "env(safe-area-inset-bottom, 0px)" in index_css
    assert "env(safe-area-inset-left, 0px)" in index_css
    assert "env(safe-area-inset-right, 0px)" in index_css

    offline_html = (FRONTEND_ROOT / "public" / "offline.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in offline_html
    assert "Offline — Backend Unreachable" in offline_html
    assert "never cached locally" in offline_html


def test_nginx_and_sw_headers_support_https_android_pwa_install_and_no_api_cache() -> None:
    """Confirm nginx serves /sw.js without caching and exposes worker-src/manifest-src CSP."""
    nginx_prod = (REPO_ROOT / "infra" / "nginx" / "nginx.prod.conf").read_text(encoding="utf-8")
    assert "location = /sw.js" in nginx_prod
    assert "no-cache, no-store, must-revalidate" in nginx_prod
    assert "location = /manifest.webmanifest" in nginx_prod
    assert "Strict-Transport-Security" in nginx_prod
    assert "worker-src 'self'" in nginx_prod
    assert "manifest-src 'self'" in nginx_prod

    sw_ts = (FRONTEND_ROOT / "src" / "sw.ts").read_text(encoding="utf-8")
    assert 'request.headers.has("authorization")' in sw_ts
    assert "url.origin !== self.location.origin" in sw_ts
    assert "new NetworkOnly()" in sw_ts
    assert 'rawUrl.startsWith("/") && !rawUrl.startsWith("//")' in sw_ts
