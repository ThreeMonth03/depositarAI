import limits from "../generated/limits";
import type {
  PublicConditionIds,
  PublicSavedSearch,
  PublicTraceStatus as TraceStatus,
} from "../generated/public-types";
import {
  isPublicCommittedTurn,
  isPublicSession,
  isPublicSessionStatus,
} from "../generated/public-validators.mjs";
import { getLocale } from "../locale";
import {
  busyRetryAfter,
  type BusyWait,
  recoveryDelay,
  retryWhileBusy,
  wait,
  type Waiting,
  withJitter,
} from "./busy-retry";
import { consentVersion, requestSession, type Session } from "./endpoints";
import {
  ApiError,
  InvalidTurnResponse,
  isAttemptCapacity,
  isRecord,
  UnconfirmedTurn,
} from "./errors";
import { currentPage, fetchApi, REQUEST_TIMEOUT_MS, requestId } from "./http";

export type ConditionGroup = keyof PublicConditionIds;
type CatalogGroup = Exclude<
  ConditionGroup,
  "time" | "place" | `${"formats" | "extensions"}_${"include" | "exclude"}`
>;

export type ConditionValue =
  | { group: "place"; area: string }
  | {
      group: "time";
      start_year: number | null;
      end_year: number | null;
      period?: { start: string | null; end: string | null };
    }
  | { group: "formats_include"; mode: "any" | "all"; values: string[] }
  | { group: "formats_exclude" | CatalogGroup; values: string[] };

export type ConditionEdit =
  | { op: "remove"; id: string }
  | { op: "update"; id: string; value: ConditionValue }
  | {
      op: "add";
      value:
        ConditionValue | { group: "place_choice"; name: string; code: string };
    }
  | { op: "topic_only" }
  | { op: "repeat" }
  | { op: "restore"; version: number };

export type TurnSubmission = (
  | { query: string; search_anyway?: string; agent?: string }
  | { edit: ConditionEdit }
) & {
  top_k: number;
  timezone?: string;
  version: number;
  attempt: string;
  /** The website has no place left to protect it. */
  unprotected?: boolean;
  /** Attempts of this question that got lost, and can still arrive. */
  earlier?: string[];
};

type TurnResponse = {
  reply: unknown;
  summaryOnRequest: boolean;
  requestId?: string;
  /** Leads to the log of the search. A lookup of its reply has another ID. */
  turnId?: string;
};
export type UncommittedTurn = {
  uncommitted: "failed" | "not_admitted" | "unknown";
  requestId?: string;
  trace?: TraceStatus;
};
export type TurnReconciliation =
  | TurnResponse
  | { committedVersion: number; searches?: PublicSavedSearch[] }
  | UncommittedTurn;
type ReconcileTurn = (
  timeoutMs: number,
  turnFailure?: unknown,
) => Promise<TurnReconciliation>;

