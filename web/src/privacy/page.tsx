import type { ReactNode } from "react";
import { useEffect, useLayoutEffect, useState } from "react";

import type { TracePolicy } from "../api/endpoints";
import { requestTracePolicy } from "../api/endpoints";
import { inUnit } from "../duration";
import limits from "../generated/limits";
import { traceRetentionPeriod, useLocale, useMessages } from "../locale";
import { TabbedPage } from "../tabbed-page";
import type { RetentionKey } from "./policy";
import { retentionPeriods } from "./policy";

export default function PrivacyPage() {
  const locale = useLocale();
  const m = useMessages();
  const copy = locale === "en" ? en : zhTW;
  const [tracePolicy, setTracePolicy] = useState<Policy>();

  useEffect(() => {
    let active = true;
    void requestTracePolicy().then(
      (policy) => {
        if (active) setTracePolicy(policy);
      },
      () => {
        if (active) setTracePolicy(null);
      },
    );
    return () => {
      active = false;
    };
  }, []);

  useLayoutEffect(() => {
    document.documentElement.lang = locale;
    document.title = `${m.privacyTitle} | depositar AI`;
  }, [locale, m.privacyTitle]);

  return (
    <TabbedPage
      title={m.privacyTitle}
      groups={copy.tabs.map(({ label, intro, entries }) => ({
        label,
        intro,
        sections: entries.map((entry) => ({
          id: entry.id,
          heading: entry.heading,
          content: (
            <>
              <p>{entry.lead}</p>
              {entry.id === "test-records" ? (
                <TestRecords entry={entry} copy={copy} policy={tracePolicy} />
              ) : (
                <>
                  {entry.groups.map((group) => (
                    <DetailGroup key={group.title} {...group} />
                  ))}
                  <Terms entry={entry} copy={copy} policy={tracePolicy} />
                </>
              )}
            </>
          ),
        })),
      }))}
    />
  );
}

/** Show the text that visitors agree to, sorted under the page's headings. */
function TestRecords({
  entry,
  copy,
  policy,
}: {
  entry: Entry;
  copy: PrivacyCopy;
  policy: Policy;
}) {
  const m = useMessages();
  const locale = useLocale();
  const [contents, ...others] = entry.groups;
  return (
    <>
      {policy?.available === false && (
        <p>
          {policy.unavailable_reason === "deletion_contact_missing"
            ? m.traceDeletionContactMissing
            : m.traceUnavailable}
        </p>
      )}
      <p>{m.tracePurpose}</p>
      <p>{m.traceSensitiveData}</p>
      <DetailGroup
        title={contents.title}
        items={
          // Visitors agree to these details since this version of the notice.
          policy?.notice_version === "search-trace-v3"
            ? [...contents.items, copy.rerankingRecord]
            : contents.items
        }
      />
      {others.map((group) => (
        <DetailGroup key={group.title} {...group} />
      ))}
      <h3>{copy.deletion}</h3>
      <p>{m.traceDeleteHelp}</p>
      <DeletionContact operator={policy?.operator} copy={copy} />
      {policy === null && <p>{copy.tracePolicyUnavailable}</p>}
      <Terms entry={entry} copy={copy} policy={policy}>
        {policy && (
          <div>
            <dt>{copy.traceRetention}</dt>
            <dd data-retention="optInTrace">
              {traceRetentionPeriod(locale, policy.retention_days)}
            </dd>
          </div>
        )}
      </Terms>
    </>
  );
}

function DeletionContact({
  operator,
  copy,
}: {
  operator: TracePolicy["operator"];
  copy: PrivacyCopy;
}) {
  const m = useMessages();
  const [space, comma] = useLocale() === "en" ? [" ", ", "] : ["", "，"];
  return (
    <p>
      {m.traceDeletionViaPrivacy}
      {space}
      {operator ? copy.contact : copy.askMaintainers}
      {operator && (
        <>
          {space}
          {operator.name}
          {comma}
          <a href={`mailto:${operator.email}`}>{operator.email}</a>
        </>
      )}
    </p>
  );
}

function DetailGroup({ title, items }: Group) {
  return (
    <>
      <h3>{title}</h3>
      <ul>
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </>
  );
}

/** Say how long the data is kept and who can access it. */
function Terms({
  entry: { access, periods },
  copy,
  policy,
  children,
}: {
  entry: Entry;
  copy: PrivacyCopy;
  policy: Policy;
  children?: ReactNode;
}) {
  const locale = useLocale();
  const kept = retentionPeriods(policy?.records);
  function retentionLabel(key: RetentionKey) {
    const value = kept[key];
    // Say nothing while the reply is on its way, or if nothing is kept.
    if (value === null || (!value && policy === undefined)) return null;
    if (!value) return copy.periodUnknown;
    const period = inUnit(locale, value.amount, value.unit);
    return value.days ? copy.periodWithDays(period, value.days) : period;
  }
  return (
    <dl className="page-terms">
      {children}
      {periods
        .map(({ label, key }) => ({ label, key, text: retentionLabel(key) }))
        .filter(({ text }) => text)
        .map(({ label, key, text }) => (
          <div key={key}>
            <dt>{label}</dt>
            <dd data-retention={key}>{text}</dd>
          </div>
        ))}
      <div>
        <dt>{copy.access}</dt>
        <dd>{access}</dd>
      </div>
    </dl>
  );
}

