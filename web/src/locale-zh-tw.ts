import choices from "./generated/choices";
import limits from "./generated/limits";
import type { HelpFacts } from "./help/facts";
import { helpPage } from "./help/facts";
import * as help from "./help/zh-tw";
import { areaLabel } from "./map-area";
import { withNames } from "./privacy/names";
import type { NoticeCatalog } from "./search/notices";
import { noticeLabels, removedLimits, unsetChoices } from "./search/notices";
type ResultSuffix = (count: number) => string;

const restoreSearch = "重新搜尋（算 1 次提問）";
const undoChange = "復原（算 1 次提問）";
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

function retryHint(value: number) {
  const duration =
    value < 60
      ? `${Math.ceil(value)} 秒`
      : value < 3600
        ? `${Math.ceil(value / 60)} 分鐘`
        : `${Math.ceil(value / 3600)} 小時`;
  return `請約 ${duration}後再試。`;
}

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return civilRange(start, end);
}

function foldedGroups(
  unconfirmed: number,
  weaker: number,
  overlap: number,
  noun = "",
) {
  const others = unconfirmed - overlap;
  const group = `${String(weaker)} 筆與主題較不相關`;
  if (others)
    return `${String(others)} 筆條件待確認${weaker ? `、${group}` : ""}${noun}`;
  return overlap === weaker
    ? `${group}、條件也待確認${noun}`
    : `${group}的資料集，其中 ${String(overlap)} 筆條件待確認`;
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
    return (
      `未套用的條件：${noticeLabels(labels, texts()).join("、")}。` +
      (explanation === "unsupported" ? "目前無法依此篩選，未套用。" : "")
    );
  },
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
    `${value || "地區"}可指${options.join("、")}。`,
  degraded: () =>
    "目前搜尋人數較多，這次直接以你輸入的文字搜尋，沒有套用訊息中的條件，也沒有 AI 摘要。如需篩選，請使用條件列。",
  plan_unavailable: () =>
    "這次直接以你輸入的文字搜尋，沒有套用訊息中的條件，也沒有 AI 摘要。如需篩選，請使用條件列。",
  file_contents_unavailable: () =>
    "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。",
  preference_unapplied: () => "你的偏好沒有當成篩選條件，請在資料集頁面確認。",
  no_preferred_area_match: () => "沒有結果可確認涵蓋優先指定的地區。",
  recency_order: () =>
    "同一關聯程度內，依資料涵蓋的最新日期排序。缺少涵蓋日期時用最後更新日期，沒有日期的資料集排在後面。",
  search_unchanged: () =>
    "這次輸入沒有改變搜尋，主題和條件都和剛才一樣。想找別的主題，請按「新搜尋」再輸入。",
  value_not_answered: () =>
    "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。",
  lunar_time_unapplied: () =>
    "沒有依農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。",
  direct_value_unavailable: () => "我無法直接回答或比較數值。",
  version_excluded: () => "已排除目錄中能辨識的這個版本。",
  version_unconfirmed: () =>
    "無法從目錄確認哪個檔案是你要的版本，可開啟資料集查看檔案。",
  version_unlinked: ({ value, date }) =>
    `檔案版本 ${date} · ${value}。此目錄未提供檔案連結。`,
};

