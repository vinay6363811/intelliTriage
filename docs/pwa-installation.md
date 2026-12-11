# IntelliTriage Cross-Platform PWA Installation & Push Guide

IntelliTriage is built as a single unified **Progressive Web App (PWA)** backed by FastAPI and PostgreSQL so desktop responders and Android on-call engineers access the exact same real-time incident queue.

---

## 1. Architecture Summary

- **Web App Manifest**: [`frontend/public/manifest.webmanifest`](../frontend/public/manifest.webmanifest) configures canonical `"id": "/"`, `display: "standalone"`, `display_override: ["standalone", "minimal-ui"]`, `start_url: "/incidents"`, `scope: "/"`, `theme_color: "#0f172a"`, `background_color: "#020617"`, PNG icons (`192x192`, `512x512`, `maskable-512.png`), and quick-launch shortcuts (`/incidents?status=triggered`, `/alerts`).
- **Service Worker & Workbox**: [`frontend/src/sw.ts`](../frontend/src/sw.ts) uses `registerType: "prompt"`, safely precaches static frontend assets + [`offline.html`](../frontend/public/offline.html), enforces `NetworkOnly` on `/api/*`, `/health/*`, `/metrics`, non-`GET` requests, cross-origin URLs, and requests containing `Authorization` headers (never caching incident data, alert payloads, organization data, or credentials), validates same-origin paths on notification clicks, and serves `/offline.html` if uncached navigation fails offline.
- **Android Viewport & Safe Areas**: [`frontend/index.html`](../frontend/index.html) (`viewport-fit=cover`, `mobile-web-app-capable`) and [`frontend/src/index.css`](../frontend/src/index.css) enforce `overscroll-behavior-y: contain` plus `env(safe-area-inset-*)` clearance for Android gesture navigation bars and display cutouts.
- **VAPID Web Push**: [`backend/app/services/notification_service.py`](../backend/app/services/notification_service.py) uses `pywebpush` on the backend. Private signing keys (`VAPID_PRIVATE_KEY`) remain strictly on the server; clients receive only `VAPID_PUBLIC_KEY` via `GET /api/v1/push/vapid-public-key`.

---

## 2. PC Installation (Chrome & Edge)

### Local Development / Preview

1. Start FastAPI (`uvicorn app.main:app --port 8000`) and Vite (`npm run dev` on port `5173`, or `npm run build && npm run preview` on port `4173` — service workers + offline cache are easiest to inspect on production `vite preview` or `devOptions.enabled`).
2. Open **Google Chrome** or **Microsoft Edge** at `http://localhost:5173` (or your HTTPS production URL).
3. Sign in to IntelliTriage.
4. Click the **Install Desktop App** button in the bottom-left sidebar, open **Settings -> Install IntelliTriage PWA**, or click the browser's **Install** icon in the address bar (**Menu -> Apps -> Install this site as an app** in Edge).
5. IntelliTriage opens in a **Standalone** window with OS Start Menu / Dock integration and app icon.

### Application Updates

When a new frontend build is deployed:
- The service worker downloads the updated bundle in the background and holds activation until confirmed.
- An interactive **"A newer version of IntelliTriage is available — Update App"** banner appears at the top of the workspace (and in **Settings**).
- Clicking **Update App** sends `SKIP_WAITING` to activate the new version cleanly.

---

## 3. Android Chrome Installation

### Option A — Production HTTPS Website (Recommended for Android Phones)

Android Chrome requires a valid TLS (**HTTPS**) certificate (plus `no-cache, no-store, must-revalidate` on `/sw.js`) to install the PWA via Chrome's WebAPK packager and register Web Push Subscriptions over mobile data or Wi-Fi.

1. Open **Google Chrome** on your Android phone and navigate to your deployed HTTPS production URL (for example `https://app.yourdomain.com`).
2. Sign in to your company's IntelliTriage workspace.
3. Install using either method:
   - Tap Chrome's automatic **Install IntelliTriage** bottom banner or tap **Settings -> Install IntelliTriage PWA** when prompted.
   - Or open Chrome's top-right menu **⋮ -> Add to Home screen -> Install** (on newer Chrome releases it appears directly as **Install app**).
4. Confirm **Install**. Chrome packages the Android WebAPK in the background and adds IntelliTriage to your Android app drawer and home screen with its full icon (supporting adaptive/maskable launcher icons).
5. Launch **IntelliTriage** from the Android home screen or app drawer. It opens in standalone mode (no browser URL bar) directly to `/incidents` (or `/login` until signed in) and connects to the exact same FastAPI + PostgreSQL multi-tenant backend as desktop web users.

### Option B — USB Debugging Against Local Workstation (`localhost` exception)

If you want to verify installation and Web Push against a local machine without deploying TLS:
1. Enable **USB Debugging** on Android and connect via USB.
2. On PC, run:
   ```bash
   adb reverse tcp:5173 tcp:5173
   adb reverse tcp:8000 tcp:8000
   ```
3. On Android Chrome, navigate to `http://localhost:5173`. Chrome treats `localhost` as a secure context, enabling Service Worker installation, `beforeinstallprompt`, and VAPID Push permissions against your local backend & PostgreSQL database.

### Mobile Capabilities & Reconnection

- **Mobile Navigation**: Fixed bottom navigation bar (`Overview`, `Live Alerts`, `Incidents`, `Settings`) plus slide-down drawer for `Analytics`, `Service Health`, `Alert Simulator`, `API Integrations`, and `Users & Access`.
- **Incident Workflow on Android**: Filter by severity/status, open Incident Details (`/incidents/:id`), view `P1`–`P4` severity badges, and tap **Acknowledge**, **Investigate**, or **Resolve**.
- **Network Interruption Recovery**: When connectivity drops, IntelliTriage displays an **Offline** badge + warning banner and disables state mutations / webhook simulation so offline mode never pretends live alerts were processed. When connectivity returns, `useOfflineAndPwa` and `useRealtimeEvents` automatically reconnect the WebSocket and re-sync incident data from PostgreSQL.

---

## 4. Web Push Notification Setup (VAPID)

1. **Generate VAPID Keys on Backend**:
   ```bash
   cd backend
   .venv\Scripts\python.exe -m app.cli generate-vapid
   ```
2. **Configure `.env` (Keep Private Key on Backend Only)**:
   ```env
   VAPID_PUBLIC_KEY=<generated-public-key>
   VAPID_PRIVATE_KEY=<generated-private-key>
   VAPID_SUBJECT=mailto:oncall@yourdomain.com
   ```
   Restart FastAPI after updating `.env`.
3. **Register Device & Preferences**:
   - Open **Settings -> PC & Android Web Push Notifications**.
   - Select default **Minimum Incident Severity** (`P1`–`P4`) and whether resolved notifications should trigger.
   - Click **Enable Push on This Device** and grant browser notification permission.
   - Adjust preferences per registered device at any time (`PATCH /api/v1/push/subscriptions/{id}`).
4. **Duplicate Prevention & Deep Linking**:
   - Outbound pushes record a deterministic `dedup_tag` (`webpush:{incident_id}:{subscription_id}:{event_type}:{severity}`) in `notification_logs` so repeated delivery attempts for the same event are suppressed.
   - Clicking any notification focuses an existing IntelliTriage window or opens a new standalone window directly at `/incidents/<incident_id>`.
5. **Testing**:
   - Click **Test Critical Push** in **Settings** (`POST /api/v1/push/test`) to verify real browser/device notification rendering and incident deep-linking.
