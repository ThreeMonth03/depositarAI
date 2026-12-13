import type { CaptureStatus, TracePolicy, TraceStatus } from "./api";

function captureMessage(status: CaptureStatus): string {
  switch (status) {
    case "ready":
      return "你已同意提供這次搜尋的紀錄。";
    case "queued":
      return "這次提問的紀錄正在等待保存。";
    case "captured":
      return "先前提問的紀錄已保存。";
    case "disabled":
      return "這次搜尋沒有提供紀錄。";
    case "revoked":
      return "後續提問不再記錄。";
    default:
      return "有些紀錄沒能保存。搜尋結果不受影響。";
  }
}

function deletionMessage(trace: TraceStatus, hasSession: boolean): string {
  switch (trace.deletion_status) {
    case "complete":
      return "後續提問不再記錄。已保存的紀錄已刪除。";
    case "pending":
      return hasSession
        ? "後續提問不再記錄。紀錄還在等候刪除，可稍後查看進度。"
        : "後續提問不再記錄。紀錄還在等候刪除，請聯絡維護者確認。";
    case "unavailable":
      return hasSession
        ? "後續提問不再記錄。目前無法完成刪除，請再試一次。"
        : "後續提問不再記錄。目前無法確認是否已刪除，請聯絡維護者。";
    default:
      return captureMessage(trace.capture_status);
  }
}

export function TraceChoice({
  policy,
  selected,
  setSelected,
  trace,
  error,
  hasSession,
  locked,
  withdrawing,
  withdraw,
}: {
  policy: TracePolicy | undefined;
  selected: boolean;
  setSelected: (value: boolean) => void;
  trace: TraceStatus | null;
  error: string;
  hasSession: boolean;
  locked: boolean;
  withdrawing: boolean;
  withdraw: () => void;
}) {
  const hasTrace = !!trace?.test_session_id;
  if (!policy || ((!policy.available || hasSession) && !hasTrace && !error))
    return null;
  const canWithdraw =
    hasSession &&
    !!trace?.test_session_id &&
    (trace.enabled ||
      error ||
      ["pending", "unavailable"].includes(trace.deletion_status));
  return (
    <details
      className="trace-choice header-disclosure"
      name="search-header"
      key={trace?.test_session_id ?? undefined}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !event.currentTarget.open) return;
        event.preventDefault();
        event.currentTarget.open = false;
        event.currentTarget.querySelector("summary")?.focus();
      }}
    >
      <summary>
        <span
          className="trace-indicator"
          aria-hidden="true"
          data-active={selected || trace?.enabled || undefined}
        />
        <span className="trace-label">
          {error
            ? "紀錄需要處理"
            : trace?.enabled
              ? "已同意提供紀錄"
              : hasTrace
                ? "查看紀錄狀態"
                : "協助改進搜尋"}
        </span>
      </summary>
      <div className="header-panel">
        <p>
          {
            "勾選後，維護者會私下保存你這次搜尋的提問和系統處理過程，用來找出搜尋哪裡答錯或不夠好，並改進網站。不勾選也能照常搜尋。"
          }
        </p>
        <p>
          {`紀錄最多保留 ${policy.retention_days} 天。內容包括提問原文、搜尋前後的條件、網站請你補充的問題、找到哪些資料集和排列順序，以及警告訊息和處理時間。`}
        </p>
        {policy.notice_version !== "search-trace-v1" && (
          <p>
            也會保存每個步驟曾考慮的資料集和分數、遮去部分內容後的摘要文字，以及檢查時哪些內容保留、哪些被移除。
          </p>
        )}
        {policy.notice_version === "search-trace-v3" && (
          <p>
            也會保存重新排序時實際使用的搜尋文字（包括譯文），以及用來重現當時排序的版本資料。
          </p>
        )}
        <p>
          {
            "網站不會把登入時用來確認身分的資料或 AI 的內部推理寫進紀錄。紀錄可能含敏感內容，請勿在提問中輸入密碼或其他秘密。紀錄用隨機編號標示，但內容仍可能讓人認出你。"
          }
        </p>
        <p>
          {
            "這次搜尋還有效時，按「撤回並刪除紀錄」就能停止記錄，並要求刪除已保存的內容。請記下紀錄編號。搜尋到期或重新整理頁面後，請把編號提供給維護者，請他們協助刪除。"
          }
        </p>
        <label className="trace-opt-in">
          <input
            type="checkbox"
            checked={selected}
            onChange={(event) => setSelected(event.target.checked)}
            disabled={locked || hasSession || !policy.available}
          />
          我已了解，並同意提供這次搜尋的紀錄
        </label>
        {trace?.test_session_id && (
          <div className="trace-state" aria-live="polite">
            <p>{deletionMessage(trace, hasSession)}</p>
            <p className="trace-id">紀錄編號 {trace.test_session_id}</p>
          </div>
        )}
        {error && (
          <p className="trace-error" role="alert">
            {error}
          </p>
        )}
        {canWithdraw && (
          <button
            className="trace-withdraw"
            onClick={withdraw}
            disabled={withdrawing}
          >
            {withdrawing
              ? "正在處理刪除要求…"
              : error
                ? "重試撤回"
                : trace.enabled
                  ? "撤回並刪除紀錄"
                  : "查看刪除進度"}
          </button>
        )}
      </div>
    </details>
  );
}
