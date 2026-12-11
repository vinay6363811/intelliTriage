import { useCallback, useEffect, useState } from "react";

import {
  deletePushSubscription,
  fetchVapidPublicKey,
  registerPushSubscription,
} from "../api/operations";
import type { IncidentSeverity } from "../types/api";

function urlBase64ToUint8Array(base64String: string): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = window.atob(base64);
  const buffer = new ArrayBuffer(rawData.length);
  const outputArray = new Uint8Array(buffer);
  for (let i = 0; i < rawData.length; ++i) {
    outputArray[i] = rawData.charCodeAt(i);
  }
  return outputArray;
}

function detectPlatform(): "android_pwa" | "desktop_pwa" | "web" {
  const isStandalone =
    (typeof window.matchMedia === "function" &&
      window.matchMedia("(display-mode: standalone)").matches) ||
    (window.navigator as unknown as { standalone?: boolean }).standalone === true;
  const isAndroid = /Android/i.test(navigator.userAgent);
  if (isStandalone && isAndroid) return "android_pwa";
  if (isStandalone) return "desktop_pwa";
  return "web";
}

export function usePushNotifications() {
  const isSupported =
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window;

  const [permission, setPermission] = useState<NotificationPermission>(
    isSupported ? Notification.permission : "denied",
  );
  const [vapidEnabled, setVapidEnabled] = useState(false);
  const [isSubscribing, setIsSubscribing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void fetchVapidPublicKey()
      .then((res) => setVapidEnabled(res.enabled))
      .catch(() => setVapidEnabled(false));
  }, []);

  const subscribeDevice = useCallback(
    async (prefs?: {
      min_severity?: IncidentSeverity;
      notify_on_resolved?: boolean;
    }): Promise<boolean> => {
      if (!isSupported) {
        setError("Push notifications are not supported in this browser.");
        return false;
      }
      setIsSubscribing(true);
      setError(null);
      try {
        const perm = await Notification.requestPermission();
        setPermission(perm);
        if (perm !== "granted") {
          setError("Notification permission was not granted.");
          return false;
        }

        const vapid = await fetchVapidPublicKey();
        if (!vapid.enabled || !vapid.public_key) {
          setError(
            "Backend VAPID keys are not configured yet (run `python -m app.cli generate-vapid`).",
          );
          return false;
        }

        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(vapid.public_key),
        });
        const json = sub.toJSON();
        if (!json.endpoint || !json.keys?.p256dh || !json.keys?.auth) {
          throw new Error("Incomplete PushSubscription keys from browser");
        }
        await registerPushSubscription({
          endpoint: json.endpoint,
          keys: { p256dh: json.keys.p256dh, auth: json.keys.auth },
          platform: detectPlatform(),
          min_severity: prefs?.min_severity ?? "P2",
          notify_on_resolved: prefs?.notify_on_resolved ?? false,
        });
        return true;
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to subscribe device");
        return false;
      } finally {
        setIsSubscribing(false);
      }
    },
    [isSupported],
  );

  const unsubscribeDevice = useCallback(
    async (subscriptionId: string, endpoint?: string): Promise<boolean> => {
      setError(null);
      try {
        await deletePushSubscription(subscriptionId);
        if (isSupported && "serviceWorker" in navigator) {
          try {
            const reg = await navigator.serviceWorker.ready;
            const existing = await reg.pushManager.getSubscription();
            if (existing && (!endpoint || existing.endpoint === endpoint)) {
              await existing.unsubscribe();
            }
          } catch {
            // Browser PushManager cleanup is best-effort after backend deactivation.
          }
        }
        return true;
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to unsubscribe device");
        return false;
      }
    },
    [isSupported],
  );

  return {
    isSupported,
    permission,
    vapidEnabled,
    isSubscribing,
    error,
    subscribeDevice,
    unsubscribeDevice,
  };
}
