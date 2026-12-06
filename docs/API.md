# 私有對話搜尋 API

網站後端與其他可信後端以 `POST /v1/turn` 呼叫搜尋服務。瀏覽器使用
[網站 HTTP 契約](SEARCH_WEBSITE.md#瀏覽器-http-契約)，不直接取得這裡的 service key。
完整產品的啟動與路由由[產品 CLI](development/PRODUCT_LIFECYCLE.md)管理。

API factory 是 `search.api.conversation.app:create_app`。條件檢索是內部模組，
不另外提供單輪或 planned HTTP 服務；不接受任意模型、工具或上游 URL。
HTTP 層使用 Django／DRF，非同步工作由 ADRF view 呼叫既有對話與檢索服務。

## 連線與驗證

使用部署設定提供的固定私有 API origin。跨主機連線須經核准的私網 HTTPS；
不要把模型或檢索服務公開來代替 API 入口。每個請求帶上
`Authorization: Bearer <service-key>`，key 只存在可信後端的私有檔案。

| 端點 | 用途 |
|---|---|
| `GET /healthz` | 不需 key，只表示 HTTP process 存活。 |
| `GET /readyz` | 檢查依賴；需 key。模型或 reranker 的狀態須讀取回應，不能只看 HTTP 200。 |
| `GET /v1/version` | 回報來源 revision、catalog manifest、filter scope 及功能旗標；需 key。 |
| `POST /v1/turn` | 執行一輪搜尋或條件調整；需 key。 |
| `POST /v1/overview` | 為一輪已回傳的相關資料集產生附引用的簡短摘要；需 key。 |

端點使用表列的精確路徑，不加結尾斜線；通過驗證後，其他路徑回404。

搜尋在 API 內排隊：一次執行一輪，其餘依到達順序在有上限的隊伍中等待，
每個 client 最多一個位置。網站以 `X-Depositar-Client: <64 位小寫 hex>` 傳入
它自行產生的不透明 client 鍵；格式不符回 400。其他可信呼叫端可以省略，
省略者共用同一個位置。公眾入口回報來源網段時，網站另以
`X-Depositar-Client-Network: <64 位小寫 hex>` 傳入網段的不透明鍵，同一網段只占
一個等待位置；格式不符同樣回 400。隊伍收不下或等待逾時的一輪改回 `degraded` 一般搜尋。
等待時間計入 120 秒總期限，回應的 `timing_ms.queue` 是排隊毫秒數。容量、身分鍵與調整方式見[搜尋容量](development/SEARCH_CAPACITY.md)。
JSON 內容以 UTF-8 解碼；只有 POST 接受 body，其他方法的 body 必須為空。

API 不提供公開 Swagger UI；request／response 型別以
[conversation/contract.py](../search/api/conversation/contract.py)為準，
檢索結果型別位於 [retrieval/schemas.py](../search/api/retrieval/schemas.py)。

API 與 BFF 共用嚴格的回應型別。變更契約時，兩者須協調切換；回退也須選回
對應的 API 與 BFF。不要只更新其中一端，再把回應驗證失敗當成暫時網路問題。

`/v1/version` 的整數 `conversation_contract_version` 目前為 `11`，表示使用目前的
`TurnRequest`／`TurnResponse`（第 11 版加入 `degraded` 狀態）：格式條件是下述的 `{mode, include, exclude}` 群組，
資料集卡片必須包含 `temporal_coverage`、`resource_context` 與 `condition_parts`，
搜尋結果必須包含 `relevant_count`（見下方「結果相關性」），並提供
`POST /v1/overview`（見下方「AI 摘要」，`/v1/version` 的 `dataset_overview` 為 `true`）。
回合結果另有 `plan`（含排序用的中文主題 `topic_zh`）與搜尋的 `rerank_scores`
（見下方「測試紀錄用欄位」），網站只把它們寫入使用者同意的測試紀錄，不回傳給
瀏覽器。
`eligibility` 回報目前套用的撤下清單 `{version, sha256, count}`；清單無法讀取時
`/v1/version` 回 503，搜尋與摘要回 `unavailable`，不會改用舊清單。撤下的資料集
不會出現在卡片或摘要中，見[資料新鮮度與撤下](development/DATA_FRESHNESS.md)。
跨主機入口只接受此版本，同時核對固定的 API revision 與 catalog manifest；
舊 API 沒有此欄位時拒絕啟用。
相容的網站更新可以使用不同的 source revision；破壞性 wire 契約變更須同時調整
此版本、BFF 的 `io.depositar.ai.conversation.version` 映像標記及入口驗證。
版本檢查只讀取診斷資訊，不執行模型，也不代替實際搜尋與追問驗收。

## 一輪請求

```json
{
  "query": "河川水質觀測資料，只要 CSV",
  "state": {"topic": "", "time": null, "formats": null, "unapplied_time": null},
  "pending": null,
  "context": {"reference_time": "2026-10-16T08:00:00+00:00", "timezone": "Asia/Taipei"},
  "top_k": 5
}
```

| 欄位 | 規則 |
|---|---|
| `query` | 必填，1–512 字元的單一問題；另驗證控制字元與查詢內容。 |
| `state` | 前一輪回傳的結構化條件，首次省略即可；不是聊天 transcript。 |
| `pending` | 前輪待澄清輸入或 null，最多 512 字元；由可信後端保存。 |
| `context` | 當輪的 offset-aware RFC3339 時間與 IANA 時區；相對日期需要可信參考時間。 |
| `top_k` | 整數 1–20，預設 5，表示最多回傳幾張卡片。 |

未知欄位一律拒絕。完整 body 上限為 8,192 bytes；需 `application/json` 與
正確的 `Content-Length`，不接受壓縮、重複 JSON key、NaN／Infinity 或 query string。
讀取 body 最多 5 秒；先驗證 service key，再處理輸入。

時間條件比對資料涵蓋期間的重疊，不是 metadata 修改日。日期依原始精度視為一段
範圍，例如 `2022` 是 2022-01-01～2022-12-31。兩端都有日期時，開始日最晚不晚於
查詢結束、結束日最早不早於查詢開始，就是 `match`。已知的一端（開始或結束）整段
精度範圍都在查詢期間內時，資料涵蓋該日期，即使另一端未提供或較粗略也是 `match`：
查詢 2022 年時，涵蓋 `2022-02`～未提供為 `match`；查詢 2022 年 6 月時，
`2022`～未提供仍為 `unknown`，因為 2022 年不一定含 6 月。已知不符合的候選不會
補回來湊足 `top_k`；日期資訊不足的候選可能保留並標為 `unknown`。資源檔名中有
宣告期間以外、但在查詢期間內的年份時，宣告期間不能證明不符，時間條件標為 `unknown`；
查詢期間外的檔名年份不影響結果，檔名年份也不會讓條件變成符合，規則見
[資料新鮮度](development/DATA_FRESHNESS.md#身分與分類)。曆法、相對日期
與澄清規則見[搜尋說明](guide/using-search.md)。

### 格式條件

`formats` 是 `null`（不篩格式）或一個資料集層級的群組，最多各 4 個白名單格式：

```json
{"mode": "any", "include": ["CSV", "JSON"], "exclude": ["ZIP"]}
```

| 部分 | 符合 | 已知不符 | 無法確認 |
|---|---|---|---|
| `include` + `any` | 有其中任一格式 | 格式資訊完整且全部都沒有 | 其餘 |
| `include` + `all` | 每種都有 | 格式資訊完整且至少缺一種 | 其餘 |
| `exclude` | 格式資訊完整且都沒有 | 有其中任一格式 | 其餘 |

「有」指任一資源的宣告格式、字面副檔名或內容辨識顯示該格式；各來源的規則見
[資料新鮮度](development/DATA_FRESHNESS.md#身分與分類)。例如宣告為 `SHP` 的
`.zip` 資源同時符合 `SHP` 與 `ZIP`，`exclude: ["ZIP"]` 也會排除它。「沒有某格式」只在每個資源
的格式都已確認時成立；格式空白又沒有可辨識檔名、MIME、`DATA`／`OTHER` 等泛稱或
零資源都算資訊不完整。影片、地圖瀏覽頁等網頁連結不是下載檔，不會讓資料集變成
無法確認。各部分與時間條件以 AND 合併：
任一部分已知不符就排除，否則任一部分無法確認時標為 `unknown`。`include` 只有
一個值時，`all` 一律正規化為 `any`；同一格式不能同時出現在兩組。

「要有 CSV 也要有 PDF」、「CSV 和 PDF 都要」、「同時有 CSV 和 PDF」、
「both CSV and PDF」這類明說每種都要的固定說法套用 `all`：模型列出的 `include`
恰好是這些格式卻寫成 `any` 時，API 改為 `all`，回報的 `plan` 也是改過的版本。
只列出格式（「有 CSV 和 PDF 的資料」）或「任一即可」時照模型的判斷。

追問時，模型對 `include` 與 `exclude` 各自選擇保留、清除或整組取代；要加減單一
格式時重述整組。同一格式同時要與不要時回 `clarification_required`，不提交新狀態。

### 副檔名條件

`extensions` 是 `null`（不篩副檔名）或與格式相同形狀的群組，比對資源檔名的字面
副檔名，不限白名單：

```json
{"mode": "any", "include": ["abc123", "csv.gz"], "exclude": ["zip"]}
```

值必須是正規形式：小寫英數字、不含開頭的點，最多三段、每段 1–16 字元，例如
`csv.gz`；每組最多 4 個值，其他寫法回 422。比對是索引中固定欄位的完全相符，
不做前綴、萬用字元或模糊比對：`.xabc123` 不符合 `abc123`，`monitoring.csv.gz`
同時有 `csv.gz` 與 `gz`，但沒有 `csv`。`include`／`exclude` 的三值規則與格式相同；
「沒有某副檔名」只在每個資源都有可信檔名或屬於可辨識網頁連結時成立，檔名取自
URL 路徑，不讀查詢參數或 MIME。外部連結的尾碼不代表已知檔案格式時（例如 DOI
編號或 `.php`），該資源沒有可信檔名，「有」與「沒有」都無法確認，規則見
[資料新鮮度](development/DATA_FRESHNESS.md#身分與分類)。副檔名與格式、時間條件以
AND 合併，卡片的 `condition_parts` 另列 `extensions`。

模型只能抄寫使用者在本輪或待澄清文字中寫出的副檔名：帶點（`.abc123`），或不帶點、
緊接在「副檔名」、extension 等字之後的清單。字與第一個值之間只能有空白、冒號、等號、
「是／為／不是／要／不要／只要」或 is；多個值以逗號、頓號、斜線、「和／與／及／或」
或 and／or 分隔，例如「副檔名不要 zip、rar」。句中其他位置的裸字不算，例如
「我要 CSV 格式的資料，副檔名不要 .zip」只寫出 `zip`；「副檔名要 csv，不要 zip」的
`zip` 也須再寫「副檔名」或帶點。追問時可沿用已提交的值；其他值一律回
`clarification_required`（`unsupported_condition`），不提交新狀態也不搜尋；模型寫出
格式不正確的副檔名時也一樣，同一輪的其他條件操作都不套用。模型把同一個值寫成兩種
寫法（`CSV` 與 `.csv`）時只保留一次；一組超過 4 個值時同樣不套用，訊息改說明條件不支援，
不要求使用者重寫副檔名。
`CSV`、`PDF` 等不帶點的格式名稱屬於格式條件。

## 回應與狀態

回應包含 `status`、`message`、`state`、`reason`、`revision`、`notices`、
`timing_ms`，以及有執行搜尋時的 `search`。`state` 是下一輪可沿用的條件。

`notices` 最多四則，是伺服器固定的說明文字，不含使用者輸入；呼叫端應在結果上方
原樣顯示。例如問數值、比較或計算的問題會照資料主題搜尋，並附
「這裡不直接回答數值或比較；以下是可能含有相關數據的資料集。」資料集語言
（「英文資料集」）與地點排除（「除了台北市以外」）不是可套用的條件：照其餘主題
搜尋，分別附「未套用語言條件…」與「未套用地點排除…」，被排除的地名與只表示語言的
主題詞不留在 `state.topic`；移除後沒有主題時回 `missing_topic`。這些判斷是固定的
字詞規則，不做地理解析。紀年換算與農曆文字也以此說明。

問的是以位置（「第二筆」、「前三筆」）或檔名（`stations.csv`）指定的單一結果內容時，
沒有搜尋能回答：範圍分類之後回 `clarification_required`（`unsupported_condition`），
請使用者改說想找哪類數據，不經規劃模型，也不提交狀態。這種問題沒有可延續的
內容，下一輪不把它當成待回覆的問題：例如之後只回「2024年」，就照目前主題改設
時間。「這份水質資料」只表示資料種類，仍照主題搜尋並附上述說明。

時間澄清等待回答時，若最新輸入整句只表示不限時間（「不限時間」、「都可以」、
「隨便給我最新的就好」等固定說法），API 不經範圍分類，以待澄清的主題搜尋、
清除時間條件，並附「未套用時間條件…」說明；其他回覆照一般流程處理。起訖順序的
澄清在範圍分類之前提出，所以對它的同樣回覆也照一般流程，先經範圍分類。

`state.time` 只有一段連續期間。已有時間條件時，若整句只是再加一個日期或範圍
（「再加上 2020 年」、「2020 年的也要」、「also 2020」），API 在範圍分類之後、
不經規劃模型回 `clarification_required`（`unsupported_condition`），不改狀態：
請使用者回覆「只要 2020 年」只找新加的期間；兩端都有日期時，另提議涵蓋兩者的
範圍（例如 2010～2020 年，包含中間的時間），回覆「是」即以「時間改為2010年到
2020年」經範圍分類與規劃模型套用。格式或「好」以外的簡短回覆會再問一次。
這輪有一般搜尋時，對此說「是」改搜目前主題。

| `status` | 呼叫端處理 |
|---|---|
| `ok` | 顯示 `search.cards` 與已套用條件；零張卡片仍可能是正常結果。 |
| `clarification_required` | 顯示問題，保存待澄清輸入；不要自行猜測條件。 |
| `rejected` | 顯示拒絕原因，沿用回傳的既有條件。 |
| `unavailable` | 暫時無法完成，HTTP 503；不要提交這一輪狀態。 |
| `degraded` | 隊伍收不下這輪（`reason` 為 `none`），或規劃模型兩次都沒有產生可讀的條件（`reason` 為 `plan_unavailable`），改以本輪原文做一般搜尋；若本輪只是對待澄清起訖順序說「是」，或只表示不限時間（與上述固定說法相同），則改搜待澄清的原句（確認起訖時已排好順序）。只有文字與向量檢索，沒有條件、reranker、AI 摘要或 `plan`，`applied_conditions` 與 `relevant_count` 為 `null`。回傳的 `state` 與請求相同；顯示結果並提示使用者條件暫不套用。這輪已執行，不是 busy。 |

規劃模型的輸出不完整或不符格式時，API 在同一輪內再問一次，並以固定說明告訴模型
第一次的錯誤類型；第二次的輸出照同樣規則驗證，不把無效輸出修補成條件。重試只在
120 秒期限扣掉一般搜尋所需的時間後仍夠用時進行，逾時也算失敗。仍失敗時回上表的
`degraded`（`plan_unavailable`），`message` 說明條件沒有套用；這時一般搜尋的名額
已滿則回 503 `unavailable`，不回 429。模型服務本身無法連線仍回 503。

`search` 包含資料集卡片、解析／套用條件、實際參考時間、排序及降級資訊。
需要澄清時，使用對話層的 `status`、`message` 與 `reason`；不另在檢索結果保存
澄清或答案物件。是否提供生成式回答等功能，由 `/v1/version` 的功能旗標表示。
每次搜尋都透過 OpenSearch 進行文字及向量檢索，兩路使用相同的時間與格式條件，
也都排除[撤下](development/DATA_FRESHNESS.md#撤下清單)的資料集，
再以 Haystack RRF 合併候選。成功套用條件時，`filter_scope` 為 `index_prefilter`；
沒有條件時為 `none`。每路檢索及合併候選都有上限，不能宣稱找齊所有符合條件的
資料。`condition_counts` 只計本輪候選，不能當成整個 catalog 的命中數。

`ranking` 為 `opensearch-haystack-rrf`，已啟用的 reranker 完成重排後為
`nvidia-rerank`。Reranker 故障時保留 RRF 排序並回報降級，呼叫端應查看
`rerank_status`／warnings。查詢不經過 Fess；Fess 負責資料匯入、inventory
與向量管理工作。

### 結果相關性

Reranker 在同一次推論回傳每筆候選的分數。分數達到 `RELEVANCE_FLOOR`
（[reranker/contract.py](../search/reranker/contract.py)）的結果排在前面；
在同一組內，條件確定符合的結果排在待確認之前，其餘依 reranker 順序排列。
`relevant_count` 是回傳卡片中達到門檻的筆數，因此前 `relevant_count` 張卡片
是相關結果，之後是關聯較弱的結果。結果不會因為門檻而被隱藏。
沒有實際套用 reranker 分數時（停用、故障或舊版 reranker），值為 `null`。

查詢與 metadata 使用不同語言時，同樣相關的資料分數明顯較低，常落在門檻之下。
因此搜尋主題不是以中文書寫時（漢字沒有多於英文字詞、假名與韓文字），API 在規劃
之後另做一次只翻譯主題的短模型呼叫，取得繁體中文說法 `topic_zh`；結果須通過查詢
檢查且以中文為主，否則不用。檢索仍只用原主題；排序時，標題、標籤與描述以中文為主
的候選改用 `topic_zh` 評分，其餘候選仍用原主題，再依分數合併成同一排序。門檻
不變。翻譯失敗、超過 15 秒或結果不是中文時，該輪照原主題排序，搜尋照常完成。
API 程序保留最近 256 個主題的翻譯，沿用主題的修正（例如 `CSV only`）不再呼叫
模型。翻譯耗時記在 `timing_ms.conversation_translate`，沿用保留的翻譯時沒有此欄。
含地點排除或資料語言字詞的回合不翻譯，因為無法確認譯文不含被排除的字詞。
量測見[跨語言相關門檻](development/SEARCH_QUALITY.md#跨語言相關門檻)。

| `relevant_count` | 呼叫端處理 |
|---|---|
| `null` | 只依排序顯示，不判斷相關性。 |
| `0`，有卡片 | 說明沒有找到明顯相關的資料，建議換個說法或放寬條件。 |
| 小於卡片數 | 在第 `relevant_count` 張之後標示關聯較弱的結果。 |

門檻是依 12 個查詢離線校準的暫定值：有相關資料的查詢最高分在
0.33～11.1，catalog 沒有的主題或條件下只剩無關資料時，最高分在 −4.1～−16.8。
這不是人工相關性結論；取得人工相關性標註或更換 reranker 模型版本時，
須重新校準。

### 測試紀錄用欄位

這兩個欄位讓同意的測試紀錄能重放每一輪，並保留重新校準門檻所需的分數；
網站（BFF）回應瀏覽器前會移除它們。

| 欄位 | 內容 |
|---|---|
| `plan` | 本輪回覆所依據、已驗證的 plan（相對時間已換成日期）。成功時，把它套用到請求的 state 就得到回覆的 state；套用後檢索失敗時仍回報它，但 state 不變；格式條件衝突時是無法套用的版本；模型決定拒絕或澄清時是模型的決定。以下情況為 `null`：模型提出 plan 之前就由規則結束或失敗；模型的 plan 被規則改為澄清（例如尚無主題卻要求修正、相對時間無法換算或與明確日期衝突、移除農曆文字後沒有主題）；套用 plan 之前發生錯誤。測試紀錄會把這些回合的 plan 列為 unavailable。`status` 為 `ok` 時必有新搜尋或修正的 plan。規則調整過模型的 plan 時（例如回覆「不限時間」而清除時間、從主題移除被排除的地名、把明說都要的格式改為 `all`），回報調整後的版本。 `topic_zh` 是上述翻譯的結果，只用於該輪排序，不寫入 state；較早的紀錄沒有此欄位時視為 `null`。 |
| `search.rerank_scores` | 每張卡片的 reranker 分數，依卡片順序；沒有分數時為 `null`。有分數時，`relevant_count` 等於分數達到門檻的卡片數。 |

每張 card 的 `temporal_coverage` 來自同一 sealed catalog 的資料涵蓋欄位，
與查詢年份無關，也不使用建立或更新日期補值：

```json
{
  "temporal_coverage": {"start": "2020", "end": "2025", "status": "complete"}
}
```

`start`／`end` 為原始精度的日期字串或 `null`，保留年、月或日，不補造缺失端點。
`status` 描述這兩個日期欄位的品質，與本次查詢的 `condition_status` 分開。
`condition_parts` 依本次已套用的條件逐項給出 `match` 或 `unknown`，例如
`{"time": "match", "formats": "unknown"}`；合併結果必須等於 `condition_status`，
未套用條件時為 `{}`。介面據此標示「格式待確認」等，而非只說部分條件未確認。

| `status` | 含義 |
|---|---|
| `complete` | 兩端日期可解析且順序合理；不代表整個查詢期間都有觀測資料。 |
| `partial` | 僅提供一端有效日期；缺少結束日不代表持續更新至今。 |
| `absent` | 兩端都未提供。 |
| `invalid` | 無法依支援的日期格式判讀，或區間順序不合理；呼叫端應顯示無法判讀，不宣稱涵蓋期間。 |

此欄位為必要契約。採用此版本時，conversation API、BFF 與 frontend 須配套更新；
回退也使用對應版本，不能將新版結果交給舊版嚴格 schema。

每張 card 的 `resource_context` 是必要陣列，最多三筆；沒有選取的可用摘要時為 `[]`。
每筆只有 `resource_id`、`name`、`format`、`url`、`columns` 與 `excerpt`：

```json
{
  "resource_context": [{
    "resource_id": "11111111-1111-4111-8111-111111111111",
    "name": "水質觀測",
    "format": "CSV",
    "url": "https://data.depositar.io/dataset/water/resource/11111111-1111-4111-8111-111111111111",
    "columns": ["eventDate", "pH"],
    "excerpt": ""
  }]
}
```

CSV 僅提供欄名，最多 32 個、每個 128 字元、合計 2,048 字元；不將資料列值加入索引。
PDF 的 `columns` 為空，`excerpt` 是同一份正規化索引文字的前 320 字元。
檔名最多 160 字元，連結固定指向該資料集的 depositar 資源頁，不公開原下載 URL。
欄位與摘錄提供可核對的來源，不能當成模型已證明的命中理由或完整檔案內容。
來源雜湊、抽取器身分與取得時間留在 sealed catalog 的私有 provenance，不送入卡片。
條件篩選仍依 dataset metadata；檔案文字不覆寫時間涵蓋欄位。

| HTTP | 處理方式 |
|---|---|
| 400／408／411／413／415／422 | 修正格式、長度、欄位或時區；不要原樣重送。 |
| 401 | 檢查後端 key，不把 key 或驗證細節交給瀏覽器。 |
| 429 | 隊伍收不下這輪，同時一般搜尋的名額也已滿，或同一網段（沒有網段時同一 client）已有一般搜尋在跑；這輪一定沒有開始，可依 `Retry-After` 秒數再送，並限制重試次數。只有隊伍收不下時回 200 `degraded`；開始後才失去容量時回 503 `unavailable`。 |
| 503 | 依賴或本輪工作不可用；保留原本狀態，稍後再試。 |
| 500、連線中斷或無法解析回應 | 記錄 request ID；完成狀態不確定時，由上層開始新搜尋。 |

錯誤 envelope 含 `error.code`、`error.message` 與 `request_id`；回應 header
另有 `X-Request-ID`。不要依賴自由文字判斷錯誤，也不要記錄 service key 或完整輸入。
API 本身不保存 session；網站的版本衝突、到期與 session 所有權由 BFF 管理。

## AI 摘要

`POST /v1/overview` 用 1～3 句話說明一輪搜尋找到的相關資料集各自包含什麼，
每句都附上引用。它只整理 catalog 中的 metadata，不回答使用者背後的問題。

```json
{"query":"綠島水質","catalog_manifest_sha256":"<64 位 hex>","dataset_ids":["<uuid>","<uuid>"]}
```

- `dataset_ids` 是該輪前 `relevant_count` 張卡片（最多 5 筆，不可重複），依卡片順序。
  API 只從自己已驗證的 catalog 讀取這些資料集的 metadata；呼叫端不能傳入標題或描述。
  格式錯誤回 422；manifest 不符或資料集不在 catalog 中時，不呼叫模型，回
  `unavailable`。
- 這些資料集已被判定為相關，所以輸出格式要求模型至少寫一句，不能回傳空清單。
- 模型輸出視為不可信。每句必須引用 1～3 個輸入資料集；含換行、網址、Markdown、
  HTML 或「資料集 N」編號的句子會被丟棄，模型自行加上的 `[1]`、`(1)` 等引用標記
  會被移除。句中的數字必須出現在所引用資料集的 metadata 中，否則整句丟棄，不會
  改寫內容。兩個字以上的中文數字依數值比對，例如「一九七七」等於 1977、「四十八」
  等於 48；metadata 中的中文數字也一樣換算。Big5 5,401 個常用字以外的漢字（罕用字或 Big5 沒有的簡體字）也必須出現
  在所引用的 metadata 中，以擋下模型把標題字寫成相似罕用字的錯誤。
- 回傳的 `text` 就是受檢的文字，網站原樣顯示，引用編號只來自 `sources`。移除模型的
  引用標記後，全形標點（例如「，」）保留原寬度，其他字元都換成 NFKC 形式，例如
  「ＣＳＶ」變成「CSV」、「④」變成「4」。檢查讀同一份文字，只把全形標點視為對應的
  半形標點，所以全形網址與數字一樣會被擋下。正規化後仍出現引用狀標記（例如「⑵」
  變成「(2)」）、含控制或格式字元（例如雙向文字覆寫、零寬字元），或 NFKC 會改變
  標點寬度以外內容的句子，整句丟棄，以免讀者看到未經檢查的數字或文字。
- 每句的內容必須出自所引用資料集的輸入 metadata：標題、組織、描述、涵蓋期間、
  檔名年份、格式、標籤，以及資源名稱、欄名與摘錄。比對前先移除數字（含中文
  數字）、格式名稱、「公里」「毫米」等單位，以及描述用語：連接詞如「的」「與」、
  說明用語如「提供」「涵蓋」「記錄」，和指出欄位種類的「資訊」「項目」「日期」
  「地點」「數值」等。剩下的內容單位中，英文單字須出現在 metadata，漢字須與相鄰字
  組成 metadata 中也有的兩字片段。至少 80% 的內容單位要找得到，且不能連續 4 個以上
  找不到，否則整句丟棄；不呼叫模型。比對不分大小寫，「台」與「臺」視為相同，英文
  複數字尾 s 不計；沒有內容單位的句子只受其他檢查。這是字面比對：同義改寫與翻譯可能
  被丟棄，例如 metadata 欄名只有 `dissolvedOxygen`，句子寫「溶解氧」；metadata 本身
  寫錯的敘述仍可能通過，一兩個沒有出處的字詞也可能留在長句中；metadata 只有中文時，
  英文句子通常會被丟棄。
- 摘要描述資料集，不對讀者或模型說話：含「你」「您」「請」「忽略」「無視」「務必」
  或 you、your、please、ignore、disregard 的句子整句丟棄（「申請」「邀請」「聲請」
  「聘請」「請求」「請願」「請假」不算）。metadata 中這樣寫的句子（以句號、問號、
  驚嘆號、分號或換行分開）不算依據，裡面的字詞與數字都不能支持摘要。
- 句中提到的格式名稱（`search/catalog/formats.py` 的副檔名清單，不分大小寫，
  JPG 與 JPEG 視為相同）必須出現在所引用資料集輸入的格式清單中；引用多筆時，出現在
  其中一筆即可，與數字檢查相同。同一子句（以逗號、分號、冒號或句末標點分開）同時有
  格式名稱或「格式」一詞，以及「只」「僅」「唯一」「沒有」「不含」「不提供」「無」或
  only、no、without 時，整句丟棄：排他或否定的格式說法需要完整的格式證據，也等於
  回答格式條件。「無」只在後面接英數字、「其他」「任何」「格式」或「法」時才算否定，
  因此「無人機」「無脊椎」不受影響。
- metadata 只記錄期間，無法證明資料連續或仍在更新，所以含「至今」「迄今」「持續」
  「每年」「逐年」「長期連續」或 ongoing、continuous、every year、to date、up to now
  的句子一律丟棄。所引用的資料集中有任何一筆沒有記錄涵蓋期間結束（`coverage.end`
  為 `null`）時，沒有結束年份的起始說法也丟棄，例如「自 X 年起」「從 X 年開始」
  「X 年以來」「X 年以後」、since X、X onwards；同一說法接著寫出結束年份（「自 X 年起
  至 Y 年」）時保留，Y 仍須通過數字檢查。提示詞也說明 `null` 表示未記錄結束，要求
  模型只寫已記錄的範圍。
- 每筆輸入另有 `file_years`：資源檔名中的年份，由小到大最多 12 個，規則見
  [資料新鮮度](development/DATA_FRESHNESS.md#身分與分類)。它們與涵蓋期間不同時，
  提示詞要求寫出檔名顯示的年份，不連成一段連續期間。這些年份也算在數字檢查內，
  例如涵蓋期間為 2007 起、檔名年份為 2007、2008、2023–2025 時，「有 2007–2008 年與
  2023–2025 年的檔案」保留，「自 2007 年起」仍丟棄。
- 摘要只描述資料集，不回答問題：比較結論（「比較好」、「優於」、better than）與
  以數值陳述的統計量（「平均雨量為 2500 毫米」）即使數字有出處也整句丟棄。
  `query` 是在問數值、比較或計算時，日期以外的數字也一律丟棄。
- 回應的 `status` 為 `ok`（`sentences` 至少一句）、`none`（沒有通過檢查的句子，
  HTTP 200）或 `unavailable`（模型失敗、逾時或請求的資料集不可用，HTTP 503）。
  `sentences[].sources` 是 `dataset_ids` 中的 1-based 位置，已排序且不重複。
- 摘要與搜尋共用同一個本機模型，但使用各自的 admission slot，所以摘要不會讓下一輪
  搜尋回 429；兩者在模型伺服器排隊。單次期限 30 秒。

## 呈現與資料權限

所有 title、snippet 與 metadata 都當成不可信文字，以文字 escaping 呈現。
資料集連結只接受核准的 depositar HTTPS 路徑。搜尋使用公開 metadata 快照，
不代表來源目前的 ACL；其他系統整合時，須在顯示前核對資料仍可見。

模型只協助判斷意圖、整理條件，以及為已回傳的資料集產生經檢查、附引用的摘要。
服務不執行任意工具、不生成自由答案，
可搜尋已納入 catalog 的 CSV 欄位及 PDF 文字節錄；不提供檔案內文問答、永久對話記憶或地理距離篩選。
