import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import type { TurnWait } from "./api/turn";
import { sentenceAfter, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { reasons } from "./search/sending";

export function progressPhase(waiting: TurnWait | null, m: Messages): string {
  if (waiting?.kind === "recover") return m.reconnectHint;
  if (waiting?.kind === "reconnect") return m.progressReconnect;
  if (waiting?.kind === "busy") {
    const { seconds, retry, attempts } = waiting;
    return `${m.progressBusy} ${m.busyHint(seconds, retry, attempts)}`;
  }
  return m.progressSearching;
}

export function StopWaiting({ stop }: { stop: () => void }) {
  const m = useMessages();
  return (
    <button type="button" className="pill" onClick={stop}>
      {m.progressStop}
    </button>
  );
}

export function SearchProgress({
  visible,
  hasNotice,
  canDraft,
  phase,
  waiting,
  onStop,
}: {
  visible: boolean;
  /** The page keeps a notice below this in view, and so this too. */
  hasNotice: boolean;
  canDraft: boolean;
  phase: string;
  waiting: TurnWait | null;
  onStop: () => void;
}) {
  const messages = useMessages();
  const [seconds, setSeconds] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  const stop = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    // Keep a keyboard target until the new heading replaces the progress.
    if (visible && document.activeElement?.matches(".restore-search"))
      stop.current?.focus();
  }, [visible]);
  const scroll = useEffectEvent(() => {
    if (!hasNotice) panel.current?.scrollIntoView({ block: "end" });
  });
  useEffect(() => {
    if (!visible) return undefined;
    const frame = requestAnimationFrame(() => {
      scroll();
    });
    return () => cancelAnimationFrame(frame);
  }, [visible]);
  useEffect(() => {
    const start = performance.now();
    const timer = setInterval(
      () => setSeconds(Math.floor((performance.now() - start) / 1000)),
      1000,
    );
    return () => clearInterval(timer);
  }, []);
  return (
    <div className="search-progress" ref={panel}>
      <div className="progress">
        <span className="pulse" aria-hidden="true" />
        <span id={reasons.progress} aria-hidden="true">
          {waiting?.kind === "busy" ? messages.progressBusy : phase}
        </span>
        <span className="elapsed" role="timer" aria-live="off">
          {messages.progressElapsed(seconds)}
        </span>
        <button ref={stop} type="button" className="pill" onClick={onStop}>
          {messages.progressStop}
        </button>
      </div>
      {waiting && waiting.kind !== "recover" && (
        <p className="progress-hint">
          {waiting.kind !== "busy"
            ? messages.reconnectHint
            : messages.busyHint(
                waiting.seconds,
                waiting.retry,
                waiting.attempts,
              )}
        </p>
      )}
      <p aria-live="polite" aria-atomic="true">
        {canDraft && seconds >= 20 && messages.progressKeepQuestion}
      </p>
    </div>
  );
}

export function RetryAnnouncement({
  left,
  message,
}: {
  left: number;
  message: string;
}) {
  // Only a wait seen here can end here. Keep the words spoken at that
  // instant so changing the page language cannot announce them again.
  const [spoken, setSpoken] = useState<string | null>(left > 0 ? null : "");
  if (left > 0 && spoken !== null) setSpoken(null);
  if (left === 0 && spoken === null) setSpoken(message);
  return (
    <span className="sr-only" aria-live="polite">
      {spoken}
    </span>
  );
}

export function RetryCountdown({ left, id }: { left: number; id: string }) {
  const m = useMessages();
  return (
    <>
      <p id={id} className="retry-countdown" aria-hidden="true">
        {left > 0 ? m.retryLater(left) : m.retryNow}
      </p>
      <RetryAnnouncement left={left} message={m.retryNow} />
    </>
  );
}

/** Use the same clock for the countdown and the retry button. */
export function useRetryCountdown(until?: number | null) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (until == null) return undefined;
    const timer = setInterval(() => {
      const time = Date.now();
      setNow(time);
      if (time >= until) clearInterval(timer);
    }, 500);
    return () => clearInterval(timer);
  }, [until]);
  return until == null ? 0 : Math.max(0, Math.ceil((until - now) / 1000));
}

/** The wait for a screen reader, which hears no countdown. It stays as it was
 * when the message came, so that nothing reads each second, and goes at the end.
 */
export function SpokenWait({ said, until }: { said: string; until: number }) {
  const m = useMessages();
  const left = useRetryCountdown(until);
  const [atFirst] = useState(left);
  if (!left) return null;
  return (
    <span className="sr-only">
      {sentenceAfter(said, m.retryLater(atFirst))}
    </span>
  );
}
