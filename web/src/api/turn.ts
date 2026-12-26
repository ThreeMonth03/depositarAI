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
  isSessionChanged,
} from "./errors";
import { currentPage, fetchApi, REQUEST_TIMEOUT_MS, requestId } from "./http";

export type ConditionGroup = keyof PublicConditionIds;
type CatalogGroup = Exclude<
  ConditionGroup,
  "time" | "place" | `${"formats" | "extensions"}_${"include" | "exclude"}`
>;

export type ConditionValue =
  | { group: "place"; area: string }
  | { group: "time"; start_year: number | null; end_year: number | null }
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
};
type UncommittedTurn = {
  uncommitted: true;
  requestId?: string;
  neverAdmitted?: boolean;
  recoveryAttempt?: string;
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

export const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_BUDGET_MS = 60_000;
const BUSY_HINT_MAX_SECONDS = 60;

type BusyWait = {
  kind: "busy";
  seconds: number;
  retry: number;
  attempts: number;
};
export type TurnWait = BusyWait | { kind: "reconnect" | "recover" };

function withJitter(delayMs: number, maxExtraMs = Infinity): number {
  return (
    delayMs + Math.floor(Math.random() * Math.min(delayMs / 4, 500, maxExtraMs))
  );
}

function wait(delayMs: number, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, delayMs);
    function abort() {
      clearTimeout(timer);
      const reason: unknown = signal?.reason;
      reject(
        reason instanceof Error
          ? reason
          : new DOMException("Aborted", "AbortError"),
      );
    }
    signal?.addEventListener("abort", abort, { once: true });
  });
}

/** Manual retries honor the full hint. Only busy turns retry automatically. */
export function manualRetryUntil(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status !== 429 && !isPublicEntryMaintenance(error)) return null;
  const seconds = error.retryAfterSeconds ?? busyRetryAfter(error);
  return seconds === null ? null : Date.now() + seconds * 1000;
}

/** Whole seconds a `busy` refusal suggests waiting, or null for others. */
export function busyRetryAfter(error: unknown): number | null {
  if (
    !(error instanceof ApiError) ||
    error.status !== 429 ||
    error.code !== "busy" ||
    error.charged
  )
    return null;
  return Math.min(
    Math.max(error.retryAfterSeconds ?? 2, 1),
    BUSY_HINT_MAX_SECONDS,
  );
}

/**
 * Send, and while the reply is `busy`, wait its hint and send again, at most
 * `attempts` more times. Resolves null when `isCurrent` turns false during a
 * wait; the caller's search was reset or expired, so the reply would belong
 * to nobody.
 */
