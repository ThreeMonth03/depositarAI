# 技術參考

一般使用、部署與開發從[指南](guide/index.md)開始。以下內容供開發與維護人員
深入調整元件；每項操作與契約只有一個主要說明位置。

## 部署與資料管理

| 主題 | 文件 |
|---|---|
| 產品設定與 CLI | [產品生命週期](development/PRODUCT_LIFECYCLE.md) |
| Docker 與網站設定 | [部署目錄](../deploy/README.md)、[網站設定](SEARCH_WEBSITE.md) |
| 辦公室 HTTPS | [VM 邊緣入口](guide/operations.md#office-edge-tls) |
| 模型與檢索服務 | [私有 runtime](development/PRIVATE_RUNTIME.md) |
| 共用模型的開發候選 | [共用後端](development/SHARED_BACKEND.md) |
| 既有前端監控收據 | [告警判讀](development/FRONTEND_MONITORING.md) |
| Catalog 重用與 metadata 比較 | [Catalog cache](development/CATALOG_CACHE.md)、[Sync 與候選索引](development/PRODUCT_LIFECYCLE.md#metadata-與候選索引) |
| 資料新鮮度、撤下與定期檢查 | [資料新鮮度與撤下](development/DATA_FRESHNESS.md) |
| CSV／PDF 離線擷取與快取 | [資源摘要](development/RESOURCE_PROFILES.md) |
| Agent 共用單機工作排程 | [私有工作佇列](development/JOB_QUEUE.md) |
| 向量續跑與失敗恢復 | [Catalog 建置](development/VECTOR_PASSES.md) |
| 產品包及來源交接 | [Product restore](development/PRODUCT_RESTORE.md)、[Source package](development/SOURCE_PACKAGE.md) |
| 模型與索引保存 | [儲存及復原](MODEL_STORAGE_AND_RECOVERY.md) |
| 訪客驗證與公眾入口 | [Public access](development/PUBLIC_ACCESS.md) |
| 搜尋容量、排隊與壓力測試 | [搜尋容量](development/SEARCH_CAPACITY.md) |

## API 與程式維護

| 主題 | 文件 |
|---|---|
| 私有搜尋 HTTP 契約 | [Conversation API](API.md) |
| 對話搜尋的解析、核對及寫回 | [規劃規則](development/CONVERSATION_PLANNING.md) |
| 搜尋條件回歸與結果檢查 | [搜尋品質檢查](development/SEARCH_QUALITY.md) |
| 自願提供搜尋測試紀錄與私有維護 | [搜尋測試紀錄](development/SEARCH_TRACES.md) |
| Browser session 與 BFF | [Search website](SEARCH_WEBSITE.md) |
| 程式責任與依賴方向 | [Search](../search/README.md)、[API](../search/api/README.md)、[Catalog](../search/catalog/README.md)、[Operations](../search/operations/README.md) |
| 搜尋與回饋事件 | [事件欄位及設定](development/app-events.md) |
| 共用模組與封裝 | [模組邊界](development/SOURCE_REFACTOR.md)、[目錄規範](development/REPOSITORY_LAYOUT.md) |
| 程式及文件寫法 | [STYLE.md](../STYLE.md) |
| CI 操作與耗時排查 | [CI performance](development/CI_PERFORMANCE.md) |

## 產品行為與設計

| 主題 | 文件 |
|---|---|
| 介面與視覺 | [互動設計](SEARCH_WEBSITE_UX.md)、[品牌](SEARCH_WEBSITE_BRANDING.md) |
| 日期與曆法 | [紀年規則](SEARCH_WEBSITE_CALENDAR.md)、[相對時間](SEARCH_RELATIVE_TIME.md)、[農曆文字搜尋](SEARCH_LUNAR_TEXT_SEARCH.md) |

現行取捨與限制寫在對應契約或架構頁。舊實作、實驗與量測歷程透過 Git／PR
查閱，不另外保留一套部署或實驗入口。
