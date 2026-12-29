import { useEffect, useId, useRef, useState } from "react";

import type { SiteNotice } from "./api/endpoints";
import { useClipped } from "./clipped";
import { useLocale, useMessages } from "./locale";
import { BusyNotice } from "./search-progress";

export function SearchAccess({
  status,
  stop,
  sendWhenReady,
  maintenance,
  phase,
  interrupted,
  condition,
  retryVerification,
  confirmVerification,
  cancelVerification,
  recheck,
}: {
  status: "checking" | "ready" | "verify" | "unavailable" | "maintenance";
  stop: (() => void) | null;
  sendWhenReady: boolean;
  maintenance: string;
  phase?: "automatic" | "required" | "storage-unavailable" | "leaving";
  interrupted: boolean;
  condition: boolean;
  retryVerification: () => void;
  confirmVerification: () => void;
  cancelVerification: () => void;
  recheck: () => void;
}) {
  const messages = useMessages();
  if (status === "checking") {
    const checking = sendWhenReady
      ? messages.accessWillSend
      : messages.accessChecking;
    return (
      <p className="access-status" role="status">
        {stop ? <BusyNotice stop={stop} /> : checking}
      </p>
    );
  }
  if (status === "unavailable" || status === "maintenance")
    return (
      <div
        className={`state-notice ${status === "maintenance" ? "info" : "error"} access-unavailable`}
        role="alert"
      >
        <span>
          {status === "maintenance" ? maintenance : messages.accessUnavailable}
          {sendWhenReady && " " + messages.accessNotSent}
        </span>
        <button className="pill" onClick={recheck}>
          {messages.accessRecheck}
        </button>
      </div>
    );
  if (phase === "automatic" || phase === "leaving")
    return (
      <p className="access-status" role="status">
        {messages.verifying}
      </p>
    );
  if (phase === "storage-unavailable")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>{messages.verificationDraftUnavailable}</span>
        <button className="pill" onClick={confirmVerification}>
          {messages.verificationContinue}
        </button>
        <button className="text-action" onClick={cancelVerification}>
          {messages.cancel}
        </button>
      </div>
    );
  if (status === "verify" || phase === "required")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          {condition && messages.verificationConditionsUnchanged}
          {interrupted
            ? messages.verificationInterrupted
            : messages.verificationFailed}
        </span>
        <button className="pill" onClick={retryVerification}>
          {messages.verificationRetry}
        </button>
      </div>
    );
  return null;
}

const noticeStorageKey = "depositar.site-notice.dismissed";

export function SiteNoticeBanner({
  notice,
  onDismiss,
}: {
  notice: SiteNotice;
  onDismiss: () => void;
}) {
  const messages = useMessages();
  const locale = useLocale();
  const end = Date.parse(notice.end);
  const id = JSON.stringify(notice);
  const textId = useId();
  const textRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [hidden, setHidden] = useState(() => {
    if (end <= Date.now()) return true;
    try {
      return sessionStorage.getItem(noticeStorageKey) === id;
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (hidden) return undefined;
    let timeout: ReturnType<typeof setTimeout>;
    function scheduleExpiry() {
      const remaining = end - Date.now();
      if (remaining <= 0) setHidden(true);
      else
        timeout = setTimeout(scheduleExpiry, Math.min(remaining, 2 ** 31 - 1));
    }
    scheduleExpiry();
    return () => clearTimeout(timeout);
  }, [end, hidden]);

  const clipped = useClipped(textRef, !expanded && !hidden);
  if (hidden) return null;
  const noticeTime = new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
    hourCycle: "h23",
  });
  return (
    <aside
      className="state-notice site-notice"
      aria-label={messages.siteNotice}
    >
      <div className="site-notice-content" role="status">
        <div className="site-notice-meta">
          <strong>
            {notice.kind === "scheduled"
              ? messages.noticeScheduled
              : messages.noticeDegraded}
          </strong>
          <span>
            {noticeTime.formatRange(new Date(notice.start), new Date(end))}
          </span>
        </div>
        <div
          id={textId}
          ref={textRef}
          className={expanded ? undefined : "site-notice-clamped"}
        >
          {notice.text}
        </div>
      </div>
      <div className="site-notice-actions">
        {clipped && (
          <button
            type="button"
            className="text-action"
            aria-expanded={expanded}
            aria-controls={textId}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? messages.noticeLess : messages.noticeMore}
            <span className="disclosure-caret" aria-hidden="true">
              ▾
            </span>
          </button>
        )}
        <button
          type="button"
          className="text-action"
          aria-label={messages.noticeDismiss}
          onClick={() => {
            try {
              sessionStorage.setItem(noticeStorageKey, id);
            } catch {
              // Keep the dismissal in this page when storage is unavailable.
            }
            setHidden(true);
            onDismiss();
          }}
        >
          {messages.close}
        </button>
      </div>
    </aside>
  );
}
