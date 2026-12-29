import limits from "../generated/limits";
import type {
  PublicConditionIds,
  PublicOverview as Overview,
  PublicTraceStatus as TraceStatus,
  PublicTurnReply as Reply,
  PublicTurnResult as TurnResult,
} from "../generated/public-types";
import {
  isPublicCommittedTurn,
  isPublicOverviewReply,
  isPublicSession,
  isPublicSessionStatus,
  isPublicTurnReply,
} from "../generated/public-validators.mjs";
import { getLocale, type Locale } from "../locale";
import {
  catalogFields,
  consentVersion,
  requestSession,
  type ResourceContext,
  type Session,
} from "./endpoints";
import {
  ApiError,
  InvalidTurnResponse,
  isAttemptCapacity,
  isPublicEntryMaintenance,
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
  timezone: string;
  version: number;
  attempt: string;
};

type TurnResponse = {
  reply: unknown;
  summaryOnRequest: boolean;
  requestId?: string;
  /** Leads to the log of the search. A lookup of its reply has another ID. */
  turnId?: string;
};
type UncommittedTurn = {
  uncommitted: "failed" | "not_admitted" | "unknown";
  requestId?: string;
  trace?: TraceStatus;
};
export type TurnReconciliation =
  TurnResponse | { committedVersion: number } | UncommittedTurn;
type ReconcileTurn = (
  timeoutMs: number,
  turnFailure?: unknown,
) => Promise<TurnReconciliation>;

export function newTurnAttempt(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_BUDGET_MS = 60_000;
const RATE_SPREAD_MS = 24_000;

type BusyWait = {
  kind: "busy";
  seconds: number;
  retry: number;
  attempts: number;
};
export type TurnWait = BusyWait | { kind: "reconnect" | "recover" };

function withJitter(
  delayMs: number,
  maxExtraMs = Infinity,
  retries = 0,
  rate = false,
  polling = false,
): number {
  const spread = rate ? RATE_SPREAD_MS : Math.min(delayMs / 4, 500);
  const extra = Math.min(spread * 2 ** (polling ? 0 : retries), maxExtraMs);
  return delayMs + Math.floor(Math.random() * extra);
}

function wait(
  delayMs: number,
  signal?: AbortSignal,
  deadline?: number,
): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    let timer = setTimeout(ready, delayMs);
    function ready() {
      if (deadline && typeof document !== "undefined" && document.hidden) {
        document.addEventListener("visibilitychange", visible);
        timer = setTimeout(finish, Math.ceil(deadline - performance.now()));
      } else finish();
    }
    function visible() {
      if (document.hidden) return;
      document.removeEventListener("visibilitychange", visible);
      clearTimeout(timer);
      // Tabs waking together need independent delays again.
      const left = (deadline ?? Infinity) - performance.now();
      timer = setTimeout(ready, Math.random() * Math.min(500, left));
    }
    function finish() {
      clearTimeout(timer);
      if (typeof document !== "undefined")
        document.removeEventListener("visibilitychange", visible);
      signal?.removeEventListener("abort", finish);
      if (signal?.aborted) reject(new DOMException("Aborted", "AbortError"));
      else resolve();
    }
    signal?.addEventListener("abort", finish, { once: true });
  });
}

/** Manual retries honor the full hint. */
export function manualRetryUntil(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status !== 429 && !isPublicEntryMaintenance(error)) return null;
  const seconds = error.retryAfterSeconds;
  return seconds === undefined ? null : Date.now() + seconds * 1000;
}

/** Seconds to wait after a `busy` reply that didn’t count, else null. */
export function busyRetryAfter(error: unknown): number | null {
  if (
    !(error instanceof ApiError) ||
    error.status !== 429 ||
    error.code !== "busy" ||
    error.charged
  )
    return null;
  return Math.max(error.retryAfterSeconds ?? 2, 1);
}

function rateRetryAfter(error: unknown, polling: boolean) {
  return !polling &&
    error instanceof ApiError &&
    error.status === 429 &&
    error.code === "rate_limited" &&
    !error.charged
    ? (error.retryAfterSeconds ?? 2)
    : null;
}

/** The caller that waits for a reply. */
type Waiting<Wait> = {
  /** Whether it still wants the reply. */
  isCurrent: () => boolean;
  /** Learns what it waits for, and with null that this is over. */
  onWait?: (wait: Wait | null) => void;
  signal?: AbortSignal;
};

/**
 * Send, then retry refusals at most `attempts` times within one budget.
 * Polling keeps its own delays. Return null if ownership ends during a wait.
 */
