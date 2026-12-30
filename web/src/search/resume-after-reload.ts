import { decodeReply } from "../api/decode-replies";
import type { Session } from "../api/endpoints";
import { requestSession } from "../api/endpoints";
import { ApiError, isSessionChanged } from "../api/errors";
import type { TurnLookup, TurnReconciliation } from "../api/turn";
import { readTurnReply, throwLookupFailure } from "../api/turn";
import limits from "../generated/limits";
import type {
  PublicResume,
  PublicTurnReply as Reply,
} from "../generated/public-types";
import { isPublicSessionStatus } from "../generated/public-validators.mjs";
import { isResultLimit } from "./result-limits";

// The tab holds only the handle. The server checks ownership, expiry and
// the available versions again before returning any topic or condition.
export const warningMs = limits.searchWarningSeconds * 1000;
const key = "depositar.search";

export type Handle = {
  token: string;
  expiresAt: number;
  lookup?: TurnLookup;
  summary?: "auto" | "manual" | "offered";
};

const lifetime = limits.searchMinutes * 60_000;
// An extension adds to what is left, which is at most the warning time.
export const longestMs = lifetime + warningMs;

// Bound local retention, including all extensions by another tab.
export function checkUntil(expiresAt: number) {
  return expiresAt + lifetime * limits.searchExtensions;
}

function isReload() {
  if (typeof document === "undefined") return false;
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
    const { expiresAt, token, lookup, summary } = saved;
    const handle = `${String(expiresAt)}:${token}`;
    const fields = lookup
      ? [handle, lookup.version, lookup.topK, lookup.ids.join(",")]
      : [handle];
    if (lookup?.protectedAttempt) fields.push("v2");
    if (lookup && summary) fields.push(summary);
    sessionStorage.setItem(key, fields.join(":"));
  } catch {
    // The search still works in memory when the browser blocks storage.
  }
}

function parseLookup(parts: string[]): TurnLookup | undefined {
  const protectedAttempt = parts.at(-1) === "v2";
  if (protectedAttempt) parts.pop();
  if (parts.length !== 3) return undefined;
  const [version, topK, attempts] = parts;
  const ids = attempts.split(",");
  if (!/^(0|[1-9][0-9]{0,2})$/.test(version)) return undefined;
  if (!isResultLimit(topK)) return undefined;
  if (ids.length > limits.lookupAttempts) return undefined;
  if (!ids.every((id) => /^[0-9a-f]{32}$/.test(id))) return undefined;
  return {
    version: Number(version),
    topK: Number(topK),
    ids,
    ...(protectedAttempt ? { protectedAttempt } : {}),
  };
}

function parseAttempt(
  parts: string[],
): Pick<Handle, "summary" | "lookup"> | undefined {
  // Remove after 2027-03-31: older tabs saved an outstanding PATCH count.
  const oldCount = /^\+[0-9]+$/.test(String(parts.at(-1)))
    ? Number(parts.pop())
    : undefined;
  if (oldCount !== undefined && oldCount >= limits.searchExtensions)
    return undefined;
  if (!parts.length) return {};
  const flag = parts.at(-1);
  const summary =
    flag === "auto" || flag === "manual" || flag === "offered"
      ? flag
      : undefined;
  if (summary) parts.pop();
  const lookup = parseLookup(parts);
  if (!lookup) return undefined;
  return { lookup, summary };
}

/** Without a question on its way, a handle has only its time and token. */
function takeStored(resuming: boolean): Handle | undefined {
  const stored = sessionStorage.getItem(key);
  if (!stored) return undefined;
  const [expires, token, ...parts] = stored.split(":");
  const expiresAt = Number(expires);
  const now = Date.now();
  const remaining = expiresAt - now;
  const attempt = parseAttempt(parts);
  const saved = { token, expiresAt, ...attempt };
  const valid =
    /^[A-Za-z0-9_-]+$/.test(token) &&
    /^[0-9]+$/.test(expires) &&
    Number.isSafeInteger(expiresAt) &&
    attempt;
  if (!valid || remaining <= 0 || remaining > longestMs)
    sessionStorage.removeItem(key);
  // A clock change can make either local bound wrong. Only the server
  // can authorize reuse, even when the tab has already discarded the key.
  return valid && resuming ? saved : undefined;
}

