# 自願搜尋測試紀錄

在需要核對多輪搜尋時，先由維護者配置私有保存目錄，再由測試者於新搜尋前明確選擇
提供測試紀錄。未配置目錄或未選擇時，搜尋照常執行，不保存提問、state 或結果內容。
此功能使用現有搜尋入口。

## 告知與選擇

頁面會先顯示實際保存期限與是否開放擷取。選擇只適用於全新的搜尋，不會補抓先前未
同意的對話。配置私有目錄後，公開入口與私有入口使用同一份告知。
重設、身分變更或搜尋到期會清除瀏覽器記憶體中的選擇。沒有 localStorage
或以測試 ID 取代身分驗證的查詢入口。

紀錄包含原提問、前後搜尋條件與待澄清文字、本輪實際執行的條件操作（plan）、
實際 parsed／applied 條件、卡片 ID 與順序、卡片標題／格式／涵蓋日期、
`relevant_count` 與每張卡片的 reranker 分數。第 6 版重播證據記錄實際用於評分的查詢
說法（含譯文）、批次與各筆 passage 的 SHA-256，以及 catalog、release、模型、提示
及 passage 規則的版本。條件操作只保留可套用至對話狀態的欄位。也保存警告、
狀態／原因、時間脈絡、耗時及可取得的來源版本。每個測試 ID
另行隨機產生，是與訪客憑證和搜尋 token 無關的關聯標籤。

第 5 版記錄各階段的 `executed`、`failed`、`skipped` 或 `unmeasured`。
`failed` 表示觀測到階段內的錯誤。共用時限中止的工作標為 `unmeasured`。
規劃的階段是 `Read`、`Propose`、`Check`、`Commit`。所附摘要使用證據類別、
動作和條件結果等固定值。`Commit` 摘要使用實際回傳的搜尋狀態。離線重播支援
舊紀錄中的 `planning` 階段，也將 `Read`、`Propose` 和 `Check` 的失敗歸為
`planning`。
BM25 和向量各保存每個查詢說法的原生候選與分數，用說法序號關聯兩路。序號 0
是主查詢。兩路由索引先套用條件與撤回清單，因此只看得到過濾後回傳的候選；
紀錄包含可觀測的索引條件檢查、RRF 順序與分數、融合後的條件複核和保留狀態，
以及完整重排順序與可取得的分數。兩路重疊執行時，會記錄第一個回報的召回錯誤。

網站另外請求摘要時，writer 會將原輪追加摘要證據，沿用該輪的同意 epoch、保存
期限與容量。第 7 版的 `overview.dataset_ids` 記錄模型輸入順序，`dataset_cited`
逐筆記錄是否出現在最終引文。沒有送出摘要請求的輪次顯示 `skipped`。

第 7 版的選填數字量測由 BFF 在擷取時啟用。研究 runner 可在私有 API 請求同時帶
`X-Search-Stages-V1: 1` 和 `X-Search-Stage-Metrics-V1: 1`，從 `stage_trace`
讀取同樣的欄位。少了量測欄位表示當次沒有該觀測。
`model_calls` 依操作分組，保留同一操作的呼叫順序（包括重試）。Ollama 的 token
計數與原生奈秒耗時原樣記錄。思考和可見輸出各記字元數，生成 token 數是模型回報的總數。
`rerank_calls` 逐次保留 HTTP 耗時（毫秒），並在 `batches` 記錄每次模型 forward 的
非 padding token 數及含 logits 回傳 CPU 的耗時（奈秒）。重排只評分，生成 token 數為 0。
摘要的 `timing_ms` 包含 metadata 準備、模型 HTTP 呼叫與 `checked_sentences` 的毫秒耗時。

`overview.candidates` 每筆只保存引用序號和判定碼。每句最多保存前 12 個引用位置，
其中整數 1 至 5 原樣保留，其餘值以 null 表示。每輪最多保留 12 筆候選及備援紀錄，
`input_count` 是模型候選總數。判讀時依輸入順序找資料集的引用序號，再查看對應候選。

