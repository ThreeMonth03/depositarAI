import { useEffect, useLayoutEffect, useRef, useState } from "react";

import type { TurnWait } from "./api/turn";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

export function progressPhase(waiting: TurnWait | null, m: Messages): string {
  if (waiting?.kind === "recover") return m.reconnectHint;
  if (waiting?.kind === "reconnect") return m.progressReconnect;
  if (waiting?.kind === "busy") {
    const { seconds, retry, attempts } = waiting;
    return `${m.progressBusy} ${m.busyHint(seconds, retry, attempts)}`;
  }
  return m.progressSearching;
}

export function SearchProgress({
  visible,
  phase,
  waiting,
  onStop,
}: {
  visible: boolean;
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
  useEffect(() => {
    if (!visible) return undefined;
    const frame = requestAnimationFrame(() => {
      panel.current?.scrollIntoView({ block: "end" });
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
        <span aria-hidden="true">
          {waiting?.kind === "busy" ? messages.progressBusy : phase}
        </span>
        <span className="elapsed" role="timer" aria-live="off">
          {messages.progressElapsed(seconds)}
        </span>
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
      <p className="progress-reminder" aria-live="polite" aria-atomic="true">
        {seconds >= 20 &&
          waiting?.kind !== "recover" &&
          messages.progressKeepQuestion}
      </p>
      <button
        ref={stop}
        type="button"
        className="show-more-results"
        onClick={onStop}
      >
        {messages.progressStop}
      </button>
      <div className="skeleton" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
    </div>
  );
}

export function RetryCountdown({ left }: { left: number }) {
  const m = useMessages();
  return (
    <>
      <p className="retry-countdown" aria-hidden="true">
        {left > 0 ? m.retryLater(left) : m.retryNow}
      </p>
      <span className="sr-only" aria-live="polite">
        {left === 0 && m.retryNow}
      </span>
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