export function readReload(returning = false): Handle | undefined {
  try {
    return takeStored(
      typeof location !== "undefined" &&
        location.pathname === "/" &&
        (returning || isReload()),
    );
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
      () => !signal.aborted,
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
  const reply = decodeReply(
    sent.reply,
    {
      ...session,
      version: lookup.version,
    },
    sent.requestId,
  );
  if (hasHistory && session.version !== reply.version) return undefined;
  // Withdrawal can clear the history without advancing the turn.
  reply.trace = session.trace;
  if (session.trace && session.trace.deletion_status !== "none") {
    delete reply.search_versions;
    delete reply.result.earlier_search_version;
    delete reply.result.count_version;
  }
  return { reply, summaryOnRequest: sent.summaryOnRequest };
}

async function readStatus(token: string, signal: AbortSignal) {
  const started = Date.now();
  const value = await requestSession(signal, undefined, token);
  if (!isPublicSessionStatus(value) || !value.trace || value.status)
    throw new Error("invalid_session_response");
  const { resume, trace } = value;
  if (!resume) return { trace };
  checkVersions(resume);
  const remaining = Math.floor(resume.expires_in * 1000);
  if (remaining > longestMs) throw new Error("invalid_session_response");
  return { resume, trace, expiresAt: started + remaining };
}

/** A lost answer can also have changed which searches the site keeps. */
export async function withSearches(
  sent: TurnReconciliation | null,
  token: string,
  signal: AbortSignal,
): Promise<TurnReconciliation | null> {
  if (!sent || !("committedVersion" in sent)) return sent;
  try {
    const { resume } = await readStatus(token, signal);
    // Another tab can go on with the search before this read.
    if (resume && resume.version !== sent.committedVersion)
      throw new ApiError(409, "session_changed");
    return { ...sent, searches: resume?.searches };
  } catch (error) {
    return throwLookupFailure(error, error);
  }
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

function canRestore(
  resume: PublicResume | undefined,
  reply: unknown,
  lookup?: TurnLookup,
  sent?: TurnReconciliation,
) {
  if (resume || reply) return true;
  // A first attempt can fail before the server has a version to resume.
  return lookup?.version === 0 && sent && "uncommitted" in sent;
}

/** Only a list repeats a saved search. A help reply has the same version. */
function withoutShown(searches: PublicResume["searches"], reply?: Reply) {
  if (!reply?.result.search) return searches;
  return searches.filter(({ version }) => version !== reply.version);
}

function restoreSession(
  { token, expiresAt, lookup, summary }: Handle,
  sent: TurnReconciliation | undefined,
  {
    resume,
    trace,
    expiresAt: deadline,
  }: Awaited<ReturnType<typeof readStatus>>,
) {
  // Before its first answer, a search has only its trace. An older server also
  // sends no more for a first text reply. The original deadline stays.
  const status = resume ?? {
    searches: [],
    version: lookup?.version ?? 0,
    max_turns: limits.searchQuestions,
    expires_in: (expiresAt - Date.now()) / 1000,
  };
  const { searches, extensions, ...settings } = status;
  const session: Session = { ...settings, token, trace };
  const recovered = restoredReply(lookup, sent, session, !!resume) ?? {
    reply: undefined,
    summaryOnRequest: false,
  };

  const { reply } = recovered;
  if (!canRestore(resume, reply, lookup, sent)) return null;
  if (reply) session.version = reply.version;
  return {
    session,
    searches: withoutShown(searches, reply),
    extensions,
    expiresAt: deadline ?? expiresAt,
    sent,
    topK: lookup?.topK,
    summary,
    ...recovered,
    summaryOnRequest: summary === "offered" || recovered.summaryOnRequest,
  };
}

export type ResumedSearch = NonNullable<
  Awaited<ReturnType<typeof resumeSearch>>
>;

export async function resumeSearch(saved: Handle, signal: AbortSignal) {
  signal.throwIfAborted();
  const sent = await recoverReply(saved, signal);
  signal.throwIfAborted();
  if (sent === null) return null;
  // A turn or an extension can commit during the lookup.
  const status = await readStatus(saved.token, signal);
  signal.throwIfAborted();
  if ((status.expiresAt ?? saved.expiresAt) <= Date.now()) return null;
  return restoreSession(saved, sent, status);
}
