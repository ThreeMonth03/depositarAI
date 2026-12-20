# 產品 CLI、設定與故障參考

現役站台部署、重啟後驗證與故障回復請依
[k3s 站台回復與交接](../guide/operations.md#k3s-recovery)操作。
本文保留本機 CLI、設定、重用條件與故障碼參考。元件與網路責任見
[私有 runtime](PRIVATE_RUNTIME.md)。舊 Compose 指令與流程使用
[原始版本的產品手冊](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/development/PRODUCT_LIFECYCLE.md)。其中的指令以該原始 checkout 為準。

## 配置與 GPU 分工

唯一範本：[product.example.json](../../deploy/env/product.example.json)。
複製到 Git 外的私有位置，替換所有路徑與 UUID；不要將真實設定或憑證放入 Git。

| 欄位 | 契約 |
|---|---|
| `schema_version` | 固定為整數 `2` |
| `catalog_storage` | 必填且固定為 `"docker-volume"` |
| `state_root` | 專用產品 state、metadata cache、操作收據及 catalog 準備目錄 |
| `api_model_root` | 已備妥的 Ollama scope／planner 模型快取 |
| `embedding_model_root` | 已備妥的 EmbeddingGemma 2 模型快取 |
| `reranker_model_root` | 已備妥的 reranker 模型與配置 |
| `gpus.scope` | 一個實體 GPU UUID，供用途／輸入分類 |
| `gpus.planner` | 恰有兩個實體 GPU UUID 的陣列，供搜尋條件解析 |
| `gpus.reranker` | 一個實體 GPU UUID，供候選重排 |
| `cache_ttl_seconds` | 必填整數 `0`–`3600`；填 `0` 關閉 TTL 重用，不是排程間隔 |

JSON 拒絕重複鍵、未知欄位與以字串代替數字。除上述基本配置外，支援下列選項。

| 選項 | 契約 |
|---|---|
| `model_digests`、`model_volume` | 選用完整模型摘要。使用 volume 時，由 `model_volume` 取代三個模型根目錄，並必須提供 `model_digests`。依[模型 volume 流程](../guide/operations.md#local-model-volume)準備。 |
| `session_project` | 同一 daemon 上的 session Redis 專案名，預設 `depositar-search-sessions`。見[第二套產品](../guide/operations.md#second-product-state)。 |
| `native_public_entry` | 公眾入口設定檔的路徑。使用 native 公開入口時，產品與入口命令指向同一份設定。 |
| `trace_directory` | 私有搜尋紀錄目錄。權限、同意與移除方式見[搜尋測試紀錄](SEARCH_TRACES.md#配置私有輸出)。 |
| `heartbeat` | 外部心跳設定。既有部署用[專用設定副本](../guide/operations.md#external-heartbeat)。 |
| `ai_concurrency` | API 與 Ollama 併發。預設全部為 1。欄位、範圍與切換方式見[AI 搜尋併發](../guide/operations.md#ai-concurrency)。 |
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
metadata、分析器字典、模型、配置與憑證仍使用受保護的私有路徑與 bind mounts。
`state_root` 可放在 home 下的專用子目錄，須符合上述權限與路徑限制。

CLI 建立並核對固定 volume identity；Compose 使用 external volume 與 `nocopy=true`。
不接受任意 volume 名稱、driver options，亦不自動認領同名舊 volume。
首次初始化的 ownership 證據與之後的 runtime 觀察分開：後者核對收據、目前 volume
metadata 與實際 mount，不重新執行 root 初始化，也不掃描索引內容。

local volume 使用 Docker daemon 的本機儲存，不會自動設定 quota 或備份。
容量須另計 metadata、保留版本、catalog 準備時複製的 embedding 模型、映像及交付包。
`doctor` 的 `available_bytes` 是檔案系統可用量，不代表個人或群組 quota 剩餘額度。
後續命令保持同一個 `state_root`；不要搬動目錄或修改收據來認領既有資料。

儲存或 bootstrap 配方變更需要新 catalog slot，使用封存 metadata 建立索引；
metadata builder 未變時，原有 sealed metadata 仍可核對後沿用。舊 bind 設定、state
與 runtime 收據不原地遷移；改用本範本及新的私有 state，保留原始資料供交接。
不要修改設定 marker、manifest 或完成收據來認領舊服務；詳見
[Catalog cache](CATALOG_CACHE.md#catalog-storage-and-bootstrap-changes)。

## 現在可用的入口

將 `product_config` 設為私有設定檔路徑。一般產品命令以 `--config` 指定它。

```sh
python3 scripts/depositarai.py --config "$product_config" doctor --deep
python3 scripts/depositarai.py --config "$product_config" status
```

`doctor` 核對 clean Git source、Docker／Compose、GPU inventory、儲存及固定模型條件。
Compose 至少為 `2.38.0`；NVIDIA runtime 註冊檢查不等於已完成 GPU 推論。
預設核對 manifest、小型配置 digest 與大型 blob 的存在／大小；`--deep` 才讀取大型
blob 並校驗 SHA256。它不安裝軟體、pull／build image 或修復主機；Docker visibility
probe 可能建立有界、無網路／無 GPU 的臨時容器，所需 probe image 必須已在本機。

`status` 讀取本地候選、操作收據、撤下清單與憑證到期資訊。請使用
[k3s 操作指南](../guide/operations.md#k3s-offline-prep)核對部署狀態。

### metadata 與候選索引

| 命令 | 用途與副作用 |
|---|---|
| `sync` | 下載或讀取公開 metadata，可匯入明確選取的既有資源摘要，建立 cache、封存資料包及 candidate；不改 live index |
| `prepare-index` | 封存與 candidate、catalog source 相符的隔離 CPU plan；不啟動服務 |
| `build-catalog-images` | 建置或重新核對 catalog／admin images 與完成收據；不啟動服務 |
| `start-index` | 啟動或核對 OpenSearch、CPU Ollama；可能 build／取得必要映像，不發布 ports |
| `build-vectors` | 在固定預算內建立向量或從乾淨 checkpoint 續跑 |
| `stage-catalog --existing-service` | 透過 k3s Job 預備 catalog，使用已佈建的索引和 embedding Service |

`sync` 接受 `--snapshot "$catalog_snapshot"`，
亦可使用 JSONL；離線快照不發下載請求，也不使用 TTL cache。沒有 `--snapshot` 時，
從固定公開來源匿名下載，依 CKAN ID 遞增且排除上一頁最後一筆，直到取得
`count=0` 的空頁。空頁回報仍有剩餘資料時，該次下載以 `source_page_missing` 失敗。
兩次獨立掃描都找到的資料須完全一致。最多 10 筆只出現在一輪的資料可逐筆查證，
每秒最多兩個請求。
`--force` 略過設定的 TTL，
不略過下載、資料或 digest 檢查。每日自動更新見[每日更新 catalog](#每日更新-catalog)。

明確選取的 CSV 欄名／PDF 有界節錄，可用 `--profile-set` 或重複的 `--profile-file`
封入同一份候選 catalog。
兩種選取方式都省略時，候選只包含 metadata。
原檔由離線的
`profile-resources` 準備；選取、數量限制與來源核對見[資源摘要](RESOURCE_PROFILES.md)。

摘要準備、封入 catalog、索引／向量建置與線上啟用是不同階段。`sync` 不修改
現役索引，`stage-catalog` 不啟用網站；搜尋只使用 API 實際綁定 catalog 的已索引內容。
來源已合併到 GitHub `main` 或候選已準備完成，都不能據此宣稱線上已有這些摘要。

首次同步不需要基準；之後預設與前次 staged metadata 比較，該基準不是 active catalog。
只有 `sync` 提供自訂基準，兩個參數必須一起使用：

將 `baseline_bundle` 指向已核對的封存 bundle。

```sh
python3 scripts/depositarai.py --config "$product_config" sync \
  --baseline-bundle "$baseline_bundle" \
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
線上同步是在一段時間內核對資料，離線快照會標為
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
超出範圍，或兩次掃描的實得筆數不同且缺項無法查證，回報 `source_count_changed`。
逐筆查證成功時，`source_consistency` 為 `two_reconciled_full_scans`。

| 欄位／觀測種類 | 時間語意 |
|---|---|
| `complete_online` | `started_at` 至 `completed_at` 包含兩次完整掃描，以及需要的逐筆查證。 |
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
重試次數及筆數差。

`sync` 的下載範圍是公開 dataset／resource metadata；CSV 欄名與 PDF 節錄需走上述
離線摘要流程。Metadata snapshot 不能證明來源現在仍公開；已撤下或轉私有的資料集由
[撤下清單](DATA_FRESHNESS.md)立即排除，不必重建。主機或儲存遺失時依
[從零重建](../MODEL_STORAGE_AND_RECOVERY.md#rebuild-from-scratch)處理。

全新的 `prepare-index` 會由 sealed source 建置 password-hash helper，將固定來源
qualified tag 與 immutable image ID 成對傳給內部 bootstrap helper。操作者使用
產品 CLI，不另拼接 bootstrap／Compose 指令；既有 security material 必須先核對
才能重用，不能手動改 hash 來繞過 provenance。

首次索引 volume 初始化使用已封存的 OpenSearch 映像。初始化與權限驗證
以無網路的短暫容器執行。預先提供對應 slot 的映像收據時，`start-index
--prebuilt-images` 只使用本機已核對的 immutable image IDs。

### 相容重用與向量預算

metadata bundle、manifest、document count 與資料產生來源相容時，`prepare-index`
可選用已完整完成的 catalog，保留原 `catalog_revision`；當前應用程式仍使用自己的
`source_revision`。詳細相容範圍見 [catalog cache](CATALOG_CACHE.md)。
重用前重新核對映像、字典、安全材料、Compose、runtime 和完整建置收據。
新索引以封存 dataset ID 為 `_id`。寫入中斷時，以同一候選重跑
`build-vectors`，逐批驗證現存文件並補齊缺少的文件。

資料 recipe 改變會產生新 slot；壞掉的證據、缺少原始 Git objects 或當前 partial slot
不會自動改選其他 slot。只改 host orchestration 不必然重建資料，但必須通過既有
相容性規則。query／release 仍須重新證明實際索引、向量、權限與 client lease。

請依[k3s release 回退](../guide/operations.md#k3s-release-rollback)操作。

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
| `deploy/config/opensearch/dictionary/mapping.txt` | 固定 analyzer 字典與其 SHA-256。 |
| `deploy/config/opensearch/dictionary/synonym.txt` | 固定 analyzer 字典與其 SHA-256。 |
| `deploy/config/opensearch/dictionary/en/stopwords.txt` | 固定 analyzer 字典與其 SHA-256。 |
| `deploy/config/opensearch/dictionary/en/protwords.txt` | 固定 analyzer 字典與其 SHA-256。 |
| `deploy/config/opensearch/dictionary/en/stemmer_override.txt` | 固定 analyzer 字典與其 SHA-256。 |
| `deploy/config/opensearch/dictionary/ja/mapping.txt` | 固定 content 複製欄位的 MinHash 字元 mapping。 |
| `deploy/config/opensearch/dictionary/SHA256SUMS` | 固定 analyzer 字典與其 SHA-256。 |
| `scripts/bootstrap-catalog.sh` | 初始化 slot、字典、embedding 模型與 OpenSearch 安全材料。 |
| `scripts/search-lib.sh` | 提供 bootstrap 的環境載入與前置條件檢查。 |
| `scripts/read_env.py` | 解析和驗證 bootstrap 與 Compose 使用的環境變數。 |
| `scripts/search_model_source.py` | 驗證 bootstrap 載入的固定 embedding 模型來源。 |
| `deploy/env/catalog.env.example` | 提供 slot 專用環境變數的範本與預設值。 |
| `deploy/config/opensearch/opensearch.yml` | 定義 OpenSearch 節點、儲存與安全設定。 |
| `deploy/config/opensearch/internal_users.yml.in` | 產生管理帳號的安全設定。 |
| `deploy/config/opensearch/roles.yml` | 定義索引角色與動作權限。 |
| `deploy/config/opensearch/roles_mapping.yml` | 綁定索引角色與服務身分。 |
| `deploy/compose/compose.catalog.yaml` | 定義服務映像、模型、掛載與索引 runtime 參數。 |
| `scripts/validate_catalog_compose.py` | 驗證展開後的 Compose 服務、掛載與隔離設定。 |

##### `BUILD_FILES`

Slot tooling 封存的 OpenSearch 建置來源。

| 檔案 | 納入原因 |
| --- | --- |
| `deploy/docker/opensearch/Dockerfile` | 定義 OpenSearch runtime 與密碼雜湊 helper 的建置方式。 |
| `deploy/docker/opensearch/.dockerignore` | 限定 OpenSearch 建置 context。 |
| `deploy/docker/opensearch/opensearch_healthcheck.py` | 定義 OpenSearch 啟動與可用性判定。 |

##### `DATA_FILES`

Bundle 生成、匯入、向量、投影與查詢權限的相容性輸入。Slot tooling 的封存範圍由前兩組清單定義。

| 檔案 | 納入原因 |
| --- | --- |
| `search/catalog/build/__init__.py` | 初始化離線 bundle builder package，並納入 builder 來源身分。 |
| `search/catalog/build/__main__.py` | 提供離線 builder 的 module 執行入口。 |
| `search/catalog/build/builder.py` | 組裝並發佈 bundle、manifest 與文件。 |
| `search/catalog/build/cli.py` | 將 builder 命令列參數轉為輸入與輸出設定。 |
| `search/catalog/build/codec.py` | 定義 bundle 的 JSON 編碼與資料驗證。 |
| `search/catalog/build/identity.py` | 計算 manifest 內的 builder 來源身分。 |
| `search/catalog/metadata.py` | 正規化 CKAN metadata，供 catalog 建置與載入驗證共用。 |
| `search/catalog/build/normalize.py` | 整理離線資源摘要與 Fess 文件。 |
| `search/catalog/regions.py` | 由標題或有地點提示的說明推定縣市及鄉鎮市區。 |
| `search/catalog/region_data/places.tsv` | 將官方地名和候選行政區綁定到 catalog 配方。 |
| `search/catalog/geo_data/boundaries-0.json.gz.b85` | 將地區範圍與詮釋資料中的幾何綁定到 catalog 配方。 |
| `search/catalog/geo_data/areas.json` | 固定縣市及鄉鎮市區名稱與鄰接關係。 |
| `search/catalog/geo_data/regions.json` | 將地區範圍與詮釋資料中的幾何綁定到 catalog 配方。 |
| `search/catalog/spatial.py` | 將地區範圍與詮釋資料中的幾何綁定到 catalog 配方。 |
| `search/catalog/build/policy.py` | 定義 builder 欄位、大小上限與驗證規則。 |
| `search/catalog/build/snapshot.py` | 定義來源 JSONL snapshot 的讀取與邊界。 |
| `search/catalog/build/storage.py` | 定義私有 bundle 的讀寫與原子發佈。 |
| `search/__init__.py` | 初始化 builder 與catalog builder 的根 package，並納入兩者的來源範圍。 |
| `search/serialization.py` | 提供 catalog 邊界使用的嚴格 JSON 解碼。 |
| `search/operations/__init__.py` | 初始化提供私有 IO 的父 package。 |
| `search/operations/shared/__init__.py` | 初始化提供私有 IO 的 package。 |
| `search/catalog/__init__.py` | 初始化 builder 與catalog builder 共用的 catalog package。 |
| `search/catalog/errors.py` | 定義匯入與管理失敗的分類與可讀取診斷。 |
| `search/catalog/policy.py` | 定義 catalog wire 欄位、上限與端點規則。 |
| `search/catalog/codec.py` | 定義 catalog 請求與回應的 JSON 及 wire value 邊界。 |
| `search/catalog/bundle.py` | 驗證 manifest、文件及封存 bundle 的身分。 |
| `search/catalog/formats.py` | 產生資源格式證據與投影使用的格式條件。 |
| `search/catalog/resources.py` | 定義公開資源 context 與 provenance。 |
| `search/operations/shared/private_io.py` | 提供投影與收據的 canonical JSON，以及嚴格的私有資料讀寫。 |
| `search/operations/metadata/source.py` | 提供 `compose_sha256` 使用的 canonical JSON，以及 catalog 驗證的嚴格解碼。 |
| `search/operations/metadata/storage.py` | 讀寫並驗證 slot plan 和已展開的 Compose 紀錄。 |
| `search/operations/catalog/backend.py` | 定義展開 Compose、建立 slot 及產生與驗證 `compose_sha256` 的流程。 |
| `search/operations/catalog/vectors.py` | 固定向量 recipe 的模型、工作設定與批次參數。 |
| `search/operations/catalog/writer.py` | 寫入完整文件，重跑路徑逐筆核對既有文件。 |
| `search/operations/catalog/schema.py` | 建立文字 analyzer、欄位及巢狀向量 mapping。 |
| `search/operations/catalog/chunk_boundary.py` | 依固定 UTF-16 規則產生原生切片。 |
| `search/operations/catalog/chunk_unicode.txt` | 固定 Java Unicode 字元屬性。 |
| `search/operations/catalog/transport.py` | 限制索引讀寫請求、TLS 與回應邊界。 |
| `search/transport/http.py` | 提供有界的 embedding API 請求。 |
| `search/catalog/embedding.py` | 固定 catalog 向量與查詢共用的 embedding 模型身分。 |
| `search/catalog/index_name.py` | 驗證實體索引名稱與 bundle 的綁定。 |
| `search/operations/catalog/projection.py` | 定義寫入實體索引的欄位、mapping 與投影。 |
| `search/operations/catalog/chunks.py` | 定義 native chunk 格式、順序、維度與設定。 |
| `search/operations/catalog/connection.py` | 以封存的憑證與驗證過的容器連線綁定操作目標。 |
| `search/operations/catalog/reuse.py` | 定義 native 內容與向量的匯出、核對及重用。 |
| `search/operations/catalog/access.py` | 建立並驗證實體索引的查詢帳號與 ACL。 |
| `search/planning/index_filters.py` | 定義投影進索引的時間與格式欄位。 |
| `search/planning/predicates.py` | 定義投影條件所用的 metadata 謂詞。 |

`build-vectors` 的參數限制向量階段的預算。

| 參數 | 預設 | 可接受範圍 |
|---|---|---|
| `--max-passes` | `16` | `1`–`40` |
| `--wall-seconds` | `7200` | `2400`–`36000` 秒 |

每輪預算最多新增 256 份完整文件，另受 `--wall-seconds` 約束。
`checkpoint` 可用同一設定、來源及候選重跑 `build-vectors`。
`vectors-complete` 只在完整回讀通過後發布，並列出
`reused_documents`、`computed_documents` 和向量摘要。

### 應用映像與推論

請依 [k3s 離線準備](../guide/operations.md#k3s-offline-prep)選擇映像與模型。

### 撤下資料集

| 命令 | 效果 |
|---|---|
| `check-visibility` | 查證來源已不公開的資料集並加入撤下清單，再次公開的自動項目移出；有變更才寫收據；來源異常時不改清單並以 1 結束 |
| `withdraw-dataset --dataset-id UUID` | 人工撤下一筆 catalog 中的資料集，直到 `restore-dataset` |
| `restore-dataset --dataset-id UUID` | 從撤下清單移除一筆資料集 |

清單由 conversation API 在每個請求讀取，換版或回退都繼續套用。判定規則、排程與
故障處理見[資料新鮮度與撤下](DATA_FRESHNESS.md)。

### 每日更新 catalog

操作與排程見 [k3s refresh 指南](../guide/operations.md#k3s-refresh-retention)。

### timeout、readiness 與併發

| 範圍 | 固定界限與含義 |
|---|---|
| metadata sync | 每日更新的時限見 [k3s refresh 指南](../guide/operations.md#k3s-refresh-retention)。 |
| `prepare-query` OpenSearch 核對 | 單一請求上限 20 秒，若共用期限剩餘較少則取剩餘時間；初始向量核對、投影、權限與最後全量核對共用 600 秒。向量快取匯出另有 600 秒 HTTP 預算；每份回應上限 32 MiB。 |
| 私有模型暖機 | 共用 300 秒；scope 最多 120 秒、planner 最多 180 秒 |
| conversation turn | 每個 API worker 預設同時一輪，整輪最多 120 秒。可用[併發設定](../guide/operations.md#ai-concurrency)調整執行位。 |
| backend readiness | 單次後端探測最多 25 秒，只快取成功結果 30 秒。多輪時使用獨立 readiness 請求位。 |
| reranker 排序 | GPU 一次一個排序；請求最多等 2 秒才回 busy，API 在一輪排序共用的 8 秒期限內重問，見[兩個 release 共用 reranker](#兩個-release-共用-reranker) |

process health、backend readiness、GPU residency 與完整 HTTP 搜尋各檢查不同條件。
不要以增加 API workers、重試使用者請求或延長搜尋 timeout 來掩蓋冷啟動／ownership 問題；
每個 process 各有 slot，增加 workers 並不維持全產品單一併發。

#### 兩個 release 共用 reranker

並行的兩個 release 可共用同一個推論 slot 的 reranker。每個 API 一次只排序一輪，但兩個 API 的排序可能同時到達，
而 reranker 一次只跑一個。以下三層都有上限：短暫撞在一起的排序排隊完成，真的等不到才退回。

| 層 | 行為 | 上限 |
|---|---|---|
| reranker | 初次等槽超過等待上限時回 HTTP 503 `{"error": "busy"}`。首次取槽後估算所有 micro-batch 的總耗時，之後每批開始前再檢查該批。預算不足時回 HTTP 504 | `LOCK_WAIT_S` 2 秒。6 秒推論預算從首次取槽起算，受 8 秒請求期限限制。取槽後啟動 9 秒 watchdog |
| conversation API | 只有 reranker 自己的 busy 回覆可重問，暫停 0.25、0.5、1 秒。仍忙碌時保留檢索順序並回報 `rerank_busy`。逾時與其他錯誤分別回報 `rerank_timeout`、`rerank_unavailable` | 每輪排序共用 8 秒（`REQUEST_DEADLINE_S`）。暫停前後都檢查暫停後的剩餘時間，須超過 2 秒才可重問。剩餘時間無法再等槽時保留 `rerank_busy`，期限耗盡時回報 `rerank_timeout` |

這些等待都在既有期限內，不延長搜尋 timeout，也不用來掩蓋冷啟動或 GPU ownership 問題。

改動這些上限時，升級方式取決於程式所在的映像。

| 改動 | 所在映像 | 升級方式 |
|---|---|---|
| API 的重問（`search/api/worker.py`、`search/api/retrieval/engine.py`、`search/api/shared/backend.py`） | conversation API | 依 [k3s release 交易](../guide/operations.md#k3s-release-transaction)核對現役 slot |

同時更換 reranker 映像時，依 release 容量預檢安排 GPU 工作負載交接。
API 在重用排序分數前會驗證目前的請求策略，包括重問次數、間隔及
`LOCK_WAIT_S`。

### 公眾入口

`prepare-public-entry`、`up-public-entry`、`update-public-entry` 使用
`--entry-config`。同主機的產品另選 `--native-gateway`，
同主機的獨立網站則提供 `--release-compose` 及兩個網站映像。
`rollback-public-entry` 使用 `--entry-config`，供獨立網站回退。
這些公眾入口命令使用入口設定。

舊 Compose 產品的 native 入口使用[原始版本的入口契約](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/development/PUBLIC_ACCESS.md#native-gateway)。
獨立網站以同一版本的 BFF／Nginx 映像成對更新，更新期間暫停入口並保留 Redis 配額。
設定、HTTPS 與瀏覽器驗證前置條件、配額及更新用法見[公眾入口](PUBLIC_ACCESS.md)。

## 既有素材與離線還原

使用既有 prepared slot 與本機映像，且已完成本 slot 的
`admin-image.json` 核對時，可明確避免重新 build／pull：

```sh
python3 scripts/depositarai.py --config "$product_config" start-index \
  --prebuilt-images "$package/catalog-images.json"
```

該收據須為操作帳號擁有的 `0600` regular file，禁止 symlink／hardlink。
缺映像或 admin evidence、source／project 不符、runtime 或 inspect 不符時直接失敗，
不回退成線上 build。`catalog-images.json` 本身不補建這些前置素材。
從包選用原 catalog revision 時，`prepare-index --catalog-revision EXPECTED_CATALOG_REVISION`
仍須通過資料來源相容性檢查。

既有素材包使用原始 revision 的 checkout 還原。從可信管道取得預期 revision 與
manifest SHA256。詳細參數、來源還原與大素材保留規則見
[離線還原](PRODUCT_RESTORE.md)。素材包不建立 runtime authority，不 load images 或恢復
索引；`runtime_install_verified=false`、`registry_identity_restore_verified=false`、
`install_complete=false` 明確區分素材齊全與整套安裝完成。

## 退出碼與故障處理

CLI 成功結果以 JSON 寫入 stdout；被捕捉的操作錯誤以安全摘要寫入 stderr。
錯誤摘要可附固定的 `error_code` 與受允許的診斷欄位。秘密、catalog 文字、原始 Docker
output 和上游例外訊息都留在輸出之外，其他錯誤使用 `product_operation_failed`。
舊 Compose gateway 與 release 的故障碼見[原始版本的退出碼說明](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/development/PRODUCT_LIFECYCLE.md#退出碼與故障處理)。
參數／缺少設定等 argparse 錯誤使用一般 CLI 用法訊息，不是操作結果 JSON。

| 退出碼／狀態 | 下一步 |
|---|---|
| `0` | 指定命令完成；`vectors-complete` 表示向量索引驗證完成 |
| `2` 且 `status=checkpoint` | 向量預算正常停止；確認同一來源／資料與乾淨 checkpoint，再續跑 |
| `2` 且只有 CLI 用法訊息 | 修正參數；不可當成向量 checkpoint |
| `1`、`blocked` | 修正列出的主機、模型、儲存或權限條件，再執行檢查 |
| `1`、`failed`／`recovery_required` | 停止後續操作，保留 stderr、state、intent 與 helper/runtime 證據，先查明原因 |
| `1`、`anomaly` | k3s visibility 的 `check-visibility` 發現過多缺漏，未改撤下清單；先確認來源狀態 |
| `1`、`deployment_failed` | 公眾入口部署失敗，未自動回退；確認入口已停止，保留 pending，依[公眾入口指南](PUBLIC_ACCESS.md#更新與人工回退)人工回退或重試首次啟動 |

### 故障診斷與人工停用

請參考[站台回復與交接](../guide/operations.md#k3s-recovery)。

請依[k3s 預檢](../guide/operations.md#k3s-preflight)操作。

### 共用 Docker client 錯誤碼

本機 CLI 的 Docker client 會回報下列固定碼。保留 state 與操作收據，定位失敗
步驟，再決定恢復方式。`inference_` 前綴沿用於本機 CPU catalog 操作。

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
