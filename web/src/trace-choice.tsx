import type { CaptureStatus, TracePolicy, TraceStatus } from "./api/endpoints";
import { traceRetentionPeriod, useLocale, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

function captureMessage(status: CaptureStatus, m: Messages): string {
  switch (status) {
    case "ready":
      return m.traceReady;
    case "queued":
      return m.traceQueued;
    case "captured":
      return m.traceCaptured;
    case "disabled":
      return m.traceDisabled;
    case "revoked":
      return m.traceRevoked;
    default:
      return m.traceSaveFailed;
  }
}

function deletionMessage(
  trace: TraceStatus,
  hasSession: boolean,
  m: Messages,
): string {
  switch (trace.deletion_status) {
    case "complete":
      return m.traceDeletionComplete;
    case "pending":
      return hasSession
        ? m.traceDeletionPending
        : m.traceDeletionPendingContact;
    case "unavailable":
      return hasSession ? m.traceDeletionRetry : m.traceDeletionContact;
    default:
      return captureMessage(trace.capture_status, m);
  }
}

export function TraceChoice({
  policy,
  selected,
  setSelected,
  trace,
  error,
  hasSession,
  locked,
  withdrawing,
  withdraw,
}: {
  policy: TracePolicy | undefined;
  selected: boolean;
  setSelected: (value: boolean) => void;
  trace: TraceStatus | null;
  error: string;
  hasSession: boolean;
  locked: boolean;
  withdrawing: boolean;
  withdraw: () => void;
}) {
  const m = useMessages();
  const locale = useLocale();
  const hasTrace = !!trace?.test_session_id;
  if (!policy) return null;
  const unavailable = !policy.available && policy.unavailable_reason;
  if ((!policy.available || hasSession) && !hasTrace && !error && !unavailable)
    return null;
  const showChoice = policy.available || hasTrace || error;
  const canWithdraw =
    hasSession &&
    !!trace?.test_session_id &&
    (trace.enabled ||
      error ||
      ["pending", "unavailable"].includes(trace.deletion_status));
  return (
    <details
      className="trace-choice header-disclosure"
      name="search-header"
      key={trace?.test_session_id ?? undefined}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !event.currentTarget.open) return;
        event.preventDefault();
        event.currentTarget.open = false;
        event.currentTarget.querySelector("summary")?.focus();
      }}
    >
      <summary>
        <span
          className="trace-indicator"
          aria-hidden="true"
          data-active={selected || trace?.enabled || undefined}
        />
        <span className="trace-label">
          {error
            ? m.traceNeedsAttention
            : trace?.enabled
              ? m.traceSharingOn
              : hasTrace
                ? m.traceStatus
                : m.helpImprove}
        </span>
      </summary>
      <div className="header-panel">
        {unavailable && (
          <p>
            {unavailable === "deletion_contact_missing"
              ? m.traceDeletionContactMissing
              : m.traceUnavailable}
          </p>
        )}
        {showChoice && (
          <>
            <p>{m.tracePurpose}</p>
            <p>
              {m.traceRetention(
                traceRetentionPeriod(locale, policy.retention_days),
              )}
            </p>
            <p>{m.traceSensitiveData}</p>
            <p>{m.traceContents}</p>
            {policy.notice_version !== "search-trace-v1" && (
              <p>{m.traceDetailedSteps}</p>
            )}
            {policy.notice_version === "search-trace-v3" && (
              <p>{m.traceRanking}</p>
            )}
            <p>{m.traceDeleteHelp}</p>
            {policy.deletion_contact && <p>{m.traceDeletionViaPrivacy}</p>}
            <label className="trace-opt-in">
              <input
                type="checkbox"
                checked={selected}
                onChange={(event) => setSelected(event.target.checked)}
                disabled={locked || hasSession || !policy.available}
              />
              {m.traceConsent}
            </label>
          </>
        )}
        {trace?.test_session_id && (
          <div className="trace-state" aria-live="polite">
            <p>{deletionMessage(trace, hasSession, m)}</p>
            <p className="trace-id">{m.traceId(trace.test_session_id)}</p>
          </div>
        )}
        {error && (
          <p className="trace-error" role="alert">
            {error}
          </p>
        )}
        {canWithdraw && (
          <button
            className="trace-withdraw"
            onClick={withdraw}
            disabled={withdrawing}
          >
            {withdrawing
              ? m.traceDeleting
              : error
                ? m.traceRetryWithdrawal
                : trace.enabled
                  ? m.traceWithdraw
                  : m.traceCheckDeletion}
          </button>
        )}
      </div>
    </details>
  );
}
