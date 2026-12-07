import type { Access } from "./api";
import { PUBLIC_ENTRY_MAINTENANCE_MESSAGE } from "./api";

function allowance(limits: Access["limits"]): string {
  if (limits.turns === null || limits.window_seconds === null) return "";
  const seconds = limits.window_seconds;
  const window =
    seconds % 3600 === 0
      ? `${seconds / 3600} 小時`
      : seconds % 60 === 0
        ? `${seconds / 60} 分鐘`
        : `${seconds} 秒`;
  return `每 ${window}最多 ${limits.turns} 次搜尋`;
}

export function SearchAccess({
  status,
  info,
  recheck,
}: {
  status: "checking" | "ready" | "verify" | "unavailable" | "maintenance";
  info: Access | null;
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
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          {status === "maintenance"
            ? PUBLIC_ENTRY_MAINTENANCE_MESSAGE
            : "暫時無法確認使用狀態，請稍後再試。"}
        </span>
        <button onClick={recheck}>重新確認</button>
      </div>
    );
  if (status === "verify")
    return (
      <section className="access-notice" aria-labelledby="verify-title">
        <h2 id="verify-title">完成瀏覽器驗證後開始搜尋</h2>
        <p>請在新分頁完成驗證，再回來重新確認。搜尋不會自動送出。</p>
        <div className="access-actions">
          <a
            className="verification-link"
            href="/verify"
            target="_blank"
            rel="noopener noreferrer"
          >
            完成瀏覽器驗證 ↗
          </a>
          <button className="reset" onClick={recheck}>
            驗證後重新確認
          </button>
        </div>
      </section>
    );
  if (!info || info.mode === "private") return null;
  return (
    <div className="access-status access-summary">
      <p>
        訪客使用
        {" · "}
        {allowance(info.limits)}
      </p>
    </div>
  );
}
