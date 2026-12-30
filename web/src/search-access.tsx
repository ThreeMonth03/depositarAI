import { useEffect, useId, useRef, useState } from "react";

import type { SiteNotice } from "./api/endpoints";
import { useClipped } from "./clipped";
import { Caret } from "./foldout-label";
import { localize, useLocale, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import type { SearchSession } from "./search/session";
import { BusyNotice } from "./search-progress";

/** What happens to a question that the visitor sent too early. */
function pressedLines(pressed: SearchSession["pressed"], m: Messages) {
  const unsent = pressed && " " + m.accessNotSent;
  const outcome = pressed?.goesOut ? " " + m.accessWillSend : unsent;
  return { unsent, outcome };
}

/** What the page says about the check before a visitor can search. */
export function SearchAccess({
  search,
}: {
  search: Pick<SearchSession, "access" | "pressed" | "setPressed">;
}) {
  const messages = useMessages();
  const { access, pressed, setPressed } = search;
  const { status, stop, verification } = access;
  const phase = verification?.phase;
  const { unsent, outcome } = pressedLines(pressed, messages);
  if (status === "checking") {
    const checking = pressed?.goesOut
      ? messages.accessWillSend
      : messages.accessChecking;
    return (
      <p className="access-status" role="status">
        {stop ? (
          <BusyNotice
            stop={() => {
              setPressed(undefined);
              stop();
            }}
          />
        ) : (
          checking
        )}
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
          {status === "maintenance"
            ? localize(access.maintenance, messages)
            : messages.accessUnavailable}
          {unsent}
        </span>
        <button className="pill" onClick={access.recheck}>
          {messages.accessRecheck}
        </button>
      </div>
    );
  if (phase === "automatic" || phase === "leaving")
    return (
      <p className="access-status" role="status">
        {messages.verifying}
        {outcome}
      </p>
    );
  if (phase === "storage-unavailable")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          {messages.verificationDraftUnavailable}
          {unsent}
        </span>
        <button className="pill" onClick={access.confirmVerification}>
          {messages.verificationContinue}
        </button>
        <button className="pill" onClick={access.cancelVerification}>
          {messages.cancel}
        </button>
      </div>
    );
  if (status === "verify" || phase === "required")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          {verification?.condition && messages.verificationConditionsUnchanged}
          {verification?.interrupted
            ? messages.verificationInterrupted
            : messages.verificationFailed}
          {outcome}
        </span>
        <button className="pill" onClick={access.retryVerification}>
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
            className="pill"
            aria-expanded={expanded}
            aria-controls={textId}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? messages.noticeLess : messages.noticeMore}
            <Caret />
          </button>
        )}
        <button
          type="button"
          className="pill"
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
