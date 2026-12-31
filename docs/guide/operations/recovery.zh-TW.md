# 修復

本頁說明網站故障時如何修復。如果你剛收到告警信，請先閱讀[告警](alarms.zh-TW.md)中對應的段落。其他情形依下表選擇：

| 發生的情形 | 做法 |
| --- | --- |
| 新版本有問題 | 如果網站是以 `install` 安裝的，[以 `install` 退回舊版](update-the-site.md#go-back-to-the-version-before)。其他網站[重新發行舊版](release.md#go-back)。 |
| 主機曾經關機 | [主機重新啟動之後](#after-a-restart-of-the-machine) |
| 每晚更新中斷，而且它的狀態檔 `refresh.json` 將新的資料集目錄標示為 `pending` | [完成中斷的每晚更新](#finish-an-interrupted-refresh) |
| 每晚更新因為 `refresh.json` 遺失或過舊而停止 | [更新紀錄遺失或過舊](#the-record-is-lost-or-old) |
| 每晚更新成功，但新的資料集目錄有誤 | [停用有誤的資料集目錄](#leave-a-wrong-catalog) |
| 磁碟已滿，或 Redis 無法啟動 | [儲存空間不足](#full-storage) |
| 顯示卡故障 | [更換之前先改用其他模型](models.md#a-graphics-card-fails-or-is-replaced)（英文） |
| 索引損壞 | [重新建立索引](#the-index-is-gone-or-damaged) |
| 主機或磁碟損壞或遺失 | 先查看[無法復原的內容](#what-cant-come-back)，再[從零重建](#rebuild-from-empty-storage) |
| 憑證已經到期 | [更換憑證](certificates.md#renew-a-certificate)（英文） |

<a id="before-you-repair-something"></a>

## 修復之前

如果訪客仍能得到正常的結果，就不需要急著修復。依序完成下列步驟，並避開[每晚更新的時間](../operations.zh-TW.md#what-runs-when)：

1. 在主機上開啟 `tmux`，連線中斷時，工作才不會停止。
2. 在你的程式碼資料夾執行 [`site`](../operations.zh-TW.md)，並設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)。
3. [取得站台鎖，再顯示維護頁](release.md#show-the-maintenance-page)。開啟公開的網址，**看到維護頁之後才能繼續**。沒有前置機器的網站沒有維護頁，請在這一步和修復完成後，[改用另一種做法](../operations.zh-TW.md#on-a-site-from-install)。
4. [記錄網站的執行狀態](#see-what-is-running)，再等待兩分半鐘，因為已經開始的搜尋最多需要兩分鐘。
5. 記下每晚更新的排程目前是否啟用，再將它停用。沒有每晚更新的網站請略過這一步：

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    as_refresh systemctl --user is-active depositarai-k3s-refresh.{timer,service}
    ```

    重複執行第二個指令，直到兩行都顯示 `inactive` 或 `failed`。如果第一行一直是 `active`，代表排程仍未停用，請查看第一個指令的訊息，不要繼續下一步。

6. <a id="hold-the-lock"></a>在另一個視窗持有每晚更新的鎖，直到按下 Ctrl+C 為止。它與站台鎖不同，用來避免每晚更新在修復期間執行：

    ```sh
    sudo flock --exclusive --nonblock "$REFRESH_ROOT" sleep infinity
    ```

    如果這個指令立即結束，而且沒有顯示訊息，代表其他程式正在使用這個鎖。通常是每小時的檢查，它從每小時的第 5 分鐘開始，最多需要 21 分鐘。等待它結束，不要為了避開這個鎖而刪除任何檔案。發行新版，以及 `install`、`k3s-refresh` 和 `withdrawals` 指令，都會自行取得這個鎖，因此執行之前須先按 Ctrl+C 釋放。

<a id="when-you-are-done"></a>

### 修復完成後

1. [比較網站的執行狀態](#see-what-is-running)與修復之前的紀錄。如果你刻意將搜尋切換到另一份資料集目錄，或重新建立了網站，請略過這一步，由下一步的檢查確認。
2. 釋放每晚更新的鎖，再[檢查每晚更新](nightly-refresh.md#check-it-without-running-it)。只有在搜尋使用正確的資料集目錄，而且只由一個 API 回應時，這項檢查才會通過。沒有每晚更新的網站，請改用[下方的第一組指令](#see-what-is-running)，結果必須只有一個 API 顯示 `true`。
3. 關閉維護頁，並立即搜尋一次。如果沒有結果，就重新顯示維護頁。
4. [查看前置機器的檢查結果](alarms.zh-TW.md#read-both-checks)，結果應為 `ok`。
5. 重新啟用每晚更新的排程，並以 `exec 8<&-` 歸還站台鎖。如果排程在修復之前就已停用，則不要啟用：

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
    ```

**如果任何步驟失敗，請重新顯示維護頁，而且不要啟用排程。** 每晚更新的告警顯示的是最近一次的結果，因此可能要到下一次成功才會解除。

<a id="see-what-is-running"></a>

### 查看網站的執行狀態

下列指令顯示網站的發行紀錄、目前使用的 slot，以及該 slot 的每個 API。`true` 代表這個 API 已經就緒，而且應該只有一個：

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api \
  -o 'jsonpath={range .items[*].endpoints[*]}{.targetRef.name} {.conditions.ready}{"\n"}{end}'
```

修復之前，還要記錄目前由哪一個 API 處理搜尋：

```bash
serving_api() {
  local service labels
  service=$(kubectl --namespace "$SITE_NAMESPACE" get service conversation-api --output json) &&
    labels=$(jq -er '.spec.selector | to_entries | map(.key + "=" + .value) | join(",")' \
      <<<"$service") &&
    jq --sort-keys '.metadata.uid, .spec.selector' <<<"$service" &&
    kubectl --namespace "$SITE_NAMESPACE" get pods --selector "$labels" --output json |
    jq -e --sort-keys '[.items[] | select(.metadata.deletionTimestamp == null)
      | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))]
      | select(length == 1) | .[0].metadata.labels | del(.["pod-template-hash"])'
}
SAVED_API=$(mktemp) &&
  (set -o pipefail; serving_api | tee "$SAVED_API") &&
  test -s "$SAVED_API" || { rm -f -- "$SAVED_API"; unset SAVED_API; false; }
```

這個指令會顯示 Service 的 ID、完整的 selector，以及已就緒的 Pod 的標籤。**如果沒有任何 API 就緒，或不只一個，指令會失敗，也不會儲存內容。** 這時請改為記下 slot 的名稱，再開始修復。修復之後，slot 必須相同，而且第一段指令應只顯示一個狀態為 `true` 的 API。如果已經儲存，請在同一個 shell 中比較：

```bash
test -s "${SAVED_API:-}" &&
  (set -o pipefail; serving_api | diff "$SAVED_API" -) &&
  echo "The same API gets the searches."
```

**如果沒有出現最後一行，請停止。**

<a id="after-a-restart-of-the-machine"></a>

## 主機重新啟動之後

k3s 會自行啟動所有程式，幾分鐘後訪客就能搜尋。**因此請在關機之前顯示[維護頁](release.md#show-the-maintenance-page)，或在發現主機曾經關機時立即顯示。** 完成下列前五項之後，才能關閉維護頁：

1. 確認[超過保存期限的資料已經刪除](visitor-data.md#after-a-time-offline)。這一項必須最先完成，以免舊資料再次被使用或收集。
2. 確認節點的狀態為 `Ready`，所有 Pod 都是 `Running`，而且 `READY` 的兩個數字相同。
3. 確認索引和兩個 Redis 使用的磁碟區與先前相同。查詢指令為 `kubectl --namespace "$SITE_NAMESPACE" get pvc`。
4. 確認每晚更新的狀態檔中沒有 `pending` 的 slot。如果主機在每晚更新期間關機，就會留下這種 slot。請先[完成這次每晚更新](#finish-an-interrupted-refresh)，否則下一項檢查不會通過。完成後不要關閉維護頁，請回到這裡繼續第 5 步。
5. 用 [`site`](../operations.zh-TW.md) 確認版本與上次正常運作時相同，而且[每晚更新的檢查](nightly-refresh.md#check-it-without-running-it)通過。
6. 關閉維護頁，並立即搜尋一次。重新啟動後的第一次搜尋要載入本機的回答模型，可能比平常久。如果沒有結果，就重新顯示維護頁。前置機器的[檢查結果](alarms.zh-TW.md#read-both-checks)應為 `ok`。

如果先前停用了每晚更新的排程，現在重新啟用。如果你取得了站台鎖，請以 `exec 8<&-` 歸還。

<a id="finish-an-interrupted-refresh"></a>

## 完成中斷的每晚更新

每晚更新會先建立新的 slot，也就是一份新的資料集目錄，再將搜尋切換過去。在建立索引之前，它會先在狀態檔中將新的 slot 標示為 `pending`，並在搜尋切換完成後移除這個標示。如果失敗，則會先確認舊的 slot 能正常回應，再移除標示。

如果這項確認也失敗，或每晚更新在途中被中斷，標示就會留下。處理完成之前，無法開始每晚更新或發行新版。如果兩個 slot 使用同一份清單，每小時的檢查仍會移除已設為私人或已刪除的資料集，恢復顯示則要等到處理完成。只要指令能確認目前由哪個 slot 提供搜尋，你仍可手動移除資料集。請用下列指令查看狀態檔：

```sh
sudo jq '{active: .active.slot, previous: .previous.slot, retiring: .retiring.slot, pending: .pending.slot}' \
  "$REFRESH_ROOT/refresh.json"
```

如果 `retiring` 列出一個 slot，下次更新會完成移除作業。你已經無法換回這份資料集目錄。

如果 `pending` 不是 `null`，請完成[修復之前的步驟](#before-you-repair-something)。即使網站正常也要這樣做，因為搜尋會切換到另一份資料集目錄。不過，請不要持有每晚更新的鎖，因為下一個指令會自行取得。`REFRESH_CONFIG` 是[每晚更新的設定檔](nightly-refresh.md#check-it-without-running-it)。舊的資料集目錄可能還有已經不公開的資料集，因此請先移除這些資料集：

```sh
as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
```

這個指令最多需要 20 分鐘。請查看結果中的 `status` 和 `reason`，再決定如何繼續：

| 結果 | 處理方式 |
| --- | --- |
| `incomplete` 和 `slot_pending` | 可以繼續，即使結束代碼是 1。這是此時的正常結果，每個資料集都已向來源確認。 |
| `incomplete` 和 `datasets_left` | 時間不夠確認所有資料集。請再執行一次。 |
| `anomaly` | 一次有太多資料集消失，因此指令沒有移除其中任何一個。請先查看來源，如果這些資料集確實已經移除，就[接受這次變更](nightly-refresh.md#accept-a-large-change)（英文），再執行一次。如果是來源出錯，請等到來源修復。 |
| `skipped` | 另一個程式正在使用同一個鎖。請等它結束，再執行一次。 |
| `failed` | 如果來源沒有回應（`withdrawal_source_unavailable`），請先切換回舊的資料集目錄，之後的檢查會再詢問來源。如果是其他 `reason`，請先[排除原因](withdraw-a-dataset.zh-TW.md#if-it-cant-be-taken-out)，再執行一次。 |

接著切換回舊的資料集目錄：

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback
```

這個指令會將搜尋切換回舊的資料集目錄，並確認它能正常回應。**顯示 `rolled_back` 就代表成功，** 再執行一次則會顯示 `nothing_pending`。如果是其他結果，請查看 `stage` 和 `exception`，排除原因後再執行一次。

<a id="ask-the-source-again"></a>**重新開放網站之前，請再向來源確認一次**這份目錄中的資料集：

```sh
as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
```

**顯示 `checked` 之後才能繼續。** 如果來源沒有回應，請讓網站維持關閉，稍後再執行一次。`datasets_left`、`anomaly`、`skipped` 和其他錯誤，請依照上表處理。如果剛才完成的是中斷的每晚更新，請依情況繼續：

- **主機曾經重新啟動：** 不要關閉維護頁，請繼續[主機重新啟動之後](#after-a-restart-of-the-machine)的第 5 步。
- **其他情形：** 請依照[修復完成後](#when-you-are-done)的步驟結束。

<a id="check-the-deletion-contact"></a>

## 確認刪除申請的聯絡信箱

如果你要退回沒有 `operator` 設定的版本，請先檢查 Secret `site-notice`。如果訪客可以分享搜尋結果，
網站啟動時需要 `trace-deletion-contact`。訪客可以寫信到這個信箱，請你刪除已分享的搜尋結果。

```sh
kubectl --namespace "$SITE_NAMESPACE" get secret site-notice \
  --output jsonpath='{.data.trace-deletion-contact}' | grep -q . && echo "has the entry"
```

如果指令沒有輸出，請先補回這個欄位，再退回舊版。

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

<a id="the-record-is-lost-or-old"></a>

## 更新紀錄遺失或過舊

每晚更新將紀錄存放在 `refresh.json`，內容包含目前使用的資料集目錄、前一份目錄、你停用過的目錄，以及上次切換目錄的記號。如果這個檔案遺失，或內容早於上次切換，每晚更新、每小時的檢查、`--use-previous` 和發行都會停止，以免停用過的目錄在無人察覺的情況下重新上線。搜尋不受影響。

1. 完成[修復之前](#before-you-repair-something)的步驟。
2. 將最新的 `refresh.json` 和 `refresh-settings.json` 放回更新資料夾。擁有者須與資料夾相同，權限為 `0600`。`active` 指定的目錄資料夾也必須存在。
3. 執行 [`site`](../operations.zh-TW.md)。這個指令會比對紀錄和網站目前的狀態，並指出仍不一致的地方。

請不要放回舊的目錄下載檔。每小時的檢查會產生新的下載檔，其中不含已移除的資料集。如果沒有備份，請[重新建立資料集目錄](update-the-site.md#make-the-catalog-anew)（英文）。

<a id="leave-a-wrong-catalog"></a>

## 停用有誤的資料集目錄

多數情形不需要改用舊的資料集目錄：

- 如果只有少數資料集不應出現，可以[移除這些資料集](withdraw-a-dataset.zh-TW.md)，幾分鐘內就會生效。
- 如果是來源的資料有誤，下一次每晚更新會重新讀取。
- 如果是新版程式造成的錯誤，則須發行修正後的版本，並等待下一次每晚更新。

如果整份資料集目錄都有誤，請先完成[修復之前的步驟](#before-you-repair-something)，再換回前一份資料集目錄，最後依照[修復完成後](#when-you-are-done)的步驟結束。如果你也要退回舊版程式，請停用所有排程，只執行下方換回資料集目錄的步驟。

<a id="restore-the-previous-catalog"></a>

### 換回前一份資料集目錄

請讓 checkout 停在網站目前執行的版本，不要切換。接著釋放每晚更新的鎖，因為指令會自行取得。`REFRESH_CONFIG` 是[每晚更新的設定檔](nightly-refresh.md#check-it-without-running-it)：

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --use-previous
```

這個指令會檢查前一份資料集目錄和它的索引，必要時啟動它的搜尋 API，再將搜尋切換過去。你或每小時的檢查已經移除的資料集不會重新出現。**顯示 `restored` 或 `already_restored` 即代表成功。** 接著請[向來源確認](#ask-the-source-again)，顯示 `checked` 之後才能重新開放網站。如果你也要退回舊版程式，現在就繼續安裝舊版。請保留維護頁，所有排程都維持停用。

**發行新版後，在某一晚的結果為 `refreshed` 之前，** 網站仍使用原來的資料集目錄。如果前一個 slot 屬於另一個版本，指令不會變更任何內容，並回傳 `{"status": "failed", "reason": "previous_release", ...}`。如果程式有問題，請保留目前的資料集目錄，退回舊版程式。如果資料集目錄也有問題，請修正來源後重新更新，或用你需要的版本重新建立資料集目錄。

**如果失敗，** 請保留維護頁，並確認[是否有 `pending` 的 slot](#finish-an-interrupted-refresh)。如果有，就先完成那次每晚更新。如果沒有，代表前一份資料集目錄無法使用。請移除有誤的資料集，或在來源或程式修正之後，等待下一次每晚更新。如果訪客在那之前無法使用網站，就[重新建立資料集目錄](#the-index-is-gone-or-damaged)。

**從現在起，每晚更新會等待你確認，** 以免有誤的資料集目錄再次出現。每晚的結果都會是 `paused` 和 `catalog_rejected`。來源的資料恢復正確後，請執行下列指令讓它繼續。除了每晚更新的時段，隨時都可以執行：

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --resume
```

顯示 `resumed` 之後，下一次每晚更新就會建立新的資料集目錄。如果來源仍提供同樣有誤的資料，每晚更新會再次暫停。這兩個指令也可能顯示下列結果：

- `refresh_disabled`：設定中已停用每晚更新，因此這兩個指令無法使用。
- `no_previous_catalog`：狀態檔中沒有可以換回的資料集目錄。重新建立之前，請先確認 `REFRESH_ROOT` 是正確的資料夾。

<a id="full-storage"></a>

## 儲存空間不足

<a id="the-disk-with-the-images"></a>

### 存放映像的磁碟

發行新版需要空間存放映像：再加入 12 GB 之後，磁碟的使用量仍須低於 80%。使用量達到 85% 時，Kubernetes 會自行刪除沒有 Pod 使用的映像，直到降回 80%。退回舊版時需要這些映像，屆時就必須重新下載。可用空間低於 5% 時，Kubernetes 還會停止 Pod。因此請先清出空間。在那之前，不要發行、退回舊版、[查看變更的內容](release.md#see-what-would-change)或匯入映像，因為這些工作都會占用這個磁碟。

1. 這些指令會找出存放映像的磁碟，並顯示它的使用量，以及還差多少位元組。如果主機上已有該版本的所有映像，請將 `reserve` 改為 `check`，就不會計入這 12 GB。之後在同一個 shell 執行 `install` 或發行新版，也會測量這個磁碟。如果映像存放在其他位置，請[在每個 shell 設定 `K3S_IMAGE_STORE`](release.md#what-the-host-needs)（英文）：

    ```sh
    export K3S_IMAGE_STORE="$(sudo findmnt -no TARGET --target /var/lib/rancher/k3s/agent/containerd)"
    python3 -I -B scripts/operations/image-filesystem.py reserve "$K3S_IMAGE_STORE"
    ```

    如果出現 `Permission denied`，表示你的帳號無法進入映像上層的某個資料夾，通常是 k3s 的 `agent`。請允許你的帳號通過這個資料夾，但不允許讀取內容，然後再試一次：`sudo setfacl -m "u:$USER:x" /var/lib/rancher/k3s/agent`。如果結果相同，可以用 `sudo namei -l "$K3S_IMAGE_STORE"` 查看每一層資料夾的權限。

2. 這個指令列出可能可以刪除的映像，也就是沒有 Pod 使用，目前版本和前一個版本也都不需要的映像。沒有名稱的映像不會列出。這兩個版本的 revision 可以依照[退回舊版的第 3 步](release.md#go-back)（英文）查詢。如果沒有前一個版本，請填入相同的數字：

    ```sh
    RUNNING=    # 目前版本的 Helm revision
    BEFORE=     # 前一個版本的 Helm revision
    bash scripts/operations/unused-images.sh "$RUNNING" "$BEFORE"
    ```

    主機上的其他程式也可能需要某個映像，因此只刪除你確定用途的映像。

3. 逐一刪除這些映像，`id` 是每一行開頭的代碼，包含 `sha256:`。**絕對不要自行刪除 `/var/lib/rancher` 之下的檔案，** 否則 k3s 會找不到它的映像：

    ```sh
    sudo "$(command -v k3s)" crictl --timeout 5m rmi "${id:?}"
    ```

    各個映像共用部分檔案，因此實際騰出的空間會比清單上的小。刪除第一個映像之後，請先確認網站正常，再繼續刪除。使用量低於 75% 時，這個磁碟的告警就會解除。

4. 如果空間仍然不足，請在這個磁碟上尋找其他可以刪除的內容。先將 `CHECK_ROOT` 設為 `$K3S_IMAGE_STORE`，再逐層查看：

    ```sh
    sudo du -x -h -d 1 -- "$CHECK_ROOT"
    ```

    尋找紀錄檔、模型，以及先前每晚更新留下的資料集目錄。只能刪除可以重新產生的內容，並且必須保留目前版本和前一個版本的模型。刪除資料集目錄之前，須確認[哪些仍在使用](nightly-refresh.md#make-room-on-the-disk)。

<a id="the-data-of-the-site"></a>

### 網站的資料

請在主機上以 root 查看磁碟區的使用量。`data_path` 是磁碟區的資料夾：

```sh
du -sh "$data_path"
df -h "$data_path"
```

| 資料 | 上限 | 空間用完時 |
|---|---:|---|
| 搜尋額度（`quota-redis`） | 啟動和重寫檔案時為 512 MiB，單一檔案為 112 MiB | Redis 無法啟動，或入口拒絕新的搜尋。 |
| 進行中的搜尋（`session-redis`） | 512 MiB，但系統不會強制限制 | 磁碟已滿時，新的搜尋會失敗。 |
| 模型檔案 | 64 GiB，但系統不會強制限制 | 無法再複製其他模型。 |
| `stage-catalog` 的資料夾（`--state-root`） | 16 MiB 和 128 份收據 | `stage-catalog` 會停止，並顯示 `product_operation_failed` 和 `ValueError`。 |
| 訪客提供的搜尋紀錄 | 100 MiB | 不再儲存新的紀錄，搜尋不受影響。 |

**如果 Redis 使用的空間持續增加，** 代表它無法將資料重新寫入較小的檔案。Redis 每小時重寫一次，失敗的原因會寫在它的紀錄中。Redis 執行時，不要刪除它的檔案。

**如果 `quota-redis` 無法啟動，** 請刪除它的檔案。所有訪客的額度會重新計算，其他資料不受影響。如果某個指令失敗，後面的指令不會執行。請排除原因，再重新執行全部指令：

```sh
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/quota-redis --replicas=0 &&
  kubectl --namespace "$SITE_NAMESPACE" wait --for=delete pod/quota-redis-0 --timeout=5m &&
  volume=$(kubectl --namespace "$SITE_NAMESPACE" get pvc/data-quota-quota-redis-0 \
    --output 'jsonpath={.spec.volumeName}') &&
  quota=$(kubectl get "pv/${volume:?}" \
    --output 'jsonpath={.spec.local.path}{.spec.hostPath.path}') &&
  sudo rm -rf -- "${quota:?}/appendonlydir" &&
  kubectl --namespace "$SITE_NAMESPACE" scale statefulset/quota-redis --replicas=1
```

**如果 `session-redis` 的資料遺失，** 請先確認它使用正確的磁碟區。紀錄中各行訊息的意思，詳見[訊息與代碼](messages.md#a-line-in-a-log)（英文）。

<a id="what-cant-come-back"></a>

## 無法復原的內容

網站沒有備份，因為[安裝指令](install.md)可以重新產生幾乎所有內容，但需要[數小時](install.md#tested)。磁碟遺失時的影響如下：

| 內容 | 影響 |
| --- | --- |
| 模型、映像、程式碼 | 不會遺失。可以從網際網路重新下載。只有你自己的模型需要在另一台機器上保存一份。 |
| 資料集目錄和索引 | 不會遺失。網站會重新讀取來源並計算。 |
| 手動移除的資料集 | 如果來源仍然公開這些資料集，它們會再次出現在搜尋中。因此每次手動移除之後，都須[保存清單](withdraw-a-dataset.zh-TW.md#save-the-list)。 |
| 進行中的搜尋和額度 | 訪客需要重新搜尋，額度也會重新計算。 |
| 訪客提供的搜尋紀錄 | 全部遺失。 |
| 監控的紀錄和數據 | 全部遺失，最多包含過去 13 個月的內容。 |
| k3s 的資料庫，包含所有 Secret | 需要重新製作所有 Secret。[更新 k3s](k3s-update.md#3-change-the-version)（英文）時會在 `/var/backups` 下留一份複本，但它存放在同一個磁碟，因此無法用來復原。這份複本包含所有 Secret，一週後須自行刪除。 |
| 各個 CA 的私鑰 | 需要重新建立 CA，並重新簽發所有憑證。只有事先在其他安全的位置保存一份，才能避免這種情形。 |
| 網站和每晚更新的設定 | 需要重新填寫。如果沒有事先記錄，這會是最困難的部分。 |

<a id="what-to-keep-elsewhere"></a>

### 另存的資料

安裝頁的[另存到其他機器](install.md#keep-on-another-machine)（英文）說明何時備份設定和移除清單，以及備份的方法。私鑰和監控的設定也請保存在主機以外。也請保存最後正常運作的 commit、Helm 版次、映像和模型的 digest、API 的 selector 和 Pod 標籤、唯讀使用者的 ConfigMap，以及磁碟區的對應關係。

下列兩項不在 `site.yaml` 中，因此每次變更後都請記下：

- **入口和摘要**：`python3 scripts/depositarai.py site` 會在 `Public entry` 和 `Summary` 之後顯示目前的狀態。
- **前置機器**：設定都在[它的資料夾](machine-in-front.md#change-the-settings-of-the-machine-in-front)（英文）裡的 `nginx.conf`。

每晚更新結束後，以及你每次手動執行更新指令後，都請備份 `refresh.json`。即使切換失敗，網站換回原本的資料集目錄時，仍可能留下新的切換記號。`refresh-settings.json` 和[移除清單](withdraw-a-dataset.zh-TW.md#save-the-list)也請一併備份。

如果複製時出現 `No space left on device`，這份備份就不完整。請保留上一份備份，在存放備份的位置清出空間，再重新複製。清單和 `refresh.json` 都很小，請優先備份。

<a id="the-index-is-gone-or-damaged"></a>

## 索引遺失或損壞

- **只有索引遺失**，而且網站是以 `install` 安裝的：請[重新建立資料集目錄](update-the-site.md#make-the-catalog-anew)（英文）。設定、金鑰和移除清單都會保留。
- **網站的資料夾或整台主機遺失**，或網站不是以 `install` 安裝的：請[從零重建](#rebuild-from-empty-storage)。

索引建立完成之前，網站無法搜尋。

<a id="rebuild-from-empty-storage"></a>

## 從零重建

這個方法會重新建立整個網站，可以在全新的主機上進行，也可以在原主機的新資料夾中進行。開始之前，請先取得[另存在其他機器的備份](install.md#keep-on-another-machine)（英文），並預留計算向量的時間。所需的時間見安裝頁的[準備事項](install.md#what-you-need)（英文）。

1. 如果[前置機器](machine-in-front.md)（英文）仍在執行，就[顯示維護頁](open-to-visitors.md#shut-visitors-out-at-once)（英文），直到第 6 步。
2. **如果是新主機**，請依照第一次安裝的步驟[準備主機](install.md#prepare-the-machine)（英文）。執行[取得程式碼的指令](install.md#get-the-code-and-the-tools)（英文）之後，請先切換到備份的版本，再安裝 Kubernetes。執行前，請將 `backup` 設為備份資料夾 `my-site-before.…` 的路徑：

    ```sh
    cd ~/depositarAI &&
      git switch --detach "$(cat "${backup:?}/commit")" &&
      bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
    ```

    **如果 k3s 仍在執行**，則改為完成[修復之前的其他步驟](#before-you-repair-something)，[保存移除清單](withdraw-a-dataset.zh-TW.md#save-the-list)，並以 `kubectl get persistentvolumes` 查看磁碟區。**網站的磁碟區政策都是 `Retain`，才能繼續**，因為這樣磁碟上的資料才會保留。接著移除舊的網站，並建立新的資料夾。指令中的名稱是 `install` 所取的名稱。如果你的名稱不同，請改用你的名稱：

    ```sh
    helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --ignore-not-found &&
    kubectl --namespace "$SITE_NAMESPACE" delete deployments,pods --all &&
    kubectl --namespace "$SITE_NAMESPACE" delete pvc --ignore-not-found \
      models catalog cache dictionary \
      data-{index-opensearch-search,sessions-session-redis,quota-quota-redis}-0 &&
    kubectl delete persistentvolume --ignore-not-found \
      "$SITE_NAMESPACE"-{models,catalog,cache,dictionary,index,sessions,quota} &&
    existing=$(kubectl get namespace "$SITE_NAMESPACE" --ignore-not-found -o name) &&
    { test -z "$existing" || kubectl label namespace "$SITE_NAMESPACE" depositarai-folder-; } &&
    sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai-new &&
    printf new | install -m 0600 /dev/stdin /srv/depositarai-new/mark
    ```

    只要有一個指令失敗，後面的指令就不會執行。請排除原因，再從頭執行一次。舊網站的 Secret 會留在 namespace 中。最後一個指令讓新的資料夾仍可接管這個 namespace。如果[每晚更新的設定](nightly-refresh.md#the-settings)（英文）中的 `cache_claim` 不是 `cache`，也請刪除該 claim 及其磁碟區。

3. 將備份中的 `site` 資料夾還原為 `~/my-site`，並在 `storage.folder` 填入新的資料夾。如果網站執行我們自己的模型，請把[模型檔案](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md)（英文）放進該資料夾的 `models`。

    **如果是新主機**，而且模型在顯示卡上執行，請先[準備顯示卡](models.md#use-your-own-card-for-the-reranker)（英文）。如果網站對外開放，請暫時改為 `publicEntry: {enabled: false}`，並移除 `entry`、`logCleanupConfirmed`、`countryCollector`、`rawQuestionEvents` 和 `sharedSearches`。

4. 以新的資料夾[設定名稱](install.md#set-the-names)（英文）。如果是新主機，請重新將模型服務的金鑰寫入 `~/model-key.txt`，並[儲存到 Kubernetes](install.md#store-the-key)（英文）。接著[執行安裝指令](install.md#start-the-installation)（英文）。每晚更新會改以你的帳號執行。如果先前由另一個帳號執行，請勿啟用該帳號的排程。
5. [還原移除清單](withdraw-a-dataset.zh-TW.md#put-the-list-back)。如果沒有備份，請逐一[手動移除](withdraw-a-dataset.zh-TW.md)。接著[向來源確認一次](#ask-the-source-again)。**結果是 `checked`，才能繼續**。最後在主機上[開啟網站](install.md#open-the-site)（英文），並搜尋一次。
6. **如果新主機要對外開放**，請從頭完成[對外開放](open-to-visitors.md)（英文）的所有步驟，並改回原本的設定。紀錄檔、接收連線所用的憑證和監控都需要重新設定，因此請預留幾天。新網站的入口使用一般的額度，因此[讓少數訪客進入](open-to-visitors.md#let-a-few-visitors-in)（英文）之前，請將入口和摘要[恢復為原本的狀態](alarms.zh-TW.md#close-or-limit-the-entry)。

    **如果 k3s 一直在執行**，請確認[過期的資料仍會刪除](visitor-data.md#set-up-the-deletion)，因為磁碟區已經更換。接著[完成修復](#when-you-are-done)。

<!-- English: 3e98f9b90ddd -->
