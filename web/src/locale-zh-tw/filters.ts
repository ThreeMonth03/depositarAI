import choices from "../generated/choices";

/** Latin letters and numbers have a space before them. */
const spaced = (text: string) => (/^\w/.test(text) ? ` ${text}` : text);

/** 「已加上 CSV」, but 「已加上：不含 ZIP」, which is no name. */
const named = (label: string) =>
  /不含|排除|列有/.test(label) ? `：${label}` : spaced(label);

export const filters = {
  newFiltersPending: "新條件尚未套用。",
  noNewFilters: "這次沒有套用新條件。",
  conditionsUnknown: "無法確認這次套用了哪些條件",
  lunarDate: "農曆日期",
  onlyFilterUnavailable:
    "目前無法套用這項條件，因此沒有顯示任何結果。請再試一次。",
  filterNotice: (label: string, explanation: string) =>
    `${label}。${explanation}`,
  widerResults: "清單可能包含其他地區的資料。",
  filtersOmitted: (label: string) => `未套用：${label}`,
  keptConditions: (label: string) => `目前保留：${label}`,
  conditionsAdded: (label: string) => `已加上${named(label)}。`,
  conditionsRemoved: (label: string) => `已移除${named(label)}。`,
  conditionsKept: (label: string) => `其他條件不變：${label}。`,
  conditionsUnchanged: (label: string) => `條件沒有變：${label}`,
  andMore: (label: string, count: number) =>
    `${label}，另有 ${String(count)} 項`,
  searchedAsText: (text: string) => `${text}（只作文字搜尋）`,
  lunarQuery: (text: string) => `農曆日期只作文字搜尋：${text}`,
  noConditionEvidence: (count: number) =>
    `比對的 ${String(count)} 筆資料都缺少足夠資訊。`,
  needConfirmation: (label: string) => `待確認：${label}。`,
  conditionReason: (label: string) => `原因：${label}。`,
  conditionsNotConfirmed: "條件無法確認",
  areaNotConfirmed: "無法確認是否涵蓋這個範圍",
  calendarDate: (value: string) => {
    const [year, month, day] = value.split("-");
    return `${year} 年${month ? ` ${String(Number(month))} 月` : ""}${day ? ` ${String(Number(day))} 日` : ""}`;
  },
  anyTime: "不限時間",
  coverageMissingStart: (end: string) => `（未註明起始）至 ${end}`,
  coverageMissingEnd: (start: string) => `${start}起（未註明結束）`,
  endsBy: (date: string) => `截至 ${date}`,
  startsFrom: (date: string) => `${date}起`,
  yearRange: (a: string, b: string) => `${a}～${b} 年`,
  dateRange: (a: string, b: string) => `${a}～${b}`,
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
    `座標 ${String(lon)}, ${String(lat)} 周圍 ${String(km)} 公里`,
  searchLimit: (radius: string) => `${radius}（搜尋上限）`,
  preferredPlace: (place: string) => `${place}優先`,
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
    absent: "資料沒有標示時間",
    invalid: "標示的時間無法判讀",
    partial: "只標示了開始或結束的時間",
    complete: "標示的時間不夠精確",
  },
  checkConditions: (names: string[]) => `${names.join("與")}待確認`,
  someConditionsUnknown: "部分條件待確認",
  timeTitleOnly: "只有標題寫了年份",
  yearsOutsidePeriod: (years: string[]) =>
    `檔名標示 ${years.join("、")} 年，但資料期間不含${years.length === 1 ? "這一年" : "這些年份"}`,
  placeMissing: "資料沒有標示可確認的地區",
  placeFromText: "資料只提到地名，沒有說明確切位置",
  someFormatsMissing: "有檔案無法判定格式",
  someExtensionsMissing: "有檔案無法判定副檔名",
  conditionMissing: (name: string) => `資料沒有標示${name}`,
  incompleteMetadata: "資料的說明不完整，無法確認是否符合所有條件",
  goalCoverage: (label: string, open: boolean) =>
    `涵蓋${/^[0-9]/.test(label) ? " " : ""}${label}${open ? "的期間" : ""}`,
  unknownTime: (label: string) => `，不能確定有沒有${spaced(label)}的資料`,
  unknownWork: (wanted: string) =>
    `，不能確定是否${wanted.replace("至少列有", "有")}`,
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
  chooseValue: "請至少選一項。",
  chooseYear: "請選起始或結束年份。",
  relaxHint: "放寬條件再試：",
  removalExample: (label: string) => `除了「${label}」都符合：`,
  topicOnly: (topic: string) => `只搜尋「${topic}」`,
  topicOnlyCount: (topic: string, count: number) =>
    `只搜尋「${topic}」：${String(count)} 筆`,
  topicOnlyExample: "例如：",
  matchingWithout: (label: string, count: number) =>
    `移除「${label}」：${String(count)} 筆`,
  withoutFilter: (label: string, count: number) =>
    `移除「${label}」：多 ${String(count)} 筆`,
  editQuery: "換個說法再找",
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
  detailSeparator: "；",
  listSeparator: "、",
  editTime: "修改時間條件",
  addTime: "新增時間條件",
  relaxFilters: "放寬條件",
  filterMode: (name: string) => `${name}條件`,
  selectedOptions: (name: string) => `已選取的${name}`,
  conditionOptions: (name: string, exclude: boolean) =>
    `要${exclude ? "排除" : "包含"}的${name}`,
  facetCount: (count: number) => `${String(count)} 筆`,
  modifyCondition: (label: string) => `修改條件：${label}`,
  removeCondition: (label: string) => `移除條件：${label}`,
  addCondition: (name: string) => `新增${name}條件`,
  removeRelaxedCondition: (label: string) => `移除「${label}」`,
  noFacetOptions: "目前沒有符合的選項。",
  allFormatsSelected: "可用格式已選完。",
  filterBudget: "選取的條件太多，請移除幾項。",
};