- `invalid_sources` 表示模型提報的引用不合法，包括超出該輪候選數的序號。
- `unsupported_content` 表示有字面依據的比例不足。`unsupported_fragment` 表示
  整句字面依據比例達標，但連續缺少依據的片段過長。其他原因見
  [摘要驗證計數](../API.md#test-site-overview-validation-counts)。
- `kept` 是保留的模型句。以 `metadata_fallback` 標記的項目只記錄備援引用，
  可用這兩種判定的筆數計算可見摘要中備援句的比例。
- `all_removed` 表示模型草稿全數遭拒。若備援補出摘要，階段狀態為 `executed`，
  重播表會依最終摘要狀態判斷是否有階段失敗。

不擷取 Cookie、token、認證 header、IP、秘密配置、其他連線資訊或模型隱藏推理。
原提問本身仍可能含敏感內容，測試者應避免輸入秘密。後端未提供的觀測或分數
會明列缺漏，無法由公開回應還原。 `development` 等非 commit 標籤記為未知來源。
離線品質核對需要 BFF 與 backend 都提供可用的 40 碼來源 revision。

## 配置私有輸出

### k3s

依[私有搜尋測試紀錄維運程序](../guide/operations.md#k3s-search-traces)準備專用
Retain PV/PVC、`site-notice` Secret 與獨立 node timer。預設關閉擷取，
以合成資料驗證保存排程後再開啟。BFF 與主機 timer 共用記錄內的到期時間。

### Native release

在私有 `product.json` 加入選填的 `trace_directory`。省略欄位時預設關閉。
下例路徑為合成範例：

路徑欄位請填寫實際的私有目錄。

```json
{
  "trace_directory": "<search-traces 的私有路徑>"
}
```

先建立一個部署帳號持有的 `0700` 目錄。使用專用目錄並與程式、產品狀態、模型、
catalog、金鑰及備份目錄分開。native BFF 將既有目錄以可寫 bind 掛載到
native BFF 的 trace 掛載點。私有 loopback 與公開入口都會提供同意選項，
共用下表的預設預算、`0600` 紀錄檔、TTL 與撤回流程。

開啟或移除這個掛載會變更封存的 release 設定。依
[停機順序](../guide/operations.md#gateway-outage-order)交付設定。已同意的搜尋留在當前 BFF，
停止、切換或回退後需開始新搜尋。一般搜尋仍可透過共用 Redis 接續。
停止 writer 後，使用下方的私有維護命令匯出或修剪紀錄。

### 獨立開發前端

使用獨立前端的專用 env file，加入下列設定；路徑為合成範例：

```dotenv
WEB_TRACE_DIRECTORY=<紀錄的私有目錄>
```

目錄須事先存在，由 `WEB_UID` 對應帳號持有並使用 `0700`，紀錄檔為 `0600`。
選擇專用目錄，避免與 API key、CA、source checkout、模型或 catalog 重疊。
工具不自動建立 bind 來源，不替既有檔案放寬權限。

先只驗證設定：

設定 `trace_root` 為紀錄的私有目錄、`frontend_env` 為網站環境檔，`private_dir` 為私有輸入與輸出目錄。

```bash
SEARCH_WEB_ENV_FILE="$frontend_env" \
  bash scripts/search-web.sh config
```

wrapper 只讀專用 env file 的設定，不採外層 shell 的 `WEB_TRACE_*` 覆寫。
配置目錄時才加入 `compose.search-web.traces.yaml`，容器內固定掛載到
獨立 BFF 的 trace 掛載點。這是唯一新增的可寫 bind；容器根目錄、API key、選填 CA
與其他輸入維持唯讀。移除 `WEB_TRACE_DIRECTORY` 即恢復關閉擷取的設定。
設定驗證不啟停服務；更新開發映像使用[獨立開發前端](../SEARCH_WEBSITE.md#standalone-cpu-frontend-for-development)的 `up`。
新來源合併不代表現役服務已啟用。

| env file 選項 | 預設值 | 預算 |
|---|---:|---|
| `WEB_TRACE_TTL_SECONDS` | 604800 | 七天保存期限 |
| `WEB_TRACE_MAX_TURNS` | 20 | 每個測試 session 的 admitted attempts |
| `WEB_TRACE_MAX_EVENT_BYTES` | 1048576 | 每輪 1 MiB |
| `WEB_TRACE_MAX_SESSION_BYTES` | 8388608 | 每個 session 8 MiB |
| `WEB_TRACE_MAX_TOTAL_BYTES` | 104857600 | 保存目錄 100 MiB |
| `WEB_TRACE_QUEUE_ITEMS` | 16 | 背景 writer 排隊數 |
| `WEB_TRACE_QUEUE_BYTES` | 16777216 | 排隊資料 16 MiB |
| `WEB_TRACE_MAX_SESSIONS` | 100 | 有限 session 數 |
| `WEB_TRACE_SHUTDOWN_SECONDS` | 1 | writer 正常停止的秒數預算 |

所有預算必須有限且大於零；停止預算至多十秒，turns 至多 100、sessions 至多
10000，其餘整數至多 1 GiB。提高 trace turns 不會改變既有搜尋的 20 輪上限。
TTL 於 writer 啟動與定期維護時清除；服務停止期間仍應由私有維護排程執行 prune。

### 公開入口額度

公開入口需要私有 trace 目錄、具持久性的共用 session Redis、專用額度金鑰，
以及維護者選定的刪除聯絡信箱。缺少任一條件時，公開入口關閉擷取選項。
私有入口設定 trace 目錄即可提供擷取。

原生部署的網站會唯讀掛載產品狀態目錄下的 `site-notice/`。在該目錄提供以下
檔案，由執行 BFF 的作業系統帳號擁有，目錄權限設為 `0700`。

| 檔案 | 內容 |
| --- | --- |
| `trace-allowance-key` | 用加密安全亂數產生的 32 bytes，以 64 個小寫十六進位字元保存，可加結尾換行。權限設為 `0400` 或 `0600`。 |
| `trace-deletion-contact` | 一行維護者核准公開的電子郵件地址，不含顯示名稱。權限設為 `0600`。 |

BFF 啟動時讀取這兩個檔案。所有共用 session Redis 的 BFF 應使用同一把額度
金鑰，包含切換版本期間的兩個 release。將它與 Redis 登入密碼分開保存。
更換 Redis 登入密碼時保留額度金鑰，既有額度會延續。輪替額度金鑰時，在已授權
維護時段同步更新所有 BFF 並重新載入服務。輪替會刻意重置公開額度，
舊額度資料會依原期限到期。

每個經入口驗證的來源網段（IPv4 /24 或 IPv6 /48）每 24 小時可開啟一個
同意擷取的新對話。對話建立且具備擷取條件後才會占用額度。更換訪客 Cookie、
重設對話或撤回紀錄都會保留已用額度。共用同一網段的訪客會共用額度。
一段紀錄預設最多 8 MiB，全站紀錄預算預設為 100 MiB。

額度使用經 HMAC 編碼的網段，由 Redis 保存，與搜尋紀錄分開。到期項目在下次
檢查時清除，整組額度最晚在最後一筆額度到期時清除。Redis 於 AOF 重寫時
移除磁碟上的舊項目。額度用完、無可用擷取對話或擷取準備失敗時，網站會顯示
未開始擷取並依一般流程建立搜尋對話。整個 session Redis 無法使用時，
一般搜尋及同意擷取的搜尋都會回報暫時無法建立對話。

## 擷取狀態與撤回

搜尋只投遞到有項目數與 byte 上限的記憶體 queue。`queued` 表示已排隊，尚未宣稱
寫入磁碟；滿載、超限、無法寫入或資料過大時，頁面顯示固定的擷取診斷，搜尋結果與
state 提交語意不因擷取失敗而改變。資料不會靜默截斷後標記為完整。

撤回會先停止後續擷取，更新 epoch 並排除舊的排隊項目。已進入 publication 的單輪
可能仍在 IO 中，撤回不等待該 IO；這時刪除顯示 `pending`，待 writer 完成後清除。
只有佇列、進行中的寫入與既有紀錄都移除後，才顯示 `complete`；sink 故障時不會
假稱刪除完成，可重試撤回以查核狀態。重設請求失敗也不表示紀錄已刪除。
搜尋到期後（預設 30 分鐘）或重新整理頁面後，訪客可從「隱私與資料」查閱
已設定的刪除信箱，並私下提供面板顯示的測試 ID 要求刪除。保存期限內可由具私有目錄權限的維護者以 CLI 刪除。
測試 ID 本身不能用來取得遠端刪除權限。

執行中 raw export 的 `complete` 為 false。writer 排空事件與缺漏後，才在停止
預算內啟動這次 session 的完成封存。完成需要 manifest 與私有未完成標記都一致；
卡在 manifest 寫入、逾時或撤回時保留未完成標記，quality 匯出拒絕這些資料。
最後移除標記一旦進入核心 IO，無法取消；期限之後不會再啟動完成發布，已進入的
發布仍屬進行中。先於已授權的維護時段正常停止 writer，再做需要完整證據的離線
匯出；不要為了匯出擅自重啟現役服務。

## 私有維護命令

在有 OS 私有目錄存取權的維護環境，使用相同版本來源及其 Python 依賴執行。
新事件格式為 `trace_version: 7`，擷取使用 `search-trace-v3` 告知版本。
BFF 以私有 HTTP request header 向已驗證的 API 要求階段與重播證據。
API 在私有 JSON 回應 body 傳遞證據，重播欄位上限為 8 KiB，整個回應上限為 1 MiB。
BFF 驗證證據後寫入同意式 trace，瀏覽器只收到搜尋結果與擷取狀態。
若後端尚未支援或診斷超過個別上限，搜尋結果照常回傳，紀錄會列出缺漏。
摘要追加使用同一個有界佇列，若來不及寫入或超過限額，原本的搜尋紀錄仍可讀取，
manifest 會列出擷取缺漏。第 3 版起，成功一輪的前一輪 state 套用 plan 後
必須等於本輪 state，其他結果保留原 state。不符時該輪記為 `projection_invalid`。
保存期限內的第 2 至 6 版事件仍可讀取、匯出與核對。第 1 版事件需以產生它的版本
來源檢視。
下例 ID 與 manifest 為合成佔位值，實際使用取得的測試 ID 與封存的 catalog digest。
測試 ID 僅用來選取已驗證的 trace-owned 檔案；CLI 不接受任意待刪除路徑或跟隨
symlink。命令只輸出狀態、隨機測試 ID 與計數等有限中繼資訊；原文與結果寫入
明確指定的新私有輸出目錄。

```bash
python3 scripts/search_traces.py inspect --root "$trace_root"
python3 scripts/search_traces.py inspect --root "$trace_root" \
  --session 00000000000000000000000000000000
python3 scripts/search_traces.py export --root "$trace_root" \
  --session 00000000000000000000000000000000 --output "$private_dir/raw-export"
python3 scripts/search_traces.py delete --root "$trace_root" \
  --session 00000000000000000000000000000000
python3 scripts/search_traces.py prune --root "$trace_root"
```

若部署使用自訂預算，為各子命令加上 `--limits "$private_dir/trace-limits.json"`，使用
相容的讀取上限。此檔須位於 `0700` 目錄並使用 `0600`，內容只含 `TraceLimits`
的數值欄位，例如 `{"max_total_bytes":209715200}`；欄位名稱為上表選項去除
`WEB_TRACE_` 後的小寫名稱。未列欄位使用預設值，不把含秘密的完整 env file 當作
limits JSON。

輸出目錄必須不存在，匯出建立 `0700` 目錄及 `0600` 的 `manifest.json` 與
`turn-NNN.json` 逐輪檔案。它可以保存完整 20 輪 raw 證據；匯出仍受 TTL、完整性
及容量檢查約束。若目錄忙碌、權限不符、檔案
遭替換或存在不屬於 trace 的內容，先保留私有現場查核，不以刪鎖或放寬權限處理。
匯出重用既有私有 capture 工具，每個輸出 JSON 檔上限為 8 MiB；預設單輪上限為 1 MiB。若另行放大
設定而超過匯出檔上限，命令明確失敗，不截斷資料。

<a id="trace-export-expiry"></a>

Raw `export` 和 `quality` 輸出都沿用來源 session 的 `expires_at`（UTC Unix 秒數），
不從匯出時重新起算。先用 `inspect --session` 取得期限，把每個預定的私有輸出目錄及
其副本登記到跨登出和重啟仍執行的維護刪除排程，並用成功輸出的 `expires_at` 核對。
排程須在期限前刪除整個登記目錄並確認消失，含失敗匯出的殘留檔案。收到撤回時立即刪除
登記的副本並核對結果。無法安排刪除時，維護者須在完成該次操作前刪除輸出。測試紀錄不另做備份。

## 離線判讀首個失敗階段

```bash
python3 scripts/search_traces.py replay --export "$trace_export"
python3 scripts/search_traces.py replay --root "$trace_root" \
  --session 00000000000000000000000000000000
```

表格按擷取輪次列出第一個觀測到的失敗及缺漏。來源是 trace 中實際記錄的
階段狀態。舊版記錄、漏輪、共用逾時和缺少內部證據的階段逐輪列為未量測。
若沒有觀測到失敗且證據有缺漏，第一個失敗欄顯示 `unknown`。重排 fallback
若觀測到階段錯誤，表格仍會列出。讀取匯出目錄時，manifest 和事件一併受
session 容量限制。語意理解、相關性或摘要事實是否正確，需用獨立預期與證據判讀。

## 離線核對品質

先獨立寫出查詢及 expected 計畫，再明確提供與紀錄中的 catalog manifest 相符的
sealed bundle。adapter 從 bundle 的 `condition_metadata` 取條件證據，並以
`documents` 重建 passage，核對每張卡的 SHA-256。計畫與原始回應是離線報告的獨立
輸入。CLI 產生 `capture.json` 與 `report.json`，重用既有評測器，並輸出未量測輪數。
詳見[搜尋品質指南](SEARCH_QUALITY.md)。

```bash
python3 scripts/search_traces.py quality --root "$trace_root" \
  --session 00000000000000000000000000000000 --output "$private_dir/quality-export" \
  --plan "$private_dir/independent-plan.json" --case example-two-turns \
  --bundle "$private_dir/sealed-bundle" \
  --manifest 0000000000000000000000000000000000000000000000000000000000000000
```

quality 只接受從第 1 輪開始、最多 8 輪的完整連續前綴，以及對應的獨立計畫。
有 unavailable、漏輪、版本不連續、缺漏或未 sealed 的紀錄會被拒絕；不會跳過 503
重編輪次，也不把 20 輪任意拆開稱為同一段連續評測。每輪的 manifest 都必須配對。
第 2 至 6 版紀錄都可核對；第 2 版中只供人工契約 fixture 的 SQL 事件不進
evaluator。這些工具不證明真模型品質或現役部署已驗收。
