import { useEffect, useState } from "react";
import type { SiteNotice } from "./api";
import { useLocale, useMessages } from "./locale";

export function SearchAccess({
  status,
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
  if (status === "checking")
    return (
      <p className="access-status" role="status">
        {messages.accessChecking}
      </p>
    );
  if (status === "unavailable" || status === "maintenance")
    return (
      <div
        className={`state-notice ${status === "maintenance" ? "info" : "error"} access-unavailable`}
        role="alert"
      >
        <span>
          {status === "maintenance" ? maintenance : messages.accessUnavailable}
        </span>
        <button onClick={recheck}>{messages.accessRecheck}</button>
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
        <button onClick={confirmVerification}>
          {messages.verificationContinue}
        </button>
        <button onClick={cancelVerification}>{messages.cancel}</button>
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
        <button onClick={retryVerification}>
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
  const [hidden, setHidden] = useState(() => {
    if (end <= Date.now()) return true;
    try {
      return sessionStorage.getItem(noticeStorageKey) === id;
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (hidden) return;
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
      <div role="status">
        <strong>
          {notice.kind === "scheduled"
            ? messages.noticeScheduled
            : messages.noticeDegraded}
        </strong>
        <div>
          <time dateTime={notice.start}>
            {noticeTime.format(new Date(notice.start))}
          </time>
          {" – "}
          <time dateTime={notice.end}>{noticeTime.format(end)}</time>
        </div>
        <div>{notice.text}</div>
      </div>
      <button
        type="button"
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
        ×
      </button>
    </aside>
  );
}
