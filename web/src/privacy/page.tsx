import { useEffect, useLayoutEffect, useState } from "react";
import { requestTracePolicy } from "../api";
import type { TracePolicy } from "../api";
import { traceRetentionPeriod, useLocale, useMessages } from "../locale";
import { BrandMark, LocaleToggle } from "../search-help";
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

  function retentionLabel(key: RetentionKey) {
    const value = retention[key];
    if ("files" in value)
      return copy.logRotation(value.files, value.fileSizeMB);
    const { amount, unit } = value;
    return amount === 0
      ? copy.noTimeExpiry
      : new Intl.NumberFormat(locale, {
          style: "unit",
          unit,
          unitDisplay: "long",
        }).format(amount);
  }

  return (
    <div className="app-shell">
      <header className="help-header">
        <BrandMark />
        <a className="help-link" href="/help#privacy">
          <span aria-hidden="true">←</span> {m.privacyBackToHelp}
        </a>
      </header>
      <main className="help-page privacy-page" aria-labelledby="privacy-title">
        <div className="privacy-title-row">
          <h1 id="privacy-title">{m.privacyTitle}</h1>
          <LocaleToggle />
        </div>
        {privacyPolicy.showDraftBanner && (
          <p className="privacy-draft">{copy.draft}</p>
        )}
        <p className="privacy-intro">{copy.intro}</p>
        <div className="help-content">
          {copy.entries.map(
            ({
              id,
              heading,
              description,
              storage,
              access,
              periods,
              planned,
            }) => (
              <section aria-labelledby={id} key={id}>
                <h2 id={id}>{heading}</h2>
                {planned && <p className="help-note">{copy.planned}</p>}
                <p>{description}</p>
                <p>{storage}</p>
                {id === "test-records" && (
                  <>
                    {tracePolicy?.available === false && (
                      <p>
                        {tracePolicy.unavailable_reason ===
                        "deletion_contact_missing"
                          ? m.traceDeletionContactMissing
                          : m.traceUnavailable}
                      </p>
                    )}
                    {tracePolicy === null && (
                      <p>{copy.tracePolicyUnavailable}</p>
                    )}
                    {tracePolicy?.deletion_contact && (
                      <p>
                        {copy.contact}{" "}
                        <a href={`mailto:${tracePolicy.deletion_contact}`}>
                          {tracePolicy.deletion_contact}
                        </a>
                      </p>
                    )}
                  </>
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
    </div>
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
  planned?: boolean;
};

type PrivacyCopy = {
  draft: string;
  intro: string;
  planned: string;
  access: string;
  contact: string;
  traceRetention: string;
  tracePolicyUnavailable: string;
  noTimeExpiry: string;
  logRotation: (files: number, size: number) => string;
  entries: readonly Entry[];
};

const zhTW: PrivacyCopy = {
  draft: "草稿：待單位確認",
  intro:
    "以下說明 depositar AI 為了提供搜尋、改善結果及維護服務所使用的資料。保存方式與時間依部署設定而定，這裡列出預設值。",
  planned: "待啟用",
  access: "誰可以存取",
  contact: "搜尋到期或重新整理後，請將紀錄編號寄至下列信箱要求刪除。",
  traceRetention: "測試紀錄保存上限",
  tracePolicyUnavailable: "目前無法讀取測試紀錄的保存期限及刪除聯絡方式。",
  noTimeExpiry: "不按時間到期",
  logRotation: (files, size) => `每個容器最多 ${files} 個檔案，每個 ${size} MB`,
  entries: [
    {
      id: "search-events",
      heading: "搜尋、點擊與回饋",
      description:
        "搜尋紀錄預設開啟。網站記錄提問、搜尋範圍和規劃判斷、套用的條件、回傳的資料集與順序、相關筆數、處理時間和結果狀態。搜尋服務也會記錄模型處理各階段的等候和執行時間。分析用的提問和條件會遮蔽符合電子郵件、電話及臺灣身分證字號格式的文字，其他內容仍可能辨認出個人。" +
        (privacyPolicy.recordRawQuestions
          ? "設定也會另存未遮蔽的提問原文。"
          : "另存未遮蔽提問原文的設定預設關閉。"),
      storage:
        "點擊結果連結、選擇回答有沒有幫助，或標示一筆結果不相關時，網站也會記錄該動作，並在適用時記下資料集和排名。維護人員用請求與搜尋對話的識別碼串連事件，分析搜尋品質。網站伺服器和搜尋服務將事件寫入各自的容器日誌，舊檔依大小輪替。",
      access: "有權讀取服務日誌的維護人員。",
      periods: [{ label: "容器日誌輪替", key: "appLogs" }],
    },
    {
      id: "sessions",
      heading: "搜尋對話",
      description:
        "為了讓你追問或在連線中斷後取回剛完成的回覆，網站暫存搜尋條件、對話狀態、結果識別碼、最近一次回覆，以及用於管理對話的識別碼和同意狀態。追問個別資料集時，也可能暫存相關提問文字。AI 概覽請求會暫存搜尋主題、套用的條件及結果識別碼。細化同一主題時，也可能暫存本輪提問。",
      storage:
        "受管理的部署把對話放在私有的 Redis 儲存服務，獨立網站也可在伺服器記憶體暫存。對話自建立起計時，AI 概覽請求和取回回覆用的暫存最晚會隨對話到期。重設對話會刪除儲存的概覽請求。Redis 的磁碟寫入紀錄會在重寫後清除已刪除或過期的資料。",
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
        "網站閘道按訪客、來源網段及全站計算搜尋提交和新對話的次數，讓大家能公平使用服務。網站用訪客 Cookie 辨認同一訪客，私有 Redis 計數只使用訪客及網段的代碼和時段。",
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
      id: "access-logs",
      heading: "連線與驗證紀錄",
      description:
        "網站入口的 Nginx 和 APISIX 記錄請求識別碼、路由類別、狀態、處理時間，以及驗證、限流或額度結果。部分異常紀錄包含可短期比對的來源網段代碼。維護人員用這些紀錄追查錯誤和異常流量。",
      storage:
        "Anubis 的容器日誌在受管理的部署中關閉，驗證結果由外層入口記錄。一般入口紀錄省略原始 IP 位址、瀏覽器識別資訊及完整網址。入口和網站閘道的容器日誌依大小輪替。",
      access: "有權讀取服務日誌的維護人員及指定的事件處理人員。",
      periods: [
        { label: "外層入口及 APISIX 日誌輪替", key: "ingressLogs" },
        { label: "網站閘道日誌輪替", key: "nativeGatewayLogs" },
        { label: "來源代碼金鑰的更新週期", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "自願提供的搜尋測試紀錄",
      description:
        "可提供測試紀錄時，「協助改進搜尋」的勾選只適用於接下來的新搜尋。網站會正規化 Unicode 與空白後保存提問，不會遮蔽內容，包括你輸入的任何地址或認證資料。請勿輸入密碼或其他秘密。" +
        "其他內容包括查詢說法與譯文、搜尋時間與時區、搜尋條件與執行計畫、澄清文字、搜尋回覆訊息與狀態、候選及回傳的資料集、卡片標題、格式與涵蓋日期、排序與分數、階段與處理時間、來源版本及用於重播的資料雜湊。" +
        "總覽紀錄保存引用資料與驗證資訊，包括哪些資料集被引用。網站不會另外把連線 IP 位址、Cookie、存取權杖或模型的隱藏推理寫入測試紀錄。",
      storage: `伺服器在私有目錄保存紀錄，預設最多 ${privacyPolicy.traceSessionCap} 段，從第一筆寫入起算。公開入口每個來源網段每 24 小時最多開啟一段紀錄。額度使用網段代碼，與紀錄分開保存。你可在對話有效時按「撤回並刪除紀錄」。`,
      access: "獲准查看測試紀錄的維護人員。",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "異常流量抽樣與暫時封鎖",
      planned: !privacyPolicy.abuseAuditEnabled,
      description:
        "入口會用短期計數辨識反覆驗證失敗、超額、重複提問及被判定不安全的請求。入口在記憶體中按 IP 位址計數，限流、超額或封鎖的請求採抽樣記錄。封鎖紀錄包含原因、請求識別碼、短期來源代碼及封鎖期限。判斷提問是否重複使用的是短期比對代碼。",
      storage:
        "計數和封鎖狀態放在入口記憶體，抽樣與封鎖紀錄寫入入口容器日誌。若使用集中日誌，接收的封鎖紀錄及部分入口拒絕紀錄依存取日誌設定保存。",
      access: "有權讀取入口日誌或私有日誌平台的維護人員及指定的事件處理人員。",
      periods: [
        { label: "抽樣計數有效期", key: "abuseSampling" },
        { label: "異常計數有效期", key: "abuseCounters" },
        { label: "暫時封鎖期限", key: "abuseBlock" },
        { label: "入口日誌輪替", key: "ingressLogs" },
      ],
    },
    {
      id: "central-logs",
      heading: "集中保存搜尋與存取紀錄",
      planned: !privacyPolicy.observabilityEnabled,
      description:
        "私有的 Loki 日誌服務會分開保存搜尋與回饋事件，以及部分入口連線與拒絕紀錄。維護人員用這些紀錄分析搜尋品質和調查異常流量。" +
        (privacyPolicy.recordIpAndUserAgent
          ? "入口會另外記錄原始 IP 位址及瀏覽器識別資訊，並以伺服器上的資料庫判斷國家或地區。"
          : "額外收集原始 IP 位址及瀏覽器識別資訊的設定預設關閉。啟用時，系統使用伺服器上的資料庫判斷國家或地區。"),
      storage:
        "舊紀錄到期後移除，儲存空間不足時會提早清除。國家或地區的統計總數可以在原始紀錄到期後繼續保存。",
      access: "獲准存取私有日誌平台的維護人員及指定的事件處理人員。",
      periods: [
        { label: "搜尋與回饋事件保存上限", key: "qaLoki" },
        { label: "存取日誌保存上限", key: "accessLoki" },
      ],
    },
    {
      id: "metrics",
      heading: "用量與效能統計",
      planned: !privacyPolicy.observabilityEnabled,
      description:
        "服務將搜尋次數、拒絕原因、需要澄清的提問、沒有結果或只有較不相關結果的比例、追問與地理條件的使用情形、處理時間、錯誤、漏記的事件及回饋彙整成統計。啟用入口連線收集時，也會統計觀測到的國家或地區。統計沒有提問文字、IP 位址或訪客識別碼。",
      storage:
        "統計儲存在私有的 Prometheus 服務。達到儲存容量上限時，會先移除最舊的資料。",
      access: "獲准使用私有監控儀表板的維護人員。",
      periods: [{ label: "按時間保存", key: "prometheus" }],
    },
  ],
};

const en: PrivacyCopy = {
  draft: "Draft pending policy confirmation",
  intro:
    "This page explains what depositar AI uses to provide search, improve results, and keep the service running. It lists the default retention settings. The deployed service may use different settings.",
  planned: "Pending activation",
  access: "Who can access it",
  contact:
    "After the search expires or you reload, email the record ID to request deletion.",
  traceRetention: "Test record retention limit",
  tracePolicyUnavailable:
    "The retention period and deletion contact are currently unavailable.",
  noTimeExpiry: "No time-based expiry",
  logRotation: (files, size) =>
    `Up to ${files} files per container, ${size} MB each`,
  entries: [
    {
      id: "search-events",
      heading: "Searches, clicks and feedback",
      description:
        "Search event logging is on by default. The site logs questions, search scope and planning decisions, filters, returned dataset IDs and order, relevant result counts, processing times and outcomes. The search service also logs queue and processing times for model calls. The analysis copy masks text that looks like email addresses, phone numbers or Taiwan national ID numbers in questions and filters. Other details may still identify someone. " +
        (privacyPolicy.recordRawQuestions
          ? "The setting also keeps a separate, unmasked copy of the question."
          : "The option to keep a separate, unmasked copy of the question is off by default."),
      storage:
        "When you click a result link, rate an answer or mark a result as irrelevant, the site logs the action and, when applicable, the dataset and its rank. Maintainers use request and search session IDs to link events and improve search. The web server and search service write these events to their container logs, which rotate by size.",
      access: "Maintainers with permission to read service logs.",
      periods: [{ label: "Container log rotation", key: "appLogs" }],
    },
    {
      id: "sessions",
      heading: "Search sessions",
      description:
        "The site temporarily keeps search filters, conversation state, result IDs, the latest reply, and session and consent information. This lets you ask follow-up questions or recover a completed reply after a connection drops. A follow-up about a specific dataset can also keep the related question text temporarily. The site stores the search topic, applied filters and result IDs for the AI overview request. It may also store your latest message when you refine the same topic.",
      storage:
        "Managed deployments hold sessions in a private Redis store. A standalone deployment can hold them in server memory. The session lifetime starts when you open it. Saved replies and overview requests expire by the end of the session. Resetting the session deletes the saved overview request. Redis removes deleted and expired entries from its disk log when it rewrites the log.",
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
        "The gateway counts search submissions and new sessions per visitor, source network and site so visitors can share capacity. The site uses a visitor cookie to recognize the same visitor. The private Redis counters use coded visitor and network identifiers and the time window.",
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
      id: "access-logs",
      heading: "Connection and verification logs",
      description:
        "Nginx and APISIX at the site entrance record request IDs, route categories, status, timing, and verification, rate limit or quota outcomes. Some exceptional records include a short-lived code for the source network. Maintainers use this information to investigate errors and unusual traffic.",
      storage:
        "Anubis container logging is disabled in managed deployments. The outer gateway records challenge outcomes. Standard ingress logs omit raw IP addresses, browser identification strings and full URLs. Ingress and website gateway container logs rotate by size.",
      access:
        "Maintainers and designated incident responders with permission to read service logs.",
      periods: [
        { label: "Outer ingress and APISIX log rotation", key: "ingressLogs" },
        { label: "Website gateway log rotation", key: "nativeGatewayLogs" },
        { label: "Source pseudonym key rotation interval", key: "sourceKey" },
      ],
    },
    {
      id: "test-records",
      heading: "Optional search test records",
      description:
        "When test recording is available, your choice in Help improve search applies to the next new search. The site normalizes Unicode and whitespace in your questions and saves them without redaction, including any addresses or credentials you type. Do not enter passwords or other secrets. " +
        "It also includes search wording and translations, time and time zone, filters and the executed plan, clarification text, search messages and outcomes, candidate and returned datasets, card titles, formats and date coverage, rankings and scores, processing stages and timings, source versions, and replay hashes. " +
        "For overviews, it keeps citations and validation metadata, including which datasets were cited. The site does not separately add the connection IP address, cookies, access tokens or hidden model reasoning to the test record.",
      storage: `The server keeps records in a private directory, with room for up to ${privacyPolicy.traceSessionCap} sessions by default. Retention starts at the first write. The public entrance allows one recorded session per source network every 24 hours. It keeps the coded network allowance separately from the record. While your session is active, select Stop sharing and delete this record.`,
      access: "Maintainers with permission to view test records.",
      periods: [],
    },
    {
      id: "abuse-audit",
      heading: "Abuse sampling and temporary blocks",
      planned: !privacyPolicy.abuseAuditEnabled,
      description:
        "The gateway uses short-lived counters for repeated verification failures, quota violations, repeated questions and requests classified as unsafe. The gateway counts by IP address in memory and samples rate-limited, over-quota and blocked requests. A block record includes the reason, request ID, short-lived source code and block duration. A short-lived code is used to compare questions.",
      storage:
        "The gateway keeps counters and blocks in memory and writes samples and block decisions to its container log. If central logging is enabled, forwarded block decisions and selected gateway denials follow the access log settings.",
      access:
        "Maintainers and designated incident responders with access to gateway logs or the private log service.",
      periods: [
        { label: "Sampling counter expiry", key: "abuseSampling" },
        { label: "Abuse counter expiry", key: "abuseCounters" },
        { label: "Temporary block duration", key: "abuseBlock" },
        { label: "Ingress log rotation", key: "ingressLogs" },
      ],
    },
    {
      id: "central-logs",
      heading: "Central search and access logs",
      planned: !privacyPolicy.observabilityEnabled,
      description:
        "The private Loki log service stores search and feedback events separately from selected connections and gateway denials. Maintainers use the records to improve search and investigate unusual traffic. " +
        (privacyPolicy.recordIpAndUserAgent
          ? "The gateway also logs raw IP addresses and browser identification strings and uses a local database to estimate the country or region."
          : "The option to collect raw IP addresses and browser identification strings is off by default. When enabled, a local database estimates the country or region."),
      storage:
        "Old records expire. They may be deleted sooner when storage runs low. Country or region totals can outlast the original records.",
      access:
        "Maintainers and designated incident responders with access to the private log service.",
      periods: [
        { label: "Search and feedback retention limit", key: "qaLoki" },
        { label: "Access log retention limit", key: "accessLoki" },
      ],
    },
    {
      id: "metrics",
      heading: "Usage and performance statistics",
      planned: !privacyPolicy.observabilityEnabled,
      description:
        "The service compiles search totals, refusal reasons, clarification requests, rates of no results or only weak results, follow-ups, geographic filters, processing times, errors, dropped events and feedback. If gateway traffic collection is enabled, it also counts observed requests by country or region. These statistics contain no question text, IP addresses or visitor IDs.",
      storage:
        "The statistics live in a private Prometheus service. The oldest data is removed first when storage reaches its limit.",
      access: "Maintainers with access to the private monitoring dashboard.",
      periods: [{ label: "Time-based retention", key: "prometheus" }],
    },
  ],
};
