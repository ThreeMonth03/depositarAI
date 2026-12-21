import { useEffect, useLayoutEffect, useState } from "react";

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
    if (location.hash !== "#test-records") return;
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
      <main className="help-page privacy-page" aria-labelledby="privacy-title">
        <h1 id="privacy-title">{m.privacyTitle}</h1>
        <p className="privacy-intro">{copy.intro}</p>
        <div className="help-content">
          {copy.entries.map(
            ({ id, heading, description, storage, access, periods }) => (
              <section aria-labelledby={id} key={id}>
                <h2 id={id} tabIndex={id === "test-records" ? -1 : undefined}>
                  {heading}
                </h2>
                <p>{description}</p>
                {id === "test-records" && (
                  <TestRecordNotice policy={tracePolicy} m={m} />
                )}
                <p>{storage}</p>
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

type RetentionKey = keyof typeof retention;

type Entry = {
  id: string;
  heading: string;
  description: string;
  storage: string;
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
    "這裡說明 depositar AI 測試站為了提供搜尋、改善結果及維護服務，目前如何使用及保存資料。網站在自有環境處理這些資料，沒有使用第三方分析服務。",
  access: "誰可以存取",
  contact: "搜尋到期或重新整理頁面後，請把紀錄編號寄到這個信箱，要求刪除紀錄：",
  traceRetention: "測試紀錄到期設定",
  tracePolicyUnavailable: "目前無法讀取測試紀錄的保存期限及刪除聯絡方式。",
  periodWithDays: (period, days) => `${period}（${days} 天）`,
  entries: [
    {
      id: "search-events",
      heading: "搜尋、點擊與回饋",
      description:
        "網站與搜尋服務記錄每次搜尋或調整條件的時間、輸入類型、搜尋範圍及是否覆寫、規劃決定及原因、套用的條件、依順序回傳的資料集識別碼、相關結果筆數、各階段與整體處理時間、結果狀態及原因、HTTP 狀態，以及請求、對話和回合的識別資訊。" +
        "分析用的提問及條件會遮蔽符合電子郵件、電話及臺灣身分證字號格式的內容。其餘文字仍可能辨認出個人。測試站的搜尋事件只存這份分析文字。",
      storage:
        "點擊結果連結、選擇回答有沒有幫助，或標示結果不相關時，網站記錄時間、動作、對應的請求、搜尋對話和回合，以及適用的資料集識別碼與排名。變更回饋時也會記下先前的選項。" +
        "搜尋、點擊和回饋事件寫入來源容器日誌，再集中保存到私有的 Loki 搜尋日誌。空間不足時會提早清除較舊的集中紀錄。漏記事件的計數另用於監控。",
      access: "有權讀取來源或私有搜尋日誌的維護人員及系統管理人員。",
      periods: [{ label: "集中保存期限", key: "qaLoki" }],
    },
    {
      id: "sessions",
      heading: "搜尋對話",
      description:
        "為了讓你追問或在連線中斷後取回剛完成的回覆，網站暫存搜尋條件、對話狀態、結果識別碼、最近一次回覆，以及用於管理對話的識別碼和同意狀態。追問個別資料集時，也可能暫存相關提問文字。",
      storage:
        "測試站把對話放在私有的 Redis 儲存服務，其中的提問文字不經遮蔽。對話自建立起計時，取回回覆用的暫存也會隨對話到期。Redis 正常運作時每小時重寫磁碟日誌，清除已過期的資料。",
      access:
        "你的瀏覽器可取用自己的有效對話。網站服務及有權管理儲存的維護人員可存取伺服器資料。",
      periods: [
        { label: "對話有效期", key: "sessions" },
        { label: "回覆暫存上限", key: "replyRecovery" },
      ],
    },
    {
      id: "quotas",
      heading: "訪客額度",
      description:
        "網站閘道按訪客、來源網段及全站計算搜尋提交和新對話的次數，讓大家能公平使用服務。網站用訪客 Cookie 辨認同一訪客，私有 Redis 計數只使用訪客代碼、以金鑰從 IPv4 /24 或 IPv6 /48 算出的網段代碼，以及各自的時段。",
      storage:
        "計數在各自的固定時段結束時到期，磁碟上的舊計數在 Redis 重寫後清除。",
      access:
        "網站閘道和有權管理額度儲存的維護人員。訪客可以看到自己的剩餘額度。",
      periods: [
        { label: "搜尋額度時段，依訪客、網段及全站各自設定", key: "turnQuota" },
        { label: "新對話額度時段", key: "sessionQuota" },
      ],
    },
    {
      id: "cookies",
      heading: "Cookie 與瀏覽器儲存",
      description:
        "人機驗證會在瀏覽器儲存驗證編號，效期 30 分鐘。通過後會取得效期 24 小時的簽章通行 Cookie，內含驗證資訊和用來比對連線 IP 位址的雜湊。若驗證前的請求帶有來源頁面資訊，另有一個最長 1 分鐘的 Cookie，用於返回後還原該資訊。入口另用加密的訪客 Cookie 保存訪客代碼、額度群組和到期時間，從發出起最長有效 24 小時。" +
        "驗證時，伺服器記憶體可暫存驗證資料、IP 位址、瀏覽器識別字串及來源頁面，效期 30 分鐘。",
      storage:
        "瀏覽器會保存語言偏好直到清除。分頁可暫存公告已讀及驗證前未遮蔽的提問或草稿，回到搜尋頁時取出文字並清除。待重送標記只存識別碼和時間，有效 2 分鐘，使用後移除，也會在下次登記時清理過期標記。",
      access: "你的瀏覽器和處理驗證、訪客額度的入口服務。",
      periods: [],
    },
    {
      id: "access-logs",
      heading: "連線日誌",
      description:
        "入口及網站服務的連線紀錄包括請求識別碼、HTTP 狀態及處理時間，並依服務記錄事件類型與路由類別，或 HTTP 方法。部分紀錄含來源網段代碼、抽樣計數、封鎖標記或上游請求識別碼。網段代碼取自 IPv4 /24 或 IPv6 /48，以定期更換的金鑰計算。" +
        "測試站的連線日誌省略原始 IP 位址、瀏覽器識別字串、完整網址、提問及 Cookie。",
      storage:
        "私有的 Loki 存取日誌集中保存部分限流、超額、驗證失敗、上游錯誤和異常流量紀錄。日誌達到儲存上限時，舊紀錄可能提早清除。",
      access: "有權讀取來源或私有存取日誌的維護人員及指定的事件處理人員。",
      periods: [
        { label: "集中保存期限", key: "accessLoki" },
        { label: "來源代碼金鑰有效期", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "自願提供的搜尋測試紀錄",
      description:
        "網站能提供測試紀錄時，你在「協助改進搜尋」的勾選只會套用到接下來的新搜尋。" +
        "紀錄內容包括：搜尋用的說法與譯文、搜尋時間與時區、搜尋條件與實際執行的計畫、請你補充說明的文字、網站的回覆訊息與狀態、考慮過及最後列出的資料集、結果卡片的標題、格式與涵蓋期間、排序與分數、各處理步驟與耗時、使用的程式與資料版本，以及用來重播搜尋的雜湊值。" +
        "有 AI 摘要時，紀錄也會保存引用資料與驗證資訊，包括引用了哪些資料集。網站不會另外把你的連線 IP 位址、Cookie、存取權杖，或模型沒有顯示出來的推理內容寫進測試紀錄。",
      storage: `紀錄存放在伺服器的私有目錄，預設最多保存 ${privacyPolicy.traceSessionCap} 段搜尋。保存期限從第一筆紀錄寫入時起算；測試紀錄服務運作時，會檢查並刪除到期的紀錄。從公開入口使用時，每個來源網段每 24 小時最多開啟一段紀錄。這個次數以網段代碼計算，和紀錄分開存放。`,
      access: "獲准查看測試紀錄的維護人員。",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "異常流量抽樣與暫時封鎖",
      description:
        "入口在記憶體中用完整 IP 位址限制連線和請求速率，並抽樣記錄限流、超額或封鎖的請求。異常計數及封鎖以完整 IP 位址搭配驗證憑證的雜湊識別。入口另用有金鑰的短期代碼比對正規化後的提問。重複提問達到門檻時只產生訊號。驗證失敗、個別訪客超額或不安全拒絕達到各自門檻時可暫時封鎖該憑證。",
      storage:
        "計數和封鎖狀態留在記憶體。封鎖及重複提問訊號記錄規則、請求識別碼、用金鑰從完整 IP 位址算出的短期來源代碼，以及封鎖秒數。這些紀錄依連線日誌的期限保存。",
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
      description:
        "集中保存之外，搜尋事件和連線紀錄也留在產生它們的容器日誌。測試站的節點設定為每個容器最多 3 個檔案，每個 10 MiB。仍在寫入的檔案依大小輪替，沒有固定的天數上限。節點每天檢查產品容器的輪替封存，移除最後修改時間已超過 24 小時的檔案。容器停止後，最後一個日誌檔不在每日清理範圍內，會留到容器被替換或所在的 Pod 被移除為止。辦公室入口的容器日誌另依大小輪替。",
      storage:
        "集中日誌的期限適用於其中的資料。來源容器日誌依上述的輪替和清理規則保存。",
      access: "有權讀取服務主機或節點日誌的維護人員和指定的事件處理人員。",
      periods: [],
    },
    {
      id: "metrics",
      heading: "用量與效能統計",
      description:
        "服務統計搜尋回合、結果狀態、各類拒絕、需要澄清的次數、沒有結果或只有較不相關結果的比例、文字追問、已套用的地理條件、處理時間、漏記的事件、點擊和回饋。" +
        "也會按防禦層和類別統計請求和事件的總數，例如人機驗證、入口拒絕、暫時封鎖、錯誤及異常流量訊號。這些統計省略提問文字、IP 位址和訪客識別碼。",
      storage:
        "統計保存在私有的 Prometheus。儲存達到上限時會提早移除較舊的統計。監控平台保留事件註記 7 天，告警通知紀錄 5 天。",
      access: "有權使用私有監控儀表板或管理監控儲存的維護人員。",
      periods: [{ label: "統計保存期限", key: "prometheus" }],
    },
    {
      id: "country-counts",
      heading: "國家或地區統計",
      description:
        "測試站已啟用國家或地區統計。入口把符合抽樣規則的公用 IP 位址送給站內收集服務。私有來源只送固定標記，健康檢查不計。收集服務用本機資料庫查詢，增加各國家或地區的計數，隨即丟棄輸入。無法對應的觀測歸為「私有或未知」。",
      storage:
        "Prometheus 只保存各國家或地區的觀測請求數，不存逐筆 IP 位址或瀏覽器識別字串。限流等請求會抽樣，數字代表觀測到的請求，無法用來計算訪客人數。",
      access:
        "收集服務在記憶體處理位址。有權使用私有儀表板或管理儲存的維護人員可查看總數。",
      periods: [{ label: "統計保存期限", key: "prometheus" }],
    },
  ],
};

const en: PrivacyCopy = {
  intro:
    "This page explains what the depositar AI test site collects to provide search, improve results, and keep the service running. The site processes this data on its own infrastructure and uses no third-party analytics service.",
  access: "Who can access it",
  contact:
    "If the search has expired or you’ve reloaded the page, email the record ID to this address to ask for deletion:",
  traceRetention: "Test record expiry setting",
  tracePolicyUnavailable:
    "The retention period and deletion contact are currently unavailable.",
  periodWithDays: (period, days) => `${period} (${days} days)`,
  entries: [
    {
      id: "search-events",
      heading: "Searches, clicks and feedback",
      description:
        "For each search or filter edit, the site and search service record the time, input type, scope and any scope override, planning decision and reason, filters applied, ordered dataset IDs, relevant result count, step and total timings, outcome and reason, HTTP status, and identifiers for the request, session and turn. " +
        "The analysis copy masks text that matches email, phone or Taiwan national ID patterns in questions and filters. Other text may still identify someone. The test site’s search events keep this analysis copy.",
      storage:
        "When you click a result, rate an answer or mark a result as irrelevant, the site records the time, action, request, search session and turn, plus the dataset ID and rank when applicable. A change of rating also records the previous choice. " +
        "Search, click and feedback events go to the source container logs and the private Loki search log. Older central records may be removed sooner if storage fills up. Counts of dropped events are used for monitoring.",
      access:
        "Maintainers and system operators with access to source or private search logs.",
      periods: [{ label: "Central log retention", key: "qaLoki" }],
    },
    {
      id: "sessions",
      heading: "Search sessions",
      description:
        "The site temporarily keeps search filters, conversation state, result IDs, the latest reply, and session and consent information. This lets you ask follow-up questions or recover a completed reply after a connection drops. A follow-up about a specific dataset can also keep the related question text temporarily.",
      storage:
        "The test site uses a private Redis store. Question text kept in the session is unmasked. Expiry runs from session creation, and saved replies expire by the end of the session. When healthy, Redis rewrites its disk log hourly to remove expired data.",
      access:
        "Your browser can access your own active session. The web service and maintainers with storage access can access the server data.",
      periods: [
        { label: "Session lifetime", key: "sessions" },
        { label: "Reply recovery limit", key: "replyRecovery" },
      ],
    },
    {
      id: "quotas",
      heading: "Visitor quotas",
      description:
        "The gateway counts search submissions and new sessions per visitor, source network and site so visitors can share capacity. The site uses a visitor cookie to recognize the same visitor. The private Redis counters use visitor codes, keyed codes for IPv4 /24 or IPv6 /48 prefixes, and the time window.",
      storage:
        "Counters expire at the end of their own fixed windows. Redis clears expired records from disk when it rewrites its disk log.",
      access:
        "The gateway and maintainers with quota storage access. Visitors can see their own remaining allowance.",
      periods: [
        {
          label: "Search quota window, set per visitor, network and site rule",
          key: "turnQuota",
        },
        { label: "New session quota window", key: "sessionQuota" },
      ],
    },
    {
      id: "cookies",
      heading: "Cookies and browser storage",
      description:
        "The browser gets a verification ID cookie for 30 minutes. After a successful check it gets a signed pass cookie for 24 hours. The pass holds verification details and a hash used to check the connecting IP address. If the verification request had a referrer, a cookie can hold it for up to one minute so it can be restored after the redirect. The gateway also keeps a visitor ID, quota group and expiry in an encrypted guest cookie, valid for up to 24 hours from issue. " +
        "The verifier can hold challenge details, the IP address, browser identification string and referrer in server memory for 30 minutes.",
      storage:
        "Your browser keeps your language choice until it is cleared. A tab can keep a notice dismissal and your unmasked question or draft during verification. The search page reads and removes the pending text when you return. A retry marker holds only an ID and timestamp. It is valid for two minutes and is removed when used or cleaned up when a new retry is registered.",
      access:
        "Your browser and the gateway services that handle verification and visitor quotas.",
      periods: [],
    },
    {
      id: "access-logs",
      heading: "Connection logs",
      description:
        "The gateway and website services log the request ID, HTTP status and elapsed time. Depending on the service, they also log an event type and route category or the HTTP method. Some records include a source network code, sample count, block flag or upstream request ID. The network code is calculated from an IPv4 /24 or IPv6 /48 prefix using a key that changes periodically. " +
        "The test site’s connection logs omit raw IP addresses, browser identification strings, full URLs, questions and cookies.",
      storage:
        "The private Loki access log keeps selected rate limits, quota denials, verification failures, upstream errors and abuse records. Older records may be removed sooner to stay within storage limits.",
      access:
        "Maintainers and designated incident responders with access to source or private access logs.",
      periods: [
        { label: "Central log retention", key: "accessLoki" },
        { label: "Source code key lifetime", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "Optional search test records",
      description:
        "When test recording is available, your choice in Help improve search applies only to the next new search. " +
        "The record includes the search wording and translations, time and time zone, filters and the plan that ran, clarification text, the site’s replies and their status, datasets considered and returned, card titles, formats and date coverage, rankings and scores, processing steps and timings, software and data versions, and hashes used to replay the search. " +
        "For AI summaries, it also keeps citations and validation metadata, including which datasets were cited. The site doesn’t separately add your connection’s IP address, cookies, access tokens or the model’s hidden reasoning to the test record.",
      storage: `The server keeps records in a private folder, up to ${privacyPolicy.traceSessionCap} search sessions by default. A record’s age counts from its first write. While the test recording service is running, it checks for expired records and deletes them. Through the public entrance, each source network can start one recorded session every 24 hours. That count uses a coded network ID and is kept apart from the records.`,
      access: "Maintainers with permission to view test records.",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "Abuse sampling and temporary blocks",
      description:
        "The gateway uses the full IP address in memory to limit connection and request rates and sample rate-limited, over-quota or blocked requests. Abuse counters and blocks use the full IP address together with a hash of the verification credential. A separate short-lived keyed code compares normalized questions. Repeated questions can trigger a signal. Repeated verification failures, individual quota denials or unsafe refusals can temporarily block that credential.",
      storage:
        "Counters and blocks stay in memory. A block or repeat-question event records the rule, request ID, short-lived keyed code derived from the full IP address, and block duration in seconds. These records follow the connection log retention periods.",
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
      description:
        "Search events and connection records also stay in the container logs that produced them. The test site’s nodes are configured for up to three 10 MiB files per container. Active files rotate by size and have no fixed age limit. A daily cleanup deletes rotated product log files that were last modified more than 24 hours ago. When a container stops, its last log file is not covered by the daily cleanup and stays until the container is replaced or its Pod is removed. The office entrance keeps separate container logs that rotate by size.",
      storage:
        "Central retention applies to the records stored in the central logs. Source files follow the rotation and cleanup described above.",
      access:
        "Maintainers and designated incident responders with access to service host or node logs.",
      periods: [],
    },
    {
      id: "metrics",
      heading: "Usage and performance statistics",
      description:
        "The service counts search turns, outcomes, refusals by reason, clarification requests, rates of no results or only weak results, text follow-ups, geographic filters applied, processing times, dropped events, clicks and feedback. " +
        "It also keeps request and event totals by defense layer and category, such as verification checks, gateway denials, temporary blocks, errors and abuse signals. These statistics omit question text, IP addresses and visitor IDs.",
      storage:
        "The private Prometheus store may remove older statistics sooner to stay within its storage limit. The monitoring dashboard keeps event annotations for seven days and alert notification history for five days.",
      access:
        "Maintainers with access to the private dashboard or monitoring storage.",
      periods: [{ label: "Statistics retention", key: "prometheus" }],
    },
    {
      id: "country-counts",
      heading: "Country or region counts",
      description:
        "Country or region counting is enabled on the test site. The gateway sends sampled public IP addresses to an internal collector. It sends a fixed marker for private sources and skips health checks. The collector uses a local database to look up the country or region, adds one to the total and discards the input. Unmapped observations go into a private or unknown group.",
      storage:
        "Prometheus keeps totals by country or region. The country collection does not store individual IP addresses or browser identification strings. The gateway samples some traffic, such as rate-limited requests. The totals count request observations.",
      access:
        "The collector handles addresses in memory. Maintainers with access to the private dashboard or storage can see the totals.",
      periods: [{ label: "Statistics retention", key: "prometheus" }],
    },
  ],
};
