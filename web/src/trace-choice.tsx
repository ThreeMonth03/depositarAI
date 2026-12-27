import type { ReactNode } from "react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef } from "react";

import type { CaptureStatus, TracePolicy, TraceStatus } from "./api/endpoints";
import { consentVersion } from "./api/endpoints";
import { traceRetentionPeriod, useLocale, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { besideSearch, siteHref } from "./site-chrome";
import { siteFeaturesOf } from "./site-features";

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
  canAsk: boolean,
  m: Messages,
): string {
  switch (trace.deletion_status) {
    case "complete":
      return m.traceDeletionComplete;
    case "pending":
      return canAsk ? m.traceDeletionPending : m.traceDeletionPendingContact;
    case "unavailable":
      return canAsk ? m.traceDeletionRetry : m.traceDeletionContact;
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
  isOwnRecord,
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
  /** The page can still ask about this record with the key of its search. */
  isOwnRecord: boolean;
  locked: boolean;
  withdrawing: boolean;
  withdraw: () => void;
}) {
  const m = useMessages();
  const locale = useLocale();
  const canWithdraw =
    isOwnRecord &&
    !!trace?.shared_search_id &&
    (trace.enabled ||
      error ||
      ["pending", "unavailable"].includes(trace.deletion_status));
  const status = useRef<HTMLDivElement>(null);
  const withdrawingFocus = useRef(false);
  useLayoutEffect(() => {
    if (!canWithdraw && withdrawingFocus.current) {
      withdrawingFocus.current = false;
      status.current?.focus();
    }
  }, [canWithdraw]);
  const hasTrace = !!trace?.shared_search_id;
  if (!policy) return null;
  const canShare =
    policy.available && !!policy.consent_versions?.includes(consentVersion);
  const unavailable =
    siteFeaturesOf(policy).sharing &&
    !policy.available &&
    policy.unavailable_reason;
  // While a question runs, "New search" needs the room. An offer that nobody
  // took would only come and go again, and move the page twice.
  const canOffer = canShare && !hasSession && (selected || !locked);
  if (!canOffer && !hasTrace && !error && !unavailable) return null;
  const showChoice = canShare || hasTrace || error;
  const label = error
    ? m.traceNeedsAttention
    : trace?.enabled
      ? m.traceSharingOn
      : selected && !hasTrace
        ? m.traceSharingSelected
        : hasTrace
          ? m.traceStatus
          : m.helpImprove;
  return (
    <TraceDisclosure
      key={trace?.shared_search_id}
      label={label}
      heading={m.helpImprove}
      closeLabel={m.traceClose}
    >
      {unavailable && (
        <p>
          {unavailable === "deletion_contact_missing"
            ? m.traceDeletionContactMissing
            : m.traceUnavailable}
        </p>
      )}
      {showChoice && (
        <>
          <p>{m.traceSummary(policy.operator?.name)}</p>
          <p>
            {m.traceRetention(
              traceRetentionPeriod(locale, policy.retention_days),
            )}
          </p>
          <p>{m.traceWarning}</p>
          <label className="trace-opt-in">
            <input
              type="checkbox"
              checked={selected}
              onChange={(event) => setSelected(event.target.checked)}
              disabled={locked || hasSession || !canShare}
            />
            {m.traceConsent}
          </label>
        </>
      )}
      {trace?.shared_search_id && (
        <div
          className="trace-state"
          aria-live="polite"
          ref={status}
          tabIndex={-1}
        >
          <p>{deletionMessage(trace, isOwnRecord, m)}</p>
          <p className="trace-id">{m.traceId(trace.shared_search_id)}</p>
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
          onFocus={() => {
            withdrawingFocus.current = true;
          }}
          onBlur={() => {
            withdrawingFocus.current = false;
          }}
          onClick={() => {
            if (!withdrawing) withdraw();
          }}
          aria-disabled={withdrawing}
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
      <a
        className="trace-details-link"
        href={siteHref("/privacy#test-records")}
        {...besideSearch(hasSession || hasTrace)}
      >
        {m.traceFullDetails}
      </a>
    </TraceDisclosure>
  );
}

function TraceDisclosure({
  label,
  heading,
  closeLabel,
  children,
}: {
  label: string;
  heading: string;
  closeLabel: string;
  children: ReactNode;
}) {
  const disclosure = useRef<HTMLDetailsElement>(null);
  const trigger = useRef<HTMLElement>(null);
  const headingId = useId();

  useLayoutEffect(() => {
    const details = disclosure.current;
    return () => {
      // An ordinary search removes the offer to share its record.
      if (details?.contains(document.activeElement)) {
        details.parentElement
          ?.querySelector<HTMLElement>(".help-link")
          ?.focus();
      }
    };
  }, []);

  const close = useCallback(() => {
    if (disclosure.current) disclosure.current.open = false;
    trigger.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    const details = disclosure.current;
    if (!details) return undefined;
    const dismissOutside = (event: MouseEvent) => {
      if (
        details.open &&
        event.target instanceof Node &&
        !details.contains(event.target)
      ) {
        const focused = document.activeElement;
        if (!focused || focused === document.body || details.contains(focused))
          close();
        else details.open = false;
      }
    };
    const dismissOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && details.open && !event.defaultPrevented) {
        event.preventDefault();
        close();
      }
    };
    document.addEventListener("click", dismissOutside);
    document.addEventListener("keydown", dismissOnEscape);
    return () => {
      document.removeEventListener("click", dismissOutside);
      document.removeEventListener("keydown", dismissOnEscape);
    };
  }, [close]);

  return (
    <details
      className="trace-choice header-disclosure"
      ref={disclosure}
      // The open panel would cover what the Tab key reaches next.
      onBlur={({ currentTarget, relatedTarget }) => {
        if (relatedTarget && !currentTarget.contains(relatedTarget))
          currentTarget.open = false;
      }}
    >
      <summary
        ref={trigger}
        onClick={(event) => {
          if (disclosure.current?.open)
            event.currentTarget.focus({ preventScroll: true });
        }}
      >
        <span>{label}</span>
        <span className="disclosure-caret" aria-hidden="true">
          ▾
        </span>
      </summary>
      <div className="header-panel" role="group" aria-labelledby={headingId}>
        <div className="trace-sheet-header">
          <h2 id={headingId}>{heading}</h2>
          <button
            className="trace-close"
            type="button"
            aria-label={closeLabel}
            onClick={close}
          >
            ×
          </button>
        </div>
        {children}
      </div>
    </details>
  );
}