type Policy = TracePolicy | null | undefined;

type Group = { title: string; items: readonly string[] };

type Entry = {
  id: string;
  heading: string;
  lead: string;
  groups: readonly Group[];
  access: string;
  periods: readonly { label: string; key: RetentionKey }[];
};

type PrivacyCopy = {
  access: string;
  deletion: string;
  contact: string;
  askMaintainers: string;
  rerankingRecord: string;
  traceRetention: string;
  tracePolicyUnavailable: string;
  periodWithDays: (period: string, days: number) => string;
  periodUnknown: string;
  tabs: readonly {
    label: string;
    intro?: string;
    entries: readonly Entry[];
  }[];
};

const zhTW: PrivacyCopy = {
  access: "誰可以存取",
  deletion: "撤回與刪除",
  contact: "搜尋到期或重新整理頁面後，請把紀錄編號寄到這個信箱，要求刪除紀錄：",
  askMaintainers:
    "搜尋到期或重新整理頁面後，可以把紀錄編號交給維護者，請他們刪除這份紀錄。",
  rerankingRecord:
    "結果的重新排序：實際用來排序的搜尋文字（包括譯文），以及用來重現當時排序的版本資料",
  traceRetention: "測試紀錄保存期限",
  tracePolicyUnavailable: "目前無法讀取測試紀錄的保存期限和刪除聯絡方式。",
  periodWithDays: (period, days) => `${period}（${days} 天）`,
  periodUnknown: "目前無法顯示保存期限，請稍後重新整理頁面，或來信詢問。",
  tabs: [
    {
      label: "搜尋與回饋",
      intro:
        "為了提供搜尋、改善結果和維護服務，depositar AI 測試站會記錄一些資料。這頁說明記錄了什麼、存在哪裡、保存多久，以及誰可以存取。這些資料都在網站自己的環境處理，沒有使用第三方分析服務。",
      entries: [
        {
          id: "search-events",
          heading: "搜尋、點擊與回饋",
          lead: "你每次搜尋、調整條件、點擊結果或給回饋，網站都會記下來，用來分析搜尋品質。",
          groups: [
            {
              title: "搜尋或調整條件時記下",
              items: [
                "時間，以及這次是輸入文字還是調整條件",
                "提問和套用的條件，其中部分內容會遮蔽（見下方）",
                "網站判斷提問是否在服務範圍內，以及你有沒有選擇照樣搜尋",
                "網站怎麼處理這次提問（例如開始新搜尋，或請你補充說明），以及原因",
                "列出的資料集識別碼和順序，以及相關結果的筆數",
                "各處理步驟和整次搜尋花的時間",
                "結果狀態和原因，以及 HTTP 狀態碼（表示請求成功或失敗的數字）",
                "這次請求、搜尋對話和回合（一次提問或調整條件）的識別碼",
              ],
            },
            {
              title: "點擊結果或給回饋時記下",
              items: [
                "時間，以及你做了什麼：點擊結果、選擇回答有沒有幫助，或標示結果不相關",
                "屬於哪一次請求、哪一段搜尋對話和哪一個回合",
                "相關的資料集識別碼和排名（如果有）",
                "改變回饋時，原本的選項",
              ],
            },
            {
              title: "哪些內容會遮蔽",
              items: [
                "提問和條件中，符合電子郵件、電話或臺灣身分證字號格式的內容會遮蔽。",
                "其他文字不會遮蔽，仍可能讓人認出你。",
                "網站判斷你提到想傷害自己時，不會留下這次提問的搜尋紀錄。判斷可能有誤。無法判斷時，紀錄不會有這句話。",
                "在測試站，搜尋和調整條件的紀錄只保存遮蔽後的版本。",
              ],
            },
            {
              title: "保存方式",
              items: [
                "紀錄先寫入來源容器日誌（各項服務執行時自己寫下的紀錄檔，見「連線與安全」），再集中保存到私有的 Loki 搜尋日誌。Loki 是集中保存日誌的系統。",
                "空間不足時，較舊的集中紀錄會提早清除。",
                "漏記的次數會另外計算，用於監控。",
              ],
            },
          ],
          access: "有權讀取來源日誌或私有搜尋日誌的維護者和系統管理人員。",
          periods: [{ label: "集中保存期限", key: "qaLoki" }],
        },
        {
          id: "sessions",
          heading: "搜尋對話",
          lead: "為了讓你能追問，或在連線中斷後取回剛完成的回覆，網站會暫時保存你的搜尋對話。",
          groups: [
            {
              title: "暫存的內容",
              items: [
                "搜尋條件和對話狀態",
                "結果識別碼和最近一次回覆",
                "用來管理對話的識別碼，以及你的同意狀態",
                "最近一次搜尋的提問文字；追問個別資料集時，也可能包括那次的提問文字",
              ],
            },
            {
              title: "保存方式",
              items: [
                "測試站把對話放在私有的 Redis（伺服器上用來暫存資料的資料庫），裡面的提問文字不會遮蔽。",
                "對話的有效期從建立時起算。暫存的回覆最晚會和對話一起到期。",
                "Redis 會在磁碟上留一份紀錄檔。正常運作時每小時重寫一次，清除已過期的資料。",
              ],
            },
          ],
          access:
            "你的瀏覽器可以取用你自己仍有效的對話。網站服務和有權存取儲存空間的維護者，可以讀取伺服器上的資料。",
          periods: [
            { label: "對話有效期", key: "sessions" },
            { label: "回覆暫存上限", key: "replyRecovery" },
          ],
        },
        {
          id: "search-links",
          heading: "搜尋連結",
          lead: "按「複製連結」時，瀏覽器會把你的第一個問題放進連結，讓你傳給別人。",
          groups: [
            {
              title: "連結裡有什麼",
              items: [
                "你的第一個問題，原文不經遮蔽。連結裡沒有後來的追問、條件和搜尋結果。",
                "問題放在網址的「#」後面。瀏覽器不會把這部分送到網站，所以製作或打開連結，都不會在網站留下這個問題的紀錄。",
              ],
            },
            {
              title: "打開連結時",
              items: [
                "瀏覽器會把問題放進搜尋框，再從網址列移除。瀏覽紀錄裡仍可能留有這個連結。",
                "送出之後才會搜尋，也才會像其他搜尋一樣留下紀錄。",
              ],
            },
          ],
          access:
            "任何拿到連結的人。你用來傳連結的服務，例如電子郵件或聊天軟體，也可能讀到問題。",
          periods: [],
        },
      ],
    },
    {
      label: "協助改進搜尋",
      entries: [
        {
          id: "test-records",
          heading: "自願提供的搜尋測試紀錄",
          lead: "搜尋頁上有「協助改進搜尋」時，你可以在開始搜尋前點開它，選擇要不要提供測試紀錄。保存期限和撤回的按鈕也在那裡。這個選擇只會套用到接下來的新搜尋。",
          groups: [
            {
              title: "紀錄內容",
              items: [
                "你的搜尋：搜尋用的說法和譯文、搜尋時間和時區、搜尋前後的條件，以及實際執行的條件和計畫",
                "處理過程：各處理步驟和耗時、使用的程式和資料版本，以及用來重現這次搜尋的雜湊值（由原始資料算出的代碼）",
                "網站的回應：請你補充說明的文字、回覆訊息和狀態，以及警告訊息",
                "有 AI 摘要時：引用資料與驗證資訊，包括引用了哪些資料集，以及保留了哪些引用",
                "搜尋結果：每個步驟曾考慮的資料集和分數，最後列出的資料集、順序和分數，以及結果卡片的標題、格式和涵蓋期間",
              ],
            },
            {
              title: "不會另外寫進紀錄的資料",
              items: [
                "提到想傷害自己的訊息，以及網站無法判斷的訊息。出現無法判斷的訊息之後，這段搜尋後面的提問可能也不會保存。",
                "你的連線 IP 位址、Cookie、存取權杖（瀏覽器用來取用這段對話的憑證），以及模型沒有顯示出來的推理內容",
              ],
            },
            {
              title: "保存方式",
              items: [
                `紀錄存放在伺服器的私有目錄，預設最多保存 ${String(limits.sharedRecords)} 段搜尋。`,
                "保存期限從寫入第一筆紀錄時起算。測試紀錄服務運作時，會檢查並刪除到期的紀錄。",
                `從公開入口使用時，每個來源網段每 ${String(limits.sharingHours)} 小時最多開啟一段紀錄。這個次數以網段代碼計算，和紀錄分開存放。`,
              ],
            },
          ],
          access: "獲准查看測試紀錄的維護者。",
          periods: [],
        },
      ],
    },
    {
      label: "Cookie 與額度",
      entries: [
        {
          id: "cookies",
          heading: "Cookie 與瀏覽器儲存",
          lead: "網站會在你的瀏覽器裡存放 Cookie（網站留下的小型資料）和其他資料，主要用於人機驗證、訪客額度和語言偏好。",
          groups: [
            {
              title: "人機驗證（確認你不是自動程式）",
              items: [
                `瀏覽器會取得一個存放驗證編號的 Cookie，有效 ${String(limits.checkMinutes)} 分鐘。`,
                `通過後會取得簽章通行 Cookie，有效 ${String(limits.passHours)} 小時。裡面有驗證資訊，以及用來比對連線 IP 位址的雜湊值（由原始資料算出的代碼）。`,
                `如果驗證前的請求帶有來源頁面（你從哪一頁連過來），會另存一個最長 ${String(limits.referrerMinutes)} 分鐘的 Cookie，讓你回來後還原這項資訊。`,
                `驗證期間，伺服器可能暫存驗證資料、IP 位址、瀏覽器識別字串（瀏覽器送出的版本和系統資訊）和來源頁面，有效 ${String(limits.checkMinutes)} 分鐘，通過驗證時重新起算。`,
                "網站的入口（最先收到連線的服務）只把這些資料放在記憶體，不寫進磁碟。過期後幾分鐘內就會刪除，入口重新啟動時也會全部清掉。",
              ],
            },
            {
              title: "訪客額度",
              items: [
                `網站的入口會把訪客代碼、額度群組和到期時間加密，存進你瀏覽器裡的訪客 Cookie。從發出起最長有效 ${String(limits.passHours)} 小時。`,
              ],
            },
            {
              title: "瀏覽器儲存空間",
              items: [
                "語言偏好：保存到你清除為止。",
                "已關閉的公告：記在目前的分頁。",
                "上次前往驗證的時間：記在目前的分頁，避免一直自動跳轉。",
                `驗證前的提問，以及搜尋框裡還沒送出的文字（包括連結帶來的問題）：原文存在目前的分頁，不經遮蔽。回到搜尋頁時，網站會取出文字並清除；如果沒有回來，就留到你關閉分頁為止。已送出的提問會自動重送，還沒送出的文字則放回搜尋框。如果無法自動重送，例如超過 ${String(limits.resendMinutes)} 分鐘，提問也會放回搜尋框，由你決定要不要送出。`,
                `待重送標記：確保提問只會自動重送一次。裡面只有識別碼和時間，有效 ${String(limits.resendMinutes)} 分鐘，用過就移除。下次登記時也會清掉過期的標記。`,
              ],
            },
          ],
          access:
            "你的瀏覽器，以及處理驗證和訪客額度的入口服務。伺服器上暫存的驗證資料，有權管理伺服器的維護者也能讀取。",
          periods: [],
        },
        {
          id: "quotas",
          heading: "訪客額度",
          lead: "為了讓大家公平使用，網站的入口會分別按訪客、來源網段和全站，計算送出搜尋和開始新對話的次數。",
          groups: [
            {
              title: "計數方式",
              items: [
                "入口用訪客 Cookie 辨認同一位訪客。",
                "計數存在入口私有的 Redis（伺服器上用來暫存資料的資料庫），只用到訪客代碼、網段代碼和各自的時段。",
                "網段代碼是用金鑰從 IP 位址的前段算出來的：IPv4 取前 24 位元（/24），IPv6 取前 48 位元（/48）。",
              ],
            },
            {
              title: "保存方式",
              items: [
                "搜尋次數（訪客、網段和全站分開計算）和新對話次數各有固定的時段，時段結束時計數就到期。你的搜尋上限和時段寫在使用說明裡。",
                "Redis 會在磁碟上留一份紀錄檔。正常運作時約每小時重寫一次，清除過期的計數。",
              ],
            },
          ],
          access:
            "網站的入口，以及有權存取額度儲存空間的維護者。你可以看到自己還剩多少額度。",
          periods: [],
        },
      ],
    },
    {
      label: "連線與安全",
      entries: [
        {
          id: "access-logs",
          heading: "連線日誌",
          lead: "網站的入口（最先收到連線的服務）和其他服務會留下連線日誌。測試站的連線日誌不含原始 IP 位址、瀏覽器識別字串（瀏覽器送出的版本和系統資訊）、完整網址、提問和 Cookie。",
          groups: [
            {
              title: "記錄的內容",
              items: [
                "請求識別碼、HTTP 狀態碼（表示請求成功或失敗的數字）和處理時間",
                "依服務不同，還有事件類型和路由類別（請求送往網站哪一類功能），或 HTTP 方法（例如 GET、POST）",
                "部分紀錄另有來源網段代碼、抽樣計數、封鎖標記，或上游請求識別碼（請求轉送到後端服務時的編號）",
                "網段代碼取自 IP 位址前段（IPv4 /24 或 IPv6 /48），以定期更換的金鑰算出",
              ],
            },
            {
              title: "保存方式",
              items: [
                "私有的 Loki 存取日誌會集中保存挑選出的紀錄：限流（限制請求速度）、超額、驗證失敗、上游錯誤和異常流量。Loki 是集中保存日誌的系統。",
                "空間不足時，較舊的集中紀錄會提早清除。",
              ],
            },
          ],
          access:
            "有權讀取來源日誌或私有存取日誌的維護者和指定的事件處理人員。",
          periods: [
            { label: "集中保存期限", key: "accessLoki" },
            { label: "網段代碼金鑰有效期", key: "sourceKey" },
          ],
        },
        {
          id: "abuse-audit",
          heading: "異常流量抽樣與暫時封鎖",
          lead: "為了防止濫用，入口會短暫計算異常的請求，達到門檻時可能暫時封鎖。",
          groups: [
            {
              title: "判斷方式",
              items: [
                "入口在記憶體中用完整 IP 位址限制同時連線數和請求速度。被限流、超額或封鎖的請求只抽樣記錄。",
                "異常計數和封鎖以完整 IP 位址，加上驗證憑證（人機驗證的驗證編號或通行 Cookie）的雜湊值（由原始資料算出的代碼）來辨認。",
                "網站也會把提問整理成統一的寫法，再用有金鑰的短期代碼比對。重複提問達到門檻時只產生訊號，不會封鎖。",
                "驗證失敗、個別訪客超額或提問因不安全被拒絕，各自達到門檻時，可能暫時封鎖該憑證。",
              ],
            },
            {
              title: "記錄的內容",
              items: [
                "計數和封鎖狀態留在記憶體。",
                "封鎖和重複提問訊號會記下觸發的規則、請求識別碼、用金鑰從完整 IP 位址算出的短期來源代碼，以及封鎖秒數。",
                "這些紀錄依連線日誌的期限保存。",
              ],
            },
          ],
          access:
            "入口服務，以及有權讀取相關日誌的維護者和指定的事件處理人員。",
          periods: [
            { label: "抽樣計數有效期", key: "abuseSampling" },
            { label: "異常計數最長有效期", key: "abuseCounters" },
            { label: "暫時封鎖期限", key: "abuseBlock" },
          ],
        },
        {
          id: "source-logs",
          heading: "來源容器日誌",
          lead: "搜尋和連線紀錄除了集中保存，也會留在產生它們的服務自己的紀錄檔（容器日誌）裡。集中保存的部分依各節寫的期限，容器日誌依下面的規則。",
          groups: [
            {
              title: "保存和清理規則",
              items: [
                `測試站的節點（執行服務的主機）設定為每個容器最多 ${String(limits.logFiles)} 個檔案，每個 ${String(limits.logFileMebibytes)} MiB。`,
                "仍在寫入的檔案依大小輪替（寫滿就換新檔），沒有固定的天數上限。",
                `節點每天檢查產品容器的輪替封存檔，移除最後修改時間超過 ${String(limits.logFileHours)} 小時的檔案。`,
                "容器停止後，最後一個日誌檔不在每日清理範圍內，會留到容器被替換，或所在的 Pod（一起執行的一組容器）被移除為止。",
                "辦公室入口的容器日誌另外依大小輪替。",
              ],
            },
          ],
          access: "有權讀取服務主機或節點日誌的維護者和指定的事件處理人員。",
          periods: [],
        },
      ],
    },
    {
      label: "統計",
      entries: [
        {
          id: "metrics",
          heading: "用量與效能統計",
          lead: "網站會統計搜尋的用量和效能。這些統計不含提問文字、IP 位址和訪客識別碼。",
          groups: [
            {
              title: "統計項目",
              items: [
                "搜尋回合數、結果狀態，以及各類拒絕",
                "需要請你補充說明的次數",
                "沒有結果，或只有較不相關結果的比例",
                "文字追問，以及已套用的地理條件",
                "處理時間、漏記的事件、點擊和回饋",
                "依防禦層和類別分列的請求和事件總數，例如人機驗證、入口拒絕、暫時封鎖、錯誤和異常流量訊號",
              ],
            },
            {
              title: "保存方式",
              items: [
                "統計保存在私有的 Prometheus（存放統計數字的監控系統）。空間不足時，較舊的統計會提早清除。",
                `監控平台最多保留事件註記 ${String(limits.dashboardNoteDays)} 天，並保留告警通知紀錄 ${String(limits.alarmRecordDays)} 天。`,
              ],
            },
          ],
          access: "有權使用私有監控儀表板或存取監控儲存空間的維護者。",
          periods: [{ label: "統計保存期限", key: "prometheus" }],
        },
        {
          id: "country-counts",
          heading: "國家或地區統計",
          lead: "測試站會統計請求來自哪些國家或地區。Prometheus 只保存各地的請求數，不保存逐筆 IP 位址或瀏覽器識別字串。",
          groups: [
            {
              title: "計算方式",
              items: [
                "入口（最先收到連線的服務）把每次請求的公用 IP 位址送給站內的收集服務。超過速度限制、超過額度或遭封鎖的請求，只抽樣送出。",
                "來自私有網路位址的請求只送固定標記。健康檢查（自動確認服務是否正常的請求）不計入。",
                "收集服務用本機資料庫查出國家或地區，把該地的計數加一後，就丟棄收到的位址。",
                "查不出國家或地區的，歸入「私有或未知」。",
                "因為有抽樣，數字只代表觀測到的請求，也無法用來計算訪客人數。",
              ],
            },
          ],
          access:
            "收集服務在記憶體中處理位址。有權使用私有監控儀表板或存取監控儲存空間的維護者可以查看總數。",
          periods: [{ label: "統計保存期限", key: "prometheus" }],
        },
      ],
    },
  ],
};

