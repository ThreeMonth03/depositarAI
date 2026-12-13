import { useEffect, useRef, useState } from "react";
import type { TurnWait } from "./api";

function hint(waiting: TurnWait | null): string | undefined {
  if (waiting?.kind === "reconnect") return "正在確認這輪搜尋，請稍候。";
  if (waiting?.kind === "busy")
    return (
      `約 ${waiting.seconds} 秒後自動重試` +
      `（第 ${waiting.retry}／${waiting.attempts} 次），不需要重新送出。`
    );
}

export function SearchProgress({
  visible,
  waiting,
  onStop,
}: {
  visible: boolean;
  waiting: TurnWait | null;
  onStop: () => void;
}) {
  const [seconds, setSeconds] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!visible) return;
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
            ? "連線中斷，正在重新連線…"
            : waiting?.kind === "busy"
              ? "搜尋服務忙碌"
              : "正在處理你的搜尋"}
        </span>
        <span className="elapsed" aria-hidden="true">
          已等候 {seconds} 秒
        </span>
      </div>
      {waiting && <p className="progress-hint">{hint(waiting)}</p>}
      <button type="button" className="show-more-results" onClick={onStop}>
        停止等待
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
      {left > 0
        ? `約 ${left} 秒後再按「重試這次搜尋」。`
        : "現在可以按「重試這次搜尋」。"}
    </p>
  );
}
