# 修復

本頁說明網站故障時如何修復。如果你剛收到告警信，請先閱讀[告警](alarms.zh-TW.md)中對應的段落。其他情形依下表選擇：

| 發生的情形 | 做法 |
| --- | --- |
| 新版本有問題 | [退回舊版](release.md#go-back)（英文） |
| 主機曾經關機 | [主機重新啟動之後](#after-a-restart-of-the-machine) |
| 更新中斷，而且更新的狀態檔 `refresh.json` 中有 `pending` 的 slot | [完成中斷的更新](#finish-an-interrupted-refresh) |
| 更新成功，但新的資料集目錄有誤 | [停用有誤的資料集目錄](#leave-a-wrong-catalog) |
| 磁碟已滿，或 Redis 無法啟動 | [儲存空間不足](#full-storage) |
| 索引損壞 | [重新建立索引](#the-index-is-gone-or-damaged) |
| 磁碟損壞或遺失 | 先查看[無法復原的內容](#what-cant-come-back)，再[從零重建](#rebuild-from-empty-storage) |
| 憑證已經到期 | [更換憑證](certificates.md#renew-a-certificate)（英文） |

<a id="before-you-repair-something"></a>

## 修復之前

如果訪客仍能得到正常的結果，就不需要急著修復。依序完成下列步驟，並避開[每晚更新的時間](../operations.zh-TW.md#what-runs-when)：

1. 在主機上開啟 `tmux`，切換到程式碼的資料夾，並設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)。
2. [取得站台鎖，再顯示維護頁](release.md#show-the-maintenance-page)。開啟公開的網址，**看到維護頁之後才能繼續**。
3. [記錄網站的執行狀態](#see-what-is-running)，再等待兩分半鐘，因為已經開始的搜尋最多需要兩分鐘。
4. 停止更新的排程：

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    as_refresh systemctl --user is-active depositarai-k3s-refresh.service
    ```

    等到第二個指令顯示 `inactive` 或 `failed`，再繼續下一步。

5. <a id="hold-the-lock"></a>在另一個視窗持有更新鎖，直到按下 Ctrl+C 為止。它與站台鎖不同，用來避免更新在修復期間執行：

    ```sh
    sudo flock --exclusive --nonblock "$REFRESH_ROOT" sleep infinity
    ```

    如果這個指令立即結束，代表其他程式正在使用更新鎖。通常是每小時的檢查，它從每小時的第 5 分鐘開始，最多需要 21 分鐘。等待它結束，不要為了避開更新鎖而刪除任何檔案。發行新版，以及 `k3s-refresh` 和 `k3s-visibility` 指令，都會自行取得更新鎖，因此執行之前須先按 Ctrl+C 釋放。

<a id="when-you-are-done"></a>

### 修復完成後

1. [比較網站的執行狀態](#see-what-is-running)與修復之前的紀錄。
2. 釋放更新鎖，再[檢查更新的設定](nightly-refresh.md#check-it-without-running-it)。只有在搜尋使用正確的資料集目錄，而且只由一個 API 回應時，這項檢查才會通過。
3. 關閉維護頁，並立即搜尋一次。如果沒有結果，就重新顯示維護頁。
4. [查看辦公室 VM 的檢查結果](alarms.zh-TW.md#read-both-checks)，結果應為 `ok`。
5. 重新啟用更新的排程，並以 `exec 8<&-` 歸還站台鎖：

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
    ```

**如果任何步驟失敗，請重新顯示維護頁，而且不要啟用排程。** 更新的告警顯示的是最近一次更新的結果，因此可能要到下一次更新成功才會解除。

<a id="see-what-is-running"></a>

### 查看網站的執行狀態

下列指令顯示網站的發行紀錄、目前使用的 slot，以及該 slot 的 API 是否就緒：

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api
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
    jq --sort-keys '.items[].metadata | select(.deletionTimestamp == null)
      | .labels | del(.["pod-template-hash"])'
}
SAVED_API=$(mktemp)
serving_api | tee "$SAVED_API"
```

這個指令會顯示 Service 的 ID、完整的 selector，以及它所連接的每個 Pod 的標籤。修復之後，在同一個 shell 中比較：

```bash
serving_api | diff "$SAVED_API" - && echo "The same API gets the searches."
```

**如果沒有出現最後一行，請停止。** 只有刻意將搜尋切換到另一個 slot 時，slot 的名稱才可以不同。如果重新建立了網站，就沒有可以比較的紀錄。

<a id="after-a-restart-of-the-machine"></a>

## 主機重新啟動之後

k3s 會自行啟動所有程式，幾分鐘後訪客就能搜尋。**因此請在關機之前顯示[維護頁](release.md#show-the-maintenance-page)，或在發現主機曾經關機時立即顯示。** 完成下列前四項之後，才能關閉維護頁：

1. 確認[超過保存期限的資料已經刪除](visitor-data.md#after-a-time-offline)。這一項必須最先完成，以免舊資料再次被使用或收集。
2. 確認節點的狀態為 `Ready`，所有 Pod 都是 `Running`，而且 `READY` 的兩個數字相同。
3. 確認索引和兩個 Redis 使用的磁碟區與先前相同。
4. 確認[網站的執行狀態](#see-what-is-running)與[網站紀錄](#the-site-record)相符，而且[更新的檢查](nightly-refresh.md#check-it-without-running-it)通過。
5. 關閉維護頁，並立即搜尋一次。如果沒有結果，就重新顯示維護頁。辦公室 VM 的[檢查結果](alarms.zh-TW.md#read-both-checks)應為 `ok`。

如果主機在更新期間關機，請依照下一節檢查是否有 `pending` 的 slot。如果先前停止了更新的排程，現在重新啟用。

<a id="finish-an-interrupted-refresh"></a>

## 完成中斷的更新

更新會先建立新的 slot，也就是一份新的資料集目錄，再將搜尋切換過去。如果更新在這兩步之間中斷，更新的狀態檔會將新的 slot 標示為 `pending`。處理完成之前，無法開始更新，也無法發行新版，每小時的檢查和移除資料集的指令也會失敗。下列指令可以確認是否有這種情形：

```sh
sudo jq '{active: .active.slot, previous: .previous.slot, pending: .pending.slot}' \
  "$REFRESH_ROOT/refresh.json"
```

如果 `pending` 不是 `null`，請完成[修復之前的步驟](#before-you-repair-something)，但不要持有更新鎖，因為下一個指令會自行取得。`REFRESH_CONFIG` 是[更新的設定檔](nightly-refresh.md#check-it-without-running-it)：

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback
```

這個指令會將搜尋切換回舊的資料集目錄，並確認它能正常回應。**如果顯示 `rolled_back`，** 請依照[修復完成後](#when-you-are-done)的步驟結束。否則查看 `stage` 和 `exception`，排除原因後再執行一次。

<a id="leave-a-wrong-catalog"></a>

## 停用有誤的資料集目錄

多數情形不需要改用舊的資料集目錄：

- 如果只有少數資料集不應出現，可以[移除這些資料集](nightly-refresh.md#withdraw-a-dataset)，幾分鐘內就會生效。
- 如果是來源的資料有誤，下一次更新會重新讀取。
- 如果是新版程式造成的錯誤，則須發行修正後的版本，並等待下一次更新。

如果不能繼續使用這份資料集目錄，可以改用前一天的 slot，它會保留到下一次更新為止。目前沒有指令可以自動切換，必須手動處理：

1. 完成[修復之前的步驟](#before-you-repair-something)，再用 `sudo jq .previous "$REFRESH_ROOT/refresh.json"` 查看前一天的 slot。**如果它的資料集目錄檔案、索引、磁碟區、唯讀使用者或 API 已經不存在，就不能繼續。** 此時只能[從零重建](#rebuild-from-empty-storage)。
2. 如果上次更新之後發行過版本，舊的 slot 的 API 就已經停止，即使那次發行最後退回舊版也是如此。請重新啟動這個 API。將 `OLD_API` 設為 `conversation-api-` 加上 slot 的名稱，如果 slot 是 `seed`，則只設為 `conversation-api`：

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" scale --replicas=1 "deployment/$OLD_API"
    kubectl --namespace "$SITE_NAMESPACE" rollout status "deployment/$OLD_API"
    ```

3. 將舊的 slot 寫入 Service `conversation-api` 的 selector、更新的狀態檔 `refresh.json`，以及 Helm 設定中的 `cutover.refreshSlot`。三者必須相同，否則無法發行下一個版本。
4. [完成修復](#when-you-are-done)。
5. 如果剛才重新啟動過 API，它使用的仍是發行之前的映像。請將目前的版本再[發行](release.md#the-steps)一次。

<a id="full-storage"></a>

## 儲存空間不足

<a id="the-disk-with-the-images"></a>

### 存放映像的磁碟

使用量達到 80% 時，就無法發行。只要再增加一些，k3s 就會開始刪除沒有 Pod 使用的映像，而退回舊版時需要這些映像。因此請先清出空間，再發行或匯入映像。

1. 使用與發行相同的方式測量。使用量達到 80% 時，這個指令會失敗。`K3S_IMAGE_STORE` 是存放映像的資料夾，如果沒有在 k3s 的設定中變更，就是 `/var/lib/rancher/k3s`：

    ```sh
    python3 -I -B deploy/charts/observability/files/image-filesystem.py check "$K3S_IMAGE_STORE"
    ```

2. 用 `findmnt --target "$K3S_IMAGE_STORE"` 查詢它位於哪一個磁碟。接著將 `CHECK_ROOT` 設為該磁碟上的資料夾，逐層查看：

    ```sh
    du -x -h -d 1 -- "$CHECK_ROOT"
    ```

3. 尋找建置和測試留下的快取、不再使用的模型、紀錄檔，以及先前每晚更新留下的資料集目錄。只能刪除可以重新產生的內容，並且必須保留前一個版本的映像。刪除資料集目錄之前，須確認[哪些仍在使用](nightly-refresh.md#make-room-on-the-disk)。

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
| 模型檔案 | 64 GiB | 超過 80% 時，[檢查程式](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#check-a-shared-host)會提出警告。超過 95% 時，會拒絕再複製一份。 |
| `sync` 的資料夾（`--state-root`） | 16 MiB 和 128 份收據 | `sync` 會停止，並顯示 `product_operation_failed` 和 `ValueError`。 |
| 訪客提供的搜尋紀錄 | 100 MiB | 不再儲存新的紀錄，搜尋不受影響。 |

**如果 Redis 使用的空間持續增加，** 代表它無法將資料重新寫入較小的檔案。Redis 每小時重寫一次，失敗的原因會寫在它的紀錄中。Redis 執行時，不要刪除它的檔案。

**如果 `quota-redis` 無法啟動，** 請改用空的磁碟區。所有訪客的額度會重新計算，其他資料不受影響。

**如果 `session-redis` 的資料遺失，** 請先確認它使用正確的磁碟區。紀錄中各行訊息的意思，詳見[訊息與代碼](messages.md#a-line-in-a-log)（英文）。

<a id="what-cant-come-back"></a>

## 無法復原的內容

網站沒有備份，因為[安裝指令](install.md)可以重新產生幾乎所有內容，但需要數小時到數天。磁碟遺失時的影響如下：

| 內容 | 影響 |
| --- | --- |
| [scope model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#scope-model-and-answer-model) 的檔案 | 無法重新下載，因為我們尚未公開這個檔案。**如果沒有另外保存，就無法重建相同的網站。** 須事先在另一台機器上保存一份。 |
| 其他模型、映像、程式碼 | 不會遺失。可以從網際網路重新下載。 |
| 資料集目錄和索引 | 不會遺失。網站會重新讀取來源並計算，需要十小時以上。 |
| 手動移除的資料集 | 如果來源仍然公開這些資料集，它們會再次出現在搜尋中。因此須保留一份清單。 |
| 進行中的搜尋和額度 | 訪客需要重新搜尋，額度也會重新計算。 |
| 訪客提供的搜尋紀錄 | 全部遺失。 |
| 監控的紀錄和數據 | 全部遺失，最多包含過去 13 個月的內容。 |
| k3s 的資料庫，包含所有 Secret | 需要重新製作所有 Secret。[更新 k3s](k3s-update.md#3-change-the-version) 時雖然會複製一份，但它存放在同一個磁碟，因此無法用來復原。這份複本包含所有 Secret，一週後須自行刪除。 |
| 各個 CA 的私鑰 | 需要重新建立 CA，並重新簽發所有憑證。只有事先在其他安全的位置保存一份，才能避免這種情形。 |
| 網站和更新的設定 | 需要重新填寫。如果沒有事先記錄，這會是最困難的部分。 |

<a id="the-site-record"></a>

### 網站紀錄

請現在就寫下這些內容，並存放在不依賴本網站的非公開位置。修復之後，也可以用它確認網站已經恢復原狀：

- 最近一次正常發行的 commit 和 Helm 版次，以及設定檔
- 映像和模型的 digest
- Service `conversation-api` 的 selector，以及它的 Pod 的標籤
- 包含唯讀使用者的 ConfigMap
- 每個 claim 對應的磁碟區，尤其是索引和兩個 Redis
- 站台鎖的檔案和更新設定檔的位置
- 手動移除的資料集
- 有人正在變更網站時：由誰持有站台鎖，以及顯示維護頁的原因

<a id="the-index-is-gone-or-damaged"></a>

## 索引遺失或損壞

索引可以用主機上現有的資料重新建立。完成之前，網站找不到任何資料集。這個方法適用於以 `install` 安裝、而且沒有每晚更新的網站。如果有每晚更新，最新的資料集目錄存放在更新的資料夾中，請改為[從零重建](#rebuild-from-empty-storage)。

<a id="make-room-for-a-new-index"></a>

### 準備新的索引資料夾

下列指令會保留損壞的索引，並建立一個空的資料夾。`site_folder` 是設定檔中的 `storage.folder`：

```sh
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/opensearch-search --replicas=0
kubectl --namespace "$SITE_NAMESPACE" wait --for=delete pod/opensearch-search-0 --timeout=5m
mv "$site_folder/index" "$site_folder/index.$(date +%F-%H%M)"
mkdir -m 0700 "$site_folder/index"
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/opensearch-search --replicas=1
kubectl --namespace "$SITE_NAMESPACE" rollout status statefulset/opensearch-search --timeout=10m
```

接著再次[執行安裝指令](install.md#start-the-installation)（英文）。它會發現索引不存在，重新計算向量，並讓網站改用新的索引。

<a id="rebuild-from-empty-storage"></a>

## 從零重建

這個方法會在新的資料夾中重新建立整個網站。開始之前，請先取得網站紀錄，並預留計算向量的時間。所需的時間見安裝頁的[準備事項](install.md#what-you-need)（英文）。

1. 如果辦公室 VM 仍在執行，就顯示[維護頁](release.md#show-the-maintenance-page)，直到最後一步。
2. 如果主機或磁碟是新的，請先[準備主機](install.md#prepare-the-machine)（英文）。如果 k3s 仍在執行，則改為完成[修復之前的其他步驟](#before-you-repair-something)，並以 `kubectl get persistentvolumes` 查看磁碟區。**網站的磁碟區政策都是 `Retain`，才能繼續**，因為這樣磁碟上的資料才會保留。接著移除舊的網站，並建立新的資料夾。指令中的名稱是 `install` 所取的名稱。如果您的名稱不同，請改用您的名稱：

    ```sh
    helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
    kubectl --namespace "$SITE_NAMESPACE" delete pvc --ignore-not-found models catalog dictionary \
      data-{index-opensearch-search,sessions-session-redis,quota-quota-redis}-0
    kubectl delete persistentvolume --ignore-not-found \
      "$SITE_NAMESPACE"-{models,catalog,dictionary,index,sessions,quota}
    kubectl label namespace "$SITE_NAMESPACE" depositarai-folder-
    sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai-new
    (umask 077 && printf new > /srv/depositarai-new/mark)
    ```

    舊網站的 Secret 會留在 namespace 中。最後一個指令讓新的資料夾仍可接管這個 namespace。如果網站有每晚更新，也請刪除 `cache_claim` 所指的 claim 及其磁碟區。

3. 依照網站紀錄填寫設定檔。`storage.folder` 填入新的資料夾，`refresh.root` 暫時留空。如果網站執行我們自己的模型，請把[模型檔案](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md)（英文）放進該資料夾的 `models`。
4. 以新的資料夾[設定名稱](install.md#set-the-names)（英文），再[執行安裝指令](install.md#start-the-installation)（英文）。
5. 為更新準備一個空的資料夾，並[依照首次啟用的步驟設定](nightly-refresh.md#turn-it-on-for-the-first-time)，因為舊的 `refresh.json` 已經不適用。
6. 再次[移除清單上的資料集](nightly-refresh.md#withdraw-a-dataset)。
7. 磁碟區已經更換，因此須確認[過期的資料仍會刪除](visitor-data.md#set-up-the-deletion)。
8. 關閉維護頁，並立即搜尋一次。如果沒有結果，就重新顯示維護頁。

<!-- English: 568624bc39a6 -->
