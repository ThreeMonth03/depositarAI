import { PUBLIC_ENTRY_MAINTENANCE_MESSAGE } from "./api";

export function SearchAccess({
  status,
  redirecting,
  interrupted,
  retryVerification,
  recheck,
}: {
  status: "checking" | "ready" | "verify" | "unavailable" | "maintenance";
  redirecting: boolean;
  interrupted: boolean;
  retryVerification: () => void;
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
  if (status === "verify" && redirecting)
    return (
      <p className="access-status" role="status">
        {interrupted
          ? "正在驗證瀏覽器，驗證後會開始新的搜尋對話。"
          : "正在驗證瀏覽器…"}
      </p>
    );
  if (status === "verify")
    return (
      <div className="state-notice error access-unavailable" role="alert">
        <span>
          無法完成瀏覽器驗證。{interrupted && "重新驗證會開始新的搜尋對話。"}
        </span>
        <button onClick={retryVerification}>重新驗證</button>
      </div>
    );
  return null;
}
