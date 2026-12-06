# 部署與維護

目前的正常部署方式是在同一台已備好模型與 GPU 的 Linux 主機上進行私有試用。
`up-private` 串接資料準備與首次私有網站啟用；主機軟體與模型須預先備妥。
更新與回退採「先停止、再以另一版本啟用」，期間網站會中斷（見下方）。
以下命令都在 repository 根目錄，以操作帳號執行。

文件描述來源提供的操作；GitHub `main` 不代表正在服務的版本。確認網站能力時，
須核對實際 release 與所綁定的 catalog；候選程式、資料或測試完成，都不會自動切換線上服務。

## 先準備主機與設定

- 準備 Docker、Compose 及 NVIDIA container runtime，操作帳號須能使用 Docker。
- 準備四張互不重疊的 GPU：scope 使用一張、planner 使用兩張、reranker 使用一張。
- 將固定版本的模型放入專用目錄，預留索引、metadata、模型副本及交付包的空間。
- 使用已提交且沒有未提交修改的 checkout；整個準備流程使用同一版本與設定。

從 `deploy/env/product.example.json` 複製設定到 Git 外，調整 `state_root`、三個
模型目錄及 GPU UUID。產品設定固定為 `schema_version: 2` 與
`catalog_storage: "docker-volume"`；OpenSearch 索引放在 Docker daemon 管理的本機
named volume，metadata、配置、憑證及模型另存於私有目錄。
設定與 state 須由操作帳號擁有；模型目錄可由 root 或操作
帳號擁有，須可讀且不可由群組或其他使用者寫入。各目錄須彼此不重疊，不能指向
repository、home 根目錄或 symlink；設定檔設為0600，state 使用私有目錄。
範本的路徑與 UUID 都要替換，不能直接當成可用設定。

以下使用同一個設定路徑：

```sh
product_config=/absolute/path/product.json
python3 scripts/depositarai.py --config "$product_config" doctor --deep
```

`doctor` 核對主機、儲存與模型條件，`--deep` 另外讀取大型模型的 SHA256。
回報 `blocked` 時，先修正列出的條件；它不會代為下載模型或調整主機設定。

## 首次啟用私有網站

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
既有網站的更新與回退見下一節，公眾 OIDC 入口須另行管理。

若輸出 `status=checkpoint` 且退出碼為2，表示向量預算用完；本輪不繼續建置應用
映像、啟動 GPU 或啟用網站。保持同一來源、設定與 candidate，以 `build-vectors`
直接續跑，完成後依分段流程繼續。重新執行 `up-private` 會先同步 metadata，
範本的 TTL 為0，可能下載新的資料；要重新 staging 同一輸入，使用原本已保留且
身分相符的 `--snapshot`。詳見下方的故障處理。
先前只完成資料準備而尚未啟用網站時，相容且完整的 catalog 可核對後重用，
不必重建向量。

使用已下載快照時：

```sh
python3 scripts/depositarai.py --config "$product_config" up-private \
  --snapshot /absolute/path/datasets.jsonl.gz
```

這會離線重新驗證、建置 metadata，不使用 TTL cache，也不確認來源網站目前是否
仍公開。`--force` 只略過同步的 TTL；`--max-passes` 與 `--wall-seconds` 限制向量
階段，不是整個啟用流程的時限。`--catalog-revision` 可指定資料配方相容的原始
catalog 版本；它不略過相容性或收據檢查。

逐步的 `stage-catalog`、`build-images`、`prepare-secrets`、`start-inference`、
`prepare-query`、`start-release`、`prepare-gateway` 與 `activate-gateway` 仍可用於
診斷及明確的分段操作，參數與前置條件見
[產品 CLI 參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md)。

## 更新到新版本與回退

只改 API、BFF 或前端時，新版本沿用已 staged 的 catalog、查詢權限與推論服務，
不必重跑 `stage-catalog`、`prepare-query` 或 `start-inference`。新版本在舊版本
旁邊啟動、準備好自己的入口設定並通過驗收後，才把網站切過去；網站只在
`switch-gateway` 換 gateway 的幾秒內中斷，舊版本繼續執行，可隨時切回。
在新版本的 clean checkout 中依序執行：

