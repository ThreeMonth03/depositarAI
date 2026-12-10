# 產品 CLI、設定與故障參考

本頁供維護者查詢產品設定、命令的副作用、重用條件與錯誤處理。
首次部署的操作順序見[部署與維護](../guide/operations.md)；元件與網路責任見
[私有 runtime](PRIVATE_RUNTIME.md)。命令由 repository 根目錄，以非 root 操作帳號執行。

已備妥 Docker、GPU 與模型的主機，可用 `up-private` 串接首次私有啟用。
另保留分段準備、啟動、loopback activation 與素材打包命令，供診斷與維護使用。
容器或主機重新啟動後，以 `recover-runtime` 重新驗收原有容器，見
[重新啟動後恢復 runtime](#重新啟動後恢復-runtime)。
完整產品的 `install`、`update`、`rollback`、stop／retire 尚未提供；公眾入口有自己的
網站成對更新與人工回退，不能用來更新整套模型、catalog 或私有 release。

## 配置與 GPU 分工

唯一範本：[product.example.json](../../deploy/env/product.example.json)。
複製到 Git 外的私有位置，替換所有路徑與 UUID；不要將真實設定或憑證放入 Git。

| 欄位 | 契約 |
|---|---|
| `schema_version` | 固定為整數 `2` |
| `catalog_storage` | 必填且固定為 `"docker-volume"` |
| `state_root` | 專用產品 state、metadata cache、操作收據及 catalog 準備目錄 |
| `api_model_root` | 已備妥的 Ollama scope／planner 模型快取 |
| `embedding_model_root` | 已備妥的 Granite embedding 模型快取 |
| `reranker_model_root` | 已備妥的 reranker 模型與配置 |
| `gpus.scope` | 一個實體 GPU UUID，供用途／輸入分類 |
| `gpus.planner` | 恰有兩個實體 GPU UUID 的陣列，供搜尋條件解析 |
| `gpus.reranker` | 一個實體 GPU UUID，供候選重排 |
| `cache_ttl_seconds` | 必填整數 `0`–`3600`；填 `0` 關閉 TTL 重用，不是排程間隔 |

JSON 必須恰有上述欄位，不接受重複鍵、額外欄位或以字串代替數字。
四個 GPU UUID 必須互不重疊，且存在於硬體 inventory；容器內的 GPU 編號不能替代 UUID。
設定不會替操作者取得 GPU 獨占權，啟動前仍須確認其他工作的 ownership。

設定檔上限為 16 KiB，須為操作帳號擁有、權限 `0600`、link count 為 1 的 regular file；
拒絕 symlink、FIFO 與讀取期間的檔案替換。載入設定不建立目錄、不產生 key、不改寫 env。

所有 root 使用不含 `..` 的絕對路徑，彼此不能相等或互相包含，也不能與 repository
重疊、指向 `/`、home 根目錄或 symlink。既有 `state_root` 須由操作帳號擁有且為
`0700`；若尚未存在，只允許最後一層缺少，其父目錄也須由操作帳號擁有且為 `0700`。
模型目錄須已存在，可由 root 或操作帳號擁有，不可被 group／world 寫入。
模型檔案的完整大小與 digest 另由 doctor deep check 及啟動命令核對。

### 本機 Docker 索引 volume

OpenSearch 索引資料固定放在 catalog project 專用的 Docker local named volume；
metadata、Fess dictionary、模型、配置與憑證仍使用受保護的私有路徑與 bind mounts。
`state_root` 可放在 home 下的專用子目錄，須符合上述權限與路徑限制。

CLI 建立並核對固定 volume identity；Compose 使用 external volume 與 `nocopy=true`。
不接受任意 volume 名稱、driver options，亦不自動認領同名舊 volume。
首次初始化的 ownership 證據與之後的 runtime 觀察分開：後者核對收據、目前 volume
metadata 與實際 mount，不重新執行 root 初始化，也不掃描索引內容。

local volume 使用 Docker daemon 的本機儲存，不會自動設定 quota 或備份。
容量須另計 metadata、保留版本、catalog 準備時複製的 embedding 模型、映像及交付包。
`doctor` 的 `available_bytes` 是檔案系統可用量，不代表個人或群組 quota 剩餘額度。
後續命令保持同一個 `state_root`；不要搬動目錄或修改收據來認領既有資料。

儲存或 bootstrap 配方變更需要新 catalog slot，重新匯入 metadata 並建立向量；
metadata builder 未變時，原有 sealed metadata 仍可核對後沿用。舊 bind 設定、state
與 runtime 收據不原地遷移；改用本範本及新的私有 state，保留原始資料供交接。
不要修改設定 marker、manifest 或完成收據來認領舊服務；詳見
[Catalog cache](CATALOG_CACHE.md#catalog-storage-and-bootstrap-changes)。

## 現在可用的入口

一般產品命令使用 `--config`；以下路徑是待替換範例：

```sh
product_config=/absolute/private/product.json
python3 scripts/depositarai.py --config "$product_config" doctor --deep
python3 scripts/depositarai.py --config "$product_config" status
```

`doctor` 核對 clean Git source、Docker／Compose、GPU inventory、儲存及固定模型條件。
Compose 至少為 `2.38.0`；NVIDIA runtime 註冊檢查不等於已完成 GPU 推論。
預設核對 manifest、小型配置 digest 與大型 blob 的存在／大小；`--deep` 才讀取大型
blob 並校驗 SHA256。它不安裝軟體、pull／build image 或修復主機；Docker visibility
probe 可能建立有界、無網路／無 GPU 的臨時容器，所需 probe image 必須已在本機。

`status` 只讀取本地 candidate、操作收據及固定位置的啟用紀錄，不呼叫 Docker、GPU
或線上服務。狀態摘要的判讀如下：

| `status` | 本地紀錄的意思 |
|---|---|
| `not_initialized` | 尚無產品 state 目錄 |
| `staged` | 尚無應用準備或啟用紀錄；包含乾淨的 catalog staging／checkpoint |
| `partially_prepared` | 已準備部分應用素材或完成部分啟動步驟，尚無完整啟用紀錄 |
| `active_recorded` | 啟用指標、完成紀錄與成功操作收據的身分相符 |
| `recovery_required` | 有需復原的失敗、中斷、不完整啟用或不安全的應用紀錄；先依 `recovery_reasons` 與操作收據診斷 |

`standby_release` 列出在 `gateway-standby/` 待命的 release 與版本，沒有時為 `null`；
它只表示本地有待命設定，不代表該 release 正在執行。
`runtime_epoch` 是生效中的 runtime 恢復紀錄，沒有時為 `null`；見
[重新啟動後恢復 runtime](#重新啟動後恢復-runtime)。
`image_sources` 是 `image-builds/` 中 staged 版本的數量（`staged`）與上限
（`limit`）；`staged` 為 `null` 表示該目錄無法安全讀取。
`catalog_slots` 列出 `catalogs/` 下的 slot（`slots`）、有 `stopped.json` 的 slot
（`stopped`）與上限（`limit`）；無法安全讀取時前兩者為 `null`。它只讀紀錄，見
[停止舊 catalog slot](#停止舊-catalog-slot)。
`catalog_refresh` 是最近一次 `refresh-catalog` 的摘要，從未執行時為 `null`，無法
讀取時為 `{"status": "invalid"}`；見[每日更新 catalog](#每日更新-catalog)。
候選發布前的更新失敗可在 `active_recorded` 的 `warnings` 裡看到 `refresh_last_failed`
及錯誤代碼。處理方式見[每日更新故障處理](DATA_FRESHNESS.md#結果與故障處理)。
`active_release` 只列出已核對的本地啟用身分；若指標與完成紀錄相符，但操作收據
未完成，仍保留此身分並回報 `recovery_required`。`active_release=null` 不表示
gateway 一定停止。所有結果的 `runtime_verified` 都是 `false`，不能當成網頁、
模型或 HTTP health check，也不能據此自動重跑啟用。

### 首次私有啟用

```sh
python3 scripts/depositarai.py --config "$product_config" up-private
```

`up-private` 持有同一 product lock、設定與固定 clean source revision，依序執行：
`stage-catalog`、`build-images`、`prepare-secrets`、`start-inference`、
`prepare-query`、`start-release`、`prepare-gateway`、`activate-gateway`。
它呼叫既有控制器，不另建一套部署配方。成功結果保留 gateway 的實際驗收證據，
並附上應用與 catalog revision 及步驟摘要。

這個命令只處理首次啟用。既有 `active.json`、gateway 目錄、成功啟用歷史或
不完整的操作紀錄都會在同步前拒絕；失敗停止後續步驟，不修復或切換現役服務。
它可重用乾淨的 catalog staging／checkpoint，但不接管細項 CLI 已準備的應用映像、
API key、推論、query 或 release；這些中途流程須以原細項命令診斷及完成。
向量回傳 checkpoint 時，以退出碼2及 `staging_only=true` 結束，不進入應用映像
建置、GPU 或網站階段；以相同來源、設定與 candidate 執行 `build-vectors` 可直接續跑。
重新執行 `up-private` 或 `stage-catalog` 會先同步 metadata；如何固定輸入與繼續後續
步驟，見[故障診斷與人工停用](#故障診斷與人工停用)。
這不是從零安裝主機軟體／模型、完整產品 update／rollback 或公眾入口工具。

參數與 `stage-catalog` 相同：`--snapshot`、`--force`、`--profile-file`、`--max-passes`、
`--wall-seconds`、`--catalog-revision`。Snapshot 仍是離線建置 metadata 的輸入，
不是跳過建置的 sealed bundle；預算只限制向量階段。以下分段命令仍保留原本的
副作用、前置條件及失敗處理。

### metadata 與候選索引

| 命令 | 用途與副作用 |
|---|---|
| `sync` | 下載或讀取公開 metadata，可匯入明確選取的既有資源摘要，建立 cache、封存資料包及 candidate；不改 live index |
| `prepare-index` | 封存與 candidate、catalog source 相符的隔離 CPU plan；不啟動服務 |
| `build-catalog-images` | 建置或重新核對 catalog／admin images 與完成收據；不啟動服務 |
| `start-index` | 啟動或核對 OpenSearch、Fess、CPU embedding；可能 build／取得必要映像，不發布 ports |
| `import-index` | 將 candidate metadata 寫入隔離索引；不建立向量 |
| `reconcile-index` | 顯式比對完整 inventory，不重送 import；可能建立有界 helper 與本地收據 |
| `build-vectors` | 在固定預算內建立向量或從乾淨 checkpoint 續跑 |
| `stage-catalog` | 持有同一 product lock，串接 sync、prepare、catalog images、start、import、vectors |

`sync`、`stage-catalog` 與 `up-private` 接受 `--snapshot /absolute/private/datasets.jsonl.gz`，
亦可使用 JSONL；離線快照不發下載請求，也不使用 TTL cache。沒有 `--snapshot` 時，
從固定公開來源匿名下載，依 CKAN ID 遞增且排除上一頁最後一筆，直到取得
`count=0` 的空頁。空頁回報仍有剩餘資料時，該次下載以 `source_page_missing` 失敗。
兩次獨立掃描的 ID 與完整 metadata 都必須一致。每秒最多兩個請求。
`--force` 略過設定的 TTL，
不略過下載、資料或 digest 檢查。每日自動更新見[每日更新 catalog](#每日更新-catalog)。

明確選取的 CSV 欄名／PDF 有界節錄，可用 `--profile-set` 或重複的 `--profile-file`
封入同一份候選 catalog；每次同步都須提供選取清單，省略即只有 metadata。
這三個命令只匯入既有摘要，不下載或解析資源原檔。原檔由離線的
`profile-resources` 準備；選取、數量限制與來源核對見[資源摘要](RESOURCE_PROFILES.md)。

摘要準備、封入 catalog、索引／向量建置與線上啟用是不同階段。`sync` 不修改
現役索引，`stage-catalog` 不啟用網站；搜尋只使用 API 實際綁定 catalog 的已索引內容。
來源已合併到 GitHub `main` 或候選已準備完成，都不能據此宣稱線上已有這些摘要。

首次同步不需要基準；之後預設與前次 staged metadata 比較，該基準不是 active catalog。
只有 `sync` 提供自訂基準，兩個參數必須一起使用：

```sh
python3 scripts/depositarai.py --config "$product_config" sync \
  --baseline-bundle /absolute/private/baseline-bundle \
  --baseline-manifest-sha256 EXPECTED_BASELINE_MANIFEST_SHA256
```

基準是可信的 sealed bundle 目錄，manifest SHA256 須由已核對的紀錄取得，
不能從待驗資料自行取值當信任依據。比對以 dataset UUID 與正規化 document digest
為準；改名或網址改變仍是同一筆資料的修改。

基準會在下載、TTL cache 或離線建置之前校驗。Builder 來源改變時，既有 staged
基準可能不再符合當前 reader；`--force` 只跳過 TTL，`--snapshot` 只選擇輸入，
兩者都不會跳過基準校驗。CLI 沒有略過自動基準或遷移舊基準的選項，須保留原 state
並安排明確的部署交接；詳見 [metadata 配方變更](CATALOG_CACHE.md#when-metadata-generation-sources-change)。

| `diff.status` | 判讀 |
|---|---|
| `initial_snapshot` | 首次同步，沒有比較基準。 |
| `no_search_change` | 正規化後搜尋文件未變；原始 metadata 或 bundle identity 仍可能不同。 |
| `review_required` | 有新增、未出現或變動的文件，先審查差異。 |

`added`／`missing`／`changed` 列出資料身分與變動欄位。`missing` 只表示新快照
沒有該 UUID，不推論已刪除、轉私有或暫時不可見；大量缺漏與筆數異常增長另附
review reasons。所有結果固定 `promotion_allowed=false`，不自動改寫 active index。
兩次完整下載一致也不提供 CKAN server-side transaction；離線快照會標為
`source_consistency=offline_not_checked`。

新寫入的 metadata `latest.json`、result 與 failure receipt 使用 schema 2。
`source_observation` 使用單一 schema 1，綁定固定來源、snapshot SHA256 與原始
`evidence_run_id`；cache hit 的 run ID 更新後，仍會回讀並核對原始 receipt。

線上掃描的 `source_count_checks` 記在本次 metadata result receipt。失敗時，
failure receipt 保留最近一次有完整掃描的下載嘗試所取得的筆數證據，包含第二輪
失敗時已完成的第一輪。每頁的 CKAN `count` 是 ID 篩選後的剩餘筆數。
把它加到該頁之前已收集的筆數，再減去整次掃描實得的筆數，即為有正負號的差異。
收據以 `scanned_count`、`min_delta`、`max_delta`、`tolerance` 記錄每次掃描。
非空頁回報的 `count` 少於該頁結果筆數時，立即以 `source_incomplete` 結束。
兩輪都完整時才檢查筆數容差，容許差異為 5 筆或該輪掃描筆數的 0.5%（取較大值）。
超出範圍或兩次掃描的實得筆數不同，回報 `source_count_changed`。

| 欄位／觀測種類 | 時間語意 |
|---|---|
| `complete_online` | `started_at` 至 `completed_at` 包含兩次一致的完整掃描。 |
| `unknown_offline` | 離線輸入的原始觀測時間未知，起訖為 `null`。 |
| `unknown_legacy` | 舊 schema 1 immutable receipt 沒有此證據，起訖為 `null`。 |
| `fetched_at` | 保留本地載入／建包完成時間；TTL 重用不更新。 |
| `decision_at` | 本輪完成驗證、準備發布結果的時間。 |
| `cache_used_at` | 本輪 TTL 重用驗證後的時間；沒有重用時為 `null`。 |

非空時間均為 operator 的 Unix UTC 秒數，不是 CKAN server timestamp。
TTL 重用只保留原觀測，不能宣稱重新查過來源；離線或舊收據也不以今天補填觀測時間。
`unknown_legacy` 的 evidence run 指可驗的舊收據，不證明它就是首次採集的 run。
舊 immutable 收據不改寫，新結果才記錄目前 schema；目前 schema 缺少或不符合觀測
證據時直接拒絕，不降級成 unknown。Metadata TTL 與 resource 取得 cache 的24小時
TTL 分開；摘要通過身分校驗也不表示 resource 內容或公開狀態仍未改變。

Failure receipt 的 `failure_code` 是固定分類：`timeout`、`source_incomplete`、
`source_page_missing`、
`source_count_changed`、`source_content_changed`、`source_http_5xx`、
`source_connection_failed`、`source_invalid`、
`clock_invalid`、`clock_reversed`、`clock_future`、`evidence_invalid`、
`io_failure`、`sync_invalid` 或 `unexpected_failure`；不記錄原始錯誤文字。
掃描、時鐘、觀測證據或完整性檢查在發布前失敗時，原 latest bytes 保持不變。
發布 latest 已完成替換後若發生 IO 錯誤，指標可能已變；該 run 仍會隔離並拒絕重用。
保留原始收據與實際指標，先檢查故障，不自動 rollback 或把隔離結果改成成功。

共用操作收據 `op-<操作 ID>.json` 使用 v1 欄位。同步失敗的額外診斷位於同一私有
state 的 `sync-failure-<操作 ID>.json`，包含固定代碼及摘要，並在有來源證據時附上
重試次數及筆數差。新版 `retire-receipts` 把診斷紀錄一起封存。

`sync` 的下載範圍是公開 dataset／resource metadata；CSV 欄名與 PDF 節錄需走上述
離線摘要流程。Metadata snapshot 不能證明來源現在仍公開；已撤下或轉私有的資料集由
[撤下清單](DATA_FRESHNESS.md)立即排除，不必重建。主機或儲存遺失時依
[從零重建](../MODEL_STORAGE_AND_RECOVERY.md#從零重建)處理。

全新的 `prepare-index` 會由 sealed source 建置 password-hash helper，將固定來源
qualified tag 與 immutable image ID 成對傳給內部 bootstrap helper。操作者使用
產品 CLI，不另拼接 bootstrap／Compose 指令；既有 security material 必須先核對
才能重用，不能手動改 hash 來繞過 provenance。

首次初始化索引 volume 還需要已核對的 catalog-admin image，以及本 slot 封存的
`admin-image.json`。`build-catalog-images` 會準備服務與 admin images 及其收據，
這個準備步驟可能建置映像，不是完全不 build 的安裝流程。
`start-index --prebuilt-images /private/catalog-images.json` 本身不 build 或 pull；
它要求這些 admin 素材已存在，缺少或不符時會在寫入啟動 intent 前拒絕。
三個 catalog services 的映像收據不能取代 admin image 或 volume 初始化證據；
不可從別的 slot 複製收據來補足前置條件。

### 相容重用與向量預算

metadata bundle、manifest、document count 與資料產生來源相容時，`stage-catalog`
可選用已完整完成的 catalog，保留原 `catalog_revision`；當前應用程式仍使用自己的
`source_revision`。詳細相容範圍見 [catalog cache](CATALOG_CACHE.md)。
映像、security material、Compose、runtime、import 與 vector journals 仍會重新核對；
完成收據不是跳過實際 authority 檢查的理由。
相同來源與 bundle 的成功 import 或 reconcile 收據可避免重送 import；
後續向量步驟仍會核對 runtime、完整 inventory 與 journal。
只有相符的成功 import 收據才能跳過重送；已完成 vectors 也須核對 runtime、
inventory、helper cleanup 與完整 journal，才回報本次沒有新增 pass。

資料 recipe 改變會產生新 slot；壞掉的證據、缺少原始 Git objects 或當前 partial slot
不會自動改選其他 slot。只改 host orchestration 不必然重建資料，但必須通過既有
相容性規則。query／release 仍須重新證明實際索引、向量、權限與 client lease。

### 只改程式時沿用已 staged 的 catalog

`build-images`、`start-release`、`prepare-gateway` 與 `activate-gateway` 接受由較早
revision staged 的 `candidate.json`，前提是兩個 revision 的 catalog 配方相容。
catalog cache 使用同一套規則。因此只改 API、BFF 或前端時，
`build-images` 之後可直接 `start-release`，不必重跑 `stage-catalog` 與 `prepare-query`。
更新時 `build-images` 在停止網站之前執行，所以不相容會在網站中斷前就被擋下。

- 這四個命令成功時，輸出多一個 `catalog_compatibility`：兩個 revision，以及每個
  比對檔案的路徑、比對方式（`bytes`）與 SHA-256。操作收據只記錄
  `candidate_source_revision`，不保存比對內容。candidate 與目前 revision 相同，
  或 `build-images` 時還沒有 candidate，就不做比對，也沒有這個欄位。
- 資料來源有變，或缺少比對所需的 Git 歷史時，改回報
  `product_release_candidate_source_changed` 或
  `product_gateway_candidate_source_changed`；這時須完整 `stage-catalog`。
- release、gateway 與 query 的實際 runtime、映像與權限仍照常重新核對。

`start-inference`、`start-release`、`prepare-gateway`、`activate-gateway` 與
`switch-gateway` 的 JSON 輸出用 `phase_timings` 記錄各階段的執行次數與累計毫秒。
比較重啟時，可核對推論與 release 的 Compose 健康等待、映像與模型、GPU 擁有權、
catalog 封存依據、投影掃描、查詢權限，以及 release 暖機、就緒與網站驗收。
gateway 另外記錄 Compose 啟動、路由驗證、reload、狀態核對與 loopback 驗收。
巢狀階段會同時計入外層。請在重啟演練時保留命令的 JSON 輸出及獨立的首頁探測時間，
用來對照命令完成與首頁恢復的時間。封存的產品狀態與操作紀錄維持原 schema。

`query_authority` 包含 `query_projection`、`query_permissions` 和
`query_sealed_authority`。`query_response_decode` 累計 OpenSearch HTTPS
回應的 JSON 解碼、深度和數值界限檢查。大型 catalog 使用 CPU worker 進行分段掃描，
各 worker 的解碼時間相加。比較操作的實際時間時，請看外層的 `query_projection`
或 `query_authority`。每次完整複驗仍重新讀取索引並比對內容摘要，即使檔案大小
與修改時間相同也會驗證實際讀到的內容。

release 暖機同時驗證使用不同 GPU 配額的 scope 與 planner，兩者各自保留既有的
時間上限、模型 digest 與完整 GPU residency 檢查。兩者通過後才檢查 API 就緒，
接著執行固定的兩輪搜尋與 reset。

#### Catalog 配方輸入

`search/operations/catalog/backend.py` 維護以下三組輸入。工作樹中的每份檔案須先
與目前 revision 的 Git blob 逐 byte 相符，才可與原 catalog revision 比對。
全部輸入都比對完整的檔案位元組，連註解或換行變更也會要求重建。
PR 的 CI job summary 會列出變更的配方輸入和部署時的重建提示。

原 catalog 的 revision、已封存的映像來源和收據仍按原始內容核對。

##### `STAGED_FILES`

Slot tooling 封存的 bootstrap、Compose 與安全設定。

| 檔案 | 納入原因 |
| --- | --- |
| `scripts/bootstrap-catalog.sh` | 初始化 slot、字典、embedding 模型與 OpenSearch 安全材料。 |
| `scripts/search-lib.sh` | 提供 bootstrap 的環境載入與前置條件檢查。 |
| `scripts/read_env.py` | 解析和驗證 bootstrap 與 Compose 使用的環境變數。 |
| `scripts/search_dictionary_permissions.py` | 驗證分析器字典的可讀與可寫範圍。 |
| `scripts/search_model_source.py` | 驗證 bootstrap 載入的固定 embedding 模型來源。 |
| `deploy/env/catalog.env.example` | 提供 slot 專用環境變數的範本與預設值。 |
| `deploy/config/opensearch/opensearch.yml` | 定義 OpenSearch 節點、儲存與安全設定。 |
| `deploy/config/opensearch/internal_users.yml.in` | 產生管理與 Fess 服務帳號的安全設定。 |
| `deploy/config/opensearch/roles.yml` | 定義索引角色與動作權限。 |
| `deploy/config/opensearch/roles_mapping.yml` | 綁定索引角色與服務身分。 |
| `deploy/compose/compose.catalog.yaml` | 定義服務映像、模型、掛載與索引 runtime 參數。 |
| `scripts/validate_catalog_compose.py` | 驗證展開後的 Compose 服務、掛載與隔離設定。 |

##### `BUILD_FILES`

Slot tooling 封存的 Fess 與 OpenSearch 建置來源。

| 檔案 | 納入原因 |
| --- | --- |
| `deploy/docker/fess/Dockerfile` | 定義 Fess runtime、字典與排程初始化內容的建置方式。 |
| `deploy/docker/fess/Dockerfile.dockerignore` | 限定 Fess 建置 context。 |
| `deploy/docker/fess/entrypoint.sh` | 定義 Fess 啟動時載入的設定與安全材料。 |
| `deploy/docker/fess/fess_healthcheck.sh` | 定義 Fess 啟動與可用性判定。 |
| `deploy/config/fess/scheduled_job.bulk` | 提供新索引使用的 Fess 排程初始內容。 |
| `deploy/docker/opensearch/Dockerfile` | 定義 OpenSearch runtime 與密碼雜湊 helper 的建置方式。 |
| `deploy/docker/opensearch/.dockerignore` | 限定 OpenSearch 建置 context。 |
| `deploy/docker/opensearch/opensearch_healthcheck.py` | 定義 OpenSearch 啟動與可用性判定。 |

##### `DATA_FILES`

Bundle 生成、匯入、向量、投影與查詢權限的相容性輸入。Slot tooling 的封存範圍由前兩組清單定義。

| 檔案 | 納入原因 |
| --- | --- |
| `deploy/docker/importer/Dockerfile` | 固定管理 helper 的 Python 基底、來源、執行身分與入口。 |
| `deploy/docker/importer/Dockerfile.dockerignore` | 限定管理 helper 的建置 context。 |
| `search/catalog/build/__init__.py` | 初始化離線 bundle builder package，並納入 builder 來源身分。 |
| `search/catalog/build/__main__.py` | 提供離線 builder 的 module 執行入口。 |
| `search/catalog/build/builder.py` | 組裝並發佈 bundle、manifest 與文件。 |
| `search/catalog/build/cli.py` | 將 builder 命令列參數轉為輸入與輸出設定。 |
| `search/catalog/build/codec.py` | 定義 bundle 的 JSON 編碼與資料驗證。 |
| `search/catalog/build/identity.py` | 計算 manifest 內的 builder 來源身分。 |
| `search/catalog/build/normalize.py` | 將 CKAN metadata 正規化為 catalog 文件。 |
| `search/catalog/build/regions.py` | 由標題或有地點提示的說明推定縣市及鄉鎮市區。 |
| `search/catalog/build/region_data/places.tsv` | 將官方地名和候選行政區綁定到 catalog 配方。 |
| `search/catalog/build/policy.py` | 定義 builder 欄位、大小上限與驗證規則。 |
| `search/catalog/build/snapshot.py` | 定義來源 JSONL snapshot 的讀取與邊界。 |
| `search/catalog/build/storage.py` | 定義私有 bundle 的讀寫與原子發佈。 |
| `search/__init__.py` | 初始化 builder 與匯入 helper 的根 package，並納入兩者的來源範圍。 |
| `search/serialization.py` | 提供 catalog 邊界使用的嚴格 JSON 解碼。 |
| `search/operations/__init__.py` | 初始化匯入映像中提供私有 IO 的父 package。 |
| `search/operations/shared/__init__.py` | 初始化匯入映像中提供私有 IO 的 package。 |
| `search/catalog/__init__.py` | 初始化 builder 與匯入 helper 共用的 catalog package。 |
| `search/catalog/errors.py` | 定義匯入與管理失敗的分類與可讀取診斷。 |
| `search/catalog/policy.py` | 定義 catalog wire 欄位、上限與端點規則。 |
| `search/catalog/codec.py` | 定義 catalog 請求與回應的 JSON 及 wire value 邊界。 |
| `search/catalog/transport.py` | 定義匯入 helper 的 HTTP 傳輸與回應限制。 |
| `search/catalog/session.py` | 建立並限制 Fess 管理 session 與請求來源。 |
| `search/catalog/admin.py` | 管理匯入、向量作業用的管理 session 與暫時 token。 |
| `search/catalog/bundle.py` | 驗證 manifest、文件及封存 bundle 的身分。 |
| `search/catalog/formats.py` | 產生資源格式證據與投影使用的格式條件。 |
| `search/catalog/resources.py` | 定義公開資源 context 與 provenance。 |
| `search/catalog/inventory.py` | 定義匯入後的文件清冊與分頁查核。 |
| `search/catalog/importer.py` | 定義 bundle 匯入、索引核對與 reconcile 行為。 |
| `search/catalog/journal.py` | 定義 token 與向量作業的持久事件契約。 |
| `search/catalog/vectors.py` | 定義向量批次的排程、完成核對與恢復。 |
| `search/catalog_admin.py` | 提供匯入映像內的管理、匯入與向量命令入口。 |
| `search/vector_journal.py` | 記錄向量作業證據，並核對其編碼與身分。 |
| `search/operations/shared/private_io.py` | 提供投影與收據的 canonical JSON，以及嚴格的私有資料讀寫。 |
| `search/operations/metadata/source.py` | 提供 `compose_sha256` 使用的 canonical JSON，以及 catalog 驗證的嚴格解碼。 |
| `search/operations/metadata/storage.py` | 讀寫並驗證 slot plan 和已展開的 Compose 紀錄。 |
| `search/operations/catalog/backend.py` | 定義展開 Compose、建立 slot 及產生與驗證 `compose_sha256` 的流程。 |
| `search/operations/catalog/administration.py` | 封存管理映像來源，並以它執行匯入與管理操作。 |
| `search/operations/catalog/vectors.py` | 固定向量 recipe 的模型、工作設定與批次參數。 |
| `search/catalog/embedding.py` | 固定 catalog 向量與查詢共用的 embedding 模型身分。 |
| `search/operations/catalog/projection.py` | 定義寫入實體索引的欄位、mapping 與投影。 |
| `search/operations/catalog/chunks.py` | 定義 native chunk 格式、順序、維度與設定。 |
| `search/operations/catalog/connection.py` | 以封存的憑證與驗證過的容器連線綁定操作目標。 |
| `search/operations/catalog/reuse.py` | 定義 native 內容與向量的匯出、核對及重用。 |
| `search/operations/catalog/access.py` | 建立並驗證實體索引的查詢帳號與 ACL。 |
| `search/planning/index_filters.py` | 定義投影進索引的時間與格式欄位。 |
| `search/planning/predicates.py` | 定義投影條件所用的 metadata 謂詞。 |

`build-vectors`、`stage-catalog`、`up-private` 都接受以下參數；它們限制向量階段，
不是整個資料準備或啟用流程的總執行時間：

| 參數 | 預設 | 可接受範圍 |
|---|---|---|
| `--max-passes` | `16` | `1`–`40` |
| `--wall-seconds` | `7200` | `2400`–`36000` 秒 |

每個向量 helper 最多 2400 秒；剩餘預算不足一輪時不啟動新一輪。
正常 `checkpoint` 可以在相同來源、資料及乾淨 journal 下續跑；`partial`、timeout、
未確認 cleanup 或殘留 helper 須先調查，不因 done count 增加就當成可續跑。
`stage-catalog` 不會自動 reconcile 不確定的 import，也不清除失敗 slot。
舊 granular runtime 若沒有 image-stage 收據，仍須核對 runtime，不能事後補造可打包證據。

### 應用映像、key 與推論

| 命令 | 前置條件與結果 |
|---|---|
| `build-images` | 從 clean committed source 建置 conversation API、web、reranker、Nginx；封存 immutable image IDs，不啟動服務或推送 registry；每個版本保留一組 staged source，最多 16 組（見[映像來源保留](#映像來源保留)）；輸出的 `inference_slot` 指出推論服務是否須換 slot（見下文）；沿用較早 revision staged 的 candidate 時另含 `catalog_compatibility`（見上文） |
| `prepare-secrets` | 在 product lock 下建立或核對 `state_root/secrets/api_key`；不輸出 key、不啟動 API |
| `start-inference` | 要求已封存的推論映像、本機 pinned Ollama image 與完整模型；核對 GPU ownership 後啟動或重用三個私有 GPU 服務 |
| `prepare-query` | 要求完整 catalog／vectors；建立條件投影與 query-only 身分，完成正／負權限檢查，不啟動網站 |

產品 API key 供 web 呼叫 API，OpenSearch query identity 則由 `prepare-query`
管理，兩者不可混用。key 使用 operator-owned `0600` 檔案與 readonly mounts；
命令不輸出 key bytes 或其私有驗證 digest。相同配置在 source／metadata 更新時沿用，
不自動輪替。建立前先持久化 intent；
既有 durable identity、操作收據或部分 secret 狀態不能冒充首次安裝。
秘密目錄遺失時先恢復原因與原資料，不刪 identity 來產生替代 key。

`prepare-query` 同時持有 product／catalog lock；確認完整 inventory、vectors、projection
及 runtime 後才授權。OpenSearch query-only role 僅涵單一 physical index；Fess
管理身分僅供資料準備使用。完成前須重新核對索引投影、唯讀權限與資料身分。

投影或授權中斷後，可對同一份 catalog 重跑 `prepare-query`。命令先核對 catalog、
physical index、向量證據、投影 schema 與執行中的容器和網路，確認沒有 release client，
再檢查上一次的操作紀錄。若第一次準備尚未發布 `ready.json`，命令撤銷該次已建立的
query-only role mapping、user 和 role，確認舊密碼無法登入，再移除舊的本機權限檔。
它把每筆身分相符的舊 run 連同原收據搬到同一 catalog 的 `query-abandoned/`，並加寫
`abandoned.json`。舊版讀取端只掃描 `query-operations/`，可照常核對續跑後的
ready 收據。命令另開一個 run，從投影核對開始並產生新的查詢憑證。
舊密碼會保留到撤銷核對完成。若在撤銷或封存中途再中斷，重跑同一命令即可續跑。
若中斷的是已 ready catalog 的複核，重跑會沿用已封存的憑證。

證據損壞、未能證明權限屬於該 run、有其他未完成的操作，或有 client 時，應保留
收據並依錯誤碼調查。請把本機權限檔和操作收據留在原位，撤銷需要用它們核對遠端權限。
程序遭終止後，在同一操作程式版本重跑可結束外層留下的
`started` 操作收據。Catalog 的 `query-ready` 是查詢權限證據，release 仍須建立自己的 client lease。

成功結果中的 `phase_timings` 以毫秒記錄整次準備、投影的 mapping／update／refresh／verify
請求、準備或複核（含權限檢查）、最後狀態核對、向量快取匯出，以及需要時的撤銷。
內層階段會計入外層時間。

沿用單次請求 20 秒、核對共用 600 秒的上限。匯出有獨立的 HTTP 預算。

`start-inference` 不下載模型、不 pull image、不發布 host ports，也不建立 API client
連線。模型存在或 `/api/tags` digest 正確不代表已載入 VRAM；成功回報
`model_warmup_verified=false`，真正暖機由 release／activation 的有界檢查負責。

GPU 部署身分由固定模型、GPU／執行設定及 reranker 的完整來源配方決定。
只改網站時可沿用已完成且配方相同的推論服務；其 image ID、原始來源 revision 與
建置紀錄保持不變，不把舊映像重新標成新版本。模型、reranker 程式或執行配方改變時，
須準備新的推論部署。網站版本更新仍使用當前 CPU app images，catalog 也獨立核對。

`build-images` 在停站前用輸出的 `inference_slot` 預告這件事。它只讀紀錄，不觀察
容器，也不寫入 `image-candidate.json`：

| 欄位 | 含義 |
|---|---|
| `planned` | 這個版本的 `start-inference` 會啟動或重用的 slot |
| `recorded` | `inference-candidate.json` 記錄的目前推論 slot；沒有時為 `null` |
| `new_slot_required` | `planned` 與 `recorded` 不同 |
| `to_stop` | 要先停止的 `recorded`；配方未變或沒有紀錄時為 `null` |

`to_stop` 不是 `null` 時，更新改用停機順序，並在 `stop-release` 之後、
`start-inference` 之前執行 `stop-inference --inference` 該 slot，見
[停機順序](../guide/operations.md#gateway-outage-order)，含 native 公開入口停用及恢復步驟。
`inference-candidate.json` 無法解讀成推論 slot 時，`build-images` 回報
`product_inference_candidate_invalid`。

漏了這一步時，`start-inference` 在寫入新 slot 的任何紀錄之前拒絕。GPU 檢查失敗後，
它逐一讀取同一 state 其他已完成的推論 slot：該 slot 的 Compose 專案容器須正好是
`complete.json` 記錄的容器，再以這些容器為唯一允許者重跑一次 GPU ownership 檢查。
通過時回報 `inference_recorded_slot_holds_gpu`，並以 `inference_slot_to_stop` 指出
該 slot；其餘情況，包括 slot 旁還有不明 GPU 程式、slot 已停止或紀錄不完整，都維持
`inference_gpu_ownership_blocked`。這次檢查只決定拒絕碼，不授權啟動或認領容器。

GPU ownership 快照仍會檢查執行中的 session Redis。它的啟動腳本與設定檔掛載到
容器內的 `/run/session-store/`，適用與 `/run/secrets/` 相同的規則。實際掛載必須是
唯讀 bind，來源仍須通過主機端路徑驗證。未允許的 `/run` 目的地，以及快照期間
容器清單或掛載變動，仍會使檢查拒絕。

新版推論紀錄使用 schema 2。舊 schema 1 runtime 不會自動認領；首次切換須由維護者
安排服務交接，保留原設定與紀錄，不手動改寫收據來接受既有容器。

### 私有 CPU release 準備

`start-release` 要求當前來源的 CPU app images、API key、已核對的 inference，以及相容且完整的
catalog／vectors／query authority。它啟動 web BFF、conversation API、CPU embedding，
核對 immutable images、resource／mount／network identities，再封存 API client lease。
此階段不發布 host ports；未知 peer 不能因名字看似正確就被接受或從 inventory 過濾。

gateway 正在路由另一個 release 時，新 release 在它旁邊啟動。舊 release 從自己的封存
紀錄載入：`active.json`、release slot、gateway 準備紀錄與啟用完成紀錄須彼此對上，
並以舊版本自己的建置紀錄核對其映像；不讀舊版本的 checkout。每次 runtime 快照同時
收集兩個 release、gateway 和共用 session store，用既有的雙 client 檢查一起核對兩個 API；
舊 release 與 gateway 須維持啟用時記錄的 proof。兩者
須共用推論服務（reranker 來源相同），且新版本為舊版本產生的 release 與 gateway
設定須與舊版本封存的相同。第三個 client、未登記的 peer、`active.json` 在過程中
改變，或舊 release 有任何變動都會拒絕。catalog 可以共用，也可以不同：metadata
更新後，新 release 使用 `stage-catalog` 新開的 slot，舊 release 留在原本的 slot。

#### 產品層搜尋對話儲存

`start-release` 在啟動第一個相容 release 前，持有 product lock 建立獨立的
session Compose project，預設為 `depositar-search-sessions`。Redis 沿用公眾入口固定 digest 的
映像，首次缺少該映像時會依 digest 拉取。Redis 只加入產品層內部 bridge，只有
各 release 的 BFF 加入這個網路。沒有主機 port，ACL 停用預設使用者，只開放
BFF 操作 session keys 所需的指令。密碼從 `state_root/sessions/password` 唯讀掛載。
網路、密碼、容器識別與 AOF 資料均屬產品層；切換 gateway、停止舊 release 和
停機順序不會移除它們。公眾入口的配額 Redis 與公眾 BFF 維持各自的部署。

私有 BFF 與對話 API 使用相同的 HTTP contract 版本。Redis 記錄使用獨立的 schema 2 和 token 雜湊，
包含最後確認的條件、待澄清問題、輪次和可供摘要的結果識別。TTL 自建立起算
30 分鐘，切換與寫入不延長 TTL。Redis 會原子檢查名額與寫入權；重設撤銷 token，
在途要求不得重建它。摘要繼續核對輪次及送出該輪的 catalog 識別。
檢索詞與可用的逐組搜尋選項存於獨立的輪次資料，與狀態以同一寫入權及到期時間提交。
既有 release 可繼續讀寫原 session 記錄。切換後只採用輪次相符的附加資料。
私有頁面會替每輪產生識別。BFF 先以寫入權提交狀態及該輪識別，再盡力把公開回應
及處理版本寫入獨立快照。對帳沿用原 token，核對 owner、輪次及該輪識別。
有快照時回傳該輪結果，匯出使用處理該輪的 BFF 版本。快照過期、淘汰或未能寫入時，
對帳回 HTTP 200 與 `{"status":"committed","version":N}`，瀏覽器更新輪次並
提示可繼續追問或取得新結果。確認尚未提交且沒有在途寫入時回 HTTP 204。

Redis 使用 `noeviction` 與 72 MiB 的 `maxmemory`，容器上限為 192 MiB，
為 AOF 重寫時的額外記憶體預留空間。

| 用途 | 計算 | 預算 |
| --- | --- | --- |
| 對話狀態 | 1,000 個 session × 24 KiB | 23.44 MiB |
| 回應快照 | 128 筆 × 164 KiB | 20.5 MiB |
| Redis 餘裕 | 固定預留 | 24 MiB |

狀態與輪次附加資料的合計上限為 16 KiB。狀態包含有長度限制的主題、未解析時間、
待澄清文字和摘要查詢，以及最多 5 個資料集 UUID、格式和副檔名群組。附加資料
包含一組受同一查詢驗證限制的檢索詞，以及最多 8 個逐組搜尋選項。
每個 24 KiB 名額另涵蓋配置器、鍵、名額索引與
寫入租約。快照的 JSON 上限為 2 MiB，zlib 壓縮後最多 128 KiB，164 KiB 名額
涵蓋配置器、鍵及順序佇列。快照保留最多 10 分鐘，且到期時間不超過原 session。
預算用完時先淘汰
最早寫入的快照。三項預算加總 67.94 MiB，向上取到最近的 8 MiB 得 72 MiB。
1,000 個 session 都在使用時，建立新 session 回 HTTP 429 `session_capacity`，
已建立的 session 可接續追問。

首次從純記憶體版遷移須依停機順序，舊對話要重開。兩個 release 應共用
`state_root` 並讀寫相同 Redis schema。讀到不相容資料回 `session_expired`，Redis
故障回 `session_store_unavailable`，瀏覽器保留已顯示的對話並提示重開。
需要獨立 trace capture 的網站仍使用原有的本機 session 設定。

Redis 啟用 AOF 並同步每次寫入，重啟後依原到期時間載入。過期和刪除限制即時讀取，
AOF 壓縮前檔案仍可能含先前的對話內容；保留 `sessions/` 的私有權限。
Docker restart policy 會在主機重開後帶起原本執行中的容器。
`recover-runtime` 驗證已登記的容器、映像、掛載與網路；若原容器已停止，先啟動它
並等待健康，再開始其餘層。停機升級期間，若已移除路由且舊 BFF 已停止，
`recover-runtime` 可單獨恢復 Redis，回報 `session_store_recovered`。
接著依停機順序執行 `start-release`。若直接執行 `start-release`，它也會在啟動
BFF 前驗證 AOF 並等待原 Redis 容器健康。
AOF manifest 或重播用的檔案缺失、檔名或權限不符時會拒絕。
容器、網路或設定不符時也會拒絕，並保留資料與識別紀錄供維護者核對。
Redis 單獨換 process 不需要改寫 release 收據。

#### 兩個 release 使用不同 catalog

以前旁邊啟動要求共用 catalog，因為每次 runtime 快照只讀一個 catalog，舊 release
的 API 也以新 release 的 catalog 核對。雙 client 檢查本身已依 catalog 網路分組：
每組只能有自己的 core 容器與自己的 API，core 容器不能屬於兩個 catalog。開放不同
catalog 後，各項保護如下：

| 保護 | 共用 catalog | 不同 catalog |
|---|---|---|
| 每個 catalog 的 client | catalog 網路上剛好兩個 core 與兩個 API | 每個 catalog 網路上剛好兩個 core 與自己 release 的 API；新 release 啟動前它的 catalog 沒有 client。第三個 client，或 API 連到另一個 catalog，都會拒絕 |
| 舊 release 的 catalog | 與新 release 相同 | 從舊 slot 自己封存的 plan 載入，以這個 checkout 重新驗證（catalog 產生來源須相容，否則 `release_peer_catalog_unverified`，改用停機順序），並持有它的 catalog lock；每次快照核對 core 容器、映像、啟動命令、儲存掛載，以及查詢權限與映像紀錄，runtime 須等於查詢權限封存的 |
| 查詢權限 | 即時檢查共用 catalog 的索引、投影、權限與密碼 | `start-release` 啟動前和驗收後都完整查核兩個 catalog，並在發出收據前持有兩邊 catalog lock 再檢查即時權限。`prepare-gateway` 與切換前也會核對兩個 catalog |
| 推論服務 | 兩個 API 一起核對 | 不變 |
| 舊 release 與 gateway | 須等於啟用時的 proof | 不變；新版本以舊 catalog 的 plan 產生舊 release 的設定來比對 |
| 回退 | 同一個 catalog | `switch-gateway` 從待命 release 的 lease 找到它自己的 slot，即使 `candidate.json` 已是新 bundle；`--resume`／`--abort` 依切換紀錄選要路由的 release。收據記錄該 release 的 bundle |
| 舊 catalog 停止 | — | 舊 release 的紀錄仍指向它，`stop-catalog` 以 `catalog_stop_release_referenced` 拒絕；`stop-release --end-rollback` 之後才能停止 |
| `recover-runtime` | 恢復兩個 release | 只恢復一個 catalog；待命 release 在另一個 catalog 時，收據前以 `runtime_recovery_standby_catalog_differs` 拒絕 |

兩個 catalog 同時執行時多占一份 catalog 記憶體，直到舊 slot 停止。

完成前從已核對的 API namespace 執行固定模型暖機，確認 pinned digest、實際推論與
GPU residency，再檢查 API readiness、兩輪搜尋及 session reset；重用也須重新通過。
暖機請求與正式請求使用相同的模型載入設定，否則下一個正式請求會讓模型重新載入。
憑證留在容器內，收據不保存 prompt、搜尋卡片或回應原文。這些檢查用來確認啟動契約，
不能代替搜尋品質、容量或任意輸入的評估。

`prepare-gateway` 要求 `start-release` 已完成；它核對封存紀錄、實際 runtime、
映像、模型檔案、GPU ownership 與查詢權限，再封存路由候選，不重跑暖機、搜尋或
重建服務，也不切換 active pointer。缺少或不完整的 release 不會在此自動補建。
`activate-gateway` 是首次啟用入口：先開啟只提供健康檢查的 loopback bootstrap，
通過實際 runtime、`127.0.0.1:18083` 的 HTTP 搜尋／reset 檢查後才寫入 active authority。
中斷或 partial activation 要求明確
recovery。更新到另一版本時，新版本先在舊版本旁邊完成 `start-release`；此時
`prepare-gateway` 把新版本的路由候選寫到 `gateway-standby/`，不改動正在路由的
`gateway/`，再以 `switch-gateway` 切換。另一個 release 已擁有 `gateway-standby/` 時
回報 `gateway_standby_other_release`；沒有路由中的 release 卻留有
`gateway-standby/` 時回報 `gateway_partial_state_recovery_required`。完整順序見
[部署與維護](../guide/operations.md)。

### 切換 gateway

`switch-gateway` 在待命 release（B）的 checkout 執行，把 gateway 從路由中的 release
（A）切到 B，A 繼續執行：

1. A 仍在服務時，以 `start-release` 的旁邊啟動檢查核對 catalog 權限、映像、GPU、
   B 的 release、A 的 release 與 gateway；Compose 從標準輸入檢查 B 的 gateway
   設定檔（`docker compose config`），內容與步驟 5 寫入的 `compose.json` 逐 byte
   相同；最後確認剩下的 Docker 命令預算足夠；
2. 寫入 `gateway-switch/intent.json`，之後任何失敗都保留這個紀錄；
3. 以 `docker stop --time 2` 讓 A 的 gateway 排空進行中的請求，最多等 2 秒；時間到
   時仍未完成的請求會中斷，使用者需要重送。接著移除容器並保留 ingress 網路；
4. A 的啟用紀錄與 `active.conf` 移入切換紀錄，`gateway/` 與 `gateway-standby/` 交換
   名稱，A 的設定加上 `previous.json`；
5. 以 bootstrap 路由啟動 B 的 gateway，不等 Docker 的健康檢查，而是在容器內執行
   同一個健康檢查命令，通過後把 A 當作沒有 gateway 的待命 release 核對整個
   runtime，再以 `nginx -t` 與 reload 載入 B 的路由；
6. 從 loopback 執行兩輪搜尋與 reset 驗收，再拍一次 runtime 快照、核對 GPU 與權限。
   B 此時已接收真實流量，而每個 release 同一時間只處理一個搜尋，其他搜尋立即收到
   429；驗收的搜尋與摘要遇到 429 時每 2 秒重試，最多等 90 秒。驗收失敗回報
   `gateway_probe_runtime_failed`，並留下 `gateway/activation/probe/failure.json`；
7. 寫入完成紀錄與 `active.json`，切換紀錄移到 `retired/NNNN-switch/`。

執行本版 `switch-gateway` 時，切換與回退的排空上限皆為 2 秒。網站在步驟 3 到 5
中斷，完全不中斷的切換由常駐邊緣代理處理。`phase_timings.gateway_outage` 記錄
總時間，包含下表各段。`--resume`／`--abort` 啟動新 gateway 時也同樣記錄。

| 階段 | 內容 |
|---|---|
| `gateway_outage_stop` | 步驟 3：排空請求（最多 2 秒）、移除容器、確認 gateway 專案只剩 ingress 網路 |
| `gateway_outage_exchange` | 步驟 4：搬移紀錄與交換兩份設定，只有檔案操作 |
| `gateway_outage_start` | 寫入 B 的啟用紀錄與 bootstrap 路由，確認沒有 gateway 容器後 `compose up --detach` |
| `gateway_outage_ready` | 在容器內執行健康檢查命令，通過即繼續 |
| `gateway_outage_proof` | runtime 快照，寫入 `created.json` |
| `gateway_outage_route` | 兩次 `nginx -t` 與 reload |

中斷期間只留下必須在沒有 gateway 服務時做的步驟：

- loopback 連接埠與 Compose 的容器身分（專案、服務、容器編號）同時只能屬於一個
  gateway，所以 B 的容器只能在 A 移除後建立，無法預先建立；
- B 的路由只載入已通過 runtime 快照的容器，所以快照留在 reload 之前；
- Compose 對設定檔的檢查移到中斷前；中斷期間的狀態檢查不讀 checkout，所以 Git
  的 checkout 檢查在中斷前與恢復服務後各做一次，不在中斷中的每一步重做；
- Docker 自己的第一次健康檢查在容器啟動約 1 秒後才執行。切換在容器內執行同一個
  命令（間隔從 0 逐步拉長，最多 10 次、合計 30 秒，與健康檢查的啟動期相同），
  通過後，只有接下來這一次快照接受 Docker 仍是 `starting`、而且還沒執行過任何
  檢查（沒有檢查紀錄）的 gateway；之後的快照，包括步驟 6 與 `recover-runtime`，
  都要求 Docker 回報 `healthy`。命令始終沒有通過時回報
  `gateway_switch_gateway_unready`，切換紀錄保留；
- `routed.json` 在 reload 之後才寫入，不算在中斷時間內。

沒有進行中的請求時，中斷主要是 Docker 命令本身的時間：停止與移除容器、建立並
啟動容器、四次 `docker exec` 與快照的八次唯讀查詢，在開發主機上合計約 2 秒。
A 正在處理請求時，步驟 3 的排空最多增加 2 秒，期間新連線會被拒絕。
`gateway_outage_stop` 包含這段時間。
`gateway/` 永遠是 gateway 實際掛載的目錄，執行中的容器不會看到目錄改名。

回退是在 A 的 checkout 執行同一個命令。A 持續執行，排空上限由該 checkout 的程式決定。
要以 2 秒上限量測兩個方向，兩個 checkout 都須包含這項排空政策。
A 的 `gateway-standby/` 帶著 `previous.json`。回退會讀 A 封存的準備、release 完成與
映像建置紀錄，因為 `release-candidate.json` 與 `image-candidate.json` 記錄的是
最近的候選版本。回退時，重跑 `prepare-gateway` 會把 A 當成
最新啟動的版本重新核對，因此回報 `gateway_previous_binding`。`stop-release` 對帶
`previous.json` 的 release 要求 `--end-rollback`，用來明確結束回退期；回退期間
啟動第三個 release 會被 `release_peer_standby_recorded` 拒絕。

A 與 B 使用不同 catalog slot 時（例如 metadata 更新），切換與回退都路由該 release
自己的 slot：`switch-gateway`、`--resume`／`--abort` 與 `recover-runtime` 從要路由的
release 的 lease 找到 slot，讀取它封存的 plan，而不是 `candidate.json`。slot 的 plan
不存在、與 lease 的 manifest 不符，或配方與這個 checkout 不相容時，回報
`product_release_catalog_invalid`。同一個 revision 的兩個 release 也能互相切換，
在同一個 checkout 重複執行 `switch-gateway` 即可。

切換紀錄存在時，`start-release`、`prepare-gateway`、`activate-gateway`、
`switch-gateway` 與 `stop-release` 都會拒絕，`status` 回報 `gateway_switch_open`。
切換不會自動重試；操作者在 B 的 checkout 執行 `switch-gateway --resume` 完成切換，
或在 A 的 checkout 執行 `switch-gateway --abort` 讓 A 重新服務，每次只做一輪：

| 中斷位置 | `--resume` | `--abort` |
|---|---|---|
| 寫入紀錄後、A 的 gateway 停止前 | 檢查完成後停止 A 的 gateway，啟動 B 的（中斷數秒） | 保留 A 的 gateway，重新載入 A 的路由並驗收（不中斷） |
| A 的 gateway 已停止但未移除 | 移除殘留容器，啟動 B 的 gateway | 移除殘留容器，啟動 A 的 gateway |
| A 的 gateway 已移除、紀錄已移入一半或設定已交換 | 需要時交換兩份設定，啟動 B 的 gateway | 需要時把兩份設定換回原位，啟動 A 的 gateway |
| B 的 gateway 已啟動但尚未記錄，包括健康檢查命令一直沒通過（`gateway_switch_gateway_unready`） | 移除該容器，再啟動 B 的 gateway | 移除該容器，再啟動 A 的 gateway |
| B 的 gateway 已記錄、路由已載入或驗收已完成 | 保留 B 的 gateway，重新載入路由並驗收（不中斷） | 檢查完成後停止 B 的 gateway，啟動 A 的（中斷數秒） |
| 兩份設定目錄改名到一半（`gateway-switch/from` 存在） | 拒絕：`gateway_switch_journal_invalid` | 同左 |
| 已寫入新指標 | 拒絕：`gateway_switch_pointer_changed`；收據停在 `started` 時為 `gateway_switch_interrupted_after_pointer` | 同左 |
| 只有空的切換紀錄（寫入紀錄前失敗） | 拒絕：`gateway_switch_intent_missing` | 保留 A 的 gateway，重新載入並驗收 |

兩個命令先確認目前狀態正是切換，或前一次失敗的 `--resume`／`--abort`，會留下的
樣子：A 的啟用紀錄與路由仍是 `active.json` 所指的那份，B 的準備仍是切換紀錄所指的
那份，兩份設定只屬於這兩個版本，gateway 專案最多一個容器，且是紀錄預期的容器。
上一次搜尋驗收若留下 helper 容器，回報 `gateway_switch_probe_unresolved`。接著沿用
切換的檢查：catalog 權限、映像、GPU、兩個 release，保留的 gateway 須與它啟動時記錄
的 runtime 證明相同（否則 `gateway_switch_gateway_changed`）。這些都在改動 gateway
前完成；更換仍在服務的 gateway 時同樣最多排空 2 秒。沒有 gateway 在服務時，網站在
檢查期間維持停止。

切換或 `--resume`／`--abort` 的程序被 Ctrl-C 或 SIGKILL 中止時，收據停在
`started`，其他命令都會拒絕。`--resume`／`--abort` 取得產品鎖後先處理這份收據：
原程序整段執行都持有產品鎖，取得鎖表示它已結束；仍在執行時回報
`product_operation_busy`。收據只在下列條件都成立時，才像一般捕捉到的失敗那樣改為
`failed`（原有欄位不變，`error_type=OperationInterrupted`），之後照常恢復：它是唯一
的 `started` 收據、屬於 `switch-gateway`、版本是切換紀錄中兩個版本之一，而且
`active.json` 仍是切換開始時的指標。其他情況回報 `gateway_switch_receipt_unmatched`。
指標已改寫時回報 `gateway_switch_interrupted_after_pointer`：`failed` 的路由收據表示
指標沒有改變，無法如實記錄這種中斷，須依故障診斷處理。被中止的程序所啟動的
`docker` 命令不受產品鎖限制，可能還在執行；恢復核對到 Docker 狀態不符時會拒絕，
等這些命令結束後再執行一次。

每次成功都建立新的啟用紀錄、跑一次搜尋驗收，寫入 `switch-gateway` 收據與
`active.json`，所以 `status` 照常辨認目前版本。完成時 A 的設定帶著
`previous.json`；放棄時 B 回到 `gateway-standby/`，若 B 原本就是可切回的版本，它的
`previous.json` 也放回原處。被換下的啟用紀錄、路由與 `previous.json` 放在
`gateway-switch/recovery-N/`，隨切換紀錄移到 `retired/NNNN-switch/`。原先失敗的
切換收據留到 `retire-receipts`。`--resume`／`--abort` 都拒絕時，`stop-gateway` 是
最後手段：它把切換紀錄（含 `recovery-N/`）與其他 gateway 狀態一起移到
`retired/`，之後停止不保留的 release，以首次啟用重新開站。依
[人工復原順序](../guide/operations.md#gateway-switch-interruption)，若已啟用 native
公開入口，在執行 `stop-gateway` 前停用入口並解除共用網路，啟用 gateway 後再恢復入口、
HTTPS 並驗收。

### 重新啟動後恢復 runtime

推論、CPU release 與 gateway 的完成紀錄綁定每個容器 process 的 PID 與啟動時間
（StartedAt）。服務以 `restart: unless-stopped` 執行，主機重開、Docker daemon 重啟或
`docker restart` 後，Docker 會在同一個容器裡啟動新的 process：容器 ID、映像、掛載與
網路都沒變，但之後核對 process 的命令（`start-release` 的旁邊啟動、`prepare-gateway`、
`switch-gateway` 等）都會拒絕。`recover-runtime` 在路由中 release（R）的 clean
checkout 執行，重新驗收同一組容器，並把新的 process 記成原紀錄的接續：

```sh
python3 scripts/depositarai.py --config "$product_config" recover-runtime
```

1. 讀本地紀錄：`active.json`、`gateway/` 的準備與啟用紀錄、R 的 slot、待命
   release（S）的 slot 與 `gateway-standby/`（若有）、推論 slot 與
   `inference-candidate.json`、catalog 權限與映像紀錄。checkout 與最新 catalog
   候選須是路由中的版本，不能有切換紀錄或其他命令的 `started` 收據。
2. 以唯讀 Docker 查詢（`ps`、`inspect`、`network ls`、`network inspect`）確認主機上
   正好是紀錄中的容器與網路：每個紀錄的 project 容器集合、Compose label、映像 ID、
   所連網路與網路 ID 都相符，網路上沒有紀錄外的容器。其他 `depositar-ai-*`
   project 只能全部停止，列在 `stopped_unrecorded_projects`，不接手。執行中的容器
   不能暫停或重啟中，也不能曾由 restart policy 自動重啟（`RestartCount` 須為 0）；
   停止的容器須為 `exited`。Ollama embedding 共用 Fess 的網路 namespace，若它比
   Fess 早啟動，表示它還留在舊的 namespace。
3. 寫入 `recover-runtime` 收據與新的 `runtime-epochs/epoch-NNNN/intent.json`，記下
   要啟動的容器與它取代的失敗恢復收據。
4. 只以 `docker start` 啟動紀錄中已停止的容器，依產品 session Redis（若配置）、
   catalog（OpenSearch、Fess、
   Ollama embedding 逐一）、推論、R、S、gateway 的順序，每一批等 Docker health
   變成 `healthy`（每 10 秒查一次，最多 90 次）。不重建、不移除、不重啟執行中的
   容器，不改路由，也不另起模型服務。
5. 對 process 已改變的每一層，記下接續：這組容器 ID 加上目前的 PID／StartedAt，
   對應原紀錄封存的啟動身分。之後的核對都帶著這張接續表。
6. 重跑原命令的檢查：映像、模型檔、GPU ownership 與推論紀錄；在同一份 host 快照中
   核對 catalog 權限、兩個 release 的 API lease 與完整 peers、gateway 與啟用證明；
   在 R 執行容器內驗收（明確的模型暖機、readiness、兩輪搜尋與 reset）；S 只檢查
   readiness；再經 gateway 做網站搜尋驗收，紀錄寫在 `epoch-NNNN/probe/`。最後重拍
   一次快照，確認證明、GPU 與權限都沒變。
7. 寫入 `epoch-NNNN/complete.json`（`status=runtime_recovered`、接續表、驗收結果、
   `runtime_verified=true`、`active_changed=false`），收據改為完成。

輸出的 `recovered_layers` 列出有接續的層：`inference`、`release`、`standby`、
`gateway`。Gateway 的啟用證明包含 R 的容器，所以 R 重新啟動時兩者一起列出。
Catalog 和 session Redis 核對既有容器，不封存 process 接續。`started_container_ids` 是本次
啟動的容器。沒有任何重新啟動時也可以執行，結果是一次完整驗收與新的 epoch；重複
執行是安全的。驗收會送出真實搜尋，其他搜尋在這段時間可能收到 429。

最新一個已完成的 epoch 生效。`start-inference`、`start-release`、`prepare-gateway`、
`activate-gateway` 與 `switch-gateway`（含 `--resume`／`--abort`）先讀它，把接續表
交給原本的 process 核對：只有表中那組容器，而且 PID／StartedAt 正是驗收時那一份，
才算原紀錄的 process；之後再重新啟動就又不相符，須再執行一次 `recover-runtime`。
Epoch 無法讀取時這些命令回報 `product_runtime_epoch_invalid`。原本的完成紀錄、
啟用紀錄與收據都不改寫，新的啟用紀錄照常封存當時的證明。

`status` 回報 `runtime_epoch`（生效 epoch 的名稱，與恢復當時的版本及 R、S 的
project），並略過
該 epoch `intent.json` 的 `superseded_receipts` 列出的失敗恢復收據。最新的 epoch
尚未完成時回報 `runtime_recovery_incomplete`，epoch 無法讀取時回報
`runtime_epoch_invalid`，兩者都是 `recovery_required`。其他需要復原的失敗收據仍回報
`operation_failed`；`status` 仍不呼叫 Docker。`retire-receipts` 把
生效中以外的 epoch 一起移到 `retired/NNNN-receipts/`；epoch 最多 128 個。

被 Ctrl-C 或 SIGKILL 中止的恢復，收據停在 `started`；下次在同一版本的 checkout
執行時，若它是唯一的 `started` 收據，先改為 `failed` 再照常恢復。啟動或驗收失敗時，
已啟動的容器保持執行，收據為 `failed`，未完成的 epoch 保留；查明原因後再執行一次，
成功的那次取代先前失敗的恢復收據。

| `error_code` | 含義與下一步 |
|---|---|
| `runtime_recovery_switch_open` | 切換紀錄未收尾；先執行 `switch-gateway --resume`／`--abort`。 |
| `runtime_recovery_operation_started` | 有其他命令或另一版本的 `started` 收據；依故障診斷處理。 |
| `runtime_recovery_route_required` | 沒有 `active.json`；首次啟用前的部分啟動不適用。 |
| `runtime_recovery_revision` | checkout 不是路由中的版本；改在 R 的 checkout 執行。 |
| `runtime_recovery_candidate_changed` | 最新 catalog 候選不是路由版本使用的那一份。 |
| `runtime_recovery_record_missing`、`runtime_recovery_records_invalid` | 紀錄缺少或彼此不符；不補寫紀錄。 |
| `runtime_recovery_records_changed` | 執行期間紀錄、權限或 epoch 被改動。 |
| `runtime_recovery_epoch_invalid`、`runtime_recovery_epoch_limit` | epoch 無法讀取，或已達 128 個；後者先確認網站正常再 `retire-receipts`。 |
| `runtime_recovery_container_missing`、`runtime_recovery_container_unknown` | 紀錄中的容器不在（被移除或重建），或紀錄的 project 多出容器。 |
| `runtime_recovery_project_unknown` | 其他 `depositar-ai-*` project 有未停止的容器，例如旁邊啟動但尚未 `prepare-gateway` 的 release，或配方改變後留下的舊 catalog slot（`depositar-ai-catalog-*`）；前者以 `stop-release` 收拾，後者以 `stop-catalog` 停止，見[停止舊 catalog slot](#停止舊-catalog-slot)。 |
| `runtime_recovery_container_changed`、`runtime_recovery_image_changed`、`runtime_recovery_network_changed` | Compose label、映像、網路或網路 ID 與紀錄不同；回到原部署步驟調查。 |
| `runtime_recovery_peer_unknown` | 紀錄中的網路上有其他容器；不從清單中過濾。 |
| `runtime_recovery_container_state_ambiguous` | 容器暫停、重啟中、dead 或尚未啟動過；等狀態穩定後再查。 |
| `runtime_recovery_container_crashed` | 容器曾由 restart policy 自動重啟（例如 OOM）；查明原因後由維護者 `docker stop` 該容器，再執行本命令依順序啟動。 |
| `runtime_recovery_namespace_stale` | Ollama embedding 比 Fess 早啟動；`docker stop` Ollama embedding 後再執行。 |
| `runtime_recovery_container_unhealthy`、`runtime_recovery_health_timeout` | 啟動的容器不健康或 15 分鐘內未變成 `healthy`。 |
| `runtime_recovery_runtime_changed` | 驗收期間又有 process 改變；確認沒有人在操作後再執行。 |
| `runtime_recovery_standby_not_ready` | S 沒有通過 readiness。 |
| `runtime_recovery_standby_catalog_differs` | S 使用另一個 catalog slot，本命令只恢復 R 的 catalog。確定不再回退時，以 `stop-release --release S_SLOT --end-rollback` 結束回退期再執行；要回到 S 時，先在 R 的 catalog 恢復服務。 |
| `runtime_recovery_deadline`、`runtime_recovery_failed` | 超過整體期限，或其他未分類的失敗；保留收據與 epoch 查明原因。 |

重用的檢查保留各自的代碼，例如 `release_acceptance_blocked`、
`release_inference_receipt_changed`、`release_peer_runtime_changed`、
`gateway_activation_http_acceptance_blocked`、`gateway_probe_runtime_failed` 與
`inference_gpu_ownership_blocked`。

這個命令不處理下列情況，維持停止並人工診斷：

- 硬體故障、GPU 裝置更換或驅動改變：GPU ownership 或推論檢查會拒絕，須重新部署推論；
- state 目錄遺失或損毀：沒有紀錄就無法判斷哪些容器屬於這次部署；
- 容器被移除或重建、映像或網路改變，或還沒有 `active.json` 的部分啟動；
- 停止期間被 `docker update` 改過資源設定的容器：啟動前看不出來，啟動後才由原檢查
  拒絕，容器維持執行；
- 共用模型後端使用[獨立的權責紀錄](SHARED_BACKEND.md)。[辦公室 HTTPS 邊緣入口](../guide/operations.md#office-edge-tls)
  由 GPU 檢查核對獨立的代理容器封存。

### 停止命令

| 命令 | 效果與拒絕條件 |
|---|---|
| `stop-gateway` | 最多排空請求 2 秒，再移除 gateway 容器與 ingress 網路，把 `gateway/`、`gateway-standby/`、`gateway-switch/`、`active.json` 與所有已完成的啟用或切換收據移到 `retired/NNNN-gateway/`；沒有 gateway 狀態時回報 `teardown_gateway_absent` |
| `stop-release --release SLOT [--end-rollback]` | 移除該 release 的容器與自有網路，把 slot、指向它的 `release-candidate.json` 與它的 `gateway-standby/` 移到 `retired/`；被 `active.json` 或 `gateway/intent.json` 綁定時回報 `teardown_release_routed`；上次切換前路由的 release 須加 `--end-rollback`（否則 `teardown_release_previous`），對其他 release 加上它回報 `teardown_rollback_not_open`；切換紀錄存在時回報 `teardown_switch_open` |
| `stop-inference --inference SLOT` | 移除推論容器與網路；仍有 release 連線時回報 `teardown_inference_clients_attached` |
| `stop-catalog --catalog SLOT` | 停止並移除沒有紀錄使用的 catalog slot 的容器和網路，保留索引資料與 slot 紀錄；見[停止舊 catalog slot](#停止舊-catalog-slot) |
| `retire-images` | 把沒有紀錄使用的 staged source 連同收據移到 `retired-images/NNNN/`；規則與拒絕條件見下節 |
| `retire-receipts` | 把已完成與失敗的操作收據移到 `retired/NNNN-receipts/`；保留支撐 `active.json` 的啟用或切換收據、所有 `prepare-secrets` 收據（防止遺失 key 紀錄後被悄悄重建）與目前 candidate 的 import／reconcile 收據；生效中以外的 runtime epoch 一併移入；手動執行時也封存需要復原的更新摘要；有 `started` 收據時回報 `teardown_receipt_recovery_required` |

`stop-gateway`、`stop-release` 與 `stop-inference` 都會寫操作收據。它們只處理
Docker label `com.docker.compose.project` 等於該紀錄專案的容器與網路；網路上若有其他專案的
容器，回報 `teardown_network_shared`，不移除任何東西。`stop-gateway` 在 Docker
停止命令失敗或逾時時仍會嘗試強制移除，收據以 `active_changed` 記錄是否移除了
active pointer。

只有啟用 native 公開入口時，需要在 `stop-gateway` 前
[停用入口並解除 APISIX 的共用網路連線](../guide/operations.md#stop-native-public-entry)。
待相容的 gateway 啟用後，[重啟入口、恢復 HTTPS 並驗收](../guide/operations.md#restore-native-public-entry)。

### 停止舊 catalog slot

catalog 資料配方改變時，`stage-catalog` 在 `catalogs/` 開新的 slot：OpenSearch、Fess
與 Ollama embedding 三個容器，Compose project 為 `depositar-ai-catalog-<slot>`。舊
slot 不會自動停止，仍占用記憶體；主機重開後 Docker 也會把它帶起來，`recover-runtime`
因此回報 `runtime_recovery_project_unknown`。停機順序的 `activate-gateway` 成功、舊
release 已以 `stop-release` 停止（切換後以 `--end-rollback` 結束回退期），且確定不再
回退到舊 slot 後，在新版本的 checkout 執行：

```sh
python3 scripts/depositarai.py --config "$product_config" \
  stop-catalog --catalog OLD_CATALOG_SLOT
```

slot 名稱是 `catalogs/` 下的目錄名（bundle 與配方 revision 各取前 12 碼）；`status`
的 `catalog_slots` 列出全部與已停止的 slot。

命令在 product lock 下讀紀錄並以唯讀 Docker 查詢核對；寫入操作收據前任何一項不符
都拒絕，不改動任何東西：

1. 沒有切換紀錄或 `started` 收據。
2. slot 有 `plan.json` 與完成的 `runtime.json`；已有的 `stopped.json` 須與這次相同。
3. 沒有紀錄使用這個 slot。紀錄寫到 slot 的 Compose project 或 `catalogs/<slot>/`
   路徑就算使用：`active.json`、`gateway/`、`gateway-standby/` 與它們指向的
   release，`releases/` 下的任何 release，`release-candidate.json`、
   `index-candidate.json` 與 `query-candidate.json`。`candidate.json` 只寫 bundle；
   slot 的 bundle 與它相同，而 `index-candidate.json` 還沒把它綁到別的 slot 時也算
   使用，因為下一次 `prepare-index` 可能選到這個 slot。
4. 不等待地取得該 slot 的 catalog 操作鎖（`data/state/operations.lock`）。
5. 主機上該 project 正好是 `runtime.json` 的三個容器，容器 ID、Compose label 與映像
   ID 都相符。`_search_backend` 網路的 ID 相符，且所有狀態的容器都沒有外部引用，
   包含 `created` 和 `exited`。已有驗證相符的 `stopped.json` 時，尚存的容器與網路
   必須屬於這組紀錄，且尚存容器都已停止。

通過後寫入 `stop-catalog` 收據，依 Ollama embedding、Fess、OpenSearch 的順序停止
容器，確認都已停止後在 slot 寫入 `stopped.json`。接著依相同順序移除停止的容器，
再次按名稱與 ID 核對所有容器的網路引用後，移除專用 bridge。CLI 輸出的
`schema_version` 升為 2，`stopped_container_ids` 列出本次停止的容器，
`removed.container_ids` 與 `removed.network_id` 列出本次移除的資源。
`kept` 保留 `record` 與 `volume`，移除舊欄位 `kept.container_ids` 與
`kept.network_id`。`runtime.json` 和 `stopped.json` 保留作為歷史證據。

移除失敗時可用同一命令完成剩餘工作。由舊版命令停止而保留網路的 slot 也可用相同流程
核對和移除。先前以 Compose `stop` 人工停止的 slot 會先補上 `stopped.json`。

已停止的 slot 在退役前仍計入 16 個 slot 的上限。釋放 slot 與重建步驟見
[退役已停止的 catalog](../guide/operations.md#retire-catalog-slots)。之後的
命令若選到已停止的 slot（例如回到舊配方的 `stage-catalog`），catalog 核對會因容器未
執行而拒絕，不會自動啟動它。較舊的 operator checkout 不認得 `stop-catalog` 收據；
回到那些版本前先執行 `retire-receipts`。

| `error_code` | 含義與下一步 |
|---|---|
| `catalog_stop_unknown` | slot 名稱格式不符，或 `catalogs/` 下沒有這個 slot。 |
| `catalog_stop_runtime_unrecorded` | slot 沒有完成的 `runtime.json`，本命令無法核對它的容器。 |
| `catalog_stop_records_invalid` | slot、release、gateway 或候選紀錄無法讀取或不符、`stopped.json` 與這次不同，或路由中的 release 沒有 slot 紀錄。 |
| `catalog_stop_routed` | 路由中或待命的 release 使用這個 slot，或 `active.json`、gateway 紀錄寫到它。 |
| `catalog_stop_release_referenced` | 其他 release 或 `release-candidate.json` 寫到它；不再需要那個 release 時先以 `stop-release` 停止。 |
| `catalog_stop_candidate` | `index-candidate.json`、`query-candidate.json` 或尚未綁定的 `candidate.json` 使用它。 |
| `catalog_stop_switch_open`、`catalog_stop_operation_started` | 切換紀錄未收尾或有 `started` 收據；依[切換 gateway](#切換-gateway)或故障診斷處理。 |
| `catalog_stop_busy` | 另一個 catalog 操作正持有該 slot 的鎖；等它結束再執行。 |
| `catalog_stop_runtime_changed` | 容器、映像、Compose label 或網路與 `runtime.json` 不符，例如容器被移除或重建；不接手，回到原部署步驟調查。 |
| `catalog_stop_container_state_ambiguous` | 容器暫停、重啟中或 dead；等狀態穩定後再執行。 |
| `catalog_stop_clients_attached` | slot 的網路上還有其他容器，例如未記錄的 release API。 |
| `catalog_stop_failed` | 其他讀寫或 Docker 錯誤；在收據之後發生時收據為 `failed`。查明後重新執行。 |

### 映像來源保留

`build-images` 在 `image-builds/` 為每個版本保留 `source-<revision>/` 與
`stage-started`、`stage-complete`、`image-complete` 三份紀錄。`image-builds/` 最多
16 個版本；第 17 個版本回報 `image_staging_retention_limit`。

`retire-images` 在 product lock 下把沒有紀錄使用的版本移到
`state_root/retired-images/NNNN/`，並寫入 `retired.json`。每個讀取 staged 紀錄的
命令都從同一 state 的紀錄取得版本，下列紀錄寫到的版本一律保留：

| 紀錄 | 讀取該版本建置紀錄的命令 |
|---|---|
| `image-candidate.json` | `start-inference`、`start-release`、`prepare-gateway`、`activate-gateway`、`package-product` 與共用後端 provider，讀最新的建置 |
| `active.json` | 在路由中的 release 旁邊啟動新 release 時，讀路由中版本自己的建置 |
| `releases/` 的 slot、`gateway/`、`gateway-standby/`、`release-candidate.json` | 回退期間的 `switch-gateway` 讀待命舊版本自己的建置；release 可能沿用其他版本建置的推論映像，由下一列保留 |
| `inference/` 的 slot、`inference-candidate.json` | 推論服務的原始建置版本；只改網站的更新會繼續使用比網站舊的推論映像 |

沒有任何紀錄寫到的版本不會被任何命令讀取。輸出的 `sources` 是這次移走的版本，
`kept` 是保留的版本與寫到它的紀錄，`staged` 是剩下的數量。保留的版本本身達到 16 個
時，先停止不再需要的 release 或推論服務。退役紀錄放在 `retired-images/`，不放在
`retired/`，所以回退到較舊版本後，它的停止與切換命令仍能使用 `retired/`。

拒絕時不移動任何東西：

| `error_code` | 含義與下一步 |
|---|---|
| `image_retention_operation_incomplete` | 有 `started` 操作收據，可能有建置中斷；先查明該操作 |
| `image_retention_switch_open` | `gateway-switch/` 存在；先依切換中斷的步驟恢復 |
| `image_retention_provider_managed` | 無法確認 state 目錄及其祖先的安全性 |
| `legacy_dual_host_state` | state 仍有舊雙主機紀錄，依[升級手冊](../guide/operations.md#legacy-dual-host-state)封存 |
| `image_retention_unknown_state` | `image-builds/` 有不屬於 staged source 的項目或類型 |
| `image_retention_partial_source` | 某版本只有部分來源或紀錄，通常是來源 staging 中斷；`build-images` 對該版本也回報 `image_staging_partial_source_state`。保留紀錄並查明原因 |
| `image_retention_reference_invalid` | 上表的紀錄無法讀取、缺 `revision`、slot 名稱不明，或 slot 有檔案卻缺第一份紀錄（`started.json`、`intent.json`） |
| `image_retention_retired_state_invalid` | `retired-images/` 有不明項目、多個未完成的退役，或未完成的退役與 `image-builds/` 不一致 |
| `image_retention_failed` | 其他讀寫錯誤；若已開始移動，見下段 |

每個版本依 `stage-started`、`image-complete`、`stage-complete`、來源目錄的順序移動，
完成後才寫 `retired.json`。中途中斷時，`build-images` 會把該版本視為不完整而拒絕；
下次執行 `retire-images` 先完成那個沒有 `retired.json` 的項目（輸出 `resumed`），
再退役其他版本。

`build-images` 失敗時，CLI 以 `error_code` 回報 `image_staging_*` 固定碼，例如
`image_staging_retention_limit`（版本數已滿）、`image_staging_partial_source_state`
（該版本的 staging 不完整）、`image_staging_unknown_state`（`image-builds/` 有不明
項目）；其他碼表示來源、紀錄或建置結果與預期不符。讀取 staged 紀錄的其他命令遇到
相同問題時回報相同的碼。

### 撤下資料集

| 命令 | 效果 |
|---|---|
| `check-visibility` | 查證來源已不公開的資料集並加入撤下清單，再次公開的自動項目移出；有變更才寫收據；來源異常時不改清單並以 1 結束 |
| `withdraw-dataset --dataset-id UUID` | 人工撤下一筆 catalog 中的資料集，直到 `restore-dataset` |
| `restore-dataset --dataset-id UUID` | 從撤下清單移除一筆資料集 |

清單由 conversation API 在每個請求讀取，換版或回退都繼續套用。判定規則、排程與
故障處理見[資料新鮮度與撤下](DATA_FRESHNESS.md)。

### 每日更新 catalog

```sh
python3 scripts/depositarai.py --config "$product_config" refresh-catalog \
  --max-missing 20 --max-changed 200
```

在路由中版本的 clean checkout 執行，持有同一 product lock 串接：`sync`（以路由中的
bundle 為基準、略過 TTL）、`stage-catalog` 其餘步驟、`prepare-query`、`build-images`，
然後：

- 推論 slot 不變（`build-images` 的 `inference_slot.new_slot_required` 為 `false`）：
  `start-release`（在舊 release 旁邊，使用新 catalog）、`prepare-gateway`、
  `switch-gateway`，再以 `stop-release --end-rollback` 停止舊 release；網站只在
  交換 gateway 時中斷；
- 推論 slot 要換時預設暫停。人工維護可在開始更新時加上
  `--inference-policy allow-outage`；
  有可辨認的舊推論 slot 時，依序執行 `stop-gateway`、`stop-release`、
  `stop-inference`、`start-inference`、`start-release`、`prepare-gateway`、
  `activate-gateway`。已啟用 native 公開入口時，依
  [停機維護規則](DATA_FRESHNESS.md#安全規則)在停機前解除入口的共用網路連線，
  並在 gateway 啟用後恢復入口與 HTTPS、完成驗收。

最後以 `stop-catalog` 停止舊 release 使用的 slot。既有步驟各自保留操作收據，
`catalog_refresh` 摘要記錄失敗步驟與錯誤碼。排程、安全規則、最長延遲與故障處理見
[資料新鮮度](DATA_FRESHNESS.md#每日更新-catalog)。

| 參數 | 預設 | 含義 |
|---|---|---|
| `--max-missing` | `20` | 消失的資料集超過此數時暫停，範圍 0–100000 |
| `--max-changed` | `200` | 修改的資料集超過此數時暫停，範圍同上 |
| `--inference-policy` | `shared-only` | 沿用現役推論 slot；人工維護可指定 `allow-outage`，允許停站更換已知的舊推論 slot |
| `--deadline-seconds` | 無 | 整次 refresh 的時間預算（正整數秒）；剩餘時間不足以切換與清理時，在啟動新 release 或停止舊 gateway 前暫停 |
| `--profile-set`、`--profile-file`、`--profile-baseline-bundle` | 無 | 預設依來源身分沿用現役摘要。顯式匯入與 `sync` 相同，若既有文件的摘要有變則暫停 |
| `--max-passes`、`--wall-seconds` | `16`、`7200` | 與 `stage-catalog` 相同，只限制向量階段 |

- 同步前先確認收據容量，必要時退役已完成的收據。搜尋文件沒有變更或差異超過門檻時，
  寫一份 `sync` 收據並保留 `candidate.json`。推論 slot 不相容、或時間不足以切換
  的暫停發生在候選準備之後，候選已是新 bundle。
- 輸出與 `state_root/catalog-refresh.json` 相同：`status`（`unchanged`、
  `refreshed`、`skipped`、`paused`、`checkpoint`、`failed`、執行中為 `running`）、
  `steps`、`diff`、`sync_run`、`path`（`switch` 或 `outage`）、`outage_started_at`、
  `outage_seconds`，以及暫停的 `reason` 或失敗的 `failed_step`、`error_type`、
  `error_code`、`site_offline`。切換時 `outage_started_at` 是 `switch-gateway`
  開始的時間，`outage_seconds` 是它自己量到的 gateway 中斷時間。
  上次失敗或中止的結果保留在 `last_failure`，直到某次結果為 `unchanged` 或
  `refreshed`。`status` 以 `catalog_refresh` 回報它。
- 旁啟的新 release 驗收失敗時，排程先寫入收據，再釋放 product lock 並執行與手動
  `start-release` 相同的身分核對及退役。現役繼續路由，退役只移除失敗 release
  及指向它的 release 候選紀錄。已備妥的新 catalog 和 query 候選可續用。
- `skipped`、`unchanged`、`refreshed` 以 0 結束，`paused` 與 `failed` 以 1，
  `checkpoint` 以 2。

本命令自己的錯誤碼：

| `error_code` | 含義 |
|---|---|
| `product_refresh_limits_invalid` | 門檻不是 0–100000 的整數；不取得 lock |
| `product_refresh_deadline_invalid` | 時間預算不是正整數；不取得 lock |
| `product_refresh_targets_invalid` | 候選的 index 紀錄沒有指向可辨認的 catalog slot |

### timeout、readiness 與併發

| 範圍 | 固定界限與含義 |
|---|---|
| metadata sync | 下載及重試共用 600 秒，並受更新剩餘時間限制。每個 HTTP 請求最多 30 秒，共用預算剩餘較少時取較短期限。DNS、連線、標頭與本文都計入 |
| `prepare-query` OpenSearch 核對 | 單一請求上限 20 秒，若共用期限剩餘較少則取剩餘時間；初始向量核對、投影、權限與最後全量核對共用 600 秒。向量快取匯出另有 600 秒 HTTP 預算；每份回應上限 32 MiB。 |
| app image build | workflow 4000 秒；單次 build 最多 900 秒，另有命令數與輸出上限 |
| inference／private release | workflow 1800 秒，模型完整 hash 與 Docker 操作共用 deadline |
| gateway prepare／activation | workflow 2400 秒，不是無限等待既有服務恢復 |
| 私有模型暖機 | 共用 300 秒；scope 最多 120 秒、planner 最多 180 秒 |
| conversation turn | `Slots(1)`，每個 API process 一次一個 turn；整輪最多 120 秒 |
| backend readiness | `Slots(1)`，單次 probe 最多 25 秒；只快取成功結果 30 秒 |
| reranker 排序 | GPU 一次一個排序；請求最多等 2 秒才回 busy，API 在一輪排序共用的 8 秒期限內重問，見[兩個 release 共用 reranker](#兩個-release-共用-reranker) |

process health、backend readiness、GPU residency 與完整 HTTP 搜尋各檢查不同條件。
不要以增加 API workers、重試使用者請求或延長搜尋 timeout 來掩蓋冷啟動／ownership 問題；
每個 process 各有 slot，增加 workers 並不維持全產品單一併發。

#### 兩個 release 共用 reranker

在路由中的 release 旁邊啟動新 release 時（手動更新或每日 `refresh-catalog`），兩個 API
共用同一個推論 slot 的 reranker。每個 API 一次只排序一輪，但兩個 API 的排序可能同時到達，
而 reranker 一次只跑一個。以下三層都有上限：短暫撞在一起的排序排隊完成，真的等不到才退回。

| 層 | 行為 | 上限 |
|---|---|---|
| reranker | 初次等槽超過等待上限時回 HTTP 503 `{"error": "busy"}`。首次取槽後估算所有 micro-batch 的總耗時，之後每批開始前再檢查該批。預算不足時回 HTTP 504 | `LOCK_WAIT_S` 2 秒。6 秒推論預算從首次取槽起算，受 8 秒請求期限限制。取槽後啟動 9 秒 watchdog |
| conversation API | 只有 reranker 自己的 busy 回覆可重問，暫停 0.25、0.5、1 秒。仍忙碌時保留檢索順序並回報 `rerank_busy`。逾時與其他錯誤分別回報 `rerank_timeout`、`rerank_unavailable` | 每輪排序共用 8 秒（`REQUEST_DEADLINE_S`）。暫停前後都檢查暫停後的剩餘時間，須超過 2 秒才可重問。剩餘時間無法再等槽時保留 `rerank_busy`，期限耗盡時回報 `rerank_timeout` |
| release 驗收 | 排序因 `rerank_busy` 退回的那一輪，和 `degraded` 一樣以下一個 session 版本重送 | 兩者共用 5 次重送與 90 秒；最後採用的那一輪仍須 `rerank_status` 為 `applied`，其他退回原因立即失敗 |

這些等待都在既有期限內，不延長搜尋 timeout，也不用來掩蓋冷啟動或 GPU ownership 問題。

改動這些上限時，升級方式取決於程式所在的映像：

| 改動 | 所在映像 | 升級方式 |
|---|---|---|
| reranker 的等待（`search/reranker/server.py`）或 `search/reranker/contract.py` 的上限 | reranker，屬於推論 slot 的來源 | `build-images` 回報 `inference_slot.new_slot_required` 為 `true` 時，依[停機順序](../guide/operations.md#gateway-outage-order)更換 `to_stop` 所指的推論 slot，含 native 公開入口停用及恢復步驟；排程會暫停並保留現役網站 |
| API 的重問（`search/api/worker.py`、`search/api/retrieval/engine.py`、`search/api/shared/backend.py`） | conversation API | 不換 slot：在舊 release 旁邊 `start-release`，再 `prepare-gateway`、`switch-gateway` |

同一版本兩邊都改時，以 reranker 為準走停機順序。回到改動前的版本同樣要換回原本的
slot。API 的重問次數、間隔與 `LOCK_WAIT_S`
也屬於 [shared request policy](SHARED_BACKEND.md#request-相容性與資源競爭)：改動後 policy
指紋不同，共用後端的 provider 與候選必須來自相同 policy 的版本。

### 公眾入口

`prepare-public-entry`、`up-public-entry`、`update-public-entry` 使用
`--entry-config`。同主機的產品另選 `--native-gateway`，
同主機的獨立網站則提供 `--release-compose` 及兩個網站映像。
`rollback-public-entry` 只接受 `--entry-config`，供獨立網站回退。
這些命令與 `restore-product` 都不使用產品 `--config`，混用時 CLI 會拒絕。

同主機的公眾入口經 native gateway 的公開 listener 使用現役 BFF，入口自己的
APISIX、Anubis 和 Redis 配額會跨 release 切換保留。請在產品設定填入
`native_public_entry`，指向同一份入口設定；切換與回退使用 `switch-gateway`。
獨立網站以同一版本的 BFF／Nginx 映像成對更新，更新期間暫停入口並保留 Redis 配額。
設定、HTTPS 與瀏覽器驗證前置條件、配額及更新用法見[公眾入口](PUBLIC_ACCESS.md)。

## 產品素材打包

`package-product` 需要目前的 metadata candidate、prepared catalog plan，以及完成的
app／catalog image 收據與本機映像。命令不下載新快照、不啟動 catalog 或網站：

```sh
python3 scripts/depositarai.py --config "$product_config" package-product \
  --destination /absolute/private/packages/product-v1 \
  --scanner /absolute/private/tools/gitleaks
```

`--destination` 必須是不含 `..` 的絕對路徑且尚未存在；不能與 repository、state 或
模型目錄重疊。父目錄須已存在、由操作帳號擁有且為 `0700`。
`--scanner` 使用 [private release](SOURCE_PACKAGE.md) 指定的 Gitleaks 與 reviewed
history policy；來源先通過 exact Git／archive／CLI roundtrip，才匯出素材。

| 產物 | 內容 |
|---|---|
| `source/` | clean committed source、Git history bundle 與來源掃描證據 |
| `metadata/` | 已封存 metadata bundle 與 manifest |
| `models/` | 固定模型清單與經完整 hash 核對的內容 |
| `images.tar` | 四個 app images、Fess、OpenSearch、catalog admin、hash helper、共用 Ollama 的映像素材 |
| `catalog-images.json` | 原 catalog revision 的映像收據，供明確選擇本機 prebuilt images |
| `package.json`、`SHA256SUMS` | 固定 schema 的素材身分、來源與 checksum |

包內不含真實 product config、password、API key、host paths、Docker inspect 原文或
已建好的索引 snapshot。`--external-models` 省略模型 bytes 並標為 external；
接收者仍需另備相同模型內容，不能把這種包當完整素材交接。

若重用相容 catalog，package 頂層 revision 是當前 app source；catalog 與
`catalog-images.json` 保留原 catalog revision，不重新標記舊映像來源。
只有 payload、checksum、source 與 image authority 最後核對成功，才發布 `package.json`。
失敗目的目錄保留診斷，不覆寫、不自動刪除或續寫；修正原因後改用新的目的目錄。

使用既有 prepared slot 與本機映像，且已完成本 slot 的 catalog-admin image 與
`admin-image.json` 核對時，可明確避免重新 build／pull：

```sh
python3 scripts/depositarai.py --config "$product_config" start-index \
  --prebuilt-images /absolute/private/packages/product-v1/catalog-images.json
```

該收據須為操作帳號擁有的 `0600` regular file，禁止 symlink／hardlink。
缺映像或 admin evidence、source／project 不符、runtime 或 inspect 不符時直接失敗，
不回退成線上 build。`catalog-images.json` 本身不補建這些前置素材。
從包選用原 catalog revision 時，`prepare-index --catalog-revision EXPECTED_CATALOG_REVISION`
或 `stage-catalog --catalog-revision EXPECTED_CATALOG_REVISION` 仍須通過資料來源相容性檢查。

`restore-product` 不需 product config；預期 revision 與 manifest SHA256 必須從可信管道
另行取得，不能把包內自述當成信任依據。詳細參數、來源還原與大素材保留規則見
[離線還原](PRODUCT_RESTORE.md)。素材包不建立 runtime authority，不 load images 或恢復
索引；`runtime_install_verified=false`、`registry_identity_restore_verified=false`、
`install_complete=false` 明確區分素材齊全與整套安裝完成。

## 退出碼與故障處理

CLI 成功結果以 JSON 寫入 stdout；被捕捉的操作錯誤以安全摘要寫入 stderr。
錯誤摘要可附固定的 `error_code` 與受允許的診斷欄位。秘密、catalog 文字、原始 Docker
output 和上游例外訊息都留在輸出之外，其他錯誤使用 `product_operation_failed`。
Release 以摘要碼取代元件錯誤時，若被直接取代的錯誤帶有同樣受允許的固定碼，
另以 `cause_code` 公開，例如 `error_code=release_verification_failed`、
`cause_code=inference_gpu_ownership_blocked`。
產品生命週期（`ProductLifecycleError`）、gateway 準備（`gateway_*`）、gateway 啟用
（`gateway_activation_*`）與 gateway 切換（`gateway_switch_*`）的固定代碼都會出現在
`error_code`，例如 `gateway_partial_state_recovery_required`。`switch-gateway`
重用的準備、啟用步驟與旁邊啟動檢查保留各自的代碼，例如
`gateway_activation_http_acceptance_blocked` 或 `release_peer_runtime_changed`。
`gateway_switch_journal_open` 表示上一次切換沒有完成，依上文的中斷處理恢復；
`gateway_switch_standby_required` 表示這個 checkout 沒有準備好的待命設定，先執行
`start-release` 與 `prepare-gateway`。`switch-gateway --resume`／`--abort` 回報
`gateway_switch_journal_required` 表示沒有中斷的切換；
`gateway_switch_recovery_revision` 表示 checkout 不是該命令要服務的版本。這兩個
命令重用切換步驟時，`gateway_switch_standby_changed` 指要服務版本的設定，
`gateway_switch_routed_changed` 指另一個版本的設定。
參數／缺少設定等 argparse 錯誤使用一般 CLI 用法訊息，不是操作結果 JSON。

啟用指標寫入後，若操作無法完成，會回報 `recovery_required` 與
`error_code=product_activation_outcome_unconfirmed`。`active_changed=true` 表示本次
呼叫已完成指標寫入；`null` 表示曾嘗試寫入，但持久化結果待確認。兩者保留原始
操作紀錄，不自動重跑啟用。這是本次指標寫入的證據；服務與路由狀態仍須另查。

| 退出碼／狀態 | 下一步 |
|---|---|
| `0` | 指定命令完成；`up-private` 成功為 `gateway_active`，單獨的 `vectors-complete` 不代表網站已啟用 |
| `2` 且 `status=checkpoint` | 向量預算正常停止；確認同一來源／資料與乾淨 checkpoint，再續跑 |
| `2` 且只有 CLI 用法訊息 | 修正參數；不可當成向量 checkpoint |
| `1`、`blocked` | 修正列出的主機、模型、儲存或權限條件，再執行檢查 |
| `1`、`failed`／`recovery_required` | 停止後續操作，保留 stderr、state、intent 與 helper/runtime 證據，先查明原因 |
| `1`、`anomaly` | `check-visibility` 發現過多缺漏，未改撤下清單；先確認來源狀態 |
| `1`、`paused` | `refresh-catalog` 未更新；依 `reason` 處理，見[資料新鮮度](DATA_FRESHNESS.md#結果與故障處理) |
| `1`、`deployment_failed` | 公眾入口部署失敗，未自動回退；確認入口已停止，保留 pending，依[公眾入口指南](PUBLIC_ACCESS.md#更新與人工回退)人工回退或重試首次啟動 |

### 故障診斷與人工停用

先停止提交後續操作，以原設定查詢本地證據：

```sh
python3 scripts/depositarai.py --config "$product_config" status
```

此命令不呼叫 Docker、GPU 或線上服務。保留失敗命令的 stderr、Git revision、
設定與 state 目錄；核對 `operations` 的命令、來源及 `status`，再比對該步驟的
native intent、完成紀錄、容器與網路身分。設定、憑證及原始 Docker 輸出留在私有
位置，不貼入公開 issue。`doctor` 會接觸 Docker、GPU 與模型，不是這個本地檢查的替代。

| 本地證據 | 可以做的下一步 |
|---|---|
| 在建立操作收據與 native intent 前失敗 | 修正參數或前置條件後，再執行原命令。 |
| 已捕捉的 `failed` 操作，沒有 `started` 收據 | 依該命令的 native 證據判斷；只有符合原控制器前置條件的分段命令能繼續，不能直接重跑整套啟用。 |
| 任何 `started` 操作收據 | 同一 state 的產品變更命令都會拒絕，包含 `reconcile-index`。切換紀錄仍在時，被中止的 `switch-gateway` 收據由 `switch-gateway --resume`／`--abort` 結束，見[切換 gateway](#切換-gateway)；其他收據沒有解決的 CLI，保留原狀，安排人工診斷。 |
| inference、release 或 gateway 有不完整的 native intent／完成紀錄 | 原控制器不接管或重建；目前沒有 partial start／activation 的修復入口。 |
| 完成紀錄仍在，但容器已停止或 process 已重新啟動 | 在路由版本的 checkout 執行 `recover-runtime`，見[重新啟動後恢復 runtime](#重新啟動後恢復-runtime)。`start-inference`、`start-release` 的重用只核對原本仍在執行的 process，不是 restart 命令。 |
| activation 失敗或 pointer 寫入結果不確定 | 一起核對 gateway intent、路由與實際容器；missing pointer 或 `active_changed=false` 仍可能已有路由流量。 |

`failed` 是已捕捉的失敗，`started` 則可能是中斷或持久化結果不確定。成功執行後續
命令不會刪除歷史失敗；`status` 仍可能回報 `operation_failed`，`up-private` 也仍會
因歷史 `failed`／`started` 拒絕。改用新的 `state_root` 不是服務隔離方式：相同
bundle／來源仍可能產生相同 Docker project，不能藉此繞過既有 runtime。

#### 向量 checkpoint

正常 checkpoint 的 journal 與 helper cleanup 完整時，保持相同設定、來源與
candidate，直接續跑向量，不重新同步資料：

```sh
python3 scripts/depositarai.py --config "$product_config" build-vectors
```

完成後依原分段流程繼續應用準備與啟用。若仍是乾淨的 catalog-only state，也可
再使用 `up-private`，但它與 `stage-catalog` 都會先執行 sync。範本的
`cache_ttl_seconds=0` 不重用 TTL cache；重新下載可能改變 candidate，因此若要
重新 staging 同一輸入，須使用同一份已保留且身分相符的 `--snapshot`，並核對結果。
Snapshot 仍會重新建置 metadata，不能替代 sealed bundle 或跳過 journal 檢查。

#### 已捕捉的匯入失敗

只有原匯入已被捕捉為 `failed`、沒有任何 product `started` 收據，且原設定、來源、
candidate、catalog runtime 與 native journal 可正常核對時，才使用明確的 inventory
核對入口。先確認沒有殘留的執行中 helper，再執行：

```sh
python3 scripts/depositarai.py --config "$product_config" reconcile-index
```

它可能建立有界的唯讀 helper 與本地收據，不重新匯入 metadata；只有完整且一致的
inventory 才接受為 `status=completed`、`result.status=reconciled-active`。
確認此結果後，才執行前述 `build-vectors`。若 inventory 不完整、helper 未清理或
紀錄不符，維持停止狀態；這個命令不修復部分匯入，也不解決 product `started`
收據。成功 reconcile 保留歷史失敗，不能據此改用 `up-private`。

#### 人工維護停用

目前沒有整套產品 stop 命令。確實需要先停服務時，由維護者先確認沒有進行中的
產品或 catalog 變更，再核對 persisted Compose、exact project、容器 ID、映像與
mounts 都屬於這次部署，才使用該 project 的原生 Compose `stop`（不是 `down` 或
`rm`，容器須保留）。依 gateway、CPU release、inference 的順序停用，可保留
catalog、容器、網路及資料。獨立前端的 `scripts/search-web.sh down` 不管理這些產品
project。

只有啟用 native 公開入口時，在停止產品 gateway 容器前先
[停用外層 HTTPS 轉送並移除獨立入口的容器](../guide/operations.md#stop-native-public-entry)。

恢復服務時在路由版本的 checkout 執行 `recover-runtime`：它依順序只啟動這些停止的
容器，重新驗收後寫入新的 runtime epoch，見
[重新啟動後恢復 runtime](#重新啟動後恢復-runtime)。不能刪除 intent、改寫收據，或
直接執行 Compose up／start 來繞過檢查。

若維護前停了 native 公開入口，等 `recover-runtime` 成功且私有網站正常後，
[重啟入口、恢復 HTTPS 並驗收](../guide/operations.md#restore-native-public-entry)。

Catalog 核對容器、網路、映像與儲存身分，沒有 process-start 封存規則。同 ID 的
catalog 容器恢復健康可能通過原驗證，但不代表下游已重新驗收；catalog 重新啟動後
同樣執行 `recover-runtime`。已有 API lease 時，不能用 baseline
`start-index`／`start-inference` 取代包含 client 的 release 驗證，更不能過濾額外
peers 來通過檢查。

產品操作採 nonblocking lock；同一 state 正在操作時，不另開另一個命令競爭。
product 操作收據最多 128 筆、catalog slots 最多 16 個、staged 映像來源最多 16 組、
向量歷史最多 128 輪，沒有自動 prune；只有 `refresh-catalog` 會在容量不足時移走已完成的
收據。`stop-catalog` 移除舊 slot 的容器和網路，保留的 slot 紀錄仍計入上限。達上限時先規劃封存與明確退役，不能手動刪 lock／receipt 或
`docker rm -f` 來跳過狀態檢查。
SIGKILL 可留下 started intent；失敗收據不會改寫成成功，也不會套用其他 commit 的完成紀錄。

模型／來源／mount／network identity 不符時回到對應準備步驟調查，不能改 digest 或
放寬 peer 檢查；部分 start、build、query 或 activation 狀態不應直接重試。

### 私有 runtime 驗證錯誤碼

CLI 可回報以下固定 `error_code`，協助定位原 owner 拒絕的原因。
推論與 release 類錯誤碼僅適用於 `up-private`、`start-inference`、`start-release`、
`prepare-gateway`、`activate-gateway` 與 `recover-runtime`；catalog 類（`catalog_*`）
在任何命令都會回報。只有 `release_verification_failed` 與
`release_acceptance_probe_failed` 這兩個摘要碼會附上 `cause_code`：取被它直接
取代的錯誤，且該錯誤的固定碼要通過同一份允許清單。其他錯誤不從 exception chain
推論原因，因為 chain 只表示當時正在處理哪個錯誤，不代表它造成了後來的失敗。例外
訊息、路徑與其他參數一律不輸出。`inference_recorded_slot_holds_gpu` 可以附上符合
格式的 slot 名稱。`prepare-query` 的投影傳輸錯誤可以附上兩個固定分類欄位。
沒有細項碼時，仍依失敗步驟與私有紀錄調查。
這些診斷不授權重啟、認領或改寫完成證據。

| `error_code` | 含義與下一步 |
|---|---|
| `catalog_runtime_not_healthy` | Catalog 容器未執行、暫停、OOM 或健康狀態不符；核對實際服務狀態與資源。 |
| `catalog_requires_exactly_three_services` | Catalog 容器數量不等於三個；核對 project 與三個預期服務，不刪容器來補齊條件。 |
| `catalog_runtime_receipt_changed` | 即時容器、網路、映像或完成紀錄不一致；保留原收據，核對部署來源與 ownership。 |
| `catalog_projection_transport_failed` | 投影請求的 `phase` 為 `mapping`（讀寫映射）、`update`（批次更新）、`refresh`（更新可見性）或 `verify`（分頁全量核對）。`transport` 為 `timeout`（請求或共用期限）、`refused`（連線遭拒）、`reset`（連線或回應中斷）、`too_large`（回應超過上限）或 `other`。排除原因後可依上文的身分與 client 條件重跑。 |
| `catalog_query_identity_changed` / `catalog_query_receipt_changed` | Catalog 身分或操作收據無法通過比對。保留原收據，核對 slot、索引與向量證據。 |
| `catalog_query_recovery_required` | 無法證明未完成紀錄或既有權限可由這次操作撤銷。保留歷程和權限，核對私有紀錄。 |
| `catalog_runtime_network_peers_changed` | Catalog 的 backend 網路成員不是只有 catalog 自己的 Fess 與 OpenSearch。最常見的原因是已有 release 以 client 身分接上這份 catalog：`prepare-query` 只接受沒有 client 的 catalog，所以網站上線後從新 checkout 執行它會被拒絕。只改程式、catalog 沒變時不必重跑 `prepare-query`，既有查詢權限仍然有效，`start-release` 會在 client 接著時重新核對它；依序執行 `build-images`、在舊版本旁邊 `start-release`、`prepare-gateway`、`switch-gateway`（見[部署與維護](../guide/operations.md)）。沒有 release 接著卻出現此碼時，查明多出或缺少的容器，不要把容器移出網路來通過檢查。 |
| `inference_runtime_resource_or_health_changed` | 推論的資源或程序健康條件不符；此碼未細分停止、OOM、重啟或資源漂移，須核對私有 runtime。 |
| `inference_runtime_network_peers_changed` | 推論網路的身分、屬性或完整 peer 集合不符；先確認 baseline 或 lease-aware 流程，不隱藏 peer。 |
| `inference_runtime_snapshot_invalid` | Runtime snapshot 結構不符；核對檢查來源與 Docker 格式，不以空集合代替失敗查詢。 |
| `inference_gpu_ownership_blocked` | GPU ownership 檢查拒絕目前主機狀態；核對完整容器、掛載及 GPU 程序快照。此碼不細分拒絕原因，不透傳私有 inspect 輸出；不可過濾容器或放寬檢查來通過。 |
| `inference_recorded_slot_holds_gpu` | 只有 `start-inference` 啟動新 slot 時回報：GPU 只由同一 state 另一個已登記推論 slot 的容器占用。報告另含 `inference_slot_to_stop`；`stop-release` 之後對它執行 `stop-inference`，再重跑。 |
| `inference_partial_state_recovery_required` | 啟動紀錄不完整；保留 slot，不重送啟動或刪除 intent。 |
| `inference_completed_runtime_changed` | 現行 runtime proof 不再等於完成證據；核對容器、網路與 process start，不補寫新的 digest。 |
| `inference_start_identity_changed` | 原啟動身分與目前來源、映像或模型契約不一致；回到原 slot 與來源查明差異。 |
| `release_acceptance_blocked` | 暖機、API 版本、readiness 或兩輪搜尋驗收未通過。依[暖機或驗收失敗後清理](../guide/operations.md#failed-release-cleanup)確認是否可重試。 |
| `release_acceptance_invalid` | 驗收回報的結構或識別資訊不符；核對 operator 與應用介面版本，不放寬欄位檢查或補寫成功收據。 |
| `release_acceptance_probe_failed` | 容器內驗收程式無法執行，或其回報未通過結構驗證。核對映像是否包含驗收相依模組，並參考[暖機或驗收失敗後清理](../guide/operations.md#failed-release-cleanup)。 |
| `release_operation_deadline` | Release 的剩餘期限不足以啟動新 slot，或查核未能在操作期限內完成。兩邊 catalog 的 OpenSearch 查核共用此期限。啟動途中超時時，依部分啟動的復原流程處理。 |
| `release_verification_failed` | Release 流程中某個元件拒絕了目前狀態，但沒有自己的 release 碼；先看 `cause_code`（例如 GPU ownership、runtime 或驗收碼），保留失敗 slot。 |
| `release_peer_*` | 在路由中的舊 release 旁邊啟動被拒絕：舊 release、gateway 或其紀錄與啟用時不符（`records_invalid`、`runtime_changed`、`image_changed`、`gateway_changed`），舊 release 的 catalog 無法從它封存的 plan 驗證或與其查詢權限紀錄不符（`catalog_unverified`、`catalog_changed`），兩者在同一個 catalog slot 卻記錄不同的 catalog（`catalog_not_shared`），兩者不共用推論服務（`inference_not_shared`），新版本產生 release 或 gateway 設定的方式與舊版本不同（`profile_incompatible`：新版本無法用自己的規則核對舊版本），或 `active.json` 改變或格式不支援。另一個 release 仍在 `gateway-standby/` 待命時回報 `standby_recorded`，切換紀錄存在時回報 `switch_open`。新版本自己或第三個 client 的問題保留各自的錯誤碼。不修改舊 release 來配合；共用條件不成立時改用停機更新順序。 |
| `release_runtime_*` | 執行中的 release 容器、網路、映像或掛載與計畫不符，名稱指出哪一項；核對實際容器與 compose 計畫，不修改容器來符合。 |
| `release_probe_*` | 容器內驗收程式的執行、期限或回報結構有誤；與 `release_acceptance_probe_failed` 一起出現時是它的原因。 |
| 其他 `release_*` | 啟動前後的身分、紀錄、期限或 inventory 檢查未通過，名稱指出哪一項；保留收據，查明原因後再用 `stop-release` 收拾失敗的 slot。 |

手動 `start-release` 或排程的 `start-release` 驗收失敗時，CLI 的 stderr 和
私有的失敗操作收據含 `acceptance_failure`。排程也將這些欄位記在 `catalog_refresh`
摘要。欄位如下。

| 欄位 | 含義 |
|---|---|
| `stage` | `warmup` 暖機、`api_readiness` API readiness、`first_turn` 首輪、`overview` 摘要、`second_turn` 次輪、`reset` 重設、`cleanup` 驗收 session 清理。網站探針未能回傳子階段時記為 `website_probe` |
| `code`、`elapsed_ms` | 允許清單內的錯誤代碼，及該階段經過的整數毫秒 |
| `http_status` | 可取得時記錄該階段最後一次請求的 HTTP 狀態 |
| `rerank_fallback` | 排序退回時記 `rerank_busy`、`rerank_timeout`、`rerank_unavailable` 或 `other` |
| `timeout_kind` | 可判定時記 `http`、`probe_deadline` 或 `command` |

先記下原始失敗。後續清理驗收 session 若也失敗，以同一欄位格式另記
`acceptance_cleanup_failure`。分類只含固定值與數字，無查詢內容、模型輸出、
HTTP 內文或 trace。另有候選 release 退役失敗時，CLI 的 `cleanup` 顯示
`stop_release_refused:<代碼>`，可和上述驗收欄位同時出現。

### 共用 Docker client 錯誤碼

`up-private`、`start-inference`、`start-release`、`prepare-gateway`、
`activate-gateway` 或 `recover-runtime` 回報下列 `error_code` 時，可依此表調查。這些固定碼來自私有 runtime
共用的 Docker client；`inference_` 前綴也適用於 CPU release 與 gateway。
上層控制器可能改用自己的錯誤摘要。錯誤碼描述失敗類別，服務狀態與副作用仍須
現場核對；先保留 state 與操作收據，定位失敗步驟，再決定恢復方式。

| `error_code` | 含義與下一步 |
|---|---|
| `inference_command_budget_invalid` | 呼叫端提供的命令數預算不合法。核對工具版本與呼叫端參數。 |
| `inference_client_guard_invalid` | 驗證 callback 設定不合法。由維護者檢查呼叫端程式。 |
| `inference_command_budget` | 本次命令將超過呼叫數上限，或執行前共用 deadline 已耗盡。檢查各步驟的耗時與呼叫累積。 |
| `inference_command_invalid` | runner 回傳型別不符契約。核對 stdout、stderr、退出碼的型別與 runner 版本。 |
| `inference_output_limit` | 單次或累積輸出超出限額。於私有環境找出產生大量輸出的步驟。 |
| `inference_command_timeout` | 命令回傳時已超過共用時限。查明該命令的副作用，再安排後續操作。 |
| `inference_command_failed` | 非零退出，或 runner 發生 `OSError`、`TimeoutExpired` 等例外。此碼未細分原因；從失敗步驟檢查 Docker 連線、權限與私有執行紀錄。 |
| `inference_image_inspection_invalid` | 映像查詢回傳結構異常。核對映像身分與 Docker 輸出格式。 |
| `inference_container_inventory_invalid` | ID 格式、編碼、唯一性或容器數不符合預期。核對該 project 的實際容器與 ownership。 |
| `inference_network_inventory_invalid` | 網路清單結構、名稱、唯一性或數量不符合預期。核對該 project 的實際網路與 ownership。 |

實作入口是 [CLI parser](../../search/operations/cli.py) 與
[operations modules](../../search/operations/README.md)。新增或調整命令時，同步維護此頁的
參數、副作用與退出碼；模組 ownership 與封裝規則見[共用模組與封裝邊界](SOURCE_REFACTOR.md)。