export function newTurnAttempt(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export type TurnWait = BusyWait | { kind: "reconnect" | "recover" };

async function readTurn(response: Response): Promise<TurnResponse> {
  const id = requestId(response);
  const reply: unknown = await response.json().catch((error: unknown) => {
    // Let decodeReply report unreadable JSON with the same request reference.
    if (error instanceof SyntaxError) return null;
    throw error;
  });
  return {
    reply,
    ...(id ? { requestId: id } : {}),
    summaryOnRequest: response.headers.get("X-Search-Summary") === "manual",
  };
}

function failedLookup(reply: unknown): UncommittedTurn | undefined {
  if (!isRecord(reply) || reply.status !== "failed") return undefined;
  const failed: UncommittedTurn = { uncommitted: "failed" };
  if (Object.keys(reply).length === 1) return failed;
  if (isPublicSessionStatus(reply))
    return { ...failed, trace: reply.trace ?? undefined };
  return undefined;
}

async function readReconciliation(
  response: Response,
  version: number,
  protectedAttempt: boolean,
): Promise<TurnReconciliation> {
  if (response.status === 204) {
    // The website knows only of a protected attempt that it never arrived.
    const neverAdmitted =
      protectedAttempt &&
      response.headers.get("X-Search-Turn-Status") === "not_admitted";
    return {
      uncommitted: neverAdmitted ? "not_admitted" : "unknown",
    };
  }
  const turn = await readTurn(response);
  const failed = failedLookup(turn.reply);
  if (failed) return { ...failed, requestId: turn.requestId };
  if (isPublicCommittedTurn(turn.reply)) {
    if (turn.reply.version !== version + 1)
      throw new InvalidTurnResponse(turn.requestId);
    return { committedVersion: turn.reply.version };
  }
  return turn;
}

function mayHaveCommitted(error: unknown): boolean {
  return (
    !(error instanceof ApiError) ||
    isLookupInterruption(error) ||
    error.code === "attempt_failed" ||
    error.code === "session_busy" ||
    error.code === "session_changed"
  );
}

function isSwitchFailure(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  return (
    error instanceof ApiError &&
    // The store can fail before the search and after it.
    (error.code === "session_store_unavailable" ||
      (error.status === 502 &&
        (!error.hasErrorCode || error.code === "bad_gateway")) ||
      (error.status === 503 && !error.hasErrorCode))
  );
}

function isLookupInterruption(error: unknown): boolean {
  return (
    isSwitchFailure(error) ||
    (error instanceof DOMException && error.name === "TimeoutError") ||
    (error instanceof ApiError &&
      error.status === 504 &&
      (!error.hasErrorCode || error.code === "gateway_timeout"))
  );
}

/** The site can't be reached now, so nothing is known about the search. */
function isEntryLost(error: unknown): boolean {
  return (
    isLookupInterruption(error) ||
    (error instanceof ApiError && error.code === "service_unavailable")
  );
}

// Preserve the reference on an invalid reply and the reason a search ended.
export function throwLookupFailure(error: unknown, cause: unknown): never {
  if (error instanceof InvalidTurnResponse) throw error;
  if (error instanceof ApiError && [401, 409, 410].includes(error.status))
    throw error;
  throw new UnconfirmedTurn(cause);
}

const SWITCH_RETRY_BUDGET_MS = 10_000;
const SWITCH_RETRY_INITIAL_MS = 500;
const SWITCH_RETRY_MAX_MS = 2_000;
const TURN_LOOKUP_TIMEOUT_MS = 10_000;
const REPLY_WAIT_BUDGET_MS = limits.replyMinutes * 60_000;
const REPLY_WAIT_MAX_SECONDS = 5;

async function reconcileWhileBusy(
  reconcile: ReconcileTurn,
  waiting: Waiting<TurnWait>,
  turnFailure: unknown,
  pending = false,
): Promise<TurnReconciliation | null> {
  let sawBusy = pending;
  // A disconnected worker can still hold the 150-second Redis write lease.
  try {
    return await retryWhileBusy(
      () => reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure),
      {
        ...waiting,
        attempts: 80,
        budgetMs: 160_000,
        getRetryAfter(error) {
          const hint = busyRetryAfter(error);
          if (hint !== null) sawBusy = true;
          return hint ?? (sawBusy && isLookupInterruption(error) ? 2 : null);
        },
        polling: true,
      },
    );
  } catch (error) {
    return throwLookupFailure(error, error);
  }
}

async function retryInterruptedTurn(
  resend: (() => Promise<TurnResponse>) | null,
  reconcile: ReconcileTurn,
  waiting: Waiting<TurnWait>,
  firstFailure: unknown,
): Promise<TurnReconciliation | null> {
  const { isCurrent, onWait, signal } = waiting;
  let deadline = performance.now() + SWITCH_RETRY_BUDGET_MS;
  const remaining = () => Math.max(0, Math.ceil(deadline - performance.now()));
  let backoffMs = SWITCH_RETRY_INITIAL_MS;
  let failure = firstFailure;
  let turnFailure = firstFailure;
  let pending = false;

  async function lookUp() {
    const hint = busyRetryAfter(failure) ?? 0;
    const delayMs = withJitter(Math.max(backoffMs, hint * 1000));
    const canResend = resend !== null && delayMs < remaining();
    // Keep time for a final read if the next backoff would use the budget.
    await wait(
      canResend ? delayMs : Math.min(delayMs, remaining() / 2),
      signal,
    );
    if (!isCurrent() || remaining() === 0) return null;
    backoffMs = Math.min(backoffMs * 2, SWITCH_RETRY_MAX_MS);

    try {
      const checked = await reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure);
      return { checked, canResend };
    } catch (error) {
      failure = error;
      if (busyRetryAfter(error) !== null) pending = true;
      else if (!isLookupInterruption(error)) {
        pending = false;
        return null;
      }
      if (delayMs >= remaining()) return null;
      return undefined;
    }
  }

  async function resendTurn(send: () => Promise<TurnResponse>) {
    onWait?.(null);
    pending = false;
    const started = performance.now();
    try {
      return await send();
    } catch (error) {
      if (!isCurrent()) return null;
      if (!isSwitchFailure(error) && busyRetryAfter(error) === null) {
        if (mayHaveCommitted(error))
          return reconcileWhileBusy(reconcile, waiting, error);
        throw error;
      }
      // The search uses its normal timeout. Charge only reconnection time.
      deadline += performance.now() - started;
      turnFailure = failure = error;
      onWait?.({ kind: "reconnect" });
      return undefined;
    }
  }

  while (isCurrent() && remaining() > 0) {
    const lookup = await lookUp();
    if (lookup === null) break;
    if (!lookup) continue;
    if (!isCurrent()) return null;
    const { checked, canResend } = lookup;
    if (!("uncommitted" in checked)) return checked;
    if (
      !resend ||
      !canResend ||
      checked.uncommitted !== "not_admitted" ||
      remaining() === 0
    )
      return checked;
    const sent = await resendTurn(resend);
    if (sent !== undefined) return sent;
  }
  return finishLookup();

  function finishLookup() {
    if (!isCurrent()) return null;
    if (pending) {
      onWait?.(null);
      return reconcileWhileBusy(reconcile, waiting, turnFailure, pending);
    }
    return throwLookupFailure(failure, turnFailure);
  }
}

