import choices from "./generated/choices";
import limits from "./generated/limits";
import type { NoticeCatalog } from "./search/notices";
import { noticeLabels, unsetChoices } from "./search/notices";
type ResultSuffix = (count: number) => string;

const retrySearch = "重試這次搜尋";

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

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return civilRange(start, end);
}

// A notice never names the site.
const texts = () => zhTW("");

const notices: NoticeCatalog = {
  off_topic: () => "請描述你想找的公開資料集。",
  distress: () => texts().distressMessage,
  unsafe: () => "無法處理這個要求。請描述你想找的公開資料集。",
  missing_topic: () => "想找哪一類資料集？例如河川水質或氣候觀測。",
  conditions_omitted: ({ labels, explanation }) =>
    `未套用的條件：${noticeLabels(labels, texts()).join("、")}。` +
    (explanation === "unsupported" ? "目前無法依此篩選，未套用。" : ""),
  place_exclusion_unapplied: ({ labels }) =>
    `未套用的條件：${noticeLabels(labels, texts()).join("、")}。${texts().exclusionUnsupported}`,
  searched_as_text: ({ labels }) =>
    noticeLabels(labels, texts())
      .map((name) => `「${name}」`)
      .join("、") +
    "只當成搜尋文字，沒有當成篩選條件。要用來篩選，請用條件列。",
  range_corrected: ({ start, end }) =>
    start && end ? "已改為 " + civilRange(start, end) + "。" : undefined,
  calendar_converted: ({ value, date, inferred }) =>
    `${value}已換算為西元 ${date}${inferred ? "。" : "；月份與日期按國曆處理。"}`,
  ambiguous_place: ({ value, options }) =>
    `${value || "地區"}可指${options.join("、")}，可在地區選單指定。`,
  degraded: () =>
    "目前搜尋人數較多，本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。如需套用條件，請使用條件列。",
  plan_unavailable: () =>
    "本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。如需套用條件，請使用條件列。",
  file_contents_unavailable: () =>
    "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。",
  preference_unapplied: () => "偏好未作為篩選條件，可在資料集頁面確認。",
  no_preferred_area_match: () => "沒有結果可確認涵蓋優先指定的地區。",
  recency_order: () =>
    "同一關聯程度內，依資料涵蓋的最新日期排序。缺少涵蓋日期時用最後更新日期，沒有日期的資料集排在後面。",
  search_unchanged: () =>
    "這次輸入沒有改變搜尋，主題和條件都和剛才一樣。想找別的主題，請按「新搜尋」再輸入。",
  value_not_answered: () =>
    "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。",
  lunar_time_unapplied: () =>
    "未套用農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。",
  direct_value_unavailable: () => "我無法直接回答或比較數值。",
  version_excluded: () => "已排除可從目錄辨識的指定版本。",
  version_unconfirmed: () =>
    "無法從目錄確認哪個檔案是你要的版本，可開啟資料集查看檔案。",
  version_unlinked: ({ value, date }) =>
    `檔案版本 ${date} · ${value}。此目錄未提供檔案連結。`,
};

