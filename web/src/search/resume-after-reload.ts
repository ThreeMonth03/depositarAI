import type { Session } from "../api/endpoints";
import { ApiError, isSessionChanged } from "../api/errors";
import { request } from "../api/http";
import type { TurnLookup, TurnReconciliation } from "../api/turn";
import { decodeReply, readTurnReply } from "../api/turn";
import limits from "../generated/limits";
import type { PublicResume } from "../generated/public-types";
import { isPublicSessionStatus } from "../generated/public-validators.mjs";

// The tab holds only the handle. The server checks ownership, expiry and
// the available versions again before returning any topic or condition.
const key = "depositar.search";

type Handle = { token: string; expiresAt: number; lookup?: TurnLookup };

function isReload() {
  if ("wasDiscarded" in document && document.wasDiscarded === true) return true;
  const navigation = performance.getEntriesByType("navigation")[0];
  return (
    navigation instanceof PerformanceNavigationTiming &&
    (navigation.type === "reload" || navigation.type === "back_forward")
  );
}

export function rememberForReload(saved?: Handle) {
  try {
    if (!saved) {
      sessionStorage.removeItem(key);
      return;
    }
    const { expiresAt, token, lookup } = saved;
    const handle = `${String(expiresAt)}:${token}`;
    const fields = lookup
      ? [handle, lookup.version, lookup.topK, lookup.ids.join(",")]
      : [handle];
    sessionStorage.setItem(key, fields.join(":"));
  } catch {
    // The search still works in memory when the browser blocks storage.
  }
}

function parseLookup(parts: string[]): TurnLookup | undefined {
  if (parts.length !== 3) return undefined;
  const [version, topK, attempts] = parts;
  const ids = attempts.split(",");
  if (!/^(0|[1-9][0-9]{0,2})$/.test(version)) return undefined;
  if (!/^(10|20)$/.test(topK)) return undefined;
  if (ids.length > limits.lookupAttempts) return undefined;
  if (!ids.every((id) => /^[0-9a-f]{32}$/.test(id))) return undefined;
  return { version: Number(version), topK: Number(topK), ids };
}

/** The two-field format still restores searches saved by an older page. */
function takeStored(): Handle | undefined {
  const stored = sessionStorage.getItem(key);
  if (!stored) return undefined;
  const [expires, token, ...parts] = stored.split(":");
  const expiresAt = Number(expires);
  const remaining = expiresAt - Date.now();
  const lookup = parseLookup(parts);
  const isOurs =
    token &&
    Number.isSafeInteger(expiresAt) &&
    remaining <= limits.searchMinutes * 60_000 &&
    (!parts.length || lookup);
  if (!isOurs || remaining <= 0) sessionStorage.removeItem(key);
  return isOurs ? { token, expiresAt, lookup } : undefined;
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

async function recoverReply(saved: Handle, signal: AbortSignal) {
  if (!saved.lookup) return undefined;
  try {
    return await readTurnReply(
      saved.token,
      saved.lookup,
      () => !signal.aborted && Date.now() < saved.expiresAt,
      signal,
    );
  } catch (error) {
    // Another tab advanced the search. Only its current history is usable.
    if (isSessionChanged(error)) return undefined;
    throw error;
  }
}

function restoredReply(
  lookup: TurnLookup | undefined,
  sent: TurnReconciliation | null | undefined,
  session: Session,
  hasHistory: boolean,
) {
  if (!lookup || !sent || !("reply" in sent)) return undefined;
  const reply = decodeReply(sent.reply, {
    ...session,
    version: lookup.version,
  });
  if (hasHistory && session.version !== reply.version) return undefined;
  return { reply, summaryOnRequest: sent.summaryOnRequest };
}

async function readStatus(token: string, signal: AbortSignal) {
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
  return { resume: value.resume, trace: value.trace };
}

function checkVersions({ searches, version, max_turns }: PublicResume) {
  if (
    version > max_turns ||
    searches.some(
      (search, index) =>
        search.version > version ||
        search.version <= (searches[index - 1]?.version ?? 0),
    )
  )
    throw new Error("invalid_session_response");
}

function restoreSession(
  { token, expiresAt, lookup }: Handle,
  sent: TurnReconciliation | undefined,
  started: number,
  { resume, trace }: Awaited<ReturnType<typeof readStatus>>,
) {
  // A first text reply can advance the session without creating a search.
  const status = resume ?? {
    searches: [],
    version: lookup?.version ?? 0,
    max_turns: limits.searchQuestions,
    expires_in: (expiresAt - started) / 1000,
  };
  checkVersions(status);
  const { searches, ...settings } = status;
  const session: Session = { ...settings, token, trace };
  const recovered = restoredReply(lookup, sent, session, !!resume) ?? {
    reply: undefined,
    summaryOnRequest: false,
  };
  if (!resume && !recovered.reply) return null;
  if (recovered.reply) session.version = recovered.reply.version;
  const deadline = Math.min(expiresAt, started + session.expires_in * 1000);
  const earlier = searches.filter(
    (item) => item.version !== recovered.reply?.version,
  );
  return {
    session,
    searches: earlier,
    expiresAt: deadline,
    topK: lookup?.topK,
    ...recovered,
  };
}

export async function resumeSearch(saved: Handle, signal: AbortSignal) {
  const sent = await recoverReply(saved, signal);
  signal.throwIfAborted();
  if (sent === null || saved.expiresAt <= Date.now()) return null;
  const started = Date.now();
  const status = await readStatus(saved.token, signal);
  return restoreSession(saved, sent, started, status);
}
