export const datasets = {
  csvExcerpt: "CSV 欄位（節錄）",
  fileExcerpt: "檔案摘錄",
  sourceField: {
    title: "來源：標題",
    description: "來源：描述",
    publisher: "來源：發布者",
    period: "來源：時間",
    place: "來源：地區",
    format: "來源：格式",
    filename: "來源：檔名",
    column: "來源：欄位名稱",
    excerpt: "來源：檔案摘錄",
  },
  columnPosition: (name: string, position: number) =>
    `${name}（第 ${String(position)} 欄）`,
  csvColumns: (n: number) => `共 ${String(n)} 欄`,
  namesShown: (n: number, partial?: boolean) =>
    `${partial ? "只" : ""}顯示 ${String(n)} 個欄名`,
  showColumns: (shown: number, total?: number) =>
    total === undefined
      ? `看 ${String(shown)} 個欄名`
      : shown === total
        ? `看全部 ${String(total)} 欄`
        : `看其中 ${String(shown)} 欄（共 ${String(total)} 欄）`,
  readCsv: "怎麼讀取這個檔案",
  csvSeparators: { ",": "逗號", ";": "分號", "\t": "定位字元" },
  csvSettings: (file: {
    separator: string | null;
    line: number;
    heading: string;
    position?: number;
    big5: boolean;
    tentative: boolean;
  }) => {
    const { separator, line, heading, position, big5, tentative } = file;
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
  matchingColumn: "符合的欄位：",
  matchingColumns: (names: string[]) => `符合的欄位：${names.join("、")}`,
  fittingFile: "符合的檔案：",
  fittingColumns: (names: string[]) => `，欄位：${names.join("、")}`,
  columnNames: "欄位名稱：",
  noLicence: "沒有標示授權",
  publisherPage: "發布者的頁面",
  publisherPageOf: (name: string) => `發布者的頁面：${name}`,
  ownLicence: (text: string) => `授權：${text}`,
  fileCount: (count: number) => `${String(count)}\u00a0個檔案`,
  resultFiles: "檔案",
  datasetInfo: "資料集資訊",
  comparison: {
    add: "加入比較",
    remove: "移出比較",
    count: (count: number) => `已選 ${String(count)} 筆，最多 3 筆`,
    more: "再加入一筆就能比較",
    full: "最多比較 3 筆",
    view: (count: number) => `比較這 ${String(count)} 筆`,
    title: "比較資料集",
    back: "回到搜尋結果",
    unknown: "未知",
    different: (fields: string) => `不同：${fields}。`,
    incomplete: (fields: string) => `資料不全：${fields}。`,
    allSame: "顯示的資料都相同。",
    period: "時間",
    sharedPeriod: "共同期間",
    commonDays: { label: "共同日期", none: "沒有共同日期" },
    commonMonths: { label: "共同月份", none: "沒有共同月份" },
    commonYears: { label: "共同年份", none: "沒有共同年份" },
    missingPeriod: (names: string) => `無法確認時間：${names}`,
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
  unlinkedFiles: "沒有連結的檔案",
  unnamedFile: "未命名檔案",
  descriptionCheck: "完整度說明",
  descriptionCheckOf: (title: string) => `完整度說明：${title}（另開新視窗）`,
  fileVersion: (date: string) => `檔案版本 ${date}`,
  checkedDetail: "顯示我們讀到的檔案內容",
  cardDetails: "詳細資料",
  labelled: (label: string, text: string) => `${label}：${text}`,
  withNote: (text: string, note: string) => `${text}（${note}）`,
  yearsInNames: "檔名年份",
  namesMention: (years: string) => `檔名提到 ${years} 年`,
  inferredLanguage: (label: string) => `${label}（推測）`,
  duplicates: (count: number) => `另有 ${String(count)} 筆相同資料`,
  openFileSource: "查看檔案來源",
  viewDataset: "查看資料集",
  untitledDataset: "未命名資料集",
  timeRelation: {
    covers: "涵蓋你選的期間",
    inside: "在你選的期間內",
    partial: "部分重疊",
  },
  formatReason: {
    archive: (format: string, declared: string) =>
      `${format} 壓縮檔，目錄標示 ${declared}`,
    conflict: (format: string, declared: string) =>
      `資料集目錄標示 ${declared}，從連結的副檔名看來是 ${format}`,
    read: (format: string) => `已讀出 ${format} 內容`,
  },
  areaMore: (first: string[], total: number) =>
    `${first.join("、")}等 ${String(total)} 處`,
  mappedArea: "有地理範圍",
  showCoverage: "在地圖上看",
  countiesTouched: "涵蓋的縣市",
  coverageUnavailable: "地圖無法載入。",
  placeRelation: {
    town: "與指定地區重疊",
    nearby: "在指定地區附近",
    county_only: "只知道縣市",
    outside: "在指定地區以外",
  },
  areaSource: {
    files: "取自檔案中的座標",
    text: "取自標題、說明或標籤",
  },
  fromTitle: "取自標題",
  inferredSuffix: (names: string[]) =>
    names.length ? `（含推測：${names.join("、")}）` : "（含推測）",
  processStep: "資料如何製作",
  summarySources: {
    remarks: "摘自資料集備註：",
    resource_description: "摘自資源說明：",
    archived_extract: "摘自檔案內容：",
  },
  namesOfFiles: "檔案：",
  fromFile: (name: string) => `${name} 的說明：`,
};
