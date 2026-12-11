import { registerSW } from "virtual:pwa-register";

import { useUIStore } from "../stores/uiStore";

export function initPwaRegistration() {
  const updateSW = registerSW({
    immediate: true,
    onNeedRefresh() {
      useUIStore.getState().setPwaUpdateAvailable(true, () => updateSW(true));
    },
    onOfflineReady() {
      useUIStore.getState().setPwaOfflineReady(true);
    },
  });
  return updateSW;
}
