import { useEffect, useLayoutEffect, useRef, useState } from "react";

import type { TracePolicy } from "../api/endpoints";
import { requestTracePolicy } from "../api/endpoints";
import { traceRetentionPeriod, useLocale, useMessages } from "../locale";
import type { Messages } from "../locale-zh-tw";
import { SiteFooter, SiteHeader } from "../site-chrome";
import { privacyPolicy, retention } from "./policy";

export default function PrivacyPage() {
  const locale = useLocale();
  const m = useMessages();
  const copy = locale === "en" ? en : zhTW;
  const title = useRef<HTMLHeadingElement>(null);
  const [tracePolicy, setTracePolicy] = useState<TracePolicy | null>();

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

  useLayoutEffect(() => {
    if (location.hash !== "#test-records") {
      title.current?.focus({ preventScroll: true });
      return;
    }
    const heading = document.getElementById("test-records");
    heading?.scrollIntoView();
    heading?.focus({ preventScroll: true });
  }, []);

  function retentionLabel(key: RetentionKey) {
    const value = retention[key];
    const { amount, unit } = value;
    const period = new Intl.NumberFormat(locale, {
      style: "unit",
      unit,
      unitDisplay: "long",
    }).format(amount);
    return "days" in value ? copy.periodWithDays(period, value.days) : period;
  }

  return (
    <div className="app-shell">
      <SiteHeader backToSearch />
      <main className="privacy-page" aria-labelledby="privacy-title">
        <h1 id="privacy-title" tabIndex={-1} ref={title}>
          {m.privacyTitle}
        </h1>
        <p className="privacy-intro">{copy.intro}</p>
        <div className="help-content">
          {copy.entries.map(
            ({ id, heading, lead, groups, access, periods }) => (
              <section aria-labelledby={id} key={id}>
                <h2 id={id} tabIndex={id === "test-records" ? -1 : undefined}>
                  {heading}
                </h2>
                <p>{lead}</p>
                {id === "test-records" && (
                  <TestRecordNotice policy={tracePolicy} m={m} />
                )}
                {groups.map((group) => (
                  <DetailGroup key={group.title} {...group} />
                ))}
                {id === "test-records" && tracePolicy?.deletion_contact && (
                  <p>
                    {m.traceDeletionViaPrivacy} {copy.contact}{" "}
                    <a href={`mailto:${tracePolicy.deletion_contact}`}>
                      {tracePolicy.deletion_contact}
                    </a>
                  </p>
                )}
                {id === "test-records" && tracePolicy === null && (
                  <p>{copy.tracePolicyUnavailable}</p>
                )}
                <dl className="privacy-details">
                  {id === "test-records" && tracePolicy && (
                    <div>
                      <dt>{copy.traceRetention}</dt>
                      <dd data-retention="optInTrace">
                        {traceRetentionPeriod(
                          locale,
                          tracePolicy.retention_days,
                        )}
                      </dd>
                    </div>
                  )}
                  {periods.map(({ label, key }) => (
                    <div key={key}>
                      <dt>{label}</dt>
                      <dd data-retention={key}>{retentionLabel(key)}</dd>
                    </div>
                  ))}
                  <div>
                    <dt>{copy.access}</dt>
                    <dd>{access}</dd>
                  </div>
                </dl>
              </section>
            ),
          )}
        </div>
      </main>
      <SiteFooter />
    </div>
  );
}

function TestRecordNotice({
  policy,
  m,
}: {
  policy: TracePolicy | null | undefined;
  m: Messages;
}) {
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
      <p>{m.traceContents}</p>
      {policy && policy.notice_version !== "search-trace-v1" && (
        <p>{m.traceDetailedSteps}</p>
      )}
      {policy?.notice_version === "search-trace-v3" && <p>{m.traceRanking}</p>}
      <p>{m.traceDeleteHelp}</p>
    </>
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

type RetentionKey = keyof typeof retention;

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
  intro: string;
  access: string;
  contact: string;
  traceRetention: string;
  tracePolicyUnavailable: string;
  periodWithDays: (period: string, days: number) => string;
  entries: readonly Entry[];
};

