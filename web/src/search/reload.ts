import type { Session } from "../api/endpoints";
import { request } from "../api/http";
import { isPublicSessionStatus } from "../generated/public-validators.mjs";

// The tab holds only the handle. The server checks ownership, expiry and
// the available versions again before returning any topic or condition.
const key = "depositar.search";

export function rememberForReload(session: Session | null, expires: number) {
  try {
    if (session && expires > Date.now())
      sessionStorage.setItem(key, `${String(expires)}:${session.token}`);
    else sessionStorage.removeItem(key);
  } catch {
    // The search still works in memory when the browser blocks storage.
  }
}

export function takeReloadToken() {
  try {
    const stored = sessionStorage.getItem(key);
    sessionStorage.removeItem(key);
    if (!stored || location.pathname !== "/") return undefined;
    const navigation = performance.getEntriesByType("navigation")[0];
    if (
      !(navigation instanceof PerformanceNavigationTiming) ||
      navigation.type !== "reload"
    )
      return undefined;
    const [expires, token] = stored.split(":");
    if (Number(expires) > Date.now()) return token;
  } catch {
    // No session can be resumed without the tab's handle.
  }
  return undefined;
}

export async function resumeSearch(token: string, signal: AbortSignal) {
  const started = Date.now();
  const value = await request<unknown>(
    "/api/session",
    undefined,
    token,
    "GET",
    10_000,
    signal,
  );
  if (!isPublicSessionStatus(value) || !value.resume || !value.trace)
    throw new Error("invalid_session_response");
  const { searches, ...settings } = value.resume;
  const session: Session = { ...settings, token, trace: value.trace };
  return { session, searches, started };
}
