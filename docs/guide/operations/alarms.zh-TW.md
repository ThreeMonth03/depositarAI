# 告警

你收到了 Healthchecks 寄出的信。主旨以 `DOWN` 開頭代表告警已經發生，以 `UP` 開頭代表告警已經解除，其後是告警的名稱。本頁依名稱說明每個告警的意思、是否緊急、應先執行的指令，以及仍未解決時的處理方式。[網站的日常維運](../operations.zh-TW.md#處理告警)依緊急程度列出所有告警。

<a id="what-to-do-first"></a>

## 收到告警時先做的事

1. 開啟網站並搜尋一次，以確認訪客看到的情形。
2. 如果最近 24 小時內有人發行新版或進行修復，先聯絡對方，再變更任何項目。如果聯絡不到對方，而訪客看到的內容有誤，就繼續處理。
3. 確認目前的時間。臺灣時間 3:25 到 4:48，也就是 19:25 到 20:48 UTC，是每晚更新的時間，不可變更主機上的任何項目。如果訪客看到的內容有誤，就[顯示維護頁](release.md#show-the-maintenance-page)，並等到更新結束。
4. 前往該告警的段落，從「首先」之後的指令開始。`depositar-office-vm` 的指令在辦公室 VM 上執行，其他告警的指令都在主機上執行。在主機上執行之前，先設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)。

<a id="checks-from-outside"></a>

## 從外部進行的檢查

辦公室 VM 每五分鐘開啟一次網站，主機每五分鐘檢查一次最近的更新結果。兩者都會回報給 Healthchecks。Grafana 也會定期回報自己仍在執行。

### depositar-office-vm

**意思。** 辦公室 VM 無法開啟健康檢查頁、首頁，或首頁使用的程式和樣式。它與訪客使用相同的路徑。

**是否緊急？** 是。訪客很可能也無法使用網站。

**首先，** 以具有 `sudo` 權限的帳號登入辦公室 VM，查看最近幾次檢查的結果。每五分鐘會新增一行：

```sh
check=website
sudo journalctl --no-pager -n 3 _SYSTEMD_USER_UNIT="depositarai-heartbeat@$check.service"
```

| `code` | 處理方式 |
| --- | --- |
| 最後一行是 `ok` | 問題只短暫發生，`UP` 的信會自動寄出。 |
| 最近十分鐘沒有新的一行 | VM 或檢查的排程曾經停止，網站本身可能正常。[重新啟用排程](open-to-visitors.md#set-up-the-checks-from-outside)。 |
| `health_failed`、`homepage_failed` 或 `asset_failed` | 網站有回應，但頁面不正常。如果出現維護頁，先[查明原因](#why-is-the-maintenance-page-on)。如果最近 24 小時內發行過新版，就[退回舊版](release.md#go-back)。其他情形從下列第 2 步開始。 |
| `SSLCertVerificationError` | [確認網址的憑證是否已經到期](certificates.md#see-what-expires)。 |
| 其他錯誤名稱 | 網站沒有在時限內回應，或回應中斷。繼續下列步驟。 |

**如果仍未解決，** 請找出連線中斷的位置：

1. **VM 上的 proxy：**

    ```sh
    docker ps --all --filter name=depositar-office-edge
    ```

    `STATUS` 應以 `Up` 開頭。如果不是，就用 `docker start` 加上最後一欄的名稱，重新啟動 proxy。如果它再次停止，可以用 `docker logs --tail 20` 加上這個名稱查看原因。如果清單是空的，就[重新設定 VM](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#set-up-the-vm)（英文）。

2. **通道。** 只有 VM 使用 [SSH 通道](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#use-a-tunnel)時才需要檢查。在主機上，以執行通道的帳號查看。可能的帳號列在 `ls /var/lib/systemd/linger` 的結果中：

    ```sh
    systemctl --user is-active depositar-edge-tls-reverse.service
    ```

    結果應為 `active`。如果不是，就用 `systemctl --user restart` 加上相同的名稱重新啟動通道，再用 `journalctl --user -n 20 -u` 加上這個名稱查看停止的原因。proxy 和通道隨時都可以重新啟動，更新期間也可以。

3. **主機上的程式。** 如果 VM 顯示自己的 502 或 504 錯誤頁，代表主機沒有回應。如果主機曾經關機，就依照[主機重新啟動之後](recovery.zh-TW.md#after-a-restart-of-the-machine)處理。否則找出[尚未就緒的 Pod](#search-workload-has-unready-or-missing-pods)，尤其是 `office-origin`、`public-edge` 或 `web-nginx`。

<a id="why-is-the-maintenance-page-on"></a>

#### 查明顯示維護頁的原因

查明原因之前，請保留維護頁。修復失敗或主機重新啟動之後，保留維護頁是有原因的，[網站紀錄](recovery.zh-TW.md#the-site-record)應有說明。如果沒有，就確認維護頁從何時開始顯示，以及主機在那之後是否重新啟動過：

```sh
ls -l "$EDGE_TLS_VM_DIR/maintenance"    # 在辦公室 VM 上：由誰、在何時顯示維護頁
uptime --since                          # 在主機上：何時啟動
```

如果主機重新啟動過，請先完成[這些檢查](recovery.zh-TW.md#after-a-restart-of-the-machine)。如果與修復或發行有關，就詢問進行的人。如果聯絡不到對方，必須完成[修復之後的檢查](recovery.zh-TW.md#when-you-are-done)，才能關閉維護頁。

### depositar-k3s-refresh

**意思。** 每晚的更新沒有完成，或正在等待你確認。網站仍使用最近一次成功更新的資料。

**是否緊急？** 應在當天處理，但訪客不會察覺。下一次更新在臺灣時間凌晨 3:30 開始，也就是 19:30 UTC，請在此之前查看。如果[還有 `pending` 的 slot](recovery.zh-TW.md#finish-an-interrupted-refresh)，就無法開始下一次更新，也無法發行新版。

**首先，** 在主機上查看結果和紀錄：

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

接著在[每晚更新](nightly-refresh.md#see-whether-it-worked)的 See whether it worked 一節（英文），查詢 `status` 的意思和處理方式。

**如果仍未解決，** 請查看信件結尾的 `code`：

| `code` | 處理方式 |
| --- | --- |
| `refresh_failed` | 最近一次更新失敗，或正在等待你確認。原因列在前述頁面的表格中。 |
| `refresh_overdue` | 已有 26 小時沒有任何更新結束。如果你在前一晚停止了排程，屬於正常情形。否則用 `as_refresh systemctl --user list-timers --all` 檢查排程。如果下次執行的時間不是 19:30 UTC，也就是臺灣時間凌晨 3:30，就[重新安裝排程](release.md#finish)。 |
| `refresh_stale` | 已有 50 小時沒有成功的更新。查看每晚紀錄中的 `reason`。 |
| `refresh_unavailable` | 存放結果的檔案遺失或損壞。如果紀錄中有 `k3s_refresh_status_write_failed`，代表更新無法寫入這個檔案。確認[該資料夾](nightly-refresh.md#the-folder-for-the-result)屬於執行更新的帳號。 |

手動執行更新無法解除這個告警，必須等到下一次排定的更新成功。

<a id="read-both-checks"></a>

### 查看兩項檢查的結果

發行、修復或重新啟動之後，請查看這兩項檢查。在 VM 上使用 [depositar-office-vm](#depositar-office-vm) 的指令。在主機上使用相同的指令，但將第一行改為 `check=refresh`。等到工作完成之後出現新的一行，它的結尾應為：

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

其他的 `code` 和 `delivery` 詳見[訊息與代碼](messages.md#a-check-from-outside)（英文）。

需要停用檢查或排程時，請先在 Healthchecks 暫停該項檢查。

### Grafana

**意思。** Healthchecks 已有 15 分鐘沒有收到 Grafana 的回報。Grafana 可能已經停止，或無法對外傳送。

**是否緊急？** 應在當天處理。網站仍可正常使用，但修復之前，Grafana 的其他告警都不會寄出。

**首先，** 自行在網站上搜尋一次，再檢查 Grafana。`OBS_NAMESPACE` 是監控所在的命名空間：

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
kubectl --namespace "$OBS_NAMESPACE" logs --since 20m --tail=-1 \
  --selector app.kubernetes.io/component=grafana | grep -E 'level=(warn|error)'
```

**如果仍未解決：**

- 如果 Pod 停留在等待狀態，可以用 `kubectl describe pod` 查看原因。其中一種原因是缺少存放 ping key 的 Secret。
- 如果紀錄中有 `Notify for alerts failed`，就查看 `err=`。逾時或連線遭拒，代表對外的連線不通，須比對 `grafana.healthchecks.addresses` 和 [Healthchecks 的位址清單](https://healthchecks.io/ipv4.txt)。404 代表 ping key 有誤。
- 如果一切看似正常，就刪除 Grafana 的 Pod，讓它重新啟動，指令見[更換 ping key](#change-the-ping-key) 的最後一行。

## 與搜尋有關的告警

### Search workload has unready or missing Pods

**意思。** OpenSearch 或搜尋 API 已有兩分鐘未就緒。信中的 `workload` 說明是哪一個。

**是否緊急？** 持續數分鐘以上時，須立即處理。剛重新啟動時，短暫出現屬於正常情形。

**首先，** 在主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並找出未就緒的 Pod。接著查看它等待的原因，以及前一個 Pod 結束的原因：

```sh
kubectl --namespace "$SITE_NAMESPACE" get pods
pod=    # 它的名稱
kubectl --namespace "$SITE_NAMESPACE" describe pod "$pod"
kubectl --namespace "$SITE_NAMESPACE" logs "$pod" --previous
```

第二個指令的結尾會說明原因，例如資源不足、缺少映像或磁碟區，或健康檢查失敗。

**臺灣時間 3:25 到 4:48，** 也就是 19:25 到 20:48 UTC，只能查看，不可變更。每晚的更新在這段時間執行，新的 `conversation-api` Pod 可能只是正在啟動。如果訪客受到影響，請[顯示維護頁](release.md#show-the-maintenance-page)，直到更新結束。

**如果仍未解決：**

- 如果問題從發行之後開始，就[退回舊版](release.md#go-back)。
- 如果磁碟已滿，就[清出空間](recovery.zh-TW.md#full-storage)。
- 如果所有 Pod 都已就緒而告警仍未解除，代表監控無法讀取它們的狀態，此時須檢查監控本身的 Pod。
- 如果是其他情形，就完成[修復之前的步驟](recovery.zh-TW.md#before-you-repair-something)，再刪除該 Pod。叢集會以相同的資料啟動新的 Pod：

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" delete pod "$pod"
    ```

    如果新的 Pod 在十分鐘後仍未就緒，就保留維護頁。如果是 `conversation-api`，可以改用[前一天的資料集目錄](recovery.zh-TW.md#leave-a-wrong-catalog)。如果是 `opensearch-search`，可能是索引損壞。[重新建立索引](recovery.zh-TW.md#rebuild-from-empty-storage)需要數天，因此須先與另一人一起查看紀錄。

### Half or more of edge turn responses are 5xx

**意思。** 連續兩分鐘，至少一半的搜尋得到伺服器錯誤。夜間訪客較少時，兩次錯誤就可能觸發。

**是否緊急？** 如果你自己搜尋也失敗，須立即處理。

**首先，** 在網站上搜尋一次。如果失敗，就[列出所有 Pod](../operations.zh-TW.md#is-the-site-well)，並檢查各個模型的 Pod。如果有 Pod 未就緒，則依照[上一個告警](#search-workload-has-unready-or-missing-pods)處理。

**如果仍未解決，** 請記下失敗的搜尋的 `X-Request-ID`，並[追蹤這次請求](#follow-one-request)，找出失敗的部分。

### Many searches show only plain results

**意思。** 回答模型負責理解訪客的條件，例如年份或格式。最近 30 分鐘內，至少有三次搜尋未能使用這個模型，而且占需要這個模型的搜尋一半以上。這些搜尋只依字面顯示結果。

**是否緊急？** 是，須立即處理。訪客仍可看到結果，但品質較差。如果模型已經停止回應，情況不會自行恢復。

**首先，** 在主機上設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，再統計原因：

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  grep -o 'conversation_degraded.*' | grep -o 'cause=[^"]*' | sort | uniq -c
```

| 原因 | 意思和處理方式 |
| --- | --- |
| `waiting line full`、`waited too long` | 同時搜尋的人數過多，稍後會自行恢復。 |
| `unreadable reply`、`refinement without a change` | 模型有回應，但格式不符合搜尋的需要。如果剛更換模型或修改它的設定，請改回原本的設定。 |
| 其他原因，例如 `BackendTimeout` | 模型沒有回應。 |

**如果沒有回應的模型在你的叢集中執行，** 請刪除它的 Pod，叢集會啟動新的 Pod。模型重新載入 GPU 需要幾分鐘，期間所有搜尋都只依字面顯示結果：

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
```

**如果使用外部服務的模型**（`models.answer.address`），叢集中沒有這個 Pod。請查看該服務是否正常運作、金鑰是否仍然有效，以及使用額度是否已經用完。

## 可以稍後處理的告警

k3s 本身的憑證告警詳見[更新 k3s](k3s-update.md#the-alarm)（英文）。

### Product certificate expires within 30 days

本節也適用於剩 7 天的告警。

**意思。** 網站的某張憑證即將到期。信中有它的 Secret 名稱或網址。

**是否緊急？** 剩 30 天時，應在兩週內處理，因為剩 14 天以內時，無法發行新版，每晚的更新也不會開始。剩 7 天時，應在當天處理。

**首先，** [查看哪些憑證即將到期](certificates.md#see-what-expires)，再[更換憑證](certificates.md#renew-a-certificate)。

**如果仍未解決，** 代表監控仍在檢查舊的 Secret。請將新的 Secret 名稱寫入 `productHealth.secretNames`。

### k3s image filesystem at 75 percent

本節也適用於 80% 的告警。

**意思。** 存放映像的磁碟即將用完。如果不處理，k3s 會刪除沒有 Pod 使用的映像，而退回舊版時需要這些映像。

**是否緊急？** 達 75% 時，應在幾天內處理。達 80% 時，應在當天處理。處理完成之前，不要發行，也不要匯入映像。

**首先，** 找出占用空間的內容，指令見[存放映像的磁碟](recovery.zh-TW.md#the-disk-with-the-images)。

**如果仍未解決，** 代表磁碟太小，請將其他資料移到別的磁碟。

### Dataset visibility check stale

**意思。** 網站每小時向來源確認一次哪些資料集不再公開，並將它們從搜尋中移除。這項檢查已有三小時沒有成功。

**是否緊急？** 應在當天處理。已改為不公開的資料集可能仍會出現在搜尋結果中。如果你知道是哪一個，請立即[手動移除](nightly-refresh.md#withdraw-a-dataset)。

**首先，** 在主機上查看這項檢查的紀錄：

```sh
unit=depositarai-k3s-visibility.service
sudo journalctl --since "6 hours ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

如果來源沒有回應，就等待來源恢復。如果最近兩小時沒有任何紀錄，代表排程已經停止。下列指令可以重新啟用排程：

```sh
as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
```

**如果仍未解決，** 請在紀錄中尋找下列文字：

- `anomaly`：一次有過多資料集消失，因此檢查沒有變更任何資料。如果這些資料集確實已經移除，就[接受這次變更](nightly-refresh.md#accept-a-large-change)。
- `k3s_visibility_blocked`：檢查無法完成。`cause` 說明原因，處理方式請參考[這張表](nightly-refresh.md#if-it-cant-be-taken-out)。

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
| `repeated_query` | 2 分鐘內，相同的問題搜尋 8 次 |

**是否緊急？** 否。入口已將這位訪客封鎖 10 分鐘，同一個網路的其他人不受影響。如果是 `repeated_query`，則沒有封鎖任何人。

**首先，** 觀察即可，不需要採取任何行動。只有告警整天反覆出現時，才需要進一步查看。

**如果沒有停止，** 請[限制入口](#close-or-limit-the-entry)。如果是你們自己的測試造成的，則將測試的位址範圍寫入 `entryPolicy` 的 `abuse_allowlist`。

### Sustained public entry admission rejections

**意思。** 連續兩分鐘，入口每分鐘至少拒絕 12 個請求，因為請求過快或同時過多。一整個班級同時開啟網站時，就可能發生。

**是否緊急？** 幾分鐘內自行停止時，無須處理。

**首先，** 在 Grafana 開啟 **Defenses by layer** 儀表板，查看達到的是哪一項限制。數字是抽樣結果，不是總數。

**如果沒有停止，** 而且來自單一來源，請[限制入口](#close-or-limit-the-entry)。如果是真正的訪客，則比對人數和[速度限制](../reference/limits.md#limits-for-the-speed)。

<a id="close-or-limit-the-entry"></a>

### 關閉或限制入口

入口的狀態寫在 `inputs.entryMode` 所指的 ConfigMap 中，鍵名為 `open`。`ENTRY_MODE` 是這個 ConfigMap 的名稱。變更約在一分鐘後生效，不需要重新啟動：

```sh
kubectl --namespace "$SITE_NAMESPACE" patch configmap "$ENTRY_MODE" \
  --type merge --patch '{"data":{"open":"tightened"}}'
```

| `open` | 結果 |
| --- | --- |
| `"normal"` | 使用一般的額度。 |
| `"tightened"` | 改用 `tightened_quotas` 中較小的額度。 |
| `null` | 網站關閉，首頁回應 503。 |

變更之後，請從公開的網址確認網站的狀態。如果是計畫中的維護，應改用[維護頁](release.md#show-the-maintenance-page)，因為它會告訴訪客網站正在維護。

只有 `entryPolicy` 包含 `tightened_quotas` 時，`tightened` 才有作用，因此需要事先準備。它有六個數字：`quota_per_guest`、`quota_per_network`、`quota_global`、`session_per_guest`、`session_per_network` 和 `session_global`。每個數字都不得大於一般的額度，而且至少要有一個較小。

<a id="follow-one-request"></a>

## 追蹤一次請求

每個回應都有 `X-Request-ID` 標頭，網站的各個部分都會將它寫入紀錄。請設定 `request_id`，並將 `from_utc` 設為請求之前的時間，例如 `2026-12-21T08:00:00Z`：

```bash
request_lines() {
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$1" --container "$2" \
    --since-time "$from_utc" |
    jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
}
request_lines office-origin office-origin
request_lines public-edge public-edge
request_lines public-edge antibot
request_lines public-edge public-entry
request_lines web-nginx web-nginx
request_lines web web
request_lines conversation-api conversation-api
```

指令的順序就是請求經過的路徑，從接收辦公室 VM 連線的程式，一直到搜尋 API。**最後一個有紀錄的部分，就是請求停止的位置。** 請比較 `event`、`status` 和 `duration_ms`，錯誤代碼的意思，詳見[訊息與代碼](messages.md#the-entry-answers-with-an-error)（英文）。

- 第一次更新之後，最後一個名稱會變為 `conversation-api-<slot>`，可用 `kubectl get deployments` 查詢。
- 指令只讀取一個 Pod 最新的紀錄檔。需要查看其他 Pod 時，改寫為 `pod/<name>`。較舊的檔案在主機的 `/var/log/pods`。
- 在辦公室 VM 上，使用 `docker logs --since "$from_utc"` 和容器的 ID，並加上相同的 `jq` 指令。

<a id="get-the-alarms-by-e-mail"></a>

## 以電子郵件接收告警

Grafana 將告警回報給 Healthchecks，再由 Healthchecks 寄信給你。Healthchecks 已有[兩項從外部進行的檢查](open-to-visitors.md#set-up-the-checks-from-outside)。完成下列設定之前，告警只會顯示在 Grafana 中。

每個告警都有自己的檢查項目，因為 Healthchecks 只在狀態改變時寄信。如果所有告警共用一個項目，30 天後才到期的憑證就會遮蓋後續的其他告警。免費帳號可以建立 20 個項目，告警使用 12 個，從外部進行的檢查使用 2 個。

<a id="set-it-up"></a>

### 設定步驟

請先將監控的命名空間和 Helm 發行名稱設為 `OBS_NAMESPACE` 和 `OBS_RELEASE`，並將監控的設定檔路徑設為 `OBS_SITE_VALUES`。

1. 在 Healthchecks 開啟包含上述兩項檢查的專案，再開啟 **Settings**，並在 **API Access** 建立 **API key** 和 **ping key**。API key 可以變更所有檢查項目，只有下一步需要使用。ping key 只能用來回報狀態。
2. 建立檢查項目。先單獨輸入下列一行，貼上 API key，再按 Enter。貼上的內容不會顯示：

    ```bash
    read -rs api_key && export api_key
    ```

    接著在準備安裝的版本的程式碼資料夾中執行：

    ```bash
    make_check() {
      jq -n --arg slug "$1" --argjson timeout "$2" --argjson grace "$3" --arg name "$4" \
        '{$slug, $name, $timeout, $grace, channels: "*", unique: ["slug"], api_key: env.api_key}' |
        curl --fail --silent --show-error --max-time 20 --output /dev/null \
          --write-out "%{http_code} $4\n" --data @- https://healthchecks.io/api/v3/checks/
    }
    awk '$2 == "uid:" {slug = $3} $1 == "title:" {sub(/^ *title: /, ""); print slug, $0}' \
      deploy/charts/observability/files/*alert*.yaml |
      while read -r slug name; do make_check "$slug" 31536000 3600 "$name"; done
    make_check depositar-grafana 300 600 Grafana
    make_check depositar-test 31536000 3600 "Test alarm"
    unset api_key
    ```

    畫面應顯示 14 行 201。已經存在的項目會顯示 200。指令中的數字是檢查項目可以沒有回報的秒數：告警為一年，Grafana 的定期回報為 5 分鐘，另有 10 分鐘的寬限。完成後，在 Healthchecks 撤銷 API key。

3. 將 ping key 存入 Secret。執行指令後，貼上 ping key，按 Enter，再按 Ctrl+D：

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
      --from-file=ping-key=/dev/stdin
    ```

4. 將 Secret 的名稱寫入設定檔：

    ```yaml
    grafana:
      healthchecks:
        secret: depositarai-healthchecks
    ```

5. 取得站台鎖，再更新監控。監控的 Pod 會重新啟動，網站不受影響：

    ```sh
    helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES"
    ```

    最後幾行會說明告警的傳送對象。如果你曾在 Grafana 的頁面上變更傳送對象，這個步驟會以 chart 的設定取代。

6. 幾分鐘後，Healthchecks 的 **Grafana** 項目應顯示為正常。如果一直顯示為新項目，處理方式見 [Grafana](#grafana)。接著傳送測試告警。

如果日後的版本新增告警，請再執行一次第 2 步。如果省略，第一次告警會自動建立項目，但告警解除一天後，會多收到一封不必要的 `DOWN`。

<a id="send-a-test-alarm"></a>

### 傳送測試告警

1. 建立通往 Grafana 的連線，並讓指令持續執行：

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-grafana" 3000
    ```

2. 開啟 `http://127.0.0.1:3000` 並登入。依序開啟 **Alerting**、**Notification configuration**、**Contact points**。在 **Healthchecks** 按 **View**，再按 **Test** 和 **Send test notification**。
3. 一到兩分鐘內，你會收到 `DOWN | Test alarm`。
4. 在 Healthchecks 開啟 **Test alarm** 項目，並按 **Ping Now!**。你會收到 `UP | Test alarm`。這個步驟不可省略，因為項目仍為 `DOWN` 時，下一次測試不會寄信。

<a id="what-leaves-the-site"></a>

### 傳送到外部的內容

回報的內容包括告警名稱、告警是否仍在發生、本頁的連結，以及名稱為 `edge`、`key`、`rule`、`secret` 或 `workload` 的標籤。其中不包含訪客的提問或位址。

NetworkPolicy 無法指定網域名稱。因此 chart 只允許 Grafana 的 Pod 連線到 `hc-ping.com` 的四個位址的 443 連接埠。如果這些位址上還有其他網站，Grafana 的 Pod 也能連線到那些網站。如果 Healthchecks 更換位址，回報會中斷，並由 [Grafana](#grafana) 這項檢查通知你。

<a id="change-the-ping-key"></a>

### 更換 ping key

Grafana 也會將 ping key 存放在自己的資料庫中，它的管理者可以讀取。取得 ping key 的人可以傳送不實的回報，但無法讀取或變更檢查項目。更換時，請在 Healthchecks 撤銷舊的 ping key，建立新的，再取代 Secret。最後一個指令會重新啟動 Grafana，讓它讀取新的 ping key：

```sh
kubectl --namespace "$OBS_NAMESPACE" delete secret depositarai-healthchecks
kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
  --from-file=ping-key=/dev/stdin
kubectl --namespace "$OBS_NAMESPACE" delete pod --selector \
  "app.kubernetes.io/instance=$OBS_RELEASE,app.kubernetes.io/component=grafana"
```

如果要停止寄信，請清空 `grafana.healthchecks.secret`，更新監控，撤銷 ping key，再暫停檢查項目。

<!-- English: 17d5d0b8a734 -->