const zhTW: PrivacyCopy = {
  intro:
    "這頁說明 depositar AI 測試站為了提供搜尋、改善結果和維護服務，會記錄哪些資料、存在哪裡、保存多久，以及誰可以存取。這些資料都在網站自己的環境處理，沒有使用第三方分析服務。",
  access: "誰可以存取",
  contact: "搜尋到期或重新整理頁面後，請把紀錄編號寄到這個信箱，要求刪除紀錄：",
  traceRetention: "測試紀錄保存期限",
  tracePolicyUnavailable: "目前無法讀取測試紀錄的保存期限和刪除聯絡方式。",
  periodWithDays: (period, days) => `${period}（${days} 天）`,
  entries: [
    {
      id: "search-events",
      heading: "搜尋、點擊與回饋",
      lead: "網站會記下你的每次搜尋、條件調整、點擊和回饋，供分析搜尋品質使用。",
      groups: [
        {
          title: "每次搜尋或調整條件時記下",
          items: [
            "時間，以及這次是輸入文字還是調整條件",
            "提問和套用的條件，其中部分內容會遮蔽（見下方）",
            "網站判斷提問是否在服務範圍內，以及你是否選擇照樣搜尋",
            "網站決定怎麼處理這次提問（例如開始新搜尋或請你補充說明），以及原因",
            "依順序回傳的資料集識別碼，以及相關結果的筆數",
            "各處理步驟和整體所花的時間",
            "結果狀態和原因，以及 HTTP 狀態碼（表示請求成功或失敗的數字）",
            "這次請求、對話和回合的識別資訊",
          ],
        },
        {
          title: "點擊結果或給回饋時記下",
          items: [
            "時間和動作：點擊結果、選擇回答有沒有幫助，或標示結果不相關",
            "對應的請求、搜尋對話和回合",
            "相關的資料集識別碼和排名（如果有）",
            "變更回饋時，原本的選項",
          ],
        },
        {
          title: "提問的遮蔽",
          items: [
            "提問和條件中，符合電子郵件、電話或臺灣身分證字號格式的內容會遮蔽。",
            "其他文字不會遮蔽，仍可能讓人認出你。",
            "測試站的搜尋事件只保存遮蔽後的版本。",
          ],
        },
        {
          title: "保存方式",
          items: [
            "事件先寫入來源容器日誌（各項服務執行時自己寫下的紀錄檔），再集中保存到私有的 Loki 搜尋日誌。Loki 是集中保存日誌的系統。",
            "空間不足時，較舊的集中紀錄會提早清除。",
            "漏記的事件會另外計數，用於監控。",
          ],
        },
      ],
      access: "有權讀取來源日誌或私有搜尋日誌的維護人員和系統管理人員。",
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
            "用來管理對話的識別碼和同意狀態",
            "追問個別資料集時，可能包括相關的提問文字",
          ],
        },
        {
          title: "保存方式",
          items: [
            "測試站把對話放在私有的 Redis 儲存服務（伺服器上暫存資料用的資料庫）。對話裡的提問文字不經遮蔽。",
            "對話有效期從建立時起算。取回回覆用的暫存最晚也隨對話到期。",
            "Redis 會在磁碟上留一份紀錄檔。正常運作時每小時重寫一次，清除已過期的資料。",
          ],
        },
      ],
      access:
        "你的瀏覽器可以取用你自己仍有效的對話。網站服務和有權管理儲存的維護人員可以存取伺服器上的資料。",
      periods: [
        { label: "對話有效期", key: "sessions" },
        { label: "回覆暫存上限", key: "replyRecovery" },
      ],
    },
    {
      id: "quotas",
      heading: "訪客額度",
      lead: "為了讓大家公平使用，網站閘道會分別按訪客、來源網段和全站，計算送出搜尋和開始新對話的次數。",
      groups: [
        {
          title: "計數方式",
          items: [
            "網站用訪客 Cookie（網站存在你瀏覽器裡的小型資料）辨認同一位訪客。",
            "計數存在私有的 Redis，只用到訪客代碼、網段代碼和各自的時段。",
            "網段代碼是用金鑰從 IP 位址的前段算出來的：IPv4 取前 24 位元（/24），IPv6 取前 48 位元（/48）。",
          ],
        },
        {
          title: "保存方式",
          items: [
            "每種計數在自己的固定時段結束時到期。",
            "磁碟上的舊計數會在 Redis 重寫紀錄檔後清除。",
          ],
        },
      ],
      access:
        "網站閘道，以及有權管理額度儲存的維護人員。你可以看到自己還剩多少額度。",
      periods: [
        {
          label: "搜尋額度時段（訪客、網段和全站各自設定）",
          key: "turnQuota",
        },
        { label: "新對話額度時段", key: "sessionQuota" },
      ],
    },
    {
      id: "cookies",
      heading: "Cookie 與瀏覽器儲存",
      lead: "網站會在你的瀏覽器裡存放一些資料，主要用於人機驗證、訪客額度和語言偏好。",
      groups: [
        {
          title: "人機驗證（確認你不是自動程式）",
          items: [
            "瀏覽器會存一個驗證編號，效期 30 分鐘。",
            "通過後會取得簽章通行 Cookie，效期 24 小時。內含驗證資訊，以及用來比對連線 IP 位址的雜湊值（由原始資料算出的代碼）。",
            "如果驗證前的請求帶有來源頁面資訊，會另存一個最長 1 分鐘的 Cookie，讓你回來後還原這項資訊。",
            "驗證期間，伺服器記憶體可能暫存驗證資料、IP 位址、瀏覽器識別字串（瀏覽器送出的版本和系統資訊）和來源頁面，效期 30 分鐘。",
          ],
        },
        {
          title: "訪客額度",
          items: [
            "入口用加密的訪客 Cookie 保存訪客代碼、額度群組和到期時間，從發出起最長有效 24 小時。",
          ],
        },
        {
          title: "瀏覽器儲存空間",
          items: [
            "語言偏好：保存到你清除為止。",
            "公告已讀：存在目前的分頁。",
            "驗證前輸入的提問或草稿：原文存在目前的分頁，不經遮蔽。回到搜尋頁時，網站會取出文字並清除。",
            "待重送標記：通過驗證後自動重送原本的搜尋時使用，確保只送出一次。只存識別碼和時間，有效 2 分鐘，用過就移除；下次登記時也會清掉過期的標記。",
          ],
        },
      ],
      access: "你的瀏覽器，以及處理驗證和訪客額度的入口服務。",
      periods: [],
    },
    {
      id: "access-logs",
      heading: "連線日誌",
      lead: "入口和網站服務會留下連線紀錄，但測試站的連線日誌不含你的原始 IP 位址和提問。",
      groups: [
        {
          title: "記錄的內容",
          items: [
            "請求識別碼、HTTP 狀態碼和處理時間",
            "依服務不同，還有事件類型和路由類別（請求送往網站哪一類功能），或 HTTP 方法（例如 GET、POST）",
            "部分紀錄另有來源網段代碼、抽樣計數、封鎖標記，或上游請求識別碼（請求轉送到後端服務時的編號）",
            "網段代碼取自 IP 位址前段（IPv4 /24 或 IPv6 /48），以定期更換的金鑰算出",
          ],
        },
        {
          title: "不記錄的內容",
          items: [
            "測試站的連線日誌省略原始 IP 位址、瀏覽器識別字串、完整網址、提問和 Cookie。",
          ],
        },
        {
          title: "保存方式",
          items: [
            "私有的 Loki 存取日誌集中保存其中挑選出的限流（限制請求速度）、超額、驗證失敗、上游錯誤和異常流量紀錄。",
            "日誌達到儲存上限時，舊紀錄可能提早清除。",
          ],
        },
      ],
      access:
        "有權讀取來源日誌或私有存取日誌的維護人員，以及指定的事件處理人員。",
      periods: [
        { label: "集中保存期限", key: "accessLoki" },
        { label: "網段代碼金鑰有效期", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "自願提供的搜尋測試紀錄",
      lead: "網站能提供測試紀錄時，你可以在「協助改進搜尋」勾選是否提供。這個選擇只會套用到接下來的新搜尋。",
      groups: [
        {
          title: "紀錄內容",
          items: [
            "你的搜尋：搜尋用的說法和譯文、搜尋時間和時區、搜尋條件和實際執行的計畫",
            "網站的回應：請你補充說明的文字、回覆訊息和狀態",
            "搜尋結果：考慮過和最後列出的資料集，結果卡片的標題、格式和涵蓋期間，以及排序和分數",
            "處理過程：各處理步驟和耗時、使用的程式和資料版本，以及用來重現這次搜尋的雜湊值",
            "有 AI 摘要時：引用資料與驗證資訊，包括引用了哪些資料集",
          ],
        },
        {
          title: "不會另外寫進紀錄的資料",
          items: [
            "你的連線 IP 位址、Cookie、存取權杖（瀏覽器用來取用這段對話的憑證），以及模型沒有顯示出來的推理內容",
          ],
        },
        {
          title: "保存方式",
          items: [
            `紀錄存放在伺服器的私有目錄，預設最多保存 ${privacyPolicy.traceSessionCap} 段搜尋。`,
            "保存期限從第一筆紀錄寫入時起算。測試紀錄服務運作時，會檢查並刪除到期的紀錄。",
            "從公開入口使用時，每個來源網段每 24 小時最多開啟一段紀錄。這個次數以網段代碼計算，和紀錄分開存放。",
          ],
        },
      ],
      access: "獲准查看測試紀錄的維護人員。",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "異常流量抽樣與暫時封鎖",
      lead: "為了防止濫用，入口會短暫計算異常的請求，達到門檻時可能暫時封鎖。",
      groups: [
        {
          title: "判斷方式",
          items: [
            "入口在記憶體中用完整 IP 位址限制連線和請求的速度，並抽樣記錄被限流、超額或封鎖的請求。",
            "異常計數和封鎖以完整 IP 位址，加上驗證憑證（人機驗證的驗證編號或通行 Cookie）的雜湊值來辨認。",
            "入口也會把提問整理成統一的寫法，再用有金鑰的短期代碼比對。重複提問達到門檻時只產生訊號，不會封鎖。",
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
      access: "入口服務，以及有權讀取相關日誌的維護人員和指定的事件處理人員。",
      periods: [
        { label: "抽樣計數有效期", key: "abuseSampling" },
        { label: "異常計數最長有效期", key: "abuseCounters" },
        { label: "暫時封鎖期限", key: "abuseBlock" },
      ],
    },
    {
      id: "source-logs",
      heading: "來源容器日誌",
      lead: "除了集中保存，搜尋事件和連線紀錄也會留在產生它們的服務自己的紀錄檔（容器日誌）裡。",
      groups: [
        {
          title: "保存和清理規則",
          items: [
            "測試站的節點（執行服務的主機）設定為每個容器最多 3 個檔案，每個 10 MiB。",
            "仍在寫入的檔案依大小輪替（寫滿就換新檔），沒有固定的天數上限。",
            "節點每天檢查產品容器的輪替封存檔，移除最後修改時間超過 24 小時的檔案。",
            "容器停止後，最後一個日誌檔不在每日清理範圍內，會留到容器被替換，或所在的 Pod（一起執行的一組容器）被移除為止。",
            "辦公室入口的容器日誌另外依大小輪替。",
            "集中日誌裡的資料依各節的集中保存期限；來源容器日誌依上面的規則保存。",
          ],
        },
      ],
      access: "有權讀取服務主機或節點日誌的維護人員和指定的事件處理人員。",
      periods: [],
    },
    {
      id: "metrics",
      heading: "用量與效能統計",
      lead: "網站會統計搜尋的用量和效能。這些統計省略提問文字、IP 位址和訪客識別碼。",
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
            "統計保存在私有的 Prometheus（存放統計數字的監控系統）。儲存達到上限時，較舊的統計會提早移除。",
            "監控平台保留事件註記 7 天、告警通知紀錄 5 天。",
          ],
        },
      ],
      access: "有權使用私有監控儀表板或管理監控儲存的維護人員。",
      periods: [{ label: "統計保存期限", key: "prometheus" }],
    },
    {
      id: "country-counts",
      heading: "國家或地區統計",
      lead: "測試站已啟用國家或地區統計，只保存各地的請求數，不保存逐筆 IP 位址。",
      groups: [
        {
          title: "計算方式",
          items: [
            "入口把符合抽樣規則的公用 IP 位址送給站內的收集服務。",
            "來自私有網路位址的請求只送固定標記；健康檢查（自動確認服務是否正常的請求）不計入。",
            "收集服務用本機資料庫查出國家或地區，把該地的計數加一，隨即丟棄收到的位址。",
            "無法對應的觀測歸入「私有或未知」。",
          ],
        },
        {
          title: "保存方式",
          items: [
            "Prometheus 只保存各國家或地區的觀測請求數，不存逐筆 IP 位址或瀏覽器識別字串。",
            "限流等請求是抽樣計算的，所以數字代表觀測到的請求，無法用來計算訪客人數。",
          ],
        },
      ],
      access:
        "收集服務在記憶體中處理位址。有權使用私有儀表板或管理儲存的維護人員可以查看總數。",
      periods: [{ label: "統計保存期限", key: "prometheus" }],
    },
  ],
};

