# 部署與維護

私有測試站跑在單一節點的 k3s 上，用 Helm 部署。本頁說明 k3s 站台與辦公室 VM
入口的現行做法。舊的 Docker Compose 站台已經退役。主機上的 Docker 只用來在本機
建置 CI 映像，以及執行離線的 catalog 與模型工具。

<a id="start-here"></a>

## 從這裡開始

先認識幾個名詞：

- **Helm release**：站台在 k3s 裡的一套安裝，名稱記在交接紀錄。每次升級或
  回退都會留下一個編號，稱為 **Helm revision**。
- **catalog slot**：一套建好的搜尋索引。每日 **refresh** 排程會建出新的 slot，
  驗證通過後才把搜尋流量切過去。這次切換稱為 **promotion**。
- **站台 lease**：協調者持有的排他鎖，避免兩個人同時變更站台。

服務異常時，先[核對現役狀態](#k3s-serving-identity)，再依情況選擇程序：

| 情況 | 程序 |
| --- | --- |
| 新版本上線後出錯 | [回退相容的 Helm 版本](#k3s-release-rollback) |
| refresh 失敗，或切到有問題的 catalog | [復原 catalog promotion](#k3s-catalog-recovery) |
| The `depositar-k3s-refresh` check fails | [Nightly refresh alert](#refresh-alert) |
| 主機重啟、交接或計畫維護 | [站台回復與交接](#k3s-recovery) |
| 資料卷損毀，沒有可用的索引 | [從空儲存重建 k3s 站台](#k3s-catalog-bootstrap) |
| 辦公室入口故障或要換憑證 | [憑證輪替與故障回復](#rotate-office-edge-tls) |
| 產品 CLI 命令失敗 | [失敗時先看什麼](#diagnose-operation-failure) |

每種回復都在維護狀態下進行：先讓辦公室入口顯示維護頁，停用 refresh 排程，
再取得站台 lease。順序與驗收條件見[站台回復與交接](#k3s-recovery)。

### 核對現役狀態

部署前先核對現役版本、catalog 和辦公室入口。從操作帳號的核可 kubeconfig
選取站台，將 `SITE_NAMESPACE` 與 `HELM_RELEASE` 設為交接紀錄中的 namespace
和 release。

<a id="k3s-serving-identity"></a>

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api
```

從具認證的私有入口讀取 `/v1/version` 和 `/readyz`，用實際 API revision、
catalog manifest 與 Service endpoint 核對交接紀錄。用[辦公室入口驗收](#office-entry-smoke)
核對 HTTPS 和搜尋，並確認[兩條外部心跳](#heartbeat-verify)的 `code` 都是 `ok`。
從交接記錄的 Git revision 在 repository 根目錄執行後續指令。

新站或新版本依 [Helm 與儲存前置條件](#k3s-offline-prep)準備映像、模型與站台
私有輸入。

<a id="source-data-expiry"></a>

## Source and app-side data expiry

The inventory describes idle behavior before these controls. The central
collection policy is 180 days for IP-bearing access and abuse events, 365
days for raw Q&A, and 395 days for aggregate metrics. Confirm the effective
central settings separately before enabling collection.

| Copy | Previous idle lifetime | Retention after activation |
| --- | --- | --- |
| API stdout | Docker and CRI rotated by size. No age limit. | k3s CRI rotates at 10 MiB and keeps three files per container. |
| BFF stdout, including masked analysis events | Same as API stdout. | Same as API stdout. |
| Ingress stdout, including office VM, TLS frontends, public edge, APISIX and web gateway | Size-only rotation. | Same as API stdout on the product host. The office VM's Docker containers use the local driver with 10 MB and three files. |
| Raw question field when enabled | Same source logfile as the turn event. No separate expiry. | Source log rotation applies. Collection still uses the separate Q&A policy. |
| Session Redis AOF and RDB-format AOF bases | Session keys normally expire after 30 minutes, snapshots after 10 minutes, and trace allowances after 24 hours. Expired values can stay in the files indefinitely. | Hourly rewrite while healthy. Retire stopped stores with their data. |
| Quota Redis AOF and RDB-format AOF bases | Counter TTLs expire logically. Old payloads and keys have no on-disk age limit. | Same rewrite and retirement rules as session Redis. |
| Consented trace files | Default 7-day expiry. A living writer prunes on its own. A stopped writer leaves existing files indefinitely. | Independent hourly sweep based on each session's recorded expiry. |
| Anubis challenge state | Logical ticket expiry. The bbolt file and its freed pages can survive restarts indefinitely. | With the office entry on, the challenges are keys with a TTL in the quota Redis, on its volume. They survive a restart, and the rewrite and retirement rules of quota Redis apply. Without it, for example in the precheck, they are only in memory. |
| Grafana local observations | Alert annotations, optional dashboard snapshots and query history can persist on the claim. | Seven-day annotation policy and five-day notification log. Disable new query history and snapshots and delete prior rows at cutover. |
| Loki claims after removal | Retained. Compaction stops and the files can remain indefinitely. | Delete at workload retirement. |
| Prometheus claims after removal | Retained. TSDB expiry stops and the files can remain indefinitely. | Delete at workload retirement. |

Catalog inputs, model caches, static assets, deployment settings and
source-bound receipts are operational material. The product does not write
search history into these locations. The read-only app container roots
leave request scratch data in memory-backed mounts. APISIX sends request
audit output to stdout. Keep query slow logs and request audit indexing
disabled in OpenSearch. The optional k3s trace volume is dedicated to
consented records. Alloy batches in memory and does not configure a disk WAL.
Session and trace payloads are the interactive files under
the private deploy roots. Operator exports, crash dumps and backups must
follow the original record's expiry and are not part of the managed
collection pipeline. Use the [trace export expiry procedure](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md#trace-export-expiry) for raw and quality exports.

### Activate and verify retention

<a id="compose-retention-gate"></a>

Complete the office VM Docker check, the k3s archive and Redis checks,
and the trace check if capture is configured. Verify the trace timer
before starting trace writers. Stage recreated containers behind closed
ingress, use only synthetic checks, and verify the logging driver and
Redis readiness before allowing requests, enabling capture, or attaching a
collector. Keep collection closed if any check fails.

- **Office VM Docker.** The office VM listener is the only serving
  workload that still runs on Docker. Check the rendered VM Compose
  configuration before starting a replacement. Each container must use
  `logging.driver: local` with `max-size: "10m"` and `max-file: "3"`.
  Set `container_ids` to the exact serving VM container IDs and verify
  their effective settings before reopening ingress. The
  [VM start function](#office-vm-start-gate) applies the same checks.
  Short-lived helpers use `none` and keep no logs.

  ```bash
  set -o pipefail
  docker inspect --format '{{json .HostConfig.LogConfig}}' "${container_ids[@]}" |
    jq -es 'length > 0 and all(.[]; .Type == "local" and
      .Config["max-size"] == "10m" and .Config["max-file"] == "3")'
  ```

  The retained log budget is 30 MB per container before compression.
  Allow for a final log record past each rotation threshold and temporary
  compression space. Idle logs can remain until the container is removed.
  Apply the expiry policy to forwarded copies and backups. For rollback,
  retain the earlier VM generation and verify its logging policy the same way.
- **k3s archives.** On participating nodes, install and enable
  `depositarai-k3s-expiry.timer` with its matching service to remove aged
  kubelet archives in the listed namespaces. Leave
  `sourceLogExpiryReady=false` and raw questions off
  until the [k3s cutover retention checks](#k3s-refresh-retention) pass.
- **Redis.** Keep one writer per role for the session and quota stores.
  Verify the recent rewrite marker through readiness and confirm old
  AOF segments disappear after an idle rewrite. Session snapshot references
  expire after ten idle minutes, including legacy lists given a TTL on the
  first successful maintenance pass. Successful rewrites also remove orphan
  rewrite files older than two hours. The two-hour readiness
  threshold reports missed rewrites. Resolve rewrite failures or retire
  the affected data before the deadline. Automatic standalone RDB
  snapshots are disabled. Inventory and remove legacy standalone dumps
  and migration snapshots after verifying the serving store.
- **Traces.** As the operator who owns the trace root, install the
  `depositarai-trace-expiry.service.example` and matching timer from
  `deploy/systemd` as user units in `~/.config/systemd/user/`. Save the
  example as a `.service` and keep the timer's basename identical.
  Use a distinct pair for each trace root, including roots of stopped
  writers. Set `ExecStart` to the pinned source, Python environment, own
  trace root and any private `--limits` overrides. Follow the user-unit
  procedure with `systemctl --user daemon-reload` and
  `systemctl --user enable --now "$trace_timer"`. Verify the existing user
  manager stays available after logout and starts at boot. Check with
  `systemctl --user is-enabled "$trace_timer"` and
  `systemctl --user is-active "$trace_timer"`. Run the matching service with
  `systemctl --user start "$trace_service"` and confirm it removes a
  synthetic expired session with the writer stopped.
  The default seven-day expiry may take another hourly sweep to remove
  files. On `trace_prune_skipped`, inspect the affected root privately
  that hour. Verify ownership and remove damaged data by its original
  deadline, or during that hour if the deadline is unknown or past.

Check timer results after the first run and after a restart, and monitor
successful execution. After an offline interval run the expiry services
before reopening collection or serving a retained store.

### Retire a workload and its copies

1. Record the exact release, Pod or container IDs and storage objects
   privately. Stop the retired writers and confirm that no active deployment
   mounts their data. For a retired office VM listener, remove its Docker
   containers and confirm their log files are gone. Keep the k3s archive timer enabled until its
   remaining records expire. Remove older forwarded or exported copies.
2. Delete each retired Redis data directory or its PVC, standalone dumps,
   obsolete Anubis data and migration copies after cutover verification.
   During a temporary stop, restore expiry within the same deadline or
   discard the store. The previous Anubis StatefulSet claim can be
   deleted after the in-memory replacement is serving. Scale down the old
   StatefulSet before upgrading it to the Deployment to avoid two challenge
   writers sharing the same Service. The pinned Anubis memory store evicts
   entries at its 10,000-entry limit and a restart clears its state. Keep the trace
   timer enabled if the trace directory still holds unexpired sessions.
   Otherwise delete the retired directory and remove its timer.
3. Before removing or indefinitely scaling down Loki or Prometheus, record
   their claim-to-PV mapping and the reclaim policy. After removing the
   writer, delete its exact claims during the same maintenance window
   using `kubectl -n "$namespace" delete pvc "$claim"` for each recorded
   claim. Include the Q&A and access claims even when only log collection
   was disabled. Check that the bound volume and its backing storage
   have been deleted. With a `Retain` reclaim policy, the storage
   administrator must also delete the backing data and the remaining PV
   object. Deleting a release, PVC, or PV object alone is insufficient
   evidence of physical cleanup. Include Grafana alert state and any
   operator snapshots for the retired collectors in the storage check.

On Grafana cutover, disable query history and both local and external
snapshot publishing. For a retained claim, bring it to the pinned schema
with these features disabled and keep operator traffic closed. Stop Grafana,
verify the exact claim and SQLite file, then clear prior rows before reopening.

```bash
test -f "$grafana_db" && sqlite3 -batch -bail "$grafana_db" <<'SQL'
BEGIN IMMEDIATE;
DELETE FROM query_history_details;
DELETE FROM query_history_star;
DELETE FROM query_history;
DELETE FROM dashboard_snapshot;
COMMIT;
SELECT (SELECT count(*) FROM query_history_details)
     + (SELECT count(*) FROM query_history_star)
     + (SELECT count(*) FROM query_history)
     + (SELECT count(*) FROM dashboard_snapshot);
SQL
```

Require a successful command and a zero count. Remove exported copies at
cutover from the recorded destinations as well.

<a id="k3s-offline-prep"></a>

## k3s 測試站的離線準備

用 Helm 產出站台 manifests，先以隔離 fixtures 核對。實機還原驗收、部署與入口
切換由協調者在核可窗口安排，避開每日 **19:25–20:48 UTC** 的 refresh 排除時段。

<a id="k3s-helm-inputs"></a>

### Helm 與隔離資源

`deploy/k3s/chart` 使用 `depositarai-shadow` namespace。Web、API 與推論
使用 Deployment。OpenSearch 與建索引用的 CPU embedding 在同一個 Pod。
入口保留 public-edge、Anubis、APISIX、web-nginx，以及各自保留狀態的額度與
session Redis。StatefulSet 會保留本地 claims；管理者仍須設定 PV 保留策略，
並確保 Docker 和 k3s 的實體儲存、寫入權責與備份分開。辦公室入口與既有
heartbeat 在 chart 之外，由各自的管理者維護。第一次建立 catalog 時，依
[從空儲存重建 k3s 站台](#k3s-catalog-bootstrap)的步驟建立索引。

使用以下程序準備私人輸入：

- 以獨立的本機 PVC 提供 model cache（`api`、`embedding`、`reranker` 三個
  子目錄）、catalog bundle 及 OpenSearch 字典。以單一封存記錄對應目前的
  catalog bundle、manifest、embedding digest、唯讀查詢 binding 與映像
  digest。用 chart 與 release 收據核對所有映像 digest。
  Pod 使用節點上 digest 相同的映像，沒有時才下載。資料與 GPU 的節點 label
  指向同一個具有 model cache PVC 的節點。第一次啟動前，依 StatefulSet
  名稱與 claim template 名稱預備並還原各資料 claim，確認 PV 可保留。
- 以 ConfigMap 提供 OpenSearch 設定、唯讀 query binding、eligibility 與
  站台公告。以個別的 Secret 提供查詢憑證、TLS、session 和入口憑證。
  選定同一個執行 UID 與 GID，確認備妥的狀態與快取可由該身分存取。
  用 `deploy/k3s/chart/workloads.yaml` 核對檔名、物件種類與唯讀掛載。
- 以 `depositarai.operations.deployment.public_entry.profile.load_public_entry_config`
  讀取並驗證獨立的 native entry profile，再將結果傳入
  `depositarai.operations.deployment.k3s_assets.render`。`public_origin` 使用 `https://depositarai.test`。須啟用 Anubis 並設定
  `native_gateway_subnet`、`trusted_proxy_cidrs`，省略
  `edge_tls_subnet`。帶入叢集 IPv4 DNS Service 位址及內部 CIDR。該函式產出
  entry、gateway、sessions 三組 ConfigMap 的 data，沿用現有入口的
  mTLS、挑戰、額度與退款設定。入口 profile 的 trusted proxy 範圍需對應
  受限的 Traefik 來源。以獨立的 entry mode ConfigMap 提供模式檔。
  啟用 mode policy 時，該 ConfigMap 的 `open` key 對應既有模式檔，
  缺少 key 時進入維護模式。以私有方式保存設定與憑證。
- 先保留 `route.enabled=false`。開啟隔離入口前，確認 Traefik 的
  `migration` entrypoint 只供驗收端使用，TLS Secret 綁定
  `depositarai.test`，網路政策只允許指定 Traefik 到 public-edge。
  驗證服務 DNS、Pod 流量限制、憑證與身分標頭，並保留既有 office upstream。
  以實際 Pod 資訊核對裝置外掛分配的 GPU UUID，再驗證模型暖機與私有入口。

先用支援 Kubernetes 1.36 的 Helm 與 repository 隨附的 values 離線渲染。
此命令只輸出 manifests。
準備私有 values 時，以 `deploy/k3s/chart/values.yaml` 為欄位依據，用
實際輸入填妥 `placement`、`identity`、`images` 與 `inputs`，確認儲存規格後
設 `prepared: true`。替換下方 `--values` 的路徑即可在本機渲染私有設定。

```sh
helm template shadow deploy/k3s/chart --namespace depositarai-shadow \
  --kube-version 1.36.0 --values tests/deployment/k3s/values.yaml \
  --set route.enabled=false
```

A push to `main` builds and scans each image whose recipe changed, and then
publishes it to GitHub's container registry. The
[release command](#k3s-release-transaction) looks up the published digests for
the checked-out commit and fills in `images`. Only `images.office-origin` is
yours to pin, so that an edge release doesn't restart the office listener. The
chart refuses a name that no container reads.
A weekly workflow lists or deletes the [old versions](#k3s-old-images). The table
shows where some of these images are built.

| `images` 欄位 | Dockerfile | Build target |
| --- | --- | --- |
| `scope-model`（scope 與 answer） | `deploy/docker/ollama/Dockerfile` | `scope-model` |
| `filtered-embedding`（查詢與 catalog writer） | `deploy/docker/ollama/Dockerfile` | `filtered-embedding` |
| `reranker` | `deploy/docker/reranker/Dockerfile` | 最終 stage |
| `session-redis`（session 與 quota） | `deploy/docker/redis/Dockerfile` | `session-redis` |
| `public-edge`, `office-origin` (independent digest pins) | `deploy/docker/web-nginx/Dockerfile` | `runtime-base` |
| `web-nginx` | `deploy/docker/web-nginx/Dockerfile` | 最終 stage |

建置前可依映像名稱查詢核可的 Dockerfile、context、target 與平台：

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.image_recipes scope-model
```

After a release that changes the embedding image, the refresh timer stays off
until you [compare the vectors](#k3s-embedding-comparison).

<a id="k3s-image-filesystem"></a>

### k3s 映像檔案系統空間

kubelet 達到垃圾回收門檻時會移除未使用的映像，包含回退備用映像。先從節點
的 k3s 設定確認現用 containerd 映像儲存目錄，以 `findmnt --target` 核對其掛載。
映像與根目錄可位於不同的檔案系統。用相同目錄檢查可用空間與 inode，並分別
檢視映像快取、舊 build／掃描／測試快取、冷模型下載、索引及 catalog volumes、
CRI 日誌。將 `CHECK_ROOT` 設成該檔案系統上核可的盤點目錄，再用
`du -x -h -d 1 -- "$CHECK_ROOT"` 逐層盤點。
持續偏高時先暫停新 release，依下方規則處理可重建的 scratch，並核對回退所需映像。

在映像檔案系統上選用一個管理者持有的空目錄，以
`findmnt --target` 和 `stat -c %d` 核對它與映像儲存目錄同一掛載。
建立指向該空目錄的靜態 local PV，保留 `Retain`、節點 affinity，並在
觀測 namespace 預綁專用 Filesystem PVC。空目錄須允許收集身分讀取，
且沒有子掛載。確認節點核心與容器執行環境支援 recursive read-only mount。
將 claim 名稱填入私有 values 的 `imageFilesystem.claimName`。
Prometheus 以 Pod loopback 抓取 `depositar_image_filesystem_used_percent`。
同 Pod 的非 root 收集器以遞迴唯讀掛載該空目錄，只讀取檔案系統容量資訊。
使用量以總 blocks 減去一般身分可用的 blocks 計算，包含保留空間。
部署後在 Grafana 比對同節點的量測與下方預檢輸出，確認 75% warning、
80% critical 及通知路由。若顯示 No Data，先檢查 PVC、sidecar 與 Prometheus
的 scrape 狀態。

#### 在匯入映像與執行 Helm 前檢查容量

On the node that holds the images, set `K3S_IMAGE_STORE` to the verified
containerd image-store directory. The [release command](#k3s-release-tools)
measures the usage before it pulls images and before it runs Helm. It stops at
80% or higher, or when it can't measure. Run the same check before you import
any other image:

```sh
python3 -I -B deploy/charts/observability/files/image-filesystem.py check "$K3S_IMAGE_STORE"
```

#### Agent scratch 與封存

每次 agent 執行都在主機專用 scratch 區的帳號私有根目錄下建立一個父目錄，
例如 `$SCRATCH_ROOT/run-unique-id`。只使用 `run-` 加上英數字開頭的 ID，
其餘字元限英數字、點、底線與連字號。將可重建的產物分別放在 run 下方的
`build-cache/`、`scan-cache/`、`test-fixtures/`，測試 fixtures 須為合成資料。
每個工作目錄以 `.depositarai-scratch` 記錄：

```text
owner: agent-name
purpose: build cache
regenerable: no
```

執行中維持 `no`，結束後僅在整棵目錄都可重建時改成 `regenerable: yes`。
將真實資料、證據、收據、模型、索引、catalog bundles 和 sealed 檔案留在
獨立保留區。這些資料禁止由自動清理刪除。含有保留資料的目錄維持 `no`，
先移交到保留區再處理暫存資料。寫入完成後才更新標記，完成的目錄保持唯讀使用。
若需再次寫入或移動，先以同一帳號對 scratch 根目錄取得排他 `flock`，
將標記改回 `no` 再作業。

先在核可的 checkout 列出符合條件的目錄：

```sh
python3 -I -B scripts/operations/cleanup_scratch.py "$SCRATCH_ROOT" --dry-run
```

清理只處理第一層符合命名規則、標記格式正確且為 `yes` 的 run。標記和
產物的 mtime 均須超過 7 天，可用 `--days` 調整。候選目錄有不符規則的
路徑、受保留的名稱、連結、特殊檔案或掛載邊界時，整個目錄保留並記錄。
清理帳號須持有此根目錄，且須是唯一有寫入權限的帳號。協調者在
審核後以該帳號配置 `deploy/systemd/depositarai-scratch-cleanup.service.example`
及配對的 user timer。在 unit 所指的私有環境檔填入 `SCRATCH_CLEANUP_SCRIPT`
與 `SCRATCH_ROOT` 的絕對路徑。腳本位於 checkout 的
`scripts/operations/cleanup_scratch.py`。先以相同帳號驗證 dry-run，再啟用每日 timer。

After the first scheduled run, check the service result and read its UTC
timestamps, exit status, removals, and errors from `cleanup.log`. The user
manager creates the account-owned directory with `StateDirectory=` and passes
its path to the script via `STATE_DIRECTORY`. Read the log as the cleanup account.

```sh
tail -n 50 -- "${XDG_STATE_HOME:-$HOME/.local/state}/depositarai-scratch-cleanup/cleanup.log"
```

If the user manager sets a custom `XDG_STATE_HOME`, use that value. The script
appends to the log and rotates it at about 1 MiB, retaining one previous file
as `cleanup.log.1`. It records a start and an exit status even when no runs
are eligible for removal. Install the revised script with the matching unit,
reload the user units, and check the next scheduled run.

手動封存時先停止該執行的寫入並核對來源身分。確認來源下面無其他掛載，
且新建的 `ARCHIVE_DIR` 位於核可的外部封存區，與 `RUN_DIR` 互不包含。
以保留連結與檔案屬性的方式複製，再比對內容：

```sh
rsync -aHAXx -- "$RUN_DIR/" "$ARCHIVE_DIR/" &&
  diff -rq --no-dereference -- "$RUN_DIR" "$ARCHIVE_DIR" &&
  archive_delta=$(rsync -aHAXxni --checksum -- "$RUN_DIR/" "$ARCHIVE_DIR/") &&
  test -z "$archive_delta"
```

全部檢查成功後才記錄封存位置與結果，由協調者重新核對來源與掛載，再移除
原副本。任一步失敗時保留原副本，排除差異後重做驗證。

<a id="k3s-retain-volumes"></a>

### Pre-bound Retain volumes

用 `deploy/k3s/shadow-volume.yaml.in` 為每個 claim 產生一對 PV/PVC。
在範本填入 claim 名稱 `SHADOW_CLAIM`、容量 `SHADOW_CAPACITY`、不與其他 PV
重名的 `SHADOW_PV`、已存在的本機目錄 `SHADOW_PATH` 及節點
`SHADOW_NODE_HOSTNAME`。範本的兩個 namespace 欄位（PV 的 `claimRef` 與
PVC 的 `metadata`）預設為 `depositarai-shadow`，兩處都要等於目標 release
的 namespace。

每對都使用空白 storage class、`Retain`、本機節點
affinity 與雙向預綁。以 `findmnt`、`df`、`df -i` 及實際配額確認容量，
並排除與現役掛載相交的路徑。

<a id="k3s-recovery"></a>

### 站台回復與交接

交接記錄保存核可的 Git revision、Helm revision 和私有 values、映像與模型
digest、Service selector、catalog 與查詢 binding、Redis 與 PV/PVC 身分、
站台 lease 和 refresh 設定。部署前和每次回復後用
[現役身分](#k3s-serving-identity)與實際路由核對。原始碼從公開的
Git repository clone，再切換到紀錄中的 revision。模型來源、資料重建與保存範圍見
[模型與復原](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md)。

回復期間由辦公室入口管理者在[現役 VM 世代](#office-vm-start-gate)設定
維護標記，經 HTTPS 確認回應後排空請求。停用 refresh timer，確認 service
與 staging Job 已結束，再取得站台 lease 和同一 refresh root 的 writer 鎖。
避開 refresh 窗口，完成驗證後才解除維護並恢復排程。

<a id="k3s-release-rollback"></a>

#### 回退相容的 Helm 版本

依交接紀錄取得已驗證的 Git revision、Helm values 及 digest-pinned 映像。
優先使用 [release 交易](#k3s-release-transaction)重新發行該版本。交易會將
已提交的 refresh slot 帶入渲染，更新現役 slot 的 API 映像，並等待 Helm
和 API 就緒。升級交易若回報 `release_rollback=ok`，核對下列還原結果後即可
驗收入口。有 pending 或需回到另一個 catalog 時，先依[復原 catalog](#k3s-catalog-recovery)
處理，再核對 API 版本與 catalog 相容。

如果須人工回到 Helm 歷史中的 `GOOD_REVISION`，依本節的維護和鎖定條件操作。

<a id="k3s-older-checkout"></a>

**在較舊的 checkout 執行指令。** 先把 `COMMIT` 設為那個版本，再依它自己的指南操作：

```sh
git show "$COMMIT:docs/guide/operations.md"
```

本頁的 `as_refresh` 和模組名稱只配合這個版本。
[#1229](https://github.com/ThreeMonth03/depositarAI/pull/1229) 之前套件叫 `search`，
所以那時的收尾指令是 `python3 -B -m search.operations.deployment.k3s_release --refresh-units`。
`as_refresh` 使用的資料夾也可能不同，因此要從同一份指南取得它的定義。

1. 以 `helm history`、`helm get values --revision` 及 `helm get manifest --revision`
   核對目標。確認模型、catalog、索引與 Redis claims 相容。把目標 values 中
   `images.conversation-api` 的 digest-pinned 映像和交接紀錄比對後設為
   `GOOD_API_IMAGE`，並確認等於目標 manifest 中 API 容器的映像。確認目標 manifest 中 `conversation-api` Service 的完整 selector
   和現役 Service 一致。已啟用 refresh 時，用
   `as_refresh python3 -B -m depositarai.operations.deployment.k3s_preflight --active-refresh-slot "$REFRESH_ROOT"`
   取得已提交的 slot（`as_refresh` 見[發行步驟](#k3s-release-transaction)的 Prepare），與兩份 selector 的 `depositarai-catalog-slot` 核對。
   若不一致，停止人工回退，改走上述 release 交易或先復原相容的 catalog。

   Redis 8.2 和 8.4 的檔案格式相同，升級和回退都沿用原本的 claim。8.6 起改用
   新格式，8.2 讀不到，Pod 會反覆重啟，日誌出現 `Can't handle RDB format version`。
   這時改回原本寫入檔案的 Redis 映像就能恢復。刪除 claim 或改動裡面的檔案，會失去
   進行中的對話和配額計數。
2. 若 slot 為已 promotion 的非 `seed` slot，先記錄 Service 與現役 API Deployment 的
   UID，核對 Pod template labels 符合 Service selector。將 `ACTIVE_SLOT` 設為已核對的
   slot，再列出 Kubernetes 為這個 Deployment 保留的修訂。

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" get replicasets \
     --selector "depositarai-catalog-slot=${ACTIVE_SLOT:?}" --output json |
     jq '.items[] | .metadata.annotations["deployment.kubernetes.io/revision"] as $revision
       | .spec.template.spec.containers[0]
       | {$revision, image, commit: ((.env[] | select(.name == "SOURCE_REVISION").value) // null)}'
   ```

   將 `GOOD_SLOT_REVISION` 設為映像等於 `GOOD_API_IMAGE` 的修訂。若有多個相符，
   選 commit 等於目標 values 的 `sourceRevision` 那一個。若沒有相符的修訂，例如
   每日 refresh 已換過 slot，停止人工回退，改走上述 release 交易。下列指令會一次
   還原 API 與 `private-files` 的映像、commit、preStop 和 termination grace。

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" rollout undo \
     "deployment/conversation-api-$ACTIVE_SLOT" --to-revision="${GOOD_SLOT_REVISION:?}"
   ```

3. 在同一 namespace 回退 Helm。從 Helm 讀回 `deployed` 狀態及目標 values，
   核對各 Helm-managed Deployment 的 Pod template annotations，保留回退前
   已確認需沿用的設定（包括 `restartedAt`）。

   ```sh
   helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" --wait --timeout 10m
   ```

4. 對現役 API Deployment 執行 `kubectl rollout status`，有 promotion 時使用
   `conversation-api-$ACTIVE_SLOT`，否則用 Helm 管理的 `conversation-api`。
   重新讀取 Deployment，核對映像等於 `GOOD_API_IMAGE`、`readyReplicas` 達到
   `spec.replicas`，並核對 Service selector、Deployment labels 及 EndpointSlices
   仍指向預期 slot，Service 與 promoted Deployment 的 UID 仍相符。依[現役身分](#k3s-serving-identity)驗證具認證的 readiness、
   API release、catalog manifest、辦公室 HTTPS 與瀏覽器搜尋，以及[兩條心跳](#heartbeat-verify)的 `code` 都是 `ok`。
   任一步失敗時維持入口維護和停排程。全部通過後解除維護、啟用單一 k3s refresh 排程。

<a id="retire-catalog-slots"></a>
<a id="k3s-catalog-recovery"></a>

#### 復原 catalog promotion

若 refresh 留下 `pending`，從相同 checkout 和私有 refresh 設定使用
[refresh 的 rollback 程序](#k3s-refresh-retention)。保持 timer 停用和站台
lease，將 refresh root 鎖交給 rollback 命令取得。確認原有 API endpoint、
release、catalog manifest 和具認證的 readiness 後再繼續。

若 promotion 已完成，依核可的前一代紀錄驗證相容的 bundle、唯讀 binding、
查詢 ACL 和 claims，再以核可設定恢復前一代路由。重渲染 Helm 前比對
`cutover.refreshSlot` 與實際 Service selector。若無可用的相容索引，走下節的
空儲存重建。

<a id="k3s-catalog-bootstrap"></a>

### 從空儲存重建 k3s 站台

1. 從 Git 取回核可的 release commit，依 [k3s 私人輸入](#k3s-helm-inputs)
   建立設定、憑證與新卷。使用同一 commit 的 digest-pinned 映像及已驗證
   manifest 的 pinned models。保持辦公室入口維護模式及 refresh timer 停用，
   並由協調者持有站台 lease。確認 serving namespace 的 conversation API
   Service 尚未建立。Bootstrap 使用 k3s 的預設 DNS 網域 `cluster.local`，
   有路由 Service 或無法確認 DNS 時拒絕啟動。
2. 從權威 metadata 來源重新同步並封存 bundle，重建範圍資料。準備空的
   index 與 work 卷，依[預綁 Retain PV 流程](#k3s-retain-volumes)。
   以[下節的來源與 bundle 指令](#k3s-bootstrap-rehearsal)
   填入 digest、文件數、chunk 數及 known ID。準備 source、bundle、字典、
   OpenSearch 設定與 Secret，另掛唯讀 model cache。
   OpenSearch 用 Git 內的 `deploy/config/opensearch` 設定範本，以新 CA
   簽發 `opensearch-search` 節點憑證（含同名 DNS SAN、`127.0.0.1` IP
   SAN 和設定中的 node DN）。用新產生的 64 位十六進位 admin 密碼及
   BCrypt cost 12 hash 填入 `internal_users.yml.in`，依 chart 的檔名
   以新 ConfigMap 和 Secrets 提供。

   For the dictionary volume, copy everything in
   `deploy/config/opensearch/dictionary`. Before you start OpenSearch, run this
   block in the approved checkout. It compares the files on the volume, the
   OpenSearch settings and the admin account with that checkout. Set
   `DICTIONARY_DIR` to the volume's folder and `STAGING_NAMESPACE` to the
   release's namespace. Set `SETTINGS_CONFIGMAP` and `TLS_SECRET` to the names
   in `inputs.catalogSettings` and `inputs.catalogTLS`.

   ~~~bash
   (
     set -euo pipefail
     templates=$PWD/deploy/config/opensearch
     (cd "$DICTIONARY_DIR" &&
       sha256sum --strict --check "$templates/dictionary/SHA256SUMS")
     for file in opensearch.yml roles.yml roles_mapping.yml; do
       kubectl -n "$STAGING_NAMESPACE" get configmap "$SETTINGS_CONFIGMAP" -o json |
         jq -j --arg file "$file" '.data[$file]' | cmp - "$templates/$file"
     done
     kubectl -n "$STAGING_NAMESPACE" get secret "$TLS_SECRET" -o json |
       jq -j '.data["internal_users.yml"] | @base64d' |
       sed -E -e 's|__ADMIN_HASH__|not set|' \
         -e 's|^  hash: "\$2[aby]\$12\$[./A-Za-z0-9]{53}"$|  hash: "__ADMIN_HASH__"|' |
       cmp - "$templates/internal_users.yml.in"
     echo "All files match."
   )
   ~~~

   Continue only if the last line is `All files match.` The only line that may
   differ is `hash` in `internal_users.yml`. It must be a BCrypt hash with
   cost 12. A wrong dictionary file may cause no error later, but it changes
   how text is split into words.

   在新的 `depositarai-shadow` release 依序套用 `deploy/k3s/values-shadow-cpu.yaml`
   和私有 values，最後加上
   `--set catalogStaging.enabled=true,route.enabled=false,storage.index=32Gi`，
   以免私有 values 改掉這三項。這時 chart 只建立 OpenSearch 和 staging Job。
   保持 `allowRoutedBootstrap` 和 `useLiveEmbedding` 為 false。原 staging Job
   以自己的 Ollama sidecar 使用 pinned embedding model 計算每個 chunk。以 Helm 安裝暫停的 Job，OpenSearch Ready、
   目標 PVC 及 [TLS 與 admin 驗證](#k3s-bootstrap-admin)通過後才解除暫停。
   接受 `vectors-complete`、正確的文件數與 chunk 數、全數 computed、known-ID
   hit 和已讀回的 write block。
   失敗或 checkpoint 時保留 work 和 index。要重跑時，刪除失敗的 Job，等它的
   Pod 結束後，以同一組 source、bundle、work 與 index 卷重建暫停的 Job，
   再照上述條件解除暫停。
3. 使用[查詢權限程序](#k3s-query-binding)從同一收據發行 seed 的唯讀 binding
   與 query credentials。保留 seed 的 index PVC 及已封存 bundle。

   新的 session 卷要先放入空的 AOF，因為 `session-redis` 遇到沒有 AOF 的卷會拒絕
   啟動。把 `SESSION_DIR` 設為 claim `data-sessions-session-redis-0` 的本機目錄，
   以 `identity.uid` 的使用者執行：

   ~~~bash
   (
     set -eu
     umask 077
     test -z "$(ls -A "$SESSION_DIR")"
     mkdir "$SESSION_DIR/appendonlydir"
     cd "$SESSION_DIR/appendonlydir"
     : > appendonly.aof.1.incr.aof
     echo 'file appendonly.aof.1.incr.aof seq 1 type i' > appendonly.aof.manifest
   )
   ~~~

   只有從空儲存重建，或刻意換上新的 session 卷時，卷才應該是空的。其他時候
   `session-redis` 若反覆以代碼 1 結束，日誌又沒有訊息，可能是掛錯卷或檔案遺失。
   這時不要執行上面的指令，先找回原來的卷。否則 Redis 會從空的資料開始，
   進行中的對話就接不回來。

   用同一 Helm release 停用 staging，啟用正式 serving values，
   設 `cutover.refreshSlot=seed`。驗證私有 API 版本、catalog manifest、
   readiness、查詢及入口健康後，再由協調者恢復辦公室入口。依 #31 的
   無備份決議，session、額度及挑戰狀態都從空卷開始，訪客需重新取得挑戰
   通行與 session。
4. 用這次收據填寫[初始 refresh 設定](#k3s-refresh-retention)，並使用新的
   refresh root。操作帳號讀取設定中的 `bundle_path`，API 從 seed PVC 唯讀查詢。
   核對已路由的 seed 後，在 seed `revision` 的 checkout 執行
   [發行收尾指令](#k3s-release-transaction)安裝排程。此時還沒有 refresh 紀錄，
   指令改用設定中 seed 的 `revision` 核對 checkout。第一次啟動 timer 前，先
   [記錄現用的 embedding 映像](#k3s-embedding-comparison)。首次 refresh 以排程結果、
   authenticated readiness 及目前路由核對。

<a id="k3s-bootstrap-rehearsal"></a>

#### 在獨立卷演練 bootstrap

預設獨立 sidecar（3 CPU、8 GiB）在 300 份資料的演練中完成 2,209 個
768 維向量，含批次開銷的 embedding 吞吐為每秒 0.477 個向量。以封存
全量的 24,677 個向量外推，embedding 約需 **861 分鐘**，另留 30–60
分鐘給同步、建索引和完整讀回。單次 Job 上限為 36,000 秒。全量復原
須規劃 checkpoint，用同一 bundle、work 卷與 index 卷續跑，每次另留
15 分鐘撤回。

核可演練若共用現役 embedding，暫以每秒 1–2 個向量估算 embedding
約需 206–412 分鐘，含其他階段預留 **480 分鐘**。演練記錄整批文件的
實際吞吐及各階段時間。
向量的 float32 原始大小約 72 MiB，還需計入 JSON、索引、segments
與保留的 writer intents。以 **32 GiB index、2 GiB work、50,000
可用 inode** 為演練配置，另外計算封存 bundle、Git archive 和字典的
實際佔用。OpenSearch 加 writer 的 requests/limits 共 1.5 CPU、
10 GiB RAM，共用現役 embedding，起始使用 2 個 embedding threads。
空站復原若使用預設 sidecar，另需 3 CPU、8 GiB RAM。

以下由協調者在核可窗口執行。提前在核可節點備妥空的專用源碼目錄
`STAGING_SOURCE_DIR` 和 0700 `BOOTSTRAP_CACHE`。`BOOTSTRAP_RECORD` 為
私人收據目錄。可使用已封存的現況來源 snapshot，或以下方實際 metadata
sync 重建；如站台有核可的 profile，封存時按[同步程序](#first-catalog-sync)
選取同一套 profile。程式從核可的 clean Git checkout 執行。
將 `BOOTSTRAP_EMBEDDING_MANIFEST` 設成此次 staging 使用的
`identity.embeddingManifest`，讓 bundle 記錄重建使用的模型。

~~~bash
set +x
set -euo pipefail
umask 077
rev=$(git rev-parse HEAD)
test -z "$(git status --porcelain)"
git archive --output="$STAGING_SOURCE_DIR/.source.tar" "$rev"
tar -xf "$STAGING_SOURCE_DIR/.source.tar" -C "$STAGING_SOURCE_DIR"
archive=$(sha256sum "$STAGING_SOURCE_DIR/.source.tar" | cut -d' ' -f1)
PYTHONPATH=src python3.13 -B - "$BOOTSTRAP_CACHE" "$rev" "$archive" "$BOOTSTRAP_EMBEDDING_MANIFEST" \
  > "$BOOTSTRAP_RECORD/source.json" <<'PY'
import json
from pathlib import Path
import sys

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.operations.catalog.chunks import embedding_identity, split
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.metadata_sync.sync import sync

cache, revision, archive, model_digest = sys.argv[1:]
target = CatalogTarget(
    Path(cache), RECIPE_VERSION, embedding_identity({CATALOG_MANIFEST: model_digest})
)
report = sync(target, force=True, retry_source=True)
bundle = CatalogBundle.load(
    Path(report["bundle_path"]), expected_manifest_sha256=report["manifest_sha256"]
)
print(json.dumps({
    "bundle_path": report["bundle_path"],
    "values": {
        "identity": {"bundle": bundle.bundle_id, "manifest": bundle.manifest_sha256},
        "catalogStaging": {
            "sourceRevision": revision, "sourceArchiveSHA256": archive,
            "documentCount": len(bundle.documents),
            "vectorChunkCount": sum(len(split(row["content"])) for row in bundle.documents),
            "knownID": bundle.documents[0]["dataset_id"],
        },
    },
}))
PY
jq '.values' "$BOOTSTRAP_RECORD/source.json" > "$BOOTSTRAP_RECORD/catalog-values.json"
~~~

為 `REHEARSAL_NS=depositarai-bootstrap-drill` 準備私有
`REHEARSAL_INPUTS` manifest，依[預綁 Retain PV 流程](#k3s-retain-volumes)
使用該 namespace、唯一 PV 名稱及互不重疊的實體路徑。預綁
`data-index-opensearch-search-0`、source、bundle、dictionary 和 work PVC，
以及本次 OpenSearch 的設定、TLS 與 admin Secret。bundle PVC 的根目錄為
`source.json` 所列的 `bundle_path`。`REHEARSAL_VALUES` 填入這些
references、節點標籤、同版映像 digest 及 `identity.embeddingManifest`。
核對新卷空間、inode、配額、UID/GID、現役健康與 CPU 預算。全程監看
[現役探測與停止條件](#k3s-maintenance-window)，若延遲、錯誤率、磁碟或 CPU 越線，
中斷以下命令並確認 Job 已停止及站台探測恢復。

`SITE_LEASE` 指向協調者既有的排他站台 lease，
`LIVE_REFRESH_ROOT` 指向現役 refresh JSON 的 `root`。以同一 Bash
執行下段。它使用 live embedding 的短期 ingress 規則，保持現役 Service、
GPU、部署和排程原位。第一次執行先停在已安裝的 suspended Job，
查閱 `render.yaml` 並以演練的 namespace 和憑證完成
[TLS 與 admin 驗證](#k3s-bootstrap-admin)後才啟動。實際 Job 運行需要完整窗口。
下段會呼叫 `phase2_window`，先在同一個 Bash 執行
[維護窗口](#k3s-maintenance-window)的函式定義。

~~~bash
(
  set -euo pipefail
  ns=depositarai-bootstrap-drill
  live=depositarai-shadow
  k() { kubectl --request-timeout=30s -n "$ns" "$@"; }
  exec 8<"$SITE_LEASE" 9<"$LIVE_REFRESH_ROOT"
  flock -xn 8
  flock -xn 9
  phase2_window 36500 120 900
  kubectl create namespace "$ns"
  k create -f "$REHEARSAL_INPUTS"
  chart() {
    local action=$1
    shift
    helm "$action" bootstrap deploy/k3s/chart -n "$ns" \
      -f deploy/k3s/values-shadow-cpu.yaml -f "$REHEARSAL_VALUES" \
      -f "$BOOTSTRAP_RECORD/catalog-values.json" \
      --set catalogStaging.enabled=true,route.enabled=false,storage.index=32Gi \
      --set catalogStaging.allowRoutedBootstrap=true,catalogStaging.useLiveEmbedding=true \
      --set catalogStaging.embeddingCPU=2,catalogStaging.wallSeconds=36000 "$@"
  }
  chart template > "$BOOTSTRAP_RECORD/render.yaml"
  PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight \
    --release-tls "$BOOTSTRAP_RECORD/render.yaml" \
    --kubeconfig "${KUBECONFIG:?select the rehearsal kubeconfig}" --namespace "$ns" || exit 1
  chart install
  kubectl -n "$ns" rollout status statefulset/opensearch-search --timeout=5m
  settings=$(k get job/catalog-staging -o json |
    jq -er '.spec.template.spec.volumes[] | select(.name=="settings").configMap.name')
  k get "configmap/$settings" -o json |
    jq -er '.data["inputs.json"]' > "$BOOTSTRAP_RECORD/inputs.json"
  expected=$(jq -er '.embedding.services["ollama-embedding"].image' \
    "$BOOTSTRAP_RECORD/inputs.json")
  actual=$(kubectl -n "$live" get deployment/filtered-embedding -o json |
    jq -er '.spec.template.spec.containers[] | select(.name=="filtered-embedding").image')
  test "$actual" = "$expected"
  read -r -p 'Type ready after TLS, admin and live health checks pass: ' approval
  test "$approval" = ready
  phase2_window 36200 120 900
  policy=bootstrap-drill-to-embedding
  kubectl -n "$live" create -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: $policy
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: depositarai-shadow
      app.kubernetes.io/component: filtered-embedding
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: $ns
          podSelector:
            matchLabels:
              app.kubernetes.io/name: depositarai-shadow
              app.kubernetes.io/component: catalog-staging
      ports: [{port: 11434, protocol: TCP}]
EOF
  cleanup() {
    local status=0
    kubectl --request-timeout=45s -n "$live" delete networkpolicy "$policy" \
      --ignore-not-found || status=1
    if ! k get job/catalog-staging -o json | jq -e '.status.completionTime' >/dev/null; then
      k patch job/catalog-staging --type merge -p '{"spec":{"suspend":true}}' || status=1
      kubectl -n "$ns" wait --for=delete pod -l job-name=catalog-staging \
        --field-selector=status.phase!=Failed --timeout=120s \
        || test -z "$(k get pods -l job-name=catalog-staging -o name \
          --field-selector=status.phase!=Failed)" || status=1
    fi
    return "$status"
  }
  trap cleanup EXIT
  trap 'exit 130' INT TERM
  chart upgrade --set catalogStaging.suspend=false
  deadline=$((SECONDS + 36200))
  while (( SECONDS < deadline )); do
    condition=$(k get job/catalog-staging -o json |
      jq -r '.status.conditions[]? | select(.status=="True") | .type')
    if grep -qx Complete <<< "$condition"; then break; fi
    if grep -Exq 'Failed|FailureTarget' <<< "$condition"; then
      k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
      exit 1
    fi
    sleep 15
  done
  grep -qx Complete <<< "$condition"
  k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
  jq -e --slurpfile expected "$BOOTSTRAP_RECORD/inputs.json" '
    .status == "vectors-complete" and .known_id_hit and .write_block and
    .manifest_sha256 == $expected[0].manifest_sha256 and
    .document_count == $expected[0].document_count and
    .computed_documents == .document_count and .reused_documents == 0 and
    .vector_chunk_count == $expected[0].vector_chunk_count
  ' "$BOOTSTRAP_RECORD/stage.json"
  cleanup
  trap - EXIT
)
~~~

結束後確認現役身分與探測結果，記錄階段時間、峰值和 Job 收據。
保留隔離索引、work 卷及 render 作為驗收證據，維持演練 namespace
無外部 route。

<a id="k3s-bootstrap-admin"></a>

#### Bootstrap TLS and administrator checks

將 `STAGING_NAMESPACE` 設為 bootstrap 或演練 release 所在的 namespace，
`STAGING_SECRET` 設為該 release 的 `catalogStaging.credentials`。TLS 與
`admin` 角色檢查通過前，Job 保持暫停。

在獨立終端把 shadow Service 暫時轉送到本機。CA 檔使用
`SHADOW_CA_FILE`，與 Job 的 `root-ca.pem` 相同。

~~~sh
kubectl -n "$STAGING_NAMESPACE" port-forward --address 127.0.0.1 service/opensearch-search 19200:9200
~~~

~~~bash
(
  set +x
  set -euo pipefail
  password=$(kubectl -n "$STAGING_NAMESPACE" get secret "$STAGING_SECRET" \
    -o go-template='{{index .data "opensearch_admin_password"}}' | base64 --decode)
  [[ "$password" =~ ^[a-f0-9]{64}$ ]]
  auth_host=opensearch-search
  auth_address="$auth_host:9200:127.0.0.1:19200"
  auth_url="https://$auth_host:9200/_plugins/_security/authinfo"
  printf 'machine %s login admin password %s\n' "$auth_host" "$password" | \
    curl --disable --fail --silent --show-error --max-time 10 --max-filesize 1048576 \
    --noproxy '*' --proto '=https' --cacert "$SHADOW_CA_FILE" --netrc-file /dev/stdin \
    --connect-to "$auth_address" --url "$auth_url" \
    | jq -e '.user_name == "admin" and (.roles | index("all_access") != null)' >/dev/null
)
~~~

只在驗證成功後結束 port-forward 並繼續。

<a id="k3s-query-binding"></a>

#### Read-only catalog query binding

於 k3s 節點用現有 catalog-access provisioner。
保持路由關閉，獨占 shadow catalog 操作，確認 staging 已完成、無並行 Job 或 writer。下列變數從同一次
驗收取得。`STAGE_RESULT` 是 Job 的 JSON 結果，`STAGE_OS_UID` 是該次驗收的
OpenSearch Pod UID，`KNOWN_ID`、`SEALED_BUNDLE`、`SHADOW_CA_FILE` 分別取自
驗收輸入。`SHADOW_ADMIN_FILE` 使用已通過 staging authinfo 的 shadow admin
密碼，`API_KEY_FILE` 是本次 BFF 與 API 共用的產品 API key。以本機 Pod IP
連線，沿用固定 TLS 名稱 `opensearch-search` 及同一 CA。

If the Secret that holds the site's API key already exists, don't create a new
key; restore the existing one to `API_KEY_FILE`.

<a id="k3s-api-key"></a>

If the site has no API key yet, create one before you start. Use a directory that
only you can open, and run this block from the same checkout as the commands
below. It writes the key to a temporary file and checks it. Then it moves the key
to `API_KEY_FILE`, but only if nothing has that name yet.

~~~bash
(
  set -euo pipefail
  new_key=$(mktemp "$API_KEY_FILE.new.XXXXXX")
  trap 'rm -f -- "$new_key"' EXIT
  openssl rand -hex -out "$new_key" 32
  PYTHONPATH=src python3 -B -c 'import pathlib, sys; from depositarai.secrets import read_secret
read_secret(pathlib.Path(sys.argv[1]))' "$new_key"
  ln -T -- "$new_key" "$API_KEY_FILE"
)
~~~

If the step is cut off, delete any leftover `.new.` file. Then run the block again
if `API_KEY_FILE` doesn't exist.

Keep this file. Release checks and catalog refreshes read the same key.

`QUERY_ROOT` 使用絕對路徑且由操作帳號持有，目錄模式 0700。重跑保留同一目錄。
指令從審核過的 staging source 執行，以下用 Bash 並停用 xtrace。

~~~bash
set +x
set -euo pipefail
umask 077
ns=depositarai-shadow
peer=$(kubectl -n "$ns" get pod opensearch-search-0 -o json |
  jq -er --arg uid "$STAGE_OS_UID" '
    select(.metadata.uid == $uid and .metadata.deletionTimestamp == null
           and .status.phase == "Running") | .status.podIP')
mkdir -p -m 0700 "$QUERY_ROOT"
PYTHONPATH=src flock -n "$QUERY_ROOT/provision.lock" python3 -B - "$peer" "$STAGE_RESULT" \
  "$SEALED_BUNDLE" "$SHADOW_CA_FILE" "$SHADOW_ADMIN_FILE" "$QUERY_ROOT" \
  "$KNOWN_ID" "$API_KEY_FILE" <<'PY' | tee "$QUERY_ROOT/access-proof.json"
import json
from pathlib import Path
import sys

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import access, projection
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.secrets import read_secret

peer, receipt, directory, ca, admin, root, known_id, api_key = sys.argv[1:]
read_secret(Path(api_key))
stage = json.loads(Path(receipt).read_text())
bundle = CatalogBundle.load(
    Path(directory), expected_manifest_sha256=stage["manifest_sha256"]
)
index = catalog_index(bundle.bundle_id)
if not (
    stage["status"] == "vectors-complete"
    and stage["index"] == index
    and stage["bundle_id"] == bundle.bundle_id
    and stage["document_count"] == len(bundle.documents)
    and stage["write_block"] is True
    and stage["known_id_hit"] is True
):
    raise SystemExit("staging receipt mismatch")

client = OpenSearchClient(peer, Path(ca).read_bytes(), read_secret(Path(admin)))
proof = access.provision_access(client, bundle, index, Path(root))
status, result = client.request(
    "POST", f"/{index}/_search",
    {"size": 1, "_source": False, "query": {"ids": {"values": [known_id]}}},
    username=access.USER,
    password=read_secret(Path(root) / access.SECRET_NAME),
)
if status != 200:
    raise SystemExit("known-ID query failed")
projection.require_complete_shards(result)
[hit] = result["hits"]["hits"]
if result["timed_out"] or (hit["_index"], hit["_id"]) != (index, known_id):
    raise SystemExit("known-ID query mismatch")
print(json.dumps(dict(proof, known_id_hit=True)))
PY

kubectl -n "$ns" create configmap "$QUERY_BINDING_CM" \
  --from-file=binding.json="$QUERY_ROOT/binding.json"
kubectl -n "$ns" create secret generic "$QUERY_CREDENTIALS_SECRET" \
  --from-file=api_key="$API_KEY_FILE" \
  --from-file=index_query_password="$QUERY_ROOT/index-query-password"
~~~

要求 receipt 通過正向查詢、錯誤憑證拒絕，以及寫入、mapping 寫入、
其他索引與管理 API 的拒絕。既有 `depositar_filtered` 只允許該實體索引的
search，由同名 role 和 mapping 綁定。若 provision 中斷，保留目錄與遠端身分，
按既有 provisioner 的復原要求先核對，完成後才發布兩個查詢物件。把本次新名稱
填入 `inputs.queryBinding` 與 `inputs.queryCredentials`。掛載 shadow CA
與封存 bundle。init container 會以 workload UID 複製 loader 所需的檔案，
更新這些輸入時使用新物件名稱觸發 rollout。以私有 `/v1/version` 核對 API
回報的 commit 等於 values 的 `sourceRevision`。

<a id="k3s-preflight"></a>

### 在複製或停機前執行預檢

在本機儲存節點，以受限目錄保存兩分鐘內的容量、配額與資源清單。每次資料
複製、GPU 交接、停機或路由變更前，於相同的維運鎖與資源保留條件下重新
盤點並執行。非零退出即中止該次操作，維持目前的路由與服務。

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight \
  "$K3S_EVIDENCE" --private-refusal "$K3S_REFUSAL"
```

- 輸入是 mode 0600 JSON，證據與拒絕報告的父目錄使用 mode 0700。報告檔名
  每次使用新名稱。標準輸出只有固定狀態、代碼及容量數字；受限的拒絕報告
  列出相關的 workload、team、裝置與實際掛載來源。
- 頂層 `version` 為 1。`gpus` 列出外掛在核可節點上可能分配的全部 GPU
  UUID，`roots` 列出受保護的實體掛載根目錄，包含 model cache、候選資料及
  寫入狀態。盤點時先解析 PVC、Docker volume、bind mount 與 host mount
  的別名至同一實體來源。唯讀與 CPU-only 掛載仍要盤點。
- `inventory` 需要 `kubernetes`、`docker`、`host` 三份觀測，每份含
  `observed_at`（UTC epoch 秒）、`complete` 與 `workloads`。每個 workload
  包含穩定的 `id`、名稱 `workload`、`team`、`gpu_uuids`、`mounts`。
  清查所有 namespace 的現有及待分配 Pod、相關 PV/PVC 與實際裝置分配，
  所有相關 Docker daemon 與容器，以及宿主行程、裝置持有者與 mount
  namespaces。只有查完權限與覆蓋範圍後，才可將一份清單標成完整；
  空清單表示已確認沒有持有者。GPU 或掛載範圍相交即拒絕。
- `cache` 需要目標 `root` 的 `device` 和 `inode`（stat 的裝置號
  及 inode 號）、`writer_uid`、`writer_gid`、其他位置保留的
  `other_bytes`、`copies` 及 `quota`。每種新增副本的 `copies`
  項目含 `bytes`、`inodes`、`count`。含同時存在的已發布、部分寫入、
  轉存、備援及待回復副本，並估入磁碟區塊與目錄配置。CLI 會讀取本機
  目標目前的用量、可用磁碟及可用 inode。
- `quota` 需要 `observed_at` 和 `user`、`group`、`project` 三組
  配額觀測。各組的 `bytes`、`inodes` 分別提供 `used`、`soft`、
  `hard`；確認無限制才以 null 表示該上限。用實際檔案系統的 read-only
  quota 查詢取得寫入身分及目標 project 的用量和上限，統一換算為 bytes
  與 inode 數。拒絕超過 64 GiB 的快取峰值，也拒絕超過 95% 的維運上限。
  超過 80% 時會告警。實際可用磁碟至少保留 1 GiB。
- 這項預檢是讀取當下的資料。鎖定 catalog、模型搬移與入口操作，並確認其他管理者
  同步保留目標資源。預檢通過後才可以依核可流程複製。清單不完整、過期、
  掛載身分改變或有效配額未知時，維持拒絕。

<a id="k3s-internal-tls"></a>

### k3s 內部 TLS 與換證

| 憑證來源 | 使用者與更新方式 |
| --- | --- |
| `inputs.catalogTLS` | OpenSearch 使用 `root-ca.pem`、`node.pem`、`node-key.pem`，並從同一 Secret 掛載 `internal_users.yml`。對話 API 與 catalog staging Job 使用 `root-ca.pem`。更新 `subPath` 檔案後須重建使用該掛載的 Pod。 |
| refresh 私有設定的 `ca` | 排程從操作帳號持有的 0600 PEM 信任 OpenSearch。換根時同步更新這份檔案。 |
| `inputs.gatewayTLS`、`inputs.entryTLS`、`cutover.office.tls` | API gateway、公開入口與辦公室 origin 掛載各自的葉憑證與信任根。依入口的 PKI 管理流程續期。 |
| `route.tlsSecret` 與辦公室 VM 的憑證 | 分別由 Ingress controller 與 VM 上的入口使用，依各自的入口流程續期。 |

索引 CA 使用 P-256，有效期 3,650 天。OpenSearch 使用 RSA 2048 葉憑證，
有效期 365 天，同時用於 server 與 node client authentication。使用
observability chart 的 `depositar-certificate-expiry-warning`（剩餘 30 天）
與 `depositar-certificate-expiry-critical`（剩餘 7 天）告警。
在 30 天告警時排定續期，預留 14 天的 release 與 refresh 拒絕門檻。
CA 近效期時安排分階段換根，並將 CA 私鑰留在管理者核可的私有保管區。
一般葉憑證續期可沿用足以覆蓋新葉憑證壽命的 CA。

在乾淨且已核對 commit SHA 的 checkout 中執行。所有輸出目錄的父目錄由
操作者持有，mode 為 0700。從現有節點憑證與設定核對 `INDEX_DNS`、
`INDEX_LOOPBACK` 與既有的 OpenSearch DN 設定：

```sh
python3 scripts/depositarai.py index-tls create-ca "$NEW_CA"
python3 scripts/depositarai.py index-tls issue-node "$NEW_CA" "$NEW_NODE" \
  --dns-name "$INDEX_DNS" --loopback-ip "$INDEX_LOOPBACK"
python3 scripts/depositarai.py index-tls bundle "$OLD_ROOT" "$NEW_CA/root-ca.pem" "$TRUST_BUNDLE"
python3 scripts/depositarai.py index-tls expiry "$TRUST_BUNDLE"
python3 scripts/depositarai.py index-tls expiry --secret-json "$PRIVATE_SECRET_JSON"
```

由協調者持有站台 lease，停用 refresh timer 並確認 writer 結束。先備份
Secret、refresh CA 檔及 Pod UID。先將雙根 bundle 寫入 Secret 和 refresh
CA，逐一滾動對話 API（包括保留的 standby），核對替代 Pod 的信任檔與現役
路由。Helm-managed Deployment 依[下方 Helm 重啟流程](#k3s-helm-restart)操作。
再以單次 Secret 更新安裝新根、葉憑證與 node key，保留
`internal_users.yml`。OpenSearch 為單節點，安排重啟的短暫中斷，待 Pod
Ready 後以新根驗證實際提供的葉憑證。最後更新 refresh CA 為新根，
滾動對話 API 移除舊根，再從辦公室入口驗證有搜尋結果，並執行下方 refresh
唯讀預檢。兩項檢查通過後才恢復排程。使用 refresh service 的 CPython 3.13
與 `PATH=/usr/local/bin:/usr/bin:/bin` 執行換證腳本，由 root 切換到 refresh
帳號執行唯讀預檢時也使用相同的 PATH。
舊 CA 仍有效時，先恢復雙根信任與 API 掛載，再復原舊葉憑證、
重啟 OpenSearch 和驗證舊根，最後恢復原始信任。私有備份與索引資料均保留。

<a id="k3s-release-transaction"></a>

#### Release the site

Release outside 19:25–20:48 UTC, when the nightly refresh runs. Before the
first release on a host, read [what the host needs](#k3s-release-tools).

| Who decides | What |
| --- | --- |
| The command | Whether the release may start: images that `main` signed, a commit on `main`, disk space, a stopped refresh, certificates, and room for the new Pods. Afterwards, whether the Pods are ready and the API serves the new commit with the right catalog. If not, it goes back by itself. |
| **You, with your own eyes** | Whether the listed images and settings are the ones that you expect to change (step 1), whether the models still answer the same (step 4), and whether a search through the office entry shows results (step 5). |

**Prepare.** On the k3s node, use your own account and your own checkout, not a
root shell. The commands ask `sudo` for what they need. Work in `tmux`, because
the site lease belongs to the shell that takes it. Check out the latest commit
of `main` whose `Container image security` run has passed. Use the full names as
they are here:

```sh
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git switch --detach refs/remotes/origin/main
```

For an older commit, give the second command its full ID from
`git log refs/remotes/origin/main`. Then set these names. Type the refresh root
from your own notes and don't read it from the refresh configuration: the
refresh account can change that file, and your shell evaluates these names.

```sh
REFRESH_ROOT=    # the directory of the refresh record
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(git rev-parse HEAD)
as_refresh() { # works only after step 1, which makes the checkout
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "$COMMIT" "$@"
}
```

**1. Pull** the images. This changes nothing on the site, and the refresh timer
can stay on. The command makes a checkout of your commit, installs the release
tools if they changed, and lists the images and the lines of the
[entry's settings](#k3s-entry-settings) that change. If one of the images runs a
model, record the model's outputs for a fixed set of inputs now. For
`filtered-embedding`, read [how to compare the vectors](#k3s-embedding-comparison)
first. **Look:** do the lists contain only what you expect?

```sh
make release ARGS="--pull-only $SITE"
```

**2. Page on.** Take the site lease in this shell. On the office VM, set `EDGE_TLS_VM_DIR` to
the active generation and show the maintenance page:

```sh
echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
```

**3. Release.** Stop the refresh timer and release:

```sh
as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
make release ARGS="$SITE"
```

The site keeps its installed values. To change one, add a Helm option such as
`--set` to `ARGS`. The release goes on if your shell ends, but the lease doesn't.
Then [reconnect](#k3s-release-reconnect) before you do anything else.

| Last result in the output | The site runs | What to do |
| --- | --- | --- |
| `release_receipt` | the new release | Go on with step 4. |
| An error without any line below | the previous release | Page off, timer on, give back the lease. |
| `release_slot_sync=failed` | the previous release, with an unfinished Helm revision | Page, timer and lease stay as they are. Don't run `helm rollback`. Run step 3 again, which resumes the slot sync. |
| `release_rollback=ok` | the previous release | Page off, then search through the office entry. With results: timer on, give back the lease. Without: page on, and [go back by hand](#k3s-release-rollback). |
| `refresh binding update failed` | the new release | Page, timer and lease stay as they are. Run step 3 again until it prints a `release_receipt`. The new release stays live, even if that run stops early with another error. |
| Any other `release_rollback`, or `timeout` after 80 minutes | unknown | Page, timer and lease stay as they are. [Go back by hand](#k3s-release-rollback). |

"Timer on" without a new release is this command:

```sh
as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
```

**4. Compare.** If a model image changed, record the outputs for the same inputs
again and compare them. **Look:** read the result yourself, because step 6 only
checks that the file names both embedding images. If the outputs differ, roll
back.

**5. Page off.** On the office VM, remove the page:

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

**Look:** search through the office entry in a browser. If no results appear,
put the page back and roll back.

**6. Accept.** This starts the refresh timer and prints the time of the next
run. After a change of the embedding image, add the
[file with the comparison](#k3s-embedding-comparison):

```sh
as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units
```

It also moves the hourly visibility check to the new release. The unit that
deletes expired search traces belongs to another account, so move that one
yourself. Its account can read the checkout of the release. These commands are
for a system unit in `/etc/systemd/system`. If you installed it as a user unit
in `~/.config/systemd/user`, run the same `sed` on that file and use
`systemctl --user`, both as its account and without `sudo`:

```sh
TRACE_SOURCE=/var/lib/depositarai-release/$COMMIT
sudo sed -Ei "s#[^ ]+/scripts/.* prune #$TRACE_SOURCE/scripts/depositarai.py search-traces prune #" \
  /etc/systemd/system/depositarai-trace-expiry.service
sudo systemctl daemon-reload && sudo systemctl start depositarai-trace-expiry
```

Delete an old checkout in `/var/lib/depositarai-release` only when no unit
names it.

Then give back the lease, and record the release:

```sh
gh api 'repos/{owner}/{repo}/deployments' -f "ref=$COMMIT" -f environment=live \
  -F auto_merge=false -F 'required_contexts[]' --jq .id
```

The record is public, and it tells the [weekly cleanup](#k3s-old-images) which
images the site can still use.

**Roll back** with the same steps and the older commit, and record that release
too. If the older commit has no `scripts/operations/k3s-release-tools.sh`, it
releases in another way that this host no longer supports. Then
[go back by hand](#k3s-release-rollback), or revert the change on `main` and
release that commit.

<a id="k3s-release-reconnect"></a>

**If your shell was closed,** first wait until the unit has finished. Then the
first command prints `inactive`, and the second one shows how it ended:

```sh
systemctl is-active depositarai-k3s-release
sudo journalctl -eu depositarai-k3s-release
```

Take the lease again, repeat "Prepare", and go on with the table in step 3.

<a id="k3s-release-tools"></a>

#### Release tools and requirements

The administrator's kubeconfig controls the whole node. So the release runs as
root, in the systemd unit `depositarai-k3s-release`, and everything that it runs
comes from `/var/lib/depositarai-release`, where only root can write:

- a checkout of your commit, from the public repository. The unit first checks
  that `main` contains the commit.
- `tools`, with Python, Helm and the GitHub CLI in the versions that the commit
  pins. The unit installs them when a pin changes, and the old ones stay until
  the new ones are complete.

The refresh record, the API key and the user units belong to the refresh
account. The release reads and writes them with that account's rights, and
checks every value that it reads. Paths in the refresh settings must be
absolute, because each release starts the units in another folder. If one isn't,
the release stops and names the setting.

The release also accepts only images that the workflow on `main` built. That
workflow signs the digest of each image, and `gh attestation verify` checks the
signature. If an image has none, the release stops and names it. Then re-run the
`Container image security` run of the push to `main`. It builds, scans and signs
what is missing. There is one exception: `images.office-origin` comes from the
installed values, and the release doesn't check a signature for it. Check that
digest yourself when you set it.

The host needs git, jq, `kubectl` in `/usr/local/bin`, direct access to
ClusterIP addresses, and HTTPS access to these places:

| Host name | What for |
| --- | --- |
| `github.com`, `release-assets.githubusercontent.com` | The checkout and the tools |
| `ghcr.io`, `pkg-containers.githubusercontent.com` | The images and their signatures |
| `tuf-repo-cdn.sigstore.dev`, `tuf-repo.github.com` | The public keys that check the signatures |
| `releases.astral.sh`, `pypi.org`, `files.pythonhosted.org`, `get.helm.sh` | The tools |

If one of them doesn't answer, the release stops before it changes the site.
The running site doesn't need them.

The kubeconfig is `/etc/rancher/k3s/k3s.yaml`. The disk check looks at
`/var/lib/rancher/k3s`. If the [image filesystem](#k3s-image-filesystem) is
somewhere else, export `K3S_IMAGE_STORE` with a directory on it.

Earlier releases ran from `~/releases` and `~/release-tools` in the home of the
refresh account. A release doesn't use these folders any more. Delete them only
after a release has reached step 6, and only if no unit needs them. This command
prints the units and then the real path of the Python that each one starts:

```sh
{
  as_refresh systemctl --user cat depositarai-k3s-{refresh,visibility}.service
  systemctl cat depositarai-trace-expiry.service
} | tee /dev/stderr | sed -En 's/^ExecStart="?([^" ]+).*/\1/p' | xargs sudo readlink -f
```

**Look:** the output has three units and three paths, and `/releases/` and
`/release-tools/` appear nowhere in it. If the trace unit is a user unit, read it
with `systemctl --user cat` as its account.

A 403 answer from the registry means that a package doesn't exist yet or isn't
public. All images together are about 12 GB, but the node downloads only the
layers that it lacks.

On a host without a refresh timer, the refresh root is empty and the release
runs as the calling account. Export `K3S_IMAGE_STORE` there, and a `KUBECONFIG`
that can read nodes and Secrets, list Pods in every namespace, and create and
delete Pods in the site's namespace. `make` drops an empty argument, so run the
script itself. The first installation also needs the site's values:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
```

<a id="k3s-old-images"></a>

#### Old images in the registry

The `Old images` workflow runs every week and lists the versions that nobody
needs. It deletes them only if the repository variable `DELETE_OLD_IMAGES` is
`true`. Before you set that, run the workflow by hand and read its list. It
names digests, and none of them may belong to a running Pod.

```sh
gh workflow run old-images.yml
gh run watch    # choose the run
gh run view --log    # choose it again
gh variable set DELETE_OLD_IMAGES --body true
```

The workflow keeps:

- every version that is younger than 14 days or has no tag
- the newest five versions of each package
- every image of a commit on `main` since the oldest release that the site can
  still use. Those are the releases of the last 30 days, and always the current
  one and the one before.
- every version of `public-edge`, because `images.office-origin` can stay on an
  old one for months
- the CI image that `main` uses
- the signature of every image that stays

It learns about releases only from the records of step 6. A missing record keeps
more images, except after a rollback: record that one at once.

#### Release 交易與 refresh 憑證預檢

1. 已啟用 refresh 的站台，發行須避開每日 19:25–20:48 UTC。先取得站台 lease，
   再停用 timer。發行指令在執行期間持有 refresh root 的目錄鎖。
   目錄鎖被占用、service 仍在執行或 timer 仍啟用時，指令會拒絕發行。接著比對已安裝的
   refresh 與 visibility unit，內容不同的 unit 列在 `refresh_unit_drift`，附上不同的
   `OnCalendar`、`TimeoutStartSec`、`WorkingDirectory` 或 `ExecStart` 及
   `bytes`。這項比對只回報差異，不修改 unit，也不中止發行。
2. Release 的 `cutover.refreshSlot` 須與 refresh 紀錄的 `.active.slot` 及
   現役 `conversation-api` Service 的 `depositarai-catalog-slot` selector
   一致。指令從紀錄取值，使用同一組 Helm 選項渲染及升級。紀錄缺失、
   含 `pending`、selector 無法讀取或 slot 不一致時，預檢回傳
   `k3s_release_refresh_slot_mismatch`。停止升級並核對紀錄與路由；
   有 `pending` 時先依 [refresh 復原流程](#k3s-refresh-retention) 處理。
3. 依序渲染 chart、檢查憑證與現役 Service selector，再檢查映像儲存空間。
   排程容量預檢列出單節點 allocatable 扣除所有 namespace 已排程 Pod 的
   requests 後的餘量，並列出 CPU 和記憶體額外需求各自最大的 Deployment。
   滾動 surge 與新增副本計入完整 requests。既有副本採 Recreate 或
   `maxSurge: 0` 時，CPU、記憶體及 GPU 各自只計入新 Pod 模板相對於
   線上 Deployment 模板的 request 增量。計畫縮減的站台 Deployment 依其現有 Pod 的
   requests 釋出容量，另列 `scale_down_credit_cpu_m` 和
   `scale_down_credit_memory_mi`。CPU 與記憶體各自加總新增副本的 requests
   和無 surge 替換的 request 增量，再加上所有滾動部署中最大的 surge
   需求。餘量加上釋出量須同時容納這項需求和所有替換完成後的總增量。
   CPU 另外保留一次 100 mCPU。預檢列出
   `required_cpu_m` 與 `required_memory_mi`。站台 namespace 有 Pending Pod、
   既有 GPU Deployment 需要 surge，或替換及新增副本所需的額外 GPU
   超過餘量時，拒絕發行。其他 namespace 的 Pending Pod 依已排程的
   requests 計入餘量。這些預檢的拒絕會保留現有 Helm revision、Deployment
   與 Service selector。
4. 預檢通過後，比對 Helm dry run 與已檢查的 manifest。若現役 Helm revision
   記錄的 slot 與 refresh journal 不同，先從現役 commit 取出 chart，
   搭配現役 values 建立 slot-sync revision。只修改
   `cutover.refreshSlot`，渲染結果只允許改動 API Service 的 slot selector
   和 seed replicas。#1093 AC-3 的容量預算按渲染結果計算。Helm 選擇
   refresh slot 時，seed API 為零副本，釋出 2,000 mCPU 與 2 GiB 的
   requests。若須復原至 seed，先啟動並驗證，再切回路由。
   讀回新的 `deployed` revision，確認現役 Service selector 維持原值，
   再以此 revision 作為回滾目標。輸出 `release_slot_sync=ok|resumed|failed`。失敗或
   中斷時不要執行 `helm rollback <現役 revision>`，那會把 Service 改回舊
   slot。保持 lease 並重新執行發行指令：最新 revision 為 `failed` 或
   `pending-upgrade`、前一個 `deployed` 是現役，且 values 與渲染結果等於
   slot-sync 目標時，先 rollback 到該 slot-sync revision 繼續前進；其他
   失敗狀態一律拒絕。
5. 執行正式 Helm 升級並等待 ready，同一次 patch 更新現役 slot Deployment
   的 API 映像、`SOURCE_REVISION`、preStop 和 termination grace。Helm 和 API 可以用任一
   順序完成。成功時讀回預期的 Helm revision、`deployed` 狀態與映像 values，
   並確認現役路由與 API 映像。以 Deployment 目前 ReplicaSet 的
   `pod-template-hash` 找出新 Pod，略過 `Failed` 或 `Succeeded` Pod，等到它
   Ready 且是 Service 唯一的 ready endpoint，等候預算為現役 Deployment 的
   termination grace 加 30 秒。
   接著由操作節點透過 Service ClusterIP 呼叫 `/v1/version`，使用獨立的
   30 秒預算。第一次呼叫若遇到 connection refused、reset 或 timeout，會再試；
   之後再遇到就直接失敗。回應若是 200 但仍帶升級前的現役 revision
   （`routed_version_stale_answers`），也會再試。任何非 200
   回應、其他不符或格式錯誤立即失敗。核對 API 回報的 commit、現役目錄 manifest
   與 conversation contract，並記錄 `routed_version_attempts` 和
   `routed_version_first_error`。升級及路由檢查成功後，發行指令確認紀錄仍無
   `pending` 且 `.active.revision` 等於現役來源，再原子更新至目標 revision。
   若紀錄已指向目標，保留原檔。Helm 升級與 rollback 固定
   `--history-max 10`，並忽略 `HELM_MAX_HISTORY`。從容量預檢開始限時 35 分鐘，不含下載映像：
   開始時輸出 `release_worst_case_seconds`，每次 slot-sync 或升級前確認
   剩餘時間仍容納後續步驟與 rollback，否則拒絕。
6. 既有 release 升級失敗時，先核對 Helm revision 與歷史、現役路由、
   Deployment 身分和映像，再準備全部還原操作。任一核對失敗即回報原因，
   rollback 不變更任何資源。先還原現役 API 映像、commit、preStop 和 grace，再執行
   `helm rollback --wait`。之後補回 Helm-managed Deployment 的 Pod template
   annotations（包括 `restartedAt`）並讀回確認，也要等待現役 API rollout，
   讀回映像、commit、preStop、grace 和 ready replicas。各步驟的錯誤會在完成其餘步驟後回報。
   初次安裝由 Helm 的 atomic install 復原。

憑證預檢依同一 chart
render 讀取有掛載憑證 key 的 Secret，以及未指定 `items` 的整卷 Secret。
辨識副檔名 `.pem`、
`.crt`、`.cer`，略過私鑰檔與其他 credential keys，並檢查每個憑證 bundle。
剩餘 14 天（含）或更短時拒絕，30 天（含）以內預警。只回報 Secret 名稱、
key、憑證序號位置與到期時間。

Helm 升級成功後，發行指令會把 refresh 紀錄的 `.active.revision` 改成目標
revision。接著趁 timer 仍停用，在目標 checkout 執行下列收尾指令。指令先確認
checkout 沒有未提交修改，且 revision 等於紀錄值；還沒有紀錄時，改比對設定中
seed 的 `revision`。確認連得上 user manager 後，才替換內容不同的 unit，並執行
`systemctl --user daemon-reload`。重新載入後，指令核對 unit 來自剛安裝的檔案、
沒有 drop-in，且 `ExecStart`、`WorkingDirectory`、`TimeoutStartSec` 和
`OnCalendar` 都與 checkout 相同，再以 `systemctl --user enable --no-reload --now`
啟動 timer。成功時輸出 `refresh_units=installed` 或 `refresh_units=unchanged`，
收據記錄 revision 與下次觸發時間。載入的設定不符時，timer 維持停用；下次觸發
不是接下來的 19:30 UTC 時，指令會再停用 timer。兩種情況都回報失敗，不輸出
收據。修正原因後重跑同一指令。若 Helm 已回復，先驗證原紀錄與路由，再從現役
版本的 checkout 執行同一指令，恢復原排程。該版本較舊時，[照它自己的指南](#k3s-older-checkout)執行。

The command installs and checks the visibility service and its timer in the same
way. If that timer is enabled, it stops during the change and starts again after
the check. If the check fails, both timers stay off until you fix the cause and
run the command again.

指令沿用已安裝 service 的 Python 與設定檔。首次安裝 unit 時，在指令後面依序加上
這兩個檔案的路徑。

```sh
as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units
```

<a id="k3s-entry-settings"></a>

**The settings of the entry.** A site with an office entry takes the settings of
the public entry, the website gateway, both Redis stores, Anubis and the office
listener from the commit of the release. The release stores them as ConfigMaps,
and those of Anubis as a Secret, because they hold a password. Each name ends
with a hash of the content, so a restart follows only from a real change:

| Changed settings | Pods that restart once |
| --- | --- |
| `entry-settings`: quotas and limits, APISIX, the public entry | `public-edge` and `quota-redis` |
| `antibot-store`: Anubis | `public-edge` and `quota-redis` |
| `gateway-settings`: the website gateway | `web-nginx` |
| `sessions-settings`: the Redis of the sessions | `session-redis` |
| `office-origin-settings`: the office listener | `office-origin` |

While `quota-redis` restarts, new searches are refused. While `office-origin`
restarts, the office entry doesn't answer. The first release that renders the
settings itself gives all five a new name, so all these Pods restart once.

The objects stay, and a Helm rollback uses the earlier ones again. You can
delete those that `helm history` no longer needs.

What differs between sites is in the Helm values that the site keeps. The
release stops if one of the two is missing or empty:

- `entryPolicy` has the quotas, and if you need them `abuse_allowlist` and
  `observability_access`. The names and limits are those of a
  [profile](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/public_entry/profile.py).
- `cutover.office.clientFingerprints` has the SHA-256 of the office VM's client
  certificate, in lowercase and without colons. While you replace that
  certificate, it has the old and the new one.

To change one, give the release a file, for example with
`ARGS="$SITE -f $NEW_VALUES"`. A list replaces the installed list, and in
`entryPolicy` the fields that you leave out stay as they are.

<a id="k3s-embedding-comparison"></a>

**After a change of the embedding image.** The file `compared-embedding-digest`
in the refresh root names the image that computed the vectors of the index.
While another image runs, the finishing command refuses to start the timer.
Embed the same texts before and after the release, compare the vectors, and
write the result and both full digests to one file. The refresh account must be
able to read it, so put it in `/var/tmp`. Then add it to the command:

```sh
COMPARISON_RESULT=/var/tmp/embedding-comparison-$COMMIT.txt
chmod 0644 "$COMPARISON_RESULT"
as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units \
  "$COMPARISON_RESULT"
```

It checks only that the file names both digests, and then records the new one.
If the vectors differ, go back to the previous image. That needs no comparison,
unless you have already accepted the new one.

On a new site, record the running image yourself:

```sh
kubectl --namespace "$SITE_NAMESPACE" get deployment filtered-embedding --output json |
  jq -r '.spec.template.spec.containers[0].image | split("@")[1]' \
  >"$REFRESH_ROOT/compared-embedding-digest"
```

如果 Helm 升級已成功但紀錄更新失敗，保持排程停用及 lease，核對現役
路由與紀錄，再重跑同一發行交易。若在成功收尾後以 `helm rollback` 人工回退，
先取得 refresh root 的目錄鎖並核對路由，再依發行前的紀錄還原 `.active.revision`，再執行現役 checkout 的收尾指令（[較舊的 checkout](#k3s-older-checkout)）。
若該 checkout 尚無收尾指令，依其 unit 核對並安裝 service 和 timer。重新載入
user manager，確認 `FragmentPath`、`DropInPaths`、`ExecStart`、`WorkingDirectory`、
`TimeoutStartUSec` 及 calendar 與現役 checkout 相符，再啟用 timer 並核對下次觸發時間。

Refresh 預檢檢查設定中 `ca` 檔的每張憑證，沿用 refresh 的索引連線驗證
索引主機名與 CA 信任，再檢查索引送出的葉憑證與其餘 chain。使用相同的
14 天拒絕與 30 天預警門檻，只回報來源（`ca` 或 `index`）、憑證序號位置與到期時間。
唯讀預檢另外列出產品 Pods 核對現役 API 路由，並以既有認證讀取索引 mapping。
它與排程共用 refresh root 鎖，可在排程窗口之外執行。保留 refresh 帳號的
Pod 列舉權限，Secret 讀取權限由管理者保管。將 `REFRESH_PYTHON` 設為
refresh service 使用的 CPython 3.13 執行檔路徑。

```sh
PATH=/usr/local/bin:/usr/bin:/bin \
  "$REFRESH_PYTHON" -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

<a id="k3s-helm-restart"></a>

#### Restart a Helm-managed Deployment

Take the site lease, stop the timer as for a [release](#k3s-release-transaction),
and hold the lock on the refresh root with `flock`. Confirm the installed release is `deployed` and use its exact chart
with `restartNonce` support. On a refresh-enabled site, confirm the Helm revision's
`cutover.refreshSlot` matches the journal's active slot and the live Service
selector. If they differ, use the release procedure above to sync the slot first.
Check scheduler headroom for the target Deployment's update strategy.

Set `RELEASE`, `NAMESPACE`, and `INCUMBENT_CHART` to the installed release,
namespace and chart path. Set `DEPLOYMENT` to the Helm-managed Deployment to
restart, for example `web`. A new nonce changes that Deployment's Pod template.

```bash
nonce=$(date -u +%Y%m%dT%H%M%S%NZ)
helm upgrade "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --reuse-values --set-string "restartNonce.$DEPLOYMENT=$nonce" \
  --atomic --wait --timeout 5m --history-max 10 &&
  kubectl --namespace "$NAMESPACE" rollout status "deployment/$DEPLOYMENT" --timeout=5m
```

Verify readiness before restoring the timer. Helm records the nonce in the new
revision and uses the preceding value on rollback. Carry the nonce forward in
the approved values for subsequent releases to keep the same Pod template.

<a id="k3s-admin-steps"></a>

### 需要管理者的步驟

1. 主機管理者安裝單節點 k3s `v1.36.7+k3s1`，k3s 設定須含
   `disable: [servicelb, local-storage]`。既有叢集若仍有 local-path provisioner，
   先盤點全部 PV／PVC 並確認沒有依賴，再於核准窗口停用。只用預綁
   的 `Retain` PV，禁止動態佈建。確認 provisioner、其
   ClusterRole 和預設的 local-path StorageClass 都已移除。
2. 主機與叢集管理者配置 NVIDIA runtime、RuntimeClass 和 device plugin。
3. 儲存管理者配置本地磁碟、配額、節點 affinity 與 PV 保留策略。為模型、
   現役與待命 catalog、Redis、挑戰資料、收據和瀏覽器暫存保留空間。
   在隔離磁碟或 claims 演練備份還原，核對 catalog、模型 digest、Redis AOF
   與挑戰狀態，並保留私人驗收紀錄。
4. 網路、PKI 與叢集管理者配置防火牆與專用監聽埠、Traefik、來源驗證及
   憑證。驗證測試入口與 office upstream 獨立，限制 Anubis 原始日誌存取，
   並確認主機與辦公室 heartbeat 的設定與驗收權責。
5. 叢集管理者建立專用 namespace、Pod 安全限制、命名空間 RBAC、叢集
   inventory 的唯讀權限和本機映像來源。核對網路政策會生效，並維護私有
   的元件來源及 digest 清單。

The `kube-system` namespace is an accepted egress exception for bundled k3s
components, including CoreDNS upstream forwarding. Product and observability
workloads have default-deny egress and may query only cluster CoreDNS for DNS.
CoreDNS performs upstream resolution on their behalf. The policies still block
direct connections from those workloads to the resolved external addresses.

<a id="k3s-maintenance-window"></a>

### k3s maintenance window

Bootstrap 與主機維護都遵守本節的時段與停止條件。每日 **19:25–20:48 UTC**
是現役 refresh 的排除時段，其餘時間依下方的現役探測、CPU 用量與 affinity
檢查決定能否繼續。

在 Bash 操作 shell 定義以下函式。每一項正向變更及 server dry-run 前，依序傳入
操作、驗證及回復的秒數，再執行 `mutate`。手動操作前用相同三項預算執行
`phase2_window`。預算涵蓋該次變更後的全部檢查和回復命令。範例的秒數是預留值，
依封存大小、節點及探測速度增加預算。無法估計上限時延後。三項合計必須嚴格早於
下一次 19:25 UTC，自 19:25 起至 20:48 前暫停正向變更。
操作或驗證用完各自預算、失敗或中斷時，停止後續步驟，確認當前狀態後立即直接執行
該步回復命令。回復在任何時刻皆可執行。

```bash
set -euo pipefail
export KUBECONFIG="$HOME/.kube/config"
umask 077
phase2_window() {
  local now opens clock reserve=0 seconds
  local day=86400 refresh_start=$((19 * 3600 + 25 * 60))
  local refresh_end=$((20 * 3600 + 48 * 60))
  if (( $# != 3 )); then
    printf '%s\n' 'Provide rollout, verification and rollback seconds.' >&2
    return 1
  fi
  for seconds in "$@"; do
    if [[ ! $seconds =~ ^[1-9][0-9]{0,4}$ ]]; then
      printf '%s\n' 'Each phase needs a positive budget in seconds.' >&2
      return 1
    fi
    reserve=$((reserve + seconds))
  done
  now=$(date -u +%s) || return 1
  opens=$(date -ud '2026-12-15 04:30 UTC' +%s) || return 1
  clock=$((now % day))
  if (( now < opens || (clock >= refresh_start && clock < refresh_end) )); then
    printf '%s\n' 'The maintenance window is closed.' >&2
    return 1
  fi
  if (( reserve >= (refresh_start - clock + day) % day )); then
    printf '%s\n' 'Rollout, verification and rollback must finish before 19:25 UTC.' >&2
    return 1
  fi
}
mutate() {
  phase2_window "${@:1:3}" || return 1
  shift 3
  "$@"
}
```

使用相同探測流量和樣本規則，每窗至少 20 筆 embedding 請求，失敗及逾時都
納入分母。觀測不足、健康探測失敗、現役身分改變、延遲超過基線 125% 或
增加超過 250 ms、失敗率達 1% 或高出基線 1 個百分點時停止。達到任一
停止條件就取消後續步驟，從最近變更開始按反序回復，再用相同探測確認現役
恢復到門檻內。

EL9 預設關閉 PSI。啟用前，以 `LC_ALL=C mpstat -P 0-15 1 60`
在基線及各步驟前後各量 60 秒，取 16 顆邏輯 CPU 的平均 `%idle`。
低於 80% 或比基線下降超過 10 個百分點即停止。主機管理者在下次核准
重開機加入 `psi=1`，重開機確認 CPU PSI 可讀後重採基線，恢復以
`some avg60` 達 5% 或比基線高 2 個百分點為停止線。兩種模式都繼續
做下列 cgroup CPU 用量與 affinity 檢查。

從 k3s service 與 Pod 根 cgroup 各讀取 `cpu.stat` 的 `usage_usec`，間隔約 60 秒以兩邊
的增量總和除以實際經過的微秒數，得到平均使用核數。每棵子樹只計一次。
使用 `cgroup.procs` 盤點 k3s service 子樹內的 k3s、containerd 與 shim，
逐一用 `taskset -apc "$PID"` 核對所有 threads 都在 16–31。

<a id="k3s-pod-cpu"></a>

### Pod CPU 設定與回復

由主機管理者在已核准的窗口執行。Kubernetes v1.36 的
`strict-cpu-reservation` 自 v1.35 即為 GA。與 `static`、
`reserved-cpus=0-15` 搭配時，共享池從 16–31 開始，BestEffort、
Burstable 及使用共享池的 Guaranteed 容器都只能排到這個範圍。
獨占配置也只能從 16–31 分配。[Kubernetes v1.36 CPU Manager 文件](https://v1-36.docs.kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/)

v1.36 的 CPU Manager 更新 workload 容器 cpuset，CRI sandbox 的
pause 行程沿用 Pod cgroup。只改 CPU Manager 仍可能讓 pause 跑到 0–15。
kubelet 會管理自己的 `kubepods.slice`。在其上一層建立專用的 systemd
父 slice，透過 kubelet 的 `cgroup-root` 把 Pod 子樹放入其中。
父 slice 的 `AllowedCPUs=16-31` 同時約束 sandbox 和 workload，且
由 k3s unit 的依賴確保每次啟動前已建立。
[v1.36 CPU Manager reconcile](https://github.com/kubernetes/kubernetes/blob/v1.36.7/pkg/kubelet/cm/cpumanager/cpu_manager.go#L449)
與 [sandbox 資源設定](https://github.com/kubernetes/kubernetes/blob/v1.36.7/pkg/kubelet/kuberuntime/kuberuntime_sandbox_linux.go#L44)。

- *`準備。`* 確認 systemd cgroup driver、cgroup v2、CPU 0–31 online、
  k3s 正在執行、只有一個 Ready 節點、現役探測通過。
  從實效的 k3s service 參數與設定取得 `K3S_CONFIG` 及 CRI Unix endpoint
  `K3S_RUNTIME_ENDPOINT`，用 shim 的 `-namespace` 核對 `K3S_RUNTIME_NAMESPACE`。
  從 kubelet 啟動參數確認實效的 `--root-dir`，將 checkpoint 完整路徑填入
  `CPU_CHECKPOINT`，預設為 `/var/lib/kubelet/cpu_manager_state`。從 cgroup v2
  掛載及現有 Pod 核對原本的 Pod 根，記下其路徑和新 slice 預期的 cgroup
  路徑 `CPU_SLICE_CGROUP`，啟動後與 systemd 的 `ControlGroup` 核對。
  確認新 slice 尚未使用，兩個新增 unit 檔皆不存在，並在 checkpoint 同一
  檔案系統的私人目錄 `CPU_BACKUP` 內建立本次紀錄。先確認 drain 的中斷
  範圍、DaemonSet／static Pod 以及可拋棄的 `emptyDir`。
- **套用。** 預先將版本庫中的 `phase2.yaml` 合併到暫存檔 `PHASE2_CONFIG`，
  保留既有 disable 項目及其他 kubelet 參數，移除衝突的同名參數。
  `HOST_ASSETS` 指向三個 unit／設定來源檔的目錄，`SYSTEM_UNIT_DIR` 和
  `K3S_DROPIN_DIR` 指向實效的 systemd unit 和 k3s drop-in 目錄。
  保留原有 `CPUAffinity`。以 `phase2_window` 確認重啟、驗證與回復預算後，
  逐一執行下列 Bash 步驟，遇錯即停。每個 `.done` 記號在步驟成功後寫入。
  若指令中斷或回傳失敗，先比對實際狀態與備份，將已發生的變更補記，再回復。

```sh
set -euo pipefail
umask 077
test ! -e "$SYSTEM_UNIT_DIR/depositaraipods.slice"
test ! -e "$K3S_DROPIN_DIR/phase2-slice.conf"
K3S_CONFIG=$(realpath -e -- "$K3S_CONFIG")
CPU_STATE=$(mktemp -d "$CPU_BACKUP/cpu.XXXXXXXX")
kubectl get node "$K3S_NODE" -o json |
  jq -er '(.spec.unschedulable // false) | tostring' > "$CPU_STATE/unschedulable"
printf '%s\n' "$CPU_CHECKPOINT" > "$CPU_STATE/checkpoint-path"
if test -f "$CPU_CHECKPOINT"; then
  touch "$CPU_STATE/checkpoint-present"
fi
cp -a -- "$K3S_CONFIG" "$CPU_STATE/k3s-config.yaml"
cpu_done() { touch "$CPU_STATE/$1.done"; }

recorded_unschedulable=$(cat "$CPU_STATE/unschedulable") || exit 1
case "$recorded_unschedulable" in
  true) ;;
  false)
    kubectl cordon "$K3S_NODE"
    cpu_done cordon ;;
  *)
    printf '%s\n' 'Invalid recorded node schedulability' >&2
    exit 1 ;;
esac
kubectl drain "$K3S_NODE" --ignore-daemonsets --delete-emptydir-data --timeout="$DRAIN_TIMEOUT"
cpu_done drain
systemctl stop k3s
cpu_done stop
cp -- "$PHASE2_CONFIG" "$K3S_CONFIG"
cpu_done config
install -m 0644 "$HOST_ASSETS/depositaraipods.slice" "$SYSTEM_UNIT_DIR/depositaraipods.slice"
cpu_done slice
if test ! -d "$K3S_DROPIN_DIR"; then
  install -d -m 0755 "$K3S_DROPIN_DIR"
  cpu_done dropin-dir
fi
install -m 0644 "$HOST_ASSETS/phase2-slice.conf" "$K3S_DROPIN_DIR/phase2-slice.conf"
cpu_done dropin
systemctl daemon-reload
if test -f "$CPU_STATE/checkpoint-present"; then
  mv -- "$CPU_CHECKPOINT" "$CPU_STATE/before-checkpoint"
  cpu_done checkpoint
else
  test ! -e "$CPU_CHECKPOINT"
fi
cpu_done start-attempted
systemctl start k3s
cpu_done start
```

- *`驗證。`* 確認 k3s active、kubelet 的節點 Lease 已更新、節點 Ready
  及 checkpoint 為 `policyName=static`。`defaultCpuSet` 應為 16–31 扣除
  獨占配置。確認父 slice 的 `EffectiveCPUs` 為 16–31，且現役探測通過後，
  僅在原先可排程時解除 cordon，讓 drain 驅逐的系統 Pods 能重新排程。
  確認系統 Pods 恢復，再執行 CPU 預檢。把新 Pod 根填入
  `K3S_POD_CGROUP`。舊 Pod 根仍存在時，追加
  `--pod-cgroup` 傳入舊根。預檢走訪指定 Pod 子樹及符合 endpoint／namespace
  的 containerd shim 後代，再用 CRI 的 sandbox 和 workload 清單核對 live
  PID。行程樹與 cgroup 掃描找到的每個 PID 都會檢查，且 CRI 列出的每個執行中物件
  都必須對應到可解析的存活 PID。
  每個 thread 的遮罩須落在 16–31，所有盤點行程都須位於新 Pod 樹，
  缺少 PID、清單空白或前後盤點不一致即停止。若舊 sandbox 仍在原樹，
  由操作者用下面的 CRI 清理方法讓控制器以新 cgroup 重建並重驗。
  無法通過就回復。

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight --pod-affinity \
  --runtime-endpoint "$K3S_RUNTIME_ENDPOINT" \
  --runtime-namespace "$K3S_RUNTIME_NAMESPACE" --pod-cgroup "$K3S_POD_CGROUP"
```

- *回復。* 使用同一份 `CPU_STATE`，依記號回復已發生的變更。每項回復成功後才
  清除對應記號。遇錯即停，修正問題後用原變數與同一份紀錄重跑。若仍有
  `start-attempted.done`，API 可用時先確保節點 cordoned，再以套用時的條件 drain。
  確認 k3s 已停止後才還原設定及 checkpoint。若在首次停止 k3s 前就失敗，
  跳過所有主機回復步驟。保留已存在的原始設定和與本次無關的 drop-ins。
  drain 所驅逐的 Pod 由控制器重建，已丟棄的 `emptyDir` 無法還原。

```sh
set -euo pipefail
cpu_has() { test -f "$CPU_STATE/$1.done"; }
CPU_CHECKPOINT=$(cat "$CPU_STATE/checkpoint-path")
if cpu_has start-attempted; then
  service_state=$(systemctl show k3s --property=ActiveState --value)
  case "$service_state" in
    inactive|failed) ;;
    active|activating|deactivating|reloading) systemctl stop k3s ;;
    *) exit 1 ;;
  esac
fi
if cpu_has config; then
  cp -a -- "$CPU_STATE/k3s-config.yaml" "$K3S_CONFIG"
  rm -- "$CPU_STATE/config.done"
fi
if cpu_has dropin; then
  rm -f -- "$K3S_DROPIN_DIR/phase2-slice.conf"
  rm -- "$CPU_STATE/dropin.done"
fi
if cpu_has dropin-dir; then
  if test -e "$K3S_DROPIN_DIR" || test -L "$K3S_DROPIN_DIR"; then
    rmdir -- "$K3S_DROPIN_DIR"
  fi
  rm -- "$CPU_STATE/dropin-dir.done"
fi
if test -f "$CPU_STATE/before-checkpoint" ||
   { cpu_has start-attempted && test ! -e "$CPU_STATE/checkpoint-present"; }; then
  if test -e "$CPU_CHECKPOINT"; then
    mv -- "$CPU_CHECKPOINT" "$CPU_STATE/phase2-checkpoint"
  fi
  if test -f "$CPU_STATE/before-checkpoint"; then
    mv -- "$CPU_STATE/before-checkpoint" "$CPU_CHECKPOINT"
  fi
fi
rm -f -- "$CPU_STATE/checkpoint.done"
# Retire the phase-2 start marker before the original service can write a checkpoint.
rm -f -- "$CPU_STATE/start-attempted.done"
if cpu_has stop; then
  systemctl daemon-reload
  systemctl start k3s
  rm -- "$CPU_STATE/stop.done"
fi
```

`systemctl stop k3s` 後，containerd shim 與其 sandbox 仍可能存活，且
drain 會略過 DaemonSet 與 static Pods。以原設定啟動 k3s 來恢復 CRI，
期間保留新 slice，節點維持 cordoned。從新 slice 的整棵子樹盤點所有
PID，用同一 endpoint 的 `k3s crictl pods`、`ps -a`、`inspectp` 與
`inspect` 對應到仍在新 slice 的 sandbox ID。逐一核對 Pod 身分及當下
PID（含工作容器），只對已確認的舊 sandbox 執行 `stopp`、`rmp`，等待
控制器或 static Pod 來源以原 cgroup 重建。任何 PID 無法歸屬時保留
slice 並停止回復。只使用該 k3s CRI，不對主機或其他 runtime 批次終止
行程。[k3s 停止行為](https://docs.k3s.io/upgrades/killall)

本次建立過 slice 時，核對 `CPU_SLICE_CGROUP` 指向實效的 cgroup v2
掛載位置。只有 `cgroup.events` 顯示 `populated 0`（包含所有後代），
或該路徑已不存在且 unit inactive，才可退役。確認 kubelet Lease 本次
已更新、節點 Ready、現存 Pod 回到原 Pod 樹且現役探測通過後，
才執行下列回復尾段。再核對系統 Pods 和現役探測。

```sh
set -euo pipefail
if test -f "$CPU_STATE/slice.done"; then
  test "$(stat -f -c %T -- "$(dirname -- "$CPU_SLICE_CGROUP")")" = cgroup2fs
  slice_state=$(systemctl show depositaraipods.slice --property=ActiveState --value)
  if test -d "$CPU_SLICE_CGROUP"; then
    test "$(awk '$1 == "populated" { print $2 }' "$CPU_SLICE_CGROUP/cgroup.events")" = 0
  else
    test "$slice_state" = inactive
  fi
  if test "$slice_state" != inactive; then
    systemctl stop depositaraipods.slice
  fi
  rm -f -- "$SYSTEM_UNIT_DIR/depositaraipods.slice"
  systemctl daemon-reload
  rm -- "$CPU_STATE/slice.done"
fi
case "$(cat "$CPU_STATE/unschedulable")" in
  true) kubectl cordon "$K3S_NODE" ;;
  false) kubectl uncordon "$K3S_NODE" ;;
  *) exit 1 ;;
esac
rm -f -- "$CPU_STATE/cordon.done"
```

<a id="k3s-office-mtls-preflight"></a>

### 在私有埠驗證 office mTLS

下方的 Helm 預檢只用於隔離演練或尚未啟用 refresh 的初次部署，所以
refresh root 傳入空字串。已上線站台的變更依 [release 交易](#k3s-release-transaction)
執行。

使用現有 `k3s_assets.render` 與相同的 product authority，為這次預檢指定
`office_peer="127.0.0.1"` 及專用測試 client 葉憑證的 SHA-256 fingerprint。
把 `officeOriginSettings` 存入預檢專用 ConfigMap。用符合 authority 的
server 憑證、key 及測試 CA 建立預檢專用 Secret，keys 為 `server.crt`、
`server.key`、`vm-ca.crt`。準備同一測試 CA 簽發的另一張未登錄 client 葉憑證。
入口設定與正式切換都用相同產生器，正式切換使用獨立的 ConfigMap、Secret
和已登錄的 VM 憑證。預檢採用 loopback port-forward。
`CUTOVER_VALUES` 是完整私有 serving values，`OFFICE_PRECHECK_VALUES`
填預檢的 `cutover.office.settings`、`cutover.office.tls` 與獨立釘選的
`images.office-origin`。

Set `KUBECONFIG` and `K3S_IMAGE_STORE` as for a
[release](#k3s-release-transaction).

~~~bash
bash scripts/operations/k3s-release.sh shadow depositarai-shadow "" \
  -f "$CUTOVER_VALUES" -f "$OFFICE_PRECHECK_VALUES" \
  --set cutover.office.precheck=true,cutover.office.enabled=false || exit 1
kubectl -n depositarai-shadow port-forward --address 127.0.0.1 \
  deployment/office-origin 18443:8443
~~~

在另一終端設定 `PUBLIC_ORIGIN`（原 HTTPS origin）、server CA 與測試
client 憑證的私有路徑。在 origin 驗證已登錄的 client、request ID、
錯誤 authority、同 CA 未登錄的葉憑證和無 client 憑證。

~~~bash
python3 - "$PUBLIC_ORIGIN" "$TEST_SERVER_CA" \
  "$TEST_CLIENT_CRT" "$TEST_CLIENT_KEY" "$UNENROLLED_CRT" "$UNENROLLED_KEY" <<'PYTHON'
import socket
import ssl
import sys
from contextlib import closing
from http.client import HTTPSConnection
from urllib.parse import urlsplit

origin, ca, client_cert, client_key, unregistered_cert, unregistered_key = sys.argv[1:]
authority = urlsplit(origin)
request_id = "89abcdef0123456789abcdef01234567"

def office_probe(host, cert=None, key=None, *, check_request_id=False):
    context = ssl.create_default_context(cafile=ca)
    if cert:
        context.load_cert_chain(cert, key)
    with socket.create_connection(("127.0.0.1", 18443), timeout=10) as peer:
        with closing(HTTPSConnection(authority.hostname, context=context)) as conn:
            conn.sock = context.wrap_socket(peer, server_hostname=authority.hostname)
            conn.request("GET", "/_edge_healthz", headers={
                "Host": host, "X-Request-ID": request_id,
            })
            with conn.getresponse() as response:
                if check_request_id and response.getheader("X-Request-ID") != request_id:
                    raise SystemExit("request ID mismatch")
                return response.status

if office_probe(authority.netloc, client_cert, client_key, check_request_id=True) != 200:
    raise SystemExit("registered certificate rejected")
if office_probe("invalid.example.test", client_cert, client_key) != 421:
    raise SystemExit("unexpected authority result")
if office_probe(authority.netloc, unregistered_cert, unregistered_key) != 403:
    raise SystemExit("unexpected unregistered certificate result")
try:
    no_client = office_probe(authority.netloc)
except ssl.SSLError:
    pass
else:
    if 200 <= no_client < 400:
        raise SystemExit("request without a certificate accepted")
PYTHON
~~~

#### Move the office listener to its own Deployment

Schedule a brief office interruption for the first release with the split
listener. The incumbent edge Pod holds the hostPort until the replacement
edge Pod becomes ready and the incumbent stops. The new `office-origin`
Deployment can bind and forward to the edge Service once the hostPort is
free. A rollback across the split moves the same binding back. Allow up to
150 seconds for the split edge to drain and terminate, plus startup time for
the restored listener.

Before the precheck and upgrade, issue certificates for the office hop using
a dedicated CA from the existing local PKI. Retain the CA and private key in
the issuer directory.

~~~bash
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$OFFICE_HOP_CA"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls issue-office-hop \
  "$OFFICE_HOP_CA" "$OFFICE_HOP_GENERATION"
~~~

Add the generation's `ca.pem` as `office-hop-ca.pem` to both TLS Secrets.
Add `office-origin-hop.pem` and `office-origin-hop.key` to the Secret named
by `cutover.office.tls`. Add `public-edge-hop.pem` and `public-edge-hop.key`
to the Secret named by `inputs.entryTLS`. Keep the existing keys in both
Secrets. The office origin verifies the edge's server certificate and the
edge requires the origin's client certificate on the dedicated TLS listener.
Only that listener accepts the forwarded visitor address. NetworkPolicy
scopes Pod ingress to the origin, while mTLS authenticates the hop including
traffic originating on the node.

Use new names for the TLS Secrets so rollback can recover the incumbent
configuration. The release [renders both ConfigMaps](#k3s-entry-settings) from
its commit. The release command adds a checksum of the UIDs and resource
versions of mounted ConfigMaps and Secrets to each Pod template before
planning and Helm execution. A metadata-only update can also restart the
Deployment that mounts the changed input.
Set `images.office-origin` to the approved listener digest. The
incumbent edge image can supply that digest for the split.

For the office-enabled release, create a versioned Secret named by
`inputs.antibotStore` from the dictionary returned by
`depositarai.operations.deployment.public_entry.antibot.challenge_store_secret`.
Pass a newly generated 64-character lowercase hex password from private
storage. The Secret supplies the policy to Anubis and the password to quota
Redis. Keep the Secret immutable and use a new name for a coordinated
rotation. After the initial transfer, both edge Pods share challenge state
during a rollout. The precheck can use its isolated in-memory policy with
Redis disabled. The edge uses Recreate in the precheck and other profiles
without the office-enabled shared store.

The first split release requires 2,350 mCPU of headroom, including the
2,000 mCPU edge surge, 250 mCPU for the new origin and 100 mCPU reserve.
Additional template changes add to this requirement. Keep the origin image
and its TLS Secret pinned across ordinary releases. The preflight and release
receipt report `office_origin_template_changed`. When true, plan a separate
maintenance window for the exclusive listener replacement.

Measure issue #1096 AC-3 on the next release. Run both the API Service and
office entry probes at five requests per second while the release replaces
the API and web Pods. Exercise the rolling edge group in the same release.
Record connection failures, 5xx responses, and quota responses separately
for each path in the release receipt. Both paths must have zero connection
failures and zero 5xx responses.

### GPU 暖機

全新安裝時，使用 [`deploy/k3s/gpu/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/gpu)
的 admission policy（`admission.yaml`）、RuntimeClass（`runtime-class.yaml`）
與四卡 device plugin（`device-plugin.yaml`）。外掛從 `depositarai-gpu-handoff`
ConfigMap 的 `uuid` 讀取四個以逗號分隔的 GPU UUID，節點須有
`depositarai-gpu-handoff=approved` 與 `depositarai-gpu-product=approved` label。

外掛使用 NVML，裝置可能已開啟但沒有 CUDA compute PID。
由具完整宿主 PID 可見性的主機管理者，以 `nvidia-smi` 比對 UUID 和 device
minor，核對 CUDA compute PID 與對應字元裝置的開啟檔案（例如用 `lsof` 或
`fuser`，涵蓋外掛、代理程式及其他裝置持有者）。任一持有者未清除、命令失敗
或觀測範圍不足都要停止。

Deployment 每個最多等 120 秒。`status.observedGeneration` 須追上
`metadata.generation`，且總數與 updated、ready、available replica 數均須
等於 `spec.replicas`。先前失敗留下的 `ProgressDeadlineExceeded` 會讓
`kubectl rollout status` 立即失敗，因此 Deployment 用上述欄位判斷就緒。

GPU Deployment 就緒後，先依 namespace、Pod 和容器合併 kubelet PodResources
List 按 NUMA node 回報的裝置列，再核對 scope/answer/reranker 各 1/2/1 張，
並與 Pod 裝置視圖比對 UUID、型號及 VRAM。Scope Pod 的 startup 與 readiness
probe 都會核對唯讀 model cache 中的 scope manifest SHA-256，並確認 Ollama
列出相符的模型名稱與 ID。只有舊版 scope 模型的 cache 會讓 rollout 停在未就緒。
從 conversation API Pod 檢查
scope 和 answer 的 Ollama `/api/tags` 都回 HTTP 200，再執行產品暖機。
`GPU_GATE_SECONDS` 是整段 GPU 檢查的秒數，不得超過維護窗口的剩餘時間，
涵蓋最多 45 秒的 Ollama 就緒等待、暖機、具認證的 readiness、rerank 與 GPU residency 核對。
`GPU_WARMUP_SECONDS` 為核准的雙模型暖機時間，最多 300 秒。`EXPECTED_API_SHA`、
`EXPECTED_MANIFEST`、`EXPECTED_DOCUMENTS` 取自映像和 catalog 收據。
內外兩層 `timeout` 涵蓋整段檢查；逾時或失敗時停止，依
[站台回復與交接](#k3s-recovery)回到已驗證的版本。

~~~bash
timeout -k 2s "$((GPU_GATE_SECONDS + 2))s" \
  kubectl -n depositarai-shadow exec -i deployment/conversation-api -- \
  timeout -k 2s "${GPU_GATE_SECONDS}s" python -B - "$GPU_WARMUP_SECONDS" \
  "$EXPECTED_API_SHA" "$EXPECTED_MANIFEST" "$EXPECTED_DOCUMENTS" <<'PY'
import json
from pathlib import Path
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request

from depositarai.api.shared.peers import service_address
from depositarai.model_policy import OLLAMA_BASE_URL
from depositarai.operations.shared.runtime_probe import ProbeTransport, probe_models
from depositarai.reranker.contract import validate_order
from depositarai.secrets import read_secret
from depositarai.transport.http import HTTPRequest

budget, revision, manifest, documents = sys.argv[1:]
deadline = time.monotonic() + 45
pending = {"scope", "planner"}
tags = HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ())
while pending:
    for role in tuple(pending):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("Ollama /api/tags readiness timed out")
        try:
            reply = ProbeTransport(role).send(
                tags, timeout=min(2, remaining), max_bytes=128 * 1024
            )
        except OSError:
            continue
        if reply.status == 200:
            pending.remove(role)
    if pending:
        time.sleep(1)

warm = probe_models(budget_seconds=int(budget), parallel=True)
print(json.dumps(warm, sort_keys=True))
if warm["status"] != "ready":
    raise SystemExit("scope or answer warmup failed")

opener = build_opener(ProxyHandler({}))
headers = {"Authorization": "Bearer " + read_secret(Path("/run/secrets/api_key"))}

def request(url, timeout, *, headers=None, body=None):
    with opener.open(Request(url, data=body, headers=headers or {}), timeout=timeout) as reply:
        return json.loads(reply.read(16384))

api = "http://127.0.0.1:8000"
version = request(api + "/v1/version", 5, headers=headers)
if (version["revision"], version["catalog_manifest_sha256"]) != (revision, manifest):
    raise SystemExit("API commit or catalog identity mismatch")
ready = request(api + "/readyz", 30, headers=headers)
if ready != {"ready": True, "documents": int(documents), "reranker_ready": True}:
    raise SystemExit("catalog, embedding or reranker readiness failed")
reranker = service_address("reranker", 8001)
body = json.dumps({"query": "Taipei", "passages": ["Taipei is in Taiwan."]}).encode()
validate_order(request(reranker + "/rerank", 10, body=body,
                       headers={"Content-Type": "application/json"}), 1)
print("private API and reranker ready")
PY
~~~

暖機核對 scope/answer 釘選 digest、實際完成回覆、context 與完整 GPU residency。
API readiness 執行真實查詢，核對 embedding digest 並驗證 768 維向量，且
reranker health 只能在 GPU 暖機成功後出現。記錄每張卡的 VRAM 峰值及暖機時間。

<a id="k3s-refresh-retention"></a>

#### AC-3 的 refresh 與來源保存期限

- **協調者的 root 步驟。** 將 `deploy/k3s/host/phase2.yaml` 的
  `container-log-max-size=10Mi` 與 `container-log-max-files=3` 合併到既有
  `kubelet-arg` 列表。於批准窗口重啟 k3s，核對節點 Ready，並讀取 kubelet
  `configz` 的 `containerLogMaxSize=10Mi` 與 `containerLogMaxFiles=3`。
  在隔離 namespace 以合成輸出超過 30 MiB，核對實際輪替與檔數，移除測試 Pod。
  繼續執行上節限定 namespace 的 archive 清除。閒置的現用 CRI 檔仍按大小輪替。
- Office listener 的輪替另依 #714 驗收。依 [來源與應用程式保存期限](#source-data-expiry)
  核對 k3s Redis rewrite。啟用搜尋紀錄前，執行
  [k3s 搜尋紀錄保存檢查](#k3s-trace-retention)。
- Collector 沿用 [#833 觀測資料保存規則](#observability-retention)。節點來源
  日誌、存取權及中央收集驗收通過前，保持 `rawQuestionEvents=false`。
  啟用未遮蔽提問時，須先核對並設定 `sourceLogExpiryReady=true`。

**安裝單一 refresh 排程。** 設定 `cutover.refreshSlot=seed` 並使用此
release 的 API 映像。Deployment 首次增加不可變 selector，須在流量切換前
重建 seed API。備妥操作帳號所有的 0700 refresh root，以其中的 `cache`
目錄作為專用、預綁 Retain PVC 的 volume root。API 使用相同 UID 唯讀掛載
已封存的 bundle 子目錄。確認索引卷能容納 seed、active 與 standby 三代，
並為 cache 設磁碟配額。每月檢查 cache；在 128 次收據上限前暫停排程，
依私有備份流程封存 cache，保留 active/standby bundle、最新觀測及其證據。
On a node without filesystem quotas, use a fixed-size local filesystem image
and require its mount before starting the refresh service.

- 從同一份 staging 收據填私有 JSON 的 `seed` 欄位 `bundle_id`、
  `manifest`（manifest SHA-256）、`vectors_sha256`、`documents`、
  `bundle_path`（操作帳號可驗證的封存目錄）與 `revision`（現役 API
  映像與操作 checkout 的同一 revision）。外層填 `root`、`cache_claim`、
  `embedding`（原 staging inputs 的 embedding 區塊）、`kubeconfig`，
  及 `api_key`、`admin_password`、`ca` 的檔案路徑。JSON 與憑證用 0600。
- 使用專用 namespace 的操作憑證，允許讀 Pods、EndpointSlices、Deployments
  和 Service，建立／清除 standby Deployments、ConfigMaps、Secrets，及
  patch standby Deployments 的 replicas 和 conversation API Service。
  零副本的 seed 復原時也須允許 patch seed Deployment 的 replicas。
  The host provisions this namespaced Role. At release time, set
  `--set-string "refresh.capacityReader=$REFRESH_USER"`, where `REFRESH_USER`
  is the Kubernetes username in the refresh kubeconfig. Before enabling the
  timer, set `REFRESH_KUBECONFIG` to that kubeconfig and verify the permissions.
  Both list checks must return `yes`, and the cluster-wide Secret creation check
  must return `no`.

  ```bash
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list nodes
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list pods --all-namespaces
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i create secrets --all-namespaces
  ```

  [憑證預檢](#k3s-internal-tls)沿用 refresh 的
  CA 檔和索引連線。先驗收節點到兩個後端與 API 的私有路徑。
  同一 root 的 flock 涵蓋準備、等候及切換。維護者須停用 timer、確認 service
  結束並取得同一目錄鎖後才執行 Helm 或 staging。
- Create the [refresh status directory](#refresh-alert) before the first run.
- 先設定[發行步驟](#k3s-release-transaction)中 Prepare 的名稱，並執行步驟 1 的
  `make release ARGS="--pull-only $SITE"`。它會建立 `as_refresh` 使用的
  checkout 和工具，不會更動站台。
- 以[發行收尾指令](#k3s-release-transaction)安裝 user unit，確認收據的下次
  觸發時間是 19:30 UTC。Timer 啟動的 service 帶有 `--scheduled`，在
  19:30–19:32 UTC 之外啟動時不執行 refresh，輸出 `failed` 與
  `outside_start_window`，以退出碼 1 結束，unit 記為失敗。不帶
  `--scheduled` 的手動執行仍回報 `skipped`，退出碼為 0。
  `TimeoutStartSec=76min` 從 service 啟動起算，涵蓋兩階段、等候與收尾。
  準備階段最長 65 分鐘，20:35 前完成雙掃描一致性檢查、bundle 與索引驗證，
  並確認 standby 完全就緒。20:40 UTC 開始五分鐘切換窗口。重新確認 standby，
  20:43 前才允許切換，20:44 前經 Service 驗證版本、catalog manifest 與
  具認證的 `/readyz`，保留最後一分鐘撤回。部署、實機測試及其他共用 writer
  的操作一律避開 19:25 UTC 至 20:48 UTC 前，涵蓋啟動前五分鐘緩衝
  及遲啟 service 的 systemd 啟動逾時。
- 排程結果 `deferred`（退出碼 0）代表延至下次排程。原因
  `prepare_deadline` 表示準備超時或剩餘時間不足以完成下一批向量，
  `promotion_window_missed` 表示錯過仍能保留驗證與撤回預算的切換時間。
  原路由持續服務，辦公室 heartbeat 仍會獨立探測網站。確認現役路由後，
  將失敗候選記為 `previous` 並縮至零副本，等候 Pod 終止並釋放 requests。
  `idle_api` 記錄縮減結果（`ok`、`failed` 或 `skipped`）。若輸出
  `candidate_scale_down_error`，檢查副本數與 refresh 權限。下次建立候選前
  會重試失敗的縮減並清除舊 standby。成功切換後，原現役 refresh slot
  維持暖機，直到下次清除。重複延後時，檢查
  journal 的 `stage` 及來源、建索引或冷啟耗時，再確認現役健康。
  One deferred night stays quiet. Two in a row raise the
  [nightly refresh alert](#refresh-alert).
  The journal's `capacity` field records free CPU, memory and GPU and the
  candidate's requests. When the scheduler capacity read fails, refresh exits
  with status `scheduler_capacity_unavailable` and the exception class, before
  updating the journal or catalog cache. The active slot stays routed.
- 切換前在隔離環境完成遲啟、重複、驗證失敗及向量重用的受控測試。
  核對拒絕結果，並確認原路由與現役 writer 保持原狀。
  切換後驗收兩次經正式路由的 k3s 排程 refresh，記錄
  推論與搜尋延遲，並作為 AC-5 退役的前置條件。#683 AC-5 的 extent
  變更重建與路由讀回，由切換前現役或切換後 k3s 首次成功取得該證據的排程
  refresh 驗收。
- 如果留下 `pending`，保持排程停用並從相同 checkout 執行
  `python3.13 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback`。
  原 API 若為零副本，先啟動並驗證它，再切回路由。
  清除 `pending` 前須確認 Service 只有原 API endpoint，且原 release、
  manifest 與具認證的 readiness 皆通過。

<a id="prepare-product-host"></a>

## 本機產品 CLI 的前置條件

k3s 站台不使用 Docker Compose。主機由管理者依[需要管理者的步驟](#k3s-admin-steps)
準備，站台輸入依 [Helm 與隔離資源](#k3s-helm-inputs)提供。

產品 CLI 是 `scripts/depositarai.py`。它提供站台公告、索引憑證與資源摘要等命令，
也負責離線的 metadata 同步。執行前先備妥下列條件：

- CLI 需要 Python 3.13 和幾個套件，主機內建的 `python3` 通常是較舊的版本。請先依
  [開發指南](development.md#set-up-the-python-checkout)建立虛擬環境並啟用它。啟用後，
  範例中的 `python3` 就是這個環境的 Python，套件也已裝好。
- 隔離演練要確認實際的執行檔與標準函式庫都來自獨立的環境。
- 使用已提交且沒有未提交修改的 checkout；整個準備流程使用同一版本。

`sync` 需要一個 Git 外的私有目錄，以 `--state-root` 指定。選項與目錄的限制見
[`sync` 的選項與狀態目錄](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#sync-的選項與狀態目錄)。
已核對的 metadata 快照可用 `sync --snapshot` 離線匯入。

`sync` 不讀取模型。模型檔案的核對指令見
[模型取得](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-models)。
這個目錄可使用 NFS 等網路檔案系統。
建議放在本機持久儲存，避免網路延遲或中斷拖慢操作，以及遇到檔案鎖定
或收據寫入失敗。

<a id="state-storage-trust"></a>

### 狀態儲存的信任範圍

正式環境須將操作端安裝（原始碼、直譯器與虛擬環境）、SSH 金鑰與其他憑證、
部署控制狀態放在本機儲存。採用網路儲存時，須使用經驗證身分且加密的傳輸，
並將儲存服務納入部署的信任範圍。

測試站接受共用網路家目錄的殘餘風險。操作端安裝、SSH 金鑰與其他憑證都從同一
網路家目錄載入，因此每項部署操作都信任該儲存服務及其網路。只將部署控制狀態移至
本機，仍會由同一網路家目錄載入程式與憑證。

<a id="persistent-usage"></a>

### 持久化用量

To see how much space the data uses, run these commands as root on the k3s
host. Set `data_path` to the local folder of the volume.

```sh
du -sh "$data_path"
df -h "$data_path"
```

| Data | Limit | What happens when it is full |
|---|---:|---|
| Quota Redis: AOF, RDB and files left by a rewrite | 512 MiB to start and rewrite, 112 MiB for each file | Redis refuses to start if the old data and a rewrite don't fit. If it can't write the AOF, the quota check refuses new requests. |
| Session Redis: AOF, RDB and rewrite files | 512 MiB (a guideline, nothing enforces it) | Check the automatic rewrite and the free disk space, and plan maintenance. |
| Model cache | 64 GiB | The [preflight](#k3s-preflight) refuses a copy above 95% and warns above 80%. |
| Receipts of `sync` in its `--state-root` folder | 16 MiB and 128 receipts | `sync` stops with `product_operation_failed` and the `error_type` `ValueError`. Other faults give the same output, so count the `op-*` files in that folder. |
| Private search traces | 100 MiB | New traces stop. Search still works. |

入口 Redis 維持同步 AOF 和自動重寫。重寫至少等到 AOF 合計 64 MiB，
且相對上次重寫後增加 100%。啟動預算計入現有檔案、現役增量檔剩餘空間、
重寫時並存的新 base 與增量檔，以及 manifest 和檔案系統的餘量。
若重寫反覆失敗，舊增量檔可能持續累積。檢查 Redis 診斷，並依實際需要在專用
檔案系統配置總量配額。

估算正常流量時，以每天 1 萬筆配額內請求、每筆約 0.6 KiB AOF 寫入為例，
每日新增約 5.9 MiB。若上次重寫後的 base 約 4 MiB，約 10 至 11 天會觸發
下一次重寫。若重寫耗時 10 分鐘，平均流量約再新增 42 KiB，檔案並存時約
需 68 MiB，加上 manifest 和檔案系統配置。用近期 AOF 增長量、重寫時間、
base 大小及尖峰流量更新估算，並確認檔案系統有足夠可用空間。

若舊檔超過啟動預算，安排維護並在隔離的私人儲存上重寫 Redis 備份副本。
核對計數和到期時間，在入口停止時還原整組資料。
保留可回復的副本在有獨立容量配額的私人備份。請勿移除使用中的 Redis segment。

## 站台資料的保存與接續

<a id="first-private-activation"></a>
<a id="first-build-from-source"></a>
<a id="first-catalog-sync"></a>
<a id="up-private"></a>
<a id="release-upgrade-and-rollback"></a>
<a id="legacy-dual-host-state"></a>
<a id="office-vm-hot-switch"></a>
<a id="failed-release-cleanup"></a>
<a id="end-release-rollback"></a>
<a id="recover-interrupted-release-stop"></a>

### 站台交接與回復

請依 [k3s 離線準備](#k3s-offline-prep)部署，並依[站台回復與交接](#k3s-recovery)保留可復原版本。

### 跨版本接續搜尋對話

升級、回退和主機重啟時保留已驗證的 session Redis PVC、簽章材料和相容的
session schema。同一個瀏覽器頁面可沿用尚未到期的 token 和最後提交的條件。
TTL 自建立起算 30 分鐘，每個 session 最多 20 輪。瀏覽器重整會開啟空白頁面；
需要保留對話時請保持原頁，待網站恢復後再送下一輪。

切換前確認現役與回退版本都支援
[網站 HTTP 契約](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/SEARCH_WEBSITE.md#browser-http-contract)。
已開啟的頁面沿用同一個 token 搜尋、復原與匯出；回退期間回應採回退版本的格式。

若 session 遺失、已到期或 schema 不相容，介面會保留既有畫面並提示「新搜尋」。
儲存待選澄清選項的 session 使用 schema 3。回退到只讀取 schema 2 的 BFF 時，
這些對話會提示「新搜尋」。一般 session 與已完成選擇的 session 使用 schema 2，
可以在兩版之間接續。
Redis 無法確認本輪狀態時，也會保留對話；待服務恢復後按「新搜尋」清除舊 session。
若清除失敗，原對話會留在頁面，可再次按「新搜尋」。如果送出問題後連線中斷，
原頁會先用原 token 核對本輪。若已提交且快照仍在，直接顯示該輪結果。若原結果
已無法取回，頁面會接續已提交的輪次，可繼續追問或送出新問題以取得目前的結果。
若確認尚未提交，可按「重試這次搜尋」送出原問題。若無法確認，保留原畫面並
提示「新搜尋」。同時有 1,000 個 session 時，新搜尋會提示連線已滿，既有
session 可繼續追問。

重啟後依[站台回復與交接](#k3s-recovery)核對工作負載及原 Redis claim。

<a id="observability-retention"></a>

### 觀測資料保存

啟用完整的 k3s 觀測收集前，核對下列期限與
[觀測 chart](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#data-and-storage)。
資料依期限清除。容量不足時可以提早淘汰。

| 資料 | 預設保存上限 |
| --- | --- |
| Prometheus 統計與國家或地區總數 | 13 個月（395 天） |
| Loki 逐筆問答、點擊及回饋事件 | 1 年（365 天） |
| Loki 連線與異常流量紀錄，含啟用時收集的 IP 位址 | 6 個月（180 天） |

Alloy 在收集時用本機資料庫判斷國家或地區，並將觀測請求與異常事件彙整成
Prometheus 計數。存取日誌到期後，只有國家或地區總數與事件類型等彙整數據
繼續保存，到統計期限即清除。維護者以合成資料核對兩個 Loki 租戶的到期設定、
compactor 刪除進度，以及 Prometheus 的時間和容量上限。核對已到期的逐筆紀錄
查不到，未到期的彙整仍可查詢。

啟用未遮蔽提問或 IP 收集前，先依[來源與應用程式保存期限檢查](#compose-retention-gate)
驗證來源日誌、Redis 與自願測試紀錄的到期機制。k3s 啟用
`rawQuestionEvents=true` 前，須完成節點來源日誌核對並設定 `sourceLogExpiryReady=true`。
停用收集時，依[退役程序](#retire-a-workload-and-its-copies)清理保存磁碟與副本。

<a id="k3s-search-traces"></a>

### 私有搜尋測試紀錄

k3s 預設關閉擷取。啟用前完成[保存檢查](#k3s-trace-retention)。在私有 Helm
values 設定 `trace.hostPath` 為核准資料節點上的專用本機磁碟目錄，
`trace.directory` 為 BFF 內的掛載路徑（預設 `/search-traces`）。上層 volume
目錄須有 BFF 的 GID、權限 `2770`。預先建立下層 `records`，由 BFF 的 UID
持有、權限 `0700`。kubelet 對上層核對 fsGroup，BFF 只掛載下層目錄。
Retain PV/PVC 只供 web Pod 使用，紀錄檔是 `0600`。若節點名稱與
`kubernetes.io/hostname` 標籤不同，將該標籤值填入 `trace.nodeHostname`。

公開入口使用現有具持久性的共用 session Redis。以私有檔案提供同一 namespace
下 `site-notice` Secret 的兩個項目 `trace-allowance-key` 與
`trace-deletion-contact`。金鑰用加密安全亂數產生，信箱須經維護者核准。
避免在指令引數、日誌、Helm values 或版控留存兩者的值。BFF 啟動時將私有檔案
以 UID 持有的 `0600` 模式唯讀掛載。更換 Secret 後需重新建立 web Pod。
每個經驗證的來源網段每 24 小時可開啟一段紀錄。

<a id="k3s-trace-retention"></a>

#### k3s 搜尋紀錄保存檢查

- 核對[節點來源保存和 Redis readiness](#k3s-refresh-retention)。確認 session Redis
  與 quota Redis 使用已綁定的持久卷、最近 rewrite 的 readiness 正常，並清理舊副本。
- 在 trace 所在節點安裝 `depositarai-trace-expiry.service.example` 與同名 timer。
  使用固定版本的來源和 Python 環境，以 BFF 的 UID/GID 執行。若使用 system unit，
  為 service 設定 `User=` 與 `Group=`。將 `--root` 指向主機上的 `records`。
- 啟用 hourly timer，確認重開機後仍會執行。保持擷取關閉，在目錄中放一筆已過期與
  一筆未過期的合成紀錄，手動啟動同一 service，確認只刪除過期紀錄後移除合成資料。
  確認 timer 已啟用、運作中且有下一次執行時間。持續監看成功結果，並在重開機後
  複查。若出現 `trace_prune_skipped`，當小時內私下檢查該 root。
- 檢查通過後才設 `trace.expiryReady=true` 與 `trace.enabled=true`。在核准窗口內
  持有 site-busy lease，從現役 chart 與 values 做原子升級，先確認差異只涵蓋 web
  和 trace 儲存物件。升級後核對 PV/PVC 綁定、BFF 掛載與權限，並以合成搜尋驗收。
  回退或關閉擷取後，保留獨立 timer，直到保留卷內紀錄全部到期或依退役程序清除。

公開入口缺少任一項設定時會關閉擷取選項。缺少設定、寫入程序不可用或額度已用完時，
擷取請求會依一般流程建立搜尋對話並回報未開始擷取。若整個 session Redis 不可用，
網站回傳 `503 session_store_unavailable`。內網入口只需要紀錄目錄。未配置目錄時，
擷取請求回傳 `503 capture_unavailable`。已配置目錄但寫入程序不可用時，內網搜尋對話
仍保留同意，並回報擷取暫時不可用。

兩種入口共用私有目錄、預設七天的保存期限與全站紀錄預算。已同意的搜尋須在同一個
BFF 內完成。撤回刪除、匯出與副本到期步驟見
[自願搜尋測試紀錄](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md#擷取狀態與撤回)。

## 資料重用與配方變更

The nightly refresh copies the vectors of datasets that didn't change. See
[Reuse catalog data](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CATALOG_CACHE.md)
for what it checks.

Metadata builder 或資料配方變更時，需要新 catalog、重新匯入及建立向量。
既有 state 的 metadata 基準若無法通過當前來源校驗，`--snapshot` 也不會繞過它；
先保留原始快照、收據與服務，安排隔離資料準備及部署交接。
目前命令不會自動遷移這種基準，也不會更新或回退現役 catalog。

已完成的資源摘要可在原計畫與抽取身分不變時沿用。

<a id="k3s-withdrawals"></a>

## 撤下不再公開的資料

Share one mutable eligibility ConfigMap across all k3s API generations.
Set `inputs.eligibility` to that object. Before enabling the writer, preserve
and validate any existing `withdrawn.json`. On a fresh object, have the
deployment operator seed the key with the bytes from
`depositarai.eligibility.encode(0, {})`. Set `eligibility.writer` to the existing
refresh kubeconfig identity. Verify it can patch only the named eligibility
ConfigMap and has the existing read access for route verification.

The [last step of a release](#k3s-release-transaction) installs the visibility
service and timer beside those of the refresh, with the same Python and
settings. The timer runs every hour at minute 05 UTC. To turn it on for the
first time, start `depositarai-k3s-visibility.service` once as the refresh
account. If that check succeeds, enable the timer. Then enable
`scrapeEligibility` in the observability release and set the product chart's
`eligibility.metricsNamespace` and `eligibility.metricsRelease` to that
release's namespace and name. Verify both gauges in Prometheus and the
three-hour freshness rule in Grafana.

Run the manual commands in the checkout of the live release, as the refresh
account. Set `refresh_config` to its private config file.

```sh
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" withdraw-dataset --dataset-id "$dataset_id"
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" restore-dataset --dataset-id "$dataset_id"
```

A manual withdrawal requires a UUID in the routed catalog. It is sticky
until restored. A restore deletes the entry so the hourly check can
withdraw it again if the source is still private. In either direction, wait
for the eligibility digest in the routed private `/v1/version` to match the
command output, then verify search and overview. This needs no Pod restart.

For a stale alert, check the timer and its last result with
`systemctl --user list-timers depositarai-k3s-visibility.timer` and
`journalctl --user -u depositarai-k3s-visibility.service`. Check the shared
ConfigMap's keys against the routed API and verify the upstream source before
rerunning the service. If the list is malformed, preserve the bad bytes
privately and restore the last verified canonical list. Disable the
visibility timer during rollback and keep the ConfigMap mounted.

[Dataset freshness and withdrawal rules](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)

<a id="catalog-daily-refresh"></a>

## 每日更新 catalog

來源資料在 catalog 重建並切換後可供查詢。請參考 [k3s refresh 排程](#k3s-refresh-retention)。

After a refresh with the result `refreshed` or `unchanged`, the catalog is also
written to `cache/download/catalog.sqlite.gz` in the refresh root. The website
offers it as `/catalog.sqlite.gz`, for people who query it with their own tools
or with the skill in `skills/ckan-catalog`. The file leaves out datasets that
are on the withdrawal list. When that list changes, the visibility command
deletes the file before it stores the new list, and then writes a new file.

Writing it comes last, so the refresh still counts as successful if it fails.
The log then has `k3s_refresh_catalog_file_failed`. With `TimeoutError`, it was
20:44 UTC or later, and systemd would soon have stopped the refresh. After a
failure there is no file, and the address answers 404.

`cache/download/made-from` records the catalog and the withdrawal list that the
file was made from. The hourly visibility check compares this with the present
state, and writes the file again if it is missing or doesn't fit. If the check
can't read the present state, it deletes the file.

`web-nginx` mounts only the folder `cache/download`, because the rest of the
cache names contact persons. Set the volume once, in `ARGS` of a
[release](#k3s-release-transaction). `CACHE_CLAIM` is the `cache_claim` of the
refresh settings. The release creates the folder.

```sh
make release ARGS="$SITE --set-string inputs.catalogDownload=$CACHE_CLAIM"
```

The file has what the site publishes, and what the refresh read from CSV and
PDF files. Contact persons, e-mail addresses and the phone numbers that the
command recognises are left out. Names in descriptions and documents stay,
because authors are part of a record. Whoever wants a correction asks the
publisher of the dataset. What changes or disappears at the source is changed
or gone in the next night's file.

The same command turns the saved records of any CKAN site into such a file,
without contents of files:

```sh
PYTHONPATH=src python3.13 -m depositarai.catalog.export records.jsonl --site https://ckan.example.org
```

<a id="catalog-cpu-budget"></a>

## 線上推論與 catalog 批次的 CPU 預算

k3s 由 chart 為每個工作負載設定 CPU 與記憶體的 requests 和 limits。發行前的排程
容量檢查見 [Release 交易](#k3s-release-transaction)。
查詢 embedding 使用 `keep_alive=-1`，readiness 會驗證模型並實際執行向量查詢。
270M 參數的 Q8 權重約 0.3 GB，另有推論緩衝區與程序開銷。chart 為
`filtered-embedding` 設定的記憶體 request 與 limit 都是 8 GiB。

<a id="ai-concurrency"></a>

## AI 搜尋併發

k3s 在 Helm values 的 `aiConcurrency` 區塊設定下表五個欄位，做法見
[k3s AI 搜尋併發](#k3s-ai-concurrency)。省略整個區塊或個別欄位時，採用下表的預設值。

| 欄位 | 預設 | 允許值與作用 |
| --- | --- | --- |
| `max_inflight_turns` | 1 | 1–4。單一 API worker 可同時處理的 AI 搜尋輪次，由 `SEARCH_API_TURN_SLOTS` 傳入。 |
| `scope_slots` | 1 | 1–2。範圍判定的 API 槽數，由 `SEARCH_API_SCOPE_SLOTS` 傳入。 |
| `answer_slots` | 1 | 1–2。規劃、重試、翻譯與摘要共用的 API 槽數，由 `SEARCH_API_ANSWER_SLOTS` 傳入。 |
| `scope_ollama_parallel` | 1 | 1–2。scope 容器的 `OLLAMA_NUM_PARALLEL`。 |
| `answer_ollama_parallel` | 1 | 1–2。answer 容器的 `OLLAMA_NUM_PARALLEL`。 |

每個模型的 API 槽數須小於或等於對應的 Ollama 平行度。重排與 CPU embedding 各有
固定一個模型槽。單一網路最多可等待一輪，全域最多四輪，其中一個等待位保留給私有請求。
同一客戶端同時只能有一輪執行或等待。入口等待最多 30 秒，計入輪次的 120 秒總期限。
可降級的忙碌請求依既有規則走純搜尋，純搜尋全域最多同時執行兩輪，公開請求最多佔一輪。
其餘忙碌請求回 429 與 `Retry-After`。入口與 session 的配額沿用既有政策。
BFF 最多並行送出 10 筆上游輪次，足以容納四個執行位與四個等待位，API 保持單 worker
及 16 條 HTTP 併發上限。摘要保持一輪一次並使用既有短等待隊列。

模型每次交換各自取槽。競爭時，來源網路輪轉，網路內依到達順序，私有請求也有服務機會。
Readiness 成功快取維持 30 秒，並行檢查共用一次後端探測，後端期限 25 秒。
單輪設定沿用原本的入場優先位。開啟多輪後 readiness 有獨立請求位，等候共用的
embedding 槽最多四秒。連續探測會與已等待的請求交替。
提高任一 API 併發值後，API 事件紀錄會以 `model_exchange` 分別記下模型槽的
`queue_ms` 與 `service_ms`。用 `request_id` 對應既有輪次事件的端到端時間。

取消時會移除等待者。API 槽數均使用預設值時，交換逾時即釋放模型槽，下一輪仍可
入場，並可能在 Ollama 內等待。提高任一 API 併發值後，已送出的交換會保留模型槽，
最多多讀五秒以取得終止回覆。重排會發出取消訊號並繼續讀取回覆；Ollama 使用非串流
回覆確認完成。

若終止回覆仍未確認，只有該次交換的槽維持佔用，期滿後等候者自動取得空出的容量。
範圍判定與回答依該請求的 `num_predict`，以每秒一個 token 加上 30 秒前置處理時間
估算保留上限。例如 64 tokens 保留 94 秒，2,048 tokens 保留 2,078 秒。重排與
embedding 保留 30 秒。API 記錄 `model_completion_unconfirmed`、`role` 與
`hold_seconds`，預設單槽設定的 `hold_seconds` 為 0。

調校從單槽開始。在核准的測試站維護時段先逐步提高 `max_inflight_turns`，
保留每模型一槽，
量測管線交錯的效益。再依 VRAM、模型常駐和延遲驗收，逐一調整各 runner 的 Ollama
平行度及對應 API 槽。在 release 切換期間，讓多輪設定只服務一個有效 API；
程序內的槽數無法跨 worker 或 replica 統計。調回單槽時先降低 API 模型槽數，
再降低 Ollama 平行度與在途輪次。

<a id="k3s-ai-concurrency"></a>

### k3s AI 搜尋併發

在 Helm values 的 `aiConcurrency` 區塊使用上表相同的五個欄位、預設值與範圍。
`conversation-api` 接收三個 API 槽數，scope 與 answer 各自接收 Ollama 平行度。
所有欄位維持 1 時，產生的工作負載設定與原設定相同。

| 設定 | k3s 來源與現行行為 |
| --- | --- |
| 在途輪次、scope 與 answer API 槽 | `aiConcurrency`，各預設 1。重排與 embedding 的槽及 readiness 優先序由 API 程式維持。 |
| Ollama 平行度與等待線 | scope 和 answer 的 `OLLAMA_NUM_PARALLEL` 由 `aiConcurrency` 控制。Ollama 的 `OLLAMA_MAX_QUEUE`、`OLLAMA_MAX_LOADED_MODELS` 都維持 1，scope 和 answer 保持常駐。 |
| 模型 context | 請求政策明確傳送 `num_ctx`，scope 為 4,096，規劃、翻譯及摘要用的 answer 為 16,384。維持同一政策以比較延遲、品質和每卡 VRAM。 |
| 公平隊列、入場及降級 | 由現行 API 與 BFF 程式執行。沿用前節的等待位、期限、公開與私有保留位，以及純搜尋與摘要上限。 |
| 配額 | BFF 及 session store 執行站內 session 與輪次上限。入口的訪客、來源網路及全站配額與時間窗，由既有入口設定和 quota Redis 執行。用實際核准的入口設定核對各層配額。 |

先留存同一路由、catalog 和模型的單使用者基線。使用 Helm 原子升級，一次提高
在途輪次，或成對調整一個 runner 的平行度與 API 槽數。每次驗證有效路由、
工作負載差異及未納入變更的 Pod 身分。scope 和 answer 使用 Recreate，
調整對應 runner 時須預留重載及暖機時間。以實際路由指向的 API 工作負載為準。
如果 refresh 已切到另一個 catalog slot，先取得符合該 slot 的維護及回復方案。
保留升級前的 Helm revision，驗證失敗即回退並確認入口恢復。

**正式值（2026-12-16 測試站量測）：五個欄位全部維持 1。** 量測使用同一路由、
catalog 與模型，四人案例在入口後以不同 session 並行，八人案例走辦公室入口的
單一來源網路。

| 設定（在途／scope 槽／answer 槽／scope 與 answer 平行度） | 四人完整回答 | 搜尋 p95（上限為單人 p95 的 2 倍） |
| --- | --- | --- |
| 1／1／1／1 與 1（單人基線） | — | 15.77 秒（p50 11.60 秒） |
| 2／2／2／2 與 2 | 21/24 | 35.68 秒，超過 30.80 秒 |
| 2／1／2／1 與 2 | 16/24 | 36.32 秒，超過 31.54 秒 |

兩組提高後的設定都未達「四人時至少 3/4 完整回答且 p95 不超過單人 2 倍」。
這批 GPU 上，多開 Ollama 平行度只會讓同卡請求分攤運算，單輪變慢，吞吐並未提升。
要增加同時完整回答的人數，需要更多 GPU 容量，不是調高槽數。

預設值下的八人過載：7 輪降級為純搜尋，17 個 429 都帶 `Retry-After` 且格式正確，
沒有 GPU OOM 或非預期的模型重載，每卡 VRAM 峰值 6,881 MiB。等待隊列、降級門檻
與入口配額沿用前節數值。日後更換硬體時，依本節程序重新量測再調整。

<a id="private-website-access"></a>

## 連線與試用

私有 k3s 站台依[現役版本、catalog 和辦公室入口](#k3s-serving-identity)核對服務。

遠端試用可從自己的電腦建立 SSH tunnel。將 `product_ssh` 設為 SSH 連線目標，
`loopback_ipv4` 設為 IPv4 loopback 的數字位址。

```sh
ssh -N -L "$loopback_ipv4:18083:$loopback_ipv4:18083" "$product_ssh"
```

保持連線，再於自己的瀏覽器開啟同一網址。這是私有試用入口；提供公眾使用時，
需另行配置 Anubis／APISIX 訪客入口、網域及 HTTPS。

### Gateway 停機前後的 native 公開入口

k3s 主機停機及回復依[站台回復與交接](#k3s-recovery)操作。

<a id="rerender-native-public-entry"></a>

依 [k3s 離線準備](#k3s-offline-prep) 重新產生入口設定，並依
[站台回復與交接](#k3s-recovery) 套用及驗證。

<a id="office-entry-smoke"></a>

#### 辦公室入口瀏覽器驗收

在可連到辦公室入口且已信任入口憑證的 Linux 客戶端執行。使用網站 CI 同版的
Node.js、Playwright 和 Chromium。第一次準備工具時，在 checkout 根目錄執行：

```sh
bash scripts/ci/install/install-tool.sh node "$HOME/.local/depositarai-node"
export PATH="$HOME/.local/depositarai-node/bin:$PATH"
bash scripts/ci/install/install-npm.sh web
(cd web && npm exec -- playwright install chromium)
```

將 `public_origin` 設為站台的 HTTPS 網址，`evidence_dir` 指向已存在、由操作帳號持有的
私有目錄。在切換、回退或恢復轉送後，傳入預期可查到資料的查詢：

```sh
node scripts/operations/office-smoke.cjs --entry "$public_origin" --output "$evidence_dir" \
  '找臺灣河川水質監測資料' '找花蓮縣河川水質監測資料'
```

每筆查詢使用全新的瀏覽器設定檔，
搜尋提交成功後，腳本會使用該次搜尋的 session token、版本和回答證明，向
`POST /api/interactions` 送出無效動作 `smoke_route_probe`。探測須收到 BFF 的
HTTP 422 `invalid_request`，此拒絕不會寫入應用程式事件或回饋統計。
入口或 APISIX 回傳 HTTP 404、405 或 403 時，路由驗收失敗。
有「新搜尋」按鈕時會按下以釋放 session。驗收舊版本時使用該版本
checkout 的腳本。暫存預設使用 `XDG_RUNTIME_DIR`，
找不到時使用系統的 `tmp` 目錄，也可用 `--temp-base` 指定本機目錄。
網路檔案系統會被拒絕。瀏覽器關閉後會清理暫存，清理失敗會留下警告。

每次在指定的存證目錄內建立一個私有子目錄，保存 `summary.json` 及各查詢
截圖（0600）。摘要記錄狀態、卡片總數、預設顯示的卡片數、耗時、提示及 session 釋放結果。
探測通過時，摘要中的 `interaction_request_id` 可對應到 BFF 的 HTTP 請求日誌。
結束碼 `0` 表示通過，`1` 表示入口、搜尋或互動失敗（例如錯誤頁、查無結果或逾時），
`2` 表示工具、參數或存證出錯。收到 `2` 時，先排除工具問題再驗收。

### 事先公告維護或服務降級

使用站台操作者帳號發布公告。網站在下次載入或重新確認存取時顯示公告，
即使維護尚未開始。已顯示的橫幅會在結束時間自動消失。

k3s 須先部署支援公告更新的 web 映像與 chart。將 `inputs.notice` 指向已建立的
可變 ConfigMap，並將 `notice.writer` 設為
[refresh 操作者](#k3s-refresh-retention)的 Kubernetes 使用者名稱。chart 的
`notice-writer` Role 只授權該 ConfigMap 的 `get` 和 `patch`，沿用 refresh
操作者對 `web` Deployment 的讀取權。將 `kubeconfig` 和 `namespace` 分別設為
該操作者的 kubeconfig 路徑和現役站台的 namespace。

```sh
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" set \
  --start "$maintenance_start" --end "$maintenance_end" \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" show
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" clear
```

`set` 和 `clear` 只修改 ConfigMap 的 `notice.json`。web Pod 會在每次存取
確認時讀取掛載檔案，無須重啟。`show` 立即讀取 ConfigMap，沒有有效公告時
回傳 `"notice": null`。網站更新還須等待 kubelet 同步（預設 1 分鐘）及
[ConfigMap watch 傳播](https://kubernetes.io/docs/concepts/configuration/configmap/#mounted-configmaps-are-updated-automatically)。
在健康節點上，以 120 秒為確認上限，期間重新載入辦公室入口確認橫幅出現或消失。
超時時檢查掛載與 kubelet 同步狀態。若回報 `site_notice_k3s_target_invalid`，
先核對現役 web Deployment 使用支援更新的 chart。

開始與結束時間須包含 UTC 偏移，例如 `2030-01-15T21:30:00+08:00`。
結束時間須晚於開始與目前時間，且在目前時間起 30 天內。
`scheduled` 顯示「預定維護」，`degraded` 顯示「服務降級」。
訊息限 120 字的純文字，含 HTML 或控制字元會回報 `site_notice_invalid_text`。
使用 `show` 確認目前有效的公告，使用 `clear` 提前撤下。訪客會以自己的時區
看到時間，並可在目前分頁關閉公告。實際停機時仍依[公開入口維護流程](#public-entry-modes)。

<a id="public-entry-modes"></a>

### 公開入口遇到異常流量

Anubis 的 fast 挑戰對一般瀏覽器使用難度 4。非瀏覽器 User-Agent 或缺少 `Accept`、
`Accept-Language` 任一標頭的請求使用難度 5。健康探測及公開網站檔案沿用既有入口路由。
策略變更需重啟 Anubis 才會生效。依[重新產生入口流程](#rerender-native-public-entry)
套用新封存並保留既有簽章金鑰。Anubis 重啟會清除記憶體中的未完成挑戰，訪客可
重新取得挑戰。從固定難度切換至新策略時，訪客可能需要重新完成挑戰以更新通行證。

入口會暫停有濫用證據的挑戰或通行證 10 分鐘。觸發條件包含同一挑戰多次提交錯誤的
解答、同一張無效通行證反覆提交、持續打到個別訪客額度，以及多次收到
`unsafe` 拒絕。一般挑戰重試、正常搜尋、站台限流與共用額度耗盡不會觸發封鎖。
重複提問只會產生警示。同一出口的其他訪客仍可使用各自的通行證。缺少可區分憑證的
流量仍受一般限流和挑戰約束；重新取得通行證後，訪客原有的 Redis 額度仍然有效。

每次封鎖記錄一筆 `abuse_block_started`，包含規則、請求 ID、短期來源代碼及
到期秒數。封鎖期間回傳 HTTP 429，`Retry-After` 與 JSON 使用相同的剩餘秒數。
入口重啟會清除暫時封鎖。若應用程式事件停用，重複提問與 `unsafe` 判斷也停用。

在私人入口設定的 `abuse_allowlist` 填入驗收及自有探測所用的來源 CIDR，以入口完成
可信代理位址轉換後看到的來源為準。IPv4-mapped IPv6 位址請使用原生 IPv4 CIDR。
免除暫時封鎖的來源仍需通過 Anubis、限流及訪客額度。健康端點可直接探測。
入口對限流和封鎖紀錄維護計數與抽樣，避免流量湧入時淹沒輪替日誌。

完整的 k3s 觀測設定會在 Grafana 載入觀測 chart 內的警示規則。
資料來源 UID 是 `observability-access`，以 `job="public-edge"` 接收入口的
決策記錄，按規則產生警示。請先在私有 Grafana 設定通知接收端。
即使 `observability_access` 關閉，收集器仍會轉送以代碼記錄的重複查詢
（`abuse_signal`）、封鎖決策及抽樣的 `rate_limit` 拒絕。
`observability_access` 預設關閉。啟用後，入口會另外寫入來源位址與 User-Agent。
只在資料保存政策核准、接收與存取限制就緒後啟用。

Grafana 每分鐘合計上一分鐘的速率與連線拒絕樣本，每筆樣本計一次，不使用累計值
推估總請求數。達到 12 筆並持續 2 分鐘才發出警示，讓短暫的實驗室尖峰有時間消退。
限流、額度及封鎖回應共用每分鐘 120 筆的抽樣預算。此警示只向通知接收端送出事件。

在準備入口前，維護者在私人入口設定核准正常與收緊兩組額度。正常組使用既有的
頂層設定。收緊組在 `tightened_quotas` 內填寫 `quota_per_guest`、
`quota_per_network`、`quota_global`、`session_limit`、`session_per_network`
及 `session_global` 六個整數。每項至多等於正常組，至少一項較低。個人、網段及
全站的比例限制與時間窗沿用原設定。依 [k3s 離線準備](#k3s-offline-prep)
配置 entry mode ConfigMap。切換模式後，以 HTTPS 核對訪客額度與搜尋行為。
維護時移除 ConfigMap 的 `open` key，確認首頁與 `/api/access` 回 HTTP 503，
且 `/healthz` 仍可回報後端健康。

<a id="public-request-investigation"></a>

#### 用關聯 ID 追查公開請求

1. 向使用者取得回應的 `X-Request-ID` 和約略的 UTC 時間。ID 是 32 位小寫十六進位字元。
2. 辦公室流量先查 VM 邊緣，再到部署主機查 origin TLS 前端。其他流量從公開入口的
   `public-edge` 開始。
3. 依序查 `public-edge`（含 Anubis 挑戰與驗證結果）、`public-entry`（APISIX）、
   native web gateway、對應版本的 BFF，以及私有 conversation API。下表列出各層在
   k3s 的 Deployment 與容器名稱。
4. 回滾期間，較早的 BFF 可能另發 ID。先以瀏覽器的 ID 查 native web gateway
   的紀錄。若流量走舊式非 native frontend，查 APISIX 的紀錄。有 `upstream_request_id` 時，
   以該值比對 BFF 與 API 的 `request_id`。欄位空白時沿用瀏覽器的 ID。

| 層 | Deployment | 容器 |
| --- | --- | --- |
| origin TLS 前端 | `public-edge` | `office-origin` |
| public edge | `public-edge` | `public-edge` |
| Anubis | `public-edge` | `antibot` |
| APISIX | `public-edge` | `public-entry` |
| native web gateway | `web-nginx` | `web-nginx` |
| BFF | `web` | `web` |
| conversation API | 現役 API Deployment（`conversation-api` 或 `conversation-api-<slot>`） | `conversation-api` |

將 `from_utc` 設為 RFC 3339 格式的 UTC 時間，例如 `2026-12-21T08:00:00Z`，
再依上表傳入 Deployment 與容器名稱：

```bash
k3s_request_lines() {
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$1" --container "$2" \
    --since-time "$from_utc" |
    jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
}
k3s_request_lines public-edge office-origin
```

`kubectl logs deployment/…` 只讀其中一個 Pod。滾動更新期間有多個 Pod 時，改用
`pod/<名稱>`。它也只讀目前的日誌檔。較早輪替出去的檔案留在節點的
`/var/log/pods` 下，需由主機管理者讀取。辦公室 VM 的
`edge` 容器仍在 Docker 上，在 VM 用[啟動函式](#office-vm-start-gate)的 Compose
命令取得容器 ID，設為 `edge_id`：

```bash
docker logs --since "$from_utc" --until "$to_utc" "$edge_id" 2>&1 |
  jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
```

從最後有紀錄的層比對事件、`status` 和 `duration_ms`。Anubis 用
`challenge_passed`、`challenge_retry`、`challenge_rejected` 和 `challenge_error`
區分 proof 結果。APISIX 用 `rate_limit` 和 `quota` 分別記錄限流和額度拒絕。
`upstream_503` 表示收到了沒有應用程式 ID 的 503，應檢查對應的
Uvicorn listener 容量。若是 native gateway 的 BFF 授權子請求遇到 503，使用者可能
收到 502。若缺少某層紀錄，先確認該層
的輪替時間與流量經過的路徑。紀錄欄位、Anubis 設定與存取限制見
[安全規範](https://github.com/ThreeMonth03/depositarAI/blob/main/SECURITY.md#investigate-website-abuse)。

<a id="first-native-public-entry"></a>

### 測試站首次啟用公眾入口

新站依 [k3s 離線準備](#k3s-offline-prep)部署，再依
[私有 mTLS 驗證](#k3s-office-mtls-preflight)及[辦公室入口驗收](#office-entry-smoke)
核對 TLS、搜尋及配額。

<a id="native-first-hop-tls"></a>

#### HTTPS 入口

目前站台使用[辦公室 VM 入口](#office-edge-tls)。

### 檢查入口憑證到期

Run both checks. Each one reports an error when an expected file is missing.

**On the office VM.** Set `EDGE_TLS_VM_DIR` to the certificate folder that the
deployment uses. The folder must also have `office-ca.crt`, the certificate of
the CA that signed the VM's server certificate. Replace it after a rotation.
Never copy the CA's private key.

```sh
python3 scripts/depositarai.py edge-tls inventory-vm --vm-dir "$EDGE_TLS_VM_DIR"
```

It prints one row for each certificate, with the expiry time in UTC and the
full days left. A bundle has one row for each certificate in it. `status` is
`warning` when 21 days or less are left. It is `error` at 7 days or less, and
when a file is missing or can't be read. The command exits with 1 if any row is
an `error`.

**In the cluster.** Run this on the operator host. Set `release` and
`namespace` to the Helm release and the namespace of the site.

```sh
manifest=$(mktemp)
helm get manifest "$release" --namespace "$namespace" > "$manifest" &&
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight \
  --release-tls "$manifest" --kubeconfig "$KUBECONFIG" --namespace "$namespace"
rm -- "$manifest"
```

It checks every certificate that the installed release uses, including
`vm-ca.crt`, `public-edge.pem`, `public-entry.pem` and `ca.pem`. `findings`
lists each certificate with 30 days or less left. `status` is `blocked` at 14
days or less, and when one of these files is missing or can't be read. Every
[release](#k3s-release-transaction) runs the same check first. Between releases,
Grafana warns at 30 and at 7 days about the Secrets in
`productHealth.secretNames`.

Certificates that need a private key also have a `key_status` and a `key_code`.
The command looks at the key file's owner, mode and links. It doesn't open the
key. The key must be in the same folder as its certificate and belong to the
account that runs the command, with mode `0600` or stricter. It must be a
regular file with no other hard links, and no folder in its path may be a
symbolic link.

| `key_code` | 處理方式 |
| --- | --- |
| `ok` | 中繼資料檢查通過。 |
| `tls_key_missing` | 將該世代的配對私鑰還原到憑證旁，或依輪替流程準備完整的新世代。 |
| `tls_key_unsafe_path` | 核對路徑各層及檔案類型。使用實際目錄及一般檔案存放配對私鑰。 |
| `tls_key_wrong_owner` | 請維護者核對部署帳號，將檔案擁有者修正為該操作帳號。 |
| `tls_key_unsafe_mode` | 確認檔案與世代正確後，用 `chmod 600` 收緊私鑰權限。 |
| `tls_key_generation_mismatch` | 檔案有多個硬連結。從受保護的備份還原該世代專用的配對私鑰，或輪替完整世代。 |
| `tls_key_inventory_missing`、`tls_key_inventory_invalid`、`tls_key_unreadable` | 核對現役世代的選擇紀錄及路徑，確認操作帳號可查詢該目錄與檔案的中繼資料。 |

若 VM 路徑使用 `current` 選擇世代，盤點從其同層的 `generation-*` 實際目錄
檢查憑證與私鑰。中繼資料能確認檔案位置、連結與權限，金鑰配對由正常的 TLS
部署驗證確認。

看到即將到期的警告時，安排維護時段，準備新的憑證與回退材料，依
[辦公室入口憑證輪替](#rotate-office-edge-tls)更換。
叢集內的 origin 憑證依 [k3s TLS 檢查](#k3s-internal-tls)盤點與輪替。
完成後驗證 `/healthz`，並重新盤點到期時間。

<a id="rotate-native-entry-tls"></a>

### 輪替 native 入口憑證

現役 k3s 入口管理者依[站台回復與交接](#k3s-recovery)安排維護和回退，
並按 [私有 mTLS 驗證](#k3s-office-mtls-preflight)核對新材料。

### 回退到純私有版本

回復現役站台時先依[站台回復與交接](#k3s-recovery)保持入口維護，再依
[k3s release 回退](#k3s-release-rollback)復原。

<a id="verify-private-loopback"></a>

### 驗證辦公室使用的私有 loopback

After initial setup, cutover, or rollback, check the loopback health endpoint
and home page from the gateway host.

```sh
(
  set -e
  status=$(curl --disable --fail --silent --show-error --max-time 5 --noproxy '*' \
    --output /dev/null --write-out '%{http_code}' http://127.0.0.1:18083/healthz)
  test "$status" = 200

  python3 - <<'PYTHON'
from contextlib import closing
from http.client import HTTPConnection

with closing(HTTPConnection("127.0.0.1", 18083, timeout=5)) as conn:
    conn.request("GET", "/")
    with conn.getresponse() as response:
        if response.status != 200:
            raise SystemExit("loopback home page request failed")
        if b'<div id="root"></div>' not in response.read(1024**2):
            raise SystemExit("loopback home page check failed")
PYTHON
)
```

需要從操作端診斷私有網站時，可用 SSH 轉送完成一次搜尋。辦公室網站透過
[HTTPS 邊緣入口](#office-edge-tls)使用訪客身分與配額。

<a id="office-edge-tls"></a>

### 辦公室 HTTPS 邊緣入口

辦公室瀏覽器 → VM HTTPS → 主機 Nginx（mTLS）→ Anubis／APISIX → native
gateway → 現役網站與 API。此部署預設使用 `direct`。VM 是公眾流量的唯一入口。
產品主機不得直接對一般公眾提供服務。主機只允許核准的出站來源 IPv4 /32，
並以釘選的 mTLS 用戶端 leaf 指紋辨識 VM。VM 無法直連時，使用
[`ssh-reverse`](#office-edge-ssh-reverse) 承載同一條 mTLS 連線。VM 使用
[Compose 設定](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/edge-tls/vm.compose.json)
中固定 digest 的 Nginx。現役 k3s origin 與 VM 的相容性
依[私有 mTLS 驗證](#k3s-office-mtls-preflight)核對。

<a id="prepare-office-edge-network"></a>

#### 準備網路與憑證

直連模式由維護者先核准辦公室可達的 VM IPv4、主機 IPv4 與連接埠，以及 VM 出站到主機時
實際使用的單一來源 IPv4。若實驗室共用 NAT，可經維護者核准沿用主機實際看到的
出口 /32。在主機防火牆或上游 ACL，只允許該 /32 存取主機入口埠。
共用 /32 限縮網路來源。主機另驗證用戶端憑證鏈和釘選的 leaf 指紋，確認 VM 身分。
實驗室的其他電腦即使使用相同出口，缺少用戶端憑證仍無法通過 mTLS 驗證，會在轉送至
Anubis／APISIX 之前遭拒。Nginx 可在 TLS 層中斷連線，或先回 HTTP 400。
VM 的入口埠只綁私有介面並對核准的辦公室來源開放。
正式網域、信任的憑證與網路規則由維護者安排。

驗收可用短期測試 CA。設 `office_dns` 為入口設定 `public_origin` 的主機名稱，
`origin_dns` 為另一個 DNS 名稱，`edge_certs` 為 Git 外尚未存在的私有目錄。

```sh
bash tests/support/generate-edge-tls-test-certs.sh "$edge_certs" "$office_dns" "$origin_dns"
```

主機操作帳號使用 `origin/`（伺服器憑證及私鑰、VM client CA 公憑證）。VM
操作帳號使用 `vm/`（辦公室伺服器憑證及私鑰、VM 用戶端憑證及私鑰、origin CA
公憑證、辦公室 CA 公憑證）。驗收客戶端信任 `probe/office-ca.crt`。透過核准的私密管道傳遞材料，
目錄設 0700、檔案設 0600。各 CA 簽發私鑰留在簽發端，`probe/` 的其他測試
材料也不傳給正式代理。正式輪替使用獨立 CA 及符合 SNI 的 DNS SAN。

<a id="deploy-office-edge-origin"></a>

#### 部署主機入口

以 [k3s 的私有 office mTLS 驗證](#k3s-office-mtls-preflight)部署 origin，確認
VM 來源、服務端憑證與核准的用戶端憑證指紋，再連接 VM listener。

<a id="deploy-office-edge-vm"></a>

#### 部署 VM 與驗收

把 VM 材料放入 `EDGE_TLS_VM_DIR` 所指的私有世代目錄。用相同來源版本產生 Nginx
設定。`origin_address` 是 VM 可直達的主機入口 IPv4，TLS 驗證使用 `origin_dns`。
`EDGE_TLS_VM_BIND` 指定核准的 VM IPv4，`EDGE_TLS_PUBLIC_PORT` 必須與
`public_origin` 一致。

以 0600 私有設定檔保存允許的用戶端 IPv4 CIDR，每行一個。將路徑設為
`office_client_cidrs_file`。只列入維護者核准的實驗室區域網路網段。
每段都要傳給一個 `--allow-client-cidr`。清單至少一段，必須是寫到網段邊界的
IPv4 CIDR，不接受涵蓋全部位址的網段。兩種傳輸均在 VM stream 層依 TCP peer
比對，未列出的來源在 TLS 前斷線。上游若把外部連線的來源改寫成允許位址，
VM 會看到改寫後的位址。網管仍須確認沒有將此入口埠轉送給網際網路。

TLS 入口會統一套用安全標頭。防爬頁可從同源載入資產，並使用 Blob worker 和內嵌字型。
`/robots.txt` 允許索引首頁，並排除 API、驗證與診斷路徑。版本化網站資產可快取
一年，其他回應維持 `no-store`。

辦公室 VM 與同主機 HTTPS 入口的第一跳預設允許 4,096 條連線，每個來源位址
16 條。每條轉送連線最多使用四個 Nginx worker socket，因此 18,432 個
worker 連線額度仍保留 2,048 個餘量。512 MiB 的代理記憶體上限以每條連線
96 KiB 估算。首次套用此預算時，依部署流程重建代理，以套用新的記憶體及
20,480 個檔案描述符額度。

stream 到容器內 TLS listener 的連線時限為一秒。該 HTTP listener 使用
`client_header_timeout` 將 TLS 交握與完整標頭的時限設為 10 秒。
`client_body_timeout` 允許兩次讀取本文之間等待 10 秒。請求本文上限為 4 KiB，
與網站 API 契約一致。HTTP keep-alive 閒置五秒後關閉，使用達兩分鐘的連線在
請求處理後關閉。Nginx 的本文及 stream 計時器按 I/O 間隔運作。

在第一次保留 listener 的停機更新前，先以這套部署資產更新正在使用的 VM 代理。
`render-vm` 將雙語維護頁和故障頁封入 Nginx 設定。計畫停機時，VM 回 `503` 和
`Retry-After`。非計畫停機時，VM 自行產生的 502、504 依
[入口自產錯誤規則](#office-edge-local-errors)回應。有預計恢復時間時，維護頁顯示 UTC 時間，
已開啟的搜尋頁換算為瀏覽器當地時間。沒有估計值或估計時間已過時，頁面顯示稍後恢復，
`Retry-After` 提示等待 60 秒。已開啟的搜尋頁會保留失敗的搜尋文字，供使用者手動重送。

依[保存期限流程](#compose-retention-gate)檢查 VM 的容器輪替設定。產品主機的
k3s 日誌輪替依 [refresh 與來源保存期限](#k3s-refresh-retention)核對。
若有現役入口，先讓它進入維護並確認停止轉送。尚未支援維護頁的現役入口須先停用對外監聽。
`office_retention_steps` 指向操作者準備的檢查腳本。該腳本須從核准來源確認新 VM 的
HTTPS 回應維護狀態，並在產品主機完成適用的重建後保存期限檢查。任何檢查失敗均須傳回非零狀態。

<a id="office-vm-start-gate"></a>

在 VM 的 Bash 工作階段先定義下列函式，供部署、傳輸切換及回退使用。啟動前先在
目標世代寫入維護標記。Compose 啟動與保存期限檢查都成功後才移除標記。若任一步驟
失敗，先排除原因，再用同一世代重試。

停止現役代理前，先確認它回應維護頁。在現役世代目錄寫入內容為 `unknown` 的 `maintenance`
檔，再執行 `curl --cacert "$office_ca" --silent --show-error --output /dev/null --dump-header - "$public_origin/" | grep -Eic '^HTTP/[0-9.]+ 503|^X-DepositAR-Maintenance: planned'`。
輸出 `2` 才停止代理，代表回應是 503，而且標頭有 `X-DepositAR-Maintenance: planned`。若是其他數字，刪除 `maintenance` 檔恢復服務並排除原因。

```bash
office_vm_direct_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json "$@"
}
office_vm_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json \
    -f deploy/edge-tls/vm.ssh-reverse.compose.yaml "$@"
}
office_vm_start_with_retention() (
  set -o pipefail
  : "${EDGE_TLS_VM_DIR:?}" "${office_retention_steps:?}" &&
  umask 077 &&
  printf '%s\n' unknown > "$EDGE_TLS_VM_DIR/maintenance" &&
  "$@" config --format json |
    jq -e '(.services | length > 0) and all(.services[].logging;
      .driver == "local" and .options["max-size"] == "10m"
      and .options["max-file"] == "3")' >/dev/null &&
  "$@" up -d --pull never &&
  edge_id=$("$@" ps -q edge) || return
  docker inspect --format '{{json .HostConfig.LogConfig}}' "${edge_id:?}" |
    jq -e '.Type == "local" and .Config["max-size"] == "10m"
      and .Config["max-file"] == "3"' >/dev/null ||
    { printf '%s\n' vm_listener_logging_policy_invalid >&2; return 1; }
  bash -se < "$office_retention_steps" &&
  rm -- "$EDGE_TLS_VM_DIR/maintenance"
)
```

```bash
umask 077
export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
export EDGE_TLS_VM_DIR EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
mapfile -t office_client_cidrs < "$office_client_cidrs_file"
office_allow=()
for cidr in "${office_client_cidrs[@]}"; do
  office_allow+=(--allow-client-cidr "$cidr")
done
python3 scripts/depositarai.py edge-tls render-vm --public-origin "$public_origin" \
  --origin-name "$origin_dns" --origin-address "$origin_address" \
  --origin-port "$origin_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
office_vm_direct_compose pull &&
office_vm_start_with_retention office_vm_direct_compose
```

先用 `curl --cacert "$office_ca" --fail --silent --show-error -o /dev/null "$public_origin/healthz"` 驗證整條 HTTPS 路徑，
再使用同一 origin 完成 Anubis 挑戰、訪客搜尋、追問與 reset。核對 Anubis 和訪客
cookie 的 Secure 屬性。從兩個核准來源送出請求，核對 Redis 各自的來源配額；
加入偽造轉送標頭時，計數應仍落在實際來源。保留經清理的狀態碼、版本與計數，
cookie、token 與原始資料留在私有紀錄內。正常切換與回退後，再核對相同主機代理
container ID、HTTPS 搜尋及配額。

變更允許清單時先保留上一份設定，在同一世代另產生暫存檔。用現役 VM Compose 的
`nginx -t` 檢查暫存檔，再替換設定並重載。切換傳輸前，先在仍運行的反向入口
套用清單，保留 VM 管理 SSH 連線，從核准的實際辦公室用戶端確認 HTTPS。
若驗證失敗，透過管理連線還原舊設定、檢查並重載。保留現役反向轉送，等允許來源驗證
通過才切換。驗收時記錄 VM 的介面位址、入口監聽 socket、渲染出的清單，以及
未列入來源在 TLS 前遭拒的結果。含實際位址的證據留在私有紀錄。

<a id="change-office-edge-authority"></a>

#### 更換辦公室測試入口網址

更換現役站台網址時保留已驗證的 VM 世代、主機 TLS Secret 與 Helm values。
以符合新 DNS 的憑證和私有設定依[私有 mTLS 驗證](#k3s-office-mtls-preflight)
驗收 mTLS、HTTPS、搜尋和配額。故障時依[站台回復與交接](#k3s-recovery)復原。

<a id="office-edge-hsts"></a>

#### 憑證續期與 HSTS

確認正式主機名的憑證受瀏覽器信任，且續期與憑證重載已驗證。正式入口預設傳送
一天時限的 HSTS，只涵蓋目前主機名。保留目前設定，使用相同參數重新渲染。
先把輸出寫到世代目錄內的暫存檔，產生成功後再以它替換 `nginx.conf`。
使用部署時相同的 Compose project、環境與設定檔。將 `edge_nginx_config` 設為
VM Compose 的 `edge` 服務命令所使用的容器內 Nginx 設定路徑。SSH 反向轉送部署的下列兩個
Compose 命令也要加上 `-f deploy/edge-tls/vm.ssh-reverse.compose.yaml`。

```sh
docker compose -f deploy/edge-tls/vm.compose.json exec -T edge \
  nginx -t -c "$edge_nginx_config" &&
docker compose -f deploy/edge-tls/vm.compose.json exec -T edge \
  nginx -s reload -c "$edge_nginx_config" &&
python3 - "$public_origin" "$office_ca" <<'PYTHON'
import ssl
import sys
from contextlib import closing
from http.client import HTTPSConnection
from urllib.parse import urlsplit

origin = urlsplit(sys.argv[1])
context = ssl.create_default_context(cafile=sys.argv[2])
with closing(HTTPSConnection(origin.hostname, origin.port, context=context, timeout=10)) as conn:
    conn.request("GET", "/healthz", headers={"Host": origin.netloc})
    with conn.getresponse() as response:
        if response.status != 200:
            raise SystemExit("HTTPS health check failed")
        if response.headers.get_all("Strict-Transport-Security") != ["max-age=86400"]:
            raise SystemExit("HSTS header mismatch")
PYTHON
```

檢查會在外部 HTTPS 回應缺少或重複傳送 `Strict-Transport-Security: max-age=86400` 時失敗。
若配置驗證失敗，恢復原本的設定檔。僅對實驗室測試主機名
使用 `--no-hsts`，重新渲染後驗證、重載並檢查 HTTPS 回應的標頭。曾收到標頭的
瀏覽器會在原期限內繼續要求 HTTPS，因此回退期間也要維持憑證有效。

<a id="office-edge-local-errors"></a>

#### 入口自產錯誤

下表列出各層自行產生的應用層 JSON 錯誤。最外層保留上游回應的狀態碼及 JSON，
並套用本站的標頭政策。TLS 握手失敗及 HTTP 解析階段可能由 Nginx 拒絕連線或回傳
標準協定錯誤。

| 產生層 | HTTP 狀態 | `error.code` | `error` 內其他允許欄位 |
| --- | --- | --- | --- |
| 防爬入口 | 400 | `invalid_request` | 無 |
| 防爬入口 | 403 | `challenge_required` | `verification_path: "/verify"` |
| 防爬入口 | 404 | `not_found` | 無 |
| 防爬入口、origin、VM | 421 | `misdirected_request` | 無 |
| 防爬入口 | 429 | `rate_limited` | `retry_after_seconds: 5`（`/catalog.sqlite.gz` 為 `30`），與 `Retry-After` 相同 |
| 防爬入口 | 503 | `service_unavailable` | 無 |
| 防爬入口維護模式的 API | 503 | `public_entry_maintenance` | 無 |
| origin | 403 | `forbidden` | 無 |
| origin、VM | 502 | `bad_gateway` | 無 |
| origin、VM | 504 | `gateway_timeout` | 無 |
| VM 維護 API | 503 | `public_entry_maintenance` | 無 |

防爬入口將本地的 500、502、503、504 統一回成 503。VM 保留上游 HTTP 狀態碼與本文。
VM 自行產生 502 或 504 時，若請求以 GET 或 HEAD 存取 `/api` 和 `/api/*` 以外的路徑，
且 `Accept` 明確接受 `text/html`，就以原狀態碼回雙語故障頁及 `Retry-After: 60`。
HEAD 只回標頭。API 及其他請求維持表中的 JSON 格式。更新時依
[部署 VM 入口](#deploy-office-edge-vm)重產設定，並使用同一版本的 njs 檔案。
HTTP 速率與 TCP 連線預算在維護回應和防爬驗證前套用。維護模式的網頁回 503 HTML，
同樣套用安全標頭與 `no-store`。上述回應的 JSON 頂層只含
`error`。防爬入口加上 `Content-Type: application/json`、`Cache-Control: no-store`、
`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`，在本地 429
加 `Retry-After`。VM 在維護頁和維護 API 也加 `Retry-After`，計畫停機期間另帶
`X-DepositAR-Maintenance: planned`。origin 與 VM 的 HTTPS 政策統一這些安全與快取標頭，再加上
`Content-Security-Policy`、`Permissions-Policy`，在 VM 啟用 HSTS 時再加
`Strict-Transport-Security`。回應可帶標準 HTTP 傳輸標頭
`Date`、`Server`、`Content-Length` 和 `Connection`。

VM 達到 HTTP 速率上限時直接回 HTTP 429。VM 保留主機回傳的 429 格式與
`Retry-After`。TLS 前的 TCP 上限會拒絕連線。

由協調者在排定的時段於測試入口演練。確認測試 VM 未啟用計畫維護後，暫停測試
origin 或中斷測試連線。以 `Accept: text/html` 請求首頁，核對 502 或 504、
雙語重試提示與 `Retry-After: 60`，並確認本文為 HTML，沒有內部主機名稱、IP 位址
或堆疊追蹤。再以相同標頭請求測試 API，核對同一狀態碼及表中的 JSON 錯誤碼。
恢復測試 origin 或連線後，從測試入口確認 `/healthz` 和搜尋恢復。

<a id="office-edge-connection-budget"></a>

#### 入口連線預算

| 位置 | 預算 | 理由 |
| --- | --- | --- |
| VM TCP 監聽 | 每來源 16 條、全站 4,096 條、待接受佇列 64 | 在 TLS 交握前按 TCP peer 計入訪客連線。 |
| VM HTTP 入口 | 每來源每秒 30 個請求，突發額度 90 個且不排隊；同時處理 16 個 | 瀏覽器用 HTTP/2 連線，一條連線可以同時送出多個請求，所以連線與請求分開計算。 |
| VM 的網頁檔案（`/assets/`） | 每來源每秒 30 個請求，突發額度 200 個，超過 100 個後排隊；同時傳送每來源 128 個、全站 512 個；向主機取檔最多 12 條連線 | 開一頁約需 10 個檔案。額度另計，讓同一地址的十個瀏覽器能同時開啟網站，也不占用搜尋的額度。檔案第一次取得後留在 VM 的快取，只存狀態碼 200 的回應，上限 8 MiB。 |
| 主機 origin TCP 監聽 | 全站 48 條、待接受佇列 64 | origin 在交握前計入總額度。直連時 TCP peer 是主機實際看到的 VM 出站位址，SSH 反向轉送時是主機 loopback 經專用 bridge 的閘道位址。VM 依實際訪客位址執行每來源額度，origin 對轉送連線適用總量與單連線時限。 |
| 防爬 HTTP 入口 | 每來源 12 條、全站 16 條 | 讓共用來源的 12 條並行請求可進入既有請求與訪客配額檢查。全站上限為 BFF 32 條併發預算的一半，保留空間給私有流量。共用的 AI 排程仍依各自的准入規則運作。 |
| 防爬 HTTP 入口的網頁檔案 | 每來源每秒 20 個請求，突發額度 120 個；全站每秒 50 個，突發額度 120 個；全站同時 12 個 | 額度與搜尋分開，APISIX 的每來源額度相同。兩類請求合計最多占用 BFF 32 條併發預算中的 28 條。 |
| 防爬 HTTP 入口的整份目錄（`/catalog.sqlite.gz`） | 每來源每分鐘 2 個請求，突發額度 2 個；同時下載每來源 1 個、全站 4 個 | 檔案約 17 MB，額度與搜尋分開。突發額度讓中斷的下載能立刻重來。這個網址在每一層的回應寫入閒置上限都是 60 秒，慢速連線也能下載完。 |
| HTTP 標頭 | 一般緩衝 1 KiB、兩塊各 8 KiB 的大緩衝 | TLS 代理、防爬代理、APISIX 與網站 Nginx 明確使用相同的解析緩衝。每個欄位須放進一塊緩衝，通行證與訪客 cookie 可以同時放進普通的 Cookie 標頭。 |
| TLS 交握與 HTTP 標頭 | VM 第一跳 10 秒、主機 origin 5 秒 | 使用 Nginx 的 HTTP TLS 與讀標頭計時器。 |
| 內容讀寫 | 4 KiB 請求本文。VM 本文讀取閒置 10 秒，origin 本文讀取閒置 5 秒，兩者回應寫入閒置 5 秒 | BFF 另有 JSON 請求本文的 5 秒整體時限。 |
| AI 回應等待 | 站內上游讀取 130 秒、TLS 代理 140 秒、VM 與 origin TCP 閒置 150 秒 | 保留約 130 秒的 AI 請求窗口。HTTP 與 TCP 計時器各多 10 秒吸收內部處理及轉送時間。內部 Unix socket 的連線等待為 1 秒。 |

防爬入口在重建轉送標頭前檢查 64 個原始欄位的上限和重複的單值欄位。
VM 的 HTTP 限流以 RealIP 從私有 Unix socket 上的 PROXY protocol 取回的
TCP peer 位址計數，忽略訪客送來的轉送標頭。共用 NAT 的訪客共用 VM 額度。
兩種辦公室傳輸都套用此上限，Anubis 與 APISIX 仍在主機做細部配額。
HTTPS 停止送出後，外層 TCP 轉送可能仍有資料等待用戶端讀取，這些連線由
150 秒的 TCP 閒置時限回收。
第一跳的來源與全站連線預算與大小上限共同限制一個來源能占用的資源。公開流量
最多使用共用 BFF 准入和普通搜尋各自的未保留容量，API 另保留一個私有排隊位置。
GPU 搜尋依既有單槽設定逐一執行。兩邊都在排隊時，先接手最早排隊的公開搜尋，
再交替服務私有與公開請求，各自依排隊順序執行。測試站驗收需檢查校園與行動網路
共用來源位址的流量是否適合目前的預算。

<a id="office-edge-ssh-reverse"></a>

#### VM 無法直連主機時

使用 `ssh-reverse` 模式時，主機的使用者服務主動連到 VM。它只建立一條 TCP
反向轉送，從 VM 的 loopback `forward_port` 到主機的 loopback `origin_port`。
下方的 `loopback_ipv4` 一律使用 IPv4 loopback 的數字位址。
這條轉送只承載 mTLS 流量。辦公室的 HTTPS 在 VM 終止，VM 以 `origin_dns` 驗證
主機憑證並出示核准的用戶端憑證。主機核對憑證鏈與 leaf 的 SHA-256 指紋後才把請求
和用戶端位址送往入口。能連到任一台機器 loopback 埠的其他本機帳號仍須持有核准的
VM 憑證私鑰才能通過主機驗證。

1. 沿用[網路與憑證準備](#prepare-office-edge-network)中的辦公室 ACL 和憑證設定。
   VM 的 HTTPS 埠和 loopback `forward_port` 分開設定。
2. 依[主機部署](#deploy-office-edge-origin)備妥 k3s origin。
   `k3s_origin_port` 使用核准的主機 loopback listener 埠。核對 origin Pod
   實際收到的來源位址和 mTLS 允許清單，並從主機外驗證兩個 loopback 埠均不可達。

3. 主機與 VM 都使用既有的一般帳號。主機在 `~/.config/depositar-edge-tls/` 準備
   兩把專用金鑰 `transport_id` 和 `id`。VM 在自己的同名目錄建立私有 SSH 主機
   金鑰。兩邊的目錄設為 0700，私鑰和設定設為 0600。使用 `ssh-keygen -t ed25519`
   和 `-f` 指定檔名。透過可信管道交換公鑰並核對指紋。

   在 VM 的 checkout 安裝私有 SSH session 設定。這個 session 沿用外層 SSH
   的標準輸入輸出，因此只需要既有 SSH 埠與 VM 的 Python 3。將 `sshd_bin` 設為
   VM 上 `sshd` 的執行檔路徑。它拒絕 shell、local TCP 和 Unix socket
   轉送，並自行偵測失聯。系統 SSH 仍使用既有設定。

   ```sh
   umask 077
   vm_ssh="$HOME/.config/depositar-edge-tls"
   install -d -m 0700 "$vm_ssh"
   ssh-keygen -t ed25519 -N '' -f "$vm_ssh/host_key"
   install -m 0700 src/depositarai/operations/deployment/edge_tls_ssh_stdio.py "$vm_ssh/sshd-stdio"
   install -m 0600 deploy/edge-tls/ssh-reverse-sshd.conf "$vm_ssh/sshd.conf"
   printf 'HostKey "%s"\nAllowUsers %s\n' "$vm_ssh/host_key" "$(id -un)" \
     >> "$vm_ssh/sshd.conf"
   "$sshd_bin" -t -f "$vm_ssh/sshd.conf"
   ```

   將主機 `transport_id.pub` 以這一行的格式附加到 VM 的 `~/.ssh/authorized_keys`。
   保留其他金鑰，並確認專用金鑰只出現一次且帶有下列限制。

   ```text
   restrict,command=".config/depositar-edge-tls/sshd-stdio" ssh-ed25519 <transport_public_key>
   ```

   在 VM 的 `$vm_ssh/tunnel_authorized_keys`（0600）用下列格式放入主機
   `id.pub`。將 `<forward_port>` 換成選定的十進位埠。逐鍵的 `permitlisten`
   限制 VM 的監聽位置。主機服務則從現役 origin 封存取得目的埠。

   ```text
   restrict,port-forwarding,permitlisten="<loopback IPv4>:<forward_port>" ssh-ed25519 <forward_public_key>
   ```

   在主機的 `known_hosts` 為外層 VM 與內層 `depositar-edge-tls-inner` 各放一筆
   已核對的主機公鑰。外層 SSH 若用非預設埠，名稱使用 `[主機名稱]:埠`。
   內層用 VM 新建的 `host_key.pub`。在同一主機目錄以 0600 儲存 `reverse.json`，
   將範例值換成實際設定。三個埠都必須是 1–65535 的 JSON 十進位整數。

   ```json
   {
     "ssh_target": "<專用 SSH 使用者與 VM 目的地>",
     "ssh_port": 22,
     "forward_port": 18443,
     "k3s_origin_port": 29443
   }
   ```

   啟用前在 VM 執行 `"$sshd_bin" -T -f "$vm_ssh/sshd.conf"` 並核對
   `allowtcpforwarding remote`、`allowstreamlocalforwarding no`、
   `gatewayports no`、`maxsessions 0`、`clientaliveinterval 5` 和
   `clientalivecountmax 3`。下列主機測試使用同樣的公鑰和主機金鑰檔。
   將範例帳號、主機、埠換成你的值，並將 `unused_port` 設成 VM 上另一個空閒埠。
   每條探測都應立即失敗。內層應回報 session 或 forwarding 被拒絕。
   若只看到公鑰認證或主機金鑰失敗，先修正金鑰安裝並重試。

   ```sh
   cd "$HOME/.config/depositar-edge-tls"
   vm_user=edge-operator
   : "${vm_target:?請設定專用 SSH 使用者與 VM 目的地}"
   ssh_port=22
   unused_port=18444
   outer_ssh() {
     timeout 10s ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes \
       -o IdentityAgent=none -o StrictHostKeyChecking=yes \
       -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null \
       -i transport_id -p "$ssh_port" -- "$vm_target" "$@"
   }
   proxy="ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes"
   proxy="$proxy -o IdentityAgent=none -o StrictHostKeyChecking=yes"
   proxy="$proxy -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null"
   proxy="$proxy -i transport_id -p $ssh_port -- $vm_target edge-tls-transport"
   inner_ssh() {
     timeout 10s ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes \
       -o IdentityAgent=none -o StrictHostKeyChecking=yes \
       -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null \
       -o ExitOnForwardFailure=yes -o "ProxyCommand=$proxy" -i id "$@"
   }
   outer_ssh true
   inner_ssh -- "$vm_user@depositar-edge-tls-inner" true
   inner_ssh -W "$loopback_ipv4:22" -- "$vm_user@depositar-edge-tls-inner"
   inner_ssh -N -R "$loopback_ipv4:$unused_port:$loopback_ipv4:22" \
     -- "$vm_user@depositar-edge-tls-inner"
   inner_ssh -N -R ".config/depositar-edge-tls/denied.sock:$loopback_ipv4:22" \
     -- "$vm_user@depositar-edge-tls-inner"
   ```

   若 VM 管理者另外提供專用系統帳號，可在系統 SSH 設定加上 `Match User`。
   使用 `AllowTcpForwarding remote`、`AllowStreamLocalForwarding no`、
   `GatewayPorts no`、`MaxSessions 0`、相同的 `PermitListen`，以及
   `ClientAliveInterval 5`、`ClientAliveCountMax 3`。管理者可用
   `sshd -T -C user=<user>,host=<host>,addr=<client_ip>` 核對生效設定。
   這是另行核准的帳號層配置。上面的私有 SSH session 適用於預設的共用 VM。

4. 在 VM 準備新世代目錄與憑證，沿用[VM 部署](#deploy-office-edge-vm)的環境變數。
   以 `reverse_vm_dir` 記下該目錄。反向模式需要支援 `!reset` 的 Docker Compose。
   VM 使用 v5.6.0，隔離 CI 使用 v5.5.0。停止舊入口前，先產生設定並唯讀檢查
   合併結果。若檢查失敗，保持既有入口運行。VM 的 Nginx 透過 host network 存取
   VM loopback，HTTPS 只聽 `EDGE_TLS_VM_BIND` 和 `public_origin` 指定的埠。
   先依 [VM 部署](#deploy-office-edge-vm)讀取允許清單並建立 `office_allow` 陣列，
   並在同一個 Bash 工作階段定義[啟動函式](#office-vm-start-gate)。

   ```bash
   umask 077
   export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
   export EDGE_TLS_VM_DIR="$reverse_vm_dir" EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
   python3 scripts/depositarai.py edge-tls render-vm --transport ssh-reverse \
     --public-origin "$public_origin" --vm-bind-address "$EDGE_TLS_VM_BIND" \
     --origin-name "$origin_dns" --origin-address "$loopback_ipv4" \
     --origin-port "$forward_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
   docker compose version --short &&
   office_vm_compose config --format json | python3 -c '
   import json, sys
   edge = json.load(sys.stdin)["services"]["edge"]
   if edge.get("network_mode") != "host" or edge.get("ports"):
       sys.exit("expected host network and no published ports")
   ' &&
   office_vm_compose pull
   ```

5. 在主機的反向模式 checkout 安裝服務，先核對使用者 systemd 的 `PATH` 能找到
   支援此 checkout 的 Python，並確認操作帳號已啟用 linger。保留這個 checkout
   供服務使用，即使 release 操作改用舊 checkout。

   ```sh
   service_dir="$HOME/.local/share/depositar-edge-tls"
   install -d -m 0700 "$service_dir"
   ln -sfn "$(pwd -P)" "$service_dir/operator"
   install -D -m 0644 deploy/edge-tls/ssh-reverse.service \
     "$HOME/.config/systemd/user/depositar-edge-tls-reverse.service"
   systemctl --user daemon-reload
   ```

   Always change the link and the unit together: the unit runs a command that
   an older checkout may not have.

   進入維護窗口後，先確認現役代理[回應維護頁](#office-vm-start-gate)，再於 VM 用原本的 Compose 檔與原世代停止它。若原本是
   直連，執行 `EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_direct_compose stop edge`。
   若是原先手動轉送的入口，沿用其部署時的停止命令並保留設定。核對 k3s loopback listener 後，在主機啟動反向轉送服務。

   ```sh
   systemctl --user enable --now depositar-edge-tls-reverse.service
   ```

   用 `systemctl --user status depositar-edge-tls-reverse.service` 和
   `journalctl --user -u depositar-edge-tls-reverse.service` 查啟動結果。在 VM 用
   `ss -ltn` 核對轉送埠只聽 IPv4 loopback。若監聽在其他位址，立即停用服務並
   檢查 SSH 政策。核對通過後，沿用 [VM 部署](#deploy-office-edge-vm)的保存期限
   檢查腳本和維護標記，在 VM 執行：

   ```bash
   EDGE_TLS_VM_DIR="$reverse_vm_dir" office_vm_start_with_retention office_vm_compose
   ```

6. 依 [VM 驗收](#deploy-office-edge-vm)確認 HTTPS、Secure cookie、搜尋與來源配額。
   在測試入口的排定時段停用並重啟 SSH 轉送，依
   [入口自產錯誤規則](#office-edge-local-errors)驗證轉送中斷或上游逾時的回應。
   TLS 握手後的讀取上限沿用正常長請求的 140 秒。
   VM 端的私有 SSH session 在 keepalive 連續無回應後關閉舊監聽。若 VM 持續收到
   本機探測，獨立的 30 秒用戶端輸入期限仍會回收失聯 session，即使外層系統 SSH
   連線仍存活。若埠暫時被佔用，SSH 會退出，systemd 五秒後重試。
   SSH 恢復後，用同一網址驗證 `/healthz`。驗收完成後，由維護者停用原先在 tmux
   中手動啟動的通道。

<a id="rollback-office-edge-transport"></a>

#### 切換或回退辦公室入口的傳輸模式

保留直連與反向模式的 VM 世代目錄。切換前依 [k3s office mTLS 驗證](#k3s-office-mtls-preflight)
核對目的 listener、來源及憑證。確認現役代理[回應維護頁](#office-vm-start-gate)後停止它，再使用目標世代與對應的 Compose 設定，
沿用 [VM 啟動及保存期限檢查](#office-vm-start-gate)。反向模式先核對 VM loopback
轉送。切換或回退後依[辦公室入口驗收](#office-entry-smoke)驗證 HTTPS、搜尋與配額。

<a id="rotate-office-edge-tls"></a>
<a id="rollback-office-edge-tls"></a>

#### 憑證輪替與故障回復

將新憑證放在新目錄並保留原世代與 CA 信任，避免更新正在掛載的檔案。VM
伺服器憑證可單獨重建 VM 代理。更換 VM 用戶端憑證時，先在 k3s origin
部署同時接受新舊指紋的設定。若更換用戶端 CA，同時保留新舊 CA 公憑證。
重建 VM 代理載入新材料，通過 mTLS 驗證後移除舊指紋與 CA。輪替 origin
伺服器 CA 時，先在 VM 信任新舊 CA，再更新 k3s origin，驗證後移除舊 CA。

每次換主機或 VM 代理，從停止舊代理起計時，最多用 60 秒讓同一 HTTPS origin 的
`/healthz` 恢復 200。啟停命令失敗、TLS 驗證失敗或 60 秒到期仍未恢復時，立即回退。
另外預留 60 秒恢復原世代並確認健康。超過復原時間時，停用站台轉送並依故障處理接手。
輪替前先準備好新舊兩邊的完整設定、映像與憑證，並確認回退時舊憑證仍在有效期內。

若需回退，依 [k3s release 回退](#k3s-release-rollback)復原主機來源，
在 VM 使用上一個相容的世代目錄，並重新驗證 TLS、搜尋和來源配額。
與換證無關的現役 release 或辦公室流量故障，依[站台回復與交接](#k3s-recovery)
和 [release 回退](#k3s-release-rollback)復原。

<a id="external-heartbeat"></a>

## External monitoring

Two checks on Healthchecks.io watch the site from outside the cluster:

| Check | Runs on | What it reports |
| --- | --- | --- |
| `depositar-office-vm` | Office VM | Whether the website works through the [office HTTPS entry](#office-edge-tls): `/healthz`, the home page, and the scripts and styles on it. |
| `depositar-k3s-refresh` | Site host | Whether the [nightly catalog refresh](#refresh-alert) did its job. |

To know if the website is up, look at `depositar-office-vm`. The host doesn't
check the website.

Both machines run the same script, `scripts/operations/heartbeat.py`, from a
systemd user timer every five minutes. A failed check is sent to the `/fail`
address of its Ping URL. Healthchecks sends a notification when a check fails,
when it hears nothing for too long, and when the check works again.

<a id="heartbeat-verify"></a>

### Read both checks

Use this after a release, a rollback or a restart. Run it on both machines, as
the account that owns the timer. On the VM, set `check` to `website`:

```sh
check=refresh
systemctl --user start "depositarai-heartbeat@$check.service"
journalctl --user -u "depositarai-heartbeat@$check.service" -n 5 -o cat
```

A good run prints this line, and `systemctl` exits with 0:

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

Read `code` first. `delivered` only means that the report arrived, and a report
of a failure arrives too. `systemctl` exits with an error if the check failed or
if the report didn't arrive.

| Result | What to do |
| --- | --- |
| `code` starts with `refresh_` | Follow [Nightly refresh alert](#refresh-alert). |
| `health_failed`, `homepage_failed` or `asset_failed` | The website answered, but not with a working page. Follow [站台回復與交接](#k3s-recovery). |
| `code` is `StalledError` | The check took longer than a minute. Look for a slow name lookup, network or website. |
| `code` is `IncompleteRead` | A page was cut off, or it was larger than 4 MiB. |
| `code` is `KeyError` or `AttributeError` | In the settings file, `HEARTBEAT_SITE` is missing or doesn't start with `https://`. |
| `code` is another error name, such as `SSLCertVerificationError` | The VM couldn't read the website. Check the name lookup, the certificate, `HEARTBEAT_CA` and the VM's network. |
| `delivery` is `rejected` | Healthchecks didn't accept the report. Check that the Ping URL still exists and that the check isn't over its rate limit. |
| `delivery` is `FileNotFoundError`, `PermissionError` or `ValueError` | The file with the Ping URL is missing, other accounts can read it, or it holds something other than one Ping URL. |
| `delivery` is another error name | The machine couldn't reach Healthchecks. Check its outgoing network. |
| Healthchecks reports no signal | Check that the timer is on and that the machine is up. If both checks are silent, check the network too. |

### Set it up

1. In Healthchecks, create the checks `depositar-office-vm` and
   `depositar-k3s-refresh`. Set the period to **5 minutes** and the grace time to
   **10 minutes**, and check who gets the notifications.
2. On both machines, log in as the account that will own the timer. Name the
   check, create the folders, and let the timer run while nobody is logged in.
   On the VM, set `check` to `website`:

   ```sh
   check=refresh
   umask 077
   mkdir -p ~/.config/depositarai ~/.config/systemd/user
   loginctl enable-linger
   ```

3. In the same shell, write the Ping URL to its own file. Type the command, paste
   the URL, press Enter and then Ctrl+D. The URL is a secret, because anyone who
   has it can send false reports. Keep it out of the settings file, which systemd
   can copy into its log.

   ```sh
   cat > ~/.config/depositarai/heartbeat-$check.url
   ```

   Both forms of Ping URL work: `https://hc-ping.com/<uuid>` and
   `https://hc-ping.com/<ping-key>/<name>`.
4. Write the settings file. On the host, `heartbeat-refresh.env` in the same
   folder needs one line:

   ```sh
   HEARTBEAT_SCRIPT=/absolute/path/to/checkout/scripts/operations/heartbeat.py
   ```

   On the VM, copy `scripts/operations/heartbeat.py` from the same source version
   to a private folder. The website check needs no other file from the checkout.
   Then write `heartbeat-website.env`. Leave out `HEARTBEAT_CA` if the system
   already trusts the website's certificate.

   ```sh
   HEARTBEAT_SCRIPT=/absolute/path/to/heartbeat.py
   HEARTBEAT_SITE=<public_origin of the site, starting with https://>
   HEARTBEAT_CA=/absolute/path/to/office-ca.crt
   ```

5. Copy `depositarai-heartbeat@.service` and `depositarai-heartbeat@.timer` from
   `deploy/systemd` to `~/.config/systemd/user/`. Then turn on the timer:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now "depositarai-heartbeat@$check.timer"
   ```

6. [Read both checks](#heartbeat-verify), and confirm in Healthchecks that both
   signals arrived.

To use another Ping URL, write the file again. The next run uses it. To update
the script on the VM, copy the new file over the old one.

To stop a check on purpose, pause it in Healthchecks first, then run
`systemctl --user disable --now "depositarai-heartbeat@$check.timer"`.

### Upgrade from the `heartbeat` command

Older versions installed the timers with `depositarai.py heartbeat`. That command
is gone. The old timer on the host works only as long as its old checkout stays
as it is, so keep that checkout until step 4.

1. Do steps 2 to 4 of the setup on both machines. Use the same Ping URLs, which
   are in the old `heartbeat-urls` file.
2. Stop the old timers first. They use the same Ping URLs, so a signal from an old
   timer would hide a problem with the new one. On the host:

   ```sh
   systemctl --user disable --now depositarai-heartbeat-host.timer
   ```

   On the VM:

   ```sh
   systemctl --user disable --now depositarai-heartbeat-office-vm.timer
   ```

3. Do steps 5 and 6 of the setup. If a new timer doesn't work and you can't fix
   it at once, turn it off and turn the old one on again with `enable --now`.
4. When both checks work, remove the old files. On the host:

   ```sh
   systemctl --user stop depositarai-heartbeat-host.service
   rm -r ~/.config/systemd/user/depositarai-heartbeat-host.*
   systemctl --user daemon-reload
   ```

   On the VM:

   ```sh
   systemctl --user stop depositarai-heartbeat-office-vm.service
   rm -r ~/.config/systemd/user/depositarai-heartbeat-office-vm.* \
     ~/.config/depositarai-heartbeat-office
   systemctl --user daemon-reload
   ```

5. Delete the old `heartbeat-urls` file and the copy of the product settings that
   was made for the heartbeat. In Healthchecks, delete `depositar-host` if it
   still exists.

<a id="refresh-alert"></a>

### Nightly refresh alert

The `depositar-k3s-refresh` check in Healthchecks fails when the nightly
catalog refresh has not done its job. The site is probably still up and serving
the previous catalog. `depositar-office-vm` checks the website itself.

Each scheduled refresh writes its result to
`/var/lib/depositarai-refresh-status/last-run.json`. The host heartbeat reads
that file on every run and reports to the refresh check.

**Find the cause.** [Run the refresh check](#heartbeat-verify) on the host.
`code` in its output is one of these:

| Code | What it means | What to do |
| --- | --- | --- |
| `refresh_failed` | The last scheduled run failed, was paused for review, started outside 19:30–19:32 UTC, or found the refresh lock in use. | Read `reason` and `stage` in the log. If the timer fired at the wrong time, reinstall it. |
| `refresh_overdue` | No scheduled run has finished in the last 26 hours. The timer is off or on the wrong schedule, or the run was killed. | Check the timer first, then look for a timeout in the log. |
| `refresh_stale` | No refresh has succeeded in the last 50 hours. One deferred or skipped night is normal and stays quiet. This code means two in a row, or a status file with no recorded success. | Read `reason` and `stage` in the log for each night. `prepare_deadline` means the preparation ran out of time, `promotion_window_missed` means it was ready too late to switch, and `scheduler_capacity` means the node had no room for the new copy. |
| `refresh_unavailable` | The status file is missing, unreadable or damaged. | Look for `k3s_refresh_status_write_failed` in the log. Check that the directory exists and belongs to the refresh account. |

Check the file, the timer and the log as the refresh account:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
systemctl --user list-timers --all depositarai-k3s-refresh.timer
journalctl --user -u depositarai-k3s-refresh.service --since "3 days ago"
```

In the file, `last_success_at` is the end of the last run that worked.

**Fix it.**

1. If the timer is not listed, or its next run is not 19:30 UTC, reinstall it
   with the [release finishing command](#k3s-release-transaction). That command
   also checks the next run time.
2. If a run left a `pending` slot, follow
   [catalog promotion recovery](#k3s-catalog-recovery).
3. Otherwise fix the cause shown in the log and wait for the next night. A
   manual run does not clear the alert. It clears after the next good scheduled
   run.

Pause the check in Healthchecks before you keep the timer off overnight on
purpose.

**Set it up once.**

1. An administrator creates the status directory with root access before the
   release. `refresh_user` is the refresh account. The file holds no private
   data, so other accounts may read it.

   ```sh
   install -d -m 0755 -o "$refresh_user" /var/lib/depositarai-refresh-status
   ```

2. The release operator deploys a release that writes the status file.
3. The maintainer sets up the `refresh` timer, as described under
   [external monitoring](#external-heartbeat).
4. The check fails with `refresh_unavailable` until the first scheduled run
   finishes. Use this to confirm that the alert reaches you, and that the
   recovery message follows after that run.

<a id="diagnose-operation-failure"></a>

## 失敗時先看什麼

1. Stop making changes. Keep the error output, the Git revision and the
   `--state-root` folder.
2. Check that the site itself is fine:

   ```sh
   cat /var/lib/depositarai-refresh-status/last-run.json
   kubectl --namespace "$SITE_NAMESPACE" get pods
   ```

   The first command shows how the last nightly refresh ended. If it failed,
   go to [Nightly refresh alert](#refresh-alert). In the second list, every pod
   should be `Running` and ready, except those of finished Jobs. If one isn't,
   go to [站台回復與交接](#k3s-recovery).
3. Look up the `error_code` from the error output in the
   [exit codes](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#退出碼與故障處理).

If `sync` stops with `product_operation_recovery_required`, an earlier `sync`
was interrupted. Its receipt is an `op-*.json` file in the `--state-root` folder
with the status `started`. Don't edit or delete the receipt. Keep the folder, and
run `sync` again with a new `--state-root`. The live site doesn't use this
folder.

容器或主機重新啟動後，依[站台回復與交接](#k3s-recovery)操作。從核准的
kubeconfig 確認節點 Ready，核對工作負載就緒、Redis 與索引 claims 仍綁定原卷。
依[現役身分](#k3s-serving-identity)讀回 Service selector、catalog 和具認證的
readiness，確認辦公室搜尋正常、[兩條心跳](#heartbeat-verify)的 `code` 都是 `ok` 後才恢復排程。若有 pending，依
[catalog promotion 復原](#k3s-catalog-recovery)處理。

查詢參數時使用 `python3 scripts/depositarai.py --help` 或子命令的 `--help`。
使用搜尋介面請看[搜尋使用說明](using-search.md)；調整程式與文件請看[開發與文件](development.md)。
