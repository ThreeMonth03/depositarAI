import { loadEnglish } from "./locale";

export const loadMap = () => import("./map-canvas");

/**
 * Load now what this page may need later. The next release takes its files
 * away, but not what is already in the page.
 */
export function loadLaterParts() {
  const load = () => void Promise.allSettled([loadMap(), loadEnglish()]);
  // Safari has no idle callback.
  if ("requestIdleCallback" in globalThis) requestIdleCallback(load);
  else setTimeout(load, 1000);
}