const en: PrivacyCopy = {
  intro:
    "This page explains what the depositar AI test site records to provide search, improve results and keep the service running. It also covers where the data is kept, for how long and who can access it. The site processes this data on its own infrastructure and uses no third-party analytics service.",
  access: "Who can access it",
  contact:
    "If the search has expired or you’ve reloaded the page, email the record ID to this address to ask for deletion:",
  traceRetention: "Test record retention",
  tracePolicyUnavailable:
    "The retention period and deletion contact are currently unavailable.",
  periodWithDays: (period, days) => `${period} (${days} days)`,
  entries: [
    {
      id: "search-events",
      heading: "Searches, clicks and feedback",
      lead: "The site records each search, filter change, click and piece of feedback so search quality can be analyzed.",
      groups: [
        {
          title: "For each search or filter change",
          items: [
            "The time, and whether you typed a question or changed a filter",
            "Your question and the filters applied, with some text masked (see below)",
            "Whether the question was judged in scope, and whether you chose to search anyway",
            "How the site decided to handle it, such as starting a new search or asking you to clarify, and why",
            "The IDs of the returned datasets, in order, and the number of relevant results",
            "How long each step and the whole search took",
            "The outcome and its reason, and the HTTP status code (a number that shows whether the request succeeded)",
            "Identifiers for the request, session and turn",
          ],
        },
        {
          title: "When you click a result or give feedback",
          items: [
            "The time and the action: clicking a result, rating an answer as helpful or not, or marking a result as irrelevant",
            "The request, search session and turn it belongs to",
            "The dataset ID and rank, when applicable",
            "Your previous choice, if you change a rating",
          ],
        },
        {
          title: "Masking",
          items: [
            "Text in questions and filters that matches an email address, phone number or Taiwan national ID pattern is masked.",
            "Other text is not masked and may still identify you.",
            "On the test site, search events keep only the masked copy.",
          ],
        },
        {
          title: "Where it is kept",
          items: [
            "Events go first to the source container logs (the log files each service writes as it runs), then to a private Loki search log. Loki is a system that stores logs in one place.",
            "If storage fills up, older central records may be removed sooner.",
            "A count of events that failed to be recorded is used for monitoring.",
          ],
        },
      ],
      access:
        "Maintainers and system operators with access to the source logs or the private search log.",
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
            "Search filters and conversation state",
            "Result IDs and the latest reply",
            "IDs used to manage the session, and your consent status",
            "For a follow-up about a specific dataset, possibly the related question text",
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
        "Your browser can use your own active session. The web service and maintainers with storage access can access the data on the server.",
      periods: [
        { label: "Session lifetime", key: "sessions" },
        { label: "Reply recovery limit", key: "replyRecovery" },
      ],
    },
    {
      id: "quotas",
      heading: "Visitor quotas",
      lead: "To keep the service fair, the gateway counts searches and new sessions separately for each visitor, each source network and the whole site.",
      groups: [
        {
          title: "How counting works",
          items: [
            "A visitor cookie (a small piece of data the site stores in your browser) lets the site recognize the same visitor.",
            "The counters are kept in a private Redis store and use only a visitor code, a network code and the time window.",
            "A network code is calculated with a key from the first part of your IP address: the first 24 bits for IPv4 (/24) or the first 48 bits for IPv6 (/48).",
          ],
        },
        {
          title: "How long counts last",
          items: [
            "Each counter expires at the end of its own fixed window.",
            "Old counts on disk are cleared when Redis rewrites its log file.",
          ],
        },
      ],
      access:
        "The gateway and maintainers with access to quota storage. You can see how much of your own allowance is left.",
      periods: [
        {
          label:
            "Search quota window (set separately for visitor, network and site)",
          key: "turnQuota",
        },
        { label: "New session quota window", key: "sessionQuota" },
      ],
    },
    {
      id: "cookies",
      heading: "Cookies and browser storage",
      lead: "The site stores some data in your browser, mainly for the human check, visitor quotas and your language choice.",
      groups: [
        {
          title: "Human check (confirms you are not an automated program)",
          items: [
            "Your browser gets a verification ID cookie for 30 minutes.",
            "After you pass, it gets a signed pass cookie for 24 hours. The pass holds verification details and a hash (a code calculated from the original data) used to check the IP address you connect from.",
            "If the request before the check included the page you came from (the referrer), a cookie holds it for up to one minute so it can be restored after the check.",
            "During the check, the server can hold the challenge details, your IP address, browser identification string (the browser and system details your browser sends) and referrer in memory for 30 minutes.",
          ],
        },
        {
          title: "Visitor quotas",
          items: [
            "The gateway keeps a visitor ID, quota group and expiry time in an encrypted guest cookie, valid for up to 24 hours from issue.",
          ],
        },
        {
          title: "Browser storage",
          items: [
            "Language choice: kept until you clear it.",
            "Notice dismissal: kept for the current tab.",
            "A question or draft typed before the check: kept unmasked for the current tab. The search page reads and removes it when you return.",
            "Retry marker: used to resend your search once after the check. It holds only an ID and a timestamp, is valid for two minutes and is removed when used. Expired markers are cleaned up when a new one is registered.",
          ],
        },
      ],
      access:
        "Your browser and the gateway services that handle verification and visitor quotas.",
      periods: [],
    },
    {
      id: "access-logs",
      heading: "Connection logs",
      lead: "The gateway and website services keep connection records, but the test site’s connection logs leave out your raw IP address and questions.",
      groups: [
        {
          title: "What is recorded",
          items: [
            "The request ID, HTTP status code and processing time",
            "Depending on the service, the event type and route category (which part of the site the request was for), or the HTTP method (such as GET or POST)",
            "In some records, a source network code, sample count, block flag or upstream request ID (the ID used when the request is passed to a backend service)",
            "The network code is calculated from an IPv4 /24 or IPv6 /48 prefix, using a key that changes periodically.",
          ],
        },
        {
          title: "What is left out",
          items: [
            "The test site’s connection logs omit raw IP addresses, browser identification strings, full URLs, questions and cookies.",
          ],
        },
        {
          title: "Where it is kept",
          items: [
            "The private Loki access log keeps selected records of rate limiting (limits on request speed), quota denials, verification failures, upstream errors and abuse.",
            "Older records may be removed sooner to stay within storage limits.",
          ],
        },
      ],
      access:
        "Maintainers and designated incident responders with access to the source logs or the private access log.",
      periods: [
        { label: "Central log retention", key: "accessLoki" },
        { label: "Network code key lifetime", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "Optional search test records",
      lead: "When test recording is available, you can turn it on in Help improve search. Your choice applies only to the next new search.",
      groups: [
        {
          title: "What the record includes",
          items: [
            "Your search: the wording used to search and its translations, the time and time zone, and the filters and plan that ran",
            "The site’s side: clarification text, and the site’s replies and their status",
            "Results: datasets considered and returned; card titles, formats and date coverage; rankings and scores",
            "Processing: each step and its timing, software and data versions, and hashes used to replay the search",
            "For an AI summary: citations and validation metadata, including which datasets were cited",
          ],
        },
        {
          title: "Not added separately to the record",
          items: [
            "Your connection’s IP address, cookies, access tokens (the credentials your browser uses to reach its session) or the model’s hidden reasoning",
          ],
        },
        {
          title: "How records are kept",
          items: [
            `The server keeps records in a private folder, up to ${privacyPolicy.traceSessionCap} search sessions by default.`,
            "A record’s age counts from its first write. While the test recording service is running, it checks for expired records and deletes them.",
            "Through the public entrance, each source network can start one recorded session every 24 hours. That count uses a network code and is kept apart from the records.",
          ],
        },
      ],
      access: "Maintainers with permission to view test records.",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "Abuse sampling and temporary blocks",
      lead: "To prevent abuse, the gateway briefly counts unusual requests and can apply a short block when a limit is reached.",
      groups: [
        {
          title: "How it works",
          items: [
            "The gateway uses your full IP address in memory to limit connection and request rates, and samples requests that are rate-limited, over quota or blocked.",
            "Abuse counters and blocks identify you by your full IP address together with a hash of your verification credential (the verification ID or pass cookie from the human check).",
            "Questions are normalized (written in one consistent form) and compared using a short-lived keyed code. Repeated questions that reach a threshold only raise a signal and don’t cause a block.",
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
        "The gateway, and maintainers and designated incident responders with access to the relevant logs.",
      periods: [
        { label: "Sampling counter expiry", key: "abuseSampling" },
        { label: "Longest abuse counter window", key: "abuseCounters" },
        { label: "Temporary block duration", key: "abuseBlock" },
      ],
    },
    {
      id: "source-logs",
      heading: "Source container logs",
      lead: "Besides the central logs, search events and connection records also stay in the log files written by the services that produced them (container logs).",
      groups: [
        {
          title: "How long these files stay",
          items: [
            "The test site’s nodes (the machines that run the services) are configured for up to three 10 MiB files per container.",
            "Files still being written rotate by size (a new file starts when one is full) and have no fixed age limit.",
            "A daily cleanup deletes rotated product log files that were last modified more than 24 hours ago.",
            "When a container stops, its last log file is not covered by the daily cleanup. It stays until the container is replaced or its Pod (a group of containers that run together) is removed.",
            "The office entrance keeps separate container logs that rotate by size.",
            "Records in the central logs follow the central retention periods. Source files follow the rules above.",
          ],
        },
      ],
      access:
        "Maintainers and designated incident responders with access to service host or node logs.",
      periods: [],
    },
    {
      id: "metrics",
      heading: "Usage and performance statistics",
      lead: "The site keeps usage and performance statistics. These statistics omit question text, IP addresses and visitor IDs.",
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
            "Statistics are kept in a private Prometheus store, a monitoring system for numbers collected over time. Older statistics may be removed sooner to stay within its storage limit.",
            "The monitoring dashboard keeps event annotations for seven days and alert notification history for five days.",
          ],
        },
      ],
      access:
        "Maintainers with access to the private dashboard or monitoring storage.",
      periods: [{ label: "Statistics retention", key: "prometheus" }],
    },
    {
      id: "country-counts",
      heading: "Country or region counts",
      lead: "Country or region counting is enabled on the test site. It keeps only totals for each country or region, not individual IP addresses.",
      groups: [
        {
          title: "How counting works",
          items: [
            "The gateway sends sampled public IP addresses to an internal collector.",
            "For private network addresses it sends only a fixed marker. Health checks (automatic requests that confirm the service is running) are not counted.",
            "The collector looks up the country or region in a local database, adds one to that total and discards the input.",
            "Observations it can’t map go into a private or unknown group.",
          ],
        },
        {
          title: "What is kept",
          items: [
            "Prometheus keeps totals by country or region. It doesn’t store individual IP addresses or browser identification strings.",
            "Some traffic, such as rate-limited requests, is sampled. The totals count observed requests and can’t be used to count visitors.",
          ],
        },
      ],
      access:
        "The collector handles addresses in memory. Maintainers with access to the private dashboard or storage can see the totals.",
      periods: [{ label: "Statistics retention", key: "prometheus" }],
    },
  ],
};
