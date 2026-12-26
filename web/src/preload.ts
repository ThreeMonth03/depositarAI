import { loadEnglish } from "./locale";

export const loadMap = () => import("./map-canvas");

type NetworkNavigator = Navigator & { connection?: { saveData?: boolean } };

/**
 * Keep the map and English texts across a release. On Save-Data, load them
 * only on request. If the old map is gone, counties and coordinates still work.
 */
export function loadLaterParts() {
  if ((navigator as NetworkNavigator).connection?.saveData) return;
  const load = () => void Promise.allSettled([loadMap(), loadEnglish()]);
  // Safari has no idle callback.
  if ("requestIdleCallback" in globalThis) requestIdleCallback(load);
  else setTimeout(load, 1000);
}
