import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useUIStore } from "../stores/uiStore";

export interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

export function useOfflineAndPwaHooks() {
  const queryClient = useQueryClient();
  const setOffline = useUIStore((s) => s.setOffline);
  const triggerWsReconnect = useUIStore((s) => s.triggerWsReconnect);
  const isOffline = useUIStore((s) => s.isOffline);
  const pwaUpdateAvailable = useUIStore((s) => s.pwaUpdateAvailable);
  const pwaOfflineReady = useUIStore((s) => s.pwaOfflineReady);
  const applyPwaUpdate = useUIStore((s) => s.applyPwaUpdate);
  const dismissPwaUpdate = useUIStore((s) => s.dismissPwaUpdate);

  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [installDismissed, setInstallDismissed] = useState(false);
  const [isInstalled, setIsInstalled] = useState(
    () =>
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(display-mode: standalone)").matches,
  );

  useEffect(() => {
    setOffline(!navigator.onLine);

    const onOnline = () => {
      setOffline(false);
      const status = useUIStore.getState().wsStatus;
      if (status !== "connected" && status !== "connecting") {
        triggerWsReconnect();
      }
      void queryClient.invalidateQueries();
    };
    const onOffline = () => setOffline(true);
    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setInstallPrompt(e as BeforeInstallPromptEvent);
      setInstallDismissed(false);
    };
    const onAppInstalled = () => {
      setIsInstalled(true);
      setInstallPrompt(null);
    };

    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    window.addEventListener("appinstalled", onAppInstalled);

    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("beforeinstallprompt", onBeforeInstall);
      window.removeEventListener("appinstalled", onAppInstalled);
    };
  }, [queryClient, setOffline, triggerWsReconnect]);

  const promptInstall = async () => {
    if (!installPrompt) return;
    await installPrompt.prompt();
    const choice = await installPrompt.userChoice;
    if (choice.outcome === "accepted") {
      setInstallPrompt(null);
    }
  };

  return {
    canInstall: Boolean(installPrompt) && !isInstalled && !installDismissed,
    hasDeferredPrompt: Boolean(installPrompt) && !isInstalled,
    isInstalled,
    isOffline,
    pwaUpdateAvailable,
    pwaOfflineReady,
    promptInstall,
    dismissInstallPrompt: () => setInstallDismissed(true),
    applyPwaUpdate,
    dismissPwaUpdate,
  };
}
