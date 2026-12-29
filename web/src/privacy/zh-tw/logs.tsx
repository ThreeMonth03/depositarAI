import { Limit } from "../../page-parts";
import type { Facts } from "../facts";
import { Period } from "../parts";

export const accessLogs = ({
  keepsAddresses,
  accessKept,
  days,
  features,
}: Facts) => ({
  id: "access-logs",
  heading: "連線紀錄",
  content: (
    <>
      <p>
        網站的服務會記錄每次連線的結果和處理時間，用來維護服務和調查異常情形。
      </p>
      {keepsAddresses === false ? (
        <p data-promise="logs-without-address">
          紀錄不包含 IP 位址、瀏覽器的版本資訊、完整網址、提問和 Cookie。
        </p>
      ) : (
        <p data-promise="logs-without-questions">
          {keepsAddresses &&
            "紀錄包含 IP 位址、瀏覽器的版本資訊和請求編號，可以和搜尋紀錄互相對照。"}
          紀錄不包含完整網址、提問和 Cookie。
        </p>
      )}
      <h3>記錄的欄位和保存範圍</h3>
      <p>
        所有紀錄都有請求編號、HTTP
        狀態碼和處理時間。依服務不同，還有事件類型和網站功能的類別，或 HTTP
        方法。
        {features.public_entry && (
          <>
            部分紀錄另有網路代碼、抽樣計數、封鎖標記，或請求轉送到其他服務時的編號。網路代碼的算法與提問次數相同，但金鑰每{" "}
            <Limit name="sourceKeyHours" />
            更換。
          </>
        )}
      </p>
      {accessKept && (
        <p>
          集中保存在 Loki
          的，只有請求速度過快、超過次數上限、驗證失敗、其他服務發生錯誤和異常流量的紀錄
          {keepsAddresses && "，以及上述包含 IP 位址的紀錄"}
          {days && (
            <>
              ，期限為 <Period of="access" days={days.access} exact />
            </>
          )}
          。
        </p>
      )}
    </>
  ),
});

export const abuse = {
  id: "abuse-audit",
  heading: "異常流量與暫時封鎖",
  content: (
    <>
      <p>
        為了防止濫用，網站會短暫計算異常的請求。驗證失敗、超過個人的次數上限，或提出不安全的要求達到一定次數時，可能暫時封鎖{" "}
        <Limit name="abuseBlockMinutes" />
        。重複送出相同的提問只會留下紀錄，不會封鎖。
      </p>
      <h3>辨識、計數和記錄方式</h3>
      <p>
        網站的入口在記憶體中使用完整的 IP
        位址，限制同時連線數和請求速度。封鎖則以 IP 位址加上驗證編號或通行
        Cookie
        的雜湊值辨認，因此不影響同一個網路的其他訪客。比對重複的提問時，網站會先將提問整理成統一的寫法，再換算成有金鑰的短期代碼。
      </p>
      <p data-promise="blocks-only-in-memory">
        計數和封鎖狀態只存放在記憶體。異常計數最長{" "}
        <Limit name="abuseCountMinutes" />
        ，抽樣計數 <Limit name="abuseSampleMinutes" />。
      </p>
      <p>
        封鎖和重複的提問會留下紀錄，包含觸發的規則、請求編號、由完整 IP
        位址和金鑰算出的短期代碼，以及封鎖秒數。速度過快、超過上限或遭封鎖的請求只抽樣記錄。這些紀錄的期限與連線紀錄相同。
      </p>
    </>
  ),
};

export const logFiles = ({ days, accessKept }: Facts) => ({
  id: "source-logs",
  heading: "服務的紀錄檔",
  content: (
    <>
      <p data-promise="log-files-by-size">
        {days === null
          ? "搜尋紀錄和連線紀錄只留在產生紀錄的服務中。"
          : `搜尋紀錄和連線紀錄${accessKept ? "除了集中保存，也" : ""}會留在產生紀錄的服務中。`}
        每個容器最多保留 <Limit name="logFiles" /> 個檔案，每個{" "}
        <Limit name="logFileMebibytes" />
        ，寫滿後換用新檔。
      </p>
      <p data-promise="last-log-file">
        系統每天刪除超過 <Limit name="logFileHours" />
        沒有寫入的舊檔。使用中的檔案沒有固定的天數上限。容器停止後，最後一個檔案會留到容器被替換或移除為止。如果對外入口使用另外的主機，該主機也有紀錄檔，同樣依大小更換。
      </p>
      <p>可以查看的人，是有權讀取伺服器紀錄檔的維護者和指定的事件處理人員。</p>
    </>
  ),
});

export const metrics = ({ days, features }: Facts) => ({
  id: "metrics",
  heading: "用量與效能統計",
  content: (
    <>
      <p data-promise="metrics-without-persons">
        網站會統計提問次數、處理時間、點選和回饋等數字，用來掌握運作情形。統計不包含提問、IP
        位址和訪客代碼。
      </p>
      <h3>統計項目和保存期限</h3>
      <p>
        統計項目還有結果狀態、
        {!features.literal_search && "各類拒絕、請你補充說明的次數、後續提問、"}
        沒有結果或只有較不相關結果的比例、套用的地理條件，以及未能寫入的紀錄。
        {features.ai_summary && "AI 摘要的次數會依結果統計。"}
        {!features.literal_search && "再次詢問語言模型的次數會依原因統計。"}
        {features.public_entry &&
          "人機驗證、入口拒絕、暫時封鎖、錯誤和異常流量，也各有請求和事件的總數。"}
      </p>
      <p>
        統計保存在私有的監控系統 Prometheus
        {days && (
          <>
            ，期限為 <Period of="metrics" days={days.metrics} exact />
          </>
        )}
        。監控儀表板上的事件註記最多保留 <Limit name="dashboardNoteDays" />
        ，警示通知紀錄保留 <Limit name="alarmRecordDays" />。
      </p>
    </>
  ),
});
