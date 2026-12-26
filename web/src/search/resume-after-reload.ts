import type { Session } from "../api/endpoints";
import { ApiError } from "../api/errors";
import { request } from "../api/http";
import limits from "../generated/limits";
import { isPublicSessionStatus } from "../generated/public-validators.mjs";

// The tab holds only the handle. The server checks ownership, expiry and
// the available versions again before returning any topic or condition.
const key = "depositar.search";

type Handle = { token: string; expiresAt: number };

function isReload() {
  if ("wasDiscarded" in document && document.wasDiscarded === true) return true;
  const navigation = performance.getEntriesByType("navigation")[0];
  return (
    navigation instanceof PerformanceNavigationTiming &&
    navigation.type === "reload"
  );
}

export function rememberForReload(saved?: Handle) {
  try {
    if (saved)
      sessionStorage.setItem(key, `${String(saved.expiresAt)}:${saved.token}`);
    else sessionStorage.removeItem(key);
  } catch {
    // The search still works in memory when the browser blocks storage.
  }
}

/** The tab's handle. One that has expired, or isn't ours, leaves the tab. */
function takeStored(): Handle | undefined {
  const stored = sessionStorage.getItem(key);
  if (!stored) return undefined;
  const [expires, token] = stored.split(":");
  const expiresAt = Number(expires);
  const remaining = expiresAt - Date.now();
  const isOurs = token && remaining <= limits.searchMinutes * 60_000;
  if (!isOurs || remaining <= 0) sessionStorage.removeItem(key);
  return isOurs ? { token, expiresAt } : undefined;
}

export function readReload(returning = false): Handle | undefined {
  try {
    const saved = takeStored();
    // The page says that an expired search is no longer kept.
    if (location.pathname === "/" && (returning || isReload())) return saved;
  } catch {
    // No session can be resumed without the tab's handle.
  }
  return undefined;
}

export function searchEnded(error: unknown) {
  return (
    error instanceof ApiError &&
    ((error.status === 410 && error.code === "session_expired") ||
      (error.status === 401 && error.code === "session_required"))
  );
}

export async function resumeSearch(saved: Handle, signal: AbortSignal) {
  const { token, expiresAt } = saved;
  const started = Date.now();
  const value = await request<unknown>(
    "/api/session",
    undefined,
    token,
    "GET",
    10_000,
    signal,
  );
  if (!isPublicSessionStatus(value) || !value.trace || value.status)
    throw new Error("invalid_session_response");
  if (!value.resume) return null;
  const { searches, ...settings } = value.resume;
  if (
    settings.version > settings.max_turns ||
    searches.some(
      (search, index) =>
        search.version > settings.version ||
        search.version <= (searches[index - 1]?.version ?? 0),
    )
  )
    throw new Error("invalid_session_response");
  const session: Session = { ...settings, token, trace: value.trace };
  const deadline = Math.min(expiresAt, started + session.expires_in * 1000);
  return { session, searches, expiresAt: deadline };
}
