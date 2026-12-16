# 私有 runtime 架構與信任邊界

私有部署將資料準備、GPU 推論與網站服務分開，讓應用程式更新不必重做相容的
catalog，也讓資料準備不直接改動使用者入口。這頁說明元件分工與 runtime 的
信任邊界；首次部署請從[部署與維護](../guide/operations.md)開始，CLI、配置及
操作失敗處理以[產品生命週期](PRODUCT_LIFECYCLE.md)為主。

## 三個平面

| 平面 | 服務與資源 | 責任 |
|---|---|---|
| Catalog | CPU：OpenSearch、Ollama EmbeddingGemma 2 | 準備 metadata、文字／向量索引與查詢權限；新資料使用隔離候選 |
| Inference | GPU：scope 一張、planner 兩張、reranker 一張 | 用途檢查、搜尋條件規劃與候選排序；相同推論配方可跨網站版本沿用既有模型服務 |
| Release 與 gateway | CPU：網站／session BFF、conversation API、query embedding、Nginx | 私有 release 提供查詢；獨立 singleton gateway 管理使用者入口 |

Catalog、inference 與候選 release 均不發布 host ports。正常產品入口由 gateway
綁定 IPv4 loopback 的 18083 埠；CPU release 不另啟一套 GPU 模型。服務的 CPU、RAM、PIDs、
mount 與 network 限制來自配置及 Compose，啟動和重用時仍核對實際 Docker 狀態。
這些資源上限不代表實測用量或可承載流量。

## 查詢資料流

```text
瀏覽器 → loopback gateway → 網站／session BFF → conversation API
                                               ├→ GPU scope／planner
                                               ├→ OpenSearch 文字／向量與條件前篩
                                               │       └→ Haystack RRF 合併候選
                                               └→ GPU reranker → 資料集卡片與網址
```

LLM 負責用途檢查與結構化搜尋條件，搜尋結果來自索引及排序服務。此流程不生成
自由答案或保存永久聊天記憶；地理篩選尚未提供。CSV 欄位及 PDF 節錄來自
明確選取的離線資源摘要，不由使用者請求現場解析。
多輪狀態、篩選範圍與網站 HTTP 契約見[網站參考](../SEARCH_WEBSITE.md)。

所有查詢都走同一條 OpenSearch／Haystack 流程；文字與向量兩路在索引內套用
相同條件，再取得有界候選。離線建置器直接寫入 OpenSearch 並核對資料身分。Query embedding 使用與 catalog 向量配方相同的固定模型身分。

資料準備是另一條流程：公開 metadata 與選取的資源摘要經快取與封存後，匯入隔離 catalog 並建立
向量及查詢權限。`stage-catalog` 不下載原始資源檔、不改 active release，也不啟動
網站入口；候選資料完成後，release 與 gateway 仍各自核對並啟用。

## 來源與 catalog 相容性

應用程式映像與 release 綁定目前固定、clean 的 Git 來源；catalog 則保留原本的
`catalog_revision`、metadata manifest、映像及向量紀錄。應用程式版本與資料來源
可以不同，但不能把舊 catalog 重新標成新來源。

重用要求 metadata bundle 與資料生成來源相容，包括模型、chunk／vector recipe、
投影、條件與 ACL，以及原有配置及安全素材；規則見[Catalog cache](CATALOG_CACHE.md)。
重用仍核對 immutable images、實際索引 inventory、vectors、投影及查詢權限。
完成收據不能單獨授權目前的 runtime，資料相容也不會略過失敗的安全檢查。

Compose renderer 只產生配置 plan，不讀憑證、不 build 或啟動服務。
Plan 中的 image tags 不構成 immutable image proof；實際服務須核對 committed
source、固定 image IDs，以及對應的 container、network 與完成收據。

## GPU 資源與 runtime 身分

四張 GPU 以互不重疊的實體 UUID 指定：scope 一張、planner 兩張、reranker 一張。
主機 GPU index 與容器內重新編號都不是穩定的資源身分。

