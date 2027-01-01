# 移除資料集

資料集不再公開時，每小時的檢查會自動將它移出搜尋。未啟用[每晚更新](nightly-refresh.md)（英文）的網站沒有這項檢查，不再公開的資料集都須由你自行移除。如果要立即移除某個資料集，或移除你不想顯示的資料集，也請依照本頁進行。過程中不需要站台鎖或維護頁。

**如果情況緊急，** 請先[停止對外服務](open-to-visitors.md#shut-visitors-out-at-once)（英文）。沒有前置機器的網站，請[關閉連入的途徑](../operations.zh-TW.md#on-a-site-from-install)。如果其他程式正在使用同一個鎖，下方的指令會顯示 `skipped`，而且不會移除任何資料集，因此須再執行一次。最多可能需要等 21 分鐘，每晚更新期間則會更久。

1. [設定指令中的名稱](../operations.zh-TW.md#names-in-the-commands)。`REFRESH_CONFIG` 是[每晚更新的設定檔](nightly-refresh.md#check-it-without-running-it)，指令會從中取得網站和叢集的資訊。
2. 執行下列指令，並填入資料集的名稱，也就是它在來源網站的網址的最後一段：

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" add --dataset-name roadside-trees
    ```

3. 指令必須顯示 `"status": "withdrawn"`，以及資料集的名稱和 ID。請記下名稱、ID 和移除的原因，並[保存移除清單](#save-the-list)。如果顯示 `failed`，請[找出原因](#if-it-cant-be-taken-out)。一分鐘後，用同一個名稱執行下列指令，輸入任何一個問題，再按 Enter：

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py explain-search "$REFRESH_CONFIG" --question - --dataset roadside-trees
    ```

    **[回答](messages.md#a-dataset-doesnt-appear)（英文）是 `Withdrawn`，才代表已移出搜尋。** 如果先前停止了對外服務，這時才能恢復。告知他人資料集已經移除之前，請先查看[還有哪些地方留有內容](#where-it-still-is)。

如果顯示 `skipped`，代表其他程式正在使用每晚更新的鎖，請等它結束後再執行一次。每小時的檢查最多需要 21 分鐘，每晚更新[預設](../operations.zh-TW.md#what-runs-when)在 20:48 UTC 之前結束。如果你為了修復而持有這個鎖，請先釋放。

除非你恢復，資料集不會再出現。要恢復時，請將指令中的 `add --dataset-name` 和名稱換成 `remove --dataset-id` 和 ID。恢復時不會向來源確認，因此請先自行查看來源，完成後再保存一次移除清單。

由每小時的檢查移除的資料集，重新公開後會自動恢復，但不會馬上出現，因為目錄裡可能還是舊的內容。目錄重新讀取這個資料集之後，例如在每晚更新時，它才會出現。如果前一份資料集目錄留有不同的內容，則要等到那份目錄被取代。如果舊的內容可以公開，請用 `withdrawals … remove` 提早恢復。

<a id="if-it-cant-be-taken-out"></a>

## 無法移除時

除了 `withdrawal_already_manual` 以外，訪客可能仍然找得到這個資料集。**如果無法立即排除原因，請先[停止對外服務](open-to-visitors.md#shut-visitors-out-at-once)，直到問題解決。**

| `reason` | 處理方式 |
| --- | --- |
| `withdrawal_already_manual` | 這個資料集先前已加入移除清單。請從上方的步驟 3 繼續，並向網站查詢。 |
| `withdrawal_not_listed` | 你執行的是 `remove`，但清單中沒有這個資料集。請用 `list` 核對 ID。 |
| `withdrawal_source_unavailable` | 你執行的是 `check`，但來源沒有回應。每小時的檢查會再次詢問。 |
| `withdrawal_dataset_unknown`、`withdrawal_dataset_invalid` | 目錄中沒有這個名稱或 ID。請與來源網站的網址核對。 |
| `withdrawal_dataset_ambiguous` | 目錄中有多個資料集使用這個名稱。請將 `--dataset-name` 和名稱換成 `--dataset-id` 和 ID。在來源網站的 `/api/3/action/package_show?id=` 後面加上名稱，就能查到 `id`。 |
| `withdrawal_list_full` | 清單已有 10,000 個資料集。請將 `add --dataset-name` 和名稱換成 `list` 來查看清單，找出一個來源已重新公開、舊內容可以顯示，而且 `reason` 不是 `manual` 的資料集。先用 `remove` 恢復它，再執行一次原來的指令。 |
| `k3s_visibility_blocked` | 指令因故停止。請排除 `cause` 所說的問題，再執行一次。 |

| `cause` | 意思 | 處理方式 |
| --- | --- | --- |
| `slot_pending` | 上一次每晚更新中斷。 | [完成中斷的更新](recovery.zh-TW.md#finish-an-interrupted-refresh)。 |
| `kubernetes_unreachable` | k3s 沒有回應。 | 用 `sudo systemctl status k3s` 查看原因。如果只是沒有啟動，請啟動它。如果主機曾經重新啟動，也請完成[這些步驟](recovery.zh-TW.md#after-a-restart-of-the-machine)。 |
| `kubeconfig_unusable` | Kubernetes 不接受每晚更新的 kubeconfig，或這個檔案不存在。最常見的原因是憑證已經到期。 | [查看到期日](k3s-update.md#4-see-that-it-worked)（英文），並為同一個使用者重新產生。 |
| `kubernetes_right_missing` | 每晚更新的使用者沒有讀取或修改某項內容的權限。 | [檢查權限](nightly-refresh.md#rights-in-the-cluster)，並將 `refresh.user` 設為這個使用者的名稱。 |
| `kubectl_failed` | 找不到 `kubectl` 程式，或網站缺少某個物件。 | [查看網站的執行狀態](recovery.zh-TW.md#see-what-is-running)。 |
| `site_differs_from_record` | 搜尋使用的 slot 與每晚更新的紀錄不同，或搜尋 API 沒有回應。 | [查看網站的執行狀態](recovery.zh-TW.md#see-what-is-running)，並與 `refresh.json` 的 `active` 比對。如果沒有這份紀錄，則與 `first` 比對（較舊的網站為 `seed`）。 |
| `settings_unreadable` | 在指定的位置找不到設定檔、設定檔不是有效的 JSON，或缺少某個名稱。 | 將 `REFRESH_CONFIG` 的路徑和檔案內容與[設定說明](nightly-refresh.md#the-settings)比對。 |
| `refresh_root_unusable` | 找不到 `root` 指定的資料夾，或其他人也能開啟這個資料夾。 | 權限必須是 0700，而且擁有者必須是執行每晚更新的帳號。 |
| `api_key_unreadable` | 找不到 `api_key` 指定的檔案、其他人也能讀取這個檔案，或內容不是金鑰。 | 放回[設定](nightly-refresh.md#the-settings)所指定的檔案，權限為 0600。 |
| `catalog_unreadable` | 目前的資料集目錄資料夾不存在或已損壞。 | [停用這份資料集目錄](recovery.zh-TW.md#leave-a-wrong-catalog)。 |
| `list_not_changed` | 清單同時被其他程式修改，或已經損壞。 | 再執行一次。如果仍然失敗，請[還原移除清單](#put-the-list-back)。 |

每小時的檢查也會顯示相同的原因。它的紀錄中，`waiting_for_refresh` 是已重新公開但仍然隱藏的資料集數量。`site` 也會在 `Public again` 後面顯示這個數字，`withdrawals "$REFRESH_CONFIG" list` 則會列出 ID。如果某一晚沒有任何變更，前一份資料集目錄會繼續保留，這些資料集就要等得更久。

如果指令或檢查的結果之後出現 `k3s_refresh_catalog_file_failed`，訪客就無法下載目錄檔案，直到下一次檢查成功。如果出現 `older_file_not_deleted`，代表程式無法刪除先前的檔案，訪客仍可能下載到那個檔案。

<a id="where-it-still-is"></a>

## 還有哪些地方留有內容

移除之後，搜尋不會再顯示這個資料集，但磁碟上仍有副本。如果內容涉及個人資料，請特別留意：

| 位置 | 何時消失 |
| --- | --- |
| 搜尋結果、檔案摘錄和 AI 摘要 | 約一分鐘後 |
| [提供下載的目錄檔案](nightly-refresh.md#offer-the-catalog-as-a-file) | 立即消失，因為指令會產生新的檔案。如果無法產生，指令會[顯示訊息](#if-it-cant-be-taken-out)。訪客已經下載的檔案不受影響。 |
| 進行中的搜尋 | 每次搜尋最多三小時，磁碟上再保留約一小時 |
| 目前的資料集目錄和索引 | 下一次結果為 `refreshed` 的每晚更新之後，但來源必須已經不再公開這個資料集，否則每晚都會重新複製。 |
| 前一晚的 slot 和索引 | 再經過一次結果為 `refreshed` 的每晚更新 |
| [AI 找到的句子](nightly-refresh.md#let-ai-look-for-missing-entries)，位於 `cache/found-facts` | 這個程式下一次在夜間執行之後。如果你已停用這項功能，請[刪除檔案](nightly-refresh.md#let-ai-look-for-missing-entries)。訪客已經看不到這些句子。 |
| `cache` 裡的舊目錄 | 不會自動消失 |
| 第一份資料集目錄 `first`（較舊的網站為 `seed`）和它的索引 | 不會自動消失 |

紀錄中會有搜尋曾經顯示的資料集，但只有 ID。[訪客自願提供的搜尋紀錄](../reference/logs.md#shared-searches)（英文）還包括標題，保存七天。

如果來源將已刪除資料集的名稱，改給另一個公開的資料集使用，每小時的檢查不會發現原來的資料集已經消失。它會留在搜尋中，直到下一次每晚更新。

**要從磁碟上刪除，** 請先要求發布者在來源刪除這個資料集。如果每晚更新已停用，接著[重新建立資料集目錄](update-the-site.md#make-the-catalog-anew)（英文）。如果沒有停用，請等到每晚更新有兩次結果為 `refreshed`。接著將 `dataset_id` 設為它的 ID，下列指令就會列出仍含有這個資料集的舊目錄：

```sh
sudo find "$REFRESH_ROOT/cache" -name '*.gz' -exec zgrep -l -- "${dataset_id:?}" {} +
```

在 `cache/snapshots` 裡，只刪除列出的檔案。在 `cache/bundles` 裡，只刪除列出的檔案所在的 `sha256-…` 資料夾。刪除的方法和必須保留的目錄，請參考[清出磁碟空間](nightly-refresh.md#make-room-on-the-disk)。

沒有指令可以從第一份資料集目錄中移除單一資料集。訪客無法取得這份目錄，但內容會一直保留，直到你[重新建立目錄](nightly-refresh.md#when-the-index-must-be-built-again)。

詳細的規則請參考[資料集消失時的處理](../reference/catalog.md#datasets-that-disappear)（英文）。

<a id="prepare-the-list"></a>

## 準備移除清單

`install` 會建立移除清單。只有以 `make release` 發行的網站，才需要閱讀這一節。

移除清單存放在 `inputs.withdrawals` 指定的 ConfigMap 裡，欄位名稱是 `withdrawn.json`，所有搜尋 API 都讀取同一份。建立新的 ConfigMap 時，請寫入 `depositarai.eligibility.encode(0, {})` 的回傳值。絕對不要用空的清單取代現有的清單，否則已移除的資料集會重新出現。

如果每晚更新有專用的使用者，這個使用者只能修改這個 ConfigMap 和公告使用的 ConfigMap。它也可以建立和刪除 ConfigMap 和 Secret，因為每份資料集目錄都需要自己的一份。你可以[檢查它的權限](nightly-refresh.md#rights-in-the-cluster)。

每小時的檢查停止時，可以由告警通知你，安裝方式請參考[監控小型網站](monitoring.zh-TW.md)。如果已有監控系統，請在其中啟用 `scrapeSearchApi`，並在網站的設定中，將 `monitoringAccess.namespace` 和 `monitoringAccess.release` 設為監控系統的位置。

<a id="save-the-list"></a>

## 保存移除清單

每次移除或恢復資料集之後，都請執行下列指令，並[將檔案存到另一台機器](install.md#keep-on-another-machine)（英文）。每份備份都有自己的檔名，檢查無誤後，最後一行會顯示檔名。**如果沒有顯示檔名，** 代表沒有產生新的備份，請保留前一份：

```sh
copy=~/withdrawn-$(date -u +%FT%H%M%S).json
list=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -er '.inputs.withdrawals // .inputs.eligibility') &&
  kubectl --namespace "$SITE_NAMESPACE" get configmap "$list" --output json |
  jq -ej '.data["withdrawn.json"] | select(fromjson.datasets)' > "$copy.part" &&
  mv "$copy.part" "$copy" && echo "$copy"
```

<a id="put-the-list-back"></a>

## 還原移除清單

[在新的機器上安裝](recovery.zh-TW.md#rebuild-from-empty-storage)之後，或清單損壞時，才需要這一節。完成之前，請讓網站維持關閉。如果有損壞的清單，請先用 `kubectl --namespace "$SITE_NAMESPACE" get configmaps withdrawals eligibility --ignore-not-found --output yaml` 查看，並記下其中的 ID。接著將 `saved` 設為最近一份備份的路徑：

```sh
list=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -er '.inputs.withdrawals // .inputs.eligibility') &&
  kubectl --namespace "$SITE_NAMESPACE" create configmap "$list" \
    --from-file=withdrawn.json="${saved:?}" --dry-run=client --output yaml |
  kubectl --namespace "$SITE_NAMESPACE" replace --filename - &&
  as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" list
```

1. 最後一行必須顯示 `listed`。如果 `kubectl` 顯示 `not found`，代表清單本身已不存在，請將 `replace` 改成 `create`。
2. 將標示為 `manual` 的 ID 與你自己的紀錄核對，並[移除](#移除資料集)清單中遺漏的資料集。
3. 一分鐘後，從清單中選一個來源仍然公開的資料集，依照[移除時的步驟 3](#移除資料集)查詢。**顯示 `Withdrawn`，才能開放網站。**

<!-- English: 2c5457a4804c -->