const en: PrivacyCopy = {
  access: "Who can access it",
  deletion: "Withdrawal and deletion",
  contact:
    "If the search has expired or you’ve reloaded the page, email the record ID to this address to ask for deletion:",
  askMaintainers:
    "If the search has expired or you’ve reloaded the page, give the record ID to the maintainers and ask them to delete the record.",
  rerankingRecord:
    "Reordering of the results: the search text actually used to rank them, including translations, and the version information used to reproduce that order",
  traceRetention: "Test record retention",
  tracePolicyUnavailable:
    "The retention period and deletion contact are currently unavailable.",
  periodWithDays: (period, days) => `${period} (${days} days)`,
  periodUnknown:
    "We can’t show this period at the moment. Please reload the page later, or write to us.",
  tabs: [
    {
      label: "Searches and feedback",
      intro:
        "The depositar AI test site records some data to provide search, improve results and keep the service running. This page explains what it records, where it keeps the data, for how long and who can access it. The site processes this data on its own infrastructure and uses no third-party analytics service.",
      entries: [
        {
          id: "search-events",
          heading: "Searches, clicks and feedback",
          lead: "The site records every search, filter change, result click and piece of feedback, and uses these records to analyze search quality.",
          groups: [
            {
              title: "When you search or change a filter",
              items: [
                "The time, and whether you typed a question or changed a filter",
                "Your question and the filters applied, with some text masked (see below)",
                "Whether the site judged the question to be in scope, and whether you chose to search anyway",
                "How the site handled the question, such as starting a new search or asking you to clarify, and why",
                "The IDs of the listed datasets, in order, and the number of relevant results",
                "How long each step and the whole search took",
                "The outcome and its reason, and the HTTP status code (a number that shows whether the request succeeded)",
                "The IDs of the request, the search session and the turn (one question or filter change)",
              ],
            },
            {
              title: "When you click a result or give feedback",
              items: [
                "The time and what you did: click a result, rate an answer as helpful or not, or mark a result as irrelevant",
                "The request, search session and turn it belongs to",
                "The dataset ID and rank, when there is one",
                "Your previous choice, if you change your feedback",
              ],
            },
            {
              title: "What is masked",
              items: [
                "Text in questions and filters that matches an email address, phone number or Taiwan national ID pattern is masked.",
                "Other text is not masked and may still identify you.",
                "When the site recognizes that you write about hurting yourself, it keeps no search record of that message. It can miss this. If it can’t tell, the record leaves out your words.",
                "On the test site, records of searches and filter changes keep only the masked copy.",
              ],
            },
            {
              title: "Where it is kept",
              items: [
                "Records go first to the source container logs (the log files each service writes as it runs, see Connections and security), then to a private Loki search log. Loki is a system that stores logs in one place.",
                "When storage runs low, older central records are removed early.",
                "The number of records that were missed is counted separately, for monitoring.",
              ],
            },
          ],
          access:
            "Maintainers and system operators with read access to the source logs or the private search log.",
          periods: [{ label: "Central log retention", key: "qaLoki" }],
        },
        {
          id: "sessions",
          heading: "Search sessions",
          lead: "The site keeps your search session for a short time, so you can ask follow-up questions or get back a finished reply after a dropped connection.",
          groups: [
            {
              title: "What is kept",
              items: [
                "Search filters and the state of the conversation",
                "Result IDs and the latest reply",
                "IDs used to manage the session, and your consent status",
                "The text of your latest search and, if you ask about a specific dataset, possibly that question too",
              ],
            },
            {
              title: "How it is kept",
              items: [
                "The test site stores sessions in a private Redis store, a database the server uses for short-lived data. Question text in a session is not masked.",
                "A session’s lifetime counts from when it was created. Saved replies expire with the session at the latest.",
                "Redis also keeps a log file on disk. When healthy, it rewrites that file every hour, which removes expired data.",
              ],
            },
          ],
          access:
            "Your browser can use your own active session. The web service and maintainers with access to the storage can read the data on the server.",
          periods: [
            { label: "Session lifetime", key: "sessions" },
            { label: "Reply recovery limit", key: "replyRecovery" },
          ],
        },
        {
          id: "search-links",
          heading: "Links to a search",
          lead: "When you select Copy link, your browser puts your first question into a link that you can send to somebody.",
          groups: [
            {
              title: "What a link contains",
              items: [
                "Your first question, word for word and without masking. Follow-ups, filters, and results aren’t in the link.",
                "The question stands behind the “#” in the address. Browsers don’t send this part to the site, so neither making nor opening a link leaves a record of the question on the site.",
              ],
            },
            {
              title: "When somebody opens it",
              items: [
                "The browser puts the question in the search box and removes it from the address bar. The link can still be in the browser’s history.",
                "The search starts only when that person sends it. From then on, it’s recorded like any other search.",
              ],
            },
          ],
          access:
            "Anybody who has the link. The service that you send it with, such as email or chat, may also read the question.",
          periods: [],
        },
      ],
    },
    {
      label: "Help improve search",
      entries: [
        {
          id: "test-records",
          heading: "Optional search test records",
          lead: "When the search page shows Help improve search, you can open it before you start and choose whether to share a test record. The retention period and the button to stop sharing are in the same place. Your choice applies only to the next new search.",
          groups: [
            {
              title: "What the record includes",
              items: [
                "Your search: the wording used to search and its translations, the time and time zone, the filters before and after the search, and the filters and plan that ran",
                "Processing: each step and its timing, software and data versions, and hashes (codes calculated from the original data) used to replay the search",
                "The site’s side: clarification text, replies and their status, and warnings",
                "For an AI summary: citations and validation metadata, including which datasets were cited and which citations were kept",
                "Results: the datasets and scores considered at each step, the datasets returned with their order and scores, and card titles, formats and date coverage",
              ],
            },
            {
              title: "Not added separately to the record",
              items: [
                "Messages about hurting yourself, and messages that the site couldn’t check. After a message that it couldn’t check, your later questions in that search may not be saved either.",
                "Your connection’s IP address, cookies, access tokens (the credentials your browser uses to reach its session) or the model’s hidden reasoning",
              ],
            },
            {
              title: "How records are kept",
              items: [
                `The server keeps records in a private folder, up to ${String(limits.sharedRecords)} search sessions by default.`,
                "A record’s age counts from its first write. While the test recording service is running, it checks for expired records and deletes them.",
                `Through the public entrance, each source network can start one recorded session every ${inUnit("en", limits.sharingHours, "hour")}. That count uses a network code and is kept apart from the records.`,
              ],
            },
          ],
          access: "Maintainers with permission to view test records.",
          periods: [],
        },
      ],
    },
    {
      label: "Cookies and quotas",
      entries: [
        {
          id: "cookies",
          heading: "Cookies and browser storage",
          lead: "The site stores cookies (small pieces of data) and some other data in your browser, mainly for the human check, visitor quotas and your language choice.",
          groups: [
            {
              title: "Human check (confirms you are not an automated program)",
              items: [
                `Your browser gets a cookie with a verification ID, valid for ${inUnit("en", limits.checkMinutes, "minute")}.`,
                `After you pass, it gets a signed pass cookie for ${inUnit("en", limits.passHours, "hour")}. The pass holds verification details and a hash (a code calculated from the original data) used to check the IP address you connect from.`,
                `If the request before the check included the page you came from (the referrer), a cookie holds it for up to ${inUnit("en", limits.referrerMinutes, "minute")} so it can be restored after the check.`,
                `During the check, the server can hold the challenge details, your IP address, browser identification string (the browser and system details your browser sends) and referrer for ${inUnit("en", limits.checkMinutes, "minute")}. The ${inUnit("en", limits.checkMinutes, "minute")} start again when you pass.`,
                "The gateway (the service that receives your connection first) holds this data only in memory and doesn’t write it to disk. It is deleted within a few minutes of expiring, and all of it is gone when the gateway restarts.",
              ],
            },
            {
              title: "Visitor quotas",
              items: [
                `The gateway encrypts a visitor code, quota group and expiry time and stores them in a visitor cookie in your browser. The cookie is valid for up to ${inUnit("en", limits.passHours, "hour")} from issue.`,
              ],
            },
            {
              title: "Browser storage",
              items: [
                "Language choice: kept until you clear it.",
                "Dismissed announcement: remembered in the current tab.",
                "Time of the last redirect to the check: remembered in the current tab, to avoid repeated redirects.",
                `A question from before the check, and text in the search box that you haven’t sent yet (including a question from a link): kept unmasked for the current tab. The search page reads and removes it when you return. If you don’t return, it stays until you close the tab. A question you had already sent is sent again automatically, and unsent text goes back in the search box. If the question can’t be sent again automatically, for example because more than ${inUnit("en", limits.resendMinutes, "minute")} have passed, it also goes back in the box for you to send.`,
                `Retry marker: makes sure a question is sent again automatically only once. It holds only an ID and a timestamp, is valid for ${inUnit("en", limits.resendMinutes, "minute")} and is removed when used. Expired markers are cleaned up when a new one is registered.`,
              ],
            },
          ],
          access:
            "Your browser and the gateway services that handle verification and visitor quotas. Maintainers who administer the server can also read the verification data held on it.",
          periods: [],
        },
        {
          id: "quotas",
          heading: "Visitor quotas",
          lead: "To keep the service fair, the gateway counts searches and new sessions separately for each visitor, each source network and the whole site.",
          groups: [
            {
              title: "How counting works",
              items: [
                "The gateway uses the visitor cookie to recognize the same visitor.",
                "The counters are kept in the gateway’s private Redis store (a database the server uses for short-lived data) and use only a visitor code, a network code and the time window.",
                "A network code is calculated with a key from the first part of your IP address: the first 24 bits for IPv4 (/24) or the first 48 bits for IPv6 (/48).",
              ],
            },
            {
              title: "How long counts last",
              items: [
                "Search counts (kept separately for visitor, network and site) and new session counts each have a fixed window and expire when it ends. The help page shows your own search limit and window.",
                "Redis also keeps a log file on disk. When healthy, it rewrites that file about once an hour, which removes expired counts.",
              ],
            },
          ],
          access:
            "The gateway and maintainers with access to the quota storage. You can see how much of your own allowance is left.",
          periods: [],
        },
      ],
    },
    {
      label: "Connections and security",
      entries: [
        {
          id: "access-logs",
          heading: "Connection logs",
          lead: "The gateway (the service that receives your connection first) and the other website services keep connection logs. On the test site, these logs leave out raw IP addresses, browser identification strings (the browser and system details your browser sends), full URLs, questions and cookies.",
          groups: [
            {
              title: "What is recorded",
              items: [
                "The request ID, HTTP status code (a number that shows whether the request succeeded) and processing time",
                "Depending on the service, the event type and route category (which part of the site the request was for), or the HTTP method (such as GET or POST)",
                "In some records, a source network code, sample count, block flag or upstream request ID (the ID used when the request is passed to a backend service)",
                "The network code is calculated from an IPv4 /24 or IPv6 /48 prefix, using a key that changes periodically.",
              ],
            },
            {
              title: "Where it is kept",
              items: [
                "The private Loki access log keeps selected records in one place: rate limiting (limits on request speed), quota denials, verification failures, upstream errors and abuse. Loki is a system that stores logs in one place.",
                "When storage runs low, older central records are removed early.",
              ],
            },
          ],
          access:
            "Maintainers and designated incident responders with read access to the source logs or the private access log.",
          periods: [
            { label: "Central log retention", key: "accessLoki" },
            { label: "Network code key lifetime", key: "sourceKey" },
          ],
        },
        {
          id: "abuse-audit",
          heading: "Abuse sampling and temporary blocks",
          lead: "To prevent abuse, the gateway briefly counts unusual requests and can apply a short block when a limit is reached.",
          groups: [
            {
              title: "How it works",
              items: [
                "The gateway uses your full IP address in memory to limit simultaneous connections and request rates. It logs only a sample of the requests that are rate-limited, over quota or blocked.",
                "Abuse counters and blocks identify you by your full IP address together with a hash (a code calculated from the original data) of your verification credential (the verification ID or pass cookie from the human check).",
                "The site also normalizes questions (writes them in one consistent form) and compares them using a short-lived keyed code. Repeated questions that reach a threshold only raise a signal and don’t cause a block.",
                "Verification failures, individual quota denials or refusals of unsafe questions can temporarily block that credential once each reaches its own threshold.",
              ],
            },
            {
              title: "What is kept",
              items: [
                "Counters and blocks stay in memory.",
                "A block or repeat-question signal records the rule, request ID, a short-lived keyed code derived from your full IP address, and the block length in seconds.",
                "These records follow the connection log retention periods.",
              ],
            },
          ],
          access:
            "The gateway, and maintainers and designated incident responders with read access to the relevant logs.",
          periods: [
            { label: "Sampling counter expiry", key: "abuseSampling" },
            { label: "Longest abuse counter window", key: "abuseCounters" },
            { label: "Temporary block duration", key: "abuseBlock" },
          ],
        },
        {
          id: "source-logs",
          heading: "Source container logs",
          lead: "Besides the central logs, search and connection records also stay in the log files of the services that produced them (container logs). The central logs follow the periods given in each section. The container logs follow the rules below.",
          groups: [
            {
              title: "How long these files stay",
              items: [
                `The test site’s nodes (the machines that run the services) are configured for up to ${String(limits.logFiles)} files of ${String(limits.logFileMebibytes)} MiB per container.`,
                "Files still being written rotate by size (a new file starts when one is full) and have no fixed age limit.",
                `A daily cleanup deletes rotated product log files that were last modified more than ${inUnit("en", limits.logFileHours, "hour")} ago.`,
                "When a container stops, its last log file is not covered by the daily cleanup. It stays until the container is replaced or its Pod (a group of containers that run together) is removed.",
                "The office entrance keeps separate container logs that rotate by size.",
              ],
            },
          ],
          access:
            "Maintainers and designated incident responders with read access to the service host or node logs.",
          periods: [],
        },
      ],
    },
    {
      label: "Statistics",
      entries: [
        {
          id: "metrics",
          heading: "Usage and performance statistics",
          lead: "The site keeps usage and performance statistics. They don’t include question text, IP addresses or visitor IDs.",
          groups: [
            {
              title: "What is counted",
              items: [
                "Search turns, outcomes and refusals by reason",
                "Requests for clarification",
                "How often searches return no results or only weak results",
                "Text follow-ups and geographic filters applied",
                "Processing times, dropped events, clicks and feedback",
                "Request and event totals by defense layer and category, such as verification checks, gateway denials, temporary blocks, errors and abuse signals",
              ],
            },
            {
              title: "Where it is kept",
              items: [
                "Statistics are kept in a private Prometheus store, a monitoring system for numbers collected over time. When storage runs low, older statistics are removed early.",
                `The monitoring dashboard keeps event annotations for up to ${inUnit("en", limits.dashboardNoteDays, "day")} and alert notification history for ${inUnit("en", limits.alarmRecordDays, "day")}.`,
              ],
            },
          ],
          access:
            "Maintainers with access to the private monitoring dashboard or the monitoring storage.",
          periods: [{ label: "Statistics retention", key: "prometheus" }],
        },
        {
          id: "country-counts",
          heading: "Country or region counts",
          lead: "The test site counts which countries or regions requests come from. Prometheus keeps only the totals, not individual IP addresses or browser identification strings.",
          groups: [
            {
              title: "How counting works",
              items: [
                "The gateway (the service that receives your connection first) sends the public IP address of each request to an internal collector. For requests that are blocked or go over a speed limit or quota, it sends only a sample.",
                "For private network addresses it sends only a fixed marker. Health checks (automatic requests that confirm the service is running) are not counted.",
                "The collector looks up the country or region in a local database, adds one to that total and then discards the address.",
                "Requests it can’t place go into a private or unknown group.",
                "Because of the sampling, the totals cover only the requests observed. They can’t be used to count visitors.",
              ],
            },
          ],
          access:
            "The collector handles addresses in memory. Maintainers with access to the private monitoring dashboard or the monitoring storage can see the totals.",
          periods: [{ label: "Statistics retention", key: "prometheus" }],
        },
      ],
    },
  ],
};
