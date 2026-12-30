import type { ComponentProps, ReactNode } from "react";
import { useEffect, useId, useRef, useState } from "react";

import type { SiteNotice } from "./api/endpoints";
import { useClipped } from "./clipped";
import { Caret } from "./foldout-label";
import {
  joinSentences,
  localize,
  sentenceAfter,
  useLocale,
  useMessages,
} from "./locale";
import type { Messages } from "./locale-zh-tw";
import { reasons, saysInAccess } from "./search/sending";
import type { SearchSession } from "./search/session";
import { StopWaiting } from "./search-progress";

type AccessSearch = Pick<
  SearchSession,
  "access" | "announced" | "pressed" | "sending" | "setPressed"
>;

/** What happens to a question that the visitor sent too early. */
function pressedLines(search: AccessSearch, m: Messages) {
  const { pressed } = search;
  const unsent = pressed && saysInAccess(search) ? m.accessNotSent : undefined;
  return {
    unsent,
    outcome: pressed?.goesOut ? m.accessWillSend : unsent,
    verified: pressed?.goesOut ? m.verificationWillSend : unsent,
  };
}

/** The text of a notice, and the sentence that Enter adds. As an element of its
 * own, the sentence can go without having the rest read again.
 */
export function NoticeText({ said, added }: { said: string; added?: string }) {
  return (
    <>
      {said}
      {added && <span>{sentenceAfter(said, added)}</span>}
    </>
  );
}

function AccessAlert({
  tone = "error",
  children,
  ...text
}: ComponentProps<typeof NoticeText> & {
  tone?: "error" | "info";
  children: ReactNode;
}) {
  return (
    <div className={`state-notice ${tone} access-unavailable`} role="alert">
      <span id={reasons.access}>
        <NoticeText {...text} />
      </span>
      {children}
    </div>
  );
}

/** What the page says about the check before a visitor can search. Each Enter
 * brings a new element, which is read again.
 */
export function SearchAccess({ search }: { search: AccessSearch }) {
  const messages = useMessages();
  const { access, announced, pressed, setPressed } = search;
  const { status, stop, verification } = access;
  const phase = verification?.phase;
  const { unsent, outcome, verified } = pressedLines(search, messages);
  if (status === "checking") {
    const checking = pressed?.goesOut
      ? messages.accessWillSend
      : messages.accessChecking;
    return (
      <p className="access-status" role="status">
        <span id={reasons.access} key={announced}>
          {stop ? messages.progressBusy : checking}
        </span>{" "}
        {stop && (
          <StopWaiting
            stop={() => {
              setPressed(undefined);
              stop();
            }}
          />
        )}
      </p>
    );
  }
  if (status === "maintenance" || status === "unavailable")
    return (
      <AccessAlert
        key={announced}
        {...(status === "maintenance"
          ? { tone: "info", said: localize(access.maintenance, messages) }
          : { said: messages.accessUnavailable })}
        added={unsent}
      >
        <button className="pill" onClick={access.recheck}>
          {messages.accessRecheck}
        </button>
      </AccessAlert>
    );
  if (phase === "automatic" || phase === "leaving")
    return (
      <p className="access-status" role="status">
        <span id={reasons.access} key={announced}>
          <NoticeText said={messages.verifying} added={outcome} />
        </span>
      </p>
    );
  if (phase === "storage-unavailable")
    return (
      <AccessAlert
        key={announced}
        said={messages.verificationDraftUnavailable}
        added={unsent}
      >
        <button className="pill" onClick={access.confirmVerification}>
          {messages.verificationContinue}
        </button>
        <button className="pill" onClick={access.cancelVerification}>
          {messages.cancel}
        </button>
      </AccessAlert>
    );
  if (status === "verify" || phase === "required") {
    const failed = verification?.interrupted
      ? messages.verificationInterrupted
      : messages.verificationFailed;
    const kept = verification?.condition
      ? messages.verificationConditionsUnchanged
      : "";
    return (
      <AccessAlert
        key={announced}
        said={joinSentences(kept, failed)}
        added={verified}
      >
        <button className="pill" onClick={access.retryVerification}>
          {messages.verificationRetry}
        </button>
      </AccessAlert>
    );
  }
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
