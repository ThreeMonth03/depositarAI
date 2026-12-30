// Build the request for a message, and the one that sends it again.
import { busyRetryAfter, manualRetryUntil } from "../api/busy-retry";
import type { Session, TraceStatus } from "../api/endpoints";
import { ApiError, isPublicEntryMaintenance } from "../api/errors";
import type {
  ConditionEdit,
  TurnLookup,
  TurnSubmission,
  UncommittedTurn,
} from "../api/turn";
import { newTurnAttempt } from "../api/turn";
import limits from "../generated/limits";
import type { SearchMessage } from "./messages";
import { questionForSearch } from "./question-texts";
import { resultLimit } from "./result-limits";
import { originalQuestion, searchNeedsHelp } from "./turn-views";
import type { PendingQuery } from "./verification";

type RetryQuery = {
  text: string;
  topK: number;
  // Whom the visitor chose. "search" means no agent.
  agent?: string;
  edit?: ConditionEdit;
  submission?: TurnSubmission;
  freshSession?: boolean;
  confirmedFailure?: boolean;
  /** Attempts that never arrived. They can still be on their way. */
  lost?: string[];
};

export type NewAttempt = Omit<RetryQuery, "freshSession" | "submission"> & {
  searchAnyway?: string;
  retry?: RetryQuery;
  replay?: PendingQuery;
  capture: boolean;
};

export type AttemptOptions = Pick<
  NewAttempt,
  "retry" | "edit" | "searchAnyway" | "agent" | "replay"
>;

/** What a message carries from the click to its reply. */
export type Attempt = NewAttempt & {
  submission?: TurnSubmission;
  lookup?: TurnLookup;
  // The message that it added to the page.
  id: string | null;
  traceGeneration: number;
  session: Session | null;
};

export function newAttempt(
  text: string,
  messages: readonly SearchMessage[],
  { retry, edit = retry?.edit, replay, searchAnyway, agent }: AttemptOptions,
  capture = false,
): NewAttempt {
  const selection = replay ?? { agent, capture };
  return {
    text,
    topK: retry?.topK ?? resultLimit(messages, edit),
    agent: (retry ?? selection).agent,
    edit,
    searchAnyway,
    retry,
    replay,
    capture: selection.capture,
  };
}

export function newSubmission(
  { text, edit, searchAnyway, agent, topK, retry }: Attempt,
  version: number,
  timezone: string | undefined,
): TurnSubmission {
  return {
    ...(retry?.submission ?? {
      ...(edit
        ? { edit }
        : {
            query: questionForSearch(text),
            search_anyway: searchAnyway,
            agent,
          }),
      top_k: topK,
      timezone,
      version,
    }),
    attempt: newTurnAttempt(),
    earlier: retry?.lost?.slice(0, limits.lookupAttempts - 1),
  };
}

function retryOf({ text, topK, agent, edit, submission }: Attempt): RetryQuery {
  return { text, topK, agent, edit, submission };
}

/** The search to send again when the site is back. */
function heldDraft({ text, topK, agent }: Attempt): RetryQuery {
  return { text, topK, agent, freshSession: true };
}

/** The trace status of a refusal, or of the one that a failed retry wraps. */
export function traceOf(error: unknown): TraceStatus | undefined {
  const cause = error instanceof Error ? error.cause : undefined;
  const refusal = error instanceof ApiError ? error : cause;
  return refusal instanceof ApiError ? refusal.trace : undefined;
}

/** Sending the same words again can't help. */
function isRefusedAsWritten(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    ([
      "invalid_condition_edit",
      "invalid_search_anyway",
      "invalid_timezone",
      "invisible_characters",
      "earlier_search_unavailable",
    ].includes(error.code) ||
      (error.status === 422 && error.code === "invalid_request"))
  );
}

/** Whether the visitor needs the question in the box, not only a retry. */
export function returnsToBox(error: unknown): boolean {
  return (
    !(error instanceof ApiError) ||
    isPublicEntryMaintenance(error) ||
    isRefusedAsWritten(error)
  );
}

export function isRecordingDeclined(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    !!error.trace &&
    !error.trace.enabled &&
    error.trace.capture_status !== "disabled"
  );
}

export type Retry = {
  query: RetryQuery;
  until: number | null;
  busy?: boolean;
  afterExpiry?: RetryQuery;
  alternatives?: { question?: string };
};

function confirmedFailure(error: unknown) {
  return (
    error instanceof ApiError &&
    error.hasErrorCode &&
    [502, 503, 504].includes(error.status) &&
    (error.code === "upstream_unavailable" || error.code === "unavailable")
  );
}

function lostAttempts(
  { lookup, submission }: Attempt,
  outcome?: UncommittedTurn["uncommitted"],
) {
  return outcome === "not_admitted" ? lookup?.ids : submission?.earlier;
}

export function retryFor(
  messages: SearchMessage[],
  attempt: Attempt,
  err: unknown,
  lookup?: UncommittedTurn,
): Retry | undefined {
  if (isRefusedAsWritten(err)) return undefined;
  const outcome = lookup?.uncommitted;
  const failed = outcome === "failed" || confirmedFailure(err);
  const query = {
    ...retryOf(attempt),
    confirmedFailure: failed,
    lost: lostAttempts(attempt, outcome),
  };
  const retry: Retry = {
    query,
    busy: busyRetryAfter(err) !== null,
    until: manualRetryUntil(err),
    afterExpiry:
      isPublicEntryMaintenance(err) && !attempt.edit
        ? heldDraft(attempt)
        : undefined,
  };
  if (!failed || !attempt.retry?.confirmedFailure) return retry;
  const question = searchNeedsHelp(messages, attempt)
    ? undefined
    : originalQuestion(messages, attempt);
  return { ...retry, alternatives: { question } };
}
