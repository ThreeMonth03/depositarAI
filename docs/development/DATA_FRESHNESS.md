# 資料新鮮度與撤下

Release 使用的 catalog 是某次完整掃描的封存快照；重建並切換之前，它不會隨來源改變。
這份文件說明各層資料何時可能過期、如何判定新增、變更與消失、每日排程如何換上新的
catalog，以及已知的撤下如何不必重建 catalog 就生效。命令細節見
[產品 CLI](PRODUCT_LIFECYCLE.md)。

## 各層多久更新

| 資料 | 更新方式 | 最長預期延遲 |
|---|---|---|
| Dataset／resource metadata | `refresh-catalog` 每日排程：`sync` 匿名完整掃描兩次，核對後封存；搜尋文件有變更時在新 slot 重建 catalog，在旁邊啟動新 release 後切換 gateway（見[每日更新 catalog](#每日更新-catalog)） | 正常排程約 1 天 16 分鐘加一次執行時間，合計約 36 小時 16 分鐘內；例外見[最長延遲](#最長延遲) |
| CSV 欄名、PDF 節錄 | 離線 `profile-resources` 擷取。每日同步沿用現役 catalog 內符合來源身分的摘要 | 新摘要須在離線擷取後隨 catalog 上線。每日同步依來源 metadata 核對身分 |
| Metadata TTL cache | `cache_ttl_seconds`，0–3600 秒 | 只重用先前觀測，不代表重新查過來源 |
| 撤下清單（自動） | `check-visibility`，範例 timer 每小時一次 | 設定上限約 70 分鐘（見下） |
| 撤下清單（人工） | `withdraw-dataset` | 下一個搜尋請求 |

自動撤下的 70 分鐘是設定值相加：間隔 1 小時、最多 5 分鐘隨機延遲、單次最多 5 分鐘。
它不是實測值，也只在檢查實際執行時成立：部署占用 product lock 時該次會跳過，
來源故障時清單不變，兩者都會再延後一個間隔。來源不提供資料被移除的時間，所以即使
檢查抓到真實的撤下，也算不出實際延遲；要實測，需要在已知時間撤下一筆測試資料。

## 每日更新 catalog

`refresh-catalog` 串接既有命令，把來源的新增與修改帶進搜尋。每一步都是原本的
命令與收據。更新步驟共用一把 product lock。旁啟驗收失敗後，排程先寫入失敗收據，
釋放 lock，再以 `stop-release` 獨立取得 lock 並核對失敗 release 的啟動身分。

手動執行與排程都使用路由中版本的 clean checkout。將 `product_config` 設為該版
私有設定。使用下列命令前，先依[安裝前的檢查](#安裝與停用)確認資源及回退窗口。

```sh
python3 scripts/depositarai.py --config "$product_config" refresh-catalog \
  --max-missing 20 --max-changed 200
```

| 選項 | 用途 |
| --- | --- |
| `--max-missing`、`--max-changed` | 預設 20、200，兩者範圍均為 0–100000。超過任一門檻即暫停。 |
| `--inference-policy` | 預設 `shared-only`。人工操作可用 `allow-outage` 允許停站更換已知的舊推論 slot。 |
| `--deadline-seconds` | 無預設值，指定整次更新的時間預算（正整數秒）。 |
| `--profile-set`、`--profile-file`、`--profile-baseline-bundle` | 顯式匯入同 `sync`，基準 bundle 只與 `--profile-set` 搭配。 |
| `--max-passes`、`--wall-seconds` | 預設 16、7200，只限制向量階段。 |

### 換上新 catalog 的順序

資料改變就是新的 bundle，而 `stage-catalog` 依 bundle 開新的 catalog slot（slot
名稱是 bundle 與配方 revision 各取前 12 碼），一個 slot 只封存一份 bundle。新
release 使用新 slot，在路由中的 release 旁邊啟動，兩者共用推論服務、各自使用自己的
catalog。配方與推論 slot 相同時可以並行完成重建和驗收，交換 gateway 容器時仍有
短暫中斷。每個 catalog 只登記自己的 release，各項保護見
[兩個 release 使用不同 catalog](PRODUCT_LIFECYCLE.md#兩個-release-使用不同-catalog)。

1. **檢查**：讀取本地紀錄。Metadata runs 滿額時先退役最舊且未被引用的 run，
   再確認 catalog slot 容量。Catalog 滿額時，在同一把 product lock 內嘗試
   退役一個 slot，再執行預檢。若收據容量不足，執行 `retire-receipts`，
   再因未完成候選或容量不足而暫停（代碼見下表）。
2. **同步**：以路由中的 bundle 為基準執行 `sync`（略過 TTL）。搜尋文件沒變就結束；
   變更超過門檻也結束。這兩種情況都不把新快照寫成候選，路由中的版本仍可由
   `recover-runtime` 恢復。
3. **準備**（網站照常服務）：`stage-catalog` 其餘步驟（不再同步）在新 slot 匯入並
   建立向量；內容相同的文件可沿用其他 slot 在 `prepare-query` 時匯出的向量。再執行
   `prepare-query` 與 `build-images`。
4. **切換**（推論 slot 不變時）：`start-release` 在舊 release 旁邊啟動新 release 並
   完成模型與搜尋驗收，`prepare-gateway` 準備待命 gateway，`switch-gateway` 讓舊
   gateway 處理完進行中的請求後換成新的。網站只在交換 gateway 時中斷，摘要的
   `outage_seconds` 是 `switch-gateway` 量到的這段時間。之後以
   `stop-release --end-rollback` 停止舊 release，結束回退期。
5. **停止舊 slot**：`stop-catalog` 停止舊 release 使用的 catalog slot；資料與紀錄
   保留。

每日同步先驗證現役 bundle 的 manifest 與資源摘要 artifact 的 SHA-256。候選中同一
dataset UUID 下的同一 resource ID，須有一致的下載 URL、大小、檔案修改時間
（`last_modified`）與宣告格式。前後的檔案修改時間都須是有效的 ISO 日期時間，
並比對原值。這些欄位缺漏或無法驗證時，候選不帶該摘要。CKAN
提供的資源 `hash` 或 `metadata_modified` 有差異時也捨棄舊摘要。新的資源和缺少摘要
的資源沿用宣告格式與副檔名的判定，證據不足時標為待確認。排程只讀快照，原始檔案的
擷取由 `profile-resources` 負責。沿用時原樣保留已驗證的欄名、節錄與索引文字，並隨
候選更新資源顯示名稱與頁面連結。若摘要 artifact 損壞，同步失敗並保留現役版本。

人工指定 `--profile-set` 或 `--profile-file` 時，沿用既有的顯式匯入與快照驗證流程。

`build-images` 指出推論 slot 要換時，排程以 `refresh_inference_slot_changed` 暫停。
新 catalog 已準備好，現役 gateway、release 與推論服務繼續運作。確認設定後，由操作
人員決定是否安排[停機維護](../guide/operations.md#更新到新版本與回退)。

候選映像準備完成後，排程會檢查剩餘時間是否足夠啟動 release、切換 gateway 並停用
舊版本與 slot。允許推論停機時，預檢使用排程剩餘時間，並在首次停止服務前重新核對
維護預算。時間不足時，在啟動 release 或開始停機維護前以
`refresh_cutover_deadline` 暫停，保留已準備的新 catalog 供人工接續。

從開始啟動新 release 到舊 slot 停止，兩個 release 與兩個 catalog 同時執行，比平常多
一份 catalog 與一份 CPU release 的記憶體。換版完成後排程立即結束回退期，不保留
回退。

### 安全規則

- 兩次掃描各自檢查筆數容差，兩次都掃到的資料集必須有相同的完整 metadata。
  如果唯一的差別是有 1–10 筆資料集只出現在其中一次，`sync` 會依 UUID 逐筆匿名
  查詢 `package_show`，沿用掃描的請求間隔和時限。每筆都須是公開且有效的 dataset，
  而且與掃描取得的同一筆資料一致，才會依原順序合併封存。查無資料、已撤下、
  轉為私有或內容不符，都會讓該次掃描組失敗。在同次同步中，即使後續兩輪都掃到
  這筆資料，也須再次逐筆查證成功，才可收錄。
- 逐筆查詢比對 catalog 建置時儲存的正規化內容，包括身分、標題、描述、備註、
  作者與維護者、組織、標籤與群組、關鍵字、語言、資料類型、授權、時間、空間、
  資源與推導欄位。也比對沿用資源摘要所需的原始欄位（`id`、`url`、`format`、
  `size`、`last_modified`、`hash`、`metadata_modified`）。資料集與資源的
  `tracking_summary` 會隨 CKAN 查詢方式不同，不影響比對。
  成功時，`source_count_checks` 的第二筆檢查以 `reconciled_ids` 記錄查證筆數。
  查證的 UUID 存在該次執行目錄的私有 `reconciliation.json`。
- 每日同步遇到暫時性來源錯誤或掃描不一致時，最多重試兩次。每次都從頭完成兩次
  掃描並比對結果。掃描不一致時，第一次重試隨機等待 120–150 秒，第二次等待
  240–270 秒。扣除等待後須有足夠時間完成一組掃描，才會重試。其他暫時性錯誤
  的兩次等待分別為 0.5–1 秒及 1–2 秒。每日同步的下載與重試等待最多用
  1150 秒，另保留 95 秒供本機快照及兩份 bundle 建置與驗證。
  整次更新的 `--deadline-seconds` 若更早到期，兩個階段都受它限制。
  每個 HTTP 請求有一個絕對期限，涵蓋 DNS、建立連線、TLS、標頭與完整回應本文，
  最多 30 秒，並受共用預算限制。收到合法 `Content-Length` 後若提早斷線，視為
  暫時性連線錯誤。格式、重複鍵和大小限制錯誤立即停止。
- 重試用盡或其他步驟失敗時，更新以 1 結束，保留資料與收據供診斷。只有在候選發布前
  確定現役未變的失敗，後續排程才能繼續。更新沒有自動回退。
  同步結果與失敗收據的 `retry_reasons` 記錄每次觸發重試的嘗試編號（從 1 起算）、
  錯誤代碼及該次嘗試耗時（秒，未計入退避）。
- `shared-only` 模式下，`switch-gateway` 前失敗時舊網站繼續服務。交換本身失敗
  時依 journal 復原。交換成功後才執行 `stop-release` 和 `stop-catalog`，清理
  失敗時新網站繼續服務。
- 人工用 `allow-outage` 更換推論 slot 時，命令先完成共用預檢。只有通過才執行
  `stop-gateway`、`stop-release` 與推論更換。若 native 公開入口仍連著 gateway，
  改用 `shared-only` 準備候選，等命令暫停後依
  [停機順序](../guide/operations.md#gateway-outage-order)預檢及更換。先保持入口運作，
  等手動預檢通過再解除連線。停機後失敗時，讀取 `update-preflight.json` 的
  `recovery` 和摘要的 `site_offline`，依[停機後的回復](../guide/operations.md#停機後的回復)接續。
- Product lock 被占用時（例如手動部署進行中），該次回報 `skipped` 並以 0 結束，
  不等待也不寫摘要。
- 消失的資料集超過 `--max-missing`（預設 20）、修改的超過 `--max-changed`（預設
  200），或資料集數量多出一倍時，暫停並以 1 結束。差異以帶上可沿用摘要後的候選
  搜尋文件計算。原樣沿用的摘要不增加修改數，失去摘要且搜尋文件有變的資料集計入門檻。
  已撤下的資料仍由撤下清單處理。
- 只在路由中版本的 clean checkout 執行，所以只更新資料，不會順便換上新程式。

### 最長延遲

範例 timer 每天 04:00（台北時間）排程，最多加 15 分鐘隨機延遲和 1 分鐘的 timer
精度窗口。在主機與 user manager 持續運作、下次排程成功的條件下，剛錯過一次同步的
變更，約在 1 天 16 分鐘加一次執行時間內可搜尋。向量階段預設預算是 2 小時，整次
service 的啟動逾時為 12 小時，所以這些設定相加約為 36 小時 16 分鐘。
主機關機、lock 被占用或略過排程時，至少等下一個可執行的週期。來源異常、暫停、失敗
或向量 checkpoint 都可能讓延遲超過此值。執行期間 `check-visibility` 也會因
product lock 被占用而跳過。見 [systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)。

### 安裝與停用

使用 systemd user timer，與[自動撤下](#安裝排程)共用操作帳號與管理方式。systemd
管理服務的時間上限、退出狀態與 journal，並提供 `list-timers` 查看下次執行時間。
以產品操作帳號安裝[服務](../../deploy/systemd/depositarai-catalog-refresh.service.example)
與[排程](../../deploy/systemd/depositarai-catalog-refresh.timer.example)範本。
安裝前確認：

- `status` 是 `active_recorded`，`standby_release` 為 `null`（先以
  `stop-release --end-rollback` 結束回退期），`catalog_slots` 未滿；
- 路由中版本的 clean checkout、產品設定與適用的 Python 都能由該帳號讀取或執行。
  該版本的 `refresh-catalog --help` 須有 `--inference-policy` 與
  `--deadline-seconds`。自動執行跨登出
  或開機時，先用 `loginctl show-user "$USER" -p Linger` 確認
  `Linger=yes`。需要開啟時由主機管理員處理；
- 排程時間沒有產品以外的 GPU 程序（例如研究工作），主機也沒有接在 release 上的
  其他服務，例如舊的同主機獨立[公眾入口](PUBLIC_ACCESS.md)（`stop-release` 回報
  `teardown_network_shared`）。切換時這些情況讓切換前的步驟或切換後的
  `stop-release` 失敗，網站狀態依摘要的 `site_offline` 判斷（見下）。
  [辦公室 HTTPS 邊緣入口](../guide/operations.md#office-edge-tls)隨 native gateway 路由，
  catalog 切換可沿用既有的邊緣設定。

先將 `source_checkout` 設成路由中版本的 checkout 絕對路徑。編輯 service 時，
把 `WorkingDirectory` 與 `ExecStart` 的範例路徑換成實際 checkout、產品設定與
Python 路徑；升級路由中程式後也要更新 service。門檻依站台需要設定，service 使用
`--inference-policy shared-only`，並以 `--deadline-seconds 39600` 為切換與清理預留
時間。此期限為整次 refresh 開始後 11 小時，與 12 小時的 systemd 啟動逾時保有
1 小時緩衝。調整時保留兩者之間的緩衝。

```sh
install -d -m 700 "$HOME/.config/systemd/user"
for unit in service timer; do
  install -m 600 \
    "$source_checkout/deploy/systemd/depositarai-catalog-refresh.$unit.example" \
    "$HOME/.config/systemd/user/depositarai-catalog-refresh.$unit"
done
${EDITOR:-vi} "$HOME/.config/systemd/user/depositarai-catalog-refresh.service"
systemctl --user daemon-reload
systemctl --user enable --now depositarai-catalog-refresh.timer
systemctl --user list-timers --all depositarai-catalog-refresh.timer
```

`Persistent=false`：主機在 04:00 關機時不補跑，避免開機後在任意時間換版。停用排程
用 `systemctl --user disable --now depositarai-catalog-refresh.timer`。執行中的
那一次會繼續到結束；不要 `systemctl --user stop` 它的 service：中止的步驟會留下
`started` 收據，`status` 回報 `recovery_required`，之後的排程都會暫停，
`retire-receipts`、`recover-runtime` 等命令也會拒絕，須依
[故障診斷](PRODUCT_LIFECYCLE.md#故障診斷與人工停用)處理。

### Deploy order

Catalog 配方變更需要完整重建與 stage 新的 catalog slot。#740 的縣市與語言批次
依可沿用的向量預估需重算 588 個向量。維護時以該次向量收據記錄實際重算數。

1. 發布新的 `candidate.json` 前，停用 refresh timer，等已開始的 refresh service
   自行結束。舊 release 的 refresh 會先載入候選，再判斷是否已有候選等待切換。
2. 使用與新配方相符的 release 執行 `stage-catalog`，驗證新 catalog，完成切換。
   切換若仍在等待，讓 timer 在 20:10 UTC 維持停用，直到完成路由驗收。
3. 按[切換後的設定方式](#切換版本後更新單元)更新 refresh service 的路徑與設定，
   重新載入單元後再啟用 timer。

### 切換版本後更新單元

每次切換或回退的路由驗收成功後，以排程的操作帳號編輯
`depositarai-catalog-refresh.service`。將 `WorkingDirectory` 和 `ExecStart`
中的 `scripts/depositarai.py` 絕對路徑指向已路由的 checkout，把
`ExecStart` 中的 `--config` 絕對路徑指向該版產品設定。保留原排程參數。
回退時將這三處指回已驗收的原版本與設定。重新載入後核對實際值與下次排程。

```sh
systemctl --user daemon-reload
systemctl --user show depositarai-catalog-refresh.service -p WorkingDirectory -p ExecStart
systemctl --user list-timers --all depositarai-catalog-refresh.timer
```

仍指向已停止的 state 時，refresh 會回報 `refresh_not_routed`。

### 驗證排程

1. 在測試站依上節安裝，記下路由中的 release 與 `list-timers` 的下次觸發時間。
   先開始低頻率的連續網站請求或搜尋探針，記錄時間、HTTP 結果、連線錯誤及 429。
2. 等 timer 觸發 service，透過下列指令確認觸發時間、退出結果與工作摘要。

   ```sh
   systemctl --user show depositarai-catalog-refresh.timer -p LastTriggerUSec
   journalctl --user -u depositarai-catalog-refresh.service --since today
   python3 scripts/depositarai.py --config "$product_config" status
   ```

3. 記下 `catalog_refresh.steps` 各步耗時與前後 release。若結果為 `unchanged`，核對
   檢查、容量不足時的收據退役及同步，確認 release 未變並註記這次沒有發生切換。
   若為 `refreshed`，核對新 bundle 已被路由、舊 catalog 已停止，並用探針記錄比對實際失敗請求、
   切換窗口及 `outage_seconds`。保留去識別的結果與當次 source revision。

### 舊資料保留

| 項目 | 處理 |
|---|---|
| 操作收據 | 確認本地狀態可安全退役後，若剩餘容量不足 16 份，自動 `retire-receipts`，移到 `retired/NNNN-receipts/`，為同步保留 1 份、為換版保留 15 份。即使未完成候選、catalog slot 或 metadata run 滿額而暫停，仍先處理容量，讓 `check-visibility` 能繼續寫入收據 |
| 舊 release、gateway 紀錄 | `stop-release` 與切換紀錄（停機順序為 `stop-gateway`、`stop-inference`）移到 `retired/`；每次換版增加兩個項目（停機順序三個），上限 9999 |
| 舊 catalog slot | `stop-catalog` 移除容器和專用網路，保留索引與紀錄。滿額時排程至多退役一個不再引用的較舊 slot |
| metadata cache | 每次同步在 `cache/runs/` 增加一筆。達上限 128 筆時，`refresh-catalog` 在同步前將最舊且未被引用的 run 移到 `retired/NNNN-receipts/`，只騰出下一次同步所需的空間。保留最近 16 筆、路由中／待命／可回退／候選 bundle 所引用的 run，以及未完成操作與仍在使用的收據所引用的 run。`status` 的 `metadata_runs` 顯示筆數與上限 |

沒有可安全退役的 slot 時，排程以 `refresh_catalog_slots_full` 暫停。保留規則、
退役後從快照重建和人工操作見[退役已停止的 catalog](../guide/operations.md#retire-catalog-slots)。
Metadata runs 滿額且無法安全騰出空間時，以 `refresh_metadata_runs_full` 暫停。
退役只移動 run 紀錄，快照與 bundle 仍保留。


### 結果與故障處理

取得 lock 後會在 `state_root/catalog-refresh.json` 寫入摘要，每步結束後更新；
`status` 的 `catalog_refresh` 是同一份內容。lock 被占用的結果記在當次 service
journal。`steps` 列出每步的結果（含失敗）與秒數，`diff` 是新增、
消失與修改的筆數，`sync_run` 指向 `state_root/cache/runs/<sync_run>/result.json`，
裡面有完整差異。每日同步的 `resource_profiles` 另記錄 `carried_count`（沿用的
摘要）、`missing_count`（候選內沒有摘要的資源）、`discarded_count`（未沿用的現役
摘要，含已移除的資源）。執行中被中止時停在 `status=running`。

| 結果 | 結束碼 | 意義與處理 |
|---|---|---|
| `unchanged` | 0 | 搜尋文件沒變 |
| `refreshed` | 0 | 已換上新 catalog；`replaced` 是被換下的 release 與 catalog slot |
| `skipped` | 0 | Product lock 被占用，本次未執行 |
| `paused` | 1 | 見 `reason`，下表 |
| `checkpoint` | 2 | 向量預算用完，網站未動。候選已是新 bundle，`recover-runtime` 會拒絕；以 `build-vectors` 續跑，完成後依[換上新 catalog 的順序](#換上新-catalog-的順序)執行 `prepare-query` 之後的步驟 |
| `failed` | 1 | 查看 `failed_step`、固定 `error_code` 及 `error_description`。來源下載失敗時 `retry_count` 是已開始的重試次數 |

若現役的啟用紀錄仍有效，每日更新的 `preflight` 或 `sync` 在 `site_offline=false`、
`active_changed=false`，且尚未嘗試寫入新的 `candidate.json` 時失敗，`status` 維持
`active_recorded`。`warnings` 裡的 `refresh_last_failed` 提供失敗步驟及錯誤代碼，
後續排程可繼續，直到一次 `unchanged` 或 `refreshed` 清除警告。收據退役與下載快取
屬於紀錄整理。候選已備妥但 `cutover-preflight` 拒絕停機時，現役紀錄維持
`active_recorded` 並顯示警告。後續排程以 `refresh_candidate_pending` 暫停，
等人員處理候選。開始寫入候選後失敗、其他後續步驟失敗、中止或路由狀態不明，
都需要診斷，即使網站仍在服務。只有能與每日更新摘要配對的失敗操作收據適用警告規則。
新版以摘要的 `sync_operation_id` 配對。舊版 `MetadataSourceError` 依摘要的版本與
時間查找唯一符合的收據。若舊摘要缺少代碼，警告顯示 `refresh_failure_unknown`。
舊版摘要的復原判定由仍在使用的操作收據決定。舊版退役後保留的摘要只供查閱，
不會再次暫停排程。
獨立執行的 `sync` 失敗仍依操作收據進入復原。

旁啟時 `start-release` 若驗收失敗，現役 gateway 繼續路由。清理成功會移除該次
未路由的 release 及指向它的 release 候選紀錄，新 catalog 與 query 候選可供
後續手動續用。若退役因身分變動或其他保護拒絕，服務日誌的 `cleanup` 顯示
`stop_release_refused:<代碼>`。確認失敗的 slot 和收據後再續跑。排程失敗摘要與
私有操作收據會保留 `acceptance_failure` 的階段、代碼、毫秒數，以及可用的 HTTP
狀態、排序退回或逾時分類。驗收 session 清理若也失敗，記在
`acceptance_cleanup_failure`。欄位見[私有 runtime 驗證錯誤碼](PRODUCT_LIFECYCLE.md#私有-runtime-驗證錯誤碼)。

| `error_code` | `sync` 失敗後的處理 |
|---|---|
| `source_page_missing` | CKAN 回傳空頁，但仍回報有剩餘資料。重試後仍出現時保留既有 catalog，檢查來源分頁 |
| `source_count_changed` | CKAN 回報筆數超出容差，或掃描筆數不同且無法確認缺少的資料集。從 metadata 收據的 `source_count_checks` 查看已完成掃描的差異，並等下次排程重取 |
| `source_content_changed` | 共用資料集的內容不同、逐筆查詢的內容不符，或掃描筆數相同但無法確認不同的資料集。反覆失敗時查來源更新時段與分頁一致性 |
| `timeout`、`source_http_5xx`、`source_connection_failed` | 檢查剩餘更新時限、來源可用性及網路。短暫故障可等下次排程 |
| `source_http_status`、`source_http_headers` | 檢查 HTTP 狀態、重新導向、媒體類型、壓縮與回應長度 |
| `source_tls_certificate` | 檢查來源憑證、主機信任鏈與時鐘 |
| `source_json_invalid`、`source_action_failed`、`source_page_invalid` | 分別檢查回應的 JSON（含重複鍵）、CKAN action 成功旗標與結果物件 |
| `source_record_invalid`、`source_id_order` | 分別檢查資料集或資源欄位，以及分頁是否回傳重複或未依序遞增的 ID |
| `source_page_limit`、`source_snapshot_limit`、`source_incomplete` | 檢查分頁的長度宣告及位元組上限、快照的資料集筆數與大小上限，或分頁的筆數和結果完整性 |
| `source_invalid` | 舊收據或無可用細分代碼的驗證失敗。查閱同時段的私有收據與服務日誌 |
| `clock_invalid`、`clock_reversed`、`clock_future` | 確認主機時鐘及時間同步，再核對快取的觀測時間 |
| `evidence_invalid`、`sync_invalid`、`io_failure` | 檢查現役基準、快取完整性、權限及磁碟空間 |
| `refresh_failure_unknown`、`unexpected_failure` | 查看私有的 metadata 失敗收據或服務日誌。舊摘要的代碼缺漏時，無法從摘要確定原因 |

| `reason` | 處理 |
|---|---|
| `refresh_recovery_required` | `status` 回報 `recovery_required`。檢查 `recovery_reasons`、操作收據及摘要的 `last_failure`。依[故障診斷](PRODUCT_LIFECYCLE.md#故障診斷與人工停用)處理，網站正常後以 `retire-receipts` 封存失敗收據及需復原的更新摘要 |
| `refresh_not_routed` | 沒有路由中的版本 |
| `refresh_rollback_open` | 回退期未結束；`stop-release --end-rollback` |
| `refresh_revision_not_routed` | 單元檔指向的不是路由中版本的 checkout |
| `refresh_candidate_pending` | 候選不是路由中的 bundle，例如手動 staging 或上次 checkpoint；完成或放棄那次更新 |
| `refresh_release_unrouted` | `releases/` 還有其他 release；不需要時 `stop-release` |
| `refresh_catalog_slots_full` | 見[舊資料保留](#舊資料保留)。若 `catalog_retirement.status` 為 `refused` 且 `catalog_retirement.reason` 為 `catalog_retire_bind_unverified`，依[掛載來源檢查與故障處理](../guide/operations.md#retire-catalog-slots)處理後重跑 |
| `refresh_metadata_runs_full` | 見[舊資料保留](#舊資料保留) |
| `refresh_catalog_retirement_pending` | 退役 intent 尚未完成。依[退役規則](../guide/operations.md#retire-catalog-slots)在原 daemon 接續，再確認狀態 |
| `refresh_receipts_full` | 自動退役後仍沒有同步和換版所需的容量。由操作人員檢查仍須保留的收據及 `status`，處理容量後再執行 |
| `refresh_missing_limit`、`refresh_changed_limit` | 先看 `sync_run` 的差異並確認來源正常。接受時手動執行一次並將相關門檻提高到核准的筆數，例如 `refresh-catalog --max-missing 25`；它會重新同步、重新判斷，timer 的門檻維持原值 |
| `refresh_count_anomaly`、`refresh_baseline_missing` | 確認來源及現役基準後，依[準備候選 catalog](../guide/operations.md#stage-catalog-for-release)手動更新 |
| `refresh_profiles_changed` | 人工顯式匯入的摘要改變了既有搜尋文件的 `resource_context`；確認差異後，以相同的顯式選取手動 staging |
| `refresh_inference_slot_changed` | 比對現役與計畫中的推論設定。若確定要換，在核准的維護窗口依[停機順序](../guide/operations.md#更新到新版本與回退)接續，沿用這次已準備的候選 |
| `refresh_cutover_deadline` | 現役 release 仍在服務。確認剩餘步驟能在維護窗口內完成後，沿用這次的候選，從 `start-release` 依[換版順序](#換上新-catalog-的順序)接續；若需要換推論 slot，依[停機順序](../guide/operations.md#更新到新版本與回退)接續 |

`failed` 時依 `site_offline` 判斷私有網站狀態。若人工停用了 native 公開入口，另行
確認入口容器及外層 HTTPS 轉送；等 gateway 與私有網站恢復後，才
[重啟入口、恢復 HTTPS 並驗收](../guide/operations.md#restore-native-public-entry)。

- `false`：當前路由中的網站在服務。候選可能已是新 bundle，查明原因後以細項命令
  完成剩下的步驟。`shared-only` 在切換前失敗時，可以用
  `stop-release --release NEW_SLOT` 停止旁邊已啟動的新 release。切換後若
  `stop-release` 失敗，仍在待命的舊 release 可以用 `switch-gateway` 回退。
- `true`：停機順序中網站已停止，失敗在 `stop-release` 到 `prepare-gateway` 之間。
  舊 catalog slot 仍在執行，但舊 release 可能已停止，沒有自動回到舊版本的方法。
  查明 `error_code` 後在同一 checkout 從失敗的那一步依序執行剩下的命令。
- `null`：`switch-gateway`、`stop-gateway` 或 `activate-gateway` 本身失敗，結果
  不確定；先以 `status` 與 gateway 容器確認網站是否在服務。`stop-gateway` 回報
  `teardown_network_shared` 時，若 APISIX 仍在共用網路上，先
  [停用入口並解除連線](../guide/operations.md#stop-native-public-entry)再接續停機。
  中斷的切換依
  [切換 gateway](PRODUCT_LIFECYCLE.md#切換-gateway) 以 `--resume` 或 `--abort`
  收尾。

## 身分與分類

Dataset 以 CKAN UUID 為身分，名稱和網址只是屬性；`sync` 以 UUID 與正規化 document
digest 比對，改名仍是同一筆資料的修改。資源摘要以 resource ID 綁定，見
[資源摘要](RESOURCE_PROFILES.md)。時間覆蓋範圍保留來源的年、月或日精度，不補造缺失
端點；無法確認的條件標為 `unknown`，見 [API](../API.md)。觀測時間的語意（完整掃描、
離線、舊收據）見
[metadata 與候選索引](PRODUCT_LIFECYCLE.md#metadata-與候選索引)。

資源格式證據依來源分開保存。載入封存 bundle 時由已封存的 metadata 與資源摘要推導，
不下載或探測其他檔案；規則在 [formats.py](../../search/catalog/formats.py) 與
[predicates.py](../../search/planning/predicates.py)。兩者都屬於 catalog 資料配方，
修改規則須重建 catalog；reranker 映像不含它們，不會因此重啟 GPU 模型服務。

| 來源 | 取自 | 規則 |
|---|---|---|
| 宣告格式 | CKAN 資源的 `format` | 去掉開頭的點、轉大寫並合併別名（`JPG` 視為 `JPEG`、`SHAPEFILE` 視為 `SHP`）。只有單一明確代號才算；空白、清單、MIME、`CSV.GZ` 與 `DATA`、`OTHER`、`LINK`、`URL` 等泛稱都不算。 |
| 字面副檔名 | 資源 URL 路徑最後一段的檔名 | 不讀網域、查詢參數、片段或 MIME。轉成小寫，最多取三段，每段 1–16 個英數字；`monitoring.csv.gz` 同時有 `gz` 與 `csv.gz`。平台上傳檔一律採用其檔名，任何尾碼都算。外部連結只有最後一個尾碼在格式對照表（`EXTENSION_FORMATS`）中時才算可信檔名；`.php`、`.fcgi` 等伺服器程式、`d3.js` 之類的專案名稱、`/v1.2` 版本號與 `zenodo.1234567` 等編號都不算。DOI、handle、Wayback 的路徑，以及內嵌另一個 URL 的路徑，一律沒有可信檔名。 |
| 網頁連結 | URL 的網域與路徑 | 以固定的網域與路徑規則辨識影片、地圖瀏覽頁、故事地圖、儀表板、相簿、notebook、線上文件、社群貼文與資料集頁面。Google 地圖只認瀏覽路徑；「我的地圖」的 KML／KMZ 匯出、縮圖與圖磚是下載檔。雲端硬碟的檔案預覽、資料夾與其他網頁維持未知，不猜。 |
| 內容 | 已選取的[資源摘要](RESOURCE_PROFILES.md) | 固定版本的 extractor 已讀取內容並解析為 CSV 或 PDF。其他資源沒有內容證據。 |

一個資源的格式由各來源合併：宣告 `SHP` 而檔名是 `.zip` 時，兩種格式都成立。字面副檔名
只有在對照表中代表一種檔案格式時才算格式；`.aa` 這類分割檔、`.abc123` 等未知尾碼，以及
`csv.gz` 這類壓縮組合（與宣告的 `CSV.GZ` 相同）都不算。資源只要有一個來源給出明確格式，
或被辨識為網頁連結，就算已確認；每個資源都已確認時，資料集的格式資訊才算完整，也才能
判定「不含某格式」，規則見 [API](../API.md)。字面副檔名條件另外要求每個資源都有可信檔名
或屬於網頁連結。

宣告的涵蓋期間常與實際檔案不一致，上游不會修正，所以資源檔名中的年份另存為時間證據，
同樣在載入 bundle 時推導。抽取規則在 [bundle.py](../../search/catalog/bundle.py) 的
`file_years`，投影在 predicates.py，兩者都屬於 catalog 資料配方；查詢時的判定在
[conditions.py](../../search/planning/conditions.py)，修改它不需重建 catalog。只讀資源名稱，不讀
描述、網址或內容；只取前後不緊鄰英文字母或數字的四位數，範圍是 1950 到資料集最後修改
年份的下一年，所以 `v2023a`、`JPEG2000`、`20240320` 與規劃年 `2050` 都不算。範圍內的
編號無法和年份區分，不推算連續範圍。

檔名年份可能是出版或報告年份，所以不覆蓋宣告期間。投影以年為單位，把落在宣告期間外的
檔名年份存成索引欄位 `file_years_outside_coverage`：與宣告期間同一年的不算在外；只有
一端日期時只比那一端；日期缺漏或無效時為空。宣告期間證明時間條件不符時，只要其中有
一個年份落在查詢期間碰到的年份內，結果改為 `unknown`，否則仍是 `outside`。例如宣告
2023-03-20～26、檔名年份 2023–2025：查 2024 年為 `unknown`，查 2015 年仍是
`outside`。沒有開始日的查詢（「2018 年以前」）包含之前的所有年份，沒有結束日的查詢
包含之後的所有年份。宣告期間內的 `match` 照舊，檔名年份不會產生新的 `match`，沒有
宣告期間時仍是 `unknown`。文字與向量預篩用同一個年份區間條件排除，最終複核依同一規則。

宣告的開始與結束日期都空白時，標題寫明的民國年期間代替宣告期間；只要宣告了任一端
日期（即使無法判讀），就不讀標題。抽取規則在 bundle.py 的 `title_coverage`，同樣在載入
bundle 時推導；predicates.py 把它投影成與宣告期間相同的欄位並記下 `time_source`
為 `title`，所以預篩與最終複核沿用同一組時間規則。

兩條規則依序組合：先定出涵蓋期間（宣告期間；兩端都空白時才用標題期間），再拿檔名
年份檢查這段期間。檔名年份落在標題期間外時，與落在宣告期間外相同，只把 `outside`
改為 `unknown`，不產生新的 `match`。例如標題為 `113年度…`（2024）、附有 2023 年報告
檔的資料集，查 2023 年時是 `unknown` 而不是 `outside`。

民國 N 年即西元 N + 1911 年，讀取的寫法：

| 寫法 | 例子 | 期間 |
|---|---|---|
| 年度 | `111年度`、`110 年度` | 2022、2021 |
| 區間 | `108~109年度`、`104-111年`、`108年度至109年度` | 2019–2020、2015–2022、2019–2020 |
| 年月、年月日 | `114年5月`、`民國110年1月14日` | 2025-05、2021-01-14 |
| 單獨的「N年」 | `113年-茅埔圳…`、`Q2(114年)` | 2024、2025 |

規則刻意保守，無法確定時不給期間：

- 年份範圍與檔名年份相同，是 1950 到資料集最後修改年份的下一年；「百年」等中文數字
  不讀。前面緊接數字、英文字母、`.`、`+` 或「第」的數字是里程、編號或序數，例如
  `1K+450~1K+550`、`120k~140k`。
- 兩位數只在「民國」、「年度」或年月中算年份；區間沒有「年度」時兩端都要三位數，
  所以 `60-80年` 不算。單獨的「N年」要是三位數；後面接「來、前、後、以、間、內、多、
  餘、之、老、代、左右、歷史、紀念、週年、學期」（「前瞻」、「後續」、「代表」除外）時
  是年數、年代或學期（`100年來`、`120年歷史`、`108年下學期`），略過不計；接在中文字之後時可能是年數
  （`創校110年`）也可能是年份（`107年與110年`），無法判斷。
- 有無法判斷的數字、年份超出範圍、月份或日期不存在、區間不是由小到大、提到的年份
  不連續（`107年與110年`），或標題中 1950 到最後修改年份下一年的西元年份不在這些年份內
  （`112年度成果(2024年版)`）時，整個標題不給期間。
- 同一年列出幾個月（`111年5月及6月`）時只取年份。幾段一致的年份合併成一段，起點保留
  最早一段的精度，終點保留最晚一段的精度。

標題年份多半是計畫或工程的年度，同一年度的提報、維管紀錄或以災害年份命名的復建工程，
實際製作時間可能在前後幾年；量測與抽查見
[搜尋品質](SEARCH_QUALITY.md#標題民國年的時間證據)。

| 狀態 | 判定 | 處理 |
|---|---|---|
| 新增 | 新快照有、基準沒有的 UUID | `sync` 回報 `added`；下次 release 才上線 |
| 變更 | 同一 UUID，正規化 digest 不同 | `changed`；同上 |
| 未出現 | 新快照或公開列表中沒有 | 只是候選，不推論已刪除或轉私有 |
| 已撤下 | 以 UUID 匿名查詢得到 404、403，或資料標為 deleted／private | 寫入撤下清單，立即生效 |
| 來源不可用 | 列表失敗、逾時、5xx 或內容不符 | 不改清單，只記錄本次結果 |
| 歷史快照 | 舊 catalog、TTL cache、離線快照 | 不能讓已撤下的資料重新出現 |

## 撤下清單

清單位於 `state_root/eligibility/withdrawn.json`，內容是固定格式的 JSON：每筆資料集
記錄證據（`not_found`、`private` 或 `manual`）與 UTC 觀測時間。同一份清單只有一種
位元組表示，因此檔案的 SHA-256 就是清單版本；每次變更另把整數 `version` 加一。

Release 以唯讀方式把 `eligibility/` 目錄掛進 conversation API，每個請求都讀取。

- 文字與向量檢索都在 OpenSearch 查詢裡排除撤下的資料集，比對 catalog 驗證過的
  精確 `url` 欄位，所以撤下的資料不占候選名額：排在前面的撤下資料再多，候選仍由
  後面的公開資料補足。索引若仍回傳撤下的資料，表示查詢沒有套用排除條件，該次搜尋
  回 `unavailable`，不默默少給結果。
- 取回候選後、條件檢查與 rerank 之前，再依重新讀取的清單複核一次，所以卡片、
  摘錄、AI 摘要都不會包含撤下的資料集；請求進行中才撤下的資料由這一步移除，該輪
  可能因此少幾筆。瀏覽器匯出只用已顯示的卡片產生，也不會包含它。
- 清單最多 10,000 筆（`search.eligibility.MAX_DATASETS`），低於 OpenSearch 單一
  `terms` 查詢的預設上限 65,536（`index.max_terms_count`），也在 API 內部請求的
  大小限制內，所以兩路都能直接在查詢中排除，不需要事後翻頁補抓。清單越長，每次
  查詢帶的網址越多：10,000 筆、每個網址約 100 字元時，每份過濾條件約 1 MB，
  向量查詢含兩份。
- AI 摘要請求若含撤下的資料集，回應 `unavailable`。網站 session 只保存最新一輪的
  資料集 ID 30 分鐘，供稍後請求摘要；撤下後這個請求同樣被拒絕。
- 目錄存在但沒有檔案，表示從未撤下任何資料。目錄不存在或檔案格式錯誤時，
  搜尋與摘要一律回 `unavailable`，`/v1/version` 回 503，不會改用舊清單。
- `/v1/version` 的 `eligibility` 回報 `version`、`sha256` 與 `count`；release
  驗收要求它與掛載的檔案一致。
- 清單屬於整個 state root，不屬於某個 catalog 或 release；換版、回退或重建都繼續
  套用。

清單不改 bundle 或 OpenSearch 索引，撤下的資料仍留在這兩處，直到下次 catalog 重建
才從快照消失；但只要還在清單上，就不會出現在結果中。Server 沒有結果 cache。
同意擷取的測試 trace 會保存當時結果的資料集 ID，屬私有證據，七天後清除，
見[搜尋 trace](SEARCH_TRACES.md)。

## 自動檢查

`check-visibility` 持有 product lock，依序：

1. 讀取現役與已 staged catalog 的資料集 UUID 與名稱。
2. 以一次 `package_list` 請求取得所有公開資料集名稱。
3. 名稱不在列表、也尚未撤下的資料集列為候選。候選超過 20 筆或 catalog 的 2%
   （取較大者）時，視為來源異常：不改清單，結束碼 1。
4. 對每個候選，以及每筆自動撤下的資料，用 `package_show` 依 UUID 查詢；每次最多
   100 次、總時限 120 秒，超出的留到下次。
5. 404、403、deleted 或 private 的候選寫入清單；自動撤下的資料再次觀察到公開時移出。
   其他回應（逾時、5xx、內容不符）都視為未知，維持原狀。
6. 有變更才以原子方式替換清單並寫一份 `check-visibility` 操作收據；每次結果另覆寫在
   `state_root/visibility-check.json`。

`package_list` 讀資料庫、`package_search` 讀搜尋索引，兩者筆數可能不同（撰寫時為
3,709 與 3,691），所以列表缺少某名稱只代表要查證，不直接撤下；改名的資料集查證後
仍公開，不會被撤下。來源不支援只回傳 ID 的 `package_search`，完整下載又太重，
不適合每小時執行。

Product lock 被占用時（例如部署進行中），該次回報 `skipped` 並以 0 結束，不等待。

## 人工撤下與恢復

```sh
python3 -I -S -B scripts/depositarai.py --config "$product_config" \
  withdraw-dataset --dataset-id DATASET_UUID
python3 -I -S -B scripts/depositarai.py --config "$product_config" \
  restore-dataset --dataset-id DATASET_UUID
```

- `withdraw-dataset` 只接受現役或已 staged catalog 中的 UUID，例如處理撤下請求。
  人工項目不會被自動檢查移出；原本是自動項目時，改為人工項目。
- `restore-dataset` 移除任何項目。來源仍不公開時，下次自動檢查會再撤下。
- 格式錯誤、不在 catalog、已人工撤下或不在清單時直接拒絕，不寫收據、不改清單。

## 安裝排程

將 `source_checkout` 設為固定的 operator checkout。複製
[服務](../../deploy/systemd/depositarai-visibility-check.service.example)與
[排程](../../deploy/systemd/depositarai-visibility-check.timer.example)範本，
然後編輯服務單元的 `WorkingDirectory`、`ExecStart`，填入 checkout、Python 與
私有產品設定的路徑，再重新載入並啟用 timer。

```sh
install -d -m 700 "$HOME/.config/systemd/user"
for unit in service timer; do
  install -m 600 \
    "$source_checkout/deploy/systemd/depositarai-visibility-check.$unit.example" \
    "$HOME/.config/systemd/user/depositarai-visibility-check.$unit"
done
${EDITOR:-vi} "$HOME/.config/systemd/user/depositarai-visibility-check.service"
systemctl --user daemon-reload
systemctl --user enable --now depositarai-visibility-check.timer
```

停止排程用
`systemctl --user disable --now depositarai-visibility-check.timer`；已撤下的資料
仍維持撤下，需要時以 `restore-dataset` 個別恢復。

## 觀測與故障

`status` 的 `withdrawals.list` 是目前清單的 `version`、`sha256` 與 `count`，
`withdrawals.last_check` 是最近一次檢查的結果、時間與筆數。

| 結果 | 意義與處理 |
|---|---|
| `checked` | 正常完成；`unknown` 大於 0 表示有查證沒有得到確定答案，下次重試 |
| `anomaly` | 缺漏過多，未改清單；先確認來源是否故障或大量改名 |
| `skipped` | Product lock 被占用，本次未執行 |
| `withdrawal_source_unavailable` | 公開列表無法取得或不完整；清單不變 |
| `withdrawal_catalog_unavailable` | 找不到現役或已 staged 的 catalog |
| `withdrawal_dataset_invalid`／`withdrawal_dataset_unknown` | 人工撤下的 UUID 格式錯誤或不在 catalog |
| `withdrawal_already_manual`／`withdrawal_not_listed` | 重複的人工撤下，或恢復不在清單上的資料 |

清單檔案損壞時，搜尋立即回 `unavailable`，`status` 的 `withdrawals.list` 顯示
`invalid`，撤下與檢查命令也拒絕執行。工具不會自動修復，以免把撤下的資料放回結果：
先保留損壞的檔案供查核，依操作收據與 `visibility-check.json` 確認應有的內容，再用
`search.eligibility.encode` 產生正確格式、權限 0600 的檔案替換。

## 不在範圍內

- 已送到瀏覽器的內容和使用者已下載的匯出檔。
- 撤下以外的上游修改（標題、描述、資源）：要等下次 `refresh-catalog` 換上新 catalog。
- 即時偵測：自動檢查只能縮短延遲，不能保證立即得知上游變更。
