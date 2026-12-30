import type {
  PublicAccess as Access,
  PublicErrorCode,
  PublicTraceStatus as TraceStatus,
} from "../generated/public-types";
import { isPublicProblem } from "../generated/public-validators.mjs";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function optionalTrace(value: unknown): TraceStatus | undefined {
  if (!isRecord(value)) return undefined;
  // A code that this page doesn't know must not hide the trace beside it.
  const known = { ...value, error: { code: "unavailable" } };
  return isPublicProblem(known) ? known.trace : undefined;
}

// The servers in front of the website refuse requests with codes of their own.
export type ErrorCode =
  | PublicErrorCode["code"]
  | "bad_gateway"
  | "challenge_required"
  | "forbidden"
  | "gateway_timeout"
  | "global_quota_exceeded"
  | "guest_quota_exceeded"
  | "misdirected_request"
  | "network_quota_exceeded"
  | "pool_quota_exceeded"
  | "public_entry_maintenance"
  | "quota_exceeded"
  | "rate_limited"
  | "service_unavailable";

export class InvalidTurnResponse extends Error {
  constructor(public requestId?: string) {
    super("invalid_turn_response");
  }
}

export class UnconfirmedTurn extends Error {
  constructor(cause: unknown) {
    super("turn_reconciliation_failed", { cause });
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: ErrorCode,
    public retryAfterSeconds = status === 429 ? 2 : undefined,
    public trace?: TraceStatus,
    public hasErrorCode = true,
    public maintenanceUntil?: number,
    public requestId?: string,
    public charged = false,
  ) {
    super(code);
  }
}

export function isPublicEntryMaintenance(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 503 &&
    error.code === "public_entry_maintenance"
  );
}

export function maintenanceMessage(error: unknown): LocalizedText {
  const until = error instanceof ApiError ? error.maintenanceUntil : undefined;
  return (m, locale) => {
    if (until === undefined) return m.maintenance;
    const time = new Intl.DateTimeFormat(locale, {
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(until);
    return m.maintenanceUntil(time);
  };
}

export function isVerificationRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    error.code === "challenge_required"
  );
}

export type SearchErrorPolicy = {
  recovery: "reset" | "retry";
  message: LocalizedText;
};

function anonymousQuotaMessage(
  code: ErrorCode,
  windowSeconds: number | null,
): LocalizedText | undefined {
  switch (code) {
    case "guest_quota_exceeded":
      return (m) => m.guestQuota(windowSeconds === 3600);
    // Remove the second code after 2027-03-31: the gateway sends it until then.
    case "network_quota_exceeded":
    case "pool_quota_exceeded":
      return (m) => m.networkQuota;
    case "global_quota_exceeded":
      return (m) => m.siteQuota;
  }
  return undefined;
}

// Recovery describes the user's next step once any automatic retries ended.
export function classifySearchError(
  error: unknown,
  access: Access | null = null,
  hasResults = false,
): SearchErrorPolicy {
  const policy = searchPolicy(error, access, hasResults);
  if (
    !(error instanceof ApiError || error instanceof InvalidTurnResponse) ||
    !error.requestId
  )
    return policy;
  return {
    ...policy,
    message: withReference(policy.message, error.requestId),
  };
}

/** Where no countdown stands below the message, it has the wait itself. */
export function messageWithWait(error: unknown): LocalizedText {
  if (!(error instanceof ApiError) || error.code !== "rate_limited")
    return classifySearchError(error).message;
  const seconds = error.retryAfterSeconds ?? 2;
  return withReference(
    (m) => m.rateLimit + m.retryHint(seconds),
    error.requestId,
  );
}

/** Without a search, the question is still on the page. */
export function openingFailed(error: unknown, access: Access | null) {
  return error instanceof ApiError
    ? classifySearchError(error, access)
    : retry((m) => m.turnNotAdmitted);
}

export function shortReference(requestId: string) {
  return requestId.slice(0, 12);
}

export function withReference(
  message: LocalizedText,
  requestId?: string,
): LocalizedText {
  return (m, locale) =>
    localize(message, m, locale) +
    (requestId ? m.requestReference(shortReference(requestId)) : "");
}

const retry = (message: LocalizedText): SearchErrorPolicy => ({
  recovery: "retry",
  message,
});
const reset = (message: LocalizedText): SearchErrorPolicy => ({
  recovery: "reset",
  message,
});

function quotaPolicy(error: ApiError, access: Access | null) {
  const anonymousMessage = anonymousQuotaMessage(
    error.code,
    access?.limits.window_seconds ?? null,
  );
  if (anonymousMessage) return retry(anonymousMessage);
  if (error.code === "quota_exceeded") return retry((m) => m.newSearchQuota);
  if (error.code === "session_capacity") return retry((m) => m.searchCapacity);
  if (error.code === "session_busy") return retry((m) => m.searchesRunning);
  if (error.code === "rate_limited") return retry((m) => m.rateLimit);
  return retry((m) => m.searchBusy);
}

function invalidRequestPolicy(error: ApiError) {
  if (error.code === "invalid_timezone") return retry((m) => m.invalidTimezone);
  if (error.code === "invalid_search_anyway")
    return retry((m) => m.searchAnywayExpired);
  if (error.code === "invalid_condition_id")
    return reset((m) => m.conditionExpired);
  if (error.code === "earlier_search_unavailable")
    return retry((m) => m.earlierSearchUnavailable);
  if (error.code === "invalid_condition_edit")
    return retry((m) => m.invalidCondition);
  if (error.code === "invisible_characters")
    return retry((m) => m.invisibleCharacters);
  return retry((m) => m.invalidQuery);
}

function unavailablePolicy(error: ApiError, hasResults: boolean) {
  if (isPublicEntryMaintenance(error)) return retry(maintenanceMessage(error));
  return retry((m) =>
    hasResults ? m.followUpUnavailable : m.searchUnavailable,
  );
}

function searchPolicy(
  error: unknown,
  access: Access | null,
  hasResults: boolean,
): SearchErrorPolicy {
  if (error instanceof InvalidTurnResponse)
    return reset((m) => m.unreadableReply);
  if (error instanceof UnconfirmedTurn) return reset((m) => m.replyUnknown);
  if (!(error instanceof ApiError)) return reset((m) => m.searchDisconnected);
  if (isAttemptCapacity(error)) return retry((m) => m.retryTrackingExhausted);
  if (isVerificationRequired(error))
    return retry((m) => m.verificationRetryLater);
  if (error.status === 502 || error.status === 503 || error.status === 504)
    return unavailablePolicy(error, hasResults);
  return refusalPolicy(error, access);
}

function refusalPolicy(error: ApiError, access: Access | null) {
  switch (error.status) {
    case 400:
    case 403:
    case 421:
      return retry((m) => m.requestRefused);
    case 408:
      return retry((m) => m.turnNotAdmitted);
    case 413:
      return retry((m) => m.requestTooLarge);
    case 410:
      if (error.code === "session_expired")
        return reset((m) => m.sessionExpired);
      if (error.code === "turn_limit") return reset((m) => m.turnLimit);
      return reset((m) => m.searchOutOfSync);
    case 409:
      if (error.code === "public_entry_contract_changed")
        return retry((m) => m.entryContractChanged);
      return reset((m) => m.searchOutOfSync);
    case 401:
      return reset((m) => m.searchOutOfSync);
    case 429:
      return quotaPolicy(error, access);
    case 422:
      return invalidRequestPolicy(error);
    default:
      return reset((m) => m.replyUnknown);
  }
}

export function isAttemptCapacity(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === "attempt_capacity"
  );
}

export function isSessionChanged(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === "session_changed"
  );
}
