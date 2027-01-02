# 告警

你收到了 Healthchecks 寄出的信。主旨以 `DOWN` 開頭代表告警已經發生，以 `UP` 開頭代表告警已經解除，其後是告警的名稱。本頁依名稱說明每個告警的意思、是否緊急、應先執行的指令，以及仍未解決時的處理方式。[網站的日常維運](../operations.zh-TW.md#處理告警)依緊急程度列出所有告警。

<a id="what-to-do-first"></a>

## 收到告警時先做的事

1. 開啟網站並搜尋一次，以確認訪客看到的情形。
2. 如果最近 24 小時內有人發行新版或進行修復，先聯絡對方，再變更任何項目。如果聯絡不到對方，而訪客看到的內容有誤，就繼續處理。
3. 確認目前的時間。每晚更新期間，不可變更主機上的任何項目。預設是臺灣時間 3:25 到 4:48，也就是 19:25 到 20:48 UTC。如果你的網站[更改了開始時間](nightly-refresh.md#choose-when-it-starts)（英文），就以新的時間為準。如果訪客看到的內容有誤，就[顯示維護頁](open-to-visitors.md#shut-visitors-out-at-once)，並等到每晚更新結束。
4. 前往該告警的段落，從「首先」之後的指令開始。`depositar-office-vm` 的指令在[前置機器](machine-in-front.md)（英文）上執行，也就是位於網站前方、負責轉送請求的機器。其他告警的指令都在執行網站的主機上執行。在主機上請先執行 [`site`](../operations.zh-TW.md)。

<a id="checks-from-outside"></a>

## 從外部進行的檢查

前置機器每五分鐘開啟一次網站。主機每五分鐘查看最近一次每晚更新的結果，以及更新所用憑證或權杖的剩餘效期，並檢查磁碟空間。這四項結果都會回報給 Healthchecks。Grafana 也會定期回報自己仍在執行。

### depositar-office-vm

這項檢查會透過前置機器開啟網站。名稱中雖然有 `vm`，但前置機器也可以是實體主機。

**意思。** 前置機器無法開啟健康檢查頁、首頁，或首頁使用的程式和樣式。也可能是憑證無法讀取、已到期或將在 7 天內到期。這項檢查就在前置機器上執行，因此看不到訪客與前置機器之間的網路問題。

**是否緊急？** 是。訪客可能無法使用網站。

**首先，** 以具有 `sudo` 權限的帳號登入前置機器，查看最近幾次檢查的結果。每五分鐘會新增一行：

```sh
check=website
sudo journalctl --no-pager -n 3 _SYSTEMD_USER_UNIT="depositarai-heartbeat@$check.service"
```

憑證代碼的結尾可能有 `vm_client` 等名稱。請用這個名稱找出對應的檔案。

| `code` | 處理方式 |
| --- | --- |
| 最後一行是 `ok` | 問題只短暫發生，`UP` 的信會自動寄出。 |
| 最近十分鐘沒有新的一行 | 前置機器或檢查的排程曾經停止，網站本身可能正常。[重新啟用排程](open-to-visitors.md#set-up-the-checks-from-outside)。 |
| `health_failed`、`homepage_failed` 或 `asset_failed` | 網站有回應，但頁面不正常。如果出現維護頁，先[查明原因](#why-is-the-maintenance-page-on)。如果最近 24 小時內發行過新版，就[退回舊版](release.md#go-back)。其他情形從下列第 2 步開始。 |
| `warning:tls_certificate_expiring` | 指定的憑證效期剩下超過 7 天，最多 21 天。請[更新憑證](machine-in-front.md#renew-the-certificates)（英文）。 |
| `tls_certificate_expiring`、`tls_certificate_expired` | 憑證效期剩下 7 天或更短。請[立即更新憑證](machine-in-front.md#renew-the-certificates)（英文）。 |
| `tls_inventory_missing`、`tls_inventory_invalid`、`tls_inventory_unreadable` | 請確認 `EDGE_TLS_VM_DIR`、`current` 連結及排程帳號的讀取權限。 |
| `tls_certificate_missing`、`tls_certificate_invalid`、`tls_certificate_unreadable` | 請確認[指定的檔案](machine-in-front.md#renew-the-certificates)（英文）、內容及權限。 |
| `KeyError`、`ValueError`、`ImportError`、`ModuleNotFoundError`、`FileNotFoundError`、`PermissionError` | 請確認[設定及程式碼](open-to-visitors.md#set-up-the-checks-from-outside)（英文）。 |
| `StalledError`、`TimeoutError`、`IncompleteRead`、`JSONDecodeError` | 請依下列步驟確認網站回應和連線。 |
| `ConnectionRefusedError`、`gaierror`、`RemoteDisconnected`、`ConnectionResetError`、`SSLError` | 請依下列步驟確認網址和連線。 |
| `SSLCertVerificationError` | [確認網址的憑證是否已經到期](certificates.md#see-what-expires)。 |
| 其他錯誤名稱 | 網站沒有在時限內回應，或回應中斷。繼續下列步驟。 |

**如果仍未解決，** 請找出連線中斷的位置：

1. **前置機器上的 proxy：**

    ```sh
    docker ps --all --filter name=depositar-office-edge
    ```

    `STATUS` 應以 `Up` 開頭。如果不是，就用 `docker start` 加上最後一欄的名稱，重新啟動 proxy。如果它再次停止，可以用 `docker logs --tail 20` 加上這個名稱查看原因。如果清單是空的，就[重新設定這台機器](machine-in-front.md#set-up-the-machine)（英文）。

2. **通道。** 只有前置機器使用 [SSH 通道](tunnel.md)（英文）時才需要檢查。在主機上，以執行通道的帳號查看。可能的帳號列在 `ls /var/lib/systemd/linger` 的結果中：

    ```sh
    systemctl --user is-active depositar-edge-tls-reverse.service
    ```

    結果應為 `active`。如果不是，就用 `systemctl --user restart` 加上相同的名稱重新啟動通道，再用 `journalctl --user -n 20 -u` 加上這個名稱查看停止的原因。proxy 和通道隨時都可以重新啟動，每晚更新期間也可以。

3. **主機上的程式。** 如果前置機器顯示自己的 502 或 504 錯誤頁，代表主機沒有回應，頁面標題是「服務暫時無法使用」。如果主機曾經關機，就依照[主機重新啟動之後](recovery.zh-TW.md#after-a-restart-of-the-machine)處理。否則找出[尚未就緒的 Pod](#search-workload-has-unready-or-missing-pods)，尤其是 `office-origin`、`public-edge` 或 `web-nginx`。

<a id="why-is-the-maintenance-page-on"></a>

#### 查明顯示維護頁的原因

查明原因前，請保留維護頁。請先查看 [`site`](../operations.zh-TW.md) 的 `Public entry`。如果是 `closed`，代表入口的開關已關閉，通常是因為有人執行過 `entry close`。請先查明原因，再[重新開放入口](#close-or-limit-the-entry)。其他情形的維護頁來自前置機器上的檔案，請比對這個檔案的時間、`site` 顯示的發行時間，以及主機上次啟動的時間：

```sh
ls -l "$EDGE_TLS_VM_DIR/maintenance"    # 在前置機器上：由誰、在何時顯示維護頁
uptime --since                          # 在主機上：何時啟動
```

如果主機重新啟動過，請先完成[這些檢查](recovery.zh-TW.md#after-a-restart-of-the-machine)。如果與修復或發行有關，就詢問進行的人。如果聯絡不到對方，必須完成[修復之後的檢查](recovery.zh-TW.md#when-you-are-done)，才能關閉維護頁。

### depositar-k3s-refresh

**意思。** 每晚更新沒有完成，或正在等待你確認。搜尋通常仍使用先前的資料集目錄，[`site`](../operations.zh-TW.md) 會顯示它的日期。

**是否緊急？** 應在當天處理，即使搜尋仍然正常。請在下一次每晚更新開始前確認[是否還有 `pending` 的 slot](recovery.zh-TW.md#finish-an-interrupted-refresh)。如果有，就無法開始每晚更新或發行新版。兩個 slot 使用同一份清單時，每小時的檢查仍可移除資料集。只要指令能確認目前由哪個 slot 提供搜尋，你仍可手動移除資料集。

**首先，** 請看 `site` 顯示的上次更新結果。若更新暫停，請依照 `Reason` 處理。
如果你需要查看紀錄，請見[確認每晚更新是否成功](../operations.zh-TW.md#did-the-nightly-refresh-work)。

**如果仍未解決，** 請查看信件結尾的 `code`：

| `code` | 處理方式 |
| --- | --- |
| `refresh_space` | 磁碟空間不足，無法建立新的資料集目錄。結果中的 `next_step` 說明還差多少。請在下一次每晚更新之前[清出空間](nightly-refresh.md#make-room-on-the-disk)。 |
| `refresh_failed` | 最近一次每晚更新失敗，或正在等待你確認。[這些表格](nightly-refresh.md#see-whether-it-worked)（英文）列出各種原因。 |
| `refresh_catalog_file_failed` | 每晚更新無法寫入[供下載的目錄檔案](nightly-refresh.md#offer-the-catalog-as-a-file)，之後每小時會再試一次。如果持續失敗，請檢查磁碟空間。執行 [`site`](../operations.zh-TW.md) 可以查看從何時開始失敗。 |
| `files_reader_failed`、`files_reader_not_started`、`files_source_refused`、`files_step_failed` | 檔案讀取已連續三晚提前停止。`files_` 後面的文字是[最近一晚的原因](nightly-refresh.md#files-of-new-datasets)。執行 [`site`](../operations.zh-TW.md) 可以查看從何時開始。 |
| `refresh_overdue` | 已有 26 小時沒有任何每晚更新結束。如果 `site` 顯示 `interrupted`，代表最近一次更新中途被切斷，請確認[是否還有 `pending` 的 slot](recovery.zh-TW.md#finish-an-interrupted-refresh)。如果你在前一晚停止了排程、[更改了開始時間](nightly-refresh.md#choose-when-it-starts)（英文），或[網站已退回舊版](#dataset-visibility-check-stale)，屬於正常情形。否則用 `as_refresh systemctl --user --timestamp=utc list-timers --all` 檢查排程。如果下次執行的時間不是 `refresh.start` 的時間（沒有這項設定時是 19:30 UTC，也就是臺灣時間凌晨 3:30），就[重新安裝排程](release.md#finish)。以 `install` 安裝的網站則重新執行 `install`。 |
| `refresh_stale` | 每晚更新已有 50 小時沒有成功。查看每晚紀錄中的 `reason`。 |
| `refresh_unavailable` | 存放結果的檔案遺失或損壞。如果紀錄中有 `k3s_refresh_status_write_failed`，代表每晚更新無法寫入這個檔案。確認[該資料夾](nightly-refresh.md#the-folder-for-the-result)屬於執行每晚更新的帳號。 |

手動執行每晚更新無法解除這個告警，必須等到下一次排定的執行成功。

### depositar-refresh-certificate

**意思。** 每晚更新帳號的憑證或權杖即將到期，或最近一次檢查的結果已過期或遺失。

**是否緊急？** 請在當天處理，即使每晚更新仍然成功。憑證或權杖到期後，每晚更新就無法開始。

**首先，** 查看代碼：

| 代碼 | 處理方式 |
| --- | --- |
| `ok` | 上次檢查時，效期還有超過 30 天。 |
| `refresh_token_expiring` | 權杖效期剩下 30 天或更短。請[更新權杖](nightly-refresh.md#renew-a-token)（英文）。 |
| `refresh_token_expiry_unknown`、`warning:refresh_token_expiry_unknown` | 請向發行者確認到期日，並及時[更新權杖](nightly-refresh.md#renew-a-token)（英文）。 |
| `refresh_token_unsafe_mode`、`warning:refresh_token_unsafe_mode` | 其他帳號也能存取權杖檔案。請以檔案擁有者的身分將權限設為 0600，再執行預檢。 |
| `refresh_certificate_expiring` | 憑證的效期剩下 30 天或更短。請[確認到期日並更新憑證](k3s-update.md#4-see-that-it-worked)（英文）。 |
| `refresh_certificate_unavailable` | 如果上次更新已超過 26 小時，請確認排程。否則請[檢查 kubeconfig](nightly-refresh.md#check-it-without-running-it)（英文）。 |

只有排定的每晚更新會記下到期日，因此告警要到下一晚更新之後才會解除。

### depositar-disk

**意思。** 磁碟快滿了，或主機無法檢查磁碟。使用量達 80% 時，`disk_index_blocks` 表示索引所在的磁碟空間不足，`disk_index_inodes` 表示能再建立的檔案數量不多。如果多個資料夾共用一個磁碟，每種不足的情況只會列出第一個資料夾。

**是否緊急？** 請在當天處理。磁碟滿了，搜尋或下一次更新可能會停止。如果所有代碼都以 `_warning` 結尾，你可以在幾天內處理。存放映像的磁碟使用量達 75% 時，檢查會回報 `disk_images_blocks_warning` 或 `disk_images_inodes_warning`。如果警告後又發生故障，你會先收到恢復通知，再收到故障告警。存放映像的磁碟使用量低於 75% 時，告警就會解除，其他磁碟則是低於 80%。

**首先，** 在主機上執行 `python3 scripts/depositarai.py site`。`Disk` 這一行的代碼和[上方的檢查](#depositar-office-vm)使用 `check=disk` 時相同。代碼會指出是哪個資料夾：

- `site`：`HEARTBEAT_STORAGE` 指定的資料夾，`index`、`sessions`、`quota` 和 `cache` 都在其中。
- `k3s`：k3s 資料庫所在的資料夾。
- `images`：存放映像的資料夾。
- `status`：存放每晚更新結果的資料夾。
- `models`、`catalog`、`dictionary`、`build` 和 `private` 是網站的資料夾。
  如果你將每晚更新放在別處，`cache` 就在 `REFRESH_ROOT` 下。

| 代碼 | 處理方式 |
| --- | --- |
| `disk_config` | 請確認 `HEARTBEAT_STORAGE` 使用絕對路徑，且路徑中沒有符號連結。 |
| `disk_<folder>_blocks`、`disk_<folder>_inodes` | 請清出磁碟空間或移除不需要的檔案。 |
| `disk_images_blocks_warning`、`disk_images_inodes_warning` | 請在下次匯入前清出空間。 |
| `disk_<folder>_readonly` | 請檢查磁碟和掛載狀態。 |
| `disk_<folder>_timeout`、`disk_<folder>_unavailable` | 請確認資料夾存在，而且所在的磁碟已掛載。執行排程的帳號必須能進入網站的資料夾和 `status`，但不需要進入 `k3s` 和 `images`。如果這兩個資料夾裡還掛載了另一個磁碟，只有 root 能查看它的用量，請自行留意這個磁碟。 |

**如果這個磁碟存放映像，** 請暫停匯入映像和發行，直到你[清出空間](recovery.zh-TW.md#the-disk-with-the-images)。如果代碼含有 `inodes`，請用 `df -i` 查看該資料夾所在的磁碟，找出存放大量小檔案的資料夾。

請自行監看網路資料夾。檢查會略過這些資料夾，如果映像存放在其中，就會回報 `disk_images_unavailable`。主機重新開機後，如果有磁碟沒有掛載，留下的空資料夾看起來仍然正常。網站找不到索引就無法啟動，這時由 `check=website` 通知你。

<a id="read-both-checks"></a>

### 查看四項檢查的結果

發行、修復或重新啟動之後，請查看這四項檢查。在前置機器上使用 [depositar-office-vm](#depositar-office-vm) 的指令。在主機上使用相同的指令，執行三次，將第一行分別改為 `check=refresh`、`check=refresh-certificate` 和 `check=disk`。每次都等到出現比你的工作更新的一行，它的結尾應為：

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

| `delivery` | 處理方式 |
| --- | --- |
| `delivered` | Healthchecks 已收到結果。請查看上方的 `code`。 |
| `rejected` | 請確認 Ping URL 和 Healthchecks 的檢查項目名稱。 |
| `KeyError`、`ValueError`、`FileNotFoundError`、`PermissionError` | 請確認網址檔案及權限。只有你能讀取這個檔案。 |
| 其他錯誤名稱 | 請檢查到 Healthchecks 的連線和系統憑證。 |

需要停用檢查或排程時，請先在 Healthchecks 暫停該項檢查。

### Grafana

**意思。** Healthchecks 已有 15 分鐘沒有收到 Grafana 的回報。Grafana 可能已經停止，或無法對外傳送。

**是否緊急？** 應在當天處理。網站仍可正常使用，但修復之前，Grafana 的其他告警都不會寄出。

**首先，** 自行在網站上搜尋一次，再於主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並檢查 Grafana：

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
kubectl --namespace "$OBS_NAMESPACE" logs --since 20m --tail=-1 \
  --selector app.kubernetes.io/component=grafana | grep -E 'level=(warn|error)'
```

**如果仍未解決：**

- 如果 Pod 停留在等待狀態，可以用 `kubectl describe pod` 查看原因。其中一種原因是缺少存放 ping key 的 Secret。
- 如果紀錄中有 `Notify for alerts failed`，就查看 `err=`。逾時或連線遭拒，代表對外的連線不通，須比對 `grafana.healthchecks.addresses` 和 [Healthchecks 的位址清單](https://healthchecks.io/ipv4.txt)。404 代表 ping key 有誤。
- 如果一切看似正常，就刪除 Grafana 的 Pod，讓它重新啟動，指令見[更換 ping key](alarms-by-e-mail.zh-TW.md#change-the-ping-key) 的最後一行。

### Log collection interrupted

**意思。** Prometheus 已有五分鐘無法取得 Alloy 或其中一個 Loki 的監控資料。Alloy 負責收集紀錄，兩個 Loki 負責儲存。即使沒有訪客，也會發出這個告警。

**是否緊急？** 請在當天處理。修復之前，伺服器錯誤和只顯示字面結果的告警都無法通知你。

**首先，** 查看監控的 Pod。名稱中有 `-alloy-`、`-qa-` 和 `-access-` 的三個 Pod 都應已就緒：

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
```

**如果仍未解決，** 請執行 `kubectl --namespace "$OBS_NAMESPACE" describe pod`，並加上未就緒的 Pod 名稱，查看原因。如果三個都已就緒，請查看 Prometheus 的紀錄。

## 與搜尋有關的告警

### Search workload has unready or missing Pods

**意思。** OpenSearch、搜尋 API 或任一份重排模型已有兩分鐘未就緒。信中的 `workload` 說明是哪一個。

**是否緊急？** 持續數分鐘以上時，須立即處理。剛重新啟動時，短暫出現屬於正常情形。重排模型（`reranker`、`reranker-2`）可以等到下一個上班日再處理：沒有它時，結果維持索引的順序，也沒有摘要。如果另一份仍正常運作，訪客通常只是等候較久；若它來不及排完，結果與沒有重排模型時相同。重排模型的 Deployment 若遭刪除，則不會發出警報。

**首先，** 在主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並找出未就緒的 Pod。接著查看它等待的原因，以及前一個 Pod 結束的原因：

```sh
kubectl --namespace "$SITE_NAMESPACE" get pods
pod=    # 它的名稱
kubectl --namespace "$SITE_NAMESPACE" describe pod "$pod"
kubectl --namespace "$SITE_NAMESPACE" logs "$pod" --previous
```

| `site` 的代碼 | 處理方式 |
| --- | --- |
| `catalog_embedding_mismatch` | 索引與向量模型或程式版本不相符。再執行一次 `install` 或發布，錯誤訊息會說明是哪一種情形。**如果列出兩個模型，** 請檢查設定 `identity.embeddingManifest`，有誤就改正。**如果索引是由其他版本的程式建立，** 請[改回該版本](../operations.zh-TW.md#go-back)。以上方法都無法解決時，才[重新建立資料集目錄](update-the-site.md#make-the-catalog-anew)（英文），因為完成之前無法搜尋。 |

第二個指令的結尾會說明原因，例如資源不足、缺少映像或磁碟區，或健康檢查失敗。

**[每晚更新](#what-to-do-first)期間，** 只能查看，不可變更，因為新的 `conversation-api` Pod 可能只是正在啟動。如果訪客受到影響，請[顯示維護頁](open-to-visitors.md#shut-visitors-out-at-once)，直到每晚更新結束。

**如果仍未解決：**

- 如果問題從發行之後開始，就[退回舊版](release.md#go-back)。
- 如果磁碟已滿，就[清出空間](recovery.zh-TW.md#full-storage)。
- 如果所有 Pod 都已就緒而告警仍未解除，代表監控無法讀取它們的狀態，此時須檢查監控本身的 Pod。
- 如果是其他情形，就完成[修復之前的步驟](recovery.zh-TW.md#before-you-repair-something)，再刪除該 Pod。叢集會以相同的資料啟動新的 Pod：

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" delete pod "$pod"
    ```

    如果新的 Pod 在十分鐘後仍未就緒，就保留維護頁。如果是 `conversation-api`，而且問題從每晚更新之後開始，可以改用[前一天的資料集目錄](recovery.zh-TW.md#leave-a-wrong-catalog)。如果是 `opensearch-search`，可能是索引損壞。[重新建立索引](recovery.zh-TW.md#the-index-is-gone-or-damaged)期間，網站有[數小時](install.md#tested)無法搜尋，因此須先與另一人一起查看紀錄。

### Half or more of edge turn responses are 5xx

**意思。** 連續兩分鐘，入口記錄的搜尋回應至少有一半的 HTTP 狀態碼是 5xx。即使請求沒有到達網站伺服器，入口也會計入這次回應。夜間訪客較少時，兩次錯誤就可能觸發告警。

**是否緊急？** 如果你自己搜尋也失敗，須立即處理。

**首先，** 在網站上搜尋一次。如果失敗，就[列出所有 Pod](../operations.zh-TW.md#is-the-site-well)，並檢查各個模型的 Pod。如果有 Pod 未就緒，則依照[上一個告警](#search-workload-has-unready-or-missing-pods)處理。

**如果仍未解決，** 請記下失敗的搜尋顯示的參考編號，並[追蹤這次請求](#follow-one-request)，找出失敗的部分。

### Many searches show only plain results

**意思。** 回答模型負責理解訪客的條件，例如年份或格式。如果網站另外設定了[理解問題的模型](models.md#let-a-small-model-read-the-questions)（英文），第一個問題就由該模型負責。最近 30 分鐘內，至少有三次搜尋需要其中一個模型卻未能使用，而且占這類搜尋的一半以上。這些搜尋只得到[簡易搜尋](../architecture.zh-TW.md#from-a-question-to-a-list)的結果，也就是依文字和語意搜尋，但沒有套用條件。

**是否緊急？** 是，須立即處理。訪客仍可看到結果，但品質較差。如果模型已經停止回應，情況不會自行恢復。

**首先，** 查看信中的原因。`queue` 表示同時搜尋的人太多，等候的名額已滿或等候逾時。`planner` 表示模型沒有擬出搜尋計畫，請在主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，再依原因統計簡易搜尋的次數：

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  jq -Rr 'fromjson? | select(.event == "turn" and .status == "degraded") | .cause' | sort | uniq -c
```

| 原因 | 意思和處理方式 |
| --- | --- |
| `BackendTimeout`、`BackendFailure`、`TimeoutError` | 模型沒有回應，或搜尋等候模型的時間過長。請依下方的說明判斷是哪一種。 |
| `waiting line full`、`waited too long`、`BackendBusy` | 同時搜尋的人數過多，稍後會自行恢復。 |
| `client already admitted`、`network already waiting` | 同一位訪客或同一個網路同時送出多次搜尋，稍後會自行恢復。 |
| `unusable count` | 模型先提出統計計畫，接著也沒給出可用的搜尋計畫，所以網站直接用訪客輸入的文字搜尋。 |
| `unreadable reply`、`refinement without a change`、`topic from elsewhere`、`refused beside titles` | 模型有回應，但搜尋無法使用它的計畫。如果剛更換模型或修改它的設定，請改回原本的設定。 |
| 其他原因 | 請閱讀完整的紀錄，先不要重新啟動任何程式。 |

**重新啟動模型之前，請先確認它是否仍能完成呼叫。** 自己開始一次新的搜尋，再於同一個對話中追問另一個主題。搜尋的人多時，單次搜尋也可能失敗，所以兩種都請做三次。再列出最近需要搜尋計畫的搜尋，最新的一筆在最後。每一行依序是搜尋的結果、等候模型的時間和模型處理的時間，時間的單位是毫秒。中途停止的搜尋可能缺少其中一項時間：

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 10m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  jq -Rr 'fromjson? | select(.event == "turn" and .source == "api" and .model_calls.planner)
    | [.status, .model_calls.planner.queue_ms, .model_calls.planner.service_ms] | @tsv' | tail
```

| 你的搜尋 | 三行都以這個結果開頭時，模型沒有回應 | 這個模型在設定中的位置 |
| --- | --- | --- |
| 新的搜尋 | `degraded` | `models.question`，沒有這一行時則是 `models.answer` |
| 追問 | `unavailable` | `models.answer` |

三行中只要有一行以 `ok` 開頭，就代表模型仍有回應，只是同時搜尋的人數過多，請不要重新啟動。

**如果這個模型有 `address`**，它就不在這裡執行，請到它所在的地方查看是否正常運作。如果是外部服務，也請確認金鑰是否仍然有效，以及使用額度是否已經用完。

**只有在模型沒有回應，而且在你的叢集中執行時，** 才刪除它的 Pod，叢集會啟動新的 Pod。模型重新載入 GPU 需要幾分鐘，期間需要這個模型的搜尋只有簡易搜尋的結果，或是無法完成，因此模型正常時不要這麼做：

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
```

如果是 `models.question` 的模型，請將 `answer-model` 改成 `question-model`。

### Model call overdue or completion uncertain

**意思。** 模型停止回應或發生錯誤：一次呼叫超過時限 15 秒以上，或同一用途在約五分鐘內失敗兩次。API 重新啟動後從零計數，可能漏計前後的失敗。兩個模型告警都使用[資料集公開狀態檢查的指標](withdraw-a-dataset.zh-TW.md#prepare-the-list)。

**首先，** 在 **Search quality and use** 找出 `role`。[小型監控](monitoring.zh-TW.md)沒有這個儀表板，請[開啟 Prometheus](monitoring.zh-TW.md#see-that-it-works)，輸入以下名稱查詢。比較 `depositar_model_call_elapsed_seconds` 和 `depositar_model_limit_seconds`。`depositar_model_failed_total` 增加表示 API 無法連上伺服器、伺服器回覆錯誤（5xx），或完整回覆在時限過後才送達。`depositar_model_unconfirmed_total` 增加表示沒有收到完整回覆。再查看該模型的伺服器紀錄。

**如果仍未解決，** 請查看外部服務的狀態和使用額度。如果你使用本機模型，請[檢查它的 Pod](#search-workload-has-unready-or-missing-pods)，只有在模型停止回應時才重新啟動。

### Model missing from GPU

**意思。** 連續兩次檢查都無法確認本機的回答模型、理解問題的模型或主題模型已完整載入 GPU，且使用預期的上下文長度。檢查逾時也算失敗。API 應該回報卻缺少資料時，也會觸發告警。首次使用前，清單是空的很正常。

**首先，** 在 `/api/ps` 中比較該模型的 `size_vram` 和 `size`，並檢查 `context_length`。回答模型和理解問題的模型應為 16384，主題模型應為 4096。

**如果仍未解決，** 請[檢查 GPU 和記憶體](models.md#choose-the-card-or-the-cpu)（英文）。釋出 GPU 記憶體或調整模型使用的 GPU，再檢查一次。

## 可以稍後處理的告警

k3s 本身的憑證告警詳見[更新 k3s](k3s-update.md#the-alarm)（英文）。

### Product certificate source unreadable

**意思。** 監控已經連續五分鐘無法讀取某張憑證，信中會列出所屬的 Secret 或入口。其他憑證的到期日仍持續監看。

**是否緊急？** 請在當天處理。修復之前，這張憑證即將到期時不會有提醒。

**首先，** 確認 `productHealth.secretNames` 或 `productHealth.edgeTargets` 中的名稱。若是 Secret，請用[這個指令](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches)（英文）列出正確的名稱，並確認其中仍有憑證。若是入口，請檢查位址和連接埠。接著[查看哪些憑證即將到期](certificates.md#see-what-expires)。

### Product certificate expires within 30 days

本節也適用於剩 7 天的告警。

**意思。** 網站的某張憑證即將到期。信中有它的 Secret 名稱或網址。

**是否緊急？** 剩 30 天時，應在兩週內處理，因為剩 14 天以內時，無法發行新版。如果到期的是索引的憑證，每晚更新也不會開始。剩 7 天時，應在當天處理。

**首先，** [查看哪些憑證即將到期](certificates.md#see-what-expires)，再[更換憑證](certificates.md#renew-a-certificate)。

**如果仍未解決，** 代表監控仍在檢查舊的 Secret。請[改用新的 Secret 名稱](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches)（英文）。

### Dataset visibility check stale

**意思。** 網站每小時向來源確認一次哪些資料集不再公開，並將它們從搜尋中移除。這項檢查已有三小時沒有成功。

**是否緊急？** 應在當天處理。已改為不公開的資料集可能仍會出現在搜尋結果中。如果你知道是哪一個，請立即[手動移除](withdraw-a-dataset.zh-TW.md)。

**首先，** 在主機上查看這項檢查的紀錄：

```sh
unit=depositarai-k3s-visibility.service
sudo journalctl --since "6 hours ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

如果來源沒有回應，就等待來源恢復。如果最近兩小時沒有任何紀錄，代表排程已經停止，但也可能是刻意停用的。[退回舊版](release.md#go-back)時，每晚更新和這項檢查的排程都會停用，直到修正後的版本上線。因此請先查看這兩個排程：

```sh
as_refresh systemctl --user is-enabled depositarai-k3s-{refresh,visibility}.timer
```

**如果兩個都是 `disabled`，** 請詢問最近一次發行的人。如果網站已退回舊版，就不要啟用排程。在修正後的版本上線之前，請[手動移除資料集](withdraw-a-dataset.zh-TW.md)。這個告警會持續到那時。

**如果沒有人退回舊版，** 請用下列指令重新啟用排程：

```sh
as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
```

**如果仍未解決，** 請在紀錄中尋找下列文字：

- `withdrawal_list_full`：移除清單已滿，無法再加入資料集。請[從清單中刪去一個](withdraw-a-dataset.zh-TW.md#if-it-cant-be-taken-out)。
- `anomaly`：一次有過多資料集消失，因此檢查沒有變更任何資料。如果這些資料集確實已經移除，就[接受這次變更](nightly-refresh.md#accept-a-large-change)。
- `k3s_visibility_blocked`：檢查無法完成。`cause` 說明原因，處理方式請參考[這張表](withdraw-a-dataset.zh-TW.md#if-it-cant-be-taken-out)。

<a id="unusual-traffic"></a>

## 異常的使用情形

### Public entry abuse signal

**意思。** 有人以一般訪客不會採用的方式使用網站。信中的 `rule` 說明是哪一種：

| `rule` | 訪客的行為 |
| --- | --- |
| `challenge` | 2 分鐘內，瀏覽器檢查答錯 12 次 |
| `invalid_pass` | 2 分鐘內，12 次使用無效的通行憑證 |
| `quota` | 個人的搜尋額度用完之後，2 分鐘內又搜尋 12 次 |
| `unsafe_refusal` | 3 分鐘內，有 5 個問題因不安全而遭拒絕 |

**是否緊急？** 否。入口已將這位訪客封鎖 10 分鐘，同一個網路的其他人不受影響。

**首先，** 觀察即可，通常不需要處理。如果有訪客回報錯誤 429，請在 **Access and abuse** 查看最近十分鐘內是否有 `rule=unsafe_refusal` 的 `abuse_block_started`。封鎖的時間可能比拒絕訊息更久。

**如果沒有停止，** 請[限制入口](#close-or-limit-the-entry)。如果是你們自己的測試造成的，則將測試的位址範圍寫入 `entryPolicy` 的 `abuse_allowlist`。

### Sustained public entry admission rejections

**意思。** 連續兩分鐘，存取紀錄中每分鐘至少有 12 個請求遭到拒絕，因為請求過快或同時過多。一整個班級同時開啟網站時，就可能發生。同一位訪客多次遭到拒絕時，紀錄只保留部分樣本，實際次數可能更多。

**是否緊急？** 幾分鐘內自行停止時，無須處理。

**首先，** 在 Grafana 開啟 **Defenses by layer** 儀表板，查看 **Quota and rate denials by layer**，確認達到的是哪一項限制。圖中是累計事件數的變化，也包含通過的驗證。

**如果沒有停止，** 而且來自單一來源，請[限制入口](#close-or-limit-the-entry)。如果是真正的訪客，則比對人數和[速度限制](../reference/limits.md#limits-for-the-speed)。

<a id="close-or-limit-the-entry"></a>

### 關閉或限制入口

請在主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並在與網站版本相同的程式碼資料夾中執行下列指令。每個指令都會變更入口的開關，等到入口讀取變更，再顯示新的狀態，例如 `Entry closed.`。任何程式都不會重新啟動。

**關閉入口。** 首頁和所有搜尋都會回應 503：

```sh
python3 scripts/depositarai.py entry close
```

**重新開放入口，** 並恢復關閉之前的額度。如果開關沒有記下額度，就使用一般的額度：

```sh
python3 scripts/depositarai.py entry open
```

**限制入口，** 改用 `entryPolicy.tightened_quotas` 中較小的額度。如果設定中沒有這組額度，指令不會變更任何項目。若要恢復一般的額度，請將 `limit` 改為 `normal`：

```sh
python3 scripts/depositarai.py entry limit
```

**讓摘要等訪客按下按鈕才產生。** 每次摘要最多會占用回答模型 30 秒。執行以下指令後，頁面會改為顯示按鈕，只有訪客按下時才產生摘要。已經開始的摘要會繼續完成。要恢復自動摘要，請改用 `summaries-automatic`：

```sh
python3 scripts/depositarai.py entry summaries-on-request
```

如果指令顯示 `Check the public address and run the command again`，代表它無法確認入口是否已讀取變更。請從公開的網址查看網站，再執行一次。如果顯示 `The site folder is locked`，代表其他程式正在執行，例如每小時的檢查，最多需要 21 分鐘。如果訪客仍能進入而你無法等待，請[顯示維護頁](open-to-visitors.md#shut-visitors-out-at-once)。

如果是計畫中的維護，應改用維護頁，因為它可以寫出預計完成的時間。

<a id="follow-one-request"></a>

## 追蹤一次請求

發生錯誤、提問遭到拒絕、網站反問訪客，或搜尋有一部分沒有完成時，頁面會顯示參考編號，例如「（參考編號 5f0c9a4be1d2）」，也就是請求編號的前 12 個字元。訪客點選「來信回報缺少的資料集」，編號就會寫進信件。只有在[紀錄保存期間](visitor-data.md#what-is-kept-and-for-how-long)（英文），才能憑它找到問題。如果你只知道問題的字詞和時間，請先[找出那個問題](visitor-data.md#find-it)（英文），再使用它的 `request_id`。

請先在主機上用 [site](../operations.zh-TW.md) 確認叢集和 namespace。接著將 `request_id` 設為前 12 個字元或完整編號，將 `from_utc` 設為請求之前的時間，例如 `2026-12-21T08:00:00Z`，再執行下列指令：

```bash
python3 scripts/depositarai.py request "$request_id" \
  --namespace "$SITE_NAMESPACE" --since-time "$from_utc"
```

指令會讀取目前提供搜尋的 Pod，每晚更新之後也一樣。執行的帳號必須能讀取 `conversation-api` 這個 Service、列出 Pod，並讀取它們的紀錄。如果略過了部分紀錄，指令會列出名稱並以狀態碼 1 結束。下結論之前，請先查看略過的部分。僅供內部使用的網站可能沒有公開入口和接收連線的 Pod。

紀錄依讀取順序排列。如果某個內容可能包含訪客輸入的文字，指令會顯示 `hidden, see the log`，請直接查看紀錄。條件只列出名稱，搜尋結果只列出筆數，完整內容在 [`turn` 紀錄](../reference/logs.md#fields-of-turn)（英文）裡。請一起查看 `job`、`event`、`status` 和 `duration_ms`。錯誤代碼的意思，詳見[訊息與代碼](messages.md#the-entry-answers-with-an-error)（英文）。如果紀錄中有 `upstream_request_id`，請用該編號再執行一次指令。

- `ambiguous` 表示有兩筆請求的前 12 個字元相同，請改用完整的 32 個字元。
- `unknown` 表示沒有任何 JSON 格式的紀錄包含這個編號，紀錄也可能已經刪除。該部分仍可能收到過請求，因為 Nginx 的錯誤訊息是一般文字，因此也請查看它的紀錄。
- 要查看舊版或已當機的容器，請將 `kubectl logs pod/<name>` 的輸出送給同一個指令，只傳入請求編號。加上 `--previous` 可查看上次當機的紀錄。
- 如果你有主機上的舊紀錄，請逐一讀取 `/var/log/pods` 下的檔案。指令會接回同一筆紀錄的各個片段。
- 在前置機器上，請將 `docker logs --since "$from_utc"` 加上容器 ID 的輸出，送給同一個指令。

<a id="if-one-search-was-slow"></a>

### 單次搜尋太慢時

如果搜尋成功但花費的時間太長，請使用同一個編號，在上一個指令的 `events` 中找到 `source=api` 的 `turn`。下列指令會查詢目前提供搜尋的 slot。如果你搜尋時用的是另一個 slot，請改看當時的 Pod 紀錄：

```bash
set -o pipefail
python3 scripts/depositarai.py request "$request_id" \
  --namespace "$SITE_NAMESPACE" --since-time "$from_utc" |
  jq '.events[]? | select(.event == "turn" and .source == "api") | {timing_ms, model_calls}'
```

| 輸出的欄位 | 意思 |
| --- | --- |
| `timing_ms.queue` | 其他人正在搜尋，這次搜尋排隊等待的時間。 |
| `model_calls.planner.queue_ms` | 等待規劃模型的時間。 |
| `model_calls.planner.service_ms` | 該模型處理的時間。如果 `attempts` 是 2，代表模型[規劃了兩次](../reference/logs.md#one-plan-or-two)（英文）。 |
| `timing_ms` 的其他數字 | [搜尋的各個步驟](../reference/limits.md#where-the-time-goes)（英文）。 |

AI 摘要使用另一個請求 `POST /api/overview`。它的 `overview` 紀錄有[結果 `outcome`](../reference/logs.md#other-lines)（英文）和 `duration_ms`，但沒有各個步驟的時間。

<a id="get-the-alarms-by-e-mail"></a>
<a id="set-it-up"></a>
<a id="send-a-test-alarm"></a>
<a id="what-leaves-the-site"></a>
<a id="change-the-ping-key"></a>

## 以電子郵件接收告警

[完成設定](alarms-by-e-mail.zh-TW.md)之前，告警只會顯示在 Grafana 中。該頁也說明如何傳送測試告警，以及如何更換 ping key。

<!-- English: 0a20ea7c91e8 -->
