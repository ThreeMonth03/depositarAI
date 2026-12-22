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

The Helm chart sets the CPU, memory, mounts and network access of every
container. Its Ingress sends outside traffic to the public edge only. The limits
don't describe measured use or how much traffic the site can handle.

## 查詢資料流

```text
瀏覽器 → loopback gateway → 網站／session BFF → conversation API
                                               ├→ GPU scope／planner
                                               ├→ OpenSearch 文字／向量與條件前篩
                                               │       └→ RRF 合併候選
                                               └→ GPU reranker → 資料集卡片與網址
```

LLM 負責用途檢查與結構化搜尋條件，搜尋結果來自索引及排序服務。此流程不生成
自由答案或保存永久聊天記憶；地理篩選尚未提供。CSV 欄位及 PDF 節錄來自
明確選取的離線資源摘要，不由使用者請求現場解析。
多輪狀態、篩選範圍與網站 HTTP 契約見[網站參考](../SEARCH_WEBSITE.md)。

所有查詢都走同一條 OpenSearch 檢索流程；文字與向量兩路在索引內套用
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

## GPU assignment

The site uses four GPUs: one for the scope model, two for the search planner and
one for the reranker. The NVIDIA device plugin offers only the cards whose UUIDs
you list in the `depositarai-gpu-handoff` ConfigMap. Identify a card by its UUID,
because its index number can change after a restart.

Kubernetes gives each card to one Pod at a time. An admission policy rejects a
Pod that asks for a GPU or for direct access to the host. The only exceptions are
the three model Pods and Pods in the device plugin's namespace, on the node you
approved. The manifests are in [deploy/k3s/gpu](../../deploy/k3s/gpu/).

Kubernetes can't see a process that uses a GPU outside the cluster. Before you
copy data or move GPUs, list what is running in Kubernetes, in Docker and on the
host, then run the [preflight](../guide/operations.md#k3s-preflight). It stops if
anything on your list uses one of the site's GPUs or storage paths. The list is a
snapshot, so the preflight doesn't catch a workload that starts later.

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

## Who can use a catalog

On k3s, the chart's network policies let no Pod except the Conversation API
reach OpenSearch in the serving namespace. A refresh that publishes new data
creates its own index, with a query account limited to that index. Before it
deploys the new API, it confirms that the new account cannot search the index
in use.

A refresh holds an exclusive lock on its state directory from start to finish.
It deletes an old index only after checking that visitors are routed to a
different one. It never deletes the index that the site started with.

The commands that build a catalog in local Docker containers check the
catalog's private network instead. It must contain CPU Ollama and OpenSearch
and nothing else. If another container is attached, the command stops. The check
needs Docker's complete list of attached containers, so don't filter out a
container to make it pass.

## 秘密與查詢權限

The website and the Conversation API share one API key. You create it once, and
Kubernetes stores it in the Secret that `inputs.queryCredentials` names. See
[Read-only catalog query binding](../guide/operations.md#k3s-query-binding) for
the commands. Both services check the file whenever they read the key. It must
hold 64 lowercase hexadecimal digits, and only the service's own user may read
it. A code or catalog update doesn't change the key.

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

站台經 Helm release 交易與 refresh slot 驗證現役 API、目錄身分及入口。
舊 Compose 封存與啟用的責任見[原始版本的交付邊界](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/development/PRIVATE_RUNTIME.md#入口與交付邊界)。
前端測試使用[網站測試環境](../SEARCH_WEBSITE.md#website-fixtures)。

目前的站台交接依[站台回復與交接](../guide/operations.md#k3s-recovery)。
既有 Compose 素材包的核對與還原見[產品包還原](PRODUCT_RESTORE.md)。
選用的[公眾入口](PUBLIC_ACCESS.md)有獨立的
CPU 入口維護流程，其 update／rollback 不代表整套產品更新。

舊版本實機量測透過 Git／PR 查閱；目前服務的身分、健康與資源
應依正在執行的 runtime 重新核對。