export async function retryWhileBusy<T>(
  send: () => Promise<T>,
  isCurrent: () => boolean,
  attempts: number,
  onWait: (wait: BusyWait | null) => void = () => {},
  budgetMs = BUSY_RETRY_BUDGET_MS,
  getRetryAfter = busyRetryAfter,
  signal?: AbortSignal,
): Promise<T | null> {
  const deadline = performance.now() + budgetMs;
  for (let retries = 0; ; retries++) {
    try {
      return await send();
    } catch (error) {
      const hint = getRetryAfter(error);
      if (hint === null || retries >= attempts || !isCurrent()) throw error;
      const baseMs = hint * 1000;
      const slackMs = deadline - performance.now() - baseMs;
      if (slackMs <= 0) throw error;
      // Leave room for timer delivery when the server's hint barely fits.
      const delayMs = withJitter(baseMs, slackMs / 2);
      onWait({
        kind: "busy",
        seconds: Math.round(delayMs / 1000),
        retry: retries + 1,
        attempts,
      });
      await wait(delayMs, signal);
      onWait(null);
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
  if (Object.keys(reply).length === 1) return { uncommitted: true };
  if (isPublicSessionStatus(reply))
    return { uncommitted: true, trace: reply.trace ?? undefined };
  return undefined;
}

async function readReconciliation(
  response: Response,
  version: number,
  attempt: string,
  protectedAttempt: boolean,
): Promise<TurnReconciliation> {
  if (response.status === 204) {
    // The v2 ledger cannot establish admission of a legacy POST.
    const neverAdmitted =
      protectedAttempt &&
      response.headers.get("X-Search-Turn-Status") === "not_admitted";
    return {
      uncommitted: true,
      neverAdmitted,
      recoveryAttempt: neverAdmitted ? undefined : attempt,
    };
  }
  const turn = await readTurn(response);
  const failed = failedLookup(turn.reply);
  if (failed) return failed;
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

/**
 * Most refusals of a lookup say nothing about the turn. After these, the page
 * can't go on with its search as it stands.
 */
function isSearchLost(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    ([401, 409, 410].includes(error.status) ||
      error.code === "session_store_unavailable")
  );
}

const SWITCH_RETRY_BUDGET_MS = 10_000;
const SWITCH_RETRY_INITIAL_MS = 500;
const SWITCH_RETRY_MAX_MS = 2_000;
const TURN_LOOKUP_TIMEOUT_MS = 10_000;
const REPLY_WAIT_BUDGET_MS = limits.replyMinutes * 60_000;
const REPLY_WAIT_MAX_SECONDS = 5;
export const MAX_LOOKUP_ATTEMPTS = limits.lookupAttempts;

async function reconcileWhileBusy(
  reconcile: ReconcileTurn,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  turnFailure?: unknown,
  pending = false,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
  let sawBusy = pending;
  // A disconnected worker can still hold the 150-second Redis write lease.
  try {
    return await retryWhileBusy(
      () => reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure),
      isCurrent,
      80,
      onWait,
      160_000,
      (error) => {
        const hint = busyRetryAfter(error);
        if (hint !== null) sawBusy = true;
        return hint ?? (sawBusy && isLookupInterruption(error) ? 2 : null);
      },
      signal,
    );
  } catch (error) {
    if (error instanceof InvalidTurnResponse || isSearchLost(error))
      throw error;
    throw new Error("turn_reconciliation_failed", { cause: error });
  }
}

async function retryInterruptedTurn(
  resend: (() => Promise<TurnResponse>) | null,
  reconcile: ReconcileTurn,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  firstFailure: unknown,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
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
    onWait(null);
    pending = false;
    const started = performance.now();
    try {
      return await send();
    } catch (error) {
      if (!isCurrent()) return null;
      if (!isSwitchFailure(error) && busyRetryAfter(error) === null) {
        if (mayHaveCommitted(error))
          return reconcileWhileBusy(
            reconcile,
            isCurrent,
            onWait,
            error,
            false,
            signal,
          );
        throw error;
      }
      // The search uses its normal timeout. Charge only reconnection time.
      deadline += performance.now() - started;
      turnFailure = failure = error;
      onWait({ kind: "reconnect" });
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
    if (!resend || !canResend || !checked.neverAdmitted || remaining() === 0)
      return checked;
    const sent = await resendTurn(resend);
    if (sent !== undefined) return sent;
  }
  return finishLookup();

  function finishLookup() {
    if (!isCurrent()) return null;
    if (pending) {
      onWait(null);
      return reconcileWhileBusy(
        reconcile,
        isCurrent,
        onWait,
        turnFailure,
        pending,
        signal,
      );
    }
    if (failure instanceof InvalidTurnResponse || isSearchLost(failure))
      throw failure;
    throw new Error("turn_reconciliation_failed", { cause: turnFailure });
  }
}

/**
 * After a failure that says nothing about the search, ask for its reply until
 * the website answers. It never sends again, because the public entry can have
 * counted the search already.
 */
async function awaitReply(
  reconcile: ReconcileTurn,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  turnFailure?: unknown,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
  if (!mayHaveCommitted(turnFailure) && !isEntryLost(turnFailure))
    throw turnFailure;
  let pauses = 0;
  onWait({ kind: "reconnect" });
  try {
    if (turnFailure !== undefined)
      await wait(withJitter(SWITCH_RETRY_INITIAL_MS), signal);
    if (!isCurrent()) return null;
    return await retryWhileBusy(
      () => reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure),
      isCurrent,
      Infinity,
      undefined,
      REPLY_WAIT_BUDGET_MS,
      (error) => {
        if (isEntryLost(error)) {
          onWait({ kind: "reconnect" });
          return Math.min(++pauses, REPLY_WAIT_MAX_SECONDS);
        }
        // The site answers again, and "busy" means that the search still runs.
        onWait(null);
        // A crowded entry says nothing about the search.
        if (error instanceof ApiError && error.code === "rate_limited")
          return error.retryAfterSeconds ?? REPLY_WAIT_MAX_SECONDS;
        return busyRetryAfter(error);
      },
      signal,
    );
  } catch (error) {
    if (error instanceof InvalidTurnResponse || isSearchLost(error))
      throw error;
    throw new Error("turn_reconciliation_failed", { cause: error });
  } finally {
    onWait(null);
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
    ids[0],
    protectedAttempt,
  );
}

