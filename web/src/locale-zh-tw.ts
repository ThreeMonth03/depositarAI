import type { ReactNode } from "react";
import { createElement } from "react";

import type { NoticeCatalog } from "./search/notices";
import { noticeLabels } from "./search/notices";
type ResultSuffix = (count: number) => string;

const privacyTitle = "資料與隱私";

const clarification: Partial<Record<string, string>> = {
  ambiguous_time: "想限定哪段時間？可輸入年份、日期範圍，或回覆「不限時間」。",
  ambiguous_era: "這是民國還是西元？請在年份前註明。",
  ambiguous_place: "要搜尋哪個地區？請在地區選單指定。",
  condition_alternatives: "各組條件需分開搜尋。要先查哪一組？",
  direction_topic: "想從哪個主題開始找資料？",
  extension_not_stated: "要找或排除哪個副檔名？請寫出名稱，例如「.abc123」。",
  format_conflict: "要保留還是排除這個格式或副檔名？",
  format_limit: "每組最多四種格式。要保留哪幾種？",
  format_not_stated: "要找或排除哪種檔案格式？請直接寫出，例如 CSV 或 PDF。",
  format_parse_limit: "格式條件太多。請縮短描述並列出需要的格式。",
  invalid_date: "日期無效。請確認年月日，並註明民國或西元。",
  location_not_supported: "要用哪個地名搜尋？目前未提供附近或距離篩選。",
  month: "要查哪個月份？請提供年份和月份，或回覆「不限時間」。",
  option_reference:
    "要採用哪個條件？請直接寫出日期或選項，例如「西元 2023 年」。",
  previous_conditions:
    "要把條件改成什麼？請直接寫出日期或格式，例如「改成 CSV」。",
  result_contents:
    "數值需從原始檔案取得。想找哪類數據？例如各測站的水質監測資料。",
  time_clear_not_stated: "要保留原本的時間條件，還是取消時間限制？",
  time_not_stated: "想限定哪段時間？請直接寫出年份或起訖日期。",
  unsupported_condition:
    "目前無法依這個條件篩選。要改用資料涵蓋期間、格式或副檔名嗎？",
  update_date_unsupported: "日期可依資料涵蓋期間篩選。想查哪段期間？",
};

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

const notices: NoticeCatalog = {
  off_topic: () => "請描述你想找的公開資料集。",
  unsafe: () => "無法處理這個要求。請描述你想找的公開資料集。",
  identifying_detail: () =>
    "要找哪一筆資料？請提供名稱、來源，或其他能辨識的線索。",
  missing_topic: () => "想找哪一類資料集？例如河川水質或氣候觀測。",
  direction_narrow: () => "先搜尋你的研究主題。你可以再指定想深入的方向。",
  clarification: ({ kind, options }) =>
    options
      ? `要先查哪一項？請選擇${options.map((value) => `「${value}」`).join("、")}。`
      : clarification[kind],
  conditions_omitted: ({ labels, explanation }) =>
    `未套用的條件：${noticeLabels(labels, zhTW).join("、")}。` +
    ({
      none: "",
      unsupported: "目前無法依此篩選，未套用。",
      format: "這些格式目前無法篩選。",
      period: "請在資料集頁面確認各期資料。",
    }[explanation ?? "none"] ?? ""),
  place_exclusion_unapplied: () => zhTW.exclusionUnsupported,
  applied_area: ({ value }) => zhTW.appliedAreaNotice(value),
  conditions_cleared: ({ labels }) =>
    labels.length
      ? `已清除的條件：${noticeLabels(labels, zhTW).join("、")}。`
      : "目前沒有已套用的條件。",
  range_corrected: ({ start, end }) =>
    start && end ? "已改為 " + civilRange(start, end) + "。" : undefined,
  calendar_converted: ({ value, date, inferred }) =>
    `${value}已換算為西元 ${date}${inferred ? "。" : "；月份與日期按國曆處理。"}`,
  invalid_date: ({ value }) => `日期無效，未套用「${value}」。`,
  period_unapplied: ({ value }) => `未套用的搜尋期間：${value}。`,
  conditions_partially_applied: ({ value }) =>
    `未能完整套用「${value}」中的篩選條件。`,
  radius_out_of_range: () => "半徑超出範圍，未套用距離條件。",
  ambiguous_place: ({ value, options }) =>
    `${value || "地區"}可指${options.join("、")}，可在地區選單指定。`,
  degraded: ({ labels }) =>
    "目前搜尋人數較多，本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。" +
    (labels.length
      ? `上一輪的${noticeLabels(labels, zhTW).join("、")}沒有沿用。`
      : "") +
    "如需套用條件，請使用條件列。",
  plan_unavailable: ({ labels }) =>
    "本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。" +
    (labels.length
      ? `上一輪的${noticeLabels(labels, zhTW).join("、")}沒有沿用。`
      : "") +
    "如需套用條件，請使用條件列。",
  condition_warning: ({ kind, year, period, formats, alternatives }) => {
    if (kind === "exclude_year")
      return `時間一次只能設一段連續區間，無法排除單一年份；涵蓋 ${year} 年的資料仍可能出現。`;
    if (kind === "partial")
      return "目前一次只能用一組條件。這次先用能套用的條件搜尋，可將原本的條件分開查詢。";
    if (!period?.start || !period.end) return undefined;
    const extra =
      alternatives
        ?.map(({ date, format }) => " " + civilDate(date) + "的 " + format)
        .join(" 或") || "其他年份與格式的組合";
    return (
      "目前一次只能用一組條件。這次先用 " +
      civilRange(period.start, period.end) +
      "、" +
      formats?.join(" 或 ") +
      " 搜尋，結果可能包含" +
      extra +
      "。"
    );
  },
  followup_not_answered: () =>
    "我沒辦法直接回答這個問題。已重新搜尋目前的主題，可開啟資料集查看內容與欄位。",
  file_contents_unavailable: () =>
    "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。",
  language_unapplied: () => "目前不支援依語言篩選，結果可能包含其他語言。",
  preference_unapplied: () => "偏好未作為篩選條件，可在資料集頁面確認。",
  no_preferred_area_match: () => "沒有結果可確認涵蓋優先指定的地區。",
  time_unapplied: () => "未套用時間條件，也未依新舊排序。",
  time_edit_unapplied: () => "未套用新的時間條件。仍沿用原本的期間。",
  recency_order: () =>
    "同一關聯程度內，依資料涵蓋的最新日期排序。缺少涵蓋日期時用最後更新日期，沒有日期的資料集排在後面。",
  value_not_answered: () =>
    "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。",
  lunar_time_unapplied: () =>
    "未套用農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。",
  direct_value_unavailable: () => "我無法直接回答或比較數值。",
  version_excluded: () => "已排除可從目錄辨識的指定版本。",
};