const zhTW = (site: string, siteTitle: string) => ({
  siteName: site,
  siteTitle,
  notices,
  catalogSources: "目錄來源",
  csvColumns: (n: number) => `共 ${String(n)} 欄`,
  namesShown: (n: number, partial?: boolean) =>
    `${partial ? "只" : ""}顯示 ${String(n)} 個欄名`,
  oneRow: (text: string) => `每列代表什麼 · ${text}`,
  openCsv: "開啟這個檔案",
  csvSeparators: { ",": "逗號", ";": "分號", "\t": "定位字元" },
  csvSettings: ({
    separator,
    line,
    heading,
    position,
    big5,
    tentative,
  }: {
    separator: string | null;
    line: number;
    heading: string;
    position?: number;
    big5: boolean;
    tentative: boolean;
  }) => {
    const settings = [
      big5 && "使用 Big5 編碼",
      separator && `以${separator}分隔`,
    ].filter(Boolean);
    const maybe = tentative ? "可能" : "";
    const use = settings.length
      ? `匯入時${tentative ? "可以試著" : "請"}${settings.join("，並")}。`
      : "";
    return (
      `欄位名稱${maybe}在檔案的第 ${String(line)} 行，` +
      (position
        ? `「${heading}」${maybe}是第 ${String(position)} 欄。`
        : `其中一欄是「${heading}」。`) +
      `${use}開頭是零的代碼請匯入為文字。` +
      (tentative ? "" : "下方程式讀取的檔名是 data.csv。")
    );
  },
  csvRows: (count: string) => `前 ${count} 列，欄數正確：`,
  csvHeadingCheck: "欄名和卡片不同（卡片、檔案）：",
  csvReadError: "無法這樣讀取檔案，請確認是目錄中的那個檔案。",
  csvWidthError: "檔案的欄位數量和目錄記錄的不同。",
  csvShortError: "檔案的資料少於兩列。",
  copyCode: (language: string) => `複製 ${language} 程式碼`,
  codeCopied: "已複製",
  copyCodeByHand: "無法自動複製，請選取程式碼後自行複製。",
  csvExcerptLabel: "CSV 欄位節錄",
  matchingColumn: "符合搜尋的欄位：",
  moreColumns: (label: string, count: string) => `${label}（另有 ${count} 欄）`,
  columnNames: "欄位名稱：",
  noLicence: "沒有標示授權",
  publisherPage: "發布者的頁面",
  publisherPageOf: (name: string) => `發布者的頁面：${name}`,
  ownLicence: (text: string) => `授權：${text}`,
  fileCount: (count: number) => `${String(count)}\u00a0個檔案`,
  resultFiles: "資料檔案",
  datasetInfo: "資料集資訊",
  comparison: {
    select: "比較",
    choose: (title: string) => `比較「${title}」`,
    count: (count: number) => `已選 ${String(count)} 筆，最多 3 筆`,
    more: "請至少再選 1 筆",
    view: (count: number) => `查看比較（${String(count)} 筆）`,
    title: "比較資料集",
    back: "回到搜尋結果",
    unknown: "未知",
    different: (fields: string) => `不同：${fields}。`,
    incomplete: (fields: string) => `資料不全：${fields}。`,
    allSame: "顯示的資料都相同。",
    period: "涵蓋期間",
    sharedPeriod: "共同期間",
    commonDays: { label: "共同日期", none: "沒有共同日期" },
    commonMonths: { label: "共同月份", none: "沒有共同月份" },
    commonYears: { label: "共同年份", none: "沒有共同年份" },
    missingPeriod: (names: string) => `無法確認涵蓋期間：${names}`,
    rowMeaning: "每列代表什麼",
    invalidDate: "更新日期無法判讀",
    noCsv: "未列出 CSV 檔案",
    shared: "與其他資料集相同的欄名",
    noShared: "預覽中沒有相同欄名",
    repeated: "有些欄位名稱相同，或只有大小寫不同。",
    version: "版本",
    identifier: "資料集識別碼",
    save: "下載比較結果（文字檔）",
    notes: "我的筆記",
    saved: "比較結果下載時間",
    noPreview: "沒有欄位預覽",
    updated: "目錄中的更新日期",
    scroll: "左右滑動即可查看 3 筆資料集。",
  },
  aboutResults: "關於這次結果",
  generalOrdering: "這次沒有使用模型排序，較相符的資料集可能排在後面。",
  newFiltersPending: "新條件尚未套用。",
  noNewFilters: "這次沒有套用新條件。",
  csvExcerpt: "CSV 欄位（節錄）",
  fileExcerpt: "檔案摘錄",
  goToOverview: "前往 AI 摘要",
  backToOverview: "回到 AI 摘要",
  overviewLoading: "正在整理相關資料的重點…",
  overviewNote: "由 AI 撰寫，可能有誤，請核對原始資料。",
  sourceField: {
    title: "來源：標題",
    description: "來源：描述",
    publisher: "來源：發布者",
    period: "來源：涵蓋期間",
    place: "來源：涵蓋地區",
    format: "來源：格式",
    filename: "來源：檔名",
    column: "來源：欄位名稱",
    excerpt: "來源：檔案摘錄",
  },
  overviewExpand: "展開完整摘要",
  overviewCollapse: "收合摘要",
  overviewRequest: "產生 AI 摘要",
  whereToLook: "從這些檔案找起",
  columnPosition: (name: string, position: number) =>
    `${name}（第 ${String(position)} 欄）`,
  overviewRetry: "再試一次",
  overviewRetryNow: "現在可以重新產生 AI 摘要了。",
  overviewRetrying: "正在重新產生 AI 摘要。",
  weakerLabel: "可能相關",
  possibleMatches: "可能相關",
  missingFileLinks: "此目錄未提供檔案連結",
  namedFiles: "資料集列出的檔案",
  unnamedFile: "未命名檔案",
  descriptionCheck: "說明完整度",
  descriptionCheckOf: (title: string) => `說明完整度：${title}（另開新視窗）`,
  cite: "引用",
  citeDataset: (title: string) => `引用「${title}」`,
  citationFailed: "無法下載引用資料，請再試一次。",
  download: "下載清單",
  downloadCitations: "下載引用資料（RIS）",
  keepSearch: `再保留 ${String(limits.searchMinutes)} 分鐘`,
  extensionGranted: `你的搜尋已延長 ${String(limits.searchMinutes)} 分鐘。`,
  extensionFull: "網站目前滿載，暫時無法延長。請稍後再試，或先下載清單。",
  extensionFailed: "無法確認是否已延長，請再試一次。",
  extensionLimit: "這次搜尋無法再延長。",
  downloadBeforeExpiry: "你仍可下載清單。",
  resultsExpiring:
    `這次搜尋將在 ${String(limits.searchWarningSeconds / 60)} 分鐘內到期，` +
    "結果和條件也會一併消失。",
  copyLink: "複製連結",
  copyQuestion: "複製問題",
  copyQuestionByHand: "無法自動複製，請自行選取問題並複製。",
  openSourceCatalog: "前往原始的資料集目錄",
  copySummary: "複製摘要與來源",
  copySummaryByHand: "無法自動複製，請自行選取摘要並複製。",
  copyCurrent: "複製目前搜尋",
  copyDraft: "複製這個連結",
  linkOmissions: (names: string) => `這個問題未包含${names}。`,
  linkTooLong: "問題太長，無法複製。",
  linkEmpty: "沒有可複製的問題。",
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
  linkCopied: "已複製，連結裡有這個問題。",
  copyLinkByHand: "瀏覽器不讓網站複製，請自己複製這個連結：",
  conditionsUnknown: "無法確認這次套用了哪些條件",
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
  exclusionUnsupported: "目前無法排除地區，結果可能包含這些地區。",
  onlyFilterUnavailable:
    "目前無法套用這項條件，因此沒有顯示任何結果。請再試一次。",
  filterNotice: (label: string, explanation: string) =>
    `${label}。${explanation}`,
  widerResults: "清單可能包含其他地區的資料。",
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
  checkedDetail: "顯示我們讀到的檔案內容",
  descriptionAction: (action: string, title: string) => `${action}：${title}`,
  filenameYears: (value: string) => `檔名年份：${value}`,
  unconfirmedFileYears: (value: string) => `檔名提到 ${value} 年（待確認）`,
  inferredLanguage: (label: string) => `推測：${label}`,
  showPossibleMatches: (count: number, unconfirmed?: number, overlap = 0) =>
    unconfirmed
      ? `查看 ${foldedGroups(unconfirmed, count, overlap, "的資料集")}`
      : `查看其他 ${count} 筆可能相關的結果`,
  showUnconfirmedYears: (count: number) =>
    `查看 ${String(count)} 筆年份待確認的資料集`,
  conditionsNotConfirmed: "條件無法確認",
  areaNotConfirmed: "無法確認是否涵蓋這個範圍",
  weakerReason: "這些資料集和你的主題關聯較低。",
  exportUnavailable: "目前無法下載這份清單。",
  exportTooLarge: "清單太大，無法下載。請加上條件，縮小範圍。",
  exportFailed: "無法下載這份清單，請稍後再試。",
  downloadFormat: (format: string) => `下載清單 ${format}`,
  duplicates: (count: number) => `另有 ${count} 筆相同資料`,
  keywordSearchNotice: "這次只比對了你輸入的詞，結果可能不完整。",
  resultDuration: (seconds: number) => `${seconds.toFixed(1)} 秒`,
  mapResultCounts: (
    box: boolean,
    visible: number,
    unknown: number,
    town?: string,
  ) => {
    const area = box ? "框選範圍內" : "縣市範圍內";
    return `這次的結果 · ${town ? town + "內" : area} ${visible} 筆 · 無法確認 ${unknown} 筆`;
  },
  partFailed: "這次搜尋有一部分沒有完成。",
  missingDataset: "這裡少了你要的資料集嗎？",
  missingDatasetSubject: "搜尋找不到的資料集",
  catalogVersion: (version: string) => `資料集目錄版本：${version}`,
  searchReference: (code: string) =>
    `請補充你想找的資料。在紀錄保存期間，這個參考編號可以協助我們找到這次搜尋：${code}`,
  loadMoreResults: "載入更多結果",
  timeline: {
    summary: (count: number) => `比較涵蓋期間 · ${String(count)} 筆資料集`,
    missing: (count: number) => `日期不明 · ${String(count)} 筆`,
  },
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
  expandExcerpt: "展開完整摘錄",
  timeRelation: {
    covers: "涵蓋你選的期間",
    inside: "在你選的期間內",
    partial: "部分重疊",
  },
  coverageTime: (label: string) => `資料涵蓋時間：${label}`,
  coverageArea: (label: string) => `資料涵蓋地區：${label}`,
  cardFormat: (label: string) => `格式：${label}`,
  formatReason: {
    archive: (format: string, declared: string) =>
      `${format} 壓縮檔，目錄標示 ${declared}`,
    conflict: (format: string, declared: string) =>
      `資料集目錄標示 ${declared}，從連結的副檔名看來是 ${format}`,
    read: (format: string) => `已讀出 ${format} 內容`,
  },
  areaMore: (label: string, count: number) => `${label}，另有 ${count} 處`,
  mappedArea: "有地理範圍",
  showCoverage: "顯示涵蓋範圍",
  countiesTouched: "涵蓋的縣市",
  coverageUnavailable: "地圖無法載入。",
  placeRelation: {
    town: "與指定地區重疊",
    nearby: "在指定地區附近",
    county_only: "只知道縣市",
    unknown: "地區待確認",
    outside: "在指定地區以外",
  },
  areaSource: {
    files: "地區取自檔案中的座標。",
    text: "地區取自標題、說明或標籤。",
  },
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
    place: "地區",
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
  placeMissing: "資料沒有標示可確認的地區",
  placeFromText: "資料只提到地名，沒有說明確切位置",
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
  facetMatches: (count: number, chosen: number) =>
    (count ? `${String(count)} 個選項符合` : "沒有符合的選項") +
    `，已選 ${String(chosen)} 個。`,
  searchOptions: (name: string) => `搜尋${name}`,
  selectionLimit: "已達選取上限。請先移除一項。",
  filters: "篩選",
  moreConditions: "更多",
  timeFilter: "時間",
  formatFilter: "格式",
  goToResults: "前往搜尋結果",
  applyFilters: "套用並搜尋",
  finishFilter: "請先套用或取消目前的篩選變更。",
  relaxHint: "放寬條件再試：",
  removalExample: (label: string) => `除了「${label}」都符合：`,
  topicOnly: (topic: string) => `移除所有條件，只搜尋「${topic}」`,
  topicOnlyExample: "例如：",
  matchingDatasets: (count: number) => `${String(count)} 筆資料集`,
  matchingWithout: (label: string, count: number, topic: string) =>
    `移除「${label}」後，有 ${String(count)} 筆資料集提到「${topic}」`,
  withoutFilter: (label: string, count: number, topic: string) =>
    `移除「${label}」後，會多出 ${String(count)} 筆「${topic}」資料集`,
  rephraseHint: "換個說法再試：",
  editQuery: "調整搜尋文字",
  removeQuotes: "移除引號",
  ...choices.zh,
  adjustFilters: "調整搜尋條件",
  appliedFilters: "這次的搜尋條件",
  searchWords: "搜尋詞",
  searchedWords: (words: string, translation: string) =>
    `搜尋了「${words}」和「${translation}」`,
  yourWords: "你用的詞",
  translation: "翻譯",
  translationUnavailable:
    "這次無法翻譯你的搜尋詞，可能漏掉以另一種語言描述的資料。",
  alsoLookedFor: "也搜尋了",
  searchPreferredPlace: "優先地點",
  missingPhrase: (phrase: string) =>
    `沒有資料集的標題或說明含有完整詞組「${phrase}」。`,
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
  choosePlace: (place: string) => `選擇${place}並重新搜尋`,
  pickPlace: (name: string) => `你指的是哪個「${name}」？`,
  modifyCondition: (label: string) => `修改條件：${label}`,
  removeCondition: (label: string) => `移除條件：${label}`,
  appliedCount: (count: number) => `已套用 ${count} 項`,
  addCondition: (name: string) => `新增${name}條件`,
  removeRelaxedCondition: (label: string) => `移除 ${label} 條件`,
  noFacetOptions: "目前沒有符合的選項。",
  allFormatsSelected: "可用格式已選完。",
  filterBudget: "選取的條件太多，請移除幾項。",
  anyYear: "不限年份",
  resultCountGeneral: (() => "筆搜尋結果") as ResultSuffix,
  resultCountRelevant: (() => "筆較相關") as ResultSuffix,
  resultCountConfirmed: (() => "筆確認符合") as ResultSuffix,
  resultWithMore: (
    label: string,
    count: number,
    hasPrimary: boolean,
    unconfirmed: number,
    overlap = 0,
  ) =>
    unconfirmed
      ? `${label}，另有 ${foldedGroups(unconfirmed, count, overlap)}`
      : hasPrimary
        ? `${label}，另有 ${String(count)} 筆可能相關`
        : `${label}。展開清單可以查看 ${String(count)} 筆可能相關的資料`,
  uncertainEmpty: (count?: number) =>
    `沒有確認符合條件的資料集，但${count ? `有 ${String(count)} 筆` : "有些資料集"}可能符合。`,
  noFilteredResults: "這組條件沒有找到資料。",
  tryRemovingFilter: "這組條件沒有找到資料。可以放寬條件再試。",
  noHelpfulRemoval: "這組條件沒有找到資料。你可以換個搜尋詞再試。",
  fileBrowseVerificationUnavailable: "暫時無法完成目錄查核，請稍後再試。",
  noResults: "沒有找到資料。可以換個關鍵字再試。",
  incompleteSearch:
    "這次搜尋有一部分沒有完成，可能還有符合的資料。請再試一次。",
  noKeywordResults: "這次只能比對你輸入的字詞，沒有找到資料。請稍後再試一次。",
  identityChanged: "瀏覽器的使用資格已更新，請開始新搜尋。",
  resetUnconfirmed: "無法確認網站是否已刪除上一次的搜尋。",
  traceResetUnconfirmed: "目前無法確認是否已停止記錄或刪除紀錄。請重試撤回。",
  traceWithdrawalUnconfirmed: "目前無法確認是否已撤回。請重試撤回後再搜尋。",
  turnLimit: `這次搜尋已達 ${String(limits.searchQuestions)} 次提問的上限，請開始新搜尋。`,
  stoppedSent: "已停止等待。你的問題可能已送達伺服器。",
  checkReply: "查看搜尋結果",
  stoppedUnsent: "已停止等待。",
  previousSearchExpired: "先前的搜尋已到期，可以重新送出保留的問題。",
  sessionExpired: "本次搜尋已到期，請開始新搜尋。",
  turnUnavailable: "搜尋已經開始，但沒有完成。",
  turnNotAdmitted: "網站沒有收到你的問題，請再送出一次。",
  replyUnknown: "無法確認網站是否已回覆這個問題。",
  turnResultMissing: "這個問題已經有回覆，但網站沒有保留。",
  overviewBusy: "AI 摘要目前忙碌。",
  overviewUnavailable: "這次沒有 AI 摘要。",
  overviewLost: "重新整理頁面後，無法復原 AI 摘要。",
  overviewFailed: "無法產生 AI 摘要。",
  retryTrackingExhausted: "自動重試已結束。你可以自己再試一次。",
  verificationRetryLater: "無法完成瀏覽器驗證，請稍後再試。",
  entryContractChanged: "網站正在更新，或設定有誤，請過幾分鐘再試。",
  searchOutOfSync: "搜尋已到期或狀態不同步，請開始新搜尋。",
  newSearchQuota: (seconds: number) =>
    "新搜尋的次數已達上限，" +
    retryHint(seconds) +
    `你仍可探索 ${site} 的公開資料。`,
  searchCapacity: "目前開啟的搜尋太多，請稍後再試。",
  requestRefused: "網站無法接受這次搜尋，請重新整理頁面後再試一次。",
  requestTooLarge: "你的問題太長，請縮短後再試一次。",
  requestReference: (code: string) => `（參考編號 ${code}）`,
  searchesRunning: "先前的搜尋還在進行。等其中一個完成後再試一次。",
  rateLimit: (seconds: number) => "短時間內的搜尋太多，" + retryHint(seconds),
  searchBusy: "服務正在處理其他搜尋。這次沒有修改條件，請稍後再送出。",
  busyCatalog: "也可以下載資料集目錄，在自己的電腦上搜尋",
  searchAnywayExpired: "「仍要搜尋」已失效，請重新輸入問題。",
  conditionExpired: "條件已變更或失效，請開始新搜尋。",
  invalidCondition: "無法套用這項條件。請檢查剛才修改的內容，再試一次。",
  invalidTimezone: "網站無法辨識瀏覽器的時區。請檢查裝置的時區設定，再試一次。",
  invalidQuery: "無法讀取這個問題，請修改後再試。",
  invisibleCharacters:
    "你的問題含有看不見的字元，可能是貼上文字時帶進來的。請直接輸入問題，再試一次。",
  sessionStoreUnavailable:
    "搜尋對話暫時無法確認。請在服務恢復後開始新搜尋。原有對話暫時保留。",
  followUpUnavailable: "無法更新這次搜尋，畫面上仍是先前的結果。",
  searchUnavailable: "暫時無法完成搜尋，請稍後再試。",
  unreadableReply: "無法讀取回覆，請開始新搜尋。",
  searchDisconnected:
    "連線中斷，無法確認這次搜尋是否完成。請開始新搜尋，以免沿用錯誤的條件。",
  maintenance: "搜尋服務暫時無法使用，請稍後再試。",
  maintenanceUntil: (time: string) => `搜尋服務維護中，預計 ${time} 恢復。`,
  guestQuota: (hourly: boolean) =>
    `${hourly ? "本小時" : "目前時段"}的搜尋次數已用完，`,
  networkQuota:
    "你所在網路共用的搜尋次數已用完，同一網路（例如同一學校或公司）的訪客共用這個額度。",
  siteQuota: "目前全站的搜尋次數已用完，所有訪客共用這個上限。",
  retryHint,
  processStep: "資料如何製作",
  summarySources: {
    remarks: "摘自資料集備註：",
    resource_description: "摘自資源說明：",
    archived_extract: "摘自檔案內容：",
    resource_name: "摘自檔案名稱：",
  },
  traceRetention: (period: string) =>
    `紀錄最多保存 ${period}，期間內可以要求刪除。`,
  traceId: (id: string) => `紀錄編號 ${id}`,
  traceConsent: "我已了解，並同意提供這次搜尋的紀錄",
  traceReady: "你已同意提供這次搜尋的紀錄。",
  traceQueued: "這次提問的紀錄正在等待保存。",
  traceCaptured: "先前提問的紀錄已保存。",
  traceDisabled: "這次搜尋沒有提供紀錄。",
  traceRevoked: "已停止提供紀錄。",
  traceSaveFailed: "有些紀錄沒能保存。搜尋結果不受影響。",
  traceVisitorLimit: `同一個網路每 ${String(limits.sharingHours)} 小時只能提供一次搜尋的紀錄，目前已達上限。搜尋會繼續，但這次無法提供紀錄。`,
  traceNotStarted: "目前無法提供搜尋紀錄。搜尋會繼續，但這次無法提供紀錄。",
  traceDeletionComplete: "已停止提供紀錄。已保存的紀錄已刪除。",
  traceDeletionPending: "已停止提供紀錄。紀錄還在等候刪除，可稍後查看進度。",
  traceDeletionPendingContact:
    "已停止提供紀錄。紀錄還在等候刪除，請聯絡維護者確認。",
  traceDeletionRetry: "已停止提供紀錄。目前無法完成刪除，請再試一次。",
  traceDeletionContact:
    "已停止提供紀錄。目前無法確認是否已刪除，請聯絡維護者。",
  traceNeedsAttention: "紀錄需要處理",
  traceSharingOn: "已同意提供紀錄",
  traceSharingSelected: "已勾選提供紀錄",
  traceStatus: "查看紀錄狀態",
  helpImprove: "協助改進搜尋",
  traceSummary: (operator?: string) =>
    withNames`勾選後，${operator ?? "本站維護者"} 會另外保存這次搜尋的提問和網站的處理過程，用來改進搜尋。`,
  traceWarning: "提問會以原文保存，請勿輸入密碼或其他機密資料。",
  traceClose: "關閉",
  traceFullDetails: "詳見資料與隱私",
  traceUnavailable: "目前無法提供搜尋紀錄。",
  traceDeletionContactMissing:
    "網站尚未設定聯絡信箱，因此目前無法提供搜尋紀錄。",
  traceDidNotStart: "這次無法提供紀錄。",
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
  mapVisibleTooLarge: (max: number) =>
    `目前顯示的範圍太大，每邊最長 ${String(max)}°。請放大地圖再試一次。`,
  mapCancelDraw: "取消框選",
  mapDraw: "框選範圍",
  useVisibleArea: "使用目前顯示的範圍",
  mapUnavailable: "地圖無法載入。仍可選縣市或輸入座標。",
  mapDrawHint: "在地圖上從一角拖曳至對角。",
  homeLink: `${siteTitle} 首頁`,
  backToSearch: "返回搜尋",
  pageTopics: "本頁主題",
  helpPage: (facts: Omit<HelpFacts, "site">) =>
    helpPage(help, { site, ...facts }),
  privacyTitle: "資料與隱私",
  queryLength: (max: number) => `每次請輸入 ${max} 個字以內。`,
  turnComplete: (text: string) => `搜尋已完成。${text}`,
  turnFound: (label: string) => `找到 ${label}。`,
  turnConditionsUnapplied: (text: string) => `${text} 新條件尚未套用。`,
  searchAnyway: (query: string) => `仍要搜尋「${query}」`,
  earlierSearchQuestion: (topic: string) =>
    `這個問題看起來是指先前的搜尋「${topic}」。請先回到那次搜尋，再問一次。如果你指的是目前的清單，請在問題中加上「這一頁的」。`,
  viewPrevious: "查看上一次的結果",
  viewNext: "查看下一次的結果",
  undoChange,
  undoChangeLabel: (change: string) => `${undoChange}（${change}）`,
  openCount: "查看符合的資料集",
  openCountButton: "查看符合的資料集（算 1 次提問）",
  restoreSearch,
  restoreSearchLabel: (version: number, description: string) =>
    `${restoreSearch}（第 ${String(version)} 次）：${description}`,
  restoredSearch: (description: string) => `回到先前的搜尋：${description}`,
  earlierSearch: "先前的搜尋",
  resumedSearch: "頁面已重新整理。你可以接著提問，或回到先前的搜尋。",
  reloadUnavailable: "目前無法載入你的搜尋。",
  retryReload: "再試一次",
  startNewSearch: "開始新搜尋",
  searchChanged: "這次搜尋的內容已經變更。請按「再試一次」載入最新的內容。",
  searchUpdated: "已載入這次搜尋的最新內容。",
  replyRecovered: "這是重新整理前的回覆。提問的文字沒有保留。",
  earlierSearchUnavailable: "這次搜尋已不再保留，請重新輸入。",
  unchangedWithHistory: `這則訊息沒有改變搜尋。若要套用先前的條件，請按旁邊的「${restoreSearch}」。`,
  previousResults: (label: string) => `先前的結果（${label}）`,
  fillExample: (label: string) => `${label}：填入搜尋範例`,
  literal: {
    label: "搜尋資料集的標題和說明",
    resumedSearch: "你可以回到先前的搜尋。",
    siteDescription: `搜尋 ${site} 的資料集。`,
    linkCopied: "已複製連結，內容包含你搜尋的文字。",
    examples: ["水質"],
  },
  searchExamples: [
    "颱風路徑",
    "2024 年臺北市的河川水質，只要 CSV",
    "有幾筆水質資料？",
  ],
  newSearch: "＋ 新搜尋",
  explorePrefix: "探索 ",
  help: "使用說明",
  homeSubtitle: `用一句話搜尋 ${site} 的研究資料`,
  resultsUpdated: "已更新結果清單",
  moreResultsLoaded: "已載入更多結果",
  yourSearch: "你的搜尋",
  stoppedWaiting: "已停止等待",
  editQuestion: "修改你的問題",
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
  retrySearch,
  areaFilter: "地區",
  mapLoading: "載入地圖…",
  selectMapAreaClear: "清除地區",
  withoutArea: "搜尋時不限制這個範圍",
  restoreArea: "恢復範圍",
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
  firstColumnsQuestion: "第一筆資料有哪些欄位？",
  editPreviousQuestion: "編輯上一個問題",
  editDraft: "編輯草稿",
  searchPlaceholder: "想研究什麼？",
  composerRegion: "資料集搜尋",
  composerInput: "搜尋或追問",
  skipSearch: "跳到搜尋框",
  composerSubmit: "送出搜尋",
  exploreNewTab: `探索 ${site}（另開新視窗）`,
  conversationRegion: "本次搜尋對話",
  searchExamplesRegion: "搜尋範例",
  languageTarget: "English",
  languageSwitch: "切換為英文",
  languageLoadFailed: "無法載入英文介面，請再試一次。",
  siteDescription: `${siteTitle}：從一句話開始，透過搜尋與追問探索資料集。`,
  cancel: "取消",
  accessChecking: "正在確認使用狀態…",
  accessWillSend: "確認完成後，會自動送出你的問題。",
  accessNotSent: "你的問題還沒送出。",
  accessUnavailable: "暫時無法確認使用狀態，請稍後再試。",
  accessRecheck: "重新確認",
  verifying: "正在驗證瀏覽器…",
  verificationDraftUnavailable: "無法暫存這次的查詢，驗證後請重新輸入",
  verificationContinue: "繼續驗證",
  verificationConditionsUnchanged: "條件維持原樣，剛才的變更沒有套用。",
  verificationInterrupted: "請重新完成瀏覽器驗證，才能開始新搜尋。",
  verificationFailed:
    "無法完成瀏覽器驗證。請確認瀏覽器允許 cookie 與 JavaScript，再重新驗證。",
  verificationRetry: "重新驗證",
  siteNotice: "網站公告",
  noticeScheduled: "預定維護",
  noticeDegraded: "部分功能暫停",
  noticeMore: "更多",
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
  progressDraft: "等待時可以先寫下一個問題。",
  progressKeepQuestion: "你可以停止等待，問題會保留下來。",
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
  boxChange: (label: string, bounds: string) => `${label}（${bounds}）`,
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
