import { useEffect, useLayoutEffect, useRef, useState } from "react";

import type { TurnWait } from "./api/turn";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

export function progressPhase(waiting: TurnWait | null, m: Messages): string {
  if (waiting?.kind === "reconnect") return m.progressReconnect;
  if (waiting?.kind === "busy") return m.progressBusy;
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
        <span aria-hidden="true">{phase}</span>
        <span className="elapsed" role="timer" aria-live="off">
          {messages.progressElapsed(seconds)}
        </span>
      </div>
      {waiting && (
        <p className="progress-hint">
          {waiting.kind === "reconnect"
            ? messages.reconnectHint
            : messages.busyHint(
                waiting.seconds,
                waiting.retry,
                waiting.attempts,
              )}
        </p>
      )}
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

function secondsUntil(time: number): number {
  return Math.max(0, Math.ceil((time - Date.now()) / 1000));
}

/** Count down a busy refusal's hint before the user sends the search again. */
export function RetryCountdown({ until }: { until: number }) {
  const messages = useMessages();
  const [left, setLeft] = useState(() => secondsUntil(until));
  useEffect(() => {
    const timer = setInterval(() => {
      const next = secondsUntil(until);
      setLeft(next);
      if (next === 0) clearInterval(timer);
    }, 500);
    return () => clearInterval(timer);
  }, [until]);
  // The alert announces the refusal once; the ticking number stays quiet.
  return (
    <p className="retry-countdown" aria-live="off">
      {left > 0 ? messages.retryLater(left) : messages.retryNow}
    </p>
  );
}