export async function retryWhileBusy<T>(
  send: () => Promise<T>,
  {
    isCurrent,
    onWait,
    signal,
    attempts = BUSY_RETRY_ATTEMPTS,
    budgetMs = BUSY_RETRY_BUDGET_MS,
    getRetryAfter = busyRetryAfter,
    polling = false,
  }: Waiting<BusyWait> & {
    attempts?: number;
    budgetMs?: number;
    getRetryAfter?: (error: unknown) => number | null;
    polling?: boolean;
  },
): Promise<T | null> {
  const deadline = performance.now() + budgetMs;
  for (let retries = 0; ; retries++) {
    try {
      return await send();
    } catch (error) {
      const rate = rateRetryAfter(error, polling);
      const hint = rate ?? getRetryAfter(error);
      if (hint === null || retries >= attempts || !isCurrent()) throw error;
      const baseMs = hint * 1000;
      const slackMs = deadline - performance.now() - baseMs;
      if (slackMs <= 0) throw error;
      // Leave room for timer delivery when the server's hint barely fits.
      const delayMs = withJitter(
        baseMs,
        slackMs / 2,
        retries,
        rate !== null,
        polling,
      );
      onWait?.({
        kind: "busy",
        seconds: Math.round(delayMs / 1000),
        retry: retries + 1,
        attempts,
      });
      await wait(delayMs, signal, deadline);
      onWait?.(null);
      if (!isCurrent()) return null;
      if (performance.now() >= deadline) throw error;
    }
  }
}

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
    ((error.status === 502 &&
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
function throwLookupFailure(error: unknown, cause: unknown): never {
  if (error instanceof InvalidTurnResponse) throw error;
  if (
    error instanceof ApiError &&
    ([401, 409, 410].includes(error.status) ||
      error.code === "session_store_unavailable")
  )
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

export function recoveryDelay(error: unknown, fallback: number) {
  return error instanceof ApiError
    ? error.retryAfterSeconds || fallback
    : fallback;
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
  onWait?.({ kind: "reconnect" });
  try {
    if (turnFailure !== undefined)
      await waitForLookup(turnFailure, deadline, signal);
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
            onWait?.({ kind: "reconnect" });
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
  const { version, attempt, top_k: topK } = submission;
  return { version, ids: [attempt], topK, protectedAttempt };
}

/** A stopped or reloaded turn can only read its reply. */
export function readTurnReply(
  token: string,
  { version, ids, protectedAttempt }: TurnLookup,
  isCurrent: () => boolean,
  signal: AbortSignal,
) {
  return awaitReply(
    (timeout) =>
      lookupTurn(
        token,
        version,
        ids,
        timeout,
        !!protectedAttempt && ids.length === 1,
        signal,
      ),
    { isCurrent, signal },
  );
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
  beforePost?: (lookup: TurnLookup) => void,
): Promise<TurnReconciliation | null> {
  const { attempt: firstAttempt, ...fields } = submission;
  const body = { ...fields, locale: getLocale() };
  const waiting = { isCurrent, onWait, signal };
  let attempt = firstAttempt;
  // The website can prove for a protected attempt that it never arrived.
  let protectedAttempt = mayResend;
  const send = async (protect: boolean) => {
    beforePost?.(turnLookup(submission, protect));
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
      body.version,
      [attempt],
      timeoutMs,
      protectedAttempt,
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
        protectedAttempt = mayResend;
        return send(protectedAttempt);
      },
      { ...waiting, attempts: busyRetries },
    ).catch((error) => {
      if (
        !protectedAttempt ||
        attempt !== firstAttempt ||
        !isAttemptCapacity(error) ||
        !isCurrent()
      )
        throw error;
      // The website protects a limited number of attempts for each question.
      // After that, it still takes one from the visitor without protection.
      protectedAttempt = false;
      return send(false);
    });
  } catch (error) {
    if (!isCurrent()) return null;
    if (!mayResend) return await awaitReply(reconcile, waiting, error);
    if (isSwitchFailure(error)) {
      onWait({ kind: "reconnect" });
      try {
        return await retryInterruptedTurn(
          protectedAttempt ? () => send(true) : null,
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

export function inDistress(result?: TurnResult): boolean {
  return (
    !!result && "code" in result.message && result.message.code === "distress"
  );
}

export function overviewSources(search: TurnResult["search"]): number {
  if (search?.warnings.includes("condition_filter_unavailable")) return 0;
  return search?.relevant_count ?? 0;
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

export function decodeTraceReply(value: unknown): TraceStatus {
  if (!isPublicSessionStatus(value) || !value.trace)
    throw new Error("invalid_trace_response");
  return value.trace;
}

// A restart of the website ends a shared search. Nothing is recorded any more,
// but the answer can't tell whether the record is deleted.
export function decodeResetReply(
  value: unknown,
  known: TraceStatus,
): TraceStatus {
  if (!isPublicSessionStatus(value) || value.trace !== null)
    return decodeTraceReply(value);
  return known.deletion_status === "complete"
    ? known
    : { ...known, enabled: false, deletion_status: "unavailable" };
}

export function decodeReply(
  value: unknown,
  session: Session,
  id?: string,
): Reply {
  if (!isRecord(value)) throw new InvalidTurnResponse(id);
  const { interaction, ...body } = value;
  if (
    !isPublicTurnReply(body) ||
    // The page goes on as if a message of distress had not been sent.
    body.version !== session.version + (inDistress(body.result) ? 0 : 1) ||
    body.version > session.max_turns ||
    !validResult(body.result) ||
    !validTools(body.condition_editor)
  )
    throw new InvalidTurnResponse(id);
  const full = { ...body, interaction };
  return isPublicTurnReply(full) &&
    full.interaction?.cards.length === (body.result.search?.cards.length ?? 0)
    ? full
    : body;
}

function validResult(result: TurnResult): boolean {
  const { search, status, comparison_visible_count, search_anyway } = result;
  if (search_anyway && (status !== "rejected" || search !== null)) return false;
  if (search === null)
    return status !== "degraded" && result.result_note === undefined;
  const count = search.cards.length;
  return (
    result.timing_ms.total !== undefined &&
    search.cards.every(validCardMetadata) &&
    [result.state, search.applied_conditions, search.parsed_conditions].every(
      (conditions) =>
        [
          conditions?.formats,
          conditions?.extensions,
          ...catalogFields.map((field) => conditions?.[field]),
        ].every(
          (group) => !group || group.include.length + group.exclude.length > 0,
        ),
    ) &&
    (search.relevant_count === null || search.relevant_count <= count) &&
    (comparison_visible_count === undefined ||
      comparison_visible_count <= count) &&
    catalogFields.every(
      (field) =>
        search.facets?.[field]?.every((option) => option.count <= count) ??
        true,
    )
  );
}

function validLayout(resource: ResourceContext) {
  if (resource.format !== "CSV" || !resource.csv_layout) return true;
  const layout = resource.csv_layout;
  const { positions, column_count, separator, encoding, header_line } = layout;
  return (
    (separator === null) === (column_count === 1) &&
    (!layout.certain ||
      (header_line <= 64 &&
        separator !== null &&
        encoding !== "cp950" &&
        encoding !== "utf-32")) &&
    positions.length === resource.columns.length &&
    positions.every(
      (n, i) => n <= column_count && (i === 0 || n > positions[i - 1]),
    )
  );
}

function validColumnMatches(resource: ResourceContext) {
  if (resource.format !== "CSV" || !resource.matching_columns) return true;
  return resource.matching_columns.every(
    (index, position, indices) =>
      index < resource.columns.length &&
      (position === 0 || indices[position - 1] < index),
  );
}

function validCardMetadata(
  card: NonNullable<TurnResult["search"]>["cards"][number],
): boolean {
  const years = card.presentation?.filename_years;
  const { start, end, source, status } = card.temporal_coverage;
  const count = Number(start !== null) + Number(end !== null);
  const validCoverage =
    status === "invalid"
      ? count > 0
      : count === { absent: 0, partial: 1, complete: 2 }[status];
  return (
    validCoverage &&
    (source !== "title" || status === "complete") &&
    (!years ||
      years.every((year, index) => index === 0 || year > years[index - 1])) &&
    card.resource_context.every(
      (resource, index, all) =>
        validLayout(resource) &&
        validColumnMatches(resource) &&
        (index === 0 || all[index - 1].resource_id < resource.resource_id) &&
        resource.columns.reduce(
          (length, column) => length + Array.from(column).length,
          0,
        ) <= limits.columnCharacters,
    )
  );
}

function validTools(tools: Reply["condition_editor"]): boolean {
  return (
    !tools ||
    (tools.max_formats <= tools.formats.length &&
      tools.min_year <= tools.max_year &&
      tools.max_year - tools.min_year <= 500)
  );
}

export function decodeOverview(
  value: unknown,
  version: number,
  cited: number,
  locale: Locale,
): Overview & { locale: Locale } {
  if (
    !isPublicOverviewReply(value) ||
    value.version !== version ||
    (value.overview.status === "ok") !== value.overview.sentences.length > 0 ||
    !value.overview.sentences.every(
      ({ sources, field, resource_id }) =>
        (field === undefined || sources.length === 1) &&
        (resource_id === undefined ||
          field === "filename" ||
          field === "column" ||
          field === "excerpt") &&
        sources.every(
          (source, index) =>
            source <= cited && (index === 0 || source > sources[index - 1]),
        ),
    )
  )
    throw new Error("invalid_overview_response");
  return {
    ...value.overview,
    locale: value.overview.output_language ?? locale,
  };
}