const zhTW = {
  notices,
  catalogSources: "目錄來源",
  csvExcerptLabel: "CSV 欄位節錄",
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
  download: "下載",
  conditionsUnknown: "本輪條件套用狀態未確認",
  lunarDate: "農曆日期",
  omittedNames: {
    area_filter: "地區篩選",
    archive_format: "壓縮檔",
    spreadsheet_format: "試算表",
    editable_format: "可編輯文件",
    distance_filter: "附近或距離篩選",
    unresolved_period: "未能確定的搜尋期間",
    unsupported_format: "無法套用的檔案格式",
    unconfirmed_extension: "無法確認的副檔名",
    nearby_area: "附近地區",
    specified_period: "指定期別",
    last_updated_date: "資料最後更新日期",
    publication_date: "資料上架或發布日期",
    unconfirmed_format: "無法確認的檔案格式",
    conflicting_format: "衝突的檔案格式",
    conflicting_extension: "衝突的副檔名",
    place: "地區",
    time: "時間",
    unapplied_time: "農曆日期",
    formats: "檔案格式",
    extensions: "副檔名",
    publisher: "發布者",
    data_type: "資料類型",
    language: "語言",
    中文: "中文",
    英文: "英文",
    語言: "語言",
    地點排除: "地點排除",
    偏好: "偏好",
    時間: "時間",
    新時間: "新時間",
  },
  omittedOperands: {
    extension: (value: string) => `副檔名 ${value}`,
    include_format: (value: string) => `納入格式 ${value}`,
    exclude_format: (value: string) => `排除格式 ${value}`,
    remove_included_format: (value: string) => `撤回納入格式 ${value}`,
    remove_excluded_format: (value: string) => `撤回排除格式 ${value}`,
    include_extension: (value: string) => `納入副檔名 ${value}`,
    exclude_extension: (value: string) => `排除副檔名 ${value}`,
    remove_included_extension: (value: string) => `撤回納入副檔名 ${value}`,
    remove_excluded_extension: (value: string) => `撤回排除副檔名 ${value}`,
    set_coverage_start: (value: string) => `設定涵蓋期間起點為 ${value}`,
    set_coverage_end: (value: string) => `設定涵蓋期間終點為 ${value}`,
    clear_coverage_start: (value: string) => `清除涵蓋期間起點 ${value}`,
    clear_coverage_end: (value: string) => `清除涵蓋期間終點 ${value}`,
    area_list: (value: string) => `地區（${value}）`,
    excluded_period: (value: string) => `排除${noticePeriod(value)}`,
    format_mode: (value: string) =>
      `變更格式模式為${value === "all" ? "全部" : "任一"}`,
    extension_mode: (value: string) =>
      `變更副檔名模式為${value === "all" ? "全部" : "任一"}`,
    period: noticePeriod,
    period_before: (value: string) => `${value} 以前`,
    period_after: (value: string) => `${value} 起`,
    excluded_period_before: (value: string) => `排除 ${value} 以前`,
    excluded_period_after: (value: string) => `排除 ${value} 起`,
  },
  locationExcluded: (label: string) => `排除${label}`,
  exclusionUnsupported: "目前不支援排除地點，結果可能包含這些地點。",
  filtersOmitted: (label: string) => `未套用：${label}`,
  dismissOmission: (label: string) => `清除未套用提示：${label}`,
  appliedAreaNotice: (label: string) => `已套用地區：${label}。`,
  keptConditions: (label: string) => `目前保留：${label}`,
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
  noConfirmedConditions: "沒有結果能確認符合條件",
  unconfirmedConditions: "列出的資料仍待確認是否符合條件",
  insufficientVisibleEvidence: "顯示的資料都缺少足夠資訊。",
  openFileSource: "查看檔案來源",
  overviewReady: "AI 摘要已就緒。",
  overviewCoverageNote: "描述提到的年份可能未填在涵蓋日期欄位。",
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
  catalogNames: {
    publisher: "發布者",
    data_type: "資料類型",
    language: "語言",
  },
  languageLabels: {
    zho: "中文",
    eng: "英文",
    tgl: "他加祿語",
    cmn: "華語",
    nan: "閩南語",
    nut: "儂語",
    lha: "拉哈語",
  },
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
  turnLimit: "已完成本次搜尋的 20 輪上限，請開始新搜尋。",
  stoppedSent: "已停止等待。這輪可能已送達，請開始新搜尋後再送出。",
  stoppedUnsent: "已停止等待。",
  previousSearchExpired: "先前的搜尋已到期，可以重新送出保留的問題。",
  sessionExpired: "本次搜尋已到期，請開始新搜尋。",
  turnUnavailable: "暫時無法完成搜尋，本輪未提交。可以重試這次搜尋。",
  turnResultMissing:
    "本輪已完成，但原結果已無法取回。你可以繼續追問，或送出新問題以取得目前的搜尋結果。",
  overviewBusy: "AI 摘要目前忙碌。",
  overviewUnavailable: "本輪暫無 AI 摘要。",
  retryTrackingExhausted: "本輪的自動重試紀錄已滿。你可以手動重試這次搜尋。",
  verificationRetryLater: "無法完成瀏覽器驗證，請稍後再試。",
  searchOutOfSync: "搜尋已到期或狀態不同步，請開始新搜尋。",
  searchQuota:
    "目前 AI 搜尋額度已用完，請稍後再試。你仍可探索 depositar 的公開資料。",
  searchCapacity: "目前搜尋連線已滿，請稍後再試。",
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
  traceContents:
    "紀錄包括搜尋前後的條件、網站請你補充的問題、找到哪些資料集和排列順序，以及警告訊息和處理時間。",
  traceId: (id: string) => `紀錄編號 ${id}`,
  traceDetailedSteps:
    "也會保存每個步驟曾考慮的資料集和分數，以及 AI 摘要的引用資料與驗證資訊，包括保留了哪些引用。",
  traceRanking:
    "也會保存重新排序時實際使用的搜尋文字（包括譯文），以及用來重現當時排序的版本資料。",
  traceConsent: "我已了解，並同意提供這次搜尋的紀錄",
  traceReady: "你已同意提供這次搜尋的紀錄。",
  traceQueued: "這次提問的紀錄正在等待保存。",
  traceCaptured: "先前提問的紀錄已保存。",
  traceDisabled: "這次搜尋沒有提供紀錄。",
  traceRevoked: "後續提問不再記錄。",
  traceSaveFailed: "有些紀錄沒能保存。搜尋結果不受影響。",
  traceVisitorLimit:
    "此網段已達 24 小時的測試紀錄上限。搜尋會繼續，測試紀錄未開啟。",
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
  helpTitle: "說明 | depositar AI",
  backToSearch: "返回搜尋",
  helpChaptersLabel: "說明章節",
  helpChapters: {
    usage: "使用方式",
    conditions: "條件與格式",
    limits: "使用限制",
    privacy: privacyTitle,
    "test-records": "協助改進搜尋",
  },
  helpQuery: "用平常說話的方式提問。例如「我想找臺灣河川水質的資料」。",
  helpCitations:
    "搜尋結果會列出 depositar 上的資料集。有 AI 摘要時，點摘要裡的編號就能跳到下方對應的資料集。",
  helpRefine:
    "可以接著問「只看 2022 年」來縮小範圍。也可以用結果上方的工具列調整時間、地區、格式、發布者、資料類型和語言。",
  helpDownload:
    "點資料集的標題就能開啟原始資料頁。按「下載」可把這次找到的清單存成 CSV 或 JSON，連收起來的結果也會一起下載。",
  helpDates:
    "第一次提問時就能指定時間、地區和格式，例如「找 2024 年臺北市的河川水質監測 CSV」。看到結果後，選「地區」可用地圖框選範圍或指定縣市，再按「套用」。",
  helpScope:
    "時間是指資料涵蓋的期間，例如水質的觀測時間。網站會用你寫的地名找資料。目前無法搜尋「附近」的資料、依距離篩選，或回答檔案內文的問題。",
  helpLunar:
    "「農曆正月初一」可以當成關鍵字。網站不會把農曆日期換算成西元日期來篩選。",
  helpClock: (clock: string) => `這次搜尋把 ${clock} 當作今天。`,
  helpNewSearch:
    "想換個主題時，可以按「新搜尋」。例如查完河川水質後，重新開始找土地利用資料。",
  helpSession:
    "從第一次提問起，網站會保留這段搜尋 30 分鐘。你最多可以提問 20 次。",
  helpIndexedData:
    "網站只搜尋 depositar 上公開的資料集說明，以及已收錄的 CSV 欄位和部分 PDF 文字，不會搜尋其他網站。",
  helpPrivacyDetails: (link: ReactNode) =>
    createElement(
      "span",
      null,
      "「",
      link,
      "」列出網站會保存哪些搜尋、回饋和連線紀錄，保存多久，以及誰可以存取。",
    ),
  privacyTitle,
  helpOptIn:
    "如果搜尋頁有「協助改進搜尋」，你可以在開始前勾選，同意維護者另外保存這次搜尋的測試紀錄。例如網站找錯河川時，維護者可以用測試紀錄查原因。不勾選也能照常搜尋。",
  helpWithdraw:
    "點開「協助改進搜尋」，可以看到紀錄保存多久。想知道更多，可以按裡面的「詳見資料與隱私」。這次搜尋還有效時，在同一處按「撤回並刪除紀錄」，就能停止記錄並要求刪除。搜尋到期或重新整理頁面後，可以把紀錄編號提供給維護者，請他們刪除這份紀錄。",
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
      query: "找 2024 年臺北市的河川水質監測 CSV",
    },
    { label: "颱風路徑", query: "找颱風路徑資料" },
  ],
  newSearch: "＋ 新搜尋",
  explorePrefix: "探索 ",
  help: "說明",
  homeSubtitle: "用一句話搜尋 depositar 的研究資料",
  moreResultsLoaded: "已載入更多結果",
  yourSearch: "你的搜尋",
  stoppedWaiting: "已停止等待",
  describePublicDataset: "請描述你想找的公開資料集。",
  enterTopic: "輸入資料集主題",
  restartKeepQuestion: "開始新搜尋並保留問題",
  retrySearch: "重試這次搜尋",
  areaFilter: "地區",
  mapLoading: "載入地圖…",
  selectMapAreaClear: "清除地區",
  turnNewReply: "已有新的回覆。",
  turnResults: "搜尋結果",
  turnClarification: "補充搜尋條件",
  turnReply: "搜尋回覆",
  followUpPlaceholder: "繼續追問…",
  searchPlaceholder: "想研究什麼？",
  composerRegion: "資料集搜尋",
  composerInput: "搜尋或追問",
  composerSubmit: "送出搜尋",
  exploreNewTab: "探索 depositar（另開新視窗）",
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
  retryLater: (seconds: number) => `約 ${seconds} 秒後再按「重試這次搜尋」。`,
  retryNow: "現在可以按「重試這次搜尋」。",
  feedbackRetry: "回饋未送出，請再試一次。",
  feedbackHelpful: "有幫助",
  feedbackNotHelpful: "沒幫助",
  feedbackGroup: "回答回饋",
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
};

export type Messages = typeof zhTW;
export default zhTW;