const zhTW = (site: string) => ({
  siteName: site,
  notices,
  catalogSources: "目錄來源",
  csvExcerptLabel: "CSV 欄位節錄",
  columnNames: "欄位名稱：",
  noLicence: "沒有標示授權",
  ownLicence: (text: string) => `授權：${text}`,
  fileCount: (count: number) => `${String(count)}\u00a0個檔案`,
  resultFiles: "資料檔案",
  datasetInfo: "資料集資訊",
  aboutResults: "關於這次結果",
  generalOrdering: "本輪使用一般搜尋順序。",
  newFiltersPending: "新條件尚未套用。",
  noNewFilters: "本輪未套用新條件。",
  csvExcerpt: "CSV 欄位（節錄）",
  fileExcerpt: "檔案摘錄",
  overviewLoading: "正在整理相關資料的重點…",
  overviewNote: "AI 依資料集描述整理，詳情請看原始資料。",
  overviewExpand: "展開完整摘要",
  overviewCollapse: "收合摘要",
  overviewRetry: "再試一次",
  weakerLabel: "可能相關",
  possibleMatches: "可能相關",
  missingFileLinks: "此目錄未提供檔案連結",
  unnamedFile: "未命名檔案",
  download: "下載",
  copyLink: "複製連結",
  linkCopied: "已複製，連結裡有這個問題。",
  copyLinkByHand: "瀏覽器不讓網站複製，請自己複製這個連結：",
  conditionsUnknown: "本輪條件套用狀態未確認",
  lunarDate: "農曆日期",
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
  exclusionUnsupported: "目前不支援排除地點，結果可能包含這些地點。",
  filtersOmitted: (label: string) => `未套用：${label}`,
  dismissOmission: (label: string) => `清除未套用提示：${label}`,
  keptConditions: (label: string) => `目前保留：${label}`,
  conditionsAdded: (label: string) => `新增：${label}。`,
  conditionsRemoved: (label: string) => `移除：${label}。`,
  conditionsKept: (label: string) => `保留：${label}。`,
  conditionsUnchanged: (label: string) => `條件沒有變：${label}`,
  andMore: (label: string, count: number) =>
    `${label}，另有 ${String(count)} 項`,
  searchedAsText: (text: string) => `${text}（只作文字搜尋）`,
  lunarQuery: (text: string) => `農曆日期只作文字搜尋：${text}`,
  noConditionEvidence: (count: number) =>
    `比對的 ${count} 筆資料都缺少足夠資訊。`,
  needConfirmation: (label: string) => `待確認：${label}。`,
  conditionReason: (label: string) => `原因：${label}。`,
  fileVersion: (date: string) => `檔案版本 ${date}`,
  overview: "AI 摘要",
  overviewSource: (rank: number, title: string) =>
    `來源：第 ${rank} 筆「${title}」`,
  descriptionAction: (open: boolean, title: string) =>
    `${open ? "收合描述" : "展開描述"}：${title}`,
  filenameYears: (value: string) => `檔名年份：${value}`,
  inferredLanguage: (label: string) => `推測：${label}`,
  showPossibleMatches: (count: number) => `查看其他 ${count} 筆可能相關的結果`,
  conditionsNotConfirmed: "條件無法確認",
  noLocationInformation: "沒有地點資訊",
  weakerReason: "這些資料集與你的搜尋主題較不相符。",
  exportUnavailable: "本輪清單暫時無法下載。",
  exportTooLarge: "清單超過下載大小上限，未產生檔案。",
  exportFailed: "無法下載此輪清單，請稍後重試。",
  downloadFormat: (format: string) => `下載清單 ${format}`,
  duplicates: (count: number) => `另有 ${count} 筆相同資料`,
  keywordSearchNotice: "本輪使用關鍵字搜尋，結果可能較不完整。",
  resultDuration: (seconds: number) => `${seconds.toFixed(1)} 秒`,
  mapResultCounts: (box: boolean, visible: number, unknown: number) =>
    `本輪結果 · ${box ? "框選範圍內" : "縣市範圍內"} ${visible} 筆 · 位置未知 ${unknown} 筆`,
  loadMoreResults: "載入更多結果",
  endOfList: "清單到這裡結束。",
  noConfirmedConditions: "沒有結果能確認符合條件",
  unconfirmedConditions: "列出的資料仍待確認是否符合條件",
  insufficientVisibleEvidence: "顯示的資料都缺少足夠資訊。",
  openFileSource: "查看檔案來源",
  overviewReady: "AI 摘要已就緒。",
  viewDataset: "查看資料集",
  untitledDataset: "未命名資料集",
  collapseDescription: "收合描述",
  expandDescription: "展開描述",
  coverageTime: (label: string) => `資料涵蓋時間：${label}`,
  coverageArea: (label: string) => `資料涵蓋地區：${label}`,
  cardFormat: (label: string) => `格式：${label}`,
  areaMore: (label: string, count: number) => `${label}等 ${count} 處`,
  mappedArea: "有地理範圍",
  unknownArea: "地點待確認",
  calendarDate: (value: string) => {
    const [year, month, day] = value.split("-");
    return `${year} 年${month ? ` ${Number(month)} 月` : ""}${day ? ` ${Number(day)} 日` : ""}`;
  },
  anyTime: "不限時間",
  coverageMissingStart: (end: string) => `（未註明起始）至 ${end}`,
  coverageMissingEnd: (start: string) => `${start}起（未註明結束）`,
  endsBy: (date: string) => `截至 ${date}`,
  startsFrom: (date: string) => `${date}起`,
  yearRange: (a: string, b: string) => `${a}～${b} 年`,
  dateRange: (a: string, b: string) => `${a}～${b}`,
  coverageFromTitle: (label: string) => `${label}（取自標題）`,
  inferredSuffix: (names: string[]) =>
    names.length ? `（含推測：${names.join("、")}）` : "（含推測）",
  andJoin: " 且 ",
  andLongJoin: " 和 ",
  orJoin: " 或 ",
  formatAll: (values: string[]) => `同時列有 ${values.join(" 和 ")}`,
  formatAny: (values: string[]) => `至少列有 ${values.join(" 或 ")}`,
  formatNone: (value: string) => `不含 ${value}`,
  extensionAll: (value: string) => `同時有副檔名 ${value}`,
  extensionAny: (value: string) => `副檔名有 ${value}`,
  extensionNone: (value: string) => `不含副檔名 ${value}`,
  extensionLabel: (value: string) => `副檔名 ${value}`,
  radiusLabel: (lon: number, lat: number, km: number) =>
    `座標 ${lon}, ${lat} 周圍 ${km} 公里`,
  searchLimit: (radius: string) => `${radius}（搜尋上限）`,
  preferredPlace: (place: string) => `${place}（優先排序）`,
  timeOverlap: (label: string, open: boolean) =>
    `資料涵蓋與 ${label}${open ? "的期間" : ""}重疊`,
  excludeCatalog: (name: string) => `排除${name}`,
  conditionNames: {
    time: "時間",
    place: "地點",
    formats: "格式",
    extensions: "副檔名",
  },
  timeGaps: {
    absent: "資料沒有標示涵蓋時間",
    invalid: "涵蓋時間無法判讀",
    partial: "只標示涵蓋時間的一端",
    complete: "涵蓋時間不夠精確",
  },
  checkConditions: (names: string[]) => `${names.join("與")}待確認`,
  someConditionsUnknown: "部分條件待確認",
  timeTitleImprecise: "標題的年份不夠精確",
  placeMissing: "資料缺少可確認的地理範圍",
  someFormatsMissing: "有檔案無法判定格式",
  someExtensionsMissing: "有檔案無法判定副檔名",
  conditionMissing: (name: string) => `資料沒有標示${name}`,
  incompleteMetadata: "資料資訊不完整",
  goalCoverage: (label: string, open: boolean) =>
    `涵蓋${/^[0-9]/.test(label) ? " " : ""}${label}${open ? "的期間" : ""}`,
  unknownWork: (wanted: string) => `，不能確定是否${wanted}`,
  sentenceEnd: (text: string) => `${text}。`,
  anyCoverage: "不限資料涵蓋時間",
  startYear: "起始年份",
  endYear: "結束年份",
  anyStartYear: "不限起年",
  anyEndYear: "不限迄年",
  includeFilter: "包含",
  excludeFilter: "排除",
  matchFormats: "符合方式",
  anyFormat: "任一格式",
  allFormats: "所有格式",
  searchPublisher: "搜尋發布者",
  selectionLimit: "已達選取上限。",
  moreFilters: "更多篩選",
  timeFilter: "時間",
  formatFilter: "格式",
  applyFilters: "套用",
  relaxHint: "放寬條件再試：",
  editQuery: "調整搜尋文字",
  ...choices.zh,
  adjustFilters: "調整搜尋條件",
  appliedFilters: "本輪搜尋條件",
  topicLabel: "主題：",
  andFilter: "且",
  detailSeparator: "；",
  listSeparator: "、",
  editTime: "修改時間條件",
  addTime: "新增時間條件",
  relaxFilters: "放寬條件",
  filterMode: (name: string) => `${name}條件`,
  selectedOptions: (name: string) => `已選取的${name}`,
  conditionOptions: (name: string, exclude: boolean) =>
    `要${exclude ? "排除" : "包含"}的${name}`,
  facetCount: (count: number) => `${count} 筆`,
  modifyCondition: (label: string) => `修改條件：${label}`,
  removeCondition: (label: string) => `移除條件：${label}`,
  appliedCount: (count: number) => `已套用 ${count} 項`,
  addCondition: (name: string) => `新增${name}條件`,
  removeRelaxedCondition: (label: string) => `移除 ${label} 條件`,
  noFacetOptions: "目前沒有符合的選項。",
  allFormatsSelected: "可用格式已選完。",
  filterBudget: "目錄條件合計超過 3,500 位元組，請減少選取的標籤。",
  anyYear: "不限年份",
  resultCountGeneral: (() => "筆搜尋結果") as ResultSuffix,
  resultCountRelevant: (() => "筆高度相關") as ResultSuffix,
  resultCountConfirmed: (() => "筆確認符合") as ResultSuffix,
  noFilteredResults: "這組條件沒有找到資料。可以放寬條件再試。",
  fileBrowseVerificationUnavailable: "暫時無法完成目錄查核，請稍後再試。",
  noResults: "沒有找到資料。可以換個關鍵字再試。",
  identityChanged: "使用身分已變更，請開始新的搜尋。",
  resetUnconfirmed: "無法確認新搜尋是否完成，請重試。原有對話暫時保留。",
  traceResetUnconfirmed: "目前無法確認是否已停止記錄或刪除紀錄。請重試撤回。",
  traceWithdrawalUnconfirmed: "目前無法確認是否已撤回。請重試撤回後再搜尋。",
  turnLimit: `已完成本次搜尋的 ${String(limits.searchQuestions)} 輪上限，請開始新搜尋。`,
  stoppedSent: "已停止等待。這輪可能已送達，請開始新搜尋後再送出。",
  stoppedUnsent: "已停止等待。",
  previousSearchExpired: "先前的搜尋已到期，可以重新送出保留的問題。",
  sessionExpired: "本次搜尋已到期，請開始新搜尋。",
  turnUnavailable: "這次搜尋沒有完成，可以重試。",
  turnResultMissing:
    "本輪已完成，但原結果已無法取回。你可以繼續追問，或再送出一次問題，取得目前的搜尋結果。",
  overviewBusy: "AI 摘要目前忙碌。",
  overviewUnavailable: "這次沒有 AI 摘要。",
  retryTrackingExhausted: "本輪的自動重試紀錄已滿。你可以手動重試這次搜尋。",
  verificationRetryLater: "無法完成瀏覽器驗證，請稍後再試。",
  searchOutOfSync: "搜尋已到期或狀態不同步，請開始新搜尋。",
  searchQuota: `目前 AI 搜尋額度已用完，請稍後再試。你仍可探索 ${site} 的公開資料。`,
  searchCapacity: "目前搜尋連線已滿，請稍後再試。",
  searchesRunning: "先前的搜尋還在進行。等其中一個完成後再試一次。",
  rateLimit: "送出搜尋的頻率較高，請稍候再試。",
  searchBusy: "服務正在處理其他搜尋。這次沒有修改條件，請稍後再送出。",
  searchAnywayExpired: "這次的「仍要搜尋」已失效，請重新輸入搜尋。",
  conditionExpired: "條件已變更或失效，請開始新搜尋。",
  invalidCondition: "無法套用這組條件。請重新選擇年份或格式。",
  invalidQuery: "輸入格式無法處理，請調整問題後再試。",
  sessionStoreUnavailable:
    "搜尋對話暫時無法確認。請在服務恢復後開始新搜尋。原有對話暫時保留。",
  searchUnavailable: "暫時無法完成搜尋。條件未修改，請稍後再試。",
  searchDisconnected:
    "連線中斷，無法確認本輪狀態。請開始新搜尋，避免沿用錯誤條件。",
  maintenance: "搜尋服務維護中，請稍後再試。",
  maintenanceUntil: (time: string) => `搜尋服務維護中，預計 ${time} 恢復。`,
  guestQuota: (hourly: boolean) =>
    `${hourly ? "本小時" : "目前時段"}的搜尋次數已用完，`,
  networkQuota:
    "你所在網路共用的搜尋次數已用完，同一網路（例如同一學校或公司）的訪客共用這個額度。",
  siteQuota: "目前全站的搜尋次數已用完，所有訪客共用這個上限。",
  retryLaterSuffix: "請稍後再試。",
  retryHint: (value?: number) =>
    value === undefined
      ? ""
      : `請約 ${value < 60 ? `${Math.ceil(value)} 秒` : value < 3600 ? `${Math.ceil(value / 60)} 分鐘` : `${Math.ceil(value / 3600)} 小時`}後再試。`,
  summarySources: {
    remarks: "摘自資料集備註：",
    process_step: "摘自處理步驟：",
    resource_description: "摘自資源說明：",
    archived_extract: "摘自檔案內容：",
  },
  traceRetention: (period: string) => `紀錄最多保留 ${period}。`,
  traceId: (id: string) => `紀錄編號 ${id}`,
  traceConsent: "我已了解，並同意提供這次搜尋的紀錄",
  traceReady: "你已同意提供這次搜尋的紀錄。",
  traceQueued: "這次提問的紀錄正在等待保存。",
  traceCaptured: "先前提問的紀錄已保存。",
  traceDisabled: "這次搜尋沒有提供紀錄。",
  traceRevoked: "後續提問不再記錄。",
  traceSaveFailed: "有些紀錄沒能保存。搜尋結果不受影響。",
  traceVisitorLimit: `此網段已達 ${String(limits.sharingHours)} 小時的測試紀錄上限。搜尋會繼續，測試紀錄未開啟。`,
  traceNotStarted: "目前無法提供測試紀錄。搜尋會繼續，測試紀錄未開啟。",
  traceDeletionComplete: "後續提問不再記錄。已保存的紀錄已刪除。",
  traceDeletionPending: "後續提問不再記錄。紀錄還在等候刪除，可稍後查看進度。",
  traceDeletionPendingContact:
    "後續提問不再記錄。紀錄還在等候刪除，請聯絡維護者確認。",
  traceDeletionRetry: "後續提問不再記錄。目前無法完成刪除，請再試一次。",
  traceDeletionContact:
    "後續提問不再記錄。目前無法確認是否已刪除，請聯絡維護者。",
  traceNeedsAttention: "紀錄需要處理",
  traceSharingOn: "已同意提供紀錄",
  traceSharingSelected: "已勾選提供紀錄",
  traceStatus: "查看紀錄狀態",
  helpImprove: "協助改進搜尋",
  traceSummary:
    "勾選後，維護者會保存這次搜尋的提問和網站的處理過程，用來改進搜尋。",
  traceWarning: "提問會原樣保存，請勿輸入密碼或其他機密資料。",
  traceClose: "關閉",
  traceFullDetails: "詳見資料與隱私",
  tracePurpose:
    "勾選後，維護者會私下保存你這次搜尋的提問和網站的處理過程，用來找出搜尋哪裡答錯或不夠好，並改進網站。不勾選也能照常搜尋。",
  traceSensitiveData:
    "網站會原樣保存你的提問，只統一全形半形等字元寫法，並刪去多餘空白。任何內容都不會遮掉，包括你輸入的地址或認證資料。請勿輸入密碼或其他機密資料。紀錄以隨機編號標示，但內容仍可能讓人認出你。",
  traceDeleteHelp:
    "這次搜尋還有效時，按「撤回並刪除紀錄」就能停止記錄，並要求刪除已保存的內容。",
  traceDeletionViaPrivacy: "請記下你的紀錄編號。",
  traceUnavailable: "目前無法提供測試紀錄。",
  traceDeletionContactMissing:
    "尚未設定刪除聯絡方式，公開入口暫不提供測試紀錄。",
  traceDidNotStart: "測試紀錄未開啟。",
  traceDeleting: "正在處理刪除要求…",
  traceRetryWithdrawal: "重試撤回",
  traceWithdraw: "撤回並刪除紀錄",
  traceCheckDeletion: "查看刪除進度",
  mapZoomIn: "放大地圖",
  mapZoomOut: "縮小地圖",
  mapRegion: "搜尋範圍地圖",
  mapWorld: "世界",
  mapTaiwan: "臺灣",
  mapLeafletLicense: "下載 Leaflet 授權條款",
  mapAttribution: " · Natural Earth · 內政部國土測繪中心",
  mapCoordinateLegend: "輸入框選座標（十進位度）",
  mapCoordinates: {
    west: "西界經度",
    south: "南界緯度",
    east: "東界經度",
    north: "北界緯度",
  },
  applyCoordinates: "預覽座標",
  chooseCounty: "選擇縣市",
  chooseOption: "請選擇",
  mapSelected: (area: string) => `已選取範圍：${area}。`,
  mapInvalidArea: (max: number) =>
    `請輸入有效範圍，每邊最長 ${max}°，且範圍不可跨越換日線。`,
  mapCancelDraw: "取消框選",
  mapDraw: "框選範圍",
  mapUnavailable: "地圖無法載入。仍可選縣市或輸入座標。",
  mapDrawHint: "在地圖上從一角拖曳至對角。",
  homeLink: "depositar AI 首頁",
  backToSearch: "返回搜尋",
  pageTopics: "本頁主題",
  helpChapters: {
    usage: {
      label: "提問與結果",
      topics: [
        {
          heading: "提問",
          text: [
            "用平常說話的方式寫下你想找的資料，例如「我想找臺灣河川水質的資料」。",
            `網站只搜尋 ${site} 上公開的資料集說明，以及已收錄的 CSV 欄位名稱和部分 PDF 文字，不會搜尋其他網站。`,
          ],
        },
        {
          heading: "看結果",
          text: [
            "點資料集的標題，就能開啟原始資料頁。有 AI 摘要時，點摘要裡的編號，會跳到下方對應的資料集。",
          ],
        },
        {
          heading: "縮小範圍",
          text: [
            "可以接著問，例如「只看 2022 年」。也可以用結果上方的工具列，調整時間、地區、格式、發布者、資料類型、語言和授權。",
          ],
        },
        {
          heading: "問資料集裡有什麼",
          text: [
            "可以直接問，例如「第二筆有記錄水溫嗎？怎麼量的？」網站會引用檔案裡的原文來回答。目前只讀過部分 PDF 的開頭和部分 CSV 的欄位名稱。",
          ],
        },
        {
          heading: "下載清單",
          text: [
            "按「下載」，可以把這次找到的清單存成 CSV 或 JSON。收起來的結果也會一起下載。",
          ],
        },
        {
          heading: "把搜尋傳給別人",
          text: [
            "按第一個問題下方的「複製連結」，再把連結傳給對方。對方打開後，問題會出現在搜尋框裡，送出就能搜尋。連結裡沒有後來的追問和條件，之後找到的結果也可能不同。",
          ],
        },
        {
          heading: "換個主題",
          text: ["按「新搜尋」就能重新開始，例如查完河川水質，改找土地利用。"],
        },
      ],
    },
    conditions: {
      label: "條件與格式",
      topics: [
        {
          heading: "寫在提問裡",
          text: [
            "第一次提問就能指定時間、地區和格式，例如「找 2024 年臺北市的河川水質監測資料，只要 CSV」。",
          ],
        },
        {
          heading: "地區",
          text: [
            "網站會用你寫的地名找資料。看到結果後，也可以點「地區」，在地圖上框選範圍或指定縣市，再按「套用」。",
          ],
        },
        {
          heading: "時間",
          text: [
            "時間是指資料涵蓋的期間，例如水質是什麼時候觀測的。",
            "農曆日期只會當成關鍵字，例如「農曆正月初一」。網站不會換算成西元日期來篩選。",
          ],
        },
      ],
    },
    limits: {
      label: "使用限制",
      topics: [
        {
          heading: "還不支援的搜尋",
          text: [
            "目前無法搜尋「附近」的資料、依距離篩選，或查詢和計算檔案裡的數值。",
          ],
        },
        {
          heading: "時間和次數",
          text: [
            `從第一次提問起，網站會保留這段搜尋 ${String(limits.searchMinutes)} 分鐘。你最多可以提問 ${String(limits.searchQuestions)} 次。`,
          ],
        },
      ],
    },
    catalog: {
      label: "整份目錄",
      topics: [
        {
          heading: "用自己的 AI 工具",
          text: [
            `你可以下載 ${site} 公開資料集的整份目錄，再用 Claude Code 或 Codex 查詢、比較和統計。把下面兩個連結交給它就行。`,
          ],
        },
        {
          heading: "檔案內容",
          text: [
            "目錄包含每個資料集的標題、說明、發布者和檔案清單，還有部分 CSV 的欄位名稱和 PDF 開頭的文字。資料檔本身不在裡面。",
            "目錄每天更新，壓縮後約 17 MB。",
          ],
        },
        {
          heading: "姓名與更正",
          text: [
            "聯絡人、電子郵件和認得出來的電話號碼都已移除。說明和文件裡的姓名會保留，因為作者也是資料的一部分。",
            `要更正或移除內容，請聯絡該資料集的發布者。${site} 上改好之後，目錄會在下次更新時跟著改。`,
          ],
        },
      ],
    },
  },
  catalogFile: "下載目錄（SQLite）",
  catalogSkill: "給 AI 工具的說明",
  helpClock: (clock: string) => `這次搜尋把 ${clock} 當作今天。`,
  privacyTitle: "資料與隱私",
  guestAllowance: (turns: number, seconds: number) =>
    `訪客每 ${seconds % 3600 === 0 ? `${seconds / 3600} 小時` : seconds % 60 === 0 ? `${seconds / 60} 分鐘` : `${seconds} 秒`}最多可搜尋 ${turns} 次。`,
  queryLength: (max: number) => `每次請輸入 ${max} 個字以內。`,
  turnComplete: (text: string) => `搜尋已完成。${text}`,
  turnFound: (label: string) => `找到 ${label}。`,
  turnConditionsUnapplied: (text: string) => `${text} 新條件尚未套用。`,
  searchAnyway: (query: string) => `仍要搜尋「${query}」`,
  previousResults: (label: string) => `查看這次的結果（${label}）`,
  fillExample: (label: string) => `${label}：填入搜尋範例`,
  searchExamples: [
    {
      label: "北部土壤溫度（CSV）",
      query: "找北部的土壤溫度，2022 年，只要 CSV",
    },
    {
      label: "臺北市河川水質（CSV）",
      query: "找 2024 年臺北市的河川水質監測資料，只要 CSV",
    },
    { label: "颱風路徑", query: "找颱風路徑資料" },
  ],
  newSearch: "＋ 新搜尋",
  explorePrefix: "探索 ",
  help: "使用說明",
  homeSubtitle: `用一句話搜尋 ${site} 的研究資料`,
  moreResultsLoaded: "已載入更多結果",
  yourSearch: "你的搜尋",
  stoppedWaiting: "已停止等待",
  describePublicDataset: "請描述你想找的公開資料集。",
  enterTopic: "輸入資料集主題",
  distressMessage:
    "聽起來你現在很難受。你不必一個人撐著，這些電話有人願意聽你說。",
  // Checked on the official pages on 2026-12-23. Only 1925 is always free.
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
  retrySearch,
  areaFilter: "地區",
  mapLoading: "載入地圖…",
  selectMapAreaClear: "清除地區",
  turnNewReply: "已有新的回覆。",
  turnQuotes: (count: number) =>
    `新的回覆引用了檔案裡的 ${String(count)} 段文字。`,
  turnResults: "搜尋結果",
  turnClarification: "補充搜尋條件",
  turnReply: "搜尋回覆",
  followUpPlaceholder: "繼續追問…",
  searchPlaceholder: "想研究什麼？",
  composerRegion: "資料集搜尋",
  composerInput: "搜尋或追問",
  composerSubmit: "送出搜尋",
  exploreNewTab: `探索 ${site}（另開新視窗）`,
  conversationRegion: "本次搜尋對話",
  searchExamplesRegion: "搜尋主題",
  languageTarget: "English",
  languageSwitch: "切換為英文",
  languageLoadFailed: "無法載入英文介面，請再試一次。",
  siteDescription: "depositar AI：從一句話開始，透過搜尋與追問探索資料集。",
  cancel: "取消",
  accessChecking: "正在確認使用狀態…",
  accessUnavailable: "暫時無法確認使用狀態，請稍後再試。",
  accessRecheck: "重新確認",
  verifying: "正在驗證瀏覽器…",
  verificationDraftUnavailable: "無法暫存這次的查詢，驗證後請重新輸入",
  verificationContinue: "繼續驗證",
  verificationConditionsUnchanged: "條件未套用。",
  verificationInterrupted: "需要重新完成瀏覽器驗證，驗證後會重新開始搜尋。",
  verificationFailed:
    "無法完成瀏覽器驗證。請確認瀏覽器允許 cookie 與 JavaScript，再重新驗證。",
  verificationRetry: "重新驗證",
  siteNotice: "站台公告",
  noticeScheduled: "預定維護",
  noticeDegraded: "服務降級",
  noticeMore: "更多",
  noticeLess: "收合",
  noticeDismiss: "關閉公告",
  reconnectHint: "正在確認這輪搜尋，請稍候。",
  busyHint: (seconds: number, retry: number, attempts: number) =>
    `約 ${seconds} 秒後自動重試（第 ${retry}／${attempts} 次），不需要重新送出。`,
  progressReconnect: "連線中斷，正在重新連線…",
  progressBusy: "搜尋服務忙碌",
  progressSearching: "正在處理你的搜尋",
  progressElapsed: (seconds: number) => `已等候 ${seconds} 秒`,
  progressStop: "停止等待",
  retryLater: (seconds: number) => `約 ${seconds} 秒後再按「${retrySearch}」。`,
  retryNow: `現在可以按「${retrySearch}」。`,
  feedbackRetry: "回饋未送出，請再試一次。",
  feedbackHelpful: "有幫助",
  feedbackNotHelpful: "沒幫助",
  feedbackQuestion: "這次結果有幫助嗎？",
  feedbackThanks: "謝謝回饋",
  feedbackReported: "已回報",
  feedbackIrrelevant: "回報不相關",
  mapBox: "地圖框選",
  mapBoxLongitudeRange: "西界經度和東界經度須介於 −180° 與 180°。",
  mapBoxLatitudeRange: "南界緯度和北界緯度須介於 −90° 與 90°。",
  mapBoxLongitudeOrder: "西界經度須小於東界經度，範圍不可跨越換日線。",
  mapBoxLatitudeOrder: "南界緯度須小於北界緯度。",
  mapBoxLongitudeSpan: (degrees: number) =>
    `西界經度到東界經度最多相差 ${degrees}°。`,
  mapBoxLatitudeSpan: (degrees: number) =>
    `南界緯度到北界緯度最多相差 ${degrees}°。`,
  township: (name: string, county: string) => `${county}${name}`,
  mapNearby: (name: string) => `${name}及鄰近地區`,
  regionNorth: "北部",
  regionCentral: "中部",
  regionSouth: "南部",
  regionEast: "東部",
  regionIslands: "離島",
  regionWest: "西部",
  regionNortheast: "東北部",
  regionNorthwest: "西北部",
  regionSoutheast: "東南部",
  regionSouthwest: "西南部",
  regionCentralSouth: "中南部",
  counties: {
    "09007": "連江縣",
    "09020": "金門縣",
    "10002": "宜蘭縣",
    "10004": "新竹縣",
    "10005": "苗栗縣",
    "10007": "彰化縣",
    "10008": "南投縣",
    "10009": "雲林縣",
    "10010": "嘉義縣",
    "10013": "屏東縣",
    "10014": "臺東縣",
    "10015": "花蓮縣",
    "10016": "澎湖縣",
    "10017": "基隆市",
    "10018": "新竹市",
    "10020": "嘉義市",
    "63000": "臺北市",
    "64000": "高雄市",
    "65000": "新北市",
    "66000": "臺中市",
    "67000": "臺南市",
    "68000": "桃園市",
  },
});

export type Messages = ReturnType<typeof zhTW>;
export default zhTW;