```sh
cli="python3 scripts/depositarai.py --config $product_config"
$cli build-images
$cli start-release
$cli prepare-gateway
$cli switch-gateway
```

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
  然後讓舊 gateway 在 30 秒內處理完進行中的請求再停止，啟動新版本的 gateway、
  重新載入路由並跑一次搜尋驗收，最後改寫 `active.json`。中斷時間是舊 gateway 停止
  到新路由載入為止，不含驗收：沒有進行中的請求時約 2 秒的 Docker 命令，舊
  gateway 正在處理的最長請求會加在上面。輸出的 `phase_timings` 以
  `gateway_outage` 記錄總時間，`gateway_outage_stop`、`_exchange`、`_start`、
  `_ready`、`_proof`、`_route` 記錄各段，各段內容見
  [切換 gateway](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#切換-gateway)。
- 新版本啟動與驗收期間，舊版本的搜尋與新版本的驗收共用模型，回應會暫時變慢。
- 回退：在舊版本的 clean checkout 只執行 `$cli switch-gateway`，不必
  `build-images` 或 `prepare-gateway`。舊版本一直在執行，不必重新啟動；兩個方向的
  切換可以重複。確定不再回退後，在新版本執行
  `$cli stop-release --release OLD_RELEASE_SLOT --end-rollback` 停止舊版本。
  沒有 `--end-rollback` 時，`stop-release` 對可切回的版本回報
  `teardown_release_previous`。
- 舊版本還在待命時，不能再啟動第三個版本（`release_peer_standby_recorded`）；
  先結束回退期。
- 第一次更新到支援切換的版本時，gateway 的健康檢查設定改變，`start-release` 會回報
  `release_peer_profile_incompatible`；這次改用停機順序。舊版本沒有
  `switch-gateway` 時，回退也用停機順序。
- 推論配方改變時，先停網站再更新（停機順序）。`build-images` 在網站停止之前執行，
  它的輸出 `inference_slot` 說明這個版本是否需要新的推論服務：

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

  ```sh
  $cli build-images
  $cli stop-gateway
  $cli stop-release --release OLD_RELEASE_SLOT
  $cli stop-inference --inference OLD_INFERENCE_SLOT
  $cli start-inference
  $cli start-release
  $cli prepare-gateway
  $cli activate-gateway
  ```

- slot 名稱是 `state_root` 下 `releases/` 或 `inference/` 的目錄名。
- `stop-inference` 要在 `stop-release` 之後執行；舊 release 仍連著推論服務時，它回報
  `teardown_inference_clients_attached`。
- `start-inference` 在推論配方未變時直接重用現有服務。漏了 `stop-inference` 時，它
  回報 `inference_recorded_slot_holds_gpu`，輸出的 `inference_slot_to_stop` 就是要
  停止的 slot；停止後再重跑。GPU 上有不屬於任何已登記 slot 的程式時，仍回報
  `inference_gpu_ownership_blocked`，須先查明那個程式，不能用停止 slot 解決。
- 換上新的 catalog 時，網站照常服務期間先準備新的 catalog slot，再依上面的方式在
  舊版本旁邊啟動並切換。來源資料更新時 `refresh-catalog` 自動執行這一串（見下方
  「每日更新 catalog」一節）；新版本改了 catalog 的產生來源時，
  `build-images` 在網站停止之前回報 `product_release_candidate_source_changed`，
  須手動從完整的 `stage-catalog` 開始。`build-vectors` 只在 `stage-catalog` 回報
  `checkpoint` 時才需要：

  ```sh
  $cli stage-catalog
  $cli build-vectors
  $cli prepare-query
  $cli build-images
  $cli start-release
  $cli prepare-gateway
  $cli switch-gateway
  ```

  新的 catalog slot 還沒有查詢權限，`start-release` 讀不到就會拒絕，所以先執行
  `prepare-query`。這時還沒有 release 連上新的 slot，所以 `prepare-query` 可以通過。
  現役 release 連著的 slot 會被 `prepare-query` 以
  `catalog_runtime_network_peers_changed` 拒絕；只改程式時本來就不需要重跑它。
- 新版本須能核對舊版本的 catalog 才能在它旁邊啟動。新版本改了 catalog 的產生來源
  時無法核對，`start-release` 在啟動任何服務之前回報
  `release_peer_catalog_unverified`；這時 `build-images` 之後改用上方的停機順序，
  從 `stop-gateway` 開始。
- 新的 catalog slot 開好後，舊 slot 的 OpenSearch、Fess 與 embedding 容器繼續執行、
  占用記憶體；切換後兩個 catalog 同時執行到舊 slot 停止。`switch-gateway` 或
  `activate-gateway` 成功、舊版本已停止（切換後以 `--end-rollback` 結束回退期），
  且確定不再回退到舊 slot 後，停止舊 slot：

  ```sh
  $cli stop-catalog --catalog OLD_CATALOG_SLOT
  ```

  slot 名稱是 `state_root` 下 `catalogs/` 的目錄名；`status` 的 `catalog_slots` 列出
  全部 slot 與已停止的 slot。仍被路由中或待命的版本、任何 release 或候選紀錄使用的
  slot，命令在改動前拒絕。它只停止容器，容器、網路、索引資料與 slot 紀錄都保留，
  重複執行是安全的；目前沒有重新啟用的命令，回到舊配方的命令會因容器未執行而拒絕。
  沒有停止的舊 slot 會在主機重開後被 Docker 帶起來，讓 `recover-runtime` 拒絕。
  拒絕代碼見
  [停止舊 catalog slot](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#停止舊-catalog-slot)。
- 用停機順序回退時，在舊版本的 clean checkout 執行同一串命令（包括第一步
  `build-images`），並停止新版本的 release slot；推論配方不同時，`to_stop` 指出
  新版本的推論 slot。舊映像仍在時，`build-images` 只
  重新核對；略過它的話，舊版本的 `start-inference` 會看到新版本的映像紀錄而失敗。
- 舊版本若還沒有停止命令，先用新版本執行 `stop-gateway`、`stop-release` 與
  `retire-receipts`，再到舊版本從 `build-images` 開始執行；舊版本不認得停止命令的
  收據。

停止命令只移除 Docker 標記為該 Compose 專案的容器與網路，並拒絕仍在使用中的
目標：gateway 正在路由或已準備路由的 release、仍有 release 連線的推論服務，以及
網路上有其他容器時。被停止服務的紀錄會移到 `state_root/retired/`，不會刪除。

操作收據累積到 128 份後，新的操作會被拒絕；處理完失敗原因後，執行
`retire-receipts`，把已完成與失敗的收據移到 `retired/`。其他命令仍會讀取的收據
會保留：支撐現役網站的啟用收據、所有 API key 建立紀錄，以及目前 candidate 的匯入
紀錄。有中斷中的操作時，命令會拒絕。

`build-images` 為每個建置過的版本在 `state_root/image-builds/` 保留一組來源與建置
紀錄，最多 16 個版本；滿了之後，新版本的 `build-images` 回報
`image_staging_retention_limit`。`status` 的 `image_sources` 顯示目前的數量
（`staged`）與上限（`limit`）。停止舊版本（`stop-release`、`stop-inference`，或結束
回退期的 `stop-release --end-rollback`）之後，或 `build-images` 回報上限時，執行：

```sh
$cli retire-images
```

它把沒有任何紀錄仍在使用的版本連同紀錄移到 `state_root/retired-images/`，不刪除；
輸出的 `kept` 列出保留的版本與使用它的紀錄。仍在使用的一律保留：最新的映像候選、
路由中的版本、每個 release 與推論服務的建置版本（推論服務可能沿用較舊版本建置的
映像），以及回退期間待命的舊版本。被保留的版本本身就占滿 16 個時，先停止不再需要
的 release 或推論服務。有中斷中的操作、切換紀錄未收尾，或建置中斷留下不完整的來源
時，命令拒絕且不移動任何東西；錯誤碼見
[產品 CLI 參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#映像來源保留)。

### 切換中斷時

`switch-gateway` 在停止舊 gateway 之前寫下 `gateway-switch/` 紀錄，成功後才移走。
程序被中斷或某一步失敗時，紀錄留下，`status` 回報
`recovery_reasons=["gateway_switch_open", ...]`；其他 gateway 與 release 命令都會
拒絕，`switch-gateway` 也不會自動重試。程序被 Ctrl-C 或強制終止時，操作收據
還停在 `started`，處理方式相同。先決定由哪個版本服務，再在該版本的 clean
checkout 執行一次：

```sh
# 完成切換：在新版本的 checkout
$cli switch-gateway --resume
# 放棄切換：在舊版本的 checkout
$cli switch-gateway --abort
```

兩個命令讀切換紀錄、兩份入口設定、`active.json` 與實際的 gateway 容器，判斷切換
停在哪一步，重新完成切換的全部檢查後才動 gateway：

- 要服務的版本的 gateway 仍在執行（放棄時舊 gateway 還沒停，或完成時新 gateway
  已啟動）：保留這個容器，重新載入路由並重跑搜尋驗收，網站不中斷。
- 另一個版本的 gateway 仍在執行：在它服務時完成檢查，之後才換 gateway，中斷只有
  幾秒。
- 沒有 gateway 在服務：網站已經停止，須等檢查（含模型與 catalog 核對）完成才重新
  開站。

成功的結果與一般切換相同：新的啟用紀錄與 `active.json` 生效，切換紀錄移到
`retired/NNNN-switch/`。原先失敗的切換收據仍在，`status` 回報 `operation_failed`；
確認網站正常後執行 `retire-receipts`；被中止的切換收據會先記為失敗，同樣留到
那時。`--resume` 或 `--abort` 失敗時紀錄仍保留，可再執行任一個。各步驟的處理與拒絕代碼見
[切換 gateway](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#切換-gateway)。

紀錄被改動、出現別的版本或不明的 gateway 容器時，兩個命令都會在改動前拒絕。只有
這時才用最後手段，網站會停止到重新啟用完成：

```sh
$cli stop-gateway
$cli stop-release --release SLOT_NOT_KEPT
$cli prepare-gateway
$cli activate-gateway
```

`stop-gateway` 把 gateway、兩份入口設定、切換紀錄與 `active.json` 一起移到
`retired/`；兩個 release 仍在執行，停止不保留的那個，再在保留版本的 checkout 走
首次啟用。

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

## 撤下不再公開的資料

封存的 catalog 不會隨來源改變。來源撤下或轉為私有的資料集，由撤下清單立即從
搜尋結果與 AI 摘要排除，不必重建 catalog：

- `check-visibility` 查證來源並更新清單；可依範例安裝成每小時一次的 systemd user timer。
- `withdraw-dataset --dataset-id UUID` 處理人工撤下請求，`restore-dataset` 恢復。
- `status` 的 `withdrawals` 顯示目前清單與最近一次檢查。

判定規則、最長延遲與故障處理見
[資料新鮮度與撤下](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)。

## 每日更新 catalog

來源新增或修改的資料要等 catalog 重建才搜得到。`refresh-catalog` 每天同步一次；
搜尋文件有變更、且消失或修改的筆數在門檻內時，先在現役網站旁準備新 catalog 與新
release，再切換 gateway（網站只在交換 gateway 時中斷，摘要記錄實際秒數），最後
停止舊 release 與舊 catalog slot。推論服務也要換時改用停機順序。沒有變更、
product lock 被占用、變更超過門檻或任何一步失敗時都會停下，不重試。可依範例安裝
成每日一次的 systemd user timer；安裝條件、最長延遲、停用與故障處理見
[資料新鮮度與撤下](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md#每日更新-catalog)。

## 管理共用模型的後端權責

後端程式更新前，先把已驗證的模型服務與現役 API 登記為獨立權責。
以 `deploy/env/provider-control.example.json` 建立新的私有 control 設定，
再從既有交付紀錄取得 bootstrap 與其外部摘要：

```sh
python3 -I -S -B scripts/depositarai.py adopt-backend-provider \
  --control-config /absolute/private/provider-control.json \
  --bootstrap /absolute/private/provider-bootstrap.json \
  --expected-bootstrap-sha256 "$bootstrap_sha256"

python3 -I -S -B scripts/depositarai.py check-backend-provider \
  --control-config /absolute/private/provider-control.json
```

這兩個命令使用獨立的 control 設定。Adopt 核對既有來源、映像、資料權限、模型與
TLS，完成後才建立新的 immutable records；不啟動模型或切換入口。Check 重新核對
provider 與已登記的完整 API clients；遇到未完成操作會拒絕，不會自行清除或修復。

正常 CPU 候選使用 schema2 的 `deploy/env/shared-backend.example.json`，
明確指定 control 與 catalog。Bootstrap 結構、權責與候選操作見
[共用後端參考](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SHARED_BACKEND.md)。
完成 provider 接管與兩端新來源 writer 登記後，API／TLS／VM binding 的換版、
回退及 rollback CPU backend 退休，使用[後端更新流程](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/BACKEND_UPDATE.md)。
它保留既有模型、catalog、HTTPS origin、前端映像與 env；模型或資料配方遷移、
公眾入口切換及重開機復原仍使用各自的維護流程。

## 連線與試用

`up-private` 完成後，請在主機上開啟 `http://127.0.0.1:18083`，
實際搜尋、追問及建立新搜尋，確認使用流程正常。

遠端試用可從自己的電腦建立 SSH tunnel，將 `user@your-server` 換成連線目標：

```sh
ssh -N -L 18083:127.0.0.1:18083 user@your-server
```

保持連線，再於自己的瀏覽器開啟同一網址。這是私有試用入口；提供公眾使用時，
需另外配置選用的 APISIX／OIDC 入口、登入供應者、網域及 HTTPS。
其 `prepare-public-entry`、`up-public-entry`、`update-public-entry`、
`rollback-public-entry` 使用獨立的 `--entry-config`，
管理 CPU 入口及配額，不是整套模型／catalog 的更新工具。

## 打包交接與離線核對

資料與映像準備完成後，指定新的目的目錄及已核對的 Gitleaks 執行檔：

```sh
python3 scripts/depositarai.py --config "$product_config" package-product \
  --destination /absolute/path/packages/product-v1 \
  --scanner /absolute/path/tools/gitleaks
```

目的目錄須尚未存在，其父目錄由操作帳號擁有且為0700。
包內包含來源、metadata、映像及固定模型；真實設定、key與現役索引不在包內。
不要加 `--external-models` 來製作完整交接包，該選項會省略模型內容。

接收者可以核對素材並將來源還原到新目錄；預期版本與 manifest SHA256 應由
交接者另外提供，不從待驗的包自行取值當信任依據：

```sh
python3 scripts/depositarai.py restore-product \
  --package /absolute/path/packages/product-v1 \
  --expected-revision EXPECTED_REVISION \
  --expected-manifest-sha256 EXPECTED_MANIFEST_SHA256 \
  --destination /absolute/path/restored-source
```

`restore-product` 不使用 `--config`，不載入映像或啟動服務；大型素材仍留在原包，
須持續保留。真正移到另一台主機時，仍需重新準備主機與驗證部署。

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
`docker stop` 停下該容器後重新執行。需要停服務時，依
[人工維護停用](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#人工維護停用)
以 Compose `stop` 停用，恢復時同樣執行 `recover-runtime`；`start-inference`、
`start-release` 或 Compose `up`／`start` 不能代替它。硬體故障、GPU 裝置更換與
state 目錄遺失不在此範圍。步驟與拒絕代碼見
[重新啟動後恢復 runtime](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#重新啟動後恢復-runtime)。

## 失敗時先看什麼

1. 停止提交後續變更，保留 stderr、使用的 Git revision、私有設定與 state。
2. 先執行下列本地查詢；它不呼叫 Docker、GPU 或線上服務。

   ```sh
   python3 scripts/depositarai.py --config "$product_config" status
   ```

3. 核對 `operations` 與 `recovery_reasons`。有 `started` 收據時，同一 state 的產品
   變更命令都會拒絕，包含 `reconcile-index`；已捕捉的 `failed` 則須依各步驟的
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
