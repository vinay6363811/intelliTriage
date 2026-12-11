# Capacitor Native Android APK / AAB Packaging Proposal (Deferred / Optional Future Phase)

> [!NOTE]
> This is an **architectural and implementation proposal only**. Per Phase I scope, **no Capacitor packages, `android/` Gradle project, APK, or AAB binaries have been created or built**.

---

## 1. Is Capacitor Appropriate for IntelliTriage?

**Yes — conditionally, only after Web/PWA rollout or when specific native Android requirements arise.**

| Criteria | Installed Android PWA (Current Phase I) | Native Android via Capacitor (Proposed Future Step) |
| :--- | :--- | :--- |
| **Distribution** | Instant install from Chrome on HTTPS production website (WebAPK) | Google Play Store (`AAB`) or enterprise MDM / direct `.apk` sideloading |
| **Code Reuse** | 100% shared React + TypeScript + FastAPI + PostgreSQL | Wraps the exact existing `frontend/dist` Vite build cleanly inside Android WebView |
| **Web Push / Notifications** | Works via standard W3C Web Push (VAPID) in Android Chrome while Chrome push services are active | Requires migrating from Web Push (`navigator.serviceWorker.pushManager`) to **Firebase Cloud Messaging (FCM)** (`@capacitor/push-notifications`) + backend FCM token support if bypassing browser push is desired |
| **Update Speed** | Instant deploy via Nginx + SW `SKIP_WAITING` banner | Requires Play Store / APK release review cycles for native changes |
| **API & Auth Security** | Uses `HttpOnly` refresh cookies (`COOKIE_SAMESITE`) + short-lived in-memory JWT | Must align Android WebView origin (`capacitor://localhost` or HTTPS live server) with backend `CORS_ORIGINS`, `TrustedHostMiddleware`, and third-party cookie / Bearer policies |

**Recommendation:** Use the **Android PWA** first for fast company pilot onboarding. Adopt **Capacitor** when your organization requires Play Store distribution, enterprise MDM APK deployment, custom critical-alert notification channels/sounds on Android, or native biometric unlock.

---

## 2. Proposed File & Folder Layout (Not Yet Created)

Adding Capacitor keeps the existing `frontend/` codebase intact and adds a thin native wrapper:

```text
frontend/
  capacitor.config.ts           # appId, appName, webDir: "dist", server/androidScheme config
  package.json                  # @capacitor/core, @capacitor/cli, @capacitor/android, plugins
  src/
    native/                     # Optional platform detection & push bridge
  android/                      # Generated Android Studio Gradle project (via npx cap add android)
    app/
      build.gradle              # applicationId, minSdk 24+, targetSdk 35, versionCode, signingConfigs
      src/main/
        AndroidManifest.xml     # INTERNET, POST_NOTIFICATIONS (Android 13+), adaptive icons
        res/                    # Launcher mipmaps generated from existing icons/icon-512.png
```

---

## 3. Required Dependencies & Configuration

### npm Packages (`frontend/`)
- Core: `@capacitor/core`, `@capacitor/cli`, `@capacitor/android`
- Recommended Native Plugins:
  - `@capacitor/app` — Android hardware back-button routing and deep-link `appUrlOpen` handling (`/incidents/:id`)
  - `@capacitor/network` — Native OS connectivity events mirroring `useOfflineAndPwaHooks`
  - `@capacitor/status-bar` & `@capacitor/splash-screen` — Match slate dark theme (`#0f172a` / `#020617`)
  - Optional: `@capacitor/push-notifications` — Native Android FCM push channels (`critical_p1` high-priority channel)

### Proposed `capacitor.config.ts` Architecture
- `appId`: `"io.intellitriage.app"` (reverse-DNS unique Play Store identifier)
- `appName`: `"IntelliTriage"`
- `webDir`: `"dist"`
- `server.androidScheme`: `"https"` (serves bundled WebView under `https://localhost` so Origin stays TLS-like, avoiding mixed-content blocks against `https://api.<yourdomain>.com`)
- `plugins.SplashScreen.backgroundColor`: `"#020617"`

### Backend Compatibility Requirements
1. Set `VITE_API_BASE_URL=https://api.<yourdomain>.com/api/v1` at `npm run build` time so the bundled Android WebView hits the production FastAPI API rather than relative `/api/v1`.
2. Add `https://localhost` (Capacitor `androidScheme: "https"`) to backend `CORS_ORIGINS` (or serve from a hosted live URL inside TWA/WebView). Note that `COOKIE_SAMESITE=none` + `COOKIE_SECURE=true` is required if `HttpOnly` refresh cookies cross from `https://localhost` to `https://api.<yourdomain>.com` (already supported via Phase H `COOKIE_SAMESITE` configuration).
3. If native FCM push is adopted instead of Chrome Web Push, add a `device_token` / `fcm` platform dispatch branch in [`backend/app/services/notification_service.py`](../backend/app/services/notification_service.py) alongside existing `pywebpush` logic while preserving tenant isolation and secret redaction.

---

## 4. Android Studio, Build, Signing & Release Workflow (When Approved)

1. **Prerequisites on Developer Workstation:**
   - **Android Studio** (Koala / Ladybug or newer) with Android SDK Platform **API 35**, Build-Tools, and Platform-Tools (`adb`).
   - **JDK 17** or **JDK 21** (bundled with Android Studio).
   - **Node.js 20+**.
2. **Initialize Native Project (`frontend/`):**
   - `npm run build`
   - `npx cap add android`
   - `npx cap sync android`
3. **Android Manifest & Back-Button Setup:**
   - Ensure `AndroidManifest.xml` declares `<uses-permission android:name="android.permission.INTERNET" />` and `<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />`.
   - Disable cleartext HTTP (`android:usesCleartextTraffic="false"`) for production HTTPS enforcement.
   - Hook `@capacitor/app` `backButton` listener in `App.tsx` so Android back navigates React Router history instead of closing the app prematurely.
4. **Signing Keystore Generation (Never Commit to Git):**
   - Generate an upload keystore stored outside the repo (`keytool -genkey -v -keystore intellitriage-upload.jks -keyalg RSA -keysize 2048 -validity 10000 -alias intellitriage`).
   - Exclude `*.jks`, `*.keystore`, and `keystore.properties` in `.gitignore`.
5. **Debug & Release Builds:**
   - Debug APK for physical USB testing: `cd android && ./gradlew assembleDebug` (or run directly from Android Studio onto a connected USB debugging device).
   - Signed Play Store Bundle: `./gradlew bundleRelease` -> produces `android/app/build/outputs/bundle/release/app-release.aab` signed via Play App Signing.

---

## 5. Verification Plan Before Play Store Release

- Verify cold launch, login, token refresh (`HttpOnly` cookie or mobile Bearer token fallback), multi-org workspace switch, WebSocket `wss://` live updates, and hardware back button on physical Android 12–15 devices.
- Verify offline banner activation on Airplane Mode without stale private API leakage.
- Verify release ProGuard / R8 minification, `android:usesCleartextTraffic="false"`, and Play Console pre-launch report checks.
