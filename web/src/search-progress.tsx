import { useEffect, useRef, useState } from "react";

import type { TurnWait } from "./api/turn";
import { useMessages } from "./locale";

export function SearchProgress({
  visible,
  waiting,
  onStop,
}: {
  visible: boolean;
  waiting: TurnWait | null;
  onStop: () => void;
}) {
  const messages = useMessages();
  const [seconds, setSeconds] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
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
      <div className="progress" role="status">
        <span className="pulse" aria-hidden="true" />
        <span>
          {waiting?.kind === "reconnect"
            ? messages.progressReconnect
            : waiting?.kind === "busy"
              ? messages.progressBusy
              : messages.progressSearching}
        </span>
        <span className="elapsed" aria-hidden="true">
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
      <button type="button" className="show-more-results" onClick={onStop}>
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
