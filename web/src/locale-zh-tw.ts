import choices from "./generated/choices";
import limits from "./generated/limits";
import type { HelpFacts } from "./help/facts";
import { helpPage } from "./help/facts";
import * as help from "./help/zh-tw";
import { datasets } from "./locale-zh-tw/datasets";
import { filters, spaced } from "./locale-zh-tw/filters";
import { map } from "./locale-zh-tw/map";
import { seePage, siteAnswers } from "./locale-zh-tw/site-answers";
import { areaLabel } from "./map-area";
import type { Facts } from "./privacy/facts";
import { withNames } from "./privacy/names";
import type { NoticeCatalog } from "./search/notices";
import {
  excludedNames,
  noticeLabels,
  removedLimits,
  unquotedLabels,
  unsetChoices,
} from "./search/notices";
type ResultSuffix = (count: number) => string;

const restoreSearch = "回到這個搜尋";
const undoChange = "復原";
const searchNumber = (version: number) => `（第 ${String(version)} 次）`;

function civilDate(value: string) {
  return value
    .split("-")
    .map((part, index) => `${Number(part)} ${"年月日"[index]}`)
    .join(" ");
}

function civilRange(start: string, end: string) {
  if (start === end) return civilDate(start);
  return start.length === 4 && end.length === 4
    ? start + "～" + end + " 年"
    : civilDate(start) + "～" + civilDate(end);
}

function duration(value: number) {
  if (value < 60) return `${Math.ceil(value)} 秒`;
  if (value < 3600) return `${Math.ceil(value / 60)} 分鐘`;
  return `${Math.ceil(value / 3600)} 小時`;
}

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return civilRange(start, end);
}

// A notice never names the site.
const texts = () => zhTW("", "");

const notices: NoticeCatalog = {
  off_topic: () =>
    "這次沒有搜尋，因為這看起來不像在找資料。如果你需要資料，請寫出主題，例如「河川水質」。",
  distress: () => texts().distressMessage,
  unsafe: () =>
    "這次沒有搜尋，因為網站無法處理這個要求。如果你需要這方面的公開資料，請寫出主題，例如「交通事故」。",
  missing_topic: () => "想找哪一類資料集？例如河川水質或氣候觀測。",
  conditions_omitted: ({ labels, explanation }) => {
    const names = removedLimits({ labels, explanation }).join("、");
    if (names) return `已移除「${names}」的限制，結果仍可能包含「${names}」。`;
    if (explanation === "unsupported")
      return `目前無法依「${unquotedLabels(labels, texts()).join("」、「")}」篩選。`;
    return `未套用的條件：${noticeLabels(labels, texts()).join("、")}。`;
  },
  place_exclusion_unapplied: ({ labels }) =>
    texts().placesKept(excludedNames(labels, texts()).join("、")),
  searched_as_text: ({ labels }) =>
    noticeLabels(labels, texts())
      .map((name) => `「${name}」`)
      .join("、") +
    "只用於文字搜尋，沒有用來篩選。如需篩選，請使用結果上方的篩選條件。",
  range_corrected: ({ start, end }) =>
    start && end ? "期間已改為 " + civilRange(start, end) + "。" : undefined,
  calendar_converted: ({ value, date, inferred }) =>
    `${value}已換算為西元 ${date}${inferred ? "。" : "；月份與日期按國曆處理。"}`,
  ambiguous_place: ({ value, options }) =>
    `${value || "地區"}可指${options.join("、")}。`,
  degraded: () =>
    "目前搜尋人數較多，這次直接以你輸入的文字搜尋，沒有套用訊息中的條件，也沒有 AI 摘要。如需篩選，請使用結果上方的篩選條件。",
  plan_unavailable: () =>
    "這次直接以你輸入的文字搜尋，沒有套用訊息中的條件，也沒有 AI 摘要。如需篩選，請使用結果上方的篩選條件。",
  file_contents_unavailable: () =>
    "網站只能讀取部分檔案的開頭，無法計算檔案中的數值。請開啟資料集查看原始檔案。",
  preference_unapplied: () => "你的偏好沒有當成篩選條件，請在資料集頁面確認。",
  no_preferred_area_match: () => "目前的結果都無法確認涵蓋你提到的地區。",
  recency_order: () =>
    "相關程度相同時，資料日期較新的排在前面。沒有資料日期的依最後更新日期排列，兩者都沒有的排在最後。",
  search_unchanged: () => "你的搜尋沒有變。想換個主題，請按「新搜尋」。",
  value_not_answered: () =>
    "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。",
  lunar_time_unapplied: () =>
    "沒有依農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。",
  direct_value_unavailable: () => "網站無法直接回答或比較數值。",
  version_excluded: () => "已排除目錄中能辨識的這個版本。",
  version_unconfirmed: () =>
    "無法從目錄確認哪個檔案是你要的版本，可開啟資料集查看檔案。",
  version_unlinked: ({ value, date }) =>
    `檔案版本 ${date} · ${value}。此目錄未提供檔案連結。`,
};

