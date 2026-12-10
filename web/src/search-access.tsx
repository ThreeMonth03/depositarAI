import { useEffect, useState } from "react";
import type { SiteNotice } from "./api";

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
  if (status === "checking")
    return (
      <p className="access-status" role="status">
        正在確認使用狀態…
      </p>
    );
  if (status === "unavailable" || status === "maintenance")
    return (
      <div
        className={`state-notice ${status === "maintenance" ? "info" : "error"} access-unavailable`}
        role="alert"
      >
        <span>
          {status === "maintenance"
            ? maintenance
            : "暫時無法確認使用狀態，請稍後再試。"}
        </span>
        <button onClick={recheck}>重新確認</button>
      </div>
    );
  if (phase === "automatic" || phase === "leaving")
    return (
      <p className="access-status" role="status">
        正在驗證瀏覽器…
      </p>
    );
  if (phase === "storage-unavailable")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>無法暫存這次的查詢，驗證後請重新輸入</span>
        <button onClick={confirmVerification}>繼續驗證</button>
        <button onClick={cancelVerification}>取消</button>
      </div>
    );
  if (status === "verify" || phase === "required")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          {condition && "條件未套用。"}
          {interrupted
            ? "需要重新完成瀏覽器驗證，驗證後會重新開始搜尋。"
            : "無法完成瀏覽器驗證。請確認瀏覽器允許 cookie 與 JavaScript，再重新驗證。"}
        </span>
        <button onClick={retryVerification}>重新驗證</button>
      </div>
    );
  return null;
}

const noticeStorageKey = "depositar.site-notice.dismissed";
const noticeTime = new Intl.DateTimeFormat("zh-TW", {
  dateStyle: "medium",
  timeStyle: "short",
  hourCycle: "h23",
});

export function SiteNoticeBanner({
  notice,
  onDismiss,
}: {
  notice: SiteNotice;
  onDismiss: () => void;
}) {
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
  return (
    <aside className="state-notice site-notice" aria-label="站台公告">
      <div role="status">
        <strong>{notice.kind === "scheduled" ? "預定維護" : "服務降級"}</strong>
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
        aria-label="關閉公告"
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
