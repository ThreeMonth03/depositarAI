import { useEffect, useState } from "react";
import type { TurnWait } from "./api";

function hint(seconds: number, waiting: TurnWait | null): string {
  if (waiting?.kind === "reconnect") return "正在確認這輪搜尋，請稍候。";
  if (waiting?.kind === "busy")
    return (
      `目前搜尋的人較多，約 ${waiting.seconds} 秒後自動重試` +
      `（第 ${waiting.retry}／${waiting.attempts} 次），不需要重新送出。`
    );
  if (seconds >= 30) return "這次需要多一點時間，請再稍候。";
  if (seconds >= 10)
    return "同時搜尋的人較多時會依序處理，請稍候，不需要重新送出。";
  return "理解需求、尋找資料，再整理成適合探索的結果。";
}

/**
 * Real elapsed time only: the JSON API does not yet emit stage events, and a
 * search waiting in the service's line looks the same as one running.
 */
export function SearchProgress({ waiting }: { waiting: TurnWait | null }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const start = performance.now();
    const timer = setInterval(
      () => setSeconds(Math.floor((performance.now() - start) / 1000)),
      1000,
    );
    return () => clearInterval(timer);
  }, []);
  return (
    <div className="search-progress">
      <div className="progress" role="status">
        <span className="pulse" aria-hidden="true" />
        <span>
          {waiting?.kind === "reconnect"
            ? "連線中斷，正在重新連線…"
            : waiting?.kind === "busy"
              ? "正在等候搜尋名額"
              : "正在處理你的搜尋"}
        </span>
        <span className="elapsed" aria-hidden="true">
          已等候 {seconds} 秒
        </span>
      </div>
      <p className="progress-hint">{hint(seconds, waiting)}</p>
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
  const [left, setLeft] = useState(() => secondsUntil(until));
  useEffect(() => {
    setLeft(secondsUntil(until));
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
      {left > 0
        ? `約 ${left} 秒後再按「重試這次搜尋」。`
        : "現在可以按「重試這次搜尋」。"}
    </p>
  );
}