推論部署依固定模型、reranker 完整來源與 GPU 執行配方識別。只改網站時，可重用
已完成的 schema 2 推論紀錄，保留原 image ID、建置 revision 與封存素材；舊 schema 1
runtime 須安排明確交接，不自動接管或改寫收據。詳見[應用映像與推論](PRODUCT_LIFECYCLE.md#應用映像key-與推論)。

Ownership 檢查盤點所有 running containers，包括尚未執行推論的 GPU claims，
並核對 host compute PID。允許共用的既有服務須先證明 exact container ID、
image ID、role 與 GPU UUID；容器名稱或 image tag 不能代替這份證明。

這項檢查遇到未知或不符狀態即拒絕，但只是有界的狀態快照，不是排他資源
reservation。它不能阻止其他管理員在檢查後啟動工作或修改 runtime；模型已存在、
容器 healthy 與 ownership 通過，也不能各自證明 GPU residency 或推論效能。

CPU catalog 的普通 Docker local volume 使用獨立的 daemon metadata 證據，不當作
已核對的 bind source。collector 只接受 `Driver=local`、`Scope=local`、沒有 driver
options，且 volume name、實際 mount source 與 daemon mountpoint 完全符合本機
`DockerRootDir/volumes/<name>/_data` 的配置。具名與自動產生名稱的普通 local volume
適用相同規則；不靠名稱或 label 授予信任。daemon root 的路徑 metadata 須可核對，
前後兩次 volume metadata、建立時間與 DockerRootDir 也必須一致。

這項檢查不進入 `_data`、不讀 volume 內容，也不聲稱遞迴檢查其中的 symlink 或裝置。
它依賴可信的本機 Docker daemon；plugin、driver bind／device options、缺少或漂移的
證據都會拒絕。Docker socket、host namespaces、額外 capabilities 與未允許的 `/run`
mount 規則仍維持原限制。共用主機上有這類服務時，須由維護者另外安排交接，工具不會
自行停止它們。CPU Docker fixture 只驗證 volume metadata 路徑，不能當作真實主機
GPU ownership、推論或首次啟用的驗收。

## Catalog 平台配置

產品 CLI 封存並驗證 OpenSearch／Ollama Compose、bootstrap 與安全範本。Catalog 共用 `deploy/compose/compose.catalog.yaml`、
`deploy/env/catalog.env.example` 及內部 `scripts/bootstrap-catalog.sh`；
`scripts/validate_catalog_compose.py` 核對配置。Bootstrap 只由產品 CLI 以封存的
product 配置呼叫，不提供另一個獨立啟動入口。
OpenSearch 安全範本及分析器字典位於 `deploy/config/opensearch/`。
真實安全素材留在私有 state，不在文件複製第二份配置。

OpenSearch 索引資料使用 catalog project 專用的 Docker local volume。建立與重用時
均核對固定身分、driver、labels、初始化收據與實際 mount；不接受任意 driver options
或只憑同名就接管 volume。Metadata、dictionary、模型與憑證仍各自保留私有路徑。

OpenSearch 保持 authentication／TLS，查詢身分與管理身分分開。
Bootstrap 核對字典雜湊後，以唯讀掛載供文字分析器使用。
初始化與重建期間皆須維持安全模組啟用。索引遺失時見
[從零重建](../MODEL_STORAGE_AND_RECOVERY.md#rebuild-from-scratch)。

CPU Ollama 所在的 catalog 私有網路與 OpenSearch 相同。建置器使用容器
實際位址，並再核對模型 manifest SHA-256。兩個服務的 ports 都保留在私有網路。
批次大小、回應大小和時間由建置器限制，續跑方式見 [Catalog 建置](VECTOR_PASSES.md)。

## Catalog 共享與 client lease

Host 對 `search_backend` 核對以下完整實際 peer 清冊。

| 狀態 | 該 network 允許的實際 peers |
|---|---|
| 基本 catalog runtime | CPU Ollama 與 OpenSearch，恰好兩個 |
| 具備有效 client lease | 原本兩個 core peers，加一個封存身分的 conversation API，恰好三個 |

Client lease 綁定 catalog、query authority、release source／image 及 API container
身分。Host 在 product／catalog locks 下，驗證來源與收據，收集同一份實際 Docker
snapshot，再核對 core services、API 與相關 networks。

純驗證函式接收到的字典本身沒有授權效力。Network 必須使用完整、未過濾的實際
peer 清單；不能把 API 隱藏成基本狀態，也不能容許未知 helper 或舊 release 留在
網路中。Lease 是查詢 client 的明確接入契約，不能用名稱豁免或單一 healthy 狀態取代。

## 秘密與查詢權限

產品 API key 由產品自己的私有狀態管理，在 product lock 下建立或核對，API 與
web 透過唯讀檔案 mount 使用。Key 及其私有驗證 digest 不輸出到終端或操作報告；
更新應用程式來源或 metadata 不自動 rotate key。產品根目錄的身分與完成收據
也會阻止 key 目錄遺失後靜默再生；未知或部分狀態須保留並交由操作人員處理。

Catalog 查詢身分與管理身分分開：OpenSearch query role 限定一個 physical index。
建置器持有管理憑證。查詢準備須核對正常
搜尋與拒絕權限，並重新核對投影及資料身分，才可提供 `query-ready` authority。
權限、密碼或投影的不確定狀態不會自動重建帳號或重送操作；處理方式見
[產品生命週期](PRODUCT_LIFECYCLE.md)。

## 解讀 readiness 與版本

| API 入口 | 可判斷的事 |
|---|---|
| `/healthz` | API process liveness；不要求 API key，不檢查搜尋 backend |
| 帶 API key 的 `/readyz` | OpenSearch 查詢權限、封存索引身分、query embedding 與模型身分 |
| 帶 API key 的 `/v1/version` | 應用來源 `revision` 與資料 `catalog_manifest_sha256` 兩個身分 |

Conversation API 的 readiness 實作：成功結果最多快取30秒，backend 檢查
上限25秒，每個 readiness 實例最多同時執行一個檢查。例外或 timeout 不會當成
成功，也不會寫入成功快取；readiness 的單一檢查限制與一般搜尋 admission 分開。

選用 reranker 失敗時，搜尋 backend 可以仍回報 ready，並以
`reranker_ready=false` 表示 degraded。因此完整產品 activation 必須另外確認
`reranker_ready=true`，不能只接受 `/readyz` HTTP 200。模型 tag／digest 與 readiness
也不代表模型常駐 VRAM、實際推論速度或完整多輪搜尋正常。

## 入口與交付邊界

`start-release` 在私有候選內核對 runtime、模型暖機、GPU ownership、查詢權限、
API readiness、兩輪搜尋與 reset。Gateway preparation 核對已完成的 release 與即時
authority，不建立 release 服務或重跑模型驗收。Gateway activation 再核對接入的私有 website
network 與 exact peers、實際 loopback 搜尋及 reset，最後才發布 active authority。
單改路由檔或取得一項健康結果不足以完成切換。

已備妥主機、GPU、模型及產品設定時，`up-private` 串接 catalog 準備與首次私有啟用，
正常入口使用 loopback 18083 埠；分段命令保留作診斷及明確的分段操作。
它不接管既有啟用或已開始的應用準備流程，也不安裝主機軟體或下載模型。
獨立 CPU 前端則使用 `scripts/search-web.sh`，連接既有 HTTPS Conversation API，
入口使用 loopback 18081 埠；兩者的用途與設定見[網站服務設定](../SEARCH_WEBSITE.md#choose-a-runtime-entry-point)。

完整產品的 `install`／`update`／`rollback` CLI 尚未提供。
`package-product` 匯出交付素材；`restore-product` 核對素材及還原來源，
新主機安裝、registry identity restore 與完整更新回退仍須另行完成，詳見
[產品包還原](PRODUCT_RESTORE.md)。選用的[公眾入口](PUBLIC_ACCESS.md)有獨立的
CPU 入口維護流程，其 update／rollback 不代表整套產品更新。

舊版本實機量測透過 Git／PR 查閱；目前服務的身分、健康與資源
應依正在執行的 runtime 重新核對。
