// Build the request for a message, and the one that sends it again.
import type { Session, TraceStatus } from "../api/endpoints";
import { ApiError } from "../api/errors";
import type { ConditionEdit, TurnSubmission } from "../api/turn";
import { MAX_LOOKUP_ATTEMPTS, newTurnAttempt } from "../api/turn";
import type { SearchMessage } from "./messages";
import { questionForSearch } from "./question-texts";
import { resultLimit } from "./result-limits";
import type { PendingQuery } from "./verification";

export type RetryQuery = {
  text: string;
  topK: number;
  // Whom the visitor chose. "search" means no agent.
  agent?: string;
  edit?: ConditionEdit;
  submission?: TurnSubmission;
  recoveryAttempts?: readonly string[];
  freshSession?: boolean;
};

export type NewAttempt = Omit<RetryQuery, "freshSession" | "submission"> & {
  recoveryAttempts: readonly string[];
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
    recoveryAttempts: retry?.recoveryAttempts ?? [],
    retry,
    replay,
    capture: selection.capture,
  };
}

export function newSubmission(
  { text, edit, searchAnyway, agent, topK, retry }: Attempt,
  version: number,
  timezone: string,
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
  };
}

export function retryOf(
  { text, topK, agent, edit, submission, recoveryAttempts }: Attempt,
  recoveryAttempt?: string,
): RetryQuery {
  return {
    text,
    topK,
    agent,
    edit,
    submission,
    recoveryAttempts: recoveryAttempt
      ? [
          ...recoveryAttempts.filter((id) => id !== recoveryAttempt),
          recoveryAttempt,
        ].slice(1 - MAX_LOOKUP_ATTEMPTS)
      : recoveryAttempts,
  };
}

/** The search to send again when the site is back. */
export function heldDraft({ text, topK, agent }: Attempt): RetryQuery {
  return { text, topK, agent, freshSession: true };
}

/** Return the agent that stays chosen after this message. */
export function agentOf(agent?: string) {
  return agent === "search" ? undefined : agent;
}

/** The trace status of a refusal, or of the one that a failed retry wraps. */
export function traceOf(error: unknown): TraceStatus | undefined {
  const cause = error instanceof Error ? error.cause : undefined;
  const refusal = error instanceof ApiError ? error : cause;
  return refusal instanceof ApiError ? refusal.trace : undefined;
}

/** Sending the same words again can't help. */
export function isRefusedAsWritten(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    ([
      "invalid_condition_edit",
      "invalid_search_anyway",
      "invalid_timezone",
      "earlier_search_unavailable",
    ].includes(error.code) ||
      (error.status === 422 && error.code === "invalid_request"))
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
