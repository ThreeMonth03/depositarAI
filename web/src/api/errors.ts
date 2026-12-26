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

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: ErrorCode,
    public retryAfterSeconds?: number,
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
    if (until === undefined || until <= Date.now()) return m.maintenance;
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
  if (!(error instanceof ApiError) || !error.requestId) return policy;
  return {
    ...policy,
    message: withReference(policy.message, error.requestId),
  };
}

export function withReference(
  message: LocalizedText,
  requestId?: string,
): LocalizedText {
  if (!requestId) return message;
  const code = requestId.slice(0, 12);
  return (m, locale) => localize(message, m, locale) + m.requestReference(code);
}

function searchPolicy(
  error: unknown,
  access: Access | null,
  hasResults: boolean,
): SearchErrorPolicy {
  if (error instanceof ApiError) {
    if (isAttemptCapacity(error))
      return {
        recovery: "retry",
        message: (m) => m.retryTrackingExhausted,
      };
    if (isVerificationRequired(error))
      return {
        recovery: "retry",
        message: (m) => m.verificationRetryLater,
      };

    const anonymousMessage = anonymousQuotaMessage(
      error.code,
      access?.limits.window_seconds ?? null,
    );
    if (error.status === 429 && anonymousMessage)
      return {
        recovery: "retry",
        message: (m, locale) =>
          localize(anonymousMessage, m, locale) +
          (error.retryAfterSeconds === undefined
            ? m.retryLaterSuffix
            : m.retryHint(error.retryAfterSeconds)),
      };
    switch (error.status) {
      case 400:
      case 403:
        return { recovery: "retry", message: (m) => m.requestRefused };
      case 413:
        return { recovery: "retry", message: (m) => m.requestTooLarge };
      case 410:
        if (error.code === "session_expired")
          return { recovery: "reset", message: (m) => m.sessionExpired };
        if (error.code === "turn_limit")
          return { recovery: "reset", message: (m) => m.turnLimit };
        return { recovery: "reset", message: (m) => m.searchOutOfSync };
      case 401:
      case 409:
        return {
          recovery: "reset",
          message: (m) => m.searchOutOfSync,
        };
      case 429:
        if (error.code === "quota_exceeded")
          return {
            recovery: "retry",
            message: (m) => m.newSearchQuota(error.retryAfterSeconds),
          };
        if (error.code === "session_capacity")
          return {
            recovery: "retry",
            message: (m) => m.searchCapacity,
          };
        if (error.code === "session_busy")
          return {
            recovery: "retry",
            message: (m) => m.searchesRunning,
          };
        if (error.code === "rate_limited")
          return {
            recovery: "retry",
            message: (m) => m.rateLimit(error.retryAfterSeconds),
          };
        return {
          recovery: "retry",
          message: (m) => m.searchBusy,
        };
      case 422:
        if (error.code === "invalid_timezone")
          return { recovery: "retry", message: (m) => m.invalidTimezone };
        if (error.code === "invalid_search_anyway")
          return {
            recovery: "retry",
            message: (m) => m.searchAnywayExpired,
          };
        if (error.code === "invalid_condition_id")
          return {
            recovery: "reset",
            message: (m) => m.conditionExpired,
          };
        if (error.code === "earlier_search_unavailable")
          return {
            recovery: "retry",
            message: (m) => m.earlierSearchUnavailable,
          };
        if (error.code === "invalid_condition_edit")
          return {
            recovery: "retry",
            message: (m) => m.invalidCondition,
          };
        return {
          recovery: "retry",
          message: (m) => m.invalidQuery,
        };
      case 502:
      case 503:
      case 504:
        if (isPublicEntryMaintenance(error))
          return {
            recovery: "retry",
            message: maintenanceMessage(error),
          };
        if (error.code === "session_store_unavailable")
          return {
            recovery: "reset",
            message: (m) => m.sessionStoreUnavailable,
          };
        return {
          recovery: "retry",
          message: (m) =>
            hasResults ? m.followUpUnavailable : m.searchUnavailable,
        };
    }
  }
  return {
    recovery: "reset",
    message: (m) => m.searchDisconnected,
  };
}

// A busy refusal means the service did not admit the request. The public
// entrance returns the quota it counted for that reply.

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