const zhTW = (site: string, siteTitle: string) => ({
  siteName: site,
  siteTitle,
  ...datasets,
  ...filters,
  ...map,
  notices,
  catalogSources: "目錄來源",
  aboutResults: "關於這次結果",
  generalOrdering: "這次的排序較不精確，較相符的資料集可能排在後面。",
  goToOverview: "前往 AI 摘要",
  backToOverview: "回到 AI 摘要",
  overviewLoading: "正在整理相關資料的重點…",
  overviewWarning: "可能有誤，請核對原始資料",
  overviewNote: "由 AI 撰寫，可能有誤，請核對原始資料。",
  overviewExpand: "看完整摘要",
  overviewCollapse: "收合摘要",
  overviewRequest: "產生 AI 摘要",
  whereToLook: "可能含有答案的檔案",
  overviewRetry: "再試一次",
  overviewRetryNow: "現在可以重新產生 AI 摘要了。",
  overviewRetrying: "正在重新產生 AI 摘要。",
  weakerLabel: "可能相關",
  possibleMatches: "可能相關",
  cite: "下載引用",
  citationFailed: "無法下載引用資料，請再試一次。",
  downloadShare: "下載與分享",
  downloadList: (format: string) => `下載清單（${format}）`,
  downloadCitations: "下載引用資料（RIS）",
  exportUnavailable: "目前無法下載這份清單。",
  exportTooLarge: "清單太大，無法下載。請加上條件，縮小範圍。",
  exportFailed: "無法下載這份清單，請稍後再試。",
  keepSearch: `再保留 ${String(limits.searchMinutes)} 分鐘`,
  extensionGranted: `你的搜尋已延長 ${String(limits.searchMinutes)} 分鐘。`,
  extensionFull: (canDownload: boolean) =>
    `網站目前滿載，暫時無法延長。請稍後再試${canDownload ? "，或先下載清單" : ""}。`,
  extensionFailed: "無法確認是否已延長，請再試一次。",
  extensionLimit: "這次搜尋無法再延長。",
  downloadBeforeExpiry: "你仍可下載清單。",
  resultsExpiring:
    `這次搜尋將在 ${String(limits.searchWarningSeconds / 60)} 分鐘內到期，` +
    "結果和條件也會一併消失。",
  copyLink: "複製搜尋連結",
  copyQuestion: "複製問題",
  copyQuestionByHand: "無法自動複製，請自行選取問題並複製。",
  openSourceCatalog: "前往原始的資料集目錄",
  copySummary: "複製摘要與來源",
  copySummaryByHand: "無法自動複製，請自行選取摘要並複製。",
  linkOmissions: (names: string) => `這個問題沒有寫出下列條件：${names}。`,
  linkTooLong: "這次搜尋的內容太長，無法放進連結。",
  linkEmpty: "這次搜尋的內容無法放進連結。",
  searchWording: {
    separator: "，",
    fileBreak: "；",
    only: (name: string) => `只限${name}`,
    near: (name: string) => `${name}附近`,
    since: (date: string) => `${date}起`,
    through: (date: string) => `截至 ${date}`,
    date: civilDate,
    range: (start: string, end: string) => `${start}至${end}`,
    all: (names: string) => `同時有 ${names}`,
    exclude: (names: string) => `不含 ${names}`,
    extensions: (names: string) => `副檔名 ${names}`,
    excludeExtensions: (names: string) => `不含副檔名 ${names}`,
  },
  linkCopied: (question: string, leftOut: string[]) =>
    `已複製「${question}」的搜尋連結` +
    (leftOut.length ? `，但不含下列條件：${leftOut.join("、")}。` : "。"),
  summaryCopied: "已複製摘要與來源。",
  copyLinkByHand: "無法自動複製，請自行複製這個連結：",
  omittedNames: {
    archive_format: "壓縮檔",
    spreadsheet_format: "試算表",
    editable_format: "可編輯文件",
    place: "地區",
    壓縮檔: "壓縮檔",
    中文: "中文",
    英文: "英文",
    語言: "語言",
  },
  omittedOperands: {
    place: (key: string) => areaLabel(key, texts()) ?? key,
    exclude_format: (value: string) => `排除格式 ${value}`,
    exclude_extension: (value: string) => `排除副檔名 ${value}`,
    excluded_period: (value: string) => `排除${noticePeriod(value)}`,
    period: noticePeriod,
    period_before: (value: string) => `${value} 以前`,
    period_after: (value: string) => `${value} 起`,
    excluded_period_before: (value: string) => `排除 ${value} 以前`,
    excluded_period_after: (value: string) => `排除 ${value} 起`,
    ...unsetChoices(
      choices.zh.catalogNames,
      (phrase, name) =>
        `「${phrase}」（要依${name}篩選，請用結果上方的「${name}」按鈕）`,
    ),
  },
  locationExcluded: (label: string) => `排除${label}`,
  placesKept: (names: string) =>
    `目前無法排除地區，結果可能包含${spaced(names)}。`,
  overview: "AI 摘要",
  overviewSource: (rank: number, title: string) =>
    `來源：第 ${rank} 筆「${title}」`,
  showMore: "看更多",
  resultsNotPrinted: (count: number) => `另有 ${String(count)} 筆結果未列印。`,
  keywordSearchNotice: "這次只比對了你輸入的詞，結果可能不完整。",
  partFailed: "這次搜尋有一部分沒有完成。",
  missingDataset: "來信回報缺少的資料集",
  missingDatasetSubject: "搜尋找不到的資料集",
  catalogVersion: (version: string) => `資料集目錄版本：${version}`,
  searchReference: (code: string) =>
    `請補充你想找的資料。在紀錄保存期間，這個參考編號可以協助我們找到這次搜尋：${code}`,
  loadMoreResults: "看更多結果",
  periods: "時間軸",
  periodsMissing: (count: number) => `${String(count)} 筆沒有明確的日期`,
  insufficientVisibleEvidence: "顯示的資料集都缺少足夠的資訊。",
  overviewReady: "AI 摘要已就緒。",
  resultCountGeneral: (() => "筆結果") as ResultSuffix,
  resultCountRelevant: (() => "筆相關資料集") as ResultSuffix,
  resultCountConfirmed: (() => "筆符合條件") as ResultSuffix,
  noCloseMatch: (count: number) =>
    `沒有完全符合的資料集，以下 ${String(count)} 筆較為接近`,
  fartherMatch: (count: number) =>
    `這 ${String(count)} 筆符合篩選條件，但和主題的關係較遠。`,
  closestCount: (count: number) => `${String(count)} 筆較為接近`,
  uncertainEmpty: (count?: number) =>
    `沒有確認符合條件的資料集，但${count ? `有 ${String(count)} 筆` : "有些資料集"}可能符合。`,
  noFilteredResults: "沒有資料集符合這些條件。",
  noHelpfulRemoval: "沒有資料集符合這些條件，請換個搜尋詞再試。",
  fileBrowseVerificationUnavailable: "暫時無法完成目錄查核，請稍後再試。",
  noResults: "沒有找到資料集，請換個搜尋詞再試。",
  incompleteSearch:
    "這次搜尋有一部分沒有完成，可能還有符合的資料。請再試一次。",
  noKeywordResults:
    "這次只能比對你輸入的字詞，沒有找到資料集。請稍後再試一次。",
  identityChanged: "先前的搜尋已失效。",
  resetUnconfirmed: "無法確認網站是否已刪除上一次的搜尋。",
  traceResetUnconfirmed: "目前無法確認是否已停止記錄或刪除紀錄。請重試撤回。",
  traceWithdrawalUnconfirmed: "目前無法確認是否已撤回。請重試撤回後再搜尋。",
  turnLimit: `這次搜尋已達 ${String(limits.searchQuestions)} 次提問的上限。`,
  stoppedSent: "已停止等待。你的問題可能已送達伺服器。",
  checkReply: "查看是否已有回覆",
  stoppedUnsent: "已停止等待。",
  previousSearchExpired: "先前的搜尋已到期，可以重新送出保留的問題。",
  previousSearchExpiredEmpty: "先前的搜尋已到期，可以直接輸入新的問題。",
  sessionExpired: "這次搜尋已到期。",
  turnUnavailable: "搜尋已經開始，但沒有完成。",
  turnNotAdmitted: "網站沒有收到你的問題，請再送出一次。",
  replyUnknown: "無法確認網站是否已回覆上一個問題。",
  turnResultMissing: "這個問題已經有回覆，但網站沒有保留。",
  overviewBusy: "AI 摘要服務忙碌。",
  overviewWaiting: "服務忙碌，等待中。",
  overviewUnavailable: "這次沒有產生摘要。",
  overviewLost: "重新整理頁面後，無法復原 AI 摘要。",
  overviewFailed: "無法產生 AI 摘要。",
  retryTrackingExhausted: "自動重試已結束，你可以再試一次。",
  verificationRetryLater: "無法完成瀏覽器驗證，請稍後再試。",
  entryContractChanged: "網站正在更新，或設定有誤，請過幾分鐘再試。",
  searchOutOfSync: "這次搜尋已到期，或已在其他分頁變更。",
  newSearchQuota: `新搜尋的次數已達上限。你仍可探索 ${site} 的公開資料。`,
  searchCapacity: "目前開啟的搜尋太多，請稍後再試。",
  requestRefused: "網站無法接受這次搜尋，請重新整理頁面後再試一次。",
  requestTooLarge: "你的問題太長，請縮短後再試一次。",
  requestReference: (code: string) => `（參考編號 ${code}）`,
  searchesRunning: "先前的搜尋還在進行。等其中一個完成後再試一次。",
  rateLimit: "短時間內的搜尋太多。",
  searchBusy: "搜尋服務忙碌，這次的要求沒有處理。",
  busyCatalog: "也可以下載資料集目錄，在自己的電腦上搜尋",
  searchAnywayExpired: "這個按鈕已失效，請重新輸入問題。",
  conditionExpired: "條件已變更或失效。",
  invalidCondition: "無法套用這項條件。請檢查剛才修改的內容，再試一次。",
  invalidTimezone: "網站無法辨識瀏覽器的時區。請檢查裝置的時區設定，再試一次。",
  invalidQuery: "無法讀取這個問題，請修改後再試。",
  invisibleCharacters:
    "你的問題含有看不見的字元，可能是貼上文字時帶進來的。請直接輸入問題，再試一次。",
  followUpUnavailable: "無法更新這次搜尋，畫面上仍是先前的結果。",
  searchUnavailable: "暫時無法完成搜尋，請稍後再試。",
  unreadableReply: "無法讀取回覆。",
  searchDisconnected: "連線中斷，無法確認這次搜尋是否完成。",
  maintenance: "搜尋服務暫時無法使用，請稍後再試。",
  maintenanceUntil: (time: string) => `搜尋服務維護中，預計 ${time} 恢復。`,
  guestQuota: (hourly: boolean) =>
    `${hourly ? "本小時" : "目前時段"}的搜尋次數已用完。`,
  networkQuota: "你所在的網路（例如學校或公司）共用的搜尋次數已用完。",
  siteQuota: "所有訪客共用的搜尋次數已用完。",
  retryHint: (seconds: number) => `約 ${duration(seconds)}後可以再試。`,
  traceRetention: (period: string) =>
    `紀錄最多保存 ${period}，期間內可以要求刪除。`,
  traceId: (id: string) => `紀錄編號 ${id}`,
  traceConsent: "我已了解，並同意提供這次搜尋的紀錄",
  traceReady: "目前還沒有保存提問。",
  traceQueued: "這次提問的紀錄正在等待保存。",
  traceCaptured: "先前提問的紀錄已保存。",
  traceDisabled: "這次搜尋沒有提供紀錄。",
  traceRevoked: "已停止提供紀錄。",
  traceSaveFailed: "部分紀錄未能保存，搜尋結果不受影響。",
  traceVisitorLimit: `同一個網路每 ${String(limits.sharingHours)} 小時只能提供一次紀錄，目前已達上限。這次搜尋不受影響。`,
  traceNotStarted: "目前無法提供搜尋紀錄，這次搜尋不受影響。",
  traceDeletionComplete: "已停止提供紀錄。已保存的紀錄已刪除。",
  traceDeletionPending: "已停止提供紀錄。紀錄還在等候刪除，可稍後查看進度。",
  traceDeletionPendingContact:
    "已停止提供紀錄。紀錄還在等候刪除，請聯絡維護者確認。",
  traceDeletionRetry: "已停止提供紀錄。目前無法完成刪除，請再試一次。",
  traceDeletionContact:
    "已停止提供紀錄。目前無法確認是否已刪除，請聯絡維護者。",
  traceNeedsAttention: "查看紀錄問題",
  traceSharingOn: "已同意提供紀錄",
  traceSharingSelected: "已勾選提供紀錄",
  traceStatus: "查看紀錄狀態",
  helpImprove: "協助改進搜尋",
  traceSummary: (operator?: string) =>
    withNames`勾選後，${operator ?? "本站維護者"} 會另外保存這次搜尋的提問和網站的處理過程，用來改進搜尋。`,
  traceWarning: "提問會以原文保存，請勿輸入密碼或其他機密資料。",
  traceFullDetails: "詳見資料與隱私",
  traceUnavailable: "目前無法提供搜尋紀錄。",
  traceDeletionContactMissing:
    "網站尚未設定聯絡信箱，因此目前無法提供搜尋紀錄。",
  traceDidNotStart: "這次無法提供紀錄。",
  traceDeleting: "正在處理刪除要求…",
  traceRetryWithdrawal: "重試撤回",
  traceWithdraw: "撤回並刪除紀錄",
  traceCheckDeletion: "查看刪除進度",
  headerRegion: "主選單",
  footerRegion: "關於本站",
  homeLink: `${siteTitle} 首頁`,
  backToSearch: "返回搜尋",
  pageTopics: "本頁主題",
  helpPage: (facts: Omit<HelpFacts, "site">) =>
    helpPage(help, { site, ...facts }),
  siteAnswers: (facts: Facts) => siteAnswers(site, facts),
  seePage,
  privacyTitle: "資料與隱私",
  sourceCode: "原始碼",
  queryLength: (max: number) => `每次請輸入 ${max} 個字以內。`,
  turnComplete: (text: string) => `搜尋已完成。${text}`,
  turnFound: (label: string) => `搜尋完成，${label}。`,
  turnConditionsUnapplied: (text: string) => `${text} 新條件尚未套用。`,
  searchAnyway: (query: string) => `仍要搜尋「${query}」`,
  earlierSearchQuestion: (topic: string) =>
    `這個問題看起來是指先前的搜尋「${topic}」。請先回到那次搜尋，再問一次。如果你指的是目前的清單，請在問題中加上「這一頁的」。`,
  viewPrevious: "查看上一次的結果",
  viewNext: "查看下一次的結果",
  undoChange,
  undoChangeLabel: (change: string) => `${undoChange}（${change}）`,
  openCount: "看這些資料集",
  restoreSearch,
  restoreSearchLabel: (version: number, description: string) =>
    `${restoreSearch}${searchNumber(version)}：${description}`,
  numberedSearch: (version: number, description: string) =>
    `${description}${searchNumber(version)}`,
  restoredSearch: (description: string) => `回到先前的搜尋：${description}`,
  earlierSearch: "先前的搜尋",
  resumedSearch: "頁面已重新整理。你可以接著提問，或回到先前的搜尋。",
  reloadUnavailable: "目前無法載入你的搜尋。",
  retryReload: "再試一次",
  startNewSearch: "開始新搜尋",
  searchChanged: "這次搜尋的內容已經變更。請按「再試一次」載入最新的內容。",
  searchUpdated: "已載入這次搜尋的最新內容。",
  replyRecovered: "這是重新整理前的回覆，頁面無法再顯示你的提問。",
  earlierSearchUnavailable: "這次搜尋已不再保留，請重新輸入。",
  unchangedWithHistory: `你的搜尋沒有變。想回到先前的搜尋，請按那則問題下方的「${restoreSearch}」。`,
  previousResults: (label?: string) =>
    label ? `先前的結果（${label}）` : "先前的結果",
  fillExample: (label: string) => `${label}：填入搜尋範例`,
  literal: {
    label: "搜尋資料集的標題和說明",
    resumedSearch: "你可以回到先前的搜尋。",
    siteDescription: `搜尋 ${site} 的資料集。`,
    examples: ["水質"],
  },
  searchExamples: [
    "颱風路徑",
    "2024 年臺北市的河川水質，只要 CSV",
    "有幾筆水質資料集？",
  ],
  newSearch: "＋ 新搜尋",
  explorePrefix: "探索 ",
  help: "使用說明",
  homeSubtitle: `用一句話，在 ${site} 找公開的研究資料`,
  resultsUpdated: "已更新結果清單",
  moreResultsLoaded: "已載入更多結果",
  yourSearch: "你的搜尋",
  stoppedWaiting: "已停止等待",
  editQuestion: "修改你的問題",
  edit: "修改",
  editThisQuestion: "修改這個問題",
  emergency: "如果你現在有危險，請撥打當地的緊急電話。",
  support: "聽起來你現在很難受。你不必一個人撐著。",
  distressMessage:
    "聽起來你現在很難受。你不必一個人撐著，這些電話有人願意聽你說。",
  // Checked on the official pages on 2026-12-23. Only 1925 is always free.
  // The search API repeats 1925 in public_replies.py.
  helpLines: [
    { number: "1925", label: "安心專線，24 小時，免付費" },
    { number: "1995", label: "生命線，大部分地區 24 小時" },
    {
      number: "1980",
      label: "張老師，白天和大部分晚上",
      hours: "服務時間",
    },
    { number: "119", label: "如果你現在有危險，請撥這支電話" },
  ],
  lookingForDatasets: "我是要找資料集",
  helpElsewhere: "這些是臺灣的電話。如果你在其他地方，請撥打當地的緊急電話。",
  helpNote:
    "如果你或身邊的人需要聊聊，在臺灣可以打 1925 安心專線（24 小時，免付費）、1995 生命線或 1980 張老師。如果有立即危險，請撥 119。",
  restartKeepQuestion: "開始新搜尋並保留問題",
  retrySearch: "重試這次搜尋",
  turnNewReply: "已有新的回覆。",
  askAgent: "或是詢問：",
  agentPlaceholder: (name: string) => `詢問「${name}」…`,
  answeredBy: (name: string) =>
    `這則回覆來自「${name}」，不是資料集的搜尋結果。`,
  searchInstead: "改為搜尋資料集",
  turnQuotes: (count: number) =>
    `新的回覆引用了檔案裡的 ${String(count)} 段文字。`,
  headingDetail: (detail: string) => `：${detail}`,
  turnResults: "搜尋結果",
  turnClarification: "補充搜尋條件",
  turnReply: "回覆",
  followUpPlaceholder: "繼續追問…",
  firstColumnsQuestion: "例如：第一筆資料集有哪些欄位？",
  editPreviousQuestion: (text: string) => `修改上一個問題：${text}`,
  editDraft: (text: string) => `修改草稿：${text}`,
  searchPlaceholder: "想找什麼資料？",
  composerRegion: "資料集搜尋",
  composerInput: "搜尋或追問",
  skipSearch: "跳到搜尋框",
  composerSubmit: "送出搜尋",
  exploreNewTab: `探索 ${site}（另開新視窗）`,
  conversationRegion: "這次搜尋的對話",
  searchExamplesRegion: "搜尋範例",
  languageTarget: "English",
  languageSwitch: "切換為英文",
  languageLoadFailed: "無法載入英文介面，請再試一次。",
  siteDescription: `${siteTitle}：用一句話尋找公開的研究資料集，也可以接著提問。`,
  cancel: "取消",
  close: "關閉",
  accessChecking: "正在確認使用狀態…",
  accessWillSend: "確認完成後，會自動送出你的問題。",
  verificationWillSend: "重新驗證後，會自動送出你的問題。",
  accessNotSent: "輸入框裡的問題還沒送出。",
  accessUnavailable: "目前無法連線到搜尋服務，請稍後再試。",
  accessRecheck: "再試一次",
  verifying: "正在驗證瀏覽器…",
  verificationDraftUnavailable: "無法暫存你的問題，驗證後請重新輸入。",
  verificationContinue: "繼續驗證",
  verificationConditionsUnchanged: "條件維持原樣，剛才的變更沒有套用。",
  verificationInterrupted: "請重新完成瀏覽器驗證，才能開始新搜尋。",
  verificationFailed:
    "無法完成瀏覽器驗證。請確認瀏覽器允許 Cookie 與 JavaScript，再重新驗證。",
  verificationRetry: "重新驗證",
  siteNotice: "網站公告",
  noticeScheduled: "預定維護",
  noticeDegraded: "部分功能暫停",
  noticeMore: "看更多",
  noticeLess: "收合",
  noticeDismiss: "關閉公告",
  reconnectHint: "正在確認這次搜尋，請稍候。",
  busyHint: (seconds: number, retry: number, attempts: number) =>
    `約 ${seconds} 秒後自動重試（第 ${retry}／${attempts} 次），不需要重新送出。`,
  progressReconnect: "連線中斷，正在重新連線…",
  progressBusy: "搜尋服務忙碌",
  progressSearching: "正在處理你的搜尋",
  progressElapsed: (seconds: number) => `已等候 ${seconds} 秒`,
  progressStop: "停止等待",
  progressKeepQuestion: "你可以停止等待，問題會保留下來。",
  retryLater: (seconds: number) =>
    seconds < 120
      ? `${seconds} 秒後可以重試。`
      : `約 ${duration(seconds)}後可以重試。`,
  filterWait: (seconds: number) =>
    `目前無法變更條件，約 ${duration(seconds)}後可以再試。`,
  retryNow: "現在可以重試。",
  feedbackRetry: "回饋未送出，請再試一次。",
  feedbackHelpful: "有幫助",
  feedbackNotHelpful: "沒有幫助",
  feedbackQuestion: "這樣有幫助嗎？",
  feedbackThanks: "感謝你的回饋",
  feedbackReported: "已回報",
  feedbackIrrelevant: "回報不相關",
});

export type Messages = ReturnType<typeof zhTW>;
export default zhTW;