async function waitForLookup(
  error: unknown,
  deadline: number,
  signal?: AbortSignal,
) {
  const delay = recoveryDelay(error, SWITCH_RETRY_INITIAL_MS / 1000) * 1000;
  const slack = deadline - performance.now() - delay;
  if (slack <= 0) throw new UnconfirmedTurn(error);
  await wait(withJitter(delay, slack / 2), signal, deadline);
  if (performance.now() >= deadline) throw new UnconfirmedTurn(error);
}

/**
 * After a failure that says nothing about the search, ask for its reply until
 * the website answers. It never sends again, because the public entry can have
 * counted the search already.
 */
async function awaitReply(
  reconcile: ReconcileTurn,
  { isCurrent, onWait, signal }: Waiting<TurnWait>,
  turnFailure?: unknown,
): Promise<TurnReconciliation | null> {
  if (!mayHaveCommitted(turnFailure) && !isEntryLost(turnFailure))
    throw turnFailure;
  const deadline = performance.now() + REPLY_WAIT_BUDGET_MS;
  let pauses = 0;
  try {
    if (turnFailure !== undefined) {
      // After a refusal such as "busy", the website can be reached.
      onWait?.({ kind: isEntryLost(turnFailure) ? "reconnect" : "recover" });
      await waitForLookup(turnFailure, deadline, signal);
    }
    if (!isCurrent()) return null;
    return await retryWhileBusy(
      () => reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure),
      {
        isCurrent,
        signal,
        attempts: Infinity,
        budgetMs: deadline - performance.now(),
        getRetryAfter(error) {
          if (isEntryLost(error)) {
            const isAnswered = error instanceof ApiError;
            onWait?.({ kind: isAnswered ? "recover" : "reconnect" });
            const backoff = Math.min(++pauses, REPLY_WAIT_MAX_SECONDS);
            return recoveryDelay(error, backoff);
          }
          // The site answers again, and "busy" means that the search still
          // runs.
          onWait?.(null);
          // A crowded entry says nothing about the search.
          if (error instanceof ApiError && error.code === "rate_limited")
            return error.retryAfterSeconds ?? REPLY_WAIT_MAX_SECONDS;
          return busyRetryAfter(error);
        },
        polling: true,
      },
    );
  } catch (error) {
    return throwLookupFailure(error, error);
  } finally {
    onWait?.(null);
  }
}

async function lookupTurn(
  token: string,
  version: number,
  ids: readonly string[],
  timeoutMs: number,
  protectedAttempt: boolean,
  signal?: AbortSignal,
) {
  return readReconciliation(
    await fetchApi(
      "/api/session",
      undefined,
      token,
      "GET",
      timeoutMs,
      {
        ...currentPage,
        "X-Search-Turn": ids.map((id) => `${version}:${id}`).join(","),
      },
      signal,
    ),
    version,
    protectedAttempt,
  );
}

export type TurnLookup = {
  version: number;
  ids: string[];
  topK: number;
  protectedAttempt?: boolean;
};

function turnLookup(
  submission: TurnSubmission,
  protectedAttempt: boolean,
): TurnLookup {
  const { version, attempt, earlier = [], top_k: topK } = submission;
  return { version, ids: [attempt, ...earlier], topK, protectedAttempt };
}

/** A stopped or reloaded turn can only read its reply. */
export function readTurnReply(
  token: string,
  { version, ids, protectedAttempt }: TurnLookup,
  isCurrent: () => boolean,
  signal: AbortSignal,
  onWait?: (wait: TurnWait | null) => void,
) {
  return awaitReply(
    (timeout) =>
      lookupTurn(token, version, ids, timeout, !!protectedAttempt, signal),
    { isCurrent, onWait, signal },
  );
}

/** Each question counts, so only one without an answer goes out again. */
function goesOutAgain(
  found: TurnReconciliation | null,
  isCurrent: () => boolean,
) {
  // The visitor can stop as the lookup ends.
  if (!found || !isCurrent()) return false;
  return "uncommitted" in found && found.uncommitted !== "unknown";
}

