# 部署與維護

私有測試站使用本機 k3s 與 Helm。部署前先核對現役版本、catalog 和辦公室入口。
從操作帳號的核可 kubeconfig 選取站台，將 `SITE_NAMESPACE` 與 `HELM_RELEASE`
設為交接紀錄中的 namespace 和 release。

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
核對 HTTPS 和搜尋，並確認[兩條外部心跳](#external-heartbeat)。
從交接記錄的 Git revision 在 repository 根目錄執行後續指令。

依 [Helm 與儲存前置條件](#k3s-offline-prep)準備映像、模型與站台私有輸入。
服務中斷時依[站台回復](#k3s-recovery)判斷要回退 Helm、處理 catalog
promotion 或重建卷。既有 Compose 切換演練見
[原回退程序](#k3s-product-cutover)，其中保留原來的
[版本切換](#release-upgrade-and-rollback)與[停機更新](#release-downtime-upgrade)程序。

<a id="source-data-expiry"></a>

## Source and app-side data expiry

The inventory describes idle behavior before these controls. The central
collection policy is 180 days for IP-bearing access and abuse events, 365
days for raw Q&A, and 395 days for aggregate metrics. Confirm the effective
central settings separately before enabling collection.

| Copy | Previous idle lifetime | Retention after activation |
| --- | --- | --- |
| API stdout | Docker and CRI rotated by size. No age limit. | Docker uses its per-container local driver with 10 MB and three files. k3s CRI rotates at 10 MiB and keeps three files per container. |
| BFF stdout, including masked analysis events | Same as API stdout. | Same as API stdout. |
| Ingress stdout, including office VM, TLS frontends, public edge, APISIX and web gateway | Size-only rotation. | Same as API stdout on both hosts. |
| Raw question field when enabled | Same source logfile as the turn event. No separate expiry. | Source log rotation applies. Collection still uses the separate Q&A policy. |
| Session Redis AOF and RDB-format AOF bases | Session keys normally expire after 30 minutes, snapshots after 10 minutes, and trace allowances after 24 hours. Expired values can stay in the files indefinitely. | Hourly rewrite while healthy. Retire stopped stores with their data. |
| Quota Redis AOF and RDB-format AOF bases | Counter TTLs expire logically. Old payloads and keys have no on-disk age limit. | Same rewrite and retirement rules as session Redis. |
| Consented trace files | Default 7-day expiry. A living writer prunes on its own. A stopped writer leaves existing files indefinitely. | Independent hourly sweep based on each session's recorded expiry. |
| Anubis challenge database | Logical ticket expiry. The bbolt file and its freed pages can survive restarts indefinitely. | In-memory TTLs. A restart clears outstanding challenge state and may require a new challenge. |
| Grafana local observations | Alert annotations, optional dashboard snapshots and query history can persist on the claim. | Seven-day annotation policy and five-day notification log. Disable new query history and snapshots and delete prior rows at cutover. |
| Loki claims after removal | Retained. Compaction stops and the files can remain indefinitely. | Delete at workload retirement. |
| Prometheus claims after removal | Retained. TSDB expiry stops and the files can remain indefinitely. | Delete at workload retirement. |

Catalog inputs, model caches, static assets, deployment settings and
source-bound receipts are operational material. The product does not write
search history into these locations. The read-only app container roots
leave request scratch data in memory-backed mounts. APISIX sends request
audit output to stdout. Keep query slow logs and request audit indexing
disabled in OpenSearch. Docker catalog and model process stdout follows
the same container rotation policy. The optional k3s trace volume is dedicated to consented records. Alloy batches
in memory and does not configure a disk WAL.
Session and trace payloads are the interactive files under
the private deploy roots. Operator exports, crash dumps and backups must
follow the original record's expiry and are not part of the managed
collection pipeline. Use the [trace export expiry procedure](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md#trace-export-expiry) for raw and quality exports.

### Activate and verify retention

<a id="compose-retention-gate"></a>

For Compose, complete the Docker and Redis checks, and the trace check
if capture is configured. Verify the user trace timer before starting
trace writers. Stage recreated containers behind closed ingress, use only
synthetic checks, and verify the logging driver and Redis readiness
before allowing requests, enabling capture, or attaching a collector.
Keep collection closed if any check fails.

- **Docker.** Check the rendered service configuration before starting
  replacements on either host. Each managed container must use
  `logging.driver: local` with `max-size: "10m"` and `max-file: "3"`.
  Recreate the managed containers, including shared services, in the
  downtime window. Set `container_ids` to the exact serving container IDs
  for the host, including shared services and both office TLS containers.
  Verify their effective settings before reopening ingress. Short-lived
  helpers use `none` and keep no logs. A retained rollback-only catalog slot
  uses its original checkout and sealed policy until retirement.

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
  retain the earlier checkout and verify the exact sealed Compose policy.
- **k3s archives.** On participating nodes, install and enable
  `depositarai-k3s-expiry.timer` with its matching service to remove aged
  kubelet archives in the listed namespaces. Leave
  `sourceLogExpiryReady=false` and raw questions off
  until the [k3s cutover retention checks](#k3s-refresh-retention) pass.
- **Redis.** Re-render and recreate both stores with their revised
  startup assets. Keep the existing AOF data only through the approved
  [offline migration](#session-redis-logging-migration), with one writer
  per role. The public quota Redis follows the stopped-state copy in
  [public-entry resealing](#rerender-native-public-entry).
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

1. Record the exact release, container IDs and storage objects privately.
   Stop the retired writers and confirm that no active deployment mounts
   their data. Remove the retired Docker containers and confirm their
   Docker log files are gone. Keep the k3s archive timer enabled until its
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
   Delete retired Compose request-data volumes by their recorded names
   with `docker volume rm "$volume"` during the same maintenance window,
   after verifying each is detached. Verify the volume and backing data
   are gone before closing teardown.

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
heartbeat 在 chart 之外，由各自的管理者維護。依[正式 catalog 程序](#k3s-catalog-staging)在切流前完成
catalog staging 與 vector build。定時 refresh 的切換另行驗收。

使用以下程序準備私人輸入：

- 以獨立的本機 PVC 提供 model cache（`api`、`embedding`、`reranker` 三個
  子目錄）、catalog bundle 及 OpenSearch 字典。以單一封存記錄對應目前的
  catalog bundle、manifest、embedding digest、唯讀查詢 binding 與映像
  digest。用 chart 與 release 收據核對所有映像 digest，在部署前匯入核可映像。
  所有 Pod 只使用本機映像。資料與 GPU 的節點 label
  指向同一個具有 model cache PVC 的節點。第一次啟動前，依 StatefulSet
  名稱與 claim template 名稱預備並還原各資料 claim，確認 PV 可保留。
- 以 ConfigMap 提供 OpenSearch 設定、唯讀 query binding、eligibility 與
  站台公告。以個別的 Secret 提供查詢憑證、TLS、session 和入口憑證。
  選定同一個執行 UID 與 GID，確認備妥的狀態與快取可由該身分存取。
  用 `deploy/k3s/chart/workloads.yaml` 核對檔名、物件種類與唯讀掛載。
- 以 `search.operations.deployment.k3s_assets.render` 讀取驗證過的獨立 native
  entry profile。`public_origin` 使用 `https://depositarai.test`，CPU 演練使用
  `https://depositarai.test:30443`。須啟用 Anubis 並設定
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
  --kube-version 1.36.0 --values tests/unit/deployment/k3s/values.yaml \
  --set route.enabled=false
```

由核可的建置器使用同一來源版本建置下列 Linux amd64 映像。匯入目標節點後，
以完整 digest 填入 `images`，並核對渲染結果與 CRI 的映像身分。

| `images` 欄位 | Dockerfile | Build target |
| --- | --- | --- |
| `scope-model`（scope 與 answer） | `deploy/docker/ollama/Dockerfile` | `scope-model` |
| `filtered-embedding`（查詢與 catalog writer） | `deploy/docker/ollama/Dockerfile` | `filtered-embedding` |
| `reranker` | `deploy/docker/reranker/Dockerfile` | 最終 stage |
| `session-redis`（session 與 quota） | `deploy/docker/redis/Dockerfile` | `session-redis` |
| `public-edge`（含 office origin） | `deploy/docker/web-nginx/Dockerfile` | `runtime-base` |
| `web-nginx` | `deploy/docker/web-nginx/Dockerfile` | 最終 stage |

建置前可依映像名稱查詢核可的 Dockerfile、context、target 與平台：

```sh
python3 -B -m search.operations.image_recipes scope-model
```

更換 embedding 映像前比對查詢向量與檢索排序。Catalog refresh 會核對現役
Pod 與 staging receipt 的完整映像身分。按新 digest 重新驗收 staging 與
vector reuse，再切換 refresh 設定。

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
containerd image-store directory. Define this function from the approved
checkout root in the Bash shell that will run the rollout. Call it before
each image import or pull and before each Helm install or upgrade that
deploys workloads or enables routing. Private release helpers can use the
same entry point.

```bash
guard_image_space() {
  python3 -I -B deploy/charts/observability/files/image-filesystem.py \
    guard "${K3S_IMAGE_STORE:?select the active image store}" "$@"
}
```

Pass each reviewed command to the guard as a Bash array.

```bash
guard_image_space "${image_import_command[@]}" || exit 1
guard_image_space "${helm_command[@]}" || exit 1
```

Each call measures and prints current usage. The guard blocks the command
at 80% or higher and on measurement failure. Use `check` to measure usage
alone. Apply the same guard when preparing new API images and deploying them
for catalog refresh. The daily catalog refresh reuses existing images and routes.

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

<a id="k3s-cpu-shadow-storage"></a>

### CPU 影子環境的儲存與映像

`deploy/k3s/values-shadow-cpu.yaml` 的三個資料目錄均為
UID 1000、GID 1000、0700。用 `deploy/k3s/shadow-volume.yaml.in` 為每個 claim
產生一對 PV/PVC。將下表的 claim 和容量填入 `SHADOW_CLAIM`、`SHADOW_CAPACITY`，
並填入本次專用的 `SHADOW_PV`、既有的本機 `SHADOW_PATH` 及節點
`SHADOW_NODE_HOSTNAME`。每對都使用空白 storage class、`Retain`、本機節點
affinity 與雙向預綁。以 `findmnt`、`df`、`df -i` 及實際配額確認容量，
並排除與現役掛載相交的路徑（#479）。

| Claim | 容量 | 目錄 |
| --- | --- | --- |
| `data-index-opensearch-search-0` | 2Gi | `index` |
| `data-sessions-session-redis-0` | 512Mi | `sessions` |
| `data-quota-quota-redis-0` | 512Mi | `quota` |

協調者核對本次專用路徑的核可父目錄及 containerd 目錄，確認兩處各有
至少 20 GiB 可用空間，通過[映像檔案系統預檢](#k3s-image-filesystem)，
再執行審查過的私有 `root-shadow.sh`。腳本建立
新的專用根目錄，先建立目錄與映像兩份清單，再逐一建立、記錄並設定資料
目錄的擁有者。每次傳輸前重測兩處的 20 GiB 保留空間。依現役收據的
完整 `repository@sha256:…` refs 準備映像，使用 CPU 30–31、nice 19、
idle I/O 與 timeout。

Verify that the private helper runs each import and pull command through
`guard_image_space`.

- 五個本機建置映像（含 Redis 與 public edge nginx）由 `docker save` 串流到
  `k3s ctr -n k8s.io images import --local --base-name <repository> --digests -`。
- APISIX 和 Anubis 使用
  `k3s ctr -n k8s.io images pull <repository>@<index-digest>`。
  Docker 的快取可能只有本機平台的內容，直接匯出多平台 index 會缺少 blobs，
  而用 `docker save --platform` 匯出的 manifest digest 會不同。以 index digest
  直接拉到 k3s 可保留現役 ref，之後 Pod 只使用已備妥的本機映像。

操作前記錄本次新增的 refs。交給操作者前，在 k3s 的 `k8s.io` namespace
逐一核對七個完整 refs 及其 target digest。將這些 refs 填入 CPU 演練的
`images`，並在兩份渲染輸出比對。Redis 同一 ref 填入 `session-redis`，
同時供 quota 使用。nginx、APISIX、Anubis 分別填入 `public-edge`、
`public-entry`、`antibot`。中斷後先確認傳輸與影子 Pod 已停止、掛載與
CRI 使用者已退場，再由協調者執行私有 `root-shadow-rollback.sh`。缺少清單的
空根目錄可復原。尚未記錄的資料目錄只有在 root 擁有且為空時才可用
`rmdir` 移除。清理記錄過的映像後，每次遞迴刪除前重新核對掛載與目錄識別。


<a id="k3s-catalog-staging"></a>

### 切換前在 k3s 建立正式 catalog

這一步在隔離的 OpenSearch 建立正式索引。Job 呼叫產品的
`stage-catalog --existing-service`，載入現役封存 bundle，沿用 Compose 的
catalog writer、vector donor 驗證與 Ollama CPU embedding。每份文件只要有一個
chunk 需要重算，就計為一份 miss。先驗證所有候選 donor，再計算比率。miss
超過文件數的 5% 時，Job 在連線至 OpenSearch 或 embedding 服務前結束。
正式索引供後續切換程序驗證與綁定，此步不啟動網站或切換路由。

1. **固定同一代現役資料。** 由協調者核可現役 release 與 catalog 作為
   staging 來源。在核可窗口確認現役健康及 writer 閒置，從現役驗證紀錄取得
   bundle ID、manifest、embedding manifest、文件數、向量 chunk 數及現役已命中的一個
   dataset ID。核對 active slot 及其已發布的 `vector-cache/manifest.json`，
   取該檔的 SHA-256。開始前及驗收時比對現役 release/catalog 身分。
   使用同一代的唯讀憑據或既有驗證證據進行比對。現役身分改變、缺少
   已驗證的快取或無法確認基準時，停止並重取證據。安排在每日 refresh
   窗口之外，全程維持現役索引與 Docker 的既有寫入權責。
2. **準備隔離輸入。** 使用 [預綁 Retain PV 流程](#k3s-cpu-shadow-storage)。
   非特權資料目錄由操作人員準備。核對每個實體來源與預綁 PVC，確認工作卷
   及 OpenSearch data 有足夠的 bytes、inode 與有效配額。若 fixture 的
   data claim 容量不足，先完成受審查的 shadow 儲存擴充或替換；保留備份
   與回復用的 fixture PV。

   | 欄位 | PVC 或 Secret 內容 |
   | --- | --- |
   | `inputs.catalogBundle` | 同一代已封存的 bundle 目錄本身，保留擁有者和封存模式。 |
   | `inputs.catalogDictionary` | 產品配方使用的 OpenSearch 字典目錄。 |
   | `inputs.modelCache` | 在 `embedding` 子目錄提供相同 manifest 的 Ollama 模型，唯讀。 |
   | `catalogStaging.sourceClaim` | 已驗證 commit 的完整原始碼及同一份 `.source.tar`。 |
   | `catalogStaging.evidenceClaim` | 以 donor slot 名作子目錄，只放 `plan.json`、`compose.json`、`catalog-build.json`、`query-operations/identity.json`，及 export manifest 指定那一次 run 的 `started.json`、`complete.json`。 |
   | `catalogStaging.vectorCacheClaim` | 由協調者依私人 host checklist，把現役 slot 的 `vector-cache` 唯讀 bind 到專用 PV backing 目錄。 |
   | `catalogStaging.workClaim` | 新建的 0700 目錄，保存 writer intents，失敗或重跑時保留。 |
   | `catalogStaging.credentials` | 只有 shadow OpenSearch 的 `opensearch_admin_password`，採產品的 64 字元小寫十六進位格式。 |

   在核可的原始碼 checkout 將同一個 `sourceRevision` 封存到空的
   `STAGING_SOURCE_DIR`。將當場取得的封存 SHA-256 記入私人 values 的
   `catalogStaging.sourceArchiveSHA256`，將目錄對應到 `sourceClaim`。

   ~~~bash
   (
     set -euo pipefail
     git archive --output="$STAGING_SOURCE_DIR/.source.tar" "$STAGING_SOURCE_REVISION"
     sha256sum "$STAGING_SOURCE_DIR/.source.tar"
     tar -xf "$STAGING_SOURCE_DIR/.source.tar" -C "$STAGING_SOURCE_DIR"
   )
   ~~~

   來源與證據 PVC 唯讀。Job 核對封存 SHA-256 及 Git 記錄的 commit，再
   比對掛載檔案的清單與內容。
   保留證據原有的 0700 / 0600 模式，只複製表內
   檔案。用 `catalogStaging.uid` 和 `catalogStaging.gid` 對應 donor
   擁有者，確認封存 bundle、證據與工作目錄由同一 UID 持有。確認模型可讀，
   唯讀 bind 及 PV 不會因通用的 owner 調整而改變現役快取。
   用 shadow CA 簽發涵蓋 Service 名 `opensearch-search` 的 TLS 憑證。
   Shadow 的 `admin` 只使用這次獨立的憑證，用於建索引、寫入、讀回及
   設定 write block。使用既有、按 digest 匯入的 API 及 CPU embedding
   映像，核對與 donor 相符的 embedding 映像及環境。
3. **渲染並安裝暫停的 Job。** 在 CPU shadow values 後加私人 staging
   values，設定 `cpuOnly`、`indexOnly` 及 `catalogStaging.enabled` 為
   true，`route.enabled` 為 false。填妥 `identity.bundle`、
   `identity.manifest`、`identity.embeddingManifest` 及
   `catalogStaging` 的 source commit、donor slot、manifest SHA-256、
   兩個基準數值、known ID 和 PVC/Secret 名稱。
   保持 `catalogStaging.suspend=true`。使用核可的作業時間設定
   `wallSeconds`，並預留 Pod 啟動、驗收及撤回時間。

   ~~~sh
   stage_chart() {
     helm "$@" deploy/k3s/chart --namespace depositarai-shadow \
       --kube-version 1.36.0 -f "$SHADOW_VALUES" \
       -f deploy/k3s/values-shadow-cpu.yaml -f "$STAGING_VALUES"
   }
   stage_chart template shadow > "$PRIVATE_STAGING_RENDER"
   stage_chart upgrade shadow
   kubectl -n depositarai-shadow rollout status statefulset/opensearch-search \
       --timeout="$SHADOW_READY_TIMEOUT"
   ~~~

   Job 保持暫停。先以同一個 staging Secret 經 shadow Service 驗證 TLS、
   `admin` 與 `all_access` 角色。下方 `STAGING_SECRET` 使用私人 values 的
   `catalogStaging.credentials`。保留 fixture PV 時，已初始化的 security
   index 仍使用其中的密碼及角色設定。驗證失敗就維持暫停，先由協調者校正
   shadow security index 或換用以該憑證初始化的隔離 PV，再重跑驗證。

   在獨立終端把 shadow Service 暫時轉送到本機。CA 檔使用
   `SHADOW_CA_FILE`，與 Job 的 `root-ca.pem` 相同。

   ~~~sh
   kubectl -n depositarai-shadow port-forward --address 127.0.0.1 service/opensearch-search 19200:9200
   ~~~

   ~~~bash
   (
     set +x
     set -euo pipefail
     password=$(kubectl -n depositarai-shadow get secret "$STAGING_SECRET" \
       -o go-template='{{index .data "opensearch_admin_password"}}' | base64 --decode)
     [[ "$password" =~ ^[a-f0-9]{64}$ ]]
     printf 'user = "admin:%s"\n' "$password" \
       | curl --disable --config - --fail --silent --show-error --max-time 10 --noproxy '*' \
         --cacert "$SHADOW_CA_FILE" --connect-to opensearch-search:9200:127.0.0.1:19200 \
         https://opensearch-search:9200/_plugins/_security/authinfo \
       | jq -e '.user_name == "admin" and (.roles | index("all_access") != null)'
   )
   ~~~

   只在驗證成功後結束 port-forward 並繼續啟動 gate。

   核對 Job 沒有 Pod，StatefulSet 無 fixture writer，Service 沒有外部路由，
   Job egress 只有 DNS 與同 namespace 的 OpenSearch。依
   [CPU 與窗口 gate](#k3s-phase-2) 檢查預算、前後現役探測與 Pod CPU
   preflight。Job 加 Ollama 合計 1.5 CPU，node 放置使用既有資料節點標籤，
   CPU manager 將所有 Pod threads 限制於 16–31。完成 gate 才啟動：

   ~~~sh
   stage_chart upgrade shadow --set catalogStaging.suspend=false
   kubectl -n depositarai-shadow get job/catalog-staging
   kubectl -n depositarai-shadow logs job/catalog-staging -c catalog-staging
   ~~~

4. **驗收與收尾。** 保存 Job 的私有 JSON 結果與來源、現役基準和 Job
   身分。Job 必須為 Complete，結果為 `vectors-complete`。確認
   `document_count` 和 `vector_chunk_count` 分別等於同一個現役索引的數值，
   `known_id_hit` 為 true，且 `write_block` 為 true。CLI 逐頁讀回全部
   文件及 chunks、以 IDs search 驗證指定 ID，並讀回 OpenSearch 的
   `index.blocks.write=true`。確認現役探測正常。保留 shadow data 與
   字典 PVC 供後續流程使用，並維持 route 關閉。

   Job 失敗或超時時停止切換，保留 Job logs、work PVC 與 shadow data。
   重新核對相同來源、donor、基準和配額。若要繼續，刪除本次失敗的 Job，
   等 Pod 終止後，以相同的私有 values 重建暫停的 Job，再通過啟動 gate。
   CLI 會讀回同一份 intents，已封鎖的索引只做讀取驗證。需要更換資料代
   或配方時，先保留舊卷並用新的隔離工作卷與 shadow index data claim。
   要恢復 fixture rehearsal 時，用保留的 fixture 資料卷與原先 values。
   協調者確認 staging Pod、PVC 及 PV 均已脫離 donor backing 目錄後，才
   撤除唯讀 bind。

<a id="k3s-recovery"></a>

### 站台回復與交接

交接記錄保存核可的 Git revision、Helm revision 和私有 values、映像與模型
digest、Service selector、catalog 與查詢 binding、Redis 與 PV/PVC 身分、
站台 lease 和 refresh 設定。部署前和每次回復後用
[現役身分](#k3s-serving-identity)與實際路由核對。從
[原始碼交接](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SOURCE_PACKAGE.md#在本機打包與還原)
可還原指定 Git checkout。模型來源、資料重建與保存範圍見
[模型與復原](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md)。

回復期間由辦公室入口管理者在[現役 VM 世代](#office-vm-start-gate)設定
維護標記，經 HTTPS 確認回應後排空請求。停用 refresh timer，確認 service
與 staging Job 已結束，再取得站台 lease 和同一 refresh root 的 writer 鎖。
避開 refresh 窗口，完成驗證後才解除維護並恢復排程。

<a id="k3s-release-rollback"></a>

#### 回退相容的 Helm 版本

從已驗證的交接紀錄選出 `GOOD_REVISION`。比對該 revision 的 values、映像、
模型和 catalog 身分、API selector，以及 Redis 與索引 claim。保留現役及
相容的前一代索引與資料卷。若 Helm revision 中的 Service selector 會指到
錯誤的 catalog slot，先按下節復原相符的 catalog binding。

在已核准的 namespace，以操作帳號執行
`helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" --wait --timeout 10m`。
等待工作負載就緒，核對 Service selector 與 EndpointSlices，只接受預期的 API
release、catalog manifest 與具認證的 readiness。確認辦公室 HTTPS、mTLS、
瀏覽器搜尋及兩條心跳；通過後恢復入口並啟用單一 k3s refresh 排程。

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
   index 與 work 卷，以[下節的來源與 bundle 指令](#k3s-bootstrap-rehearsal)
   填入 digest、文件數、chunk 數及 known ID。依 [staging 輸入](#k3s-catalog-staging)
   準備 source、bundle、字典、OpenSearch 設定與 Secret，另掛唯讀 model cache。
   OpenSearch 用 Git 內的 `deploy/config/opensearch` 設定範本，以新 CA
   簽發 `opensearch-search` 節點憑證（含同名 DNS SAN、`127.0.0.1` IP
   SAN 和設定中的 node DN）。用新產生的 64 位十六進位 admin 密碼及
   BCrypt cost 12 hash 填入 `internal_users.yml.in`，依 chart 的檔名
   以新 ConfigMap 和 Secrets 提供。
   在新的 `depositarai-shadow` release 設定
   `cpuOnly=true`、`indexOnly=true`、`catalogStaging.enabled=true`、
   `catalogStaging.bootstrap=true`、`route.enabled=false`、`storage.index=32Gi`。
   保持 `allowRoutedBootstrap` 和 `useLiveEmbedding` 為 false。原 staging Job
   以自己的 Ollama sidecar 使用 pinned embedding model 計算每個 chunk，
   不需 donor 或 vector-cache 卷。以 Helm 安裝暫停的 Job，OpenSearch Ready、
   目標 PVC 及 admin 憑證驗證後才解除暫停。接受 `vectors-complete`、正確的
   文件數與 chunk 數、全數 computed、known-ID hit 和已讀回的 write block。
   失敗或 checkpoint 時保留 work 和 index，按原 staging 重跑程序復原。
3. 使用[查詢權限程序](#k3s-query-binding)從同一收據發行 seed 的唯讀 binding
   與 query credentials。保留 seed 的 index PVC 及已封存 bundle。用同一
   Helm release 停用 staging 與 index-only，啟用正式 serving values，
   設 `cutover.refreshSlot=seed`。驗證私有 API 版本、catalog manifest、
   readiness、查詢及入口健康後，再由協調者恢復辦公室入口。依 #31 的
   無備份決議，session、額度及挑戰狀態都從空卷開始，訪客需重新取得挑戰
   通行與 session。
4. 用這次收據填寫[初始 refresh 設定](#k3s-refresh-retention)並使用新的
   refresh root。設定的 `bundle_path` 給操作帳號讀取，seed PVC 提供 API
   唯讀查詢。同一 Git revision 的 operator 先核對已路由 seed，再啟用
   `systemctl --user enable --now depositarai-k3s-refresh.timer`。以排程結果、
   authenticated readiness 及目前路由核對首次 refresh。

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

~~~bash
set +x
set -euo pipefail
umask 077
rev=$(git rev-parse HEAD)
test -z "$(git status --porcelain)"
git archive --output="$STAGING_SOURCE_DIR/.source.tar" "$rev"
tar -xf "$STAGING_SOURCE_DIR/.source.tar" -C "$STAGING_SOURCE_DIR"
archive=$(sha256sum "$STAGING_SOURCE_DIR/.source.tar" | cut -d' ' -f1)
python3.13 -B - "$BOOTSTRAP_CACHE" "$rev" "$archive" \
  > "$BOOTSTRAP_RECORD/source.json" <<'PY'
import json
from pathlib import Path
import sys

from search.catalog.bundle import CatalogBundle
from search.operations.catalog.chunks import split
from search.operations.metadata.sync import sync

cache, revision, archive = sys.argv[1:]
report = sync(Path(cache), force=True, retry_source=True)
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
`REHEARSAL_INPUTS` manifest，依[預綁 Retain PV 流程](#k3s-cpu-shadow-storage)
使用該 namespace、唯一 PV 名稱及互不重疊的實體路徑。預綁
`data-index-opensearch-search-0`、source、bundle、dictionary 和 work PVC，
以及本次 OpenSearch 的設定、TLS 與 admin Secret。bundle PVC 的根目錄為
`source.json` 所列的 `bundle_path`。`REHEARSAL_VALUES` 填入這些
references、節點標籤、同版映像 digest 及 `identity.embeddingManifest`。
核對新卷空間、inode、配額、UID/GID、現役健康與 CPU 預算。全程監看
[現役探測與停止條件](#k3s-phase-2)，若延遲、錯誤率、磁碟或 CPU 越線，
中斷以下命令並確認 Job 已停止及站台探測恢復。

`SITE_LEASE` 指向協調者既有的排他站台 lease，
`LIVE_REFRESH_ROOT` 指向現役 refresh JSON 的 `root`。以同一 Bash
執行下段。它使用 live embedding 的短期 ingress 規則，保持現役 Service、
GPU、部署和排程原位。第一次執行先停在已安裝的 suspended Job，
查閱 `render.yaml` 並以演練的 namespace 和憑證完成
[TLS 與 admin 驗證](#k3s-catalog-staging)後才啟動。實際 Job 運行需要完整窗口。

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
      --set indexOnly=true,route.enabled=false,storage.index=32Gi \
      --set catalogStaging.enabled=true,catalogStaging.bootstrap=true \
      --set catalogStaging.allowRoutedBootstrap=true,catalogStaging.useLiveEmbedding=true \
      --set catalogStaging.embeddingCPU=2,catalogStaging.wallSeconds=36000 "$@"
  }
  chart template > "$BOOTSTRAP_RECORD/render.yaml"
  python3 -B -m search.operations.deployment.k3s_preflight \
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

<a id="k3s-preflight"></a>

### 在複製或停機前執行預檢

在本機儲存節點，以受限目錄保存兩分鐘內的容量、配額與資源清單。每次資料
複製、GPU 交接、停機或路由變更前，於相同的維運鎖與資源保留條件下重新
盤點並執行。非零退出即中止該次操作，維持目前的路由與服務。

```sh
python3 -B -m search.operations.deployment.k3s_preflight \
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

#### Release 交易與 refresh 憑證預檢

1. 已啟用 refresh 的站台須避開每日 19:25–20:48 UTC 排除時段。停用 timer，
   確認 refresh service 已結束，再持有站台 lease 與同一 refresh root 的
   目錄鎖直到升級驗證完成。以持有 refresh root 的操作帳號執行，將現役
   refresh 設定的 `root` 傳給下列函式。
2. Release 的 `cutover.refreshSlot` 須與 refresh 紀錄的 `.active.slot` 及
   現役 `conversation-api` Service 的 `depositarai-catalog-slot` selector
   一致。函式從紀錄取值，使用同一組 Helm 選項渲染及升級。紀錄缺失、
   含 `pending`、selector 無法讀取或 slot 不一致時，預檢回傳
   `k3s_release_refresh_slot_mismatch`。停止升級並核對紀錄與路由；
   有 `pending` 時先依 [refresh 復原流程](#k3s-refresh-retention) 處理。
3. 依序渲染 chart、檢查憑證與現役 Service selector，再檢查映像儲存空間。
   排程容量預檢列出單節點 allocatable 扣除所有 namespace 已排程 Pod 的
   requests 後的餘量，分別列出 CPU 和記憶體 request 最大的 Deployment
   （含改映像的現役 slot）。每個計畫中的 Pod 須容納其 CPU request 再加
   100 mCPU，以及完整的記憶體 request。站台 namespace 有 Pending Pod、
   既有 GPU Deployment 需要 surge，或擴展 GPU Deployment 所需的 GPU
   超過餘量時，拒絕發行。其他 namespace 的 Pending Pod 依已排程的
   requests 計入餘量。這些預檢的拒絕會保留現有 Helm revision、Deployment
   與 Service selector。
4. 預檢通過後，比對 Helm dry run 與已檢查的 manifest。若現役 Helm revision
   記錄的 slot 與 refresh journal 不同，先用 `K3S_INCUMBENT_CHART` 指定發行包
   保留的現役 chart，搭配現役 values 建立 slot-sync revision。只修改
   `cutover.refreshSlot`，渲染結果只允許改動 API Service 的 slot selector
   和 seed replicas。#1093 AC-3 的容量預算按渲染結果計算。Helm 選擇
   refresh slot 時，seed API 為零副本，釋出 2,000 mCPU 與 2 GiB 的
   requests。若須復原至 seed，先啟動並驗證，再切回路由。
   讀回新的 `deployed` revision，確認現役 Service selector 維持原值，
   再以此 revision 作為回滾目標。缺少現役 chart 時
   會拒絕 slot-sync。輸出 `release_slot_sync=ok|resumed|failed`。失敗或
   中斷時不要執行 `helm rollback <現役 revision>`，那會把 Service 改回舊
   slot。保持 lease 並重新執行本函式：最新 revision 為 `failed` 或
   `pending-upgrade`、前一個 `deployed` 是現役，且 values 與渲染結果等於
   slot-sync 目標時，先 rollback 到該 slot-sync revision 繼續前進；其他
   失敗狀態一律拒絕。
5. 執行正式 Helm 升級並等待 ready，同一次 patch 更新現役 slot Deployment
   的 API 映像、preStop 和 termination grace。Helm 和 API 可以用任一
   順序完成。成功時讀回預期的 Helm revision、`deployed` 狀態與映像 values，
   並確認現役路由與 API 映像。以 Deployment 目前 ReplicaSet 的
   `pod-template-hash` 找出新 Pod，略過 `Failed` 或 `Succeeded` Pod，等到它
   Ready 且是 Service 唯一的 ready endpoint，等候預算為現役 Deployment 的
   termination grace 加 30 秒。
   接著由操作節點透過 Service ClusterIP 呼叫 `/v1/version`，使用獨立的
   30 秒預算。只重試 connection refused、reset、timeout，以及帶有升級前
   現役 revision 的 200 回應（`routed_version_stale_answers`）。任何非 200
   回應、其他不符或格式錯誤立即失敗。核對映像 revision、現役目錄 manifest
   與 conversation contract，並記錄 `routed_version_attempts` 和
   `routed_version_first_error`。Helm 升級與 rollback 固定
   `--history-max 10`，並忽略 `HELM_MAX_HISTORY`。整個指令限時 35 分鐘：
   開始時輸出 `release_worst_case_seconds`，每次 slot-sync 或升級前確認
   剩餘時間仍容納後續步驟與 rollback，否則拒絕。
6. 既有 release 升級失敗時，先核對 Helm revision 與歷史、現役路由、
   Deployment 身分和映像，再準備全部還原操作。任一核對失敗即回報原因，
   rollback 不變更任何資源。先還原現役 API 映像、preStop 和 grace，再執行
   `helm rollback --wait`。之後補回 Helm-managed Deployment 的 Pod template
   annotations（包括 `restartedAt`）並讀回確認，也要等待現役 API rollout，
   讀回映像、preStop、grace 和 ready replicas。各步驟的錯誤會在完成其餘步驟後回報。
   初次安裝由 Helm 的 atomic install 復原。

傳入 release 名稱、namespace、refresh root 和部署所需的 values 或
`--set` 選項。尚未啟用 refresh 的初次安裝或隔離演練，第三個參數傳入
空字串。有現役 slot 的 release 須在可直連 ClusterIP 的操作節點執行，
並匯出核可映像的完整來源 SHA（`K3S_RELEASE_REVISION`）和既有 API key 檔案
路徑（`API_KEY_FILE`）。操作環境須備妥 `KUBECONFIG`、PyYAML 與 jq，並具備讀取節點及列出
所有 namespace Pods 的權限。憑證預檢依同一 chart
render 讀取有掛載憑證 key 的 Secret，以及未指定 `items` 的整卷 Secret。
辨識副檔名 `.pem`、
`.crt`、`.cer`，略過私鑰檔與其他 credential keys，並檢查每個憑證 bundle。
剩餘 14 天（含）或更短時拒絕，30 天（含）以內預警。只回報 Secret 名稱、
key、憑證序號位置與到期時間。

```bash
k3s_release() (
  set -euo pipefail
  umask 077
  local release=$1 namespace=$2 refresh_root=$3 render slot=''
  local -a slot_check=()
  shift 3 || exit 1
  if [[ -n $refresh_root ]]; then
    slot=$(python3 -B -m search.operations.deployment.k3s_preflight \
      --active-refresh-slot "$refresh_root") || { printf '%s\n' "$slot" >&2; exit 1; }
    slot=$(jq -er '.slot' <<<"$slot") || exit 1
    set -- "$@" --set-string "cutover.refreshSlot=$slot"
    slot_check=(--refresh-root "$refresh_root")
  fi
  render=$(mktemp) || exit 1
  trap 'rm -f -- "$render"' EXIT
  helm template "$release" deploy/k3s/chart --namespace "$namespace" "$@" >"$render" || exit 1
  python3 -B -m search.operations.deployment.k3s_preflight --release-tls "$render" \
    --kubeconfig "$KUBECONFIG" --namespace "$namespace" "${slot_check[@]}" || exit 1
  guard_image_space python3 -B -m search.operations.deployment.k3s_release \
    "$release" "$namespace" "$refresh_root" "$render" "$@"
)
```

Refresh 預檢檢查設定中 `ca` 檔的每張憑證，沿用 refresh 的索引連線驗證
索引主機名與 CA 信任，再檢查索引送出的葉憑證與其餘 chain。使用相同的
14 天拒絕與 30 天預警門檻，只回報來源（`ca` 或 `index`）、憑證序號位置與到期時間。
唯讀預檢另外列出產品 Pods 核對現役 API 路由，並以既有認證讀取索引 mapping。
它與排程共用 refresh root 鎖，可在排程窗口之外執行。保留 refresh 帳號的
Pod 列舉權限，Secret 讀取權限由管理者保管。將 `REFRESH_PYTHON` 設為
refresh service 使用的 CPython 3.13 執行檔路徑。

```sh
PATH=/usr/local/bin:/usr/bin:/bin \
  "$REFRESH_PYTHON" -I -B scripts/k3s_refresh.py "$REFRESH_CONFIG" --preflight
```

<a id="k3s-helm-restart"></a>

#### Restart a Helm-managed Deployment

Follow the release maintenance window, timer pause, site lease and refresh root
lock above. Confirm the installed release is `deployed` and use its exact chart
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

### 需要管理者的步驟

1. 主機管理者安裝單節點 k3s `v1.36.7+k3s1`，第一階段的 k3s 設定須含
   `disable: [servicelb, local-storage]`。既有叢集若仍有 local-path provisioner，
   先盤點全部 PV／PVC 並確認沒有依賴，再於核准窗口停用。第二階段只用預綁
   的 `Retain` PV，禁止動態佈建。進入第二階段前，確認 provisioner、其
   ClusterRole 和預設的 local-path StorageClass 都已移除。
2. 主機與叢集管理者配置 NVIDIA runtime、RuntimeClass 和 device plugin。
   保留候選使用的整張 GPU，驗證實際分配和 Docker 共存的硬體隔離。
3. 儲存管理者配置本地磁碟、配額、節點 affinity 與 PV 保留策略。為模型、
   現役與待命 catalog、Redis、挑戰資料、收據和瀏覽器暫存保留空間。
   在隔離磁碟或 claims 演練備份還原，核對 catalog、模型 digest、Redis AOF
   與挑戰狀態，並保留私人驗收紀錄。
4. 網路、PKI 與叢集管理者配置防火牆與專用監聽埠、Traefik、來源驗證及
   憑證。驗證測試入口與 office upstream 獨立，限制 Anubis 原始日誌存取，
   並確認私有與辦公室 heartbeat 的設定與驗收權責。
5. 叢集管理者建立專用 namespace、Pod 安全限制、命名空間 RBAC、叢集
   inventory 的唯讀權限和本機映像來源。核對網路政策會生效，並維護私有
   的元件來源及 digest 清單。
6. 協調者批准實機並行、writer 與 GPU 交接、測試與回復時段。
   辦公室入口管理者執行後續核准的正向及反向切換；Docker 退役由維護者另行核准。

The `kube-system` namespace is an accepted egress exception for bundled k3s
components, including CoreDNS upstream forwarding. Product and observability
workloads have default-deny egress and may query only cluster CoreDNS for DNS.
CoreDNS performs upstream resolution on their behalf. The policies still block
direct connections from those workloads to the resolved external addresses.

<a id="k3s-phase-2"></a>

### k3s 第二階段並行驗收

維護窗口自 **2026-12-15 04:30 UTC** 開始，由協調者確認可執行。每日
**19:25–20:48 UTC** 為現役 refresh 排除時段。Docker 在演練期間服務辦公室入口並獨占
GPU 和 catalog writer。使用已審查的來源，將 inventory、憑證和結果留在私人紀錄。

在 Bash 操作 shell 定義以下函式。每一項正向變更及 server dry-run 前，依序傳入
操作、驗證及回復的秒數，再執行 `mutate`。手動操作前用相同三項預算執行
`phase2_window`。預算涵蓋該次變更後的全部檢查和回復命令。範例的秒數是預留值，
依封存大小、節點及探測速度增加預算。無法估計上限時延後。三項合計必須嚴格早於
下一次 19:25 UTC，自 19:25 起至 20:48 前暫停正向變更。
操作或驗證用完各自預算、失敗或中斷時，停止後續步驟，確認當前狀態後立即直接執行
該步回復命令。回復在任何時刻皆可執行。

Load `guard_image_space` from the [image filesystem preflight](#k3s-image-filesystem)
in the same shell before running the deployment steps.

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

#### 各步驟的資源與停止條件

步驟 1 前記錄現役的固定基線。每一步開始前、操作中和結束後，比對兩個
現役健康探測、release/catalog/GPU 身分及相同現役 embedding 探測的
最近五分鐘 p95 和失敗率。

從現役部署收據釘選已審查的乾淨 checkout（`LIVE_STATUS_SOURCE`）與完整
commit SHA（`LIVE_STATUS_SHA`）。該版本的 `status` 必須走
`_inventory_report` → `lifecycle.status`，僅讀取本地收據與 TLS 清單。
先核對來源再執行探測，要求 `runtime_verified=false` 且本地身分符合現役收據。

```bash
test "$(git -C "$LIVE_STATUS_SOURCE" rev-parse HEAD)" = "$LIVE_STATUS_SHA"
test -z "$(git -C "$LIVE_STATUS_SOURCE" status --porcelain --untracked-files=all)"
taskset -c 30-31 nice -n 19 ionice -c3 timeout --signal=KILL "${LIVE_STATUS_SECONDS}s" \
  "$LIVE_STATUS_PYTHON" -I -B "$LIVE_STATUS_SOURCE/scripts/depositarai.py" \
  --config "$LIVE_CONFIG" status
```

用部署收據允許的唯讀探測獨立核對實際 release、catalog 與 GPU ownership。
Docker 觀測允許 `ps`、`logs`、`inspect --type image|volume|container`、
`stats --no-stream`、`version` 和 `info`。映像準備另允許
`docker save "$DOCKER_REPOSITORY@$DIGEST"` 串流到 k3s，限現役收據釘選、
已存在於本機的單一 digest。以 CPU 30–31、nice 19、idle I/O 與 timeout 執行。
整個階段要求零 Docker 狀態變更，包含 `status` 探測。
[協調者的操作授權](https://github.com/ThreeMonth03/depositarAI/issues/710#issuecomment-7725235759) ·
[Docker allowlist 補充](https://github.com/ThreeMonth03/depositarAI/issues/710#issuecomment-7729025667)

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

影子 requests/limits 各 1.95 核，metrics 穩態 requests 0.20 核、limits
2 核（每 Pod init 與應用取較大值）。合計新增 2.15 核 requests、3.95 核
limits，GPU 外掛保持零 Pod。**現有 k3s 服務、影子及 metrics 合計最多 3
核 requests，步驟 3 起只使用 CPU 16–31，實際用量停止線為 6 核。**
逐步加總所有非終止 Pod requests（含 init、overhead）。從 k3s service 與
Pod 根 cgroup 各讀取 `cpu.stat` 的 `usage_usec`，間隔約 60 秒以兩邊
的增量總和除以實際經過的微秒數，得到平均使用核數。每棵子樹只計一次。
用量達 6 核、requests 超出預算或有未確認的 CPU 遮罩時停止。
使用 `cgroup.procs` 盤點 k3s service 子樹內的 k3s、containerd 與 shim，
逐一用 `taskset -apc "$PID"` 核對所有 threads 都在 16–31。
第 1、2 步只在不新增 Pod、且由協調者核准並記錄所有既有系統 Pod 的
遮罩時，才允許這些既有 Pod 使用 0–15。步驟 3 起包含 pause 的完整
Pod CPU 預檢必須通過。

#### GPU 外掛權限預檢

步驟 1 前先盤點授權，再於步驟 2 建立 namespace 後、套用資源前重做。
檢查外掛 namespace 內的 Pod、workload、ConfigMap 和 ServiceAccount
寫入（含子資源）、Pod binding、已註冊節點的 `nodes`／`nodes/status`
patch 和 update（含適用的萬用字元），以及 RuntimeClass 寫入。用 ClusterRoleBinding 與 RoleBinding 查出所有相關 subject，完整
回報每個未信任的身分與無法解析的 binding，再決定是否停止。

- 明確信任 `system:masters` Group，以及 `system:admin`、
  `system:k3s-supervisor`、`system:kube-controller-manager`、
  `system:kube-scheduler`、`k3s-cloud-controller-manager` User。
- `kube-system` 的 controller ServiceAccount 只可由同名
  `system:controller:<name>` ClusterRoleBinding 授權。binding 必須
  指向同名 ClusterRole 且有 `kubernetes.io/bootstrapping=rbac-defaults`
  label。任何 namespace 的額外 binding 或任何 Pod 使用該帳號都停止。
- `kube-system` 的 `helm-*` ServiceAccount 要以 HelmChart 的名稱與 UID
  核對同一 chart 擁有該帳號及使用它的安裝 Job。信任須同時符合三項條件：
  沒有 Running 或 Pending Pod 使用、沒有對應的 legacy token Secret、
  沒有殘留的已完成 Pod（Succeeded 或 Failed）。狀態不明也停止。
  安裝 Job 再次執行時，等它完成後由管理者移除其 Pod，再重新查核。

以管理者核准的唯讀 inventory 權限收集資料。`ACCESS_ROOT` 指向 mode 0700
的私人目錄。定義以下 Bash 函式，每次執行都在新目錄留存原始盤點和完整
報告。Secret 查詢只保留 token 的 type 與帳號 annotation。

```sh
phase2_access() (
  set -euo pipefail
  umask 077
  audit_dir=$(mktemp -d "$ACCESS_ROOT/audit.XXXXXXXX")
  audit_get() { kubectl --request-timeout=15s get "$@" -o json; }
  for kind in nodes clusterroles clusterrolebindings; do
    audit_get "$kind" > "$audit_dir/$kind.json"
  done
  for kind in pods roles rolebindings serviceaccounts; do
    audit_get "$kind" -A > "$audit_dir/$kind.json"
  done
  audit_get helmcharts.helm.cattle.io,jobs.batch -n kube-system > "$audit_dir/helm.json"
  audit_get secrets -n kube-system --field-selector=type=kubernetes.io/service-account-token |
    jq -e '{items: [.items[] | {type, metadata: {annotations: {
      "kubernetes.io/service-account.name": .metadata.annotations["kubernetes.io/service-account.name"]
    }}}]}' > "$audit_dir/tokens.json"
  printf 'Private audit: %s\n' "$audit_dir"
  python3 -B -m search.operations.deployment.k3s_access "$audit_dir" > "$audit_dir/report.json"
  test "$(kubectl -n depositarai-gpu-plugin auth can-i create pods \
    --as=system:serviceaccount:kube-system:local-path-provisioner)" = no
)
```

預檢會評估整份 RBAC 清單。確認只有一個註冊節點，盤點期間凍結 RBAC 和
安裝 Job 的變更。拒絕時，將完整清單留在私人紀錄，用 API 的
`kubectl auth can-i` 核對相關身分、資源與動詞。權限來源或盤點不明時停止。

#### 步驟 3 前的 Pod CPU 設定與回復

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
  k3s 正在執行、只有一個 Ready 節點、現役探測通過及第 2 步維持休眠。
  從實效的 k3s service 參數與設定取得 `K3S_CONFIG` 及 CRI Unix endpoint
  `K3S_RUNTIME_ENDPOINT`，用 shim 的 `-namespace` 核對 `K3S_RUNTIME_NAMESPACE`。
  從 kubelet 啟動參數確認實效的 `--root-dir`，將 checkpoint 完整路徑填入
  `CPU_CHECKPOINT`，預設為 `/var/lib/kubelet/cpu_manager_state`。從 cgroup v2
  掛載及現有 Pod 核對原本的 Pod 根，記下其路徑和新 slice 預期的 cgroup
  路徑 `CPU_SLICE_CGROUP`，啟動後與 systemd 的 `ControlGroup` 核對。
  確認新 slice 尚未使用，兩個新增 unit 檔皆不存在，並在 checkpoint 同一
  檔案系統的私人目錄 `CPU_BACKUP` 內建立本次紀錄。先確認 drain 的中斷
  範圍、DaemonSet／static Pod 以及可拋棄的 `emptyDir`。
- *`套用。`` 預先將版本庫中的 `phase2.yaml` 合併到暫存檔 `PHASE2_CONFIG*，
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
  確認系統 Pods 恢復、外掛仍為零，再執行 CPU 預檢。把新 Pod 根填入
  `K3S_POD_CGROUP`。舊 Pod 根仍存在時，追加
  `--pod-cgroup` 傳入舊根。預檢走訪指定 Pod 子樹及符合 endpoint／namespace
  的 containerd shim 後代，再用 CRI 的 sandbox 和 workload 清單核對 live
  PID。行程樹與 cgroup 掃描找到的每個 PID 都會檢查，且 CRI 列出的每個執行中物件
  都必須對應到可解析的存活 PID。
  每個 thread 的遮罩須落在 16–31，所有盤點行程都須位於新 Pod 樹，
  缺少 PID、清單空白或前後盤點不一致即停止。若舊 sandbox 仍在原樹，
  由操作者用下面的 CRI 清理方法讓控制器以新 cgroup 重建並重驗。
  無法通過就回復。新增影子 Pod 前須通過預檢，重開機後也重做。

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
python3 -B -m search.operations.deployment.k3s_preflight --pod-affinity \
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
已更新、節點 Ready、現存 Pod 回到原 Pod 樹、外掛仍休眠且現役探測通過後，
才執行下列回復尾段。再核對系統 Pods 和現役探測，暫停步驟 3。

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

#### 並行驗收步驟

1. **先裝叢集 GPU admission gate。** 預檢所有 namespace 的待排程與現存 Pod，
   無 NVIDIA runtime、privileged、宿主裝置或 hostPath Pod 才繼續。確認只有
   一個已註冊且 Ready 的節點，無交接 label，GPU capacity 和 allocatable
   為空或零。政策只審核新的 admission，現存 Pod 必須另行盤點。第一個叢集變更為以下政策及
   binding，並等待政策 status 回報無 CEL type-check warnings。server dry-run
   要確認正常 Pod 可通過，且三個探測均被此政策拒絕。其他拒絕原因也應停止。

   ```bash
   test "$(kubectl get nodes -o json | jq -er '.items | length')" -eq 1
   phase2_access
   mutate 60 360 300 kubectl apply -f deploy/k3s/gpu/admission.yaml
   kubectl get validatingadmissionpolicy depositarai-gpu-handoff -o yaml
   kubectl get validatingadmissionpolicybinding depositarai-gpu-handoff
   mutate 60 360 300 kubectl -n default run phase2-admission-probe --image=registry.k8s.io/pause:3.10 \
     --restart=Never --dry-run=server -o name
   for spec in \
     '{"runtimeClassName":"nvidia"}' \
     '{"containers":[{"name":"probe","image":"registry.k8s.io/pause:3.10","securityContext":{"privileged":true}}]}' \
     '{"volumes":[{"name":"devices","hostPath":{"path":"/dev"}}]}'
   do
     if refusal=$(mutate 60 360 300 kubectl -n default run phase2-admission-probe \
       --image=registry.k8s.io/pause:3.10 --restart=Never --dry-run=server \
       --overrides="{\"spec\":$spec}" 2>&1)
     then
       exit 1
     fi
     printf '%s\n' "$refusal" | grep -F 'ValidatingAdmissionPolicy' |
       grep -F 'depositarai-gpu-handoff' |
       grep -Fq 'GPU or host access requires an approved namespace and handoff node.'
   done
   ```

   若此步無法驗證，停止。這是 Docker 獨占 GPU 的防線，後續回復時保留。
   經協調者批准撤回時，先確認第 2 步已撤回，再以 `kubectl delete`
   依序移除本次建立的 binding 與 policy。

2. **安裝休眠 GPU 外掛。** 建立專用 namespace，限制該 namespace 的 Pod、
   workload、ConfigMap 和 ServiceAccount 寫入、Pod binding、節點標記及
   RuntimeClass 權限給權限預檢中的信任身分。核對節點沒有交接 label，
   GPU capacity／allocatable 仍空或零，再裝外掛。
   此窗口不建立交接 ConfigMap，不標記 GPU 節點。DaemonSet 的 desired、
   current、ready 應全為零，Pod 清單應為空。撤回時用 `kubectl delete`
   移除此步的 DaemonSet、RuntimeClass 和空 namespace。

   ```bash
   gated_nodes=$(kubectl get nodes -l depositarai-gpu-handoff -o name)
   test -z "$gated_nodes"
   mutate 60 420 360 kubectl create namespace depositarai-gpu-plugin
   phase2_access
   mutate 60 360 300 kubectl apply -f deploy/k3s/gpu/network.yaml
   mutate 60 360 300 kubectl apply -f deploy/k3s/gpu/runtime-class.yaml -f deploy/k3s/gpu/device-plugin.yaml
   kubectl -n depositarai-gpu-plugin get daemonset,pods
   kubectl get nodes -o 'custom-columns=CAPACITY:.status.capacity.nvidia\.com/gpu,ALLOCATABLE:.status.allocatable.nvidia\.com/gpu'
   ```

3. **先通過 Pod CPU 預檢，再渲染並核對實體儲存。**
   在核准窗口依上節完成 CPU 設定、重啟與驗證。起動影子、metrics 或新增
   其他 Pod 前由協調者執行 `--pod-affinity`，並在每步驗證時檢查新 Pod。
   先以 `realpath` 和 `findmnt -T` 核對新路徑的核可父目錄與 backing
   filesystem，以 `df`、`df -i` 及有效配額核對父目錄和 containerd 的容量。
   用 `phase2_window` 預留完整的準備、實體儲存驗證和回復時間。
   單次準備最多有七次傳輸（每次 240 秒加 5 秒強制停止寬限）和八次
   映像盤點（每次 15 秒加 5 秒），合計 1,875 秒，另計目錄與容量檢查。
   映像回復最多有八次 runtime 命令（每次 30 秒加 5 秒，合計 280 秒），
   另計停止與核對傳輸、確認 Pod／掛載退場、檢查及清理目錄。依現場上限
   增加預算，並保留後續建索引與撤回所需時間。

   ```bash
   phase2_window "$SHADOW_PREP_SECONDS" "$SHADOW_PREP_VERIFY_SECONDS" "$SHADOW_PREP_ROLLBACK_SECONDS"
   ```

   通過後，由協調者依 [儲存與映像流程](#k3s-cpu-shadow-storage) 建立目錄並準備映像。
   以 [Helm 與隔離資源](#k3s-helm-inputs)
   的輸入格式準備只供演練使用的 values、PVC/PV、Secrets 和 ConfigMaps。
   使用 `https://depositarai.test:30443` 的 private native profile 產出
   entry、gateway 和 sessions 設定。從 `private-website` 瀏覽器檢查所用的
   `search/tests/language_fixture.py` 匯出 `language_bundle()` 的八筆原始文件。
   用網站 CI Python 環境執行下列指令並將 ConfigMap 加入私有 manifests。
   OpenSearch 憑證須包含 `127.0.0.1`。在 Security 設定中只對
   `depositar-shadow-fixture` 給 `shadow-seed` `indices_all`，給
   `shadow-query` `indices:data/read/search*`。`shadow-seed` 另需
   `indices:data/write/bulk` 作為 `cluster_permissions`，OpenSearch 的單筆
   寫入也會檢查這個 transport action。將兩組密碼存入
   `shadow-fixture-credentials` Secret 的同名欄位。

   ```bash
   python3 -B -m tests.support.shadow_fixture > "$SHADOW_FIXTURE_JSON"
   kubectl -n depositarai-shadow create configmap shadow-fixture-catalog \
     --from-file=shadow.py=deploy/k3s/shadow.py \
     --from-file=documents.json="$SHADOW_FIXTURE_JSON" --dry-run=client -o yaml
   ```

   渲染兩個階段，確認皆無 Ingress、模型、外網 egress 或 refresh workload。

   ```bash
   shadow() {
     helm "$@" deploy/k3s/chart --namespace depositarai-shadow \
       --kube-version 1.36.0 -f "$SHADOW_VALUES" -f deploy/k3s/values-shadow-cpu.yaml
   }
   shadow template shadow --set indexOnly=true > "$PRIVATE_INDEX_RENDER"
   shadow template shadow > "$PRIVATE_CLIENT_RENDER"
   ```

   依渲染結果列出三個 StatefulSet claims。從待套用的 PVC volumeName、
   PV claimRef、node affinity 和已建立的實際目錄逐一對照。PV 都需預綁到
   同一核可本地節點並使用 `Retain`。對每個目錄用 `stat` 核對 device、inode、
   UID/GID 1000:1000 與 0700，再用 `realpath` 和 `findmnt -T` 核對實際掛載
   與 filesystem root。將 bind mount 或同一底層檔案系統的別名解析為同一
   實體來源，確認無重用、相交、動態 fallback、空間／inode 或有效配額不足。
   確認 k3s 的七個映像 refs 各自有預期的 target digest，並審查私有設定。

   執行 CPU 專用儲存 gate。沿用[預檢的盤點格式](#k3s-preflight)與
   私人輸入檔權限，只提供 `version`、`roots`、`inventory`。roots 包含
   所有上一段確認的隔離實體來源，inventory 涵蓋既有 Kubernetes、Docker 和
   宿主 workload 的所有掛載（含唯讀）。各 workload 的 `gpu_uuids` 可填
   空陣列。沒有 GPU UUID 或 model-cache 欄位的輸入也可執行；拒絕或盤點不全
   時停止。該檢查比較掛載歸屬，PV 容量、配額及節點身分由儲存管理者前置核對。
   估算建索引、驗收與回復各需多少秒，依序填入
   下列三個預算變數。在同一個已啟用 `set -e` 的操作 shell 執行以下檢查。

   ```bash
   python3 -B -m search.operations.deployment.k3s_preflight --cpu-storage \
     "$SHADOW_STORAGE_EVIDENCE" --private-refusal "$SHADOW_STORAGE_REFUSAL"
   phase2_window "$SHADOW_BUILD_SECONDS" "$SHADOW_BUILD_VERIFY_SECONDS" "$SHADOW_BUILD_ROLLBACK_SECONDS"
   ```

   儲存 gate 與窗口檢查通過後，才建立專用 namespace、apply 預綁儲存與
   私有設定，並標記資料節點。
   所有 claims 必須與預先核對的 PV 綁定，其他新增或不明的綁定一律停止。
   CPU fixture 的 session 設定只在全空的資料卷建立初始 AOF。保留卷已有
   資料時應完整保留，缺少 manifest 時維持拒絕啟動。

   ```bash
   mutate 60 480 360 kubectl create namespace depositarai-shadow
   mutate 60 420 360 kubectl -n depositarai-shadow apply -f "$SHADOW_OBJECTS"
   kubectl -n depositarai-shadow get pvc -o wide
   mutate 60 360 300 kubectl label node "$SHADOW_NODE" "depositarai-data=$SHADOW_DATA_LABEL"
   ```

   撤回時還原此步變更前的資料節點 label，移除本次非儲存輸入並保留已核對的
   PVC、PV 與復原證據。

4. **在 index Pod 建索引並驗收 UI。** 以同一 Helm release 先啟動 index-only
   OpenSearch，確認 Pod 的 data volume 仍綁定正確的實體來源。
   同 Pod 的 `fixture-search` 寫入八筆 fixture，設定 write block，再讀回
   原始文件後才 Ready。關閉索引 slow log 與原始 request audit。

   ```bash
   mutate 360 600 660 k3s_release shadow depositarai-shadow "" -f "$SHADOW_VALUES" -f deploy/k3s/values-shadow-cpu.yaml \
     --set indexOnly=true
   kubectl -n depositarai-shadow get pods,pvc,ingress
   kubectl -n depositarai-shadow port-forward --address 127.0.0.1 svc/opensearch-search 29200:9200
   ```

   確認 port-forward 程序仍在執行，且日誌顯示 `Forwarding from 127.0.0.1:29200 -> 9200`。
   在已定義窗口函式的另一個操作 shell 透過該 forward 查詢。使用 `shadow-query` 查詢認證與私有 CA，另以管理者的唯讀設定查詢核對
   write block。核對失敗時停止，不啟動 UI。

   ```bash
   set -euo pipefail
   index=depositar-shadow-fixture
   id=00000000-0000-4000-8000-000000000101
   url="https://127.0.0.1:29200/$index"
   curl --fail --silent --show-error --config "$SHADOW_QUERY_CURL_CONFIG" \
     --header 'Content-Type: application/json' \
     --data "{\"query\":{\"ids\":{\"values\":[\"$id\"]}}}" "$url/_search" |
     jq -e --arg index "$index" --arg id "$id" \
       '.timed_out == false and ._shards.failed == 0 and
        any(.hits.hits[]; ._index == $index and ._id == $id)' >/dev/null
   curl --fail --silent --show-error --config "$SHADOW_ADMIN_CURL_CONFIG" \
     "$url/_settings?flat_settings=true" |
     jq -e --arg index "$index" \
       '.[$index].settings["index.blocks.write"] == "true"' >/dev/null
   mutate 360 600 660 k3s_release shadow depositarai-shadow "" -f "$SHADOW_VALUES" -f deploy/k3s/values-shadow-cpu.yaml
   kubectl -n depositarai-shadow get pods,services,ingress,cronjobs
   kubectl -n depositarai-shadow port-forward --address 127.0.0.1 deploy/web-nginx 28083:8080
   ```

   核對 UI、session 和入口 Pods Ready，OpenSearch 仍為同一索引與 write block，
   協調者核對 Pod CPU placement 為 16–31 且符合預算。模型、外網 egress
   和 Ingress 都不存在。Anubis 使用高於 ERROR 的 slog 門檻，BFF 停用品質
   事件。以合成請求核對 proxy 與 Anubis 日誌僅有安全欄位或沒有請求紀錄，
   並確認 Traefik 未開啟原始 access log。

   確認 UI forward 程序仍在執行，且日誌顯示 `Forwarding from 127.0.0.1:28083 -> 8080`。
   啟動驗收用 HTTP proxy，僅監聽 `127.0.0.1` 的系統分配埠。proxy 僅接受
   目的 origin 為 `http://127.0.0.1:18083` 的請求，拒絕 CONNECT。將路徑、
   query 和 body 送至 `127.0.0.1:28083`，保留 `Host: 127.0.0.1:18083`
   和瀏覽器的 `Origin`，並在上游回應加上 `X-Shadow-Browser-Proxy: ready`。
   用獨立的 Chromium 驗收 session 指定該 proxy，傳入
   `--proxy-bypass-list=<-loopback>` 停用 loopback bypass，並封鎖 service workers。

   從該瀏覽器開啟 `http://127.0.0.1:18083`。先在 Network 面板（或用
   Playwright 檢查導覽回應）確認首頁 HTTP 成功、具有上述 proxy header，
   且 UI forward 記錄本次連線。三項俱全才送出「河川水質監測紀錄」，
   確認 UI 顯示同名結果與 `/dataset/language-101` 連結，再重驗 OpenSearch
   命中與 write block。完成後關閉瀏覽器和 proxy。撤回時停止 port-forward，
   `helm uninstall shadow --namespace depositarai-shadow --wait --timeout 5m`，
   核對 Pod 離開且 claims 仍保留。

5. **雙來源驗證後才掛 NodePort 路由。** 先確認私有 TLS Secret、Traefik 到
   public-edge 的 NetworkPolicy 及第 4 步命中證據。網路管理者在可涵蓋 NodePort
   所有節點位址、介面及 IPv4/IPv6 路徑的既有存取管控處，核對 TCP 30443
   只允許核可來源。如需暫時加規則，先以 `phase2_window` 檢查，預算涵蓋 ACL
   新增、Helm rollout、雙來源和瀏覽器驗證，以及路由和 ACL 回復。記下規則
   ID、規則前狀態、同一管理介面的移除命令和失效時間。只變更 TCP 30443 的
   流量規則。使用既有網路控制，全程不重新載入 firewalld。

   Ingress 尚未佈署時，從核可端對 30443 執行
   `nc -z -w 3 "$SHADOW_NODE_ADDRESS" 30443`，預期 TCP 連線成功；
   從未核可網路對相同可達的位址與埠執行同一測試，預期連線被拒絕或逾時。
   由管理者比對實際來源與 ACL 規則命中，排除 DNS、路由或服務故障。
   覆蓋所有可達位址及 IP family；有任一測試不成立就保留 route disabled。
   測試結果及第 4 步命中證據通過後才掛路由。

   ```bash
   mutate 360 600 720 k3s_release shadow depositarai-shadow "" -f "$SHADOW_VALUES" -f deploy/k3s/values-shadow-cpu.yaml \
     --set route.enabled=true
   kubectl -n depositarai-shadow get ingress
   ```

   從核可端用私有 CA 驗證 TLS 及 browser challenge，確認 UI 主畫面、
   JS/CSS 載入且沒有 challenge 或 maintenance 頁遮住 UI。瀏覽器只載入畫面，
   不送搜尋或摘要操作。重做未核可端 TCP 測試和現役探測。撤回時直接關閉路由。

   ```bash
   helm upgrade shadow deploy/k3s/chart \
     --namespace depositarai-shadow -f "$SHADOW_VALUES" -f deploy/k3s/values-shadow-cpu.yaml \
     --set route.enabled=false --wait --timeout 5m
   ```

   核對 Ingress 和影子 URL 已失效。若有暫時 ACL，用記下的 ID 只移除本次規則，
   測回原先的 TCP 行為。
   若管理者無法有效隔離 30443，路由演練延後。

6. **儲存與映像先通過，再安裝 metrics。** 先離線渲染，確認只有 Prometheus、
   Grafana、自我採集配置和 ClusterIP 服務。儲存管理者先建立專用 namespace，
   提供 `observability-quota` 類別並靜態預綁 `data-phase2-obs-metrics-0`
   （4 GiB）與 `data-phase2-obs-grafana-0`（2 GiB）。每次資源變更前用三項
   預算執行 `phase2_window`。確認兩個 PVC Bound，各 PV 的 claimRef、node affinity、
   實體掛載和 `persistentVolumeReclaimPolicy: Retain`，以及 StorageClass 的
   `Retain`。既有 `local-path` 的 Delete 規則不能作為替代。
   掛載必須獨立，且具有所需可用 bytes、inode 和硬上限。用容器相同的
   `disk.py` 在 backing mount 量測檔案系統容量，PVC 規格中的容量不能
   取代此檢查。用渲染中的 Prometheus、Grafana 與 Python 三個完整映像
   引用執行 `k3s crictl inspecti` 確認在目標節點可依 digest 解析。
   用現有管理權限執行唯讀檢查。所有前置條件通過後，才從 mode 0600 的
   私人檔建立手動 Secret 並安裝。若儲存管理者尚未備妥 retained volumes，
   本步延後。

   ```bash
   helm template phase2 deploy/charts/observability \
     --namespace depositarai-metrics -f deploy/k3s/values-metrics.yaml > "$PRIVATE_METRICS_RENDER"
   kubectl get storageclass observability-quota
   kubectl -n depositarai-metrics get pvc -o wide
   kubectl get pv "$PROMETHEUS_PV" "$GRAFANA_PV" -o yaml
   python3 -B deploy/charts/observability/files/disk.py init "$PROMETHEUS_VOLUME_ROOT" 4
   python3 -B deploy/charts/observability/files/disk.py init "$GRAFANA_VOLUME_ROOT" 2
   grep -E '^[[:space:]]*image:' "$PRIVATE_METRICS_RENDER" |
     awk -F '"' '{print $2}' | sort -u > "$PRIVATE_METRICS_IMAGES"
   test "$(wc -l < "$PRIVATE_METRICS_IMAGES")" -eq 3
   while IFS= read -r image; do
     k3s crictl inspecti "$image" >/dev/null
   done < "$PRIVATE_METRICS_IMAGES"
   mutate 60 960 720 kubectl -n depositarai-metrics create secret generic depositarai-metrics-grafana \
     --from-file=admin-password="$GRAFANA_PASSWORD_FILE"
   mutate 360 600 720 guard_image_space helm upgrade --install phase2 deploy/charts/observability \
     --namespace depositarai-metrics -f deploy/k3s/values-metrics.yaml \
     --wait --timeout 5m --atomic
   kubectl -n depositarai-metrics get pods,pvc,svc,ingress
   kubectl -n depositarai-metrics port-forward svc/phase2-obs-grafana :3000
   ```

   登入 Grafana 執行 `up`，確認 Prometheus、Grafana targets 均為 1，
   並重跑現役探測與 CPU 核對。Prometheus 採用[觀測資料保存期限](#observability-retention)，
   並於 3481 MB 開始依容量淘汰。撤回或部分安裝失敗時，停止 port-forward，先用 `helm status`
   查 release。若仍存在，用
   `helm uninstall phase2 --namespace depositarai-metrics --wait --timeout 5m`。
   確認本次的 Pods 全離開、服務與 ConfigMaps 均撤回，即使 `--atomic`
   已撤回 release 也要查殘留。依私人渲染清單移除本次殘留的非儲存物件與
   手動 Secret（`kubectl -n depositarai-metrics delete secret depositarai-metrics-grafana`）。
   依本次配置紀錄核對 Prometheus 與 Grafana 的實際 claim、PV 及 reclaim
   policy。確認寫入已停止後，在同一維護窗口刪除兩個專用 claims。

   ```bash
   test -n "$prometheus_claim" && test -n "$grafana_claim" &&
     kubectl -n depositarai-metrics delete pvc "$prometheus_claim" "$grafana_claim"
   ```

   儲存管理者依[資料退役流程](#source-data-expiry)核對兩個 PV 與底層資料均已
   刪除，並保留配置及刪除證據。`Retain` 類型須在同一窗口移除底層資料與 PV。

#### 延後項目

完整搜尋、語義比較與 GPU 交接待跨 runtime ownership、模型身份及 Docker
復原演練通過後再另開窗口。第二階段只驗收 UI、私有索引查詢與測試路由。
Loki、Alloy 與其他日誌收集待個資保留規則核准。辦公室入口切換與 catalog
writer 交接分別依 #710 後續階段執行。

#### 後續 GPU 交接與歸還

[共用後端契約](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SHARED_BACKEND.md)
與[模型與復原](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md)
說明 Docker lease、封存裝置與掛載的限制。k3s 偵測 NVIDIA handler 只配置其
containerd，RuntimeClass 本身不分配裝置。外掛使用 NVML，裝置可能已開啟但沒有
CUDA compute PID。Docker `status` 用宿主 compute UUID/PID 比對封存容器，故
k3s CUDA 工作會觸發 `gpu_ownership_unknown_compute_pid`；它無法證明 NVML
持有者已離開。使用既有 k3s handler，保留共享 NVIDIA Toolkit、Docker 與
containerd 配置。

另獲協調者批准和證明跨 runtime ownership 後，Docker 操作者透過已核准
的封存釋出流程解除**一張**完整 GPU 的裝置配置。對照受保護的 Docker
釋出紀錄和 k3s 要接收的 UUID，盤點所有 Docker daemon、宿主與 Kubernetes
裝置持有者（含非 compute），並確認 GPU 現在無分配。釋出 Docker 配置前，先用
`phase2_window` 預留端到端交接、驗證與歸還時間，納入外掛退出、kubelet 等候期及
Docker 暖機。將 k3s 剩餘交接、驗證及完整歸還的預算依序填入下列三個 `GPU_*_SECONDS`
變數。通過檢查後才允許建立 ConfigMap 和開 label。以下 `RELEASED_GPU_UUID` 取自核准的釋出紀錄，
`GPU_UUID` 為候選值，兩者都要等於讀回的完整硬體 UUID。

```bash
[[ $GPU_UUID =~ ^GPU-[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}$ ]]
test "$GPU_UUID" = "$RELEASED_GPU_UUID"
host_uuid=$(nvidia-smi --id="$GPU_UUID" --query-gpu=uuid --format=csv,noheader)
test "$host_uuid" = "$GPU_UUID"
kubectl -n depositarai-gpu-plugin create configmap depositarai-gpu-handoff \
  --from-literal="uuid=$GPU_UUID" --dry-run=client -o json |
  jq '.immutable = true' |
  mutate "$GPU_HANDOFF_ROLLOUT_SECONDS" "$GPU_HANDOFF_VERIFY_SECONDS" "$GPU_RETURN_SECONDS" \
    kubectl create -f -
mutate 60 "$GPU_HANDOFF_VERIFY_SECONDS" "$GPU_RETURN_SECONDS" \
  kubectl label node "$SHADOW_NODE" depositarai-gpu-handoff=approved
kubectl -n depositarai-gpu-plugin rollout status daemonset/depositarai-nvidia-device-plugin --timeout=90s
kubectl -n depositarai-gpu-plugin exec daemonset/depositarai-nvidia-device-plugin -- \
  nvidia-smi --query-gpu=uuid --format=csv,noheader
```

外掛註冊前驗證可見 UUID。另核對實際 container 的 UUID 和 node capacity、
allocatable 都等於一張。只允許專用 namespace 在已標記節點上使用 GPU，
由管理者核對 kubelet PodResources API 的 `List` 分配 ID，再進行另行核准的
單 GPU 測試。任何數量、身分或權限檢查失敗，維持 GPU consumers 停止並撤回。

歸還時先停止且封鎖所有 GPU workload 的重建，記錄 Pods 已退出，且沒有待排程
消費者，再解除 label。等外掛 Pod 刪除，且 CRI 也沒有任何外掛容器存活。
從外掛最後退出時起至少等 **五分鐘**，涵蓋 kubelet device-plugin endpoint
的 grace period，之後重新查 kubelet PodResources `List`、device-manager
checkpoint、node capacity 及 allocatable，確認該 UUID 無任何分配且 GPU
capacity 與 allocatable 為零或已消失。缺少觀測或 grace period 到期後仍
有 allocation 時停止，保留 Docker GPU 停用狀態。

```bash
kubectl label node "$SHADOW_NODE" depositarai-gpu-handoff-
kubectl -n depositarai-gpu-plugin wait --for=delete pod \
  -l app.kubernetes.io/name=depositarai-nvidia-device-plugin --timeout=120s
kubectl -n depositarai-gpu-plugin get daemonset,pods
```

由具完整宿主 PID 可見性的主機管理者，以 `nvidia-smi` 比對 UUID 和 device
minor，核對 CUDA compute PID 與對應字元裝置的開啟檔案（例如用 `lsof` 或
`fuser`，涵蓋外掛、代理程式及其他裝置持有者）。任一持有者未清除、命令失敗
或觀測範圍不足都要停止。以上檢查通過後才刪除 ConfigMap（使用
`kubectl -n depositarai-gpu-plugin delete configmap depositarai-gpu-handoff`）。
Docker 操作者在恢復配置前重查 allocation 和
device holders，回復後重新核對 runtime、GPU ownership、模型暖機與現役探測。

<a id="k3s-product-cutover"></a>

### k3s 正式流量切換與復原

由協調者批准冷切換窗口，暫停並排空研究及量測呼叫，持有量測鎖，再由單一
操作者執行。從第一個影響服務的動作起計時，正向停機上限 **60 分鐘**。
任一驗收失敗或到達上限即開始復原，復原上限 **30 分鐘**。每一步正向操作
及 server dry-run 前都檢查 UTC，避開 **19:25–20:48 UTC**。緊急復原可在
排除時段繼續。記錄服務恢復時間，復原超過 30 分鐘記為 AC-4 未達標。

2026-12-16 前四個窗口失敗後自動啟動復原，復原分別耗時 744、118、141、900 秒。
第五個窗口的 14 個步驟全數通過，從封鎖入口至確認兩條 heartbeat 的停機
時間為 173 秒。

#### 先備妥 catalog 和 CPU 服務

- 由協調者核可現役 Compose release 與 catalog 作為 staging 來源及 AC-4
  復原目標。窗口前核對現役健康，在 writer 鎖持有期間比對供體與已驗收
  staging 的 catalog 和 cache 身分，有差異先暫停。把復原用的容器與映像 IDs、
  原始 release 設定、封存世代、模型、入口、兩個 Redis 與 timer 納入私有清冊。
  以審核過的原始碼版本準備 k3s 映像。映像匯入與 Helm 前均須通過
  [映像檔案系統預檢](#k3s-image-filesystem)。
- 依[正式 catalog staging](#k3s-catalog-staging) 用同一代現役證據驗收隔離索引。
  保留既有 StatefulSet、index PVC、storage class 與請求大小。核對 Retain、
  可用空間、inode、配額、64 GiB 預檢與跨 runtime 持有者。
- <a id="k3s-query-binding"></a>於 k3s 節點用現有 catalog-access provisioner。
  保持路由關閉，獨占 shadow
  catalog 操作，確認 staging 已完成、無並行 Job 或 writer。下列變數從同一次
  驗收取得。`STAGE_RESULT` 是 Job 的 JSON 結果，`STAGE_OS_UID` 是該次驗收的
  OpenSearch Pod UID，`KNOWN_ID`、`SEALED_BUNDLE`、`SHADOW_CA_FILE` 分別取自
  驗收輸入。`SHADOW_ADMIN_FILE` 使用已通過 staging authinfo 的 shadow admin
  密碼，`API_KEY_FILE` 是本次 BFF 與 API 共用的產品 API key。以本機 Pod IP
  連線，沿用固定 TLS 名稱 `opensearch-search` 及同一 CA。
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
flock -n "$QUERY_ROOT/provision.lock" python3 -B - "$peer" "$STAGE_RESULT" \
  "$SEALED_BUNDLE" "$SHADOW_CA_FILE" "$SHADOW_ADMIN_FILE" "$QUERY_ROOT" \
  "$KNOWN_ID" <<'PY' | tee "$QUERY_ROOT/access-proof.json"
import json
from pathlib import Path
import sys

from search.catalog.bundle import CatalogBundle
from search.catalog.index_name import catalog_index
from search.operations.catalog import access, projection
from search.operations.catalog.transport import OpenSearchClient
from search.secrets import read_secret

peer, receipt, directory, ca, admin, root, known_id = sys.argv[1:]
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
更新這些輸入時使用新物件名稱觸發 rollout。以映像收據和私有 `/v1/version`
核對 image 實際 bake 的 revision。

沿用 shadow Helm release，停用 `cpuOnly`、`indexOnly`、staging Job 和
`route.enabled`，設定 `cutover.enabled`、`cutover.publicOrigin` 和核准的節點。
以收據釘選映像與唯讀模型，設定相符的 bundle、manifest、embedding digest。
用下節同一次 office render 的 entry/gateway settings 建立對應 ConfigMap，
讓 public edge 只接受 Pod 內 loopback。預綁兩個獨立 Retain Redis PV，
核對 ownership、容量、路徑與時鐘。維持 GPU、
Redis 和 office production switches 關閉。此 prewarm 階段 chart 的 CPU
requests/limits 各 2 核，啟用私有 office precheck 各 2.25 核。加總其他 Pod、
init 和 overhead 後，全 k3s requests 上限 3 核，k3s 加 Pod 實際用量停止線
6 核，Pod 維持 CPU 16–31。手動預熱命令保留 CPU 30–31、nice 19。
開始前核對現役健康和延遲基線，操作中沿用 [CPU 停止條件](#k3s-phase-2)。

#### 在私有埠驗證 office mTLS

使用現有 `k3s_assets.render` 與相同的 product authority，為這次預檢指定
`office_peer="127.0.0.1"` 及專用測試 client 葉憑證的 SHA-256 fingerprint。
把 `officeOriginSettings` 存入預檢專用 ConfigMap。用符合 authority 的
server 憑證、key 及測試 CA 建立預檢專用 Secret，keys 為 `server.crt`、
`server.key`、`vm-ca.crt`。準備同一測試 CA 簽發的另一張未登錄 client 葉憑證。
入口設定與正式切換都用相同產生器，正式切換使用獨立的 ConfigMap、Secret
和已登錄的 VM 憑證。預檢採用 loopback port-forward，Compose 繼續持有正式
listener。`CUTOVER_VALUES` 是完整私有 serving values，`OFFICE_PRECHECK_VALUES`
填預檢的 `cutover.office.settings` 與 `cutover.office.tls`。

Load `guard_image_space` from the [image filesystem preflight](#k3s-image-filesystem)
and `k3s_release` from [the certificate preflight](#k3s-internal-tls)
before the Helm upgrade.

~~~bash
k3s_release shadow depositarai-shadow "" \
  -f "$CUTOVER_VALUES" -f "$OFFICE_PRECHECK_VALUES" \
  --set cutover.office.precheck=true,cutover.office.enabled=false || exit 1
kubectl -n depositarai-shadow port-forward --address 127.0.0.1 \
  deployment/public-edge 18443:8443
~~~

在另一終端設定 `PUBLIC_ORIGIN`（原 HTTPS origin）、`OFFICE_HOST`（SNI
hostname）、`OFFICE_HTTPS_PORT`（原 URL 的 port，預設 443）、server CA 與測試
client 憑證的私有路徑。在 origin 驗證已登錄的 client、request ID、
錯誤 authority、同 CA 未登錄的葉憑證和無 client 憑證。

~~~bash
set -euo pipefail
request_id=89abcdef0123456789abcdef01234567
office_probe() {
  curl --disable --silent --show-error --max-time 10 --noproxy '*' \
    --cacert "$TEST_SERVER_CA" \
    --connect-to "$OFFICE_HOST:$OFFICE_HTTPS_PORT:127.0.0.1:18443" \
    -H "X-Request-ID: $request_id" "$@" "$PUBLIC_ORIGIN/_edge_healthz"
}
approved=(--cert "$TEST_CLIENT_CRT" --key "$TEST_CLIENT_KEY")
headers=$(office_probe "${approved[@]}" -f -D - -o /dev/null)
printf '%s\n' "$headers" | tr -d '\r' | grep -ix "X-Request-ID: $request_id"
test "$(office_probe "${approved[@]}" -H 'Host: invalid.example.test' -o /dev/null -w '%{http_code}')" = 421
test "$(office_probe --cert "$UNENROLLED_CRT" --key "$UNENROLLED_KEY" -o /dev/null -w '%{http_code}')" = 403
case "$(office_probe -o /dev/null -w '%{http_code}')" in
  2??|3??) exit 1 ;;
esac
~~~

最終切換時，在兩個 k3s Redis 和 GPU 就緒、正式 listener 仍閉鎖的情況下，
經隔離埠確認入口，再停止 port-forward。正式 listener 轉移後，驗證 VM
來源保存，並核對未登錄憑證及非 VM 來源的拒絕結果。

#### GPU 交接、暖機與演練

沿用 [GPU 交接及歸還](#k3s-phase-2) 的裝置持有者盤點。該節的單卡釋出
流程適用於前一階段。正式切換前，由核准的維護者使用經審核的程序，確認
目標與來源、執行 `k3s_access --cutover`，核對受保護 namespace 與節點
權限。確認兩個 handoff label 與 ConfigMap 皆不存在，且外掛沒有 Pod，
GPU allocatable 為零。先以 server dry-run 驗證物件變更，再將既有單卡
admission policy 與 DaemonSet 依核准內容升級至產品 policy 與支援四卡的
外掛。更新 policy 與 binding 後，分別以 server dry-run 確認一般 Pod
可建立，且未獲批准的宿主存取 Pod 由指定 policy 拒絕。兩項皆通過才能
升級外掛。核對升級後的物件身分、規格與核准紀錄，確認外掛仍未排程。
任何檢查失敗即停止切換。若復原已執行 GPU 清理，下個窗口須重新準備及
核對一份未啟用的 GPU 套件。

清理 node label 時用 `$node_label` 傳入名稱，避開 jq 1.6 的 `label` 關鍵字。
從協調者的 shell 啟動 root 切換或復原程序時，匯出操作帳號登入工作階段的
`XDG_RUNTIME_DIR` 與 `DBUS_SESSION_BUS_ADDRESS`，供程序管理 user timer。

三個 Compose inference 容器退出後，在兩個 label 仍未設定時建立已核准的
handoff ConfigMap，`uuid` 填四個完整 UUID（逗號分隔）。隨即盤點四張卡，
確認全數無持有者後立即加上 `depositarai-gpu-handoff=approved`。
NVIDIA runtime 在 `mode=auto` 且有 CDI 規格時，注入裝置後會將外掛容器內的
`NVIDIA_VISIBLE_DEVICES` 改為 `void`。外掛 wrapper 從同一個 ConfigMap key
另取 `DEPOSITARAI_APPROVED_GPU_UUIDS`，與 `nvidia-smi` 回報的 UUID 集合
比對。切換前用實際 NVIDIA runtime 驗證 wrapper。
DaemonSet rollout 後，最多等待 60 秒，直到 capacity 與 allocatable 皆為
四張，再加 `depositarai-gpu-product=approved` 並啟用 `cutover.gpuEnabled`。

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
`GPU_GATE_SECONDS` 以最終切換的剩餘時間為上限，涵蓋最多 45 秒的 Ollama
就緒等待、暖機、authenticated readiness、rerank 和現場核對。
`GPU_WARMUP_SECONDS` 為核准的雙模型暖機時間，最多 300 秒。`EXPECTED_API_SHA`、
`EXPECTED_MANIFEST`、`EXPECTED_DOCUMENTS` 取自映像和 catalog 收據。
內外 timeout 涵蓋操作，逾期或失敗就立即進入歸還。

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

from search.api.shared.peers import service_address
from search.model_policy import OLLAMA_BASE_URL
from search.operations.shared.runtime_probe import ProbeTransport, probe_models
from search.reranker.contract import validate_order
from search.secrets import read_secret
from search.transport.http import HTTPRequest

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
    raise SystemExit("API image or catalog identity mismatch")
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

**獨立 Docker 冷啟演練，上限 15 分鐘。** 持有量測鎖並暫停其他呼叫。保留
Compose 入口、API、catalog、Redis 和 timer，讓 k3s GPU 外掛與 consumers
保持停用。依清冊停止三個 inference 容器，確認皆已退出且 GPU holder
盤點為空，只啟動原容器 IDs。先等 scope 和 answer 的 Ollama 各自回
`/api/tags` HTTP 200，或各自通過 Docker health。再執行一次性暖機，
驗證 reranker、四卡 residency 與辦公室服務。留存從首次停止到服務恢復的時間。

演練的冷啟依各步耗時推估約 30 秒。另演練 Compose caller 的停止、復原
及辦公室搜尋，確認原 timer 恢復。

<a id="k3s-refresh-retention"></a>

#### AC-3 的 refresh 與來源保存期限

- **協調者的 root 步驟。** 將 `deploy/k3s/host/phase2.yaml` 的
  `container-log-max-size=10Mi` 與 `container-log-max-files=3` 合併到既有
  `kubelet-arg` 列表。於批准窗口重啟 k3s，核對節點 Ready，並讀取 kubelet
  `configz` 的 `containerLogMaxSize=10Mi` 與 `containerLogMaxFiles=3`。
  在隔離 namespace 以合成輸出超過 30 MiB，核對實際輪替與檔數，移除測試 Pod。
  繼續執行上節限定 namespace 的 archive 清除。閒置的現用 CRI 檔仍按大小輪替。
- 保留復原用 Compose 的原始日誌策略與封存至 AC-5 退役。Office listener
  的輪替另依 #714 驗收。依 [來源與應用程式保存期限](#source-data-expiry)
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
  [憑證預檢](#k3s-internal-tls)沿用 refresh 的
  CA 檔和索引連線。先驗收節點到兩個後端與 API 的私有路徑。
  同一 root 的 flock 涵蓋準備、等候及切換。維護者須停用 timer、確認 service
  結束並取得同一目錄鎖後才執行 Helm、staging 或切回 Compose。
- 配置 `depositarai-k3s-refresh.service.example`，安裝配對 user timer。
  用 `systemctl --user list-timers` 核對 UTC 19:30，且 19:32 起拒絕啟動。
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
  原路由持續服務，heartbeat 仍依獨立探測判定健康。確認現役路由後，
  將失敗候選記為 `previous` 並縮至零副本，等候 Pod 終止並釋放 requests。
  `idle_api` 記錄縮減結果（`ok`、`failed` 或 `skipped`）。若輸出
  `candidate_scale_down_error`，檢查副本數與 refresh 權限。下次建立候選前
  會重試失敗的縮減並清除舊 standby。成功切換後，原現役 refresh slot
  維持暖機，直到下次清除。重複延後時，檢查
  journal 的 `stage` 及來源、建索引或冷啟耗時，再確認現役健康。
- 切換前在隔離環境完成遲啟、重複、驗證失敗及向量重用的受控測試。
  核對拒絕結果，並確認原路由與現役 writer 保持原狀。
  切換後驗收兩次經正式路由的 k3s 排程 refresh，記錄
  推論與搜尋延遲，並作為 AC-5 退役的前置條件。#683 AC-5 的 extent
  變更重建與路由讀回，由切換前現役或切換後 k3s 首次成功取得該證據的排程
  refresh 驗收。
- 如果留下 `pending`，保持排程停用並從相同 checkout 執行
  `python3.13 -I -B scripts/k3s_refresh.py "$REFRESH_CONFIG" --rollback`。
  原 API 若為零副本，先啟動並驗證它，再切回路由。
  清除 `pending` 前須確認 Service 只有原 API endpoint，且原 release、
  manifest 與具認證的 readiness 皆通過。
  反向切回 Compose 前須停止 timer、等待 writer 結束並處理 pending。

#### 最終冷切換與 Redis 單向複製

1. 完成 [refresh 與保存期限檢查](#k3s-refresh-retention)、CPU prewarm 和
   mTLS 預檢。暫停 Compose refresh，關閉新請求入口並排空既有請求及寫入。
   從保留容器的 `HostConfig.NetworkMode` 與 Compose `depends_on` 推導
   復原順序，先啟動被依賴的容器與網路 namespace 的持有者。
   依復原順序的反向停用 caller，保留容器、配置與 catalog。
2. 正常停止兩個 Compose Redis，確認退出碼為 0、有正常關閉日誌及 AOF
   manifest。若存在中斷複製的 pending 目錄，停止並先釐清狀態。先前已完成
   的複製若留下舊副本，改名加上 UTC 時戳封存並保留。將完整 AOF 目錄複製
   到仍停用的對應 k3s 資料卷，逐檔核對 checksum。Compose 原始 AOF 留在
   原位。用同映像的隔離 Redis 讀取原始 AOF 的暫存副本，再啟用
   `cutover.redisEnabled`，逐資料庫比對 key 數。沿用既有 session、guest
   和 challenge 簽名材料。
3. 確認三個 Docker inference 容器皆已退出。依上述順序建立 handoff
   ConfigMap、盤點四張卡並立即套用 handoff label，再執行暖機與私有入口
   預檢。關閉 port-forward。依私有清冊比對
   Docker origin 容器、程序與 publish 規則，停用並保留該容器。核對同埠的
   精確位址與 wildcard socket 均已釋放，且 Docker 或 CNI publish 規則無
   殘留。切到正式設定，啟用 `cutover.office.enabled`。比對實際 k3s
   origin Pod UID、CRI sandbox、節點及 CNI 規則與審核過的 hostPort。
4. 確認 listener 後解除 VM 維護，立即從辦公室 VM 路徑執行一次真實
   [瀏覽器搜尋](#office-entry-smoke)，確認有結果卡片，以回傳的 request ID
   核對 origin 日誌。k3s 與 Compose origin 的來源欄位都是位址的雜湊值。
   確認兩條 heartbeat。任一項失敗立即恢復維護狀態並啟動復原。
   另依 #708、#836 contract 18、#683、#736、#771 AC-5 及 #714
   驗收辦公室服務與保存期限，記錄現役版本。兩個 refresh 排程維持暫停，
   待 AC-3 辦公室驗收與 refresh 的真實 readiness、pending 復原測試
   完成後，只啟用 k3s refresh。
5. #785 AC-5 另開核可窗口驗收 office origin 無法連線。從首次中斷起
   120 秒內驗證 502/504、雙語頁、Retry-After 及 API JSON，隨即恢復上一個
   已驗證 origin。300 秒內確認辦公室瀏覽器、API 及兩條 heartbeat 恢復。

#### 復原至保留的 Compose

1. 關閉 k3s 新請求與 promotion，排空既有請求和寫入。停排程並處理
   pending。停用正式 hostPort，確認紀錄中的 k3s Pod、CRI sandbox、
   精確位址與 wildcard socket、CNI 規則都已釋放。
2. 停用 k3s GPU consumers 並確認 Pods 與執行中的 CRI 容器和 sandbox
   皆已離開且無法重建。執行核准的固定名稱清理，先核對專用 namespace
   的身分，再依序移除 product、handoff label，刪除外掛 DaemonSet、
   handoff ConfigMap、專用 namespace、admission binding 和 policy。
   已不存在的物件可略過。重跑同一程序可接續部分完成的清理，完成前須
   讀回確認兩個 label 和上述物件皆已移除。節點失去 Ready 或主機重開機時，
   由維護者手動重啟 k3s，核對目標與核准紀錄後執行同一清理程序。
   確認外掛 Pod 與 CRI 容器和 sandbox 已退出。從最後一次確認退出起
   等至少 **300 秒**；若在外掛啟動前中止，從確認外掛從未啟動且目前
   不存在時起算。每次重跑清理步驟後重新起算。寬限期後，確認 capacity
   與 allocatable 為零，PodResources 與 GPU holder 盤點皆為空。kubelet
   裝置 checkpoint 會把已刪除 Pod 的紀錄留到下次配置，僅計入 UID 仍
   對應現存 Pod 的 GPU 項目。全部通過才啟動 Docker。
3. 停止 k3s Redis。以原始 Compose AOF 恢復切換前的狀態，捨棄 k3s
   接手後的寫入。依清冊的相依順序啟動原容器 IDs。若某個保留容器啟動失敗，
   確認其已停止，再以該服務原始 release 的 Compose 設定和本機映像復原。
   啟動 API 及其相依服務後，最多等 180 秒，確認各 Ollama 的 Docker health
   為 healthy 且 `ollama list` 成功。先執行一次模型探測暖機冷啟的 API，
   再啟動其餘 caller 並進行辦公室驗證。探測遇到 transport deadline 時重試一次。
4. 核對 Docker origin 的實際 listener 位址與埠、持有該 socket 的程序，
   以及 Docker publish 規則的所有者，三者皆須與清冊相符。檢查 GPU 暖機
   及原始 release/catalog 後才解除 VM 維護，立即從同一 VM 路徑重跑
   瀏覽器搜尋，核對回傳的 request ID 及兩條 heartbeat，通過才恢復原
   Compose timer。保留兩端 claims 與
   Compose 安裝，直到兩次成功 k3s 排程 refresh、#710 AC-5 的恢復驗證
   及保存窗口和退役均獲批准。

<a id="prepare-product-host"></a>

## 先準備主機與設定

- 準備 Docker、Compose 2.38.0 以上及 NVIDIA container runtime。操作帳號須能使用 Docker。
  用 `docker compose version` 核對版本。
- 部署 CLI 使用主機的 Python。請使用 Python 3.13，並以 `python3 --version` 確認下列
  指令使用的版本。若預設 `python3` 是舊版，可將範例中的 `python3` 換成已驗證的直譯器
  絕對路徑。Python 3.9 上的 `product_operation_failed` 搭配 `TypeError` 時，先確認
  直譯器版本。隔離演練也須確認其實際執行檔及標準函式庫來自獨立的環境。
- 準備四張互不重疊的 GPU：scope 使用一張、planner 使用兩張、reranker 使用一張。
- 依[模型取得](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-models)
  準備專用模型目錄。主機檔案系統要容納下載暫存、模型副本與 metadata；Docker daemon
  的本機檔案系統另外要容納映像與索引。兩處都要確認操作者的配額及可用空間。
  共用儲存回報的可用空間不代表個人配額。空間不足時，在可持久保留且由本機 Docker
  daemon 看得到的儲存新建私有目錄，再用新路徑製作設定。
- 使用已提交且沒有未提交修改的 checkout；整個準備流程使用同一版本與設定。

從 `deploy/env/product.example.json` 複製設定到 Git 外，調整 `state_root`、三個
模型目錄及 GPU UUID。產品設定固定為 `schema_version: 2` 與
`catalog_storage: "docker-volume"`；OpenSearch 索引放在 Docker daemon 管理的本機
named volume，metadata、配置、憑證及模型另存於私有目錄。
設定與 state 須由操作帳號擁有；模型目錄可由 root 或操作
帳號擁有，須可讀且不可由群組或其他使用者寫入。各目錄須彼此不重疊，不能指向
repository、home 根目錄或 symlink；設定檔設為0600，state 使用私有目錄。
範本的路徑與 UUID 都要替換，不能直接當成可用設定。

<a id="second-product-state"></a>

同一台 Docker 主機若要用另一個 `state_root` 部署第二套產品，請在第二套
`product.json` 加入 `"session_project": "depositar-rehearsal-sessions"`，
並在啟動窗口另外騰出 GPU 和入口 port。名稱需以小寫英文字母或數字開頭，
其餘可用小寫英文字母、數字、`-`、`_`，全名最多 63 字元。`depositar-ai-`
前綴保留給其他產品服務。`doctor` 與 `status` 會顯示 `session_project`，
省略時使用 `depositar-search-sessions`。

在第一次執行會寫入 state 的命令前確定 session 專案名及各角色的 GPU UUID，
例如先核對配置再執行 `sync` 或 `build-images`。請按相同角色分配安排啟動窗口，
後續準備、更新與復原也沿用此設定。即使尚未啟動服務，改動已初始化 state 的
`session_project` 或 GPU 角色分配也可能收到 `product_state_configuration_mismatch`。
需變更此設定時，保留原設定及收據，使用新的私有 `state_root`。已核對的 metadata
快照可用 `sync --snapshot` 離線匯入，再依序建置 catalog。新 state 需要自己的索引
volume、向量與查詢權限。
Docker 已有另一套 state 的同名容器或網路時，啟動會回報
`release_session_project_collision`。在兩套服務開始準備前就分配不同名稱。
首次佈建共用 session Redis 時，同一 Docker daemon 與 session 專案須由同一個
部署帳號操作。從該帳號的系統登入工作階段執行，並確認
系統登入建立的 `XDG_RUNTIME_DIR` 對應該帳號的 systemd runtime 目錄，
由該帳號擁有且權限為 `0700`。不同 state root 會共用這裡的
佈建鎖。已有身分收據的 Redis 恢復流程沿用收據。

將 `product_config` 設為已寫好的私有設定檔路徑。下方以 `cli` 開頭的命令
使用同一份設定。每次開啟新的操作 shell 時，在所需版本的 checkout 定義：

```sh
: "${product_config:?請先設定私有產品設定檔路徑}"
cli() {
  python3 scripts/depositarai.py --config "$product_config" "$@"
}
```

備妥模型後，`doctor` 核對主機、儲存與模型條件，`--deep` 另外讀取大型模型的 SHA256。
Docker 儲存探針和 `model_volume` 驗證會建立、啟動並清除短暫的容器。
若主機限制建立或啟動容器，執行前先取得運行這些探針的權限。
回報 `blocked` 時，先修正列出的條件；它不會代為下載模型或調整主機設定。
`state_root` 可使用 NFS 等網路檔案系統。`doctor` 在 `state_storage` 檢查回報
`state_storage_network_filesystem` 警告，其他檢查通過時整體仍為 `ok`。
建議將 state 放在本機持久儲存，避免網路延遲或中斷拖慢操作，以及遇到檔案鎖定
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

以同一份產品設定執行 `doctor`，在 `persistent_usage` 查看每類資料的
`used_bytes`、`limit_bytes` 和 `remaining_ratio`。剩餘比例從 1 到 0。
超過上限的 80% 時回報 `warning`，超過 95% 時回報 `blocked`。
配置了 native 公開入口或私有 trace 時，也會檢查它們的目錄。公開入口和產品
可以使用不同的 state root。每類用量掃描各有 5 秒時限。遇到
`persistent_usage_unavailable`，其他類別的結果仍會顯示。先確認該儲存可讀且回應
正常，再重跑 `doctor`。產品還原預檢會另外驗證模型與必要的檔案系統空間。

| 資料 | 上限 | 容量不足時 |
|---|---:|---|
| 公開額度 Redis AOF、RDB 與重寫遺留檔 | 512 MiB 啟動及重寫預算，每檔 112 MiB 上限 | 舊資料與重寫所需空間超過預算時拒絕啟動。AOF 無法繼續寫入時，公開額度檢查拒絕新請求。 |
| 共用 session Redis AOF、RDB 與重寫暫存 | 512 MiB 維運預算 | 檢查自動重寫與剩餘磁碟空間，安排維護。 |
| 模型快取的已發布世代與同步暫存 | 64 GiB 維運預算 | 檢查容器引用與回退需求，安排清理。 |
| 舊版 Anubis 挑戰資料庫 | 256 MiB | 新版使用記憶體。確認新入口啟用後，依[資料退役流程](#source-data-expiry)刪除舊資料庫。 |
| 公開入口版本封存 | 64 MiB | 拒絕建立新封存，現役入口繼續運行。 |
| 公開入口準備暫存 | 16 MiB | 拒絕新的準備。 |
| 公開入口模式歷史、首次準備暫存 | 各 4 MiB | 進入維護前須同時容納本次和恢復紀錄。退出維護如需騰出空間，會先保留現役及上一筆紀錄並清理其餘歷史。 |
| 現役操作收據、同步失敗附檔與中斷留下的寫入暫存 | 16 MiB，最多 128 份操作收據 | 拒絕開立新收據，預留當次收據完成所需的容量。 |
| 退役狀態與收據 | 512 MiB | 拒絕新的本機封存，保留既有收據。 |
| 同意式私有 trace | 100 MiB | 停止新增 trace，搜尋仍可使用。 |

共用 session Redis 與模型快取的預算用於 `doctor` 告警。需要強制限制時，
配置獨立儲存的檔案系統配額。對本機目錄型模型快取，`doctor` 盤點目前
設定所指世代的同層世代及未完成的同步目錄。對 Docker model volume，
它合計本機 Docker daemon 上的產品模型世代及 staging volumes。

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
核對計數和到期時間，在入口停止時還原整組資料。Anubis 則應在停止後壓縮
或依站台保留政策退役舊資料庫。
保留可回復的副本在有獨立容量配額的私人備份。請勿移除使用中的 Redis segment、
Anubis 資料庫、模式選擇或目前與上一版所用的入口封存。

對已部署的入口，依[保留狀態流程](#retire-legacy-public-entry)先做停機前檢查，
再重新準備入口封存並沿用 Redis 與 Anubis 資料啟動。
處理收據時使用下方的 `retire-receipts` 流程。退役儲存接近上限時，
將已封存且無需留在本機供回復的資料移往私人備份，保留現役及未完成的資料。

### Docker 網段容量

新建的 catalog、inference、release、session store 和 gateway 私有 bridge 從產品
位址池分配 /28。需要自訂時，在啟動產品 CLI 或執行 `doctor` 的環境設定
`DEPOSITARAI_NETWORK_POOL`，使用一段 /16 至 /28 的私有 IPv4 CIDR。預留一段
與主機路由、Docker 預設池及公開入口固定網段分開的範圍。gateway
已設定的固定 ingress 仍使用原設定。分配順序由 bridge 名稱與當下占用量決定。
已有的 bridge 保留原網段，直至正常退役。

`doctor` 的 `network_pools` 列出 `docker_default` 和 `product` 的
`total`、`remaining`。在 Docker daemon 所在的 Linux 主機執行產品 CLI，需有
`ip` 指令可讀取 IPv4 路由。容量計算與配置共用現有 Docker 網路及主機路由，
略過預設路由，並依 Docker 的規則去除重疊的預設池。設定了 native 公開入口時，
容量計算與新建 bridge 的配置都會保留其固定 ingress 網段，首次啟動前就已扣除。
公開入口啟動及回退前會核對封存的 IPAM 與設定所保留的固定 ingress 網段，
一致時才沿用封存 IPAM，否則回報 `public_entry_profile_changed`。當剩餘段數不足以完整初裝
（目前需要六段）時，會出現 `network_pool_low_capacity` 警告。
新建 bridge 時，固定網段重疊或名稱已被占用會回報 `network_subnet_conflict`，
可選網段耗盡會回報 `network_pool_exhausted`。設定與 Docker 預設池有重疊時回報
`network_pool_invalid`。無法盤點 Docker 網路或主機路由時回報 `network_pool_inventory_failed`，
其他建立錯誤回報 `network_create_failed`。使用正常退役流程釋放已不用的 bridge。
首次啟動 catalog 或 gateway 時，若位址池或配置預檢失敗，可修正後直接重試。

<a id="local-model-volume"></a>

### 預先同步到本機 Docker volume（網站繼續服務）

當操作帳號可寫的目錄都在 NFS 時，讓同一台主機的 Docker daemon 把模型快取
存入本機持久儲存。先以操作帳號確認 `docker version`、`docker compose version`、
`docker info --format '{{.DockerRootDir}}'`，再對回報的資料目錄執行
`findmnt -T` 與 `df -h`。若快取與來源不同，請預留兩份新模型和全部舊快取的空間。
catalog 新 slot 也需要額外的索引空間。

保留原設定、原 checkout 和原模型。`volume_source` 要使用支援模型 volume 向量建置的
版本，切換時另建 catalog slot。slot 由 bundle 與 catalog revision 決定，準備時會
封存唯讀模型掛載。將以下路徑換成實際值，在同一個 Bash shell 貼上。兩個 checkout
都使用已提交的乾淨版本，設定檔設為 0600。先設定現役及目標的設定路徑
`product_config`、`volume_config`，checkout 路徑 `previous_source`、
`volume_source`，以及快照 `catalog_snapshot`。

```sh
product_cli() (
  source_dir=$1
  config_file=$2
  shift 2
  cd "$source_dir" && python3 -I -S -B scripts/depositarai.py --config "$config_file" "$@"
)
probe_image=$(cd "$volume_source" && python3 -B -c 'from search.operations.doctor import PROBE_IMAGE; print(PROBE_IMAGE)')
docker pull "$probe_image"
umask 077
sync_report=$(mktemp)
product_cli "$volume_source" "$product_config" sync-model-cache > "$sync_report" &&
jq -e --slurpfile cache "$sync_report" '
  del(.api_model_root, .embedding_model_root, .reranker_model_root)
  | . + ($cache[0] | {model_volume, model_digests})
  | select(.model_volume | type == "string")
' "$product_config" > "$volume_config"
```

同步成功回報 `published` 或 `reused`。來源列舉、雜湊及兩段複製共用 30 分鐘。
遇到 `product_model_source_timeout` 時，等來源恢復後重跑同步。若回報
`product_model_cache_busy`，等同一操作帳號的同步完成後再試。暫存與發布前都會依
剩餘的待複製量檢查 Docker volume 的可用空間，並保留至少 1 GiB。遇到
`product_model_volume_insufficient_space` 時，釋放 Docker 資料磁碟空間再重試。
已核對的檔案會重用，未完成的檔案從暫存位置接續。若回報
`product_model_cache_file_digest_mismatch`，先核對來源內容再重跑。
同步不切換產品 marker。正式 volume 使用內容 digest 命名，啟動及封存時核對 label、
manifest、檔案清單、大小、權限與封存時的檔案身分。推論、filtered embedding
與 catalog Ollama 透過唯讀 `volume.subpath` 讀取對應角色。保留舊 volume，
完成回退窗口後再由操作人員逐一確認沒有容器引用才清理。

舊設定的路徑格式仍可啟動與回退。已有本機目錄快取的部署也可繼續用
`sync-model-cache --destination "$cache_dir"` 修復舊快取。若舊設定已有
`model_digests`，同步要求 digest 完全相同，切換和回退可沿用現有 marker。

### 停機切換

1. **記下現役版本與 slot。** 保留原有 metadata snapshot 與原先使用的 profile 參數，
   兩個方向都用相同輸入。以下先設定 `current_config="$product_config"`。
   使用原 checkout 執行 `product_cli "$previous_source" "$current_config" status`，
   確認沒有未完成的操作，記下 routed 和 standby release。從現役 release 的
   `lease.json` 找到 `catalog_project`，記下對應 catalog slot 的 `plan.json` 中
   完整的 `revision`，回退時用它指定原 slot。若是 provider 管理的
   state，交由 provider 操作人員切換。
   私有網站從 `stop-gateway` 到 `activate-gateway` 完成前中斷。
   啟用 native 公開入口時，公開網站的窗口從停用 HTTPS 到恢復並驗收為止。
   用下列唯讀查詢辨識 slot。先查候選與現役紀錄，再從
   `compose.json` 確認目錄名與專案名對應。

   ```sh
   state_root=$(jq -er '.state_root' "$current_config")
   for record in active.json release-candidate.json inference-candidate.json; do
     [ -f "$state_root/$record" ] || continue
     jq -r '.release_project // .project' "$state_root/$record"
   done
   for plan in "$state_root"/releases/*/compose.json "$state_root"/inference/*/compose.json; do
     [ -f "$plan" ] || continue
     jq -er '.name | sub("^depositar-ai-"; "")' "$plan"
   done
   ```

   將 `inference_slot` 設為要停止的推論目錄名。以下查詢逐一比對各 release 的外部
   網路名稱與目標 slot 的 `inference`、`ranking` 網路，每行列出一個相符的 release
   目錄名。記下全部結果，做為下一步的 `release_slot`。

   ```sh
   (
     inference_plan="$state_root/inference/$inference_slot/compose.json"
     networks=$(jq -ce '
       [.networks.inference.name, .networks.ranking.name]
       | select(all(.[]; type == "string" and length > 0))
     ' "$inference_plan") || exit
     for plan in "$state_root"/releases/*/compose.json; do
       [ -f "$plan" ] || continue
       jq -r --argjson networks "$networks" '
         select(any(.networks[];
           .external == true and
           (.name as $name | $networks | index($name) != null)
         ))
         | input_filename | split("/") | .[-2]
       ' "$plan" || exit
     done
   )
   ```

2. **網站運作時準備並預檢目標。** 在支援預檢的 checkout 設定
   `operator_source`，以 `--current-config` 核對現役 marker，並替 volume
   目標準備獨立的 catalog、查詢權限及映像。將 `volume_catalog_revision`
   設為目標 checkout 的完整 revision，須與 NFS catalog 的 revision 不同。
   視需要為 `stage-catalog` 加上原先的 profile 選項。

   ```sh
   product_cli "$operator_source" "$volume_config" stage-catalog \
     --current-config "$product_config" --target-source "$volume_source" \
     --snapshot "$catalog_snapshot" --catalog-revision "$volume_catalog_revision"
   ```

   若回報 `checkpoint`，續跑 `build-vectors`，同樣傳入
   `--current-config "$product_config"` 和 `--target-source "$volume_source"`。
   回報 `vectors-complete` 後，完成其餘準備。

   ```sh
   product_cli "$operator_source" "$volume_config" prepare-query \
     --current-config "$product_config" --target-source "$volume_source"
   product_cli "$operator_source" "$volume_config" build-images \
     --current-config "$product_config" --target-source "$volume_source"
   product_cli "$operator_source" "$product_config" preflight-update \
     --target-source "$volume_source" --target-config "$volume_config"
   ```

3. **通過預檢後停止現役。** 先確認[停機前各項檢查](#pre-downtime-checks)。
   啟用 native 公開入口時，先
   [停用公開入口並解除共用網路](#stop-native-public-entry)。
   `stop-gateway --for-update` 持鎖複查。接著逐一停止現役和待命的 release，
   然後停止舊推論。保留原 catalog，供回退時重用既有索引。

   ```sh
   product_cli "$operator_source" "$product_config" stop-gateway --for-update \
     --target-source "$volume_source" --target-config "$volume_config"
   product_cli "$operator_source" "$product_config" stop-release --release "$release_slot"
   product_cli "$operator_source" "$product_config" stop-inference --inference "$inference_slot"
   ```

4. **切換 marker 並啟動。** 路徑設定尚無 `model_digests` 時，先執行
   `migrate-model-state`。它再次核對來源 digest 和 volume，然後原子替換
   marker；可重複執行。兩份設定已有同一組 digest 時沿用 marker。
   使用新版操作工具執行啟動步驟，讓失敗紀錄寫入停機收據。

   ```sh
   product_cli "$operator_source" "$product_config" migrate-model-state --target-config "$volume_config"
   product_cli "$operator_source" "$volume_config" start-inference --target-source "$volume_source"
   product_cli "$operator_source" "$volume_config" start-release --target-source "$volume_source"
   product_cli "$operator_source" "$volume_config" prepare-gateway --target-source "$volume_source"
   product_cli "$operator_source" "$volume_config" activate-gateway --target-source "$volume_source"
   product_cli "$operator_source" "$volume_config" status
   ```

   確認私有網站搜尋正常。若步驟 3 停用了 native 公開入口，而且目標版本仍使用它，
   [重啟公開入口、恢復 HTTPS 並驗收](#restore-native-public-entry)。

### 驗收模型 volume

以 Docker Compose project 的封存紀錄辨識容器，檢查三個推論容器、filtered embedding
與 catalog Ollama 的模型掛載。兩個 Ollama 推論容器使用
`cache/models/api`、reranker 使用 `cache/models/reranker`，兩個 embedding
容器使用 `cache/models/embedding`。實際掛載的 `RW` 必須是 `false`，
宣告的 `ReadOnly` 必須是 `true`。將下列三個 slot 變數設為剛才記下的目錄名。

```sh
model_volume=$(jq -er '.model_volume' "$volume_config")
docker volume inspect "$model_volume" --format '{{json .Labels}}'
for project in "depositar-ai-$inference_slot" "depositar-ai-$release_slot" "depositar-ai-catalog-$catalog_slot"; do
  for id in $(docker ps --filter "label=com.docker.compose.project=$project" --quiet); do
    docker inspect "$id" | jq -c --arg volume "$model_volume" '
      .[] | {
        service: .Config.Labels["com.docker.compose.service"],
        actual: [.Mounts[] | select(.Name == $volume) | {Name, Destination, RW}],
        declared: [.HostConfig.Mounts[]? | select(.Source == $volume) |
          {Target, ReadOnly, Subpath: .VolumeOptions.Subpath}]
      }'
  done
done
```

在同一台主機上開一個終端，另外取樣原 NFS 模型目錄。只記錄 UTC 時間、耗時和
`ls` 的 exit status，模型檔名不寫入量測紀錄。

```sh
nfs_manifests=$(jq -er '.api_model_root + "/manifests"' "$product_config")
nfs_log=$(mktemp)
(
  until_time=$((SECONDS + 1800))
  while (( SECONDS < until_time )); do
    started=$(date +%s%3N)
    timeout -k 1s 25s ls -U -- "$nfs_manifests" >/dev/null 2>&1
    result=$?
    printf '%s %s %s\n' "$(date -u +%FT%TZ)" "$(( $(date +%s%3N) - started ))" "$result"
    sleep 1
  done
) > "$nfs_log"
```

同時從正常的網站入口開啟搜尋頁，在搜尋頁的瀏覽器主控台貼上以下程式。每 20 秒送出一次
獨立搜尋，連續 30 分鐘，記錄 90 筆回應的時間和狀態。先在頁面確認範例查詢
「尋找公開的降雨資料集」會回傳搜尋結果。

```js
(async () => {
  async function request(path, method, body, token) {
    const response = await fetch(path, {
      method,
      headers: {
        ...(body === undefined ? {} : {"Content-Type": "application/json"}),
        ...(token ? {Authorization: `Bearer ${token}`} : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(135000),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }
  async function sample() {
    const started = performance.now();
    const at = new Date().toISOString();
    let token;
    let status = "failed";
    try {
      ({token} = await request("/api/session", "POST", {}));
      const {result} = await request("/api/turn", "POST", {
        query: "尋找公開的降雨資料集", version: 0, top_k: 3,
      }, token);
      if (result?.status === "ok" && result.search?.status === "ok" &&
          result.search?.rerank_status === "applied" && result.search?.cards?.length) {
        status = "ok";
      }
    } catch {
      status = "failed";
    } finally {
      if (token) await request("/api/session", "DELETE", undefined, token).catch(() => {});
    }
    const row = {at, status, ms: Math.round(performance.now() - started)};
    console.log(row);
    return row;
  }
  const rows = await Promise.all(Array.from({length: 90}, (_, index) =>
    new Promise(resolve => setTimeout(() => resolve(sample()), index * 20000))
  ));
  console.table(rows);
  console.log({searches: rows.length, failures: rows.filter(row => row.status !== "ok").length});
})();
```

保持分頁開啟。通過條件是 90 筆搜尋皆成功，且可用 UTC 時間對照 NFS 延遲尖峰。
如果量測期間未出現 NFS 延遲，保留結果並再量測一輪來驗證延遲期間的行為。

### 回退至 NFS 模型

若遷移失敗且網站已停機，依[停機後的回復](#downtime-recovery)處理。
若 volume 版本已上線，先用共同預檢準備 NFS 回退，再停機。

1. 以原 metadata snapshot 和 profile 選項重選先前保留的 NFS catalog。
   將 `previous_catalog_revision` 設為切換前記下的 revision。若回報
   `checkpoint`，以相同目標來源和現役設定續跑 `build-vectors`。
   已有 `query-ready` 的 catalog 可重用既有查詢權限。

   ```sh
   product_cli "$operator_source" "$product_config" stage-catalog \
     --current-config "$volume_config" --target-source "$previous_source" \
     --snapshot "$catalog_snapshot" --catalog-revision "$previous_catalog_revision"
   product_cli "$operator_source" "$product_config" prepare-query \
     --current-config "$volume_config" --target-source "$previous_source"
   product_cli "$operator_source" "$product_config" build-images \
     --current-config "$volume_config" --target-source "$previous_source"
   product_cli "$operator_source" "$volume_config" preflight-update \
     --target-source "$previous_source" --target-config "$product_config"
   ```

2. 通過預檢後，若啟用了 native 公開入口，先
   [停用入口並解除共用網路](#stop-native-public-entry)。
   以現役設定停止 gateway、release 和推論。逐一停止預檢確認的 release。
   若遷移時切換過 marker，再用原 NFS 設定回退 marker。

   ```sh
   product_cli "$operator_source" "$volume_config" stop-gateway --for-update \
     --target-source "$previous_source" --target-config "$product_config"
   product_cli "$operator_source" "$volume_config" stop-release --release "$release_slot"
   product_cli "$operator_source" "$volume_config" stop-inference --inference "$inference_slot"
   product_cli "$operator_source" "$product_config" migrate-model-state --rollback
   ```

3. 確認所選 catalog 是原 NFS slot。停止已無 release 或候選使用的 volume
   catalog（`catalog_slot`），保留索引與 volume。接著啟動並實際送出搜尋。

   ```sh
   product_cli "$operator_source" "$product_config" stop-catalog --catalog "$catalog_slot"
   product_cli "$operator_source" "$product_config" start-inference --target-source "$previous_source"
   product_cli "$operator_source" "$product_config" start-release --target-source "$previous_source"
   product_cli "$operator_source" "$product_config" prepare-gateway --target-source "$previous_source"
   product_cli "$operator_source" "$product_config" activate-gateway --target-source "$previous_source"
   ```

   若回退的原設定使用 native 公開入口，
   [重啟公開入口、恢復 HTTPS 並驗收](#restore-native-public-entry)。

<a id="first-private-activation"></a>

## 首次啟用私有網站

主機、模型與設定已備妥時，可直接[一併啟用](#up-private)。分段命令供準備離線素材、
個別核對及接續中途停止的流程。

<a id="first-build-from-source"></a>

### 先準備來源、映像與 catalog

在新環境演練時，先保留來源、模型、資料和映像的身分與耗時。請在新目錄 clone
repository 的 `main` 並記錄 `git rev-parse HEAD` 的完整 SHA。設定、state 和
模型目錄使用獨立位置，後續操作維持同一份設定與 checkout。可依下列順序準備應用映像
和 CPU catalog，將 GPU 推論及網站啟用留在已排定的時段。

1. 執行 `build-images`，保留每個角色的 image ID、revision 與來源摘要。共享 daemon
   的建置可能命中既有 layer 或映像；記錄結果和使用的 builder。需要驗證沒有既有
   cache 的建置時，使用專用的乾淨 daemon 或 builder，避免清理其他工作使用的 cache。
   開始前，依[還原時的 daemon 身分核對](#verify-product-docker-daemon)確認產品 CLI
   實際使用的 daemon。切換 Docker context 前後都要核對，單獨切換 context 無法
   改變一般產品建置命令使用的固定 socket。`build-images --docker-socket`
   是 `--package` 的載入後核對選項。對同一 revision 重跑會使用同一組產品標籤；
   如果無法確認這些標籤的歸屬，請把冷建置安排在產品預設端點為獨立 daemon 的環境。
   記錄建置前的映像及 cache 狀態，以及各映像的建置時間、整批耗時和 layer 命中情形。
   若產品輸出未列出 layer 命中，且使用的 Buildx 支援 history，可從同一 builder 的
   `docker buildx history ls` 與 `docker buildx history logs` 核對這次新增的建置紀錄。
   `source_staging_reused` 只表示產品是否重用已封存的來源。
   Catalog 冷建置也要涵蓋 `prepare-index`。它會先建置 OpenSearch 密碼雜湊 helper，
   其餘 catalog 映像由 `build-catalog-images` 準備。保存 builder 的紀錄以確認
   兩個命令都確實使用所選的 builder。

   如果產品 CLI 未使用指定的 builder，可依[來源封存建置範例](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md#3-為獨立網站建置同一版本的前端與-bff)
   和[映像目錄表](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/README.md#deployment-components)，
   對同一個 revision 以 `docker buildx build --builder NAME --no-cache` 做獨立核對。
   使用專用標籤。OpenSearch 的 build args 可從本次 `prepare-index` 的
   `compose_file` 取得。OpenSearch 服務和密碼雜湊 helper 的 context 使用
   `deploy/docker/opensearch/`。獨立建置的標籤與 image ID 作為冷建置證據，部署
   繼續由產品 CLI 封存並核對 runtime 的映像身分。

   ```sh
   python3 scripts/depositarai.py --config "$product_config" build-images
   ```

2. 依[模型手冊](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-models)
   執行 `fetch`，以固定 manifest 依摘要下載 API 與 embedding 模型。接著以 `copy`
   及 `verify` 準備 API 快取，並取得固定版本的 reranker。純私有網站的產品 API key
   由 `prepare-secrets` 產生，catalog 的安全素材由 `prepare-index` 準備。公眾入口的
   TLS 憑證要在有配置該入口時依[首次啟用公眾入口](#first-native-public-entry)取得。
3. <a id="first-catalog-sync"></a>於允許下載的時段單獨執行 `sync`。線上同步最多每秒向 CKAN 發出兩個請求；
   預留停止及收尾時間，避開同站的[每日 catalog 更新](#catalog-daily-refresh)。若有硬性
   UTC 截止時間，用外部程序時限在截止前停止 `sync`。向量的 `--wall-seconds` 不限制
   metadata 下載。若中斷留下 `started` 收據，保留它並依
   [故障診斷](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#故障診斷與人工停用)
   處置。完成後記錄 snapshot hash、筆數、觀測時間和下載用量的量測方式。

   有截止時間時，先將 `sync_stop_utc` 設為預留收尾時間後的 UTC 停止點。
   例如要在 20:00 前停止所有請求，可把同一天的停止點設為 19:59:45 UTC。
   沒有截止時間時可略過此變數。以下範例使用 GNU `date` 與 `timeout`。
   等待停止及確認程序結束的時間也計在窗口內。

   ```sh
   (
     if [ -n "${sync_stop_utc:-}" ]; then
       stop_epoch=$(date -u -d "$sync_stop_utc" +%s) || exit 1
       now_epoch=$(date -u +%s) || exit 1
       remaining=$((stop_epoch - now_epoch))
       if [ "$remaining" -le 0 ]; then
         printf '%s\n' 'CKAN sync stop time has passed. Reschedule the sync.' >&2
         exit 1
       fi
       timeout --kill-after=5s "${remaining}s" \
         python3 scripts/depositarai.py --config "$product_config" sync
     else
       python3 scripts/depositarai.py --config "$product_config" sync
     fi
   )
   ```

4. 以成功的同步結果繼續下列步驟。它們從本次 state 讀取候選及收據，無須再次連線
   CKAN。新 `state_root` 並不保證 Docker project 隔離。在共用 daemon 上，根據
   `prepare-index` 輸出的 `project` 和 `compose_file` 核對 project、網路與索引
   volume。可用 `docker ps -a` 和 `docker network ls` 的 Compose project label
   篩選，以及以該 Compose 的 `volumes` 名稱檢查 `docker volume ls`。若任一名稱
   已由別次部署使用，應停止並安排隔離的 daemon，再繼續 catalog 啟動。

   先將 `catalog_plan` 設為新的私有收據路徑。以下用 `mktemp` 建立該檔案；
   也可以指定自己的私有路徑以便留存。

   ```sh
   umask 077
   catalog_plan=$(mktemp)
   python3 scripts/depositarai.py --config "$product_config" prepare-index \
     > "$catalog_plan"
   ```

   確認 project 與 volume 後，從收據的
   `compose_file` 讀出 `services["ollama-embedding"].image`。保留完整的
   digest-qualified reference，並從官方 registry `docker pull` 該 reference。
   `start-inference` 也要求本機已有產品固定的 Ollama 映像。

   ```sh
   python3 scripts/depositarai.py --config "$product_config" build-catalog-images
   python3 scripts/depositarai.py --config "$product_config" start-index
   python3 scripts/depositarai.py --config "$product_config" build-vectors
   ```

   Catalog 的 EmbeddingGemma 2 在 CPU 執行。共用主機可用
   `build-vectors --max-passes 2 --wall-seconds 4800` 分段執行，在各次開始前重新
   核對主機窗口。只有乾淨的 checkpoint 可以用同一來源、設定與候選續跑。
   若回報逾時並留下 quarantine，保留該次 state 和收據，依
   [向量失敗處理](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/VECTOR_PASSES.md)
   核對。隔離重建時，新的 catalog project 與 volume 必須先檢查同名資源。
   向量建置持有產品鎖，同一 state 的 `status` 可能回報 `product_operation_busy`。
   等本次命令結束後再核對結果。GPU 推論需另外協調四張卡的使用權與切換窗口；
   未取得窗口時先保留 CPU 準備結果。
5. 執行 `prepare-secrets` 與 `doctor --deep`。保留各檢查結果並處理 `blocked` 項目。

   ```sh
   python3 scripts/depositarai.py --config "$product_config" prepare-secrets
   python3 scripts/depositarai.py --config "$product_config" doctor --deep
   ```

<a id="first-private-activation"></a>

### 分段啟用服務

已有上一個演練版本的 catalog 時，先依[配方相容規則](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#只改程式時沿用已-staged-的-catalog)
核對來源。`build-images` 回報 `product_release_candidate_source_changed` 時，
依前一節建置 CPU catalog。手上有身分相符的 JSONL 或 gzip 快照時，可用
`sync --snapshot` 離線建置 metadata。另行保留原先的公開性觀測時間，離線匯入
不會再查詢 CKAN。若同一設定下僅更新應用來源，且 `build-images` 的
`catalog_compatibility` 核對通過，沿用原 slot 及已準備的查詢權限。

完成映像、模型和 catalog 準備後，先核對 `doctor --deep` 與 `status`。首次啟用
可在 GPU 窗口前執行 `prepare-query`，確認新 catalog 已具備查詢權限及投影。這一步會
寫入 catalog，因此要確認目標 slot 專屬本次操作且無 release client。
`preflight-update` 的對象是已有現役 release 的停機更新，首次啟用請走以下分段流程。

```sh
python3 scripts/depositarai.py --config "$product_config" prepare-query
```

開始前，確認四張指定 GPU、私有 gateway 的 loopback port，以及 gateway、
catalog 和設定中的 `session_project` 所需的 Docker 資源。
以[前一節的 Compose project 核對方式](#first-build-from-source)檢查同名容器及網路。
若有其他部署的同名資源，請由管理者安排隔離環境或協調專用窗口。

首次 `start-inference` 還會核對整台主機執行中的容器、掛載與 GPU 程序。
不同的 Compose project 和已釋放的 GPU 仍須通過這一關。安排共用主機的窗口前，
請由管理者一起核對這些資源：

- **主機 TLS origin**的私有掛載由同一產品 state 的 origin 封存授權。另一個
  state 啟動推論時，請依[主機代理的維護流程](#rotate-office-edge-tls)安排暫停與還原。
  APISIX 等入口元件依[入口維護順序](#stop-native-public-entry)處理 gateway 的網路依賴。
- **現役 release 與推論**有自己的 runtime 收據。首次啟動無法從設定列出另一套
  產品的 GPU 容器或 trace 掛載來認領。窗口須先依各自的停機流程解除這些資源。
- **CPU embedding** 的唯讀模型 volume 也要符合目前配置的 `model_volume`
  和該角色的子路徑。若其他 catalog 或 release 使用不相容的掛載，安排停止其
  容器並保留索引與模型資料，或依[模型 volume 準備](#local-model-volume)核對相容素材。
  其他需要主機 namespace、裝置或特權的容器也須納入同一清冊。

若同主機演練選擇已發布的共用模型 volume，從演練自己的模型樹核對完整摘要，
再核對 volume 身分與內容封存。產品讀取既有 volume 的准入會短暫啟動唯讀 helper。
需準備新 catalog 時，以新 state、已驗證的快照及不用到既有索引 volume 的
catalog revision 建立 slot。新 state 本身不會變更同一 bundle 與 revision 算出的
Docker 名稱。新主機可獨立建置模型素材，選用自己的路徑式設定或模型 volume。

先處理不相容的資源，再在窗口中啟動。若需要保留這些工作負載，安排可獨立維護的
主機，使用相容的 Docker runtime，並確認 NVIDIA inventory 與設定中的四張 GPU 相符。
遇到 `inference_gpu_ownership_blocked`
時，保留私有診斷並核對整份主機快照，以便發現第一個拒絕之後的其他問題。

啟動之前先完成 [Compose 保存期限預檢](#compose-retention-gate)，並在對外轉送前
核對新容器的 log driver 與 Redis readiness。

```sh
python3 scripts/depositarai.py --config "$product_config" start-inference
python3 scripts/depositarai.py --config "$product_config" start-release
python3 scripts/depositarai.py --config "$product_config" prepare-gateway
python3 scripts/depositarai.py --config "$product_config" activate-gateway
```

瀏覽器驗收依[連線與試用](#private-website-access)。記錄每個啟動命令的耗時，
並從瀏覽器送出第一個搜尋時計到頁面顯示結果。命令內的暖機搜尋可另記於啟動耗時。
自動驗收可檢查瀏覽器回應的 `result.status`、`result.search.cards` 與實際顯示的卡片。
排序服務由啟動命令的內建搜尋探針核對，瀏覽器回應使用網站對外的欄位。

需要結束隔離演練時，依[停止命令](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#停止命令)
先拆除 gateway，再依本次啟動紀錄停止 release 和 inference。
`stop-catalog` 只接受已解除候選及 release 引用的 slot，並保留索引 volume 和收據。
停止 gateway 與 release 也會保留 `session_project` 的容器和網路，以便更新與回退。
若驗收要求清除所有容器與網路，演練前須安排能整體退役的隔離 daemon，或由維護者
先核准逐一確認歸屬的清除流程。保留每個專案的容器與網路 ID 供拆除時核對。

<a id="up-private"></a>

### 在已準備的主機上一併啟用

執行前完成 [Compose 保存期限預檢](#compose-retention-gate)。命令會啟用私有
gateway，先限制入口至維護端，核對 log driver 及 Redis 後再開放試用。

```sh
python3 scripts/depositarai.py --config "$product_config" up-private
```

命令在同一設定、固定 clean Git 版本與 product lock 下，先執行 `stage-catalog`，
再串接映像建置、API key、推論服務、查詢權限、私有 release、gateway 準備與啟用。
最後通過網站入口驗收後，才回報 `gateway_active`。

已有啟用紀錄、gateway 目錄或不確定的啟用狀態時，命令會在同步資料前拒絕。
若已用細項 CLI 準備應用映像、API key、推論、查詢或 release，也改由細項命令
診斷及完成；`up-private` 不接管已開始的服務準備流程。
任何一步失敗就停止，保留狀態供調查，不自動修復或回退。這是首次私有啟用入口；
既有網站的更新與回退見下一節，公眾訪客入口須另行管理。

若輸出 `status=checkpoint` 且退出碼為2，表示向量預算用完；本輪不繼續建置應用
映像、啟動 GPU 或啟用網站。保持同一來源、設定與 candidate，以 `build-vectors`
直接續跑，完成後依分段流程繼續。重新執行 `up-private` 會先同步 metadata，
範本的 TTL 為0，可能下載新的資料；要重新 staging 同一輸入，使用原本已保留且
身分相符的 `--snapshot`。詳見下方的故障處理。
先前只完成資料準備而尚未啟用網站時，相容且完整的 catalog 可核對後重用，
不必重建向量。

使用已下載快照時，將 `catalog_snapshot` 設為核對過的快照路徑。

```sh
python3 scripts/depositarai.py --config "$product_config" up-private \
  --snapshot "$catalog_snapshot"
```

這會離線重新驗證、建置 metadata，不使用 TTL cache，也不確認來源網站目前是否
仍公開。`--force` 只略過同步的 TTL；`--max-passes` 與 `--wall-seconds` 限制向量
階段，不是整個啟用流程的時限。`--catalog-revision` 可指定資料配方相容的原始
catalog 版本；它不略過相容性或收據檢查。

逐步的 `stage-catalog`、`build-images`、`prepare-secrets`、`start-inference`、
`prepare-query`、`start-release`、`prepare-gateway` 與 `activate-gateway` 仍可用於
診斷及明確的分段操作，參數與前置條件見
[產品 CLI 參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md)。

<a id="release-upgrade-and-rollback"></a>

## 更新到新版本與回退

快速切換只適用於同一代、已驗證相容的版本之間。相容性未確認或已知不相容時，
依[相容邊界與停機回退](#rollback-with-downtime)選擇操作順序。
快速切換與熱回退的兩個版本都須包含以工作階段世代隔離查詢快取的修正。
首次導入這項修正時，使用停機順序建立新的切換基線。

<a id="legacy-dual-host-state"></a>

更新時若回報 `legacy_dual_host_state`，請保留原收據與 `legacy_state_file` 指出的
檔案。這個欄位顯示 state 目錄中的檔名，或以 `--bootstrap` 指向採納時指定的檔案。
請由維護者查核舊交易已結束、檔案已無現役依賴後，再把它連同原始收據移到私有的
`retired/` 封存位置。

只改 API、BFF 或前端時，新版本沿用已 staged 的 catalog、查詢權限與推論服務，
不必重跑 `stage-catalog`、`prepare-query` 或 `start-inference`。新版本在舊版本
旁邊啟動、準備好自己的入口設定並通過驗收後，才把網站切過去；網站只在
`switch-gateway` 換 gateway 的幾秒內中斷。舊版本繼續執行，可在相容的設定下切回。
在新版本的 clean checkout 中依序執行：

```sh

cli build-images
cli start-release
cli prepare-gateway
```

接著在產品主機執行 `cli switch-gateway`。使用辦公室 VM 的站點須由 VM 執行
[保留 listener 的快速切換](#office-vm-hot-switch)。

- `start-release` 讀取目前路由中的舊版本自己的封存紀錄，兩個版本的 API 一起核對；
  舊版本、gateway 與其啟用時的紀錄須完全不變，新版本只登記自己的網路。兩者須共用
  推論服務，否則回報 `release_peer_inference_not_shared`。catalog 可以不同：新版本
  使用新的 catalog slot 時，舊版本的 catalog 依它自己的封存紀錄核對；這個版本無法
  核對時回報 `release_peer_catalog_unverified`，與紀錄不符時回報
  `release_peer_catalog_changed`。新版本改了 release 或 gateway 的容器設定時回報
  `release_peer_profile_incompatible`。這些情況改用下方的停機順序。
- `prepare-gateway` 把新版本的入口設定寫到 `gateway-standby/`，不碰正在路由的
  `gateway/`。
- `switch-gateway` 先在舊版本仍服務時核對 catalog、映像、兩個版本與現有 gateway，
  然後讓舊 gateway 最多排空 2 秒，時間到時仍未完成的請求會中斷，使用者需要重送。
  接著啟動新版本的 gateway、重新載入路由並跑一次搜尋驗收，最後改寫 `active.json`。
  中斷從開始停止舊 gateway 到載入新路由為止，包含排空、移除與啟動。
  輸出的 `phase_timings` 以
  `gateway_outage` 記錄總時間，`gateway_outage_stop`、`_exchange`、`_start`、
  `_ready`、`_proof`、`_route` 記錄各段，各段內容見
  [切換 gateway](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#切換-gateway)。
  `switch-gateway` 保留共用網路，native 公開入口可維持啟用。失敗時，輸出的
  `failed_step` 與 `failed_check` 分別指出子步驟與檢查項目。
  切換或反向切換完成後，從辦公室連線執行[入口瀏覽器驗收](#office-entry-smoke)。

- 新版本啟動與驗收期間，舊版本的搜尋與新版本的驗收共用模型，回應會暫時變慢。
- 回退期間以並行部署的反向切換為主要回退方式。待命 release 和它使用的 catalog
  slot 都須持續執行。從支援兩種 catalog 配方的新版 clean checkout，用相容的
  產品設定執行 `cli switch-gateway`。辦公室 VM 使用[同一個 VM 檢查](#office-vm-hot-switch)。
  checkout 的 Git 歷史須包含待命 release 的 commit。
  指令依待命版本的封存紀錄核對映像、catalog lease、查詢證明和 gateway 綁定，
  支援切回 Fess 建置的 `time-format-v8` slot。完成後可用同一命令再切回新版。
  切換中斷時，在同一 checkout 執行 `cli switch-gateway --abort` 恢復原路由，
  或用 `--resume` 完成原切換。
- 舊版本還在待命時，不能再啟動第三個版本（`release_peer_standby_recorded`）；
  先[結束回退期](#end-release-rollback)。
- 第一次更新到支援切換的版本時，gateway 的健康檢查設定改變，`start-release` 會回報
  `release_peer_profile_incompatible`；這次改用停機順序。舊版本沒有
  `switch-gateway` 時，回退也用停機順序。

首次更換 Fess 與直接建置配方時，依[停機更新版本](#release-downtime-upgrade)
安排維護，保留原始 checkout、設定、封存與仍執行的舊 catalog。上述快速回退
適用於兩個 release 都仍在運行、已就緒且入口契約相容的窗口。

切換或回退驗收成功後，依[切換版本後更新單元](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md#切換版本後更新單元)
更新每日 refresh。

<a id="office-vm-hot-switch"></a>

### 保留辦公室 VM listener 的快速切換

正向、反向及 `--resume`／`--abort` 均從 VM 的新版 checkout 執行下列指令。
`switch_steps` 是產品主機腳本，須在相容的 checkout 用對應設定執行 `cli switch-gateway`。

```sh
python3 scripts/edge_tls.py vm-switch-gateway --vm-dir "${EDGE_TLS_VM_DIR:?}" \
  -- ssh "$product_host" bash -se < "${switch_steps:?}"
```

VM 在主機命令前後核對綁定此世代目錄的同一個運行中 listener。有效 `LogConfig` 須為
`local`、`max-size=10m` 和 `max-file=3`。核對失敗時回傳非零狀態，並指出
`vm_listener_unverified`、`vm_listener_logging_policy_invalid` 或 `vm_listener_changed`。

<a id="failed-release-cleanup"></a>

### 暖機或驗收失敗後清理

`start-release` 在新建且尚未路由的 release 暖機或驗收失敗時，先寫入失敗收據並釋放
產品鎖，再執行一次 `stop-release` 清理該 slot。成功清理後可直接重跑 `start-release`。
`stop-release` 持鎖核對原 lease 的 API 容器 ID，保護同名重建的 release。
清理保留共用模型與正在服務的 release，並回報原本的啟動錯誤。
清理中按下 Ctrl-C 時，stderr 會多一行 `cleanup: interrupted`，結束碼為 `130`，
並保留當時已寫入的操作收據。其他啟動錯誤的結束碼為 `1`。

除錯時可用 `cli start-release --keep-failed-release` 保留該 slot 的資源。
如果 stderr 的 `cleanup` 欄位回報 `stop_release_refused:<code>`，依該代碼排除原因，
並依[失敗診斷步驟](#diagnose-operation-failure)核對 slot 與操作收據。確認該 slot 未路由、
可以停用後，從 clean checkout 執行 `cli stop-release --release "$release_slot"`。
若原因為 `teardown_release_identity_changed`，先核對該 slot 目前的 lease 與容器身分。
若清理因磁碟已滿或程序被終止而中斷，依[停止 release 中斷後復原](#recover-interrupted-release-stop)操作。

<a id="end-release-rollback"></a>

### 結束回退期

確定不再回退後，在新版本執行
`cli stop-release --release OLD_RELEASE_SLOT --end-rollback` 停止舊版本。
`stop-release` 對仍可切回的版本要求 `--end-rollback`，否則回報
`teardown_release_previous`。
依[資料退役流程](#source-data-expiry)在同一窗口刪除已停用且無掛載的請求資料
volumes。現役仍共用的 Redis 和其保存排程須持續運行。

<a id="recover-interrupted-release-stop"></a>

### 停止 release 中斷後復原

先暫停會修改同一份 state 的排程及操作，確認當次 stop 程序已結束。若磁碟已滿，
先恢復 `state_root` 與 Docker 儲存的可用空間及 inode。從執行 stop 的 clean checkout
用同一份 `product_config` 執行 `cli status`，核對 `operations`、`recovery_reasons`
與路由。將 `state_root` 設為此設定的產品狀態目錄，`release_slot` 設為當次
`--release` 的值。用 `active.json`、
`gateway/intent.json` 和實際路由確認該 slot 未路由，並確認沒有待收尾的 switch。

用 `docker ps -a --no-trunc` 和 `docker network ls --no-trunc` 各加上
`--filter "label=com.docker.compose.project=depositar-ai-$release_slot"`，核對當次
project 的容器與網路。凡 slot 已移入封存的情況，兩個命令都應成功且清單為空。
如果 slot 已重建、仍在服務、同時存在於兩處，或無法將檔案與收據對應到此次停止，
保留現場交由維護者處理。所有路徑均相對於該站的 `state_root`。

#### 建立封存項目或移動 slot 時空間不足

1. `stop-release` 回報 `teardown_failed`，slot 還在 `releases/SLOT/`，Docker 資源
   已移除。`retired/NNNN-release/` 可能為空且沒有 `retired.json`，也可能尚未建立。
   若留下空項目，預檢回報 `update_preflight_retirement`。連失敗收據也寫不下時，
   CLI 可能回報 `error_type=OSError`，且預檢先被 `started` 收據擋下。
2. 有空項目時，依下文復原它。若沒有項目，略過封存搬移。若 `status` 仍列出
   `started`，先依下文結束該收據。用原命令重試
   `cli stop-release --release "$release_slot"`，原本有 `--end-rollback` 時保留。
3. 確認輸出 `release_stopped`、slot 已移入帶 `retired.json` 的封存，再做下方預檢。

#### 發布封存 seal 時空間不足

1. `stop-release` 回報 `teardown_failed`，`releases/SLOT/` 已移入
   `retired/NNNN-release/SLOT/`，但該項目缺少 `retired.json`。若收據已結束，
   重試 stop 會回報 `teardown_release_unknown`，預檢回報 `update_preflight_retirement`。
   若收據還是 `started`，預檢先回報 `product_operation_recovery_required`。
2. 依下文將該項目中已移出的檔案移回原位，並結束尚為 `started` 的收據。
   用原命令及參數重試 stop，讓它重新封存。
3. 確認輸出 `release_stopped`、新項目有 `retired.json`，再做下方預檢。

#### 寫入 stop 結果收據時空間不足

1. CLI 回報 `code=product_operation_failed`、`error_type=OSError`。
   slot 與 `retired.json` 都已封存，但 `status` 仍列出 `stop-release` 的
   `started` 收據與 `operation_incomplete`。stop 和預檢會回報
   `product_operation_recovery_required`，`recover-runtime` 則回報
   `runtime_recovery_operation_started`。
2. 核對 `retired/NNNN-release/retired.json` 為 schema 1、`kind=release`、
   `removed.project` 符合此 slot，且只有一個硬連結。依下文只結束收據。
3. 確認沒有此 stop 的 `started`，原封存仍可讀，再做下方預檢。

#### 移除容器後或同步 seal 前後遭 SIGKILL

1. 被終止的程序沒有機會回報 CLI 錯誤。下一次 `status` 列出
   `started` 與 `operation_incomplete`，stop、預檢及 `recover-runtime`
   會出現上一段的拒絕碼。若切在容器移除後，可能還有部分容器、網路和原位 slot。
   若切在 seal 發布前後，slot 可能已移走，並留下 `.record-<32 位十六進位>`。
2. slot 仍在原位且無封存項目時，只結束收據，再重試原 stop 命令。封存未完成時，
   先復原該項目並結束收據，再重試原命令。若 `retired.json` 已發布，依上一段
   核對完整封存，再只結束收據。若 seal 與暫存檔仍是同 inode 的兩個硬連結，
   依下文復原該未完成項目。
3. 確認原位 slot 已移走，封存可讀且沒有 `started`，再做下方預檢。

#### 移動 slot 時 lease 被置換

1. stop 可能已回報 `release_stopped`，`status` 顯示該 stop 為 `staged`。
   檢查 `retired/NNNN-release/SLOT/lease.json`。若有完整的 `complete.json`，
   算出 lease 的摘要，與其 `lease_sha256` 比對。也可將 `lease.json` 的
   `api_container_id` 與此次 stop 前保存的 API 容器 ID 比對。

   ```sh
   python3 -c 'import json, sys; from search.operations.catalog.client_lease import lease_digest; print(lease_digest(json.load(sys.stdin)))' \
     < "$state_root/retired/$archive_name/$release_slot/lease.json"
   ```

   置換後的 lease 仍可能通過退役預檢，因為該檢查只核對封存的 seal。
2. 確認原位 slot 已不存在、該 project 的容器及網路清單皆空，且現役路由仍指向
   原來的其他 release。保留封存，在私有事件紀錄註記該份 lease 身分不可靠。
   若需要再次部署該版本，從其 clean checkout 依正常流程執行 `start-release`，
   由啟動流程產生新 lease。
3. 核對後執行下方預檢。以退役封存保留觀察結果，後續啟動以新 lease 為準。

#### 復原未完成封存或結束 stop 收據

在產品 checkout 根目錄執行下面的命令。`archive_name` 設為本次 stop 的
`NNNN-release` 目錄名。選取前先核對它是該次中斷留下的項目，且只有原位或歸檔
其中一份未重建的 slot；`compose.json` 的 `name` 須等於該 project。若封存
有 `release-candidate.json` 或 `gateway-standby/intent.json`，核對其
`project` 或 `release_project` 也等於該 project。核對來源與目的都在同一可寫
檔案系統，目錄為操作者擁有的真實 `0700` 目錄，紀錄是 `0600` 普通檔案。
只結束收據且 seal 已發布時，先用原封存名稱執行
`sync -f -- "$state_root/retired/$archive_name"`。同步成功或沒有封存項目時，
將 `archive_name` 設為 `-`。

命令持有產品鎖，先把可辨認的檔案移回原路徑以供 stop 重試，再把未完成項目與
殘留暫存檔移到 `state_root/.release-stop-recovery-*/` 保留。最後把唯一且與
此 checkout 相符的 `started` stop 收據原子改記為失敗。若命令中斷，重新核對路徑
及收據。原封存項目已移入保留目錄時，改用 `archive_name=-` 結束收據。

```sh
python3 - "$product_config" "$release_slot" "$archive_name" <<'PY'
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from search.operations.config import load_config
from search.operations.deployment.gateway import bindings
from search.operations.deployment.release.controller import SLOT
from search.operations.shared.private_io import open_directory, read_file
from search.operations.shared.source_identity import require_clean_revision
from search.operations.state import MAX_BYTES, close_interrupted, locked_state, started_receipts


def record(directory, name):
    fd = open_directory(directory)
    try:
        return json.loads(read_file(fd, name, mode=0o600, max_bytes=MAX_BYTES))
    finally:
        os.close(fd)


def sync_directories(*paths):
    for path in paths:
        fd = open_directory(path)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


config_path, slot, name = sys.argv[1:]
if not SLOT.fullmatch(slot) or (name != "-" and not re.fullmatch(r"[0-9]{4}-release", name)):
    raise SystemExit("Check the release slot and retirement entry names.")
revision = require_clean_revision(Path.cwd())
config = load_config(Path(config_path), inspect_models=False, inspect_tls=False)
with locked_state(config, inspect_models=False) as store:
    project = "depositar-ai-" + slot
    if (os.path.lexists(store.root / bindings.JOURNAL)
            or project in bindings.routed_release_projects(store)):
        raise SystemExit("Resolve routing before repairing the stop.")
    pending = started_receipts(store)
    for value in pending.values():
        if len(pending) != 1 or value["operation"] != "stop-release" or value["source_revision"] != revision:
            raise SystemExit("Check the started operation and source revision.")
    if name != "-":
        entry = store.root / "retired" / name
        targets = {
            "gateway-standby": store.root / "gateway-standby",
            "release-candidate.json": store.root / "release-candidate.json",
            slot: store.root / "releases" / slot,
        }
        entries = set(os.listdir(entry))
        temporaries = {item for item in entries if re.fullmatch(r"\.record-[0-9a-f]{32}", item)}
        if "retired.json" in entries:
            seal = entry / "retired.json"
            if (len(temporaries) != 1 or seal.lstat().st_nlink != 2
                    or not seal.samefile(entry / next(iter(temporaries)))):
                raise SystemExit("Preserve the seal and check the archive.")
        if entries - targets.keys() - temporaries - {"retired.json"}:
            raise SystemExit("Preserve unexpected archive contents.")
        for item, target in targets.items():
            if item in entries and os.path.lexists(target):
                raise SystemExit("Preserve both copies and check their identities.")
        slot_path = entry / slot if slot in entries else targets[slot]
        if record(slot_path, "compose.json")["name"] != project:
            raise SystemExit("Check the slot project.")
        candidate, standby = "release-candidate.json", "gateway-standby"
        if candidate in entries and record(entry, candidate)["project"] != project:
            raise SystemExit("Check the archived release candidate.")
        if standby in entries and record(entry / standby, "intent.json")["release_project"] != project:
            raise SystemExit("Check the archived standby binding.")
        for item, target in targets.items():
            if item in entries:
                os.rename(entry / item, target)
        sync_directories(entry, store.root / "releases", store.root)
        evidence = Path(tempfile.mkdtemp(prefix=".release-stop-recovery-", dir=store.root))
        os.rename(entry, evidence / name)
        sync_directories(entry.parent, evidence, store.root)
    for receipt, value in pending.items():
        close_interrupted(store, receipt, value)
PY
```

復原後用與原計畫相同的來源與設定執行 `cli preflight-update`，確認
`status=passed`，且 `checks.site_lock.status` 和 `checks.retirement.status`
都為 `passed`。停止失敗的歷史收據仍可能使 `status` 列出 `operation_failed`。
若 gateway 已在停機更新中移除，依[停機更新順序](#release-downtime-upgrade)繼續
啟用或依[停機回退](#rollback-with-downtime)恢復路由，再從有路由的狀態執行預檢。
`recover-runtime` 可在主機重啟後驗證仍有完整紀錄的現役 runtime。
它會拒絕尚為 `started` 的 stop，封存須先照本節處理。

### 跨版本接續搜尋對話

第一次從記憶體 session 更新到共用 Redis 時，依下方停機順序切換。這次
`start-release` 通過初次 GPU ownership 檢查後，會在啟動新 BFF 前建立 session
Redis 並等它健康。停機升級已有 session Redis 時，這一步會驗證並視需要啟動原容器。
在舊版本旁邊啟動時，`start-release` 會核對共用的 Redis 已健康，並沿用該容器。
GPU ownership 快照會檢查執行中的 Redis 及 Compose 封存的 session store 唯讀 bind。
舊版記憶體中的對話須重新開始。
選擇同樣支援共用 Redis 且使用相容 session schema 的版本作為後續回退基線。

之後只要兩版使用同一個 `state_root`，同一頁可在切換、回退或停機順序升級後，
沿用尚未到期的 token 和最後提交的條件。TTL 自建立起算 30 分鐘，每個 session
最多 20 輪。瀏覽器重整會開啟空白頁面；需要保留對話時請保持原頁，
待網站恢復後再送下一輪。

使用站台操作手冊列出的回退版本，並核對 release、catalog 與 `status` 相符。
切換前確認現役與回退版本的網頁都能讀取精簡的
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

`stop-release` 和 `stop-gateway` 都會保留 Redis。升級和回退期間請保留
`state_root/sessions/`。主機重啟後 Docker 會重啟原本執行中的 Redis，並自磁碟載入
尚未到期的 session。從現役版本執行 `recover-runtime`，會先驗證 Redis 並啟動
已停止的原容器，再驗收網站。停機升級時，移除路由且停止舊 BFF 後，可用
`recover-runtime` 單獨恢復原 Redis，也可繼續 `start-release`，讓它等 Redis
健康後再啟動新 BFF。若 AOF 資料缺失或權限不符，先由維護者核對原資料。
參閱[產品層搜尋對話儲存](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#產品層搜尋對話儲存)。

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

Compose 部署移除前，仍以私有產品設定的 `trace_directory` 指定紀錄目錄，並先完成
[Compose 保存期限預檢](#compose-retention-gate)；k3s 改由上述 `trace.directory` 設定。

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

<a id="gateway-outage-order"></a>

<a id="release-downtime-sequence"></a>

### 停機順序

<a id="pre-downtime-checks"></a>

#### 停機前確認是否放行

進入維護模式或停止現役服務前，逐項確認。任一項未通過時，維持現役服務，
排除問題後重跑適用的預檢。

- 已確認現役與目標的 checkout、設定、catalog、release 和推論 slot，並備妥
  回退所用的來源、入口封存及設定。
- 同一 state root 通過 `preflight-update`。跨 state root 更換模型時，
  通過 `preflight-model-cutover`。確認 refresh 已結束，並暫停並行的更新與路由操作。
- 依[持久化用量](#persistent-usage)盤點主機上所有產品模型 volume（含 staging），
  加上目標尚未備妥的模型所需空間，確認合計在 `doctor` 的 64 GiB 預算內。
- 確認預檢已放行 GPU 擁有權。若有外部容器持有 GPU 或掛載模型 volume，
  由管理者依容器清單確認 Compose 專案、服務及掛載來源，處理後再重跑預檢。
- 有辦公室入口時，先確認驗收端可解析入口名稱、信任 HTTPS 憑證，
  並已準備 Chromium、本機暫存及私有存證目錄。恢復轉送後執行
  [入口瀏覽器驗收](#office-entry-smoke)。
- 首次啟用或更新保存設定前，先完成 [Compose 保存期限預檢](#compose-retention-gate)。
  重建後保持入口隔離，直到新 log driver、Redis readiness 及已配置的 trace timer 通過。

<a id="rollback-with-downtime"></a>

#### 跨不相容邊界回退

未包含工作階段世代快取隔離修正的版本只能透過停機順序啟用。準備熱回退時，
請核對目標版本的發行來源是否包含這項修正。

在寫入操作收據前，`switch-gateway` 在產品鎖內比對現役與待命 release 的封存設定。
檢查涵蓋 gateway 的共用網路、網路連接方式、對外連接埠與掛載、native 公開入口
世代與 BFF 的公開來源及金鑰掛載，以及搜尋紀錄、共用 session 和模型儲存設定。
這些項目有差異時，指令回報 `gateway_switch_incompatible_boundary`，請依下方停機
順序切換或回退。首次啟用或移除 native 公開入口也走停機順序。

辦公室 mTLS 啟用時，兩版封存與目前入口設定須指向同一個專用 bridge，且主機
origin 的封存、執行中的容器及網路須相符。已支援辦公室 mTLS 的舊版封存若與
目前入口的 native 設定相符，可以從入口設定取得專用 bridge。無法確認相容時，
請在維護窗口建立相容基線。回退到 mTLS 首次導入前的版本時，
依[辦公室入口回退流程](#rollback-office-edge-tls)。

已配置 native 公開入口時，指令在開收據前也會核對運行中的 APISIX 和待命 BFF
是否使用現行公開入口金鑰。若回報 `gateway_activation_public_contract_changed`，
先恢復相容的入口設定或重新載入金鑰。映像、catalog 與容器權威仍要在開收據後、
排空舊 gateway 前通過完整核對。

準備回退時，保留目標版本的乾淨 checkout、產品設定與入口封存。快速回退的基線須
能從推論 slot 的原始建置核對映像，即使最新映像候選已屬於另一個 release，
也能重驗原始建置。

依[停機更新](#release-downtime-upgrade)的順序，以保留的舊 checkout、設定及
catalog 作為目標，使用現役設定停止現役服務。已驗證的舊 catalog、session
與模型資料保留。較舊的 checkout 缺少預檢入口時，沿用該節的
`--target-source` 與 `--target-config` 用法。恢復該版本的私有網站後，再依
[公開入口恢復步驟](#restore-native-public-entry)恢復 HTTPS。

<a id="更新到條件投影-v8"></a>
<a id="stage-catalog-for-release"></a>

#### 更新 catalog 或重建條件投影

在現役版本繼續服務時，用目標版本的 clean checkout 和對應產品設定準備 catalog。
需要原樣沿用現役檔案摘要時，將 `catalog_snapshot` 設為現役 bundle 內的
`source.jsonl.gz` 路徑，沿用已核對的同一份 metadata：

```sh
cli stage-catalog --snapshot "$catalog_snapshot" --carry-active-profiles
```

`--carry-active-profiles` 只適用於 `stage-catalog`。它從現役 release 的 catalog
取已封存的摘要與抽取證明，要求所有摘要的來源身分及鍵集合保持一致；有摘要
無法沿用就拒絕發布候選，保留原路由。此選項與 `--profile-file`、`--profile-set`
互斥。要使用新 metadata 並允許不符合來源身分的摘要被捨棄，依
[每日更新規則](#catalog-daily-refresh)操作。要封入新摘要則使用明確的 profile 選取。

在 staging 結果和同步收據的 `resource_profiles` 核對 manifest、來源快照與原
artifact 的 SHA-256，並確認 `carried_count` 等於 `baseline_count`、
`discarded_count` 為零。只有 `stage-catalog` 回報 `checkpoint` 時才需執行
`cli build-vectors` 續跑，直到回報 `vectors-complete`。

```sh
cli prepare-query
```

確認 `query-ready`，並核對投影（現行為 `time-format-v8`）與目標 API、BFF
的相容性。保留現役 checkout、設定、catalog slot 與映像供回退。
依[旁啟切換](#release-upgrade-and-rollback)或[停機更新](#release-downtime-upgrade)
啟用新版本。

<a id="embedding-model-cutover"></a>

#### 更新 catalog 的 embedding 模型

保留兩套 checkout、產品設定、模型 volume、catalog slot 與原始收據。
新配置使用獨立的 `state_root` 和已核對的
[本機 EmbeddingGemma 2 快取](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-ollama-model-files)。
每個模型 volume 的名稱綁定內容 digest。使用固定快照及原有 profile 參數，
依[原始碼建置](#first-build-from-source)準備新 slot，並安排冷建避開每日 refresh。

**準備首次切換。** 依[第二套產品的設定方式](#second-product-state)，在首次執行會寫入 state
的命令前，為目標設定指定與現役不同的 `session_project`。
現役繼續運作時，在目標 checkout 用目標設定執行
`prepare-query`、`build-images`、`prepare-secrets`、`status` 和 `doctor --deep`。
確認目標的索引維度為 768，查詢收據、映像及模型身分均相符。
另依[分段啟用服務](#first-private-activation)核對主機的 GPU、網路與入口。
`preflight-update` 只支援同一個 `state_root`。

**停機切換或回退。** 切換時將 Granite 設為現役、Gemma 設為目標。回退時將兩套
checkout 與設定對調，從 `status` 重新核對目前路由的 catalog、release 與
inference slot。回退的目標 catalog 使用保留的 Granite slot。
`embedding_operator_source` 在兩個方向都指向提供 `preflight-model-cutover`
和 `set-catalog-embedding` 的新版 checkout。辦公室入口先依
[主機 origin 準備步驟](#deploy-office-edge-origin)，以相同材料、入口設定和傳輸參數
對目標 `state_root` 執行 `prepare-origin`，保留同一個世代識別碼。
進入維護窗口前，確認[停機前各項檢查](#pre-downtime-checks)。下列預檢必須在
`vm-downtime` 或任何入口停用命令之前執行。預檢只讀取封存和運行狀態。

```sh
product_cli() (
  cd "$1" || exit
  config=$2
  shift 2
  python3 -I -S -B scripts/depositarai.py --config "$config" "$@"
)
product_cli "$embedding_operator_source" "$current_config" preflight-model-cutover \
  --target-config "$target_config" --target-source "$target_source"
```

- `product_cutover_session_project_shared` 表示兩套設定解析為同一個 session 專案名，
  包含兩套都沿用預設值的情況。依[第二套產品的設定方式](#second-product-state)準備獨立的目標 state。
- `product_cutover_session_network_collision` 表示保留的 session 網路名稱與目標服務的
  專案名稱篩選條件重疊。依[第二套產品的設定方式](#second-product-state)準備 state，
  並選用不含 `depositar-ai-` 的 session 專案名。
- `product_cutover_runtime_project_in_use` 時用 `status` 核對現役保留的 inference 或
  release slot，從現役設定停止佔用目標專案名且已無引用的 slot，再重跑預檢。
- `product_cutover_staged_embedding_running` 時依 `status` 核對 slot，先用
  `stop-release` 清除其待命 release，再用 `set-catalog-embedding --state stopped`。
  確定無引用且不保留該 slot 時可用 `stop-catalog`。
- `product_cutover_pending_candidate` 表示候選與路由不一致。先在現役 state 完成原模型的
  refresh 和路由驗收，再依新的路由重新選定回退 slot。
- `product_cutover_target_catalog_unready` 時確認目標 checkout、產品設定和候選 slot，
  補齊建置或查詢權限，並確認 OpenSearch（舊 slot 也包含 Fess）已啟動。
- `catalog_runtime_not_healthy` 時先查明目標 OpenSearch 的健康檢查結果，等到其
  狀態為 `healthy` 再重跑預檢。
- `product_cutover_operation_started` 會以 `cutover_state` 和 `interrupted_operation`
  指出 state 與命令。用該 state 的設定執行 `status`，依
  [失敗診斷步驟](#diagnose-operation-failure)對照收據、容器和該命令的完成紀錄。
  可續跑的 `build-vectors`／`prepare-query` 用原 checkout 和設定續跑。
  `build-images`、`start-inference` 等沒有收據復原入口的命令，保留證據並由維護者
  人工釐清容器與狀態後處理收據。確認 `status` 中沒有 `started` 收據再重跑預檢。
- `product_cutover_model_volume_in_use` 時，對兩個設定的 `model_volume` 分別使用
  `docker ps --filter "volume=$model_volume"` 查出運行中的容器。核對所屬 state 和
  slot，從其設定停止切換範圍外的 workload，再重跑預檢。
- `product_cutover_edge_tls_unready` 時核對現役 origin、入口設定和目標世代。
  以相同材料和參數重新 prepare 目標，並用所屬 state 的 `stop-origin` 清除先前在
  目標留下的啟動紀錄。確認現役 origin 正常後再重跑預檢。

預檢回傳 `model_cutover_ready` 後，[停用公開入口並解除共用網路](#stop-native-public-entry)。
辦公室 VM 保持維護頁與 SSH 轉送。將預檢回傳的 `edge_tls_generation` 設為
`edge_generation`（沒有 origin 則留空），`current_root` 和 `target_root` 為
各設定的 `state_root`。以下每一步成功後才繼續。

```sh
edge_cli() (
  cd "$embedding_operator_source" || exit
  python3 -I -S -B scripts/edge_tls.py "$@"
)
product_cli "$current_source" "$current_config" stop-gateway
product_cli "$current_source" "$current_config" stop-release --release "$current_release"
# 若有待命 release，先用 stop-release 逐一停止。
product_cli "$current_source" "$current_config" stop-inference --inference "$current_inference"
product_cli "$embedding_operator_source" "$current_config" set-catalog-embedding \
  --catalog "$current_catalog" --state stopped
product_cli "$embedding_operator_source" "$target_config" set-catalog-embedding \
  --catalog "$target_catalog" --state running
if [ -n "$edge_generation" ]; then
  edge_cli stop-origin --state-root "$current_root"
  edge_cli start-origin --state-root "$target_root" --generation "$edge_generation"
fi
product_cli "$target_source" "$target_config" start-inference
product_cli "$target_source" "$target_config" start-release
product_cli "$target_source" "$target_config" prepare-gateway
product_cli "$target_source" "$target_config" activate-gateway
```

`set-catalog-embedding` 保留容器 ID、索引、模型、候選和收據。
若使用 [SSH 反向轉送](#office-edge-ssh-reverse)，恢復入口前將 `reverse.json` 的
`state_root` 改為目標並重啟、核對 `depositar-edge-tls-reverse.service`。中斷回復時，
啟動原 origin 後將轉送改回原 state 並重啟。

驗證 `status` 所示的 release 與 catalog manifest、私有搜尋和 `doctor --deep`，
再[恢復目標的公開入口](#restore-native-public-entry)並驗收瀏覽器搜尋。

**切換中斷後回復現役。** 保持維護頁，先依兩個 state 的 `status`、封存和容器
確認最後完成的步驟。清理按下表由上往下，僅執行已有紀錄或啟動痕跡的步驟。
若有中斷的 `started` 收據，先依[失敗診斷步驟](#diagnose-operation-failure)處理。
若 `start-inference` 在啟動 GPU 容器後被終止並留下 `started` 收據，該收據會擋住
`stop-inference` 和 `set-catalog-embedding`。此時需先依上述診斷核對收據和容器，
由維護者人工復原後再繼續下表。相關的中斷復原工作見
[#695](https://github.com/ThreeMonth03/depositarAI/issues/695)。

| 中斷位置 | 清理順序 |
| --- | --- |
| 入口拆除或現役 gateway 停止 | 若現役仍路由且私有驗收通過，直接恢復原入口。若 gateway 停止未完成且仍有綁定紀錄，先完成其 `stop-gateway`。 |
| 目標 gateway 準備、啟用或入口恢復 | 若已啟用目標入口，先解除公開網路。目標有 gateway 綁定或切換紀錄才執行 `stop-gateway`。 |
| 目標 release 啟動 | 對仍存在的目標 release slot 執行 `stop-release`。若啟動已自動清理，繼續下一步。 |
| 目標 inference 啟動 | 若留下目標 inference slot，執行 `stop-inference`。若在建立 slot 前失敗，直接清理 embedding。 |
| 目標 embedding 或 office origin 接手 | 若曾啟動目標 embedding，對目標 slot 執行 `set-catalog-embedding --state stopped`。若已嘗試以目標 state 啟動 origin，先由目標 state 執行 `stop-origin`。 |
| 現役 release、inference 或 embedding 停止 | 保留原候選選擇。完成已開始但未完成的現役 stop，再啟動現役服務。 |

例如目標 `start-inference` 失敗時，目標尚無 gateway 或 release，從其 inference
slot（如果已建立）開始清理。用 `set-catalog-embedding --state running` 恢復現役 slot，
以現役 state 和原世代執行 `start-origin`（若有）。用現役 checkout 和設定依序執行
`start-inference`、`start-release`、
`prepare-gateway`、`activate-gateway`，核對原 catalog manifest、私有搜尋及
`doctor --deep`，再恢復原公開入口。若已修改 refresh unit，也一併恢復。

**回退窗口主機重啟。** 先從保留 slot 的 `runtime.json` 核對專案與各容器 ID，
確認目前未路由。依序對該 slot 的 Ollama、舊版的 Fess（若有）、OpenSearch
用 `docker stop --time 30 <封存的容器 ID>` 停止仍運行的容器。其他未路由的 staged
catalog 也要停止。保留容器及收據後，從已路由 checkout 和設定執行 `recover-runtime`。
之後若要回退，先用封存 ID 啟動保留 slot 的 OpenSearch，再啟動 Fess（若有），
逐項等到健康後執行切換預檢。Ollama 在停機切換步驟才恢復。

路由驗收完成後，依[切換版本後更新單元](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md#切換版本後更新單元)
更新每日 refresh。

<a id="release-downtime-upgrade"></a>

#### 停機更新版本

- 網站仍在運作時，用目標版本完成 catalog 的準備與查詢權限，再準備映像並執行預檢。
  下方命令使用同一份產品設定。若現役與目標設定不同，`build-images` 使用目標設定；
  `preflight-update` 與 `stop-gateway --for-update` 都以 `--config` 傳現役設定並以
  `--target-config` 傳同一份目標設定。用 `--target-source` 指定與操作者 checkout
  不同的目標 checkout。`stop-release`、`stop-inference` 使用現役設定，啟動命令使用
  目標設定。跨 state root 更換模型請用[獨立切換流程](#embedding-model-cutover)。

  ```sh
  cli build-images
  cli preflight-update
  ```

  預檢持有產品與目標 catalog 操作鎖，核對新 slot 能否接手 GPU、封存映像和模型、
  目標產品與 Compose 身分、目標 catalog 的即時唯讀查詢、可用 Docker 網段、
  `retired/` 封存完整性及容量，以及可寫的產品與 Docker 儲存空間。
  GPU 檢查只承認已封存的現役推論容器與 release 掛載證明，並觀察整台主機，包含其他
  容器和程序。模型 volume 準備在持鎖時執行，唯讀探測用的 helper 移除後才取 GPU
  快照。若回報 `product_model_volume_helper_cleanup_failed`，依收據確認該次探測
  的 helper，移除並確認已不存在，再重新預檢。預檢將起訖時間與逐項結果寫入
  `state_root` 的私有 `update-preflight.json`。收到固定拒絕碼時，保持現役和公開
  入口運作，排除問題後重跑。空間門檻為產品狀態 128 MiB、Docker 512 MiB，
  同一個檔案系統須同時容納兩者。

  `preflight-update` 和 `switch-gateway` 以 stdin 逐份驗證 Compose 計畫。
  單份計畫的序列化內容上限為 256 KiB。超過上限時會在停止服務前回報
  `update_preflight_compose_too_large`。

  從 `build-images` 的 `inference_slot` 確認這次是否要更換推論服務。

  ```json
  {
    "inference_slot": {
      "planned": "inference-222222222222",
      "recorded": "inference-111111111111",
      "new_slot_required": true,
      "to_stop": "inference-111111111111"
    }
  }
  ```

  `planned` 是這個版本的 `start-inference` 會啟動或重用的 slot，`recorded` 是
  `inference-candidate.json` 記錄的目前推論服務（沒有時為 `null`）。`to_stop` 不是
  `null` 時，推論配方改變了，而舊服務仍占用 GPU：新版本不能和舊版本共用推論服務，
  不能用上面的切換更新；停機順序要加上
  `stop-inference --inference OLD_INFERENCE_SLOT`，`OLD_INFERENCE_SLOT` 就是
  `to_stop` 的值。`to_stop` 是 `null` 時省略這一步。
  更換 slot 時，預檢從目標版本的封存核對映像，並獨立檢查舊 slot 的容器、網路與
  GPU 擁有權。舊 slot 使用 schema 1 的 `started.json` 時也可依此順序退場。

  公開路由有變更時，須依[重新產生公開入口](#rerender-native-public-entry)更新入口封存。
  預檢通過後，若需要重新準備入口並沿用舊資料，先做
  [公開入口儲存預檢](#public-entry-storage-preflight)。啟用 native 公開入口的站點接著
  [進入維護並解除公開入口的共用網路](#stop-native-public-entry)，再依序執行下列命令。
  使用辦公室 VM 的站點，把停止、啟動與驗證放在同一次 `vm-downtime` 操作中。
  `stop-gateway --for-update` 只接受最近 30 分鐘內通過的收據，並核對現役指標、
  目標設定、Compose 身分與候選。它持有同一把產品鎖與目標 catalog 鎖，複查 GPU、
  網段及鎖的身分後才停止 gateway。預檢後修改目標時，重新執行預檢。

  ```sh
  cli stop-gateway --for-update
  cli stop-release --release OLD_RELEASE_SLOT
  cli stop-inference --inference OLD_INFERENCE_SLOT
  # 首次套用日誌輪替時，在此執行下方 Session Redis 停機遷移。
  cli start-inference
  cli start-release
  cli prepare-gateway
  cli activate-gateway
  ```

  <a id="session-redis-logging-migration"></a>

  首次套用輪替時，停止所有使用 Session Redis 的 release 後，暫停其他部署與回復操作。
  以產品操作帳號，用 `state_root/sessions/compose.json` 執行
  `docker compose --env-file /dev/null -f "$sessions/compose.json" down`。
  `sessions` 為上述檔案的父目錄。確認舊 Redis 容器及 session bridge 已移除，再把
  整個 `sessions/` 複製到 state root 外的私有備份，保留檔案權限。將原
  `identity.json` 移至同一私有備份區。`start-release` 只在專案無容器與網路、
  舊封存只差日誌策略且 AOF 驗證通過時，更新 Compose 並登記新 Redis。原密碼與 AOF
  留在原路徑。確認兩個 Redis 的 readiness 後再恢復流量。

  回退時同樣先停止所有 release 與入口寫入，再用現行封存移除 Session Redis 容器與
  bridge。移出目前的 `identity.json`，從備份恢復舊 `compose.json`，保留現有
  AOF 和密碼。用原 checkout 的 `start-release` 重建並登記舊策略的 Redis。
  公開配額 Redis 亦在停止後向目標入口世代傳遞資料。每個角色只啟動一個 writer。

  有公開路由變更時，在 `prepare-gateway` 前完成目標版本的入口準備。
  Gateway 啟用成功且私有網站正常後，若前面停用了 native 公開入口且目標版本仍使用它，
  [重啟公開入口、恢復 HTTPS 並驗收](#restore-native-public-entry)。路由驗收後，依
  [切換版本後更新單元](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md#切換版本後更新單元)
  更新每日 refresh。

- slot 名稱是 `state_root` 下 `releases/` 或 `inference/` 的目錄名。
- `stop-inference` 要在 `stop-release` 之後執行；舊 release 仍連著推論服務時，它回報
  `teardown_inference_clients_attached`。
- `start-inference` 在推論配方未變時直接重用現有服務。漏了 `stop-inference` 時，它
  回報 `inference_recorded_slot_holds_gpu`，輸出的 `inference_slot_to_stop` 就是要
  停止的 slot；停止後再重跑。GPU 上有不屬於任何已登記 slot 的程式時，仍回報
  `inference_gpu_ownership_blocked`，須先查明那個程式，不能用停止 slot 解決。
  即使指定 GPU 上沒有 compute PID，執行中的容器、掛載或主機快照核對也可能
  回報此碼。先保留私有失敗收據，由管理者核對完整主機狀態再重試。
  若啟動失敗且連回復收據也無法寫入，CLI 仍回報該次操作的錯誤與啟用結果。
  已完成的停機記在 `update-preflight.json`，後續啟動的 `active_changed=false`
  只描述該次命令。
- 換上新的 catalog 時，在網站仍服務期間依[準備候選 catalog](#stage-catalog-for-release)
  建置新 slot 及查詢權限，再準備映像。配方來源變更可能讓 `build-images` 回報
  `product_release_candidate_source_changed`，此時需重新 staging。只改程式時沿用
  已準備好的查詢權限；對現役 release 所用的 slot 重跑 `prepare-query`
  會以 `catalog_runtime_network_peers_changed` 拒絕。

- 新版本須能核對舊版本的 catalog 才能在它旁邊啟動。新版本改了 catalog 的產生來源
  時無法核對，`start-release` 在啟動任何服務之前回報
  `release_peer_catalog_unverified`；這時 `build-images` 之後改用上方的停機順序，
  先通過 `preflight-update`，再停用公開入口並執行 `stop-gateway --for-update`。
- 新的 catalog slot 開好後，舊 slot 的容器在回滾窗口內繼續執行、
  占用記憶體；切換後兩個 catalog 同時執行到舊 slot 停止。`switch-gateway` 或
  `activate-gateway` 成功、舊版本已停止（切換後以 `--end-rollback` 結束回退期），
  且確定不再回退到舊 slot 後，停止舊 slot：

  ```sh
  cli stop-catalog --catalog OLD_CATALOG_SLOT
  ```

  slot 名稱是 `state_root` 下 `catalogs/` 的目錄名；`status` 的 `catalog_slots` 列出
  全部 slot 與已停止的 slot。仍被路由中或待命的版本、任何 release 或候選紀錄使用的
  slot，命令在改動前拒絕。停止前也會[檢查主機上所有容器的 bind 來源](#retire-catalog-slots)。
  停止後會移除該 slot 的容器與專用 bridge，保留索引和 slot 紀錄。
  已驗證並記錄停止的 slot 可以重複執行以完成移除。現有流程會拒絕
  重新啟動已停止的 slot。待退役或重建時依[退役規則](#retire-catalog-slots)操作。
  沒有停止的舊 slot 會在主機重開後被 Docker 帶起來，讓 `recover-runtime` 拒絕。
  拒絕代碼見
  [停止舊 catalog slot](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#停止舊-catalog-slot)。
- 用停機順序回退時，在舊版本的 clean checkout 執行同一串命令（包括第一步
  `build-images`），並停止新版本的 release slot；推論配方不同時，`to_stop` 指出
  新版本的推論 slot。舊映像仍在時，`build-images` 只
  重新核對；略過它的話，舊版本的 `start-inference` 會看到新版本的映像紀錄而失敗。
- 來源與 catalog 規則相容時，若目標 checkout 早於預檢命令，可在新版工具的
  預檢、`stop-gateway --for-update` 與啟動命令指定相同的 `--target-source`。
  停機時用 `--config` 傳現役設定，啟動時傳目標設定。若目標版本使用 native
  公開入口，在 `activate-gateway` 之後
  [恢復入口與 HTTPS 並驗收](#restore-native-public-entry)。

省略 `--for-update` 的 `stop-gateway` 會略過更新預檢，只在緊急下架或
故障回復時使用。單獨的停止命令仍可用於拆除部分啟動的服務。

停止命令只移除 Docker 標記為該 Compose 專案的容器與網路，並拒絕仍在使用中的
目標：gateway 正在路由或已準備路由的 release、仍有 release 連線的推論服務，以及
網路上有其他容器時。被停止服務的紀錄會移到 `state_root/retired/`，不會刪除。

操作收據累積到 128 份後，新的操作會被拒絕；處理完失敗原因後，執行
`retire-receipts`，把已完成與失敗的收據移到 `retired/`。其他命令仍會讀取的收據
會保留：支撐現役網站的啟用收據、所有 API key 建立紀錄，以及目前 candidate 的匯入
紀錄。有中斷中的操作時，命令會拒絕。
每日更新在發布候選前失敗時，`status` 的警告會列出原因，後續排程可繼續。
若更新需要復原，先診斷並確認網站正常，再手動執行 `retire-receipts` 封存更新摘要。

`build-images` 為每個建置過的版本在 `state_root/image-builds/` 保留一組來源與建置
紀錄，最多 16 個版本；滿了之後，新版本的 `build-images` 回報
`image_staging_retention_limit`。`status` 的 `image_sources` 顯示目前的數量
（`staged`）與上限（`limit`）。停止舊版本（`stop-release`、`stop-inference`，或結束
回退期的 `stop-release --end-rollback`）之後，或 `build-images` 回報上限時，執行：

```sh
cli retire-images
```

它把沒有任何紀錄仍在使用的版本連同紀錄移到 `state_root/retired-images/`，不刪除；
輸出的 `kept` 列出保留的版本與使用它的紀錄。仍在使用的一律保留：最新的映像候選、
路由中的版本、每個 release 與推論服務的建置版本（推論服務可能沿用較舊版本建置的
映像），以及回退期間待命的舊版本。被保留的版本本身就占滿 16 個時，先停止不再需要
的 release 或推論服務。有中斷中的操作、切換紀錄未收尾，或建置中斷留下不完整的來源
時，命令拒絕且不移動任何東西；錯誤碼見
[產品 CLI 參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#映像來源保留)。

<a id="downtime-recovery"></a>

#### 停機後的回復

`start-inference` 和後續啟動仍會重驗主機。若預檢後才發生衝突，私有收據的
`recovery` 會記錄失敗步驟、固定原因及回復順序。若原因為
`update_recovery_gpu_ownership_blocked`，先由該負載的管理者處理違反 GPU
擁有權政策的容器或程序。回復舊 slot 仍須通過相同的主機安全檢查。

1. 依失敗步驟和私有收據確認現況。若 `activate-gateway` 中斷並留下 `started`
   收據，先執行 `status` 並依[失敗診斷步驟](#diagnose-operation-failure)人工處理，
   保留收據與現場。該收據會阻擋 `stop-gateway` 和 `restore-update-catalog`。
   若目標 gateway 已部分啟動，使用 `stop-gateway` 下架該綁定。
   依序停止已建立的目標 release 和目標推論 slot，
   保留仍可重用的舊推論、catalog、模型與 session 資料。
2. 若已遷移模型 marker，先以原設定回復 marker。網站處於停機狀態時，
   從執行預檢的 checkout 用舊產品設定執行
   `python3 -I -S -B scripts/depositarai.py --config "$previous_config" restore-update-catalog`，
   重選預檢時封存的舊 catalog。這個指令只改寫啟動所用
   的候選指標並記錄回復狀態。若更新收據停留在 `stopping`，指令會核對本次
   gateway 停止的完成收據與離線狀態，再接續回復。
   若要恢復 NFS 推論，先停止已無 release 或候選使用的目標 volume catalog。
   目標若已達 `query-ready`，須先解除查詢候選，才能停止該 catalog。
   目前 CLI 沒有解除查詢候選的命令，此情況不支援停機回復，請用
   [反向切換](#release-upgrade-and-rollback)。
3. 從原 release 的 clean checkout，用舊產品設定執行以下命令。先驗證
   loopback 的首頁、健康檢查與搜尋，再恢復舊公開入口。

   ```sh
   (
     cd "$previous_source" || exit
     for step in build-images start-inference start-release prepare-gateway activate-gateway; do
       python3 -I -S -B scripts/depositarai.py --config "$previous_config" "$step" || exit
     done
   )
   ```

   `previous_source` 對應更新收據的 `previous_revision`，`previous_config`
   是更新前的產品設定。由原 checkout 載入舊版映像和 catalog 規則。
   回復 Fess 時，舊 catalog slot 須保持執行。來源與 catalog 規則均相容時，
   新版工具也可用 `--target-source "$previous_source"` 執行這些啟動步驟。

快切在 `switch-preflight.json` 留存預檢結果。若快切已開啟切換日誌，依
[切換中斷時](#gateway-switch-interruption)回復原路由。

<a id="gateway-switch-interruption"></a>

### 切換中斷時

`switch-gateway` 在停止舊 gateway 之前寫下 `gateway-switch/` 紀錄，成功後才移走。
程序被中斷或某一步失敗時，紀錄留下，`status` 回報
`recovery_reasons=["gateway_switch_open", ...]`；其他 gateway 與 release 命令都會
拒絕，`switch-gateway` 也不會自動重試。程序被 Ctrl-C 或強制終止時，操作收據
還停在 `started`，處理方式相同。先決定由哪個版本服務，再從支援兩種
catalog 配方的新版 clean checkout 執行對應命令。辦公室 VM 使用[同一個 VM 檢查](#office-vm-hot-switch)。

```sh
# 完成切換，服務切換日誌中的目標版本
cli switch-gateway --resume
# 放棄切換，恢復切換日誌中的原路由
cli switch-gateway --abort
```

兩個命令讀切換紀錄、兩份入口設定、`active.json` 與實際的 gateway 容器，判斷切換
停在哪一步，重新完成切換的全部檢查後才動 gateway：

- 要服務的版本的 gateway 仍在執行（放棄時舊 gateway 還沒停，或完成時新 gateway
  已啟動）：保留這個容器，重新載入路由並重跑搜尋驗收，網站不中斷。
- 另一個版本的 gateway 仍在執行：在它服務時完成檢查，之後最多排空 2 秒，再換
  gateway。
- 沒有 gateway 在服務：網站已經停止，須等檢查（含模型與 catalog 核對）完成才重新
  開站。

成功的結果與一般切換相同：新的啟用紀錄與 `active.json` 生效，切換紀錄移到
`retired/NNNN-switch/`。原先失敗的切換收據仍在，`status` 回報 `operation_failed`；
確認網站正常後執行 `retire-receipts`；被中止的切換收據會先記為失敗，同樣留到
那時。

若原切換尚未發佈 `gateway-switch/intent.json`，且還沒有開始復原，先執行 `--abort`。
這也適用於切換意圖只寫到 `.record-*` 的情況。新版工具會在搬動啟用紀錄前補寫切換意圖。
若舊版的 `--abort` 已搬走 `activation/`，復原會用原指標與留存的中止紀錄核對現況。

復原在更新 `active.json` 前再次中斷時，可依要服務的版本選用 `--resume` 或 `--abort`。
這包括舊 gateway 已停止，而復原的 `op-*.json` 收據與 `.record-*` 仍指向同一個檔案，
以及 `stopped.json` 或 `previous.json` 寫入中斷，或復原已搬走 `activation/` 而 Nginx
仍未載入正式路由。復原會清理可辨識的暫存檔、核對已發佈的紀錄，再讓選定版本的
路由、binding 與 `active.json` 一致。請保留現場紀錄供核對。

若復原已更新 `active.json`，但仍留下切換日誌與中斷的操作收據，兩個指令都會回報
`gateway_switch_interrupted_after_pointer`。確認現況並保留紀錄，依下方最後手段處理。
各步驟的處理與拒絕代碼見
[切換 gateway](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#切換-gateway)。

紀錄被改動、出現別的版本或不明的 gateway 容器時，兩個命令都會在改動前拒絕。只有
這時才用最後手段，網站會停止到重新啟用完成：

1. 只有啟用 native 公開入口時，先[停用入口並解除共用網路](#stop-native-public-entry)。
   舊的同主機獨立入口若仍接在不保留的 release 上，先依
   [退場舊同主機入口](#retire-legacy-public-entry)移除其容器。
2. 停止 gateway 及不保留的 release，再由保留版本的 checkout 啟用 gateway。

   ```sh
   cli stop-gateway
   cli stop-release --release SLOT_NOT_KEPT
   cli prepare-gateway
   cli activate-gateway
   ```

3. [驗證私有 loopback](#verify-private-loopback)。若保留版本仍使用 native
   公開入口，[重啟入口、恢復 HTTPS 並驗收](#restore-native-public-entry)。

`stop-gateway` 最多排空請求 2 秒，再移除 gateway 容器，將 gateway 紀錄、兩份入口
設定、切換紀錄與 `active.json` 一起移到 `retired/`。兩個 release 仍在執行，停止不
保留的那個，再在保留版本的 checkout 走首次啟用。

## 資料重用與配方變更

儲存或 bootstrap 配方不同時，須準備新的 catalog slot，再匯入 metadata 與建立向量。
metadata builder 未變時，可以保留並沿用通過核對的 sealed metadata。
舊 bind 設定使用新的私有 state 準備 schema 2 部署，保留原 state 及收據供交接；
不修改舊 marker、不直接搬移索引或複製 runtime 收據。
完整原則見 [Catalog cache](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CATALOG_CACHE.md#catalog-storage-and-bootstrap-changes)。

Metadata builder 或資料配方變更時，需要新 catalog、重新匯入及建立向量。
既有 state 的 metadata 基準若無法通過當前來源校驗，`--snapshot` 或 `--force`
也不會繞過它；先保留原始快照、收據與服務，安排隔離資料準備及部署交接。
目前命令不會自動遷移這種基準，也不會更新或回退現役 catalog。

管理程式也在保守的配方來源範圍內；整理呼叫關係仍可能需要新的 slot。
保留舊 slot 已接受的維護來源與設定定位，待新版資料與查詢驗收後再安排切換。
已完成的資源摘要可在原計畫與抽取身分不變時沿用；向量匯出則另依同一 state、
文件內容及模型配方核對，不能搬移收據來取得相容性。

<a id="k3s-withdrawals"></a>

## 撤下不再公開的資料

Compose initializes a new eligibility mount with a canonical empty list on
first release start. If an existing mount has no list, recover the previous
canonical list before starting a release. For an older installation with a
verified history of zero withdrawals, provision the canonical empty list
using `search.eligibility.encode(0, {})` with mode `0600`.

Share one mutable eligibility ConfigMap across all k3s API generations.
Set `inputs.eligibility` to that object. Before enabling the writer, preserve
and validate any existing `withdrawn.json`. On a fresh object, have the
deployment operator seed the key with the bytes from
`search.eligibility.encode(0, {})`. Set `eligibility.writer` to the existing
refresh kubeconfig identity. Verify it can patch only the named eligibility
ConfigMap and has the existing read access for route verification.

Install the k3s visibility user service and timer alongside the
[k3s refresh timer](#k3s-refresh-retention). Set the service checkout and
Python path and reuse the refresh operator's private JSON configuration.
The timer runs hourly at minute 05 UTC. After one successful check, enable
`scrapeEligibility` in the observability release and set the product chart's
`eligibility.metricsNamespace` and `eligibility.metricsRelease` to that
release's namespace and name. Verify both gauges in Prometheus and the
three-hour freshness rule in Grafana.

Run the manual commands from the pinned visibility checkout using the
refresh operator account. Set `refresh_config` to its private config file.

```sh
python3.13 -I -B scripts/k3s_visibility.py "$refresh_config" withdraw-dataset --dataset-id "$dataset_id"
python3.13 -I -B scripts/k3s_visibility.py "$refresh_config" restore-dataset --dataset-id "$dataset_id"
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

<a id="retire-catalog-slots"></a>

## 退役已停止的 catalog

先結束回退期並用 `stop-catalog` 停止舊 slot。需要騰出 slot 或儲存空間時，
從 clean operator checkout 先預覽，核對清單後再執行：

```sh
python3 scripts/depositarai.py --config "$product_config" retire-catalogs --dry-run
python3 scripts/depositarai.py --config "$product_config" retire-catalogs
```

命令保留現役、仍被 release、gateway（含待命與回退）、候選或有效預檢使用的 slot，
以及最近兩個有停止收據的 slot。兩個最近的 slot 便於交接及事後比對，同時保留刷新
所需空間。缺少停止收據的 slot 會保留。以 slot ID 和匯出 manifest 摘要辨認的向量
來源，會保留到使用它的候選達到 `query-ready`，或經既有流程停止該候選。
`--dry-run` 列出各 slot 的處置、待移除的索引 volume 和可回收的向量快取用量。

在同一操作主機與 Docker daemon 執行所有產品寫入。退役持有 product lock 與待退
slot 的寫入鎖，逐筆核對鎖、引用、停止收據與索引 volume。退役與 `stop-catalog`
都檢查主機上所有狀態的容器，包括 `created` 和 `exited`。具名 volume 以 Docker
回報的名稱認定。每個 bind 掛載的來源都必須能在主機上嚴格解析。退役以解析後的路徑
比對 slot、封存目的地及 volume 掛載點，包含相同路徑、祖先及子孫。

任一 bind 來源無法嚴格解析時，命令會拒絕並在 `state_root` 寫入對應的失敗收據。

- `stop-catalog` 回報 `catalog_stop_bind_unverified`，寫入 `stop-catalog-failure.json`。
- `retire-catalogs` 回報 `catalog_retire_bind_unverified`，寫入 `retire-catalogs-failure.json`。

這類拒絕會保留所有 volume，除失敗收據外不變更其他狀態。
`retire-catalogs --dry-run` 回報相同的拒絕原因，且維持唯讀。
在操作主機上用 `docker ps --all` 列出容器，再以唯讀的 `docker inspect` 查看各容器
的 `Mounts`。檢查 `Type` 為 `bind` 的 `Source`，找出來源不存在或無法讀取的容器。
產品容器透過產品命令修正或移除。其他人的容器保留原狀，與擁有者協調。確認現有
容器的 bind 來源都能解析後，再重跑原操作。

完整清查確認仍被掛載的槽列為 `volume_in_use`，接著檢查其他槽。清冊不完整、
掛載來源格式無效，或已有 intent 的槽仍被掛載時，退役會拒絕。
遇到 `runtime_remaining`，先確認舊 catalog
沒有使用者，再用 `stop-catalog` 清理留下的合法容器和專用網路。
若退役清冊顯示仍被該槽的失敗管理作業容器掛載，可再次執行 `stop-catalog`。
它會核對容器已退出、啟動與失敗收據及記錄的容器 ID 一致，且沒有其他容器或
release 使用。嚴格解析後，bind 來源須位於槽內，或指向產品 bundle 快取中摘要相符、
以唯讀方式掛載的目錄（`state/cache/bundles/sha256-<digest>`）。符合時只移除該容器，
保留作業收據，並在 `removed.helper_container_ids` 列出已移除的 ID。證明不完整時
拒絕，保留現場。

命令逐筆回收已驗證的索引 volume、可再生向量快取及 `write-intents/` 內的
寫入資料，並將收據與紀錄搬入 `retired-catalogs/`。快照、bundle、模型與其他封存均保留。
`status` 顯示 `catalog_retirement_pending` 時，確認原 Docker daemon 的身分與
非空的絕對資料根目錄後重跑 `retire-catalogs --dry-run`，再重跑 `retire-catalogs`。
命令會依 `catalog-retirement.json` 驗證並完成該筆退役，再處理其他候選。
能確認使用其他 catalog 的 `recover-runtime` 仍可執行。無路由的維護時段請勿
啟動人工退役。若已有未完成的 intent，先接續退役至完成，再執行只復原 Redis 的
`recover-runtime`。

### 重建已退役的 catalog

從封存的 `plan.json` 找到原 bundle、manifest SHA256 與 catalog revision，並從
對應的同步收據找到保留的 metadata snapshot。以相容的 clean checkout 執行
`sync --snapshot "$saved_snapshot"`。原 bundle 若有資源摘要，須帶入原先核對的
摘要選取。比對輸出 bundle ID 和 manifest SHA256 與封存值一致才繼續：

```sh
cli prepare-index --catalog-revision "$original_catalog_revision"
cli build-catalog-images
cli start-index
cli build-vectors
cli prepare-query
```

來源配方不相容或重建身分不符時，保留原快照和 bundle，改用相符的 checkout
與隔離的復原狀態。查詢驗證完成後，再依正式的版本旁啟及切換流程交付。

<a id="catalog-daily-refresh"></a>

## 每日更新 catalog

來源新增或修改的資料要等 catalog 重建才搜得到。`refresh-catalog` 在受支援的
設定下旁啟新 catalog 與 release、切換 gateway 並停止舊 slot。時限、暫停條件、
slot 退役及錯誤處理都由下方的排程參考說明。

可安裝成每日一次的 systemd user timer；安裝、驗證排程、最長延遲、停用與故障處理見
[資料新鮮度與撤下](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md#每日更新-catalog)。

<a id="catalog-cpu-budget"></a>

## 線上推論與 catalog 批次的 CPU 預算

正式 release 的查詢 embedding 和共享的 scope、answer、reranker 容器設定
`cpu_shares: 8192`，各自保有 8 CPU 的用量上限。在 Docker 的 CPU 控制群組
內發生競爭時，推論比使用預設權重的批次容器優先取得 CPU。
首次套用 CPU 權重會更換共享推論 slot，請依[停機更新版本](#release-downtime-upgrade)接手。
查詢 embedding 使用 `keep_alive=-1`，readiness 會驗證模型並實際執行向量查詢。
每個運作中的 release 都要預留常駐模型的記憶體。270M 參數的 Q8 權重約
0.3 GB，另有推論緩衝區與程序開銷。用容器的記憶體用量核對容量，容器上限為
8 GiB，旁啟 release 時需同時容納兩份。

每日 refresh 的 systemd 範本以 `Nice=19`、`CPUQuota=400%` 執行。
已安裝的 unit 加上這兩個設定後執行 `systemctl --user daemon-reload`。
人工值班時，用同一個 CPU 預算啟動 `stage-catalog`、`build-vectors` 或
手動 `refresh-catalog`。若拆成個別建置步驟，每個步驟都從同樣的 scope 執行。

```sh
systemd-run --user --scope -p CPUQuota=400% nice -n 19 \
  python3 scripts/depositarai.py --config "$product_config" stage-catalog
```

Docker daemon 啟動的容器另有自己的上限。Catalog 的 OpenSearch 與建置
embedding 容器各限 4 CPU，密碼雜湊和磁碟輔助容器各有自己的上限。維持這些
預設值，同一台主機一次只跑一組 catalog 建置或 refresh，並把其他高 CPU 批次工作
排到不同時段。操作前確認 systemd 配額有套用，並核對 catalog 容器的 CPU 上限。
重新設定既有排程時，確認正在執行的 refresh 結束後再變更其 unit。

<a id="ai-concurrency"></a>

## AI 搜尋併發

私有產品 JSON 可加入 `ai_concurrency`。省略整個區塊或個別欄位時，採用下表的
預設值。前兩階段都可用同一份產品設定產生的 release 與 inference 計畫。

| `ai_concurrency` 欄位 | 預設 | 允許值與作用 |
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

非預設的 `ai_concurrency` 會寫入產品 state 的設定身分。既有 state 使用不同值時，
產品命令會以 `product_state_configuration_mismatch` 拒絕；依[獨立主機與設定](#second-product-state)
準備新的 state，在首次寫入前固定所需併發值。保留原 state 與設定供回復，
切回時用原組合，勿改寫 marker。

調校從單槽開始。在核准的測試站維護時段先逐步提高 `max_inflight_turns`，
保留每模型一槽，
量測管線交錯的效益。再依 VRAM、模型常駐和延遲驗收，逐一調整各 runner 的 Ollama
平行度及對應 API 槽。在 release 切換期間，讓多輪設定只服務一個有效 API；
程序內的槽數無法跨 worker 或 replica 統計。調回單槽時先降低 API 模型槽數，
再降低 Ollama 平行度與在途輪次。每一組值配置相符的 state。全部回到 1 時
可使用原本的單槽 state 與設定，設定檔可省略 `ai_concurrency` 區塊。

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

## 管理共用模型的後端權責

準備共用模型的開發候選前，先登記已驗證的模型服務與現役 API。
以 `deploy/env/provider-control.example.json` 建立新的私有 control 設定，
將 `control_config` 指向該設定，並從交付紀錄取得 `provider_bootstrap` 檔案及
`bootstrap_sha256`。

```sh
python3 -I -S -B scripts/depositarai.py adopt-backend-provider \
  --control-config "$control_config" \
  --bootstrap "$provider_bootstrap" \
  --expected-bootstrap-sha256 "$bootstrap_sha256"

python3 -I -S -B scripts/depositarai.py check-backend-provider \
  --control-config "$control_config"
```

這兩個命令使用獨立的 control 設定。Adopt 核對既有來源、映像、資料權限、模型與
容器及網路身分，完成後才建立新的 immutable records；不啟動模型或切換入口。Check 重新核對
provider 與已登記的完整 API clients；遇到未完成操作會拒絕，不會自行清除或修復。

正常 CPU 候選使用 schema2 的 `deploy/env/shared-backend.example.json`，
明確指定 control 與 catalog。Bootstrap 結構、權責與候選操作見
[共用後端參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SHARED_BACKEND.md)。
辦公室流量接入 [HTTPS 邊緣入口](#office-edge-tls)，網站及 API 隨同主機的 gateway 切換和回退。

<a id="private-website-access"></a>

## 連線與試用

`up-private` 完成後，在主機上開啟 IPv4 loopback 的 HTTP 18083 埠，
實際搜尋、追問及建立新搜尋，確認使用流程正常。

遠端試用可從自己的電腦建立 SSH tunnel。將 `product_ssh` 設為 SSH 連線目標，
`loopback_ipv4` 設為 IPv4 loopback 的數字位址。

```sh
ssh -N -L "$loopback_ipv4:18083:$loopback_ipv4:18083" "$product_ssh"
```

保持連線，再於自己的瀏覽器開啟同一網址。這是私有試用入口；提供公眾使用時，
需另行配置 Anubis／APISIX 訪客入口、網域及 HTTPS。
其 `prepare-public-entry`、`up-public-entry`、`update-public-entry`、
`rollback-public-entry` 使用獨立的 `--entry-config`，
管理 CPU 入口及配額，不是整套模型／catalog 的更新工具。
同主機的公眾入口可用 `--native-gateway` 跟隨現役 release。

### Gateway 停機前後的 native 公開入口

只有啟用 native 公開入口時才需要本節。用 `switch-gateway` 在同一代、已驗證相容的版本之間
切換、回退或收尾中斷的切換時，入口容器留在共用網路上。用 `stop-gateway` 拆除網路時，APISIX
仍連著該網路會觸發 `teardown_network_shared`。

<a id="stop-native-public-entry"></a>

#### 停機前進入維護並解除共用網路

辦公室 VM 先依[部署 VM](#deploy-office-edge-vm)安裝支援維護頁的版本。停機更新時保持 VM
的 HTTPS listener、origin 與 SSH 反向轉送運行。首次套用輪替時，依
[VM 部署](#deploy-office-edge-vm)在維護狀態下重建 listener，並將本節主機更新與驗證
放入 `office_retention_steps`。主機步驟須在維護期間執行 `stop-origin`，
以核准世代執行 `start-origin`，並將新 origin 的容器 ID 加入主機輪替驗證。
回退亦使用維護窗口與目標 checkout 重建兩端並核對該世代的有效策略。
日後保留 listener 時，以 `vm-downtime` 執行解除入口、[停機更新](#release-downtime-sequence)
及[恢復](#restore-native-public-entry)。任何步驟失敗均須傳回非零狀態。
以下使用既有的操作 SSH 登入。`update_steps` 需包含私有網站驗證及
`up-public-entry`。`retention_steps` 是重建後在產品主機執行的
[Compose 保存期限檢查](#compose-retention-gate)，須核對容器的 `local` driver、
兩個輪替選項、適用的使用者 trace timer 及兩個 Redis 的近期 rewrite readiness。任何檢查失敗
均須傳回非零狀態。

```sh
python3 scripts/edge_tls.py vm-downtime --vm-dir "$EDGE_TLS_VM_DIR" \
  --public-origin "$public_origin" --ca-file "$office_ca" \
  --restore-at "$estimated_restore_at" -- bash -ec '
    ssh "$1" bash -se < "$2" &&
    ssh "$1" bash -se < "$3"
  ' vm-update "$product_host" "$update_steps" "${retention_steps:?}"
```

`EDGE_TLS_VM_DIR` 指向目前運行的私有世代目錄。VM 必須能用公眾主機名連回自己的 HTTPS
入口。若入口使用系統信任的憑證，可省略 `--ca-file`。`--restore-at` 接受帶時區的 ISO 8601
時間（例如 `2030-01-15T18:30:00+08:00`），沒有可靠估計時省略該參數。
工具先在 VM 切換到維護回應並經 HTTPS 核對 `503`，才執行主機端命令。等待期間每個新請求
由 VM 回應。其他外層 HTTPS 代理沿用各站台的維護設定，在拆除公開入口前先停用本站的轉送。

將 `entry_config` 設為現役的入口設定檔路徑。下列命令從入口的 `active.json`
讀取現役封存的 Compose 檔，停止並移除入口專案的容器。

```sh
(
  entry_state_root=$(jq -er '.state_root | strings | select(length > 0)' \
    "$entry_config") || exit
  active_entry_compose=$(jq -er '.compose_file | strings | select(length > 0)' \
    "$entry_state_root/public-entry/active.json") || exit
  docker compose --file "$active_entry_compose" down --timeout 10 &&
    docker compose --file "$active_entry_compose" ps --all
)
```

確認命令成功且 `ps --all` 已無容器，才停止 gateway。移除 APISIX 容器會解除它與
gateway 的共用網路連線。保留入口設定、Compose 封存、憑證、金鑰及 Redis／Anubis
資料。使用上面的 `down` 即可，勿加 `--volumes`。

<a id="rerender-native-public-entry"></a>

#### 重新產生公開入口

升級或回退改變公開路由、Anubis 策略或容器日誌設定時，在部署中用目標 checkout 重新產生入口封存。
先通過 [入口儲存預檢](#public-entry-storage-preflight) 並進入維護，停止入口容器並
解除共用網路。將停止後的 `public-entry/` 移到私有保留位置。在目標 checkout
執行下列命令，並依[保留狀態流程](#retire-legacy-public-entry)將 Redis 和 Anubis
的資料複製回新目錄。

```sh
python3 scripts/depositarai.py prepare-public-entry --entry-config "$entry_config" --native-gateway
```

在執行 `prepare-gateway` 前完成上述準備。`prepare-gateway` 會比對目標來源
產生的 APISIX 路由、Anubis nginx 設定及 Anubis 策略與現役封存。已重新準備且尚未啟用時，
則比對新封存。`up-public-entry` 也會在啟動前比對封存的 Anubis 策略。公開路由或策略變更時，
用上述流程重新封存，再依[恢復入口與 HTTPS](#restore-native-public-entry)啟動。

| `prepare-gateway` 拒絕碼 | 處理方式 |
| --- | --- |
| `public_entry_profile_stale` | 入口封存與目標來源不同。依上述步驟用目標 checkout 執行 `prepare-public-entry` 並重跑 `prepare-gateway`。 |
| `public_entry_profile_render_failed` | 確認目標 checkout 能讀取入口設定及所需檔案，再重新執行 `prepare-gateway`。 |

<a id="restore-native-public-entry"></a>

#### Gateway 啟用後恢復入口與 HTTPS

`activate-gateway` 或 `recover-runtime` 成功且私有 loopback 驗證通過後，使用準備入口
封存的 checkout 和入口設定重啟。目標產品設定的 `native_public_entry` 須引用
同一份入口設定。輪替入口憑證時使用[憑證輪替流程](#rotate-native-entry-tls)。

```sh
python3 scripts/depositarai.py up-public-entry \
  --entry-config "$entry_config" --native-gateway
```

若已[重新產生入口](#rerender-native-public-entry)並複製舊資料，請從目標 checkout
執行同一命令並加上 `--reuse-stopped-state`。

入口內部健康與私有網站驗證通過後，仍須完成重建後的
[Compose 保存期限檢查](#compose-retention-gate)。主機端啟動與保存期限檢查均成功
結束後，`vm-downtime` 核對現役 listener 的有效日誌策略再解除維護。
缺少輪替選項時回報 `vm_listener_logging_policy_invalid`。若命令失敗或中斷，
VM 保留維護頁。查明原因後，用同一個 `vm-downtime` 執行剩下的步驟，或包住
[回復舊版本](#downtime-recovery)和該版本封存的保存設定檢查，全部成功後再解除。
回到輪替前的 VM 世代時，須使用[明確的舊世代回退程序](#office-vm-legacy-rollback)。其他外層 HTTPS
代理依原操作恢復轉送。`https_ca` 指向客戶端驗證外層 HTTPS 的測試 CA 憑證，
`public_origin` 從入口設定取得。

```sh
public_origin=$(jq -er '.public_origin | strings' "$entry_config") &&
  homepage=$(curl --fail --silent --show-error --cacert "$https_ca" "$public_origin/") &&
  printf '%s\n' "$homepage" | grep -F '<div id="root"></div>'
```

經由同一 HTTPS origin 執行[入口瀏覽器驗收](#office-entry-smoke)，再手動確認訪客可追問，
並從兩個來源確認各自的配額。若保留中的模式為 `maintenance`，先驗證首頁與 API 都回維護狀態，
待事件結束再執行搜尋驗收。若解除 VM 維護後的 HTTPS 驗收失敗，以 `vm-downtime` 包住
診斷和回復流程，讓訪客在處理期間繼續看到維護頁。

`deployment_failed` 會在清理前把階段、原因代碼、受影響服務、容器狀態、
發布埠檢查和最近最多五次健康檢查的時間與退出碼寫入私人
`public-entry/last-failure.json`。每個可查詢的服務從最近 20 行日誌擷取最多五筆
已知事件，只儲存事件代碼和 UTC 時間。探測失敗會標明健康頁、首頁、JS 或 CSS 的檢查項目
及已收到的 HTTP 狀態碼。首頁與健康頁有 256 KiB 讀取上限，JS 與 CSS 核對 MIME
並讀一個位元組確認資源非空。收據只保留固定欄位，包括清理結果和入口指標狀態。
首次啟用失敗會移除入口容器，保留 Redis 和 Anubis 的資料目錄供重試。
更新失敗會關閉入口並移除本次嘗試啟動的服務，已運行的 Redis 保留供明確回退。
`receipt_writes.before_cleanup` 與 `receipt_writes.after_cleanup` 分別記錄兩次寫入。
`failure_receipt` 為 `complete` 表示兩次均成功，`before_cleanup` 表示只保存了清理前
收據，`after_cleanup` 表示只保存了清理後收據，`unavailable` 表示兩次均失敗。
清理前的寫入失敗會立即在 stderr 輸出去機密診斷，隨後繼續安全停機。
清理後的寫入失敗時，從本次 CLI 的 JSON 回傳讀取清理結果。若結果是 `failed` 或
`unverified`，確認專案容器狀態後再重試。

#### 更換只接 internal 網路的入口封存

目前入口由邊緣 Nginx 使用專用 `public-ingress` bridge 發布於 IPv4 loopback。
封存會從 `antibot-gateway` 之後選擇與入口設定中其他子網分離的私有 `/28`。
入口啟動、更新與回退前會使用共用預檢核對 Docker 網段與主機 IPv4 路由。
若回報 `public_entry_backend_ingress_subnet_conflict`，
核對既有 Docker 網路與本機路由，選擇能讓 `antibot-gateway` 及後續 ingress
各有可用小網段的配置，再封存。
APISIX、Redis 和網站容器維持原網路，native Anubis 的 HTTP 和 metrics 在邊緣
容器的 loopback。辦公室 origin 繼續使用原本的 mTLS link 和固定信任來源。

Docker Engine 29 可能不發布只接 internal 網路的入口埠。若入口封存的
`public-edge` 缺少 `public-ingress`，或 ingress 缺少顯式 IPAM，安排一次入口維護。
先做[入口儲存預檢](#public-entry-storage-preflight)，再停用外層轉送，使用
該入口封存的 Compose 執行 `down --timeout 10` 並確認專案已無容器。如果首次啟用
失敗而只有 `pending.json`，使用其 `candidate` 選擇
`public-entry/versions/<generation>/compose.json`。保留整份原封存，再依
[保留狀態流程](#retire-legacy-public-entry)從支援新 bridge 的 checkout 重新準備入口，
沿用設定、金鑰和資料，使用 `--reuse-stopped-state` 啟動後驗證。

新 bridge 會產生新的入口 Compose 封存。同一 native 入口契約的 release 可維持
這個入口運行並用 `switch-gateway` 雙向切換，包含相容的較舊 release。若停機回退至
同契約的 release，使用支援新 bridge 的 checkout 恢復這份入口封存。回退到不同的
native 或 mTLS 契約時，依[停機回退順序](#rollback-office-edge-tls)重建相容的入口封存。

<a id="office-vm-legacy-rollback"></a>

#### 回退到輪替前的 VM 世代

以原始 checkout 重建已封存的舊 listener，啟動前在舊世代目錄的 `maintenance` 寫入 `unknown`。
讓 `EDGE_TLS_VM_DIR` 指向該目錄，並從新版 VM checkout 執行下列命令。
`rollback_steps` 是產品主機的回復及目標世代保存設定檢查腳本。

```sh
python3 scripts/edge_tls.py vm-downtime --vm-dir "${EDGE_TLS_VM_DIR:?}" \
  --public-origin "$public_origin" --ca-file "$office_ca" \
  --rollback-to-legacy -- ssh "$product_host" bash -se < "${rollback_steps:?}"
```

主機命令成功後，僅在此明確回退流程接受完整的舊策略
`{"Type":"journald","Config":{"tag":"{{.Name}}"}}`。核對通過才解除維護。

<a id="office-entry-smoke"></a>

#### 辦公室入口瀏覽器驗收

在可連到辦公室入口且已信任入口憑證的 Linux 客戶端執行。使用網站 CI 同版的
Node.js、Playwright 和 Chromium。第一次準備工具時，在 checkout 根目錄執行：

```sh
npm --prefix web ci --ignore-scripts
(cd web && npm exec -- playwright install chromium)
```

將 `product_config` 指向現役產品設定，`evidence_dir` 指向已存在、由操作帳號持有的
私有目錄。在切換、回退或恢復轉送後，傳入預期可查到資料的查詢：

```sh
node scripts/office-smoke.cjs --config "$product_config" --output "$evidence_dir" \
  '找臺灣河川水質監測資料' '找花蓮縣河川水質監測資料'
```

腳本從產品設定的 `native_public_entry` 讀取 `public_origin`。也可用
`--entry "$public_origin"` 直接指定入口。每筆查詢使用全新的瀏覽器設定檔，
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

Compose 部署仍使用現役產品設定 `product_config`，公告寫入該設定的狀態目錄。

```sh
python3 scripts/depositarai.py --config "$product_config" notice set \
  --start "$maintenance_start" --end "$maintenance_end" \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
python3 scripts/depositarai.py --config "$product_config" notice show
python3 scripts/depositarai.py --config "$product_config" notice clear
```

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
全站的比例限制與時間窗沿用原設定。以 `prepare-public-entry` 一併封存，再啟用。
首次啟用模式時預設為 `normal`。既有 native 入口要加入模式時，安排一次公開入口維護，
依[保留狀態流程](#retire-legacy-public-entry)
重新準備入口並沿用原正常額度、視窗、金鑰及 Redis／Anubis 資料。搜尋及建立 session
繼續使用舊封存的 Redis 計數鍵，既有用量與到期時間會保留。回退到舊封存時也沿用這些鍵。

1. 在產品主機使用現役入口設定（`entry_config`），將模式設為 `tightened`。

   ```sh
   python3 scripts/depositarai.py public-entry-mode --entry-config "$entry_config" tightened
   ```

   同一指令最後一個參數用 `status` 可查看現況。從 HTTPS 核對訪客額度與搜尋行為。
   切換沿用目前 Redis 的額度計數，已送往後端的請求可繼續完成。
2. 若需要暫停新公開請求，將最後一個參數改為 `maintenance`。經 HTTPS 確認首頁
   回 HTTP 503 並顯示維護說明，`/api/access` 回 HTTP 503 和
   `{"error":{"code":"public_entry_maintenance"}}`。`/healthz` 繼續回報後端健康。
   若無法從外部取得預期回應，依[入口停用步驟](#stop-native-public-entry)
   先停用外層站台轉送。
3. 事件緩解後，用 `previous` 回到上一次模式，或指定 `normal` 恢復正常額度。
   重新驗證 HTTPS、訪客搜尋及額度。新紀錄包含目前模式、前一模式、UTC 時間、
   變更識別碼與執行程序的真實 UID（`operator_uid`）。同一模式重複執行會回傳原紀錄。
   若回報 `public_entry_mode_state_unconfirmed`，先停用外層轉送，查詢 `status`，
   並從入口確認實際回應後再恢復轉送。

模式與變更歷史儲存在入口 state root 下的 `public-entry-mode/`，與版本封存分開。
重新部署或回退至支援模式的入口時，沿用同一個 state root 和此目錄。若須回退至早期
入口封存，先停用外層轉送，待支援模式的入口恢復後再驗證並恢復轉送。

維護期間啟動或更新入口時，readiness 從 APISIX 容器的 loopback 檢查首頁和
JS／CSS，並從入口檢查健康頁、維護首頁及固定的 API 503。

若回報 `public_entry_mode_restore_required`，先停用外層轉送。設定
`state_root` 為該入口的 state root，並從同一入口的私人備份找回已確認的模式。
若整個模式目錄遺失，將原目錄放回，或把保有原權限與擁有者的備份目錄還原到同一位置。
若只有 `current` 遺失，將 `saved_change` 設為已確認的最後變更目錄名稱，
在原目錄裡重新建立 selector。依遺失項目執行其一。

```sh
mv -T --no-clobber -- "$mode_backup" "$state_root/public-entry-mode"
ln -s -- "$saved_change" "$state_root/public-entry-mode/current"
```

用 `public-entry-mode --entry-config "$entry_config" status` 確認復原的模式。
若還原的是另一份目錄，以該入口封存重新建立掛載模式目錄的入口容器，再驗證
HTTPS 回應後恢復轉送。

<a id="public-request-investigation"></a>

#### 用關聯 ID 追查公開請求

1. 向使用者取得回應的 `X-Request-ID` 和約略的 UTC 時間。ID 是 32 位小寫十六進位字元。
2. 辦公室流量先查 VM 邊緣，再到部署主機查 origin TLS 前端。其他流量從公開入口的
   `public-edge` 開始。
3. 依序查 `public-edge`（含 Anubis 挑戰與驗證結果）、`public-entry`（APISIX）、
   native web gateway、對應版本的 BFF，以及私有 conversation API。先用部署的
   Compose 清單確認對應的容器，再於該主機比對 `request_id`。
4. 回滾期間，較早的 BFF 可能另發 ID。先以瀏覽器的 ID 查 native web gateway
   的紀錄。若流量走舊式非 native frontend，查 APISIX 的紀錄。有 `upstream_request_id` 時，
   以該值比對 BFF 與 API 的 `request_id`。欄位空白時沿用瀏覽器的 ID。

```bash
docker logs --since "$from_utc" --until "$to_utc" "$container_id" 2>&1 |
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

1. 準備公眾入口設定，為 gateway 與 APISIX 選一段未使用的 RFC1918 `/29`
   Docker 子網。用 OpenSSL 產生本機 CA 及一組 mTLS 憑證。以下兩個目錄都
   使用尚未存在的路徑，父目錄須由操作帳號獨占。把 `$tls_generation`
   設為入口設定的 `native_gateway_tls`。

   ```sh
   python3 -B -m search.operations.deployment.tls create-ca "$local_ca"
   python3 -B -m search.operations.deployment.tls issue-native "$local_ca" "$tls_generation"
   ```

   在新 checkout 的產品設定中，以 `native_public_entry` 指向
   同一份入口設定。保留原 checkout 與純私有產品設定供回退。先用新設定建置
   映像，並依「停機順序」核對推論是否需要更換。以現役設定執行 `preflight-update`，
   加上 `--target-config` 指定新設定並確認通過。
2. 停用既有的外層 HTTPS 轉送。若舊同主機入口仍在跑，先依
   [退場舊同主機入口](#retire-legacy-public-entry)移除其容器及解除網路連線。
   在維護時段用支援預檢的工具與現役設定執行 `stop-gateway --for-update`，
   傳入預檢使用的目標選項，
   再執行 `stop-release --release OLD_RELEASE_SLOT`。逐一停掉預檢中確認的 release。
   需要更換推論時依停機順序停止舊 slot。保留共用 session Redis、catalog 和模型。
3. 用新 checkout 和產品設定依序執行 `start-inference`、`start-release`、
   `prepare-gateway`、`activate-gateway`。私有 loopback 驗證通過後，
   先執行下列命令準備公眾入口。

   ```sh
   python3 scripts/depositarai.py prepare-public-entry --entry-config "$entry_config" --native-gateway
   ```

   若要接續舊資料，依[保留狀態流程](#retire-legacy-public-entry)搬回資料並以
   `--reuse-stopped-state` 啟用。全新入口以這個命令啟用。

   ```sh
   python3 scripts/depositarai.py up-public-entry --entry-config "$entry_config" --native-gateway
   ```

4. 確認 APISIX 啟用成功，再恢復外層 HTTPS 轉送至防爬入口。由同主機直接接收訪客
   連線時，依[同主機 HTTPS 第一跳](#native-first-hop-tls)啟用代理。
   使用測試 CA 在設定的 HTTPS origin 驗證首頁、訪客搜尋、追問及 reset。
   從兩個來源確認各自的配額。後續同一代、使用相同入口設定且已驗證相容的 release，可用
   `switch-gateway` 切換及回退。最後依本節末尾的步驟驗證辦公室私有 loopback。

<a id="native-first-hop-tls"></a>

#### 同主機 HTTPS 第一跳

當訪客直接連到產品主機時，用固定映像的 Nginx 接收 HTTPS，轉送到防爬入口的
loopback 埠（入口設定的 `loopback_port`，預設 18084）。按 TCP peer 位址分配
每個來源預設 16 條連線，全站 4,096 條，在 TLS 交握前計數。共用 NAT 位址的訪客
共用同一份額度。代理覆寫訪客送來的來源標頭，防爬入口的 `trusted_proxy_cidrs`
只列其實際看到的可信代理位址。

TLS 交握與完整 HTTP 標頭的時限為 10 秒。請求本文上限 4 KiB，兩次讀取之間
可等 10 秒。發送回應與 HTTP keep-alive 的閒置時限為 5 秒。標頭使用 1 KiB 緩衝
及兩塊 8 KiB 的大緩衝，可攜帶 Anubis 通行證與訪客 cookie。上游讀取可等 140 秒，外層
TCP 閒置時限為 150 秒，供搜尋處理及轉送。逾時或斷線後，socket 額度可重新使用。

`NATIVE_TLS_DIR` 指向產品操作帳號擁有的私有世代目錄（0700）。將該 HTTPS
網域的憑證鏈與私鑰分別放在 `server.crt`、`server.key`（0600）。
`public_origin` 使用入口設定中的 HTTPS authority。將 `native_bind` 設為核准的
主機 IPv4，`entry_port` 設為防爬入口的 loopback 埠。
以站台的公開憑證續期流程追蹤此 `server.crt` 的到期日。
`doctor` 的 `native_*` 角色盤點的是站內 mTLS 憑證。
代理使用主機網路，所選的
HTTPS 埠須由產品操作帳號綁定且尚未被占用。若維護者在外層做保留來源位址的埠轉送，
可在兩個命令加入同一個 `--listen-port` 指定主機上的非特權埠。

```sh
umask 077
export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
export NATIVE_TLS_DIR
python3 scripts/edge_tls.py render-native --public-origin "$public_origin" \
  --bind-address "$native_bind" --entry-port "$entry_port" > "$NATIVE_TLS_DIR/nginx.conf" &&
NATIVE_TLS_CONFIG_SHA256=$(python3 scripts/edge_tls.py verify-native \
  --directory "$NATIVE_TLS_DIR" --public-origin "$public_origin" \
  --bind-address "$native_bind" --entry-port "$entry_port") &&
export NATIVE_TLS_CONFIG_SHA256 &&
docker compose -f deploy/edge-tls/native.compose.json pull &&
docker compose -f deploy/edge-tls/native.compose.json up -d --pull never
```

`verify-native` 會比對完整設定，容器核對私有暫存副本的 SHA-256 後從該副本啟動。
HTTPS 監聽端點若與防爬入口的 loopback 端點重疊，兩個命令都回報
`edge_tls_native_endpoint_conflict`。監聽所有 IPv4 位址時也涵蓋 loopback。
調整預算時，對兩個命令傳入相同參數。`--total-connections` 預設 4,096，
接受 32 至 4,096。下限保留 gateway 併發容量，上限保留 Nginx worker 的 socket 餘裕。
`--peer-connections` 預設 16，至少為 12，並小於全站額度。`--upstream-read-seconds`
至少為 130，`--idle-seconds` 須至少再多 10 秒，且最多 300 秒。
額度不符、時限過短或設定缺漏時回報 `edge_tls_connection_budget_invalid`。
修正參數後用新的私有世代重建設定再啟用。
正式主機名預設使用 [HSTS](#office-edge-hsts)。僅限實驗室測試主機名，對兩個命令
一併傳入 `--no-hsts`。

啟用後從核准的訪客來源驗證 HTTPS `/healthz`、首頁、挑戰及搜尋。回退時恢復上一個
已驗證的世代及 digest，再以同一 Compose 專案重建代理。

### 檢查入口憑證到期

`doctor` 在 `checks` 的 `tls_expiry` 項目列出憑證，`status` 直接回傳
`tls_expiry` 清單。每項包含角色、UTC 到期時間及剩餘整天數。以實際剩餘時間
判斷，超過 7 天且在 21 天內為 `warning`，7 天內（含 7 天）或已到期為
`error`。清單逐張列出 bundle 內的憑證。若材料缺失、無法讀取或格式錯誤，
對應角色會顯示固定診斷碼，到期時間與天數留空。`doctor` 的 TLS 檢查有
`error` 時會回傳非零結束碼。`status` 的結束碼沿用本機狀態檢查。

在產品主機上執行 `python3 scripts/depositarai.py --config "$product_config" status`
盤點 native 入口與現役 origin 的公憑證。若使用辦公室 VM，將 VM 現役的
`server.crt`、`client.crt`、`origin-ca.crt`，以及現役的辦公室入口 CA
和 VM 用戶端 CA 公憑證（分別命名為 `office-ca.crt` 與 `vm-ca.crt`）
存入一個私人目錄。`origin_server_ca` 取自 VM 信任的 `origin-ca.crt`。
請在每次輪替後更新副本。未提供副本時，需要 VM 材料的角色會回報
`tls_vm_inventory_unavailable`。

```sh
python3 scripts/depositarai.py --config "$product_config" status \
  --vm-tls-dir "$vm_public_certs"
python3 scripts/depositarai.py --config "$product_config" doctor \
  --vm-tls-dir "$vm_public_certs"
```

使用私鑰的角色會在同一筆憑證資料列顯示 `key_status` 和 `key_code`。
盤點只檢查檔案中繼資料。私鑰必須在目前世代中與憑證同目錄，由執行盤點的操作帳號
擁有，且為沒有其他硬連結的一般檔案。路徑各層須為實際目錄，檔案權限為
`0600` 或更嚴格。CA 信任套件只列公憑證。

| `key_code` | 處理方式 |
| --- | --- |
| `ok` | 中繼資料檢查通過。 |
| `tls_key_missing` | 將該世代的配對私鑰還原到憑證旁，或依輪替流程準備完整的新世代。 |
| `tls_key_unsafe_path` | 核對路徑各層及檔案類型。使用實際目錄及一般檔案存放配對私鑰。 |
| `tls_key_wrong_owner` | 請維護者核對部署帳號，將檔案擁有者修正為該操作帳號。 |
| `tls_key_unsafe_mode` | 確認檔案與世代正確後，用 `chmod 600` 收緊私鑰權限。 |
| `tls_key_generation_mismatch` | 檔案有多個硬連結。從受保護的備份還原該世代專用的配對私鑰，或輪替完整世代。 |
| `tls_key_inventory_missing`、`tls_key_inventory_invalid`、`tls_key_unreadable` | 核對現役世代的選擇紀錄及路徑，確認操作帳號可查詢該目錄與檔案的中繼資料。 |
| `tls_key_vm_unavailable` | VM 公憑證副本只提供到期資訊。到 VM 上用原操作帳號盤點現役私鑰。 |

在 VM 上將 `EDGE_TLS_VM_DIR` 設成部署時使用的世代目錄，執行本機盤點。
若 VM 材料與產品設定原本就在同一主機，也可在 `doctor` 或 `status` 使用
`--vm-local-tls-dir` 傳入該世代目錄。仍可用 `--vm-tls-dir` 提供辦公室入口 CA
和 VM 用戶端 CA 公憑證。私鑰留在部署主機。

```sh
python3 scripts/edge_tls.py inventory-vm --vm-dir "$EDGE_TLS_VM_DIR"
```

若 VM 路徑使用 `current` 選擇世代，盤點從其同層的 `generation-*` 實際目錄
檢查憑證與私鑰。中繼資料能確認檔案位置、連結與權限，金鑰配對由正常的 TLS
部署驗證確認。

看到即將到期的警告時，安排維護時段，依角色準備新的憑證與回退材料。
`native_*` 走[輪替 native 入口憑證](#rotate-native-entry-tls)的停用、準備和重啟流程。
`vm_*` 或 `origin_*` 走[辦公室入口憑證輪替](#rotate-office-edge-tls)，
依角色重建 VM 代理，或先封存新世代再以 `stop-origin` 和 `start-origin` 切換。
完成後驗證 `/healthz`，並重新盤點到期時間。

<a id="rotate-native-entry-tls"></a>

### 輪替 native 入口憑證

用原 CA 對一個新目錄重做 `issue-native`。若 CA 本身要輪替，先在新目錄執行
`create-ca`。保留使用中的憑證目錄供回退，每個世代使用不同目錄。
以新設定和憑證路徑準備目標，通過 `preflight-update` 及
[入口儲存預檢](#public-entry-storage-preflight)後，再於維護時段
[停用入口並解除共用網路](#stop-native-public-entry)，執行 `stop-gateway --for-update`。
依
[保留狀態流程](#retire-legacy-public-entry)保留 Redis 及 Anubis 資料。依
[首次啟用順序](#first-native-public-entry)啟動 gateway、啟用入口、恢復 HTTPS 並驗證。
若同時輪替 `edge_secret_file`，每個要服務或可回退的 BFF 都須以新金鑰啟動。
切換、回退或恢復若回報 `gateway_activation_public_contract_changed`，
檢查活躍 APISIX 與目標 BFF 是否已載入同一把金鑰再重試。

入口設定欄位及 TLS 邊界見
[Native gateway](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md#native-gateway)。

<a id="retire-legacy-public-entry"></a>

### 退場舊同主機入口與保留狀態

<a id="public-entry-storage-preflight"></a>

更新有持久化資料的入口時，先用新版本和指向舊入口 state root 的設定執行下列命令。
在停用 HTTPS 轉送或停止容器前，確認回報 `public_entry_storage_ready`。
預檢會用啟動時的預算檢查舊 AOF，確認 Anubis 資料庫有下一次擴張空間，並驗證
既有模式選擇。若 `compaction_on_exit` 為 `true`，退出維護時會保留現役及
上一筆紀錄，清理較早的紀錄後再切換。需要保留完整歷史時，先將它複製到私人備份。

```sh
python3 scripts/depositarai.py check-public-entry-storage --entry-config "$entry_config"
```

若預檢回報容量不足，先準備有足夠空間的遷移或離線重寫方案，再開始停機。
若 `up-public-entry` 回報 `public_entry_backend_legacy_entry_running`，依下列步驟
退場舊入口。停用外層 HTTPS 轉送。以舊入口 `active.json` 中記錄的 Compose 檔作為
`$old_entry_compose`，停止整個舊入口專案並確認容器已移除。

```sh
docker compose --file "$old_entry_compose" down --timeout 10
docker compose --file "$old_entry_compose" ps --all
```

在同一個 state root 遷移且原資料完整時，沿用原入口設定與金鑰。將停止後的舊目錄
移到其他私有位置，讓新命令重新準備 `public-entry/`。先執行上節的
`prepare-public-entry`，再將封存目錄中
`redis-data/` 內容複製到新準備的對應目錄，
保留所有者和權限。沿用對應的 Redis 密碼、訪客與 Anubis 簽章金鑰和配額設定。
確認新的 Compose 專案尚未建立容器，再明確允許載入原資料。

```sh
python3 scripts/depositarai.py up-public-entry --entry-config "$entry_config" --native-gateway --reuse-stopped-state
```

儲存遺失而從零重建時，依[首次啟用公眾入口](#first-native-public-entry)採用全新入口流程，
額度與挑戰狀態從空白開始。

### 回退到純私有版本

先以純私有設定建置並預檢目標。通過後
[停用入口並解除共用網路](#stop-native-public-entry)，以現役設定執行
`stop-gateway --for-update`（使用預檢的目標選項）及 `stop-release`，
按停機順序用舊 checkout 與純私有設定啟動。
外層 HTTPS 轉送維持停用，依下節驗證私有 loopback。

<a id="verify-private-loopback"></a>

### 驗證辦公室使用的私有 loopback

首次啟用、切換和回退後，先在 gateway 主機確認 loopback 的健康檢查和首頁。
`loopback_ipv4` 使用 IPv4 loopback 的數字位址。

```sh
curl --fail --silent --show-error "http://$loopback_ipv4:18083/healthz"
curl --fail --silent --show-error "http://$loopback_ipv4:18083/" | grep -F '<div id="root"></div>'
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
中固定 digest 的 Nginx。主機的代理有獨立封存，在同一代、已驗證相容的版本之間用
`switch-gateway` 切換和回退時保持運行。

<a id="prepare-office-edge-network"></a>

#### 準備網路與憑證

直連模式由維護者先核准辦公室可達的 VM IPv4、主機 IPv4 與連接埠，以及 VM 出站到主機時
實際使用的單一來源 IPv4。若實驗室共用 NAT，可經維護者核准沿用主機實際看到的
出口 /32。在 Docker 轉送流量也適用的防火牆或上游 ACL，只允許該 /32 存取主機入口埠。
共用 /32 限縮網路來源。主機另驗證用戶端憑證鏈和釘選的 leaf 指紋，確認 VM 身分。
實驗室的其他電腦即使使用相同出口，缺少用戶端憑證仍無法通過 mTLS 驗證，會在轉送至
Anubis／APISIX 之前遭拒。Nginx 可在 TLS 層中斷連線，或先回 HTTP 400。
VM 的入口埠只綁私有介面並對核准的辦公室來源開放。
正式網域、信任的憑證與網路規則由維護者安排。

驗收可用短期測試 CA。設 `office_dns` 為入口設定 `public_origin` 的主機名稱，
`origin_dns` 為另一個 DNS 名稱，`edge_certs` 為 Git 外尚未存在的私有目錄。

```sh
bash scripts/generate-edge-tls-test-certs.sh "$edge_certs" "$office_dns" "$origin_dns"
```

主機操作帳號使用 `origin/`（伺服器憑證及私鑰、VM client CA 公憑證）。VM
操作帳號使用 `vm/`（辦公室伺服器憑證及私鑰、VM 用戶端憑證及私鑰、origin CA
公憑證）。驗收客戶端信任 `probe/office-ca.crt`。透過核准的私密管道傳遞材料，
目錄設 0700、檔案設 0600。各 CA 簽發私鑰留在簽發端，`probe/` 的其他測試
材料也不傳給正式代理。正式輪替使用獨立 CA 及符合 SNI 的 DNS SAN。

<a id="deploy-office-edge-origin"></a>

#### 部署主機入口

1. 在支援 native 公開入口的版本工作。入口設定加入 `edge_tls_subnet`，使用與
   `native_gateway_subnet`、其他 Docker 網路及主機路由不重疊的 RFC1918 `/29`。
   設 `trusted_proxy_cidrs` 為空陣列。防爬代理只信任該網段第二個可用位址
   （網段位址加 2）的轉送標頭，APISIX 照常驗證防爬代理的身分及計算配額。
   `public_origin` 使用 VM 的 HTTPS authority，包含非預設連接埠。
2. 在主機建立專用 bridge，把 `edge_subnet`、`edge_gateway_ip` 和
   `edge_dynamic_range` 設為入口的 `/29`、網段位址加 1 和上半部 `/30`。

   只將本流程的主機 TLS 與 `public-edge` 接入此 bridge。前者固定在加 2，
   後者固定在加 3，保留兩個位址給這兩個 peer。

   ```sh
   docker network create --driver bridge --label io.depositar.edge-tls.link=1 \
     --subnet "$edge_subnet" --gateway "$edge_gateway_ip" \
     --ip-range "$edge_dynamic_range" depositar-edge-tls-link
   ```

3. 首次部署依[公眾入口啟用順序](#first-native-public-entry)啟動 native gateway
   與 APISIX。遷移已有的 native 入口時，先做
   [入口儲存預檢](#public-entry-storage-preflight)，再停用外層轉送及停止入口 Compose。
   依[保留狀態流程](#retire-legacy-public-entry)封存入口設定與舊 `public-entry/`，
   在原入口 state root 下以新設定重新 prepare，恢復 Redis／Anubis 資料後用
   `--reuse-stopped-state` 啟動。若 HTTPS authority、入口金鑰與 native TLS 皆沿用，
   gateway 可保持運行。保留舊 checkout 和入口封存供[停機回退](#rollback-office-edge-tls)。
   更換 HTTPS authority 時，依下方的[測試入口變更](#change-office-edge-authority)。
4. `product_state_root` 取自現役產品設定的 `state_root`，供 GPU 擁有權快照定位
   主機代理的封存。`entry_config` 指向入口設定，`origin_materials` 指向私有
   `origin/` 目錄。以管理者核對過的 VM leaf 憑證計算 DER 的 SHA-256 指紋，
   保留 64 個小寫十六進位字元。此步只用公開憑證。在產品主機用同一位非 root
   產品操作帳號執行：

   ```sh
   vm_client_sha256=$(openssl x509 -in "$vm_client_cert" -noout -fingerprint -sha256) &&
   vm_client_sha256=$(printf '%s' "${vm_client_sha256#*=}" | tr -d ':' | tr 'A-F' 'a-f') &&
   edge_image=$(jq -er '.services.edge.image' deploy/edge-tls/vm.compose.json) &&
   docker pull "$edge_image" &&
   edge_generation=$(python3 scripts/edge_tls.py prepare-origin \
     --state-root "$product_state_root" --entry-config "$entry_config" \
     --materials "$origin_materials" --bind-address "$origin_bind" \
     --port "$origin_port" --vm-address "$vm_source" \
     --client-sha256 "$vm_client_sha256") &&
   python3 scripts/edge_tls.py start-origin \
     --state-root "$product_state_root" --generation "$edge_generation"
   ```

   保留世代識別碼及其私有目錄。入口容器由封存的固定映像、網路、唯讀掛載和完整
   container ID 辨識。若操作拒絕未知同名容器，先查清擁有權再恢復。
   `start-origin` 在啟用前檢查封存的連線預算。若舊世代缺少預算而回報
   `edge_tls_connection_budget_invalid`，以目前版本重新執行 `prepare-origin`
   建立新世代。停機回退至舊世代時使用其原始 checkout。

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

依 [Compose 保存期限流程](#compose-retention-gate)檢查兩台主機的容器輪替設定。
若有現役入口，先讓它進入維護並確認停止轉送。尚未支援維護頁的現役入口須先停用對外監聽。
`office_retention_steps` 指向操作者準備的檢查腳本。該腳本須從核准來源確認新 VM 的
HTTPS 回應維護狀態，並在產品主機完成適用的重建後保存期限檢查。任何檢查失敗均須傳回非零狀態。

<a id="office-vm-start-gate"></a>

在 VM 的 Bash 工作階段先定義下列函式，供部署、傳輸切換及回退使用。啟動前先在
目標世代寫入維護標記。Compose 啟動與保存期限檢查都成功後才移除標記。若任一步驟
失敗，先排除原因，再用同一世代重試。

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
python3 scripts/edge_tls.py render-vm --public-origin "$public_origin" \
  --origin-name "$origin_dns" --origin-address "$origin_address" \
  --origin-port "$origin_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
office_vm_direct_compose pull &&
office_vm_start_with_retention office_vm_direct_compose
```

先用 `curl --cacert "$office_ca" "$public_origin/healthz"` 驗證整條 HTTPS 路徑，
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

1. 用既有測試 CA 簽發符合新 DNS 名稱的伺服器憑證，準備新 VM 私有世代目錄。
   若沿用非預設 HTTPS 埠，將埠寫入新的 `public_origin`。確認測試客戶端能解析
   新名稱到 VM，並核對新憑證的 SAN 和 CA。
2. 保留舊產品／入口設定、兩端代理世代與 checkout。另備私有入口設定，
   更新 `public_origin`，讓新產品設定的 `native_public_entry` 指向這份設定。
   用新設定先建置映像。以現役設定執行 `preflight-update --target-config`，
   加上目標 checkout 的 `--target-source`，並執行入口儲存預檢。
3. 取得站台租約後，依[首次啟用順序](#first-native-public-entry)和
   [保留狀態流程](#retire-legacy-public-entry)停用外層入口，停止舊公眾入口、
   gateway 與 release。用新設定重啟 release，準備及啟用相符的 gateway，
   再重建公眾入口。沿用已核對的資料與金鑰。主機 origin 與 VM 都用新 authority
   建立及啟動新世代，驗證 TLS、挑戰、搜尋、追問、摘要、重設及來源配額。

跨 authority 回退需重做上述停機流程，使用舊產品設定和 checkout 重建舊 release
公開契約及 gateway，再恢復舊主機 origin 和 VM 世代。舊入口使用反向轉送時，依
[反向世代回退](#rollback-office-edge-transport)恢復轉送。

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
curl --cacert "$office_ca" -fsS -D - "$public_origin/healthz"
```

從外部 HTTPS 回應確認只有一行 `Strict-Transport-Security: max-age=86400`。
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
| 防爬入口 | 429 | `rate_limited` | `retry_after_seconds: 5`，與 `Retry-After: 5` 相同 |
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

#### 入口連線預算

| 位置 | 預算 | 理由 |
| --- | --- | --- |
| VM TCP 監聽 | 每來源 16 條、全站 4,096 條、待接受佇列 64 | 在 TLS 交握前按 TCP peer 計入訪客連線。 |
| VM HTTP 入口 | 每來源每秒 30 個請求，突發額度 90 個且不排隊 | 突發額度涵蓋共用 NAT 的瀏覽器同時載入挑戰及資產。 |
| 主機 origin TCP 監聽 | 全站 48 條、待接受佇列 64 | origin 在交握前計入總額度。直連時 TCP peer 是主機實際看到的 VM 出站位址，SSH 反向轉送時是主機 loopback 經專用 bridge 的閘道位址。VM 依實際訪客位址執行每來源額度，origin 對轉送連線適用總量與單連線時限。 |
| 防爬 HTTP 入口 | 每來源 12 條、全站 16 條 | 讓共用來源的 12 條並行請求可進入既有請求與訪客配額檢查。全站上限為 BFF 32 條併發預算的一半，保留空間給私有流量。共用的 AI 排程仍依各自的准入規則運作。 |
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

For a k3s origin using SSH reverse transport, set `k3s_origin_port` in the
private reverse settings in place of `state_root`. Use the port of the
approved loopback k3s listener. Verify the source address seen by the origin
Pod and use that address for its mTLS peer allowlist. Keep the VM forward
port and its SSH authorization aligned with the installed tunnel.

1. 沿用[網路與憑證準備](#prepare-office-edge-network)中的辦公室 ACL 和憑證設定。VM
   選一個空閒的非特權 HTTPS 埠，將它寫入 `public_origin`。另選一個空閒的
   loopback `forward_port`，與 VM 的 HTTPS 埠分開。主機沿用專用 bridge，確認
   Docker 的 localhost 發布僅可由本機到達，且外部網路無法直接路由到該 bridge。
   Docker 28.0.0 以前的版本還需確認上游或主機防火牆已封鎖同一 L2 的外部來源。
   專用 bridge 僅接入主機 origin 與 `public-edge`。Docker 將本機發布埠的連線從
   bridge gateway 交給 origin，Nginx 只接受該 gateway 的單一 `/32`。部署後從
   主機外驗證兩個 loopback 轉送埠都不可達。
   [Docker 埠發布說明](https://docs.docker.com/engine/network/port-publishing/)

2. 依[主機部署](#deploy-office-edge-origin)準備入口和憑證。封存主機代理時加入
   `--transport ssh-reverse`，並以 `--bind-address "$loopback_ipv4"` 和
   `--vm-address "$loopback_ipv4"` 指定兩端位址。
   `--port` 使用 `origin_port`，`--client-sha256` 照常必填。記下新世代
   `reverse_origin_generation`，保留原世代供回退。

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
   install -m 0700 scripts/edge_tls_ssh_stdio.py "$vm_ssh/sshd-stdio"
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
   將範例值換成實際設定。兩個埠都必須是 1–65535 的 JSON 十進位整數。
   `state_root` 使用產品狀態目錄的絕對路徑。

   ```json
   {
     "ssh_target": "<專用 SSH 使用者與 VM 目的地>",
     "ssh_port": 22,
     "forward_port": 18443,
     "state_root": "<產品設定的 state_root>"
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
   python3 scripts/edge_tls.py render-vm --transport ssh-reverse \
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
   ln -s "$(pwd -P)" "$service_dir/operator"
   install -D -m 0644 deploy/edge-tls/ssh-reverse.service \
     "$HOME/.config/systemd/user/depositar-edge-tls-reverse.service"
   systemctl --user daemon-reload
   ```

   進入維護窗口後，先在 VM 用原本的 Compose 檔與原世代停止現役代理。若原本是
   直連，執行 `EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_direct_compose stop edge`。
   若是原先手動轉送的入口，沿用其部署時的停止命令並保留設定。在主機啟動已封存的
   origin，再啟動轉送服務。

   ```sh
   # 有現役 origin 時，先執行 stop-origin。
   python3 scripts/edge_tls.py stop-origin --state-root "$product_state_root" &&
   python3 scripts/edge_tls.py start-origin --state-root "$product_state_root" \
     --generation "$reverse_origin_generation" &&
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

保留各模式的主機 origin 世代（`direct_origin_generation`、`reverse_origin_generation`）
與 VM 目錄（`direct_vm_dir`、`reverse_vm_dir`）。先從維護者取得直連 ACL，
核對主機看見的 VM 出站來源，依[主機部署](#deploy-office-edge-origin)封存直連 origin。
直連 VM 設定使用 `render-vm --transport direct` 與主機可達的 IPv4。
在 VM 的 Bash 工作階段載入[啟動函式](#office-vm-start-gate)，並依 VM 部署設定
`office_retention_steps`。切換和回退均在保存期限檢查成功後才恢復轉送。
切換前以 `EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_direct_compose config --quiet`
核對直連，反向模式沿用上面的 host network 與埠發布檢查。

從反向切至直連時，依序在 VM、主機、VM 執行下列命令。主機沿用有 `edge_tls.py`
的 checkout。

```bash
# VM
EDGE_TLS_VM_DIR="$reverse_vm_dir" office_vm_compose stop edge
# 主機
systemctl --user disable --now depositar-edge-tls-reverse.service &&
python3 scripts/edge_tls.py stop-origin --state-root "$product_state_root" &&
python3 scripts/edge_tls.py start-origin --state-root "$product_state_root" \
  --generation "$direct_origin_generation"
# VM
EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_start_with_retention office_vm_direct_compose
```

直連未如期通過 HTTPS、搜尋或配額驗證時，依序還原反向模式。啟動服務後先在
VM 核對 loopback 監聽，再啟動 VM 代理並驗證同一 HTTPS 網址。
若這次同時變更 authority，先依[測試入口變更](#change-office-edge-authority)
恢復舊的 release 公開契約、gateway 和公眾入口，再接回原反向世代。

```bash
# VM
EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_direct_compose stop edge
# 主機
python3 scripts/edge_tls.py stop-origin --state-root "$product_state_root" &&
python3 scripts/edge_tls.py start-origin --state-root "$product_state_root" \
  --generation "$reverse_origin_generation" &&
systemctl --user enable --now depositar-edge-tls-reverse.service
# VM
EDGE_TLS_VM_DIR="$reverse_vm_dir" office_vm_start_with_retention office_vm_compose
```

只回退 release 時，支援辦公室 mTLS 封存的舊 checkout 仍可核對同一份
schema 2 origin，保留現役反向入口與服務的操作 checkout。使用
[版本切換與回退](#release-upgrade-and-rollback)的相容性檢查。若目標版本早於辦公室 mTLS 導入，
依[首次導入前回退](#rollback-office-edge-tls)停機。若反向 origin 重新封存到
不同的主機埠，在切換 origin 後重啟 SSH 服務，讓它讀取現役世代的新埠。

<a id="rotate-office-edge-tls"></a>

#### 憑證輪替與故障回復

將新憑證放在新目錄並保留原世代與 CA 信任，避免更新正在掛載的檔案。VM
伺服器憑證可單獨重建 VM 代理。更換 VM 用戶端憑證時，先封存同時帶有新舊
兩個 `--client-sha256` 的主機世代。若更換用戶端 CA，該世代需包含新舊 CA 公憑證。
主機同時驗證憑證鏈與核准的 leaf 指紋。安排短窗口，以 `stop-origin` 停止現役主機代理，
再以 `start-origin --generation` 啟動過渡世代。重建 VM 代理使其載入新材料，從 VM
驗證成功後，再封存並切至只接受新指紋／CA 的世代。主機伺服器 CA 輪替時，
先在 VM 信任新舊 CA，再切主機世代，驗證後移除舊 CA。

每次換主機或 VM 代理，從停止舊代理起計時，最多用 60 秒讓同一 HTTPS origin 的
`/healthz` 恢復 200。啟停命令失敗、TLS 驗證失敗或 60 秒到期仍未恢復時，立即回退。
另外預留 60 秒恢復原世代並確認健康。超過復原時間時，停用站台轉送並依故障處理接手。
輪替前先準備好新舊兩邊的完整設定、映像與憑證，並確認回退時舊憑證仍在有效期內。

若啟動中斷，在窗口內可用同一個 `--generation` 重試一次。主機會用啟動前寫入的
意圖紀錄核對已建立的容器。要回退時，在 VM 停用此站台轉送。主機先執行
`python3 scripts/edge_tls.py stop-origin --state-root "$product_state_root"`，
再用原世代執行 `start-origin`。在 VM 以原世代目錄和來源版本重建代理，
重新驗證 TLS、搜尋和來源配額。各世代、材料與資料保留到回退窗口結束。

<a id="rollback-office-edge-tls"></a>

#### 回退到首次導入前的 native 入口

首次導入時，以已部署且通過驗收、支援 native 公開入口的導入前版本作為回退基線。
跨過導入邊界的回退一律停機。進入維護窗口前，保留舊 checkout、產品和入口設定、
完整的 `public-entry/` 封存、入口金鑰、native TLS 及舊外層 HTTPS 轉送設定，
並以現役設定的 `status` 記下要停止的 release 與推論 slot。

1. 將 `old_source`、`old_product_config` 和 `old_entry_config` 設為導入前的
   clean checkout、產品設定和入口設定的絕對路徑。舊產品設定指向 `old_entry_config`，
   沿用原信任代理設定、金鑰與 native TLS。若兩版使用同一入口設定檔路徑，先從封存另備
   一份舊入口設定供回退目標使用。保持現役入口運作，在現役 checkout 執行以下命令。

   ```sh
   (
     set -e
     cd "$old_source"
     python3 scripts/depositarai.py --config "$old_product_config" build-images
   ) &&
   python3 scripts/depositarai.py --config "$product_config" preflight-update --target-source "$old_source" --target-config "$old_product_config"
   ```

   預檢通過後，在 VM 沿用部署時的 checkout、環境變數與 VM 世代。直連模式執行
   `docker compose -f deploy/edge-tls/vm.compose.json stop edge`。反向模式執行
   `docker compose -f deploy/edge-tls/vm.compose.json -f deploy/edge-tls/vm.ssh-reverse.compose.yaml stop edge`，
   再在主機執行 `systemctl --user disable --now depositar-edge-tls-reverse.service`。
2. 在主機用支援辦公室 mTLS 的現役 checkout 執行
   `python3 scripts/edge_tls.py stop-origin --state-root "$product_state_root"`。
   接著依[入口 Compose 下架命令](#stop-native-public-entry)停止現役入口 Compose，
   確認容器已移除且共用網路已解除連線。保留新版入口目錄和設定供再次導入。
3. 用現役 checkout 與產品設定依[停機順序](#release-downtime-sequence)執行
   `stop-gateway --for-update`（使用步驟一的目標選項），再用 `stop-release`
   停止新版與仍在執行的待命 release。
   `stop-gateway` 會封存 `active.json` 與原待命綁定。若兩版無法共用推論服務，
   等連線的 release 都停止後再停止現役推論 slot。保留 catalog、模型及 session Redis。
4. 用舊版與步驟一的產品設定執行
   [停機順序的啟動步驟](#release-downtime-sequence)。

   ```sh
   (
     set -e
     cd "$old_source"
     rollback_cli() {
       python3 scripts/depositarai.py --config "$old_product_config" "$@"
     }
     rollback_cli start-inference
     rollback_cli start-release
     rollback_cli prepare-gateway
     rollback_cli activate-gateway
   )
   ```

5. [驗證私有 loopback](#verify-private-loopback)後，將目前的 `public-entry/` 移到私有
   保留位置，保留舊版的入口設定、封存、原金鑰與 Redis／Anubis 資料。在 Docker Engine
   29 上，以同時支援舊產品的入口契約、顯式 ingress bridge 和新版 readiness 檢查的
   checkout 操作入口。使用同一份 `old_entry_config` 準備新的 `public-entry/`，依
   [保留狀態流程](#retire-legacy-public-entry)將舊封存的 Redis／Anubis 資料複製回新目錄，
   保留所有者及權限，再用該 checkout 執行
   `up-public-entry --entry-config "$old_entry_config" --native-gateway --reuse-stopped-state`。
   核對 CLI 回報 `public_entry_started`，並驗證入口的 loopback 健康頁、首頁與靜態資源。
   驗證完成後恢復導入前的外層 HTTPS 轉送設定。
6. 用舊 HTTPS origin 驗證首頁、訪客搜尋、追問及重設，並從兩個來源確認各自的配額。
   若驗證失敗，停用外層轉送並查明原因。

<a id="external-heartbeat"></a>

## 外部心跳監控

主機和辦公室 VM 各有一個 systemd user timer。主機從私有 loopback gateway
探測產品，VM 經由[辦公室 HTTPS 邊緣入口](#office-edge-tls)探測 `/healthz`、首頁及引用的資產。
探測只讀取網站，每次都送出本次結果，失敗使用 `/fail`。Healthchecks 依各自的
check 狀態通知故障、失聯與恢復。本機保留首次故障及恢復的狀態，各自跨排程執行保存。

### 建立檢查並設定秘密檔

1. 在 Healthchecks.io 建立 `depositar-host` 與 `depositar-office-vm` 兩個檢查，分別設為每 **5 分鐘**
   檢查一次、**10 分鐘**寬限。兩邊的週期必須一致，`interval_seconds` 的預設
   300 秒對應網頁上的 5 分鐘。排程週期有變動時，一併更新網站上的週期和寬限，
   並重裝對應的 timer。維護者在該頁確認收件人與通知通道。
2. 在主機以操作帳號建立 `~/.config/depositarai/heartbeat-urls`。先設定
   `umask 077`，以編輯器在私有目錄內建立檔案並確認模式為 **0600**，
   擁有者是執行 timer 的帳號。路徑的每一層都須是實際目錄或檔案。
   以兩個不同檢查的 Ping URL 取代以下值。

   ```json
   {"host": "<host 的 Ping URL>", "office_vm": "<office_vm 的 Ping URL>"}
   ```

   Ping URL 是可偽造心跳的憑證，保存在秘密檔內。支援精確名稱在允許清單中的
   HTTPS Ping URL。使用 Healthchecks 的預設 Ping 服務時省略 `allowed_hosts`；
   自管服務則在此欄位填入其允許的完整 DNS 名稱。
3. 將產品設定複製成 Git 外的 0600 檔案，保留相同的 `state_root` 與
   `native_public_entry`，再加入 `heartbeat`。將 `heartbeat_config` 指向此檔，
   專供 `heartbeat` 和 `doctor --heartbeat-only` 使用。這兩個入口不開啟產品 state
   marker。原設定繼續供部署與恢復使用，以免變更已初始化的設定身分。
   下例啟用心跳並列出其他預設值。`urls_file` 可使用絕對路徑或 `~/`。將 `host_check` 設為
   `frontend` 時，檢查 `/healthz`、首頁的網站標記及引用的 JS、CSS 資產是否可讀。
   若只需要健康端點，設為 `healthz`。各檢查的 `timeout_seconds` 至少為 5，
   須小於各自的週期。`name` 對應 Healthchecks 的顯示名稱及本機 systemd 描述，
   可使用 1 至 64 個英數字、空格、`.`、`_`、`-`，首尾須是英數字。

   ```json
   {
     "heartbeat": {
       "enabled": true,
       "urls_file": "~/.config/depositarai/heartbeat-urls",
       "host": {"name": "depositar-host", "interval_seconds": 300, "timeout_seconds": 20},
       "office_vm": {"name": "depositar-office-vm", "interval_seconds": 300, "timeout_seconds": 20},
       "host_check": "frontend"
     }
   }
   ```

### 安裝和確認

從維護者保留的來源 checkout，以一般操作帳號執行。主機與 VM 需有 Python 3
及可執行 user unit 的 systemd 使用者管理器。將 `office_ssh` 設為現有管理
SSH alias 或 `user@host`。沿用該設定的帳號、連接埠和已核對的主機金鑰。
安裝使用可執行遠端命令的管理連線。邊緣反向轉送使用的專用金鑰只允許轉送。

VM 從產品的 `native_public_entry` 取得 `public_origin`。確認 VM 能解析該名稱
並連到其 HTTPS 監聽埠。若使用[安裝 VM 入口時的測試 CA](#deploy-office-edge-vm)，
以 `--office-ca "$office_ca"` 提供 CA 公開憑證。使用系統受信任的憑證時省略此參數。

```sh
python3 scripts/depositarai.py --config "$heartbeat_config" doctor --heartbeat-only
python3 scripts/depositarai.py --config "$heartbeat_config" heartbeat install-host
python3 scripts/depositarai.py --config "$heartbeat_config" heartbeat install-office-vm \
  --ssh-target "$office_ssh" --office-ca "$office_ca"
python3 scripts/depositarai.py --config "$heartbeat_config" doctor --heartbeat-only \
  --heartbeat-office-ssh "$office_ssh"
```

主機安裝會建立或驗證 `state_root/heartbeat` 私有狀態目錄，權限須為 0700。
VM 會收到探測程式、探測設定及自己的 Ping URL。檔案設為 0600，位於該帳號的
`~/.config/depositarai-heartbeat-office/` 私有目錄。安裝指令只啟用
`depositarai-heartbeat-office-vm.timer` 及其對應服務。主機的 timer 是
`depositarai-heartbeat-host.timer`。核對兩個 timer 的下次執行時間，並在
Healthchecks 檢查兩邊都收到心跳。若操作帳號登出後仍須監控，確認部署原有的
user manager 在登出後持續執行。

VM 安裝和移除會核對目錄與檔案的管理標記及擁有者。遇到同名檔案衝突時，先確認
它的歸屬，再由擁有者決定如何遷移。

### 停用、移除與輪替

計畫性停用前，維護者先在 Healthchecks 暫停對應檢查，避免預期中的失聯告警。

```sh
python3 scripts/depositarai.py --config "$heartbeat_config" heartbeat disable-host
python3 scripts/depositarai.py --config "$heartbeat_config" heartbeat disable-office-vm \
  --ssh-target "$office_ssh"
```

要退場，將上述兩個動作改為 `remove-host` 與 `remove-office-vm`。移除會刪除
各自的 timer 與服務單元，VM 也會刪除心跳程式、探測設定及 URL 副本。主機秘密檔
仍由維護者管理。歷史投遞紀錄保留。整體停用時在心跳設定檔設
`"enabled": false`。`enabled` 控制主機執行與安裝，VM 上的排程透過部署指令停用。
移除時，`systemctl --user disable --now` 會清除指向即將移除的 timer 的啟用連結，
包含操作員手動建立的連結。

1. 在 Healthchecks 建立替代檢查，核對週期、寬限、通知通道與收件人。
2. 以操作帳號將替代檢查的 Ping URL 寫入同一私有目錄中的 0600 JSON 暫存檔，
   再原子取代主機秘密檔。重跑對應安裝指令，VM 會收到新副本。
3. 在 Healthchecks 確認替代檢查收到新心跳，並確認預期的通知能送達收件人。
   兩項都確認後，撤銷舊檢查。

### 故障判讀

| 結果 | 檢查項目 |
| --- | --- |
| `configuration: incomplete` | 確認秘密檔格式、擁有者、0600 權限、允許清單與辦公室 HTTPS 公開 origin。 |
| `last_sent.status: fail` | 心跳通道已接收故障。主機查看 loopback gateway，VM 查看 HTTPS、CA、首頁與 `/healthz`。 |
| `last_attempt.delivery` 為 `dns_error`、`timeout`、`tls_error` 或其他錯誤 | 核對對外 DNS、TLS 信任與網路。比較 `last_sent.time` 和本次嘗試時間。暫時性投遞錯誤最多再試一次，兩次共用本次執行的期限。 |
| `last_attempt.delivery: response_rejected` | 服務回覆缺少 `OK` 確認。核對檢查是否有效、是否已超過服務的頻率上限。 |
| `heartbeat_state_unavailable` | 本次送出狀態目錄故障。檢查路徑、擁有者、0700 權限與可寫性。安全重建目錄後會恢復探測。 |
| `heartbeat_busy` | 同一檢查已有執行中的程序，本次略過。 |
| `no_receipt` 或 `receipt_unavailable` | 核對排程、操作帳號與私有 state。VM 可使用上面的 SSH 版 `doctor` 核對；預設 `doctor` 以 `remote` 標示 VM 紀錄。 |
| Healthchecks 顯示失聯 | 確認 timer 是否在跑、主機或 VM 是否離線，以及該端能否出站。若只有 `office_vm` 故障，優先排查辦公室入口；兩邊同時故障時也要檢查共用主機與外部網路。 |

`doctor` 以 UTC 顯示最後一次成功送達的結果和時間，以及最近一次投遞嘗試。
心跳 payload 與本機投遞紀錄只保存固定狀態和診斷代碼所需的資訊。要核對
Healthchecks 的通知與收件人，使用維護者帳號在服務網頁檢查。

<a id="打包交接與離線核對"></a>

## 舊 Compose 素材包的離線核對

k3s 站台交接依[站台回復與交接](#k3s-recovery)。以下程序供既有
Compose 素材包使用。

資料與映像準備完成後，將 `package` 設為新的目的目錄，`gitleaks_bin` 設為已核對的執行檔。

```sh
python3 scripts/depositarai.py --config "$product_config" package-product \
  --destination "$package" \
  --scanner "$gitleaks_bin"
```

目的目錄須尚未存在，其父目錄由操作帳號擁有且為0700。
包內包含來源、metadata、映像及固定模型；真實設定、key與現役索引不在包內。
不要加 `--external-models` 來製作完整交接包，該選項會省略模型內容。

接收者依[產品包離線驗證與來源還原](https://github.com/ThreeMonth03/depositarAI/blob/1a4ba56cd2216bb32a2d89659348964ea6e50ea4/docs/development/PRODUCT_RESTORE.md#使用方式)
核對素材並將來源還原到新目錄。

Fess 時期製作的產品包，使用該包原始 revision 的 checkout 執行 `restore-product`。

`restore-product` 離線核對素材並還原來源與 metadata。大型素材仍留在原包，
`restore.json` 中的 `retained_package` 指向這份私有依賴。保留原包及外部交付的
revision 和 manifest SHA256，供後續準入再次核對。

### 在新的 daemon 上驗證部署準入

在目標主機提供上述三項輸入（`package`、`revision`、`manifest_sha256`）、
還原好的 `restored_source`、目標的 0600 `product_config` 與獨立 daemon 的本機
Unix socket `docker_socket`。先用 `prepare-secrets` 備好目標設定專屬的 API key
權威紀錄。三個模型目錄須含核准的固定版本。依目標模型、硬體和還原方式，提供
已核准的最低 driver 版本與兩個容量門檻。Docker 容量門檻應涵蓋解開後的映像與
新 volume，state 容量門檻應涵蓋 metadata、憑證和模型工作副本等 state 用量。
兩者共用檔案系統時，檢查合計容量。

```sh
python3 scripts/depositarai.py --config "$product_config" doctor \
  --package "$package" --expected-revision "$revision" \
  --expected-manifest-sha256 "$manifest_sha256" \
  --restored-source "$restored_source" --docker-socket "$docker_socket" \
  --min-driver-version "$min_driver_version" \
  --min-state-free-bytes "$min_state_free_bytes" \
  --min-docker-free-bytes "$min_docker_free_bytes"
```

此模式重新讀取素材，深度核對模型，並檢查設定、API key、Docker、Compose、
NVIDIA runtime 登記、配置的四張 GPU、driver 版本及可用容量。使用 daemon 主機上
能核對 Docker 資料目錄容量的操作帳號。略過 `--restored-source` 時會檢查執行
CLI 的 checkout。`checks` 提供固定診斷，例如 `product_restore_asset_missing`、
`configuration_missing`、`credentials_missing`、`docker_failed`、`gpus_failed`、
`driver_minimum_unmet`、`space_insufficient`、`space_unverified` 及
`space_read_only`。Docker 資料或 state 所在的檔案系統為唯讀時會拒絕準入。
`status=blocked` 時先處理列出的原因。此模式以唯讀檢查收集主機資料，
容器掛載與實際 GPU 執行留到後續演練。

受驗 daemon 必須是隔離主機的產品預設 daemon，後續部署 CLI 也會使用它。
準入及載入後核對都會比對指定 socket 與產品固定端點的 daemon ID。
`docker_product_daemon_unavailable` 或 `docker_product_daemon_mismatch` 時，
請確認產品預設端點連到受驗 daemon，並重跑核對。

<a id="verify-product-docker-daemon"></a>

主機準入回報 `status=ok` 後，將報告的 `daemon_id_sha256` 設為
`admitted_daemon_id_sha256`。載入前比對目前 daemon 的 ID 摘要。相符時載入已核對的
`images.tar`，記下載入耗時與結果，再用同一份信任錨與 socket 核對映像身分：

```sh
check_restore_daemon() (
  id=$(docker --host "$1" info --format '{{.ID}}') || exit 1
  [ -n "$id" ] || exit 1
  digest=$(printf '%s' "$id" | sha256sum) || exit 1
  [ "${digest%% *}" = "$admitted_daemon_id_sha256" ]
)
product_docker_host=$(python3 -c \
  'from search.operations.deployment.images.build import DOCKER_HOST; print(DOCKER_HOST)') &&
  check_restore_daemon "$product_docker_host" &&
  check_restore_daemon "unix://$docker_socket" &&
  docker --host "unix://$docker_socket" image load --input "$package/images.tar"
```

比對失敗時停止寫入並重跑主機準入。載入成功後執行：

```sh
python3 scripts/depositarai.py build-images \
  --package "$package" --expected-revision "$revision" \
  --expected-manifest-sha256 "$manifest_sha256" --docker-socket "$docker_socket"
```

此模式再次驗證 archive 的 SHA256 並取得 `linux/amd64` 的 image config SHA256。
Classic archive 的 image ID 就是 config SHA256。OCI archive 的 image ID 指向
index 或 manifest；以載入後的 target descriptor 核對，並沿 archive 的摘要鏈
取得 config SHA256。還原時使用與套件格式相容的 Docker 映像庫。每個映像也核對
`Config.Env` 指紋及適用的 revision 與來源標籤。來源編譯的
四個應用映像使用應用 revision。OpenSearch 與密碼雜湊 helper 使用 catalog revision。OpenSearch 也核對 catalog 專案及來源標籤。
Ollama 另須在 `RepoDigests` 中包含產品 pin 的 repository digest，且完整 pin
必須解析到同一個 image ID。`docker image load` 可能省略這項 registry 身分。
此時報告 `product_package_registry_digest_mismatch` 或
`registry_reference_unavailable`。由有權限的操作者在同一 daemon 按產品 pin
取得映像。比照載入前核對兩個端點，取得映像後重跑映像核對。核對模式只讀本機。
開始後續會寫入的產品 CLI 步驟前，確認映像核對回報 `status=ok`，且
`daemon_id_sha256` 與主機準入相同。執行 `check_restore_daemon "$product_docker_host"`
再次核對產品預設端點。操作中若 daemon 或 socket 有變動，先停止寫入，重跑準入
與映像核對。照後續 CLI 的既有程序建立所需權威後，才啟動資料與服務。

同一次還原的交接表可使用下列欄位。保留去機密摘要，私有路徑、設定、key、映像
原始 config 及原始收據留在操作環境。

| 階段 | 記錄身分與結果 | 時間與拒絕原因 |
| --- | --- | --- |
| 離線來源還原 | `revision`、`source_tree`、`catalog_revision`、`package_manifest_sha256` | `phase_timings_seconds.payload_verification`、`phase_timings_seconds.source_restore` 與退出碼 |
| 部署準入 | 同一 manifest、`daemon_id_sha256`、各項 `checks` | `phase_timings_seconds` 的素材、私有設定與主機秒數，記下 `blocked` 的 `code` |
| 映像載入與核對 | 比對同一 `daemon_id_sha256`，逐角色保留 `image_id`、`config_digest`、環境指紋、適用的 `revision` 和 Ollama 的 `repo_digest` | 自行記錄載入秒數，另記 `phase_timings_seconds.loaded_images` 與各角色的拒絕 `code` |
| 後續還原演練 | 以 `not_run` 帶交接；記錄實際 registry 存取、資料與權限、新環境搜尋、GPU 及服務結果 | 視同一場演練結果填寫耗時與 fallback |

來源還原、主機準入與映像核對三階段一律保留 `install_complete=false`。

## 容器或主機重新啟動後

主機重開、Docker daemon 重啟或 `docker restart` 後，Docker 依 `restart: unless-stopped`
在同一批容器裡啟動新的程序。推論、release 與 gateway 的紀錄綁定原本的程序，之後的
`start-release`、`prepare-gateway`、`switch-gateway` 等命令會拒絕；`status` 只讀本地
紀錄，看不出這種情況。確認沒有其他操作正在進行後，在路由中版本的 clean checkout
執行：

```sh
python3 scripts/depositarai.py --config "$product_config" recover-runtime
```

它先確認主機上正好是紀錄中的容器、映像與網路，再只啟動其中停止的容器（catalog、
推論、release、gateway 的順序），重跑模型暖機、兩輪搜尋與經過網站的搜尋驗收，最後
在 `state_root/runtime-epochs/` 寫入新的恢復紀錄；原紀錄與收據都不改寫，之後的命令
依這份紀錄辨認重新啟動後的程序。成功時輸出 `status=runtime_recovered`，
`recovered_layers` 列出程序改變的層；之後 `status` 為 `active_recorded`，並在
`runtime_epoch` 顯示這次恢復。驗收會送出幾次真實搜尋，期間其他搜尋可能收到 429。
沒有任何重新啟動時執行也安全，只是再驗收一次。

出現不明的容器或 project、映像或網路改變、紀錄缺漏、切換未收尾或其他命令中斷時，
命令在改動前拒絕。配方改變後留下的舊 catalog slot 仍在執行時也會拒絕
（`runtime_recovery_project_unknown`）；先依上文以 `stop-catalog` 停止，再重新執行。
被 restart policy 自動重啟過的容器（例如 OOM 後）也會拒絕，須先查明原因，再以
`docker stop` 停下該容器後重新執行。若要停 gateway 且已啟用 native 公開入口，先
[停用入口並解除共用網路](#stop-native-public-entry)。需要停整組服務時，依
[人工維護停用](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#人工維護停用)
以 Compose `stop` 停用，恢復時同樣執行 `recover-runtime`。若維護前停了 native
公開入口，等 `recover-runtime` 成功且私有網站正常後
[重啟入口、恢復 HTTPS 並驗收](#restore-native-public-entry)。`start-inference`、
`start-release` 或 Compose `up`／`start` 不能代替它。硬體故障、GPU 裝置更換與
state 目錄遺失不在此範圍。步驟與拒絕代碼見
[重新啟動後恢復 runtime](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#重新啟動後恢復-runtime)。

<a id="diagnose-operation-failure"></a>

## 失敗時先看什麼

1. 停止提交後續變更，保留 stderr、使用的 Git revision、私有設定與 state。
2. 先執行下列本地查詢；它不呼叫 Docker、GPU 或線上服務。

   ```sh
   python3 scripts/depositarai.py --config "$product_config" status
   ```

3. 核對 `operations` 與 `recovery_reasons`。有 `started` 收據時，同一 state 的產品
   變更命令都會拒絕；已捕捉的 `failed` 則須依各步驟的
   native 證據判斷。先依[故障診斷與人工停用](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#故障診斷與人工停用)
   選擇 checkpoint 續跑、匯入 inventory 核對或人工診斷，不刪狀態後重試。

`status` 區分 catalog 準備（`staged`）、部分應用準備（`partially_prepared`）、
本地啟用已記錄（`active_recorded`）及需要診斷的失敗或中斷（`recovery_required`）。
`active_release` 只顯示核對過的本地啟用身分；`runtime_verified` 一律為 `false`，
不代表網頁或模型健康。沒有本地啟用身分也不表示服務一定停止。

若啟用已發布指標，之後卻無法補寫完成收據，錯誤會保留 `active_changed=true`
並要求恢復診斷；若無法確定指標是否發布，則為 `active_changed=null`。兩種情況都
須核對實際路由；missing pointer 或 `active_changed=false` 也不表示沒有流量。

容器或主機重新啟動後，依上文〈容器或主機重新啟動後〉執行 `recover-runtime`；
`start-inference`、`start-release` 不能當作 restart 命令。成功的後續操作不會清除
其他命令的歷史失敗，`status` 與 `up-private` 仍可能要求診斷。

若 CLI 回報 Docker client 錯誤碼，依
[錯誤碼說明](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#共用-docker-client-錯誤碼)
定位失敗類別；服務狀態與恢復方式仍須依 state、操作收據及現場檢查判斷。

查詢參數時使用 `python3 scripts/depositarai.py --help` 或子命令的 `--help`。
使用搜尋介面請看[搜尋使用說明](using-search.md)；調整程式與文件請看[開發與文件](development.md)。