export type TurnLookup = {
  version: number;
  ids: string[];
  topK: number;
};

export function turnLookup(
  submission: TurnSubmission,
  prior: readonly string[],
): TurnLookup {
  const { version, attempt, top_k: topK } = submission;
  const earlier = prior.slice(1 - MAX_LOOKUP_ATTEMPTS);
  const ids = [...new Set([attempt, ...earlier])];
  return { version, ids, topK };
}

/** A stopped or reloaded turn can only read its reply. */
export function readTurnReply(
  token: string,
  { version, ids }: TurnLookup,
  isCurrent: () => boolean,
  signal: AbortSignal,
) {
  return awaitReply(
    (timeout) => lookupTurn(token, version, ids, timeout, false, signal),
    isCurrent,
    () => {},
    undefined,
    signal,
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
  recoveryAttempts: readonly string[] = [],
  busyRetries = BUSY_RETRY_ATTEMPTS,
  signal?: AbortSignal,
  mayResend = true,
  beforePost?: (lookup: TurnLookup) => void,
): Promise<TurnReconciliation | null> {
  const { attempt: firstAttempt, ...fields } = submission;
  const body = { ...fields, locale: getLocale() };
  let attempt = firstAttempt;
  // The website can prove for a protected attempt that it never arrived.
  let protectedAttempt = mayResend;
  const send = async (protect: boolean) => {
    beforePost?.(turnLookup(submission, recoveryAttempts));
    return readTurn(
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
  };
  const sendLegacy = () => {
    protectedAttempt = false;
    return send(false);
  };
  const reconcile: ReconcileTurn = async (timeoutMs, turnFailure) => {
    // After a retry conflicts, start with the earlier attempts that can still
    // commit. A 409 on lookup means that attempt doesn't own the saved result.
    const prior = recoveryAttempts.slice(1 - MAX_LOOKUP_ATTEMPTS);
    const candidates = [
      ...new Set(
        isSessionChanged(turnFailure)
          ? [...prior, attempt]
          : [attempt, ...prior],
      ),
    ];
    const checked = await lookupTurn(
      token,
      body.version,
      candidates,
      timeoutMs,
      protectedAttempt && candidates[0] === attempt,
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
      isCurrent,
      busyRetries,
      onWait,
      undefined,
      undefined,
      signal,
    ).catch((error) => {
      if (
        !protectedAttempt ||
        attempt !== firstAttempt ||
        !isAttemptCapacity(error) ||
        !isCurrent()
      )
        throw error;
      // Admission was refused. This manual submission gets one legacy POST.
      return sendLegacy();
    });
  } catch (error) {
    if (!isCurrent()) return null;
    if (!mayResend)
      return await awaitReply(reconcile, isCurrent, onWait, error, signal);
    if (isSwitchFailure(error)) {
      onWait({ kind: "reconnect" });
      try {
        return await retryInterruptedTurn(
          protectedAttempt ? () => send(true) : null,
          reconcile,
          isCurrent,
          onWait,
          error,
          signal,
        );
      } finally {
        onWait(null);
      }
    }
    if (!mayHaveCommitted(error)) throw error;
    return reconcileWhileBusy(
      reconcile,
      isCurrent,
      onWait,
      error,
      false,
      signal,
    );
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
): Promise<Session & { expiresAt: number }> {
  if (!capture) return createSession({}, signal);
  const choice = { capture, consent_version: consentVersion };
  try {
    return await createSession(choice, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422) throw error;
    // An older server doesn't know the words of this page. It may not record,
    // but the search goes on, and the page says that nothing is shared.
    const opened = await createSession({}, signal);
    return {
      ...opened,
      trace: opened.trace && { ...opened.trace, capture_status: "unavailable" },
    };
  }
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
