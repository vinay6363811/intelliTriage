/// <reference lib="webworker" />

import { clientsClaim } from "workbox-core";
import { cleanupOutdatedCaches, matchPrecache, precacheAndRoute } from "workbox-precaching";
import { NavigationRoute, registerRoute, setCatchHandler } from "workbox-routing";
import { NetworkFirst, NetworkOnly } from "workbox-strategies";

declare let self: ServiceWorkerGlobalScope;

// Listen for interactive user confirmation from the update notification banner
self.addEventListener("message", (event) => {
  if (event.data && (event.data as { type?: string }).type === "SKIP_WAITING") {
    void self.skipWaiting();
  }
});

clientsClaim();
cleanupOutdatedCaches();
precacheAndRoute(self.__WB_MANIFEST);

// Purge any legacy API read cache on service-worker activation so sensitive data never lingers
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.delete("intellitriage-api-reads"));
});

// Navigation requests: network first for app shell HTML only (never cache API/health/metrics)
const navigationHandler = new NetworkFirst({
  cacheName: "intellitriage-navigations",
  networkTimeoutSeconds: 3,
});
registerRoute(
  new NavigationRoute(navigationHandler, {
    denylist: [/^\/api\//, /^\/health\//, /^\/metrics/],
  }),
);

// Never cache API endpoints, auth tokens, health probes, metrics, cross-origin backends, or non-GET requests
registerRoute(
  ({ url, request }) =>
    request.method !== "GET" ||
    request.headers.has("authorization") ||
    url.origin !== self.location.origin ||
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/health/") ||
    url.pathname.startsWith("/metrics"),
  new NetworkOnly(),
);

setCatchHandler(async ({ request }) => {
  if (request.destination === "document" || request.mode === "navigate") {
    const offlineFallback = await matchPrecache("/offline.html");
    if (offlineFallback) return offlineFallback;
    const cachedShell = await matchPrecache("/index.html");
    if (cachedShell) return cachedShell;
  }
  return Response.error();
});

interface PushPayload {
  title?: string;
  body?: string;
  incident_id?: string | null;
  severity?: string;
  url?: string;
  tag?: string;
}

self.addEventListener("push", (event) => {
  if (!event.data) return;
  let data: PushPayload = {};
  try {
    data = event.data.json() as PushPayload;
  } catch {
    data = { title: "IntelliTriage Alert", body: event.data.text() };
  }

  const title = data.title || "IntelliTriage Incident";
  const isCritical = data.severity === "P1";

  const options: NotificationOptions & {
    vibrate?: number[];
    actions?: Array<{ action: string; title: string }>;
  } = {
    body: data.body || "Tap to open live incident triage.",
    icon: "/icons/icon-192.png",
    badge: "/icons/icon-192.png",
    tag: data.tag || "intellitriage-alert",
    requireInteraction: isCritical,
    vibrate: isCritical ? [250, 100, 250, 100, 300] : [150, 80, 150],
    data: {
      url: data.url || (data.incident_id ? `/incidents/${data.incident_id}` : "/incidents"),
      incidentId: data.incident_id ?? null,
    },
    actions: [{ action: "inspect", title: "Open Incident" }],
  };

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const notifData = (event.notification.data ?? {}) as { url?: string; incidentId?: string | null };
  const rawUrl =
    notifData.url || (notifData.incidentId ? `/incidents/${notifData.incidentId}` : "/incidents");
  const targetUrl = rawUrl.startsWith("/") && !rawUrl.startsWith("//") ? rawUrl : "/incidents";

  event.waitUntil(
    (async () => {
      const windowClients = await self.clients.matchAll({
        type: "window",
        includeUncontrolled: true,
      });
      for (const client of windowClients) {
        if ("focus" in client && client.url.startsWith(self.location.origin)) {
          await client.navigate(targetUrl);
          return client.focus();
        }
      }
      return self.clients.openWindow(targetUrl);
    })(),
  );
});