/**
 * Send a turn and return its reply. Without `mayResend`, a turn that may have
 * arrived is only looked up.
 */
export async function sendTurn(
  submission: TurnSubmission,
  token: string,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  busyRetries?: number,
  signal?: AbortSignal,
  mayResend = true,
  onLookup?: (lookup: TurnLookup) => void,
): Promise<TurnReconciliation | null> {
  const { attempt: firstAttempt, unprotected, earlier, ...fields } = submission;
  const body = { ...fields, locale: getLocale() };
  const waiting = { isCurrent, onWait, signal };
  let attempt = firstAttempt;
  // The website can prove for a protected attempt that it never arrived.
  let lookup = turnLookup(submission, true);
  // The visitor can stop at any time, and look for the reply later.
  const follow = (next: TurnLookup) => {
    lookup = next;
    onLookup?.(next);
  };
  const send = async (protect: boolean) => {
    follow(turnLookup(submission, protect));
    const turn = await readTurn(
      await fetchApi(
        "/api/turn",
        body,
        token,
        "POST",
        REQUEST_TIMEOUT_MS,
        {
          ...currentPage,
          "X-Search-Turn": `${protect ? "v2:" : ""}${body.version}:${attempt}`,
        },
        signal,
      ),
    );
    return { ...turn, turnId: turn.requestId };
  };
  const reconcile: ReconcileTurn = async (timeoutMs, turnFailure) => {
    const checked = await lookupTurn(
      token,
      lookup.version,
      lookup.ids,
      timeoutMs,
      !!lookup.protectedAttempt,
      signal,
    );
    if ("uncommitted" in checked && turnFailure instanceof ApiError)
      return {
        ...checked,
        requestId: turnFailure.requestId,
        trace: checked.trace ?? turnFailure.trace,
      };
    return checked;
  };
  if (earlier) {
    follow({ ...lookup, ids: earlier });
    const found = await awaitReply(reconcile, waiting);
    if (!goesOutAgain(found, isCurrent)) return found;
  }
  try {
    let first = true;
    return await retryWhileBusy(
      async () => {
        if (!first) {
          // Stop waiting must look up the last POST, even after a busy retry.
          attempt = newTurnAttempt();
          submission.attempt = attempt;
        }
        first = false;
        return send(!unprotected);
      },
      { ...waiting, attempts: busyRetries },
    ).catch((error) => {
      if (attempt !== firstAttempt || !isAttemptCapacity(error) || !isCurrent())
        throw error;
      // The website protects a limited number of attempts for each question.
      // After that, it still takes one from the visitor without protection.
      if (mayResend) return send(false);
      // Each one counts for a guest, who has to click again.
      submission.unprotected = true;
      throw error;
    });
  } catch (error) {
    if (!isCurrent()) return null;
    if (!mayResend) return await awaitReply(reconcile, waiting, error);
    if (isSwitchFailure(error)) {
      onWait({ kind: "reconnect" });
      try {
        return await retryInterruptedTurn(
          lookup.protectedAttempt ? () => send(true) : null,
          reconcile,
          waiting,
          error,
        );
      } finally {
        onWait(null);
      }
    }
    if (!mayHaveCommitted(error)) throw error;
    return reconcileWhileBusy(reconcile, waiting, error);
  }
}

async function createSession(choice: object, signal: AbortSignal) {
  const started = Date.now();
  const value = await requestSession(signal, choice);
  if (!isPublicSession(value)) throw new Error("invalid_session_response");
  return { ...value, expiresAt: started + value.expires_in * 1000 };
}

export async function openSession(
  capture: boolean,
  signal: AbortSignal,
  onWait?: (wait: BusyWait | null) => void,
  attempts?: number,
  isCurrent = () => !signal.aborted,
): Promise<Session & { expiresAt: number }> {
  let choice = capture && { capture, consent_version: consentVersion };
  const opened = await retryWhileBusy(
    async () => {
      if (choice) {
        try {
          return await createSession(choice, signal);
        } catch (error) {
          if (!isCurrent()) throw error;
          if (!(error instanceof ApiError) || error.status !== 422) {
            throw error;
          }
          // While the site changes to new terms, a server that only knows
          // the old ones can answer. Then nothing is recorded, even if the
          // entry refuses the next request.
          choice = false;
        }
      }
      const session = await createSession({}, signal);
      if (!capture || !session.trace) return session;
      return {
        ...session,
        trace: { ...session.trace, capture_status: "unavailable" as const },
      };
    },
    { isCurrent, onWait, signal, attempts, getRetryAfter: () => null },
  );
  if (!opened) throw new DOMException("Aborted", "AbortError");
  return opened;
}
