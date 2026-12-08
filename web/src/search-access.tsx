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
