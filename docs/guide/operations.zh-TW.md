# 網站的日常維運

本頁說明維運網站時經常進行的工作：確認網站狀態、確認每晚更新是否成功、發行新版、退回舊版，以及處理告警。較少進行的工作另有專頁，例如[修復](operations/recovery.zh-TW.md)、[安裝](operations/install.md)和[憑證](operations/certificates.md)。網站保存哪些訪客資料，以及如何刪除，詳見[訪客資料](operations/visitor-data.md)。除了修復，這些頁面目前只有英文版。

## 網站的組成

```text
訪客 → 前置機器 → 主機（k3s）

主機內部：入口 → 網站伺服器 → 搜尋 API → 索引和模型
```

| 名詞 | 意思 |
| --- | --- |
| 主機 | 執行整個網站的機器。主機上的 k3s 是小型的 Kubernetes，用來管理容器。 |
| 前置機器 | [訪客唯一能連線的機器](operations/machine-in-front.md)（英文）。它將請求轉送到主機，並在維護期間顯示維護頁。設定和告警將它稱為 `vm` 或 `office`。只供自己使用的網站沒有這台機器。 |
| Pod | 一個執行中的程式，例如搜尋 API 或網站伺服器。 |
| slot | 一份資料集目錄，以及它專用的索引和搜尋 API。每晚更新時會建立新的 slot，完成後再將搜尋切換過去。第一個名為 `seed`。所有 slot 使用相同的模型。 |
| 發行 | 將新版程式部署到網站，英文稱為 release。發行由 Helm 執行。Helm 會保留最近十個版本，稱為 revision。 |
| 站台鎖 | 主機上的一個檔案，英文稱為 site lease。只有持有站台鎖的人可以變更網站。 |
| Healthchecks | 外部服務，會在發生問題時寄信通知你。前置機器、主機和 Grafana 都向它回報狀態。 |
| Grafana | 從網站內部監看搜尋、憑證和磁碟的程式。 |

各部分的作用詳見[運作方式](architecture.zh-TW.md)。

<a id="is-the-site-well"></a>

## 確認網站狀態

請開啟網站並搜尋一次，這是最可靠的檢查。接著執行下列兩個指令：

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
kubectl --namespace "$SITE_NAMESPACE" get pods
```

- 第一個指令顯示最近一次每晚更新的結果，說明見下一節。
- 第二個指令列出所有 Pod。`STATUS` 應為 `Running`，`READY` 的兩個數字應相同。已經結束的工作會顯示 `Completed`，屬於正常情形。

如果可以搜尋但花費的時間太長，請[找出時間花在哪裡](operations/alarms.zh-TW.md#if-one-search-was-slow)。

除非另有說明，本頁的指令都在主機上執行。請使用你自己的帳號，並先切換到程式碼的資料夾。`SITE_NAMESPACE` 的意思見[指令中的名稱](#names-in-the-commands)。

## 確認每晚更新是否成功

每晚更新的時間見[自動執行的時間](#what-runs-when)。請查看 `/var/lib/depositarai-refresh-status/last-run.json` 中的 `status`，並以 `ended_at` 的結束時間確認這是昨晚的結果。`last_success_at` 是最近一次成功的時間。`status` 有下列幾種：

| 結果 | 意思 | 處理方式 |
| --- | --- | --- |
| `refreshed` | 搜尋已切換到新的資料。 | 無須處理。如果 `reason` 以 [`files_`](operations/nightly-refresh.md#files-of-new-datasets) 開頭，就須查看說明。 |
| `unchanged` | 來源沒有影響搜尋的變更。 | 與上一列相同。 |
| `deferred` | 時間或主機資源不足，因此當晚沒有切換，網站繼續使用舊資料。 | `last_success_at` 在 50 小時以內時，無須處理。超過 50 小時，或這個欄位是空的，就須查明原因。 |
| `skipped` | 當晚的第一次執行在初期中斷。每晚更新每天只會開始一次。 | 與 `deferred` 相同。 |
| `paused` | 一次變更的資料過多，或向量模型已經更換。每晚更新已暫停，等待你確認。 | 確認來源是否確實大幅變更，或是下載的資料有誤。如果變更屬實，就[接受這次變更](operations/nightly-refresh.md#accept-a-large-change)。 |
| `failed` | 每晚更新發生錯誤，或沒有在預定的時間開始。網站繼續使用舊資料。 | 查看紀錄，找出停在哪個步驟。 |

這個檔案不包含失敗的原因，原因記錄在每晚更新的紀錄中：[`stage`](operations/nightly-refresh.md#see-whether-it-worked) 是停止的步驟，`reason` 或 `exception` 是失敗的原因。無論每晚更新以哪個帳號執行，都可以用下列指令查看紀錄：

```sh
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

每晚更新失敗時，網站通常會繼續使用舊的資料，訪客不會察覺，下一晚也會自動重試。**不過，當天必須確認[是否還有 `pending` 的 slot](operations/recovery.zh-TW.md#finish-an-interrupted-refresh)。** 如果有，就無法開始每晚更新，也無法發行新版，每小時的檢查也會失敗。下一次每晚更新在臺灣時間凌晨 3:30 開始，也就是 19:30 UTC。

<a id="what-runs-when"></a>

## 自動執行的時間

| 工作 | 臺灣時間 | UTC | 內容 |
| --- | --- | --- | --- |
| 每晚更新 | 3:30–4:48 | 19:30–20:48 | 取得新的資料集目錄，約在臺灣時間 4:40 將搜尋切換過去。 |
| 每小時的檢查 | 每小時的第 5 分鐘 | 相同 | 將已經不公開的資料集移出搜尋，最多需要 21 分鐘。 |
| 外部檢查 | 每五分鐘 | 相同 | 前置機器檢查網站能否開啟，主機檢查最近一次每晚更新的結果。 |
| 刪除舊的紀錄 | 每天午夜，以主機的時鐘為準 | 相同 | 刪除[容器的舊紀錄](operations/visitor-data.md#what-is-kept-and-for-how-long)。 |

在下列時間，不可變更網站：

| 臺灣時間 | UTC | 不可進行的工作 |
| --- | --- | --- |
| 1:45–3:25 | 17:45–19:25 | 開始發行或更新 k3s。發行之後可能需要退回舊版，如此一來，當晚就不會執行每晚更新。 |
| 3:25–4:48 | 19:25–20:48 | 發行、修復或測試。 |

**如果訪客在臺灣時間 3:25 到 4:48 之間看到有誤的內容，** 請顯示維護頁，並等到每晚更新結束。其他時間則可以立即[退回舊版](#go-back)或進行修復。兩者都會先停用每晚更新的排程，因此進行期間不會開始每晚更新。

如果在每小時的檢查期間開始發行，發行會自動停止，並顯示與鎖有關的訊息。檢查結束後，再重新執行即可。

## 變更網站之前

1. **一次只由一人變更。** 先取得站台鎖。指令見[發行與退回](operations/release.md#show-the-maintenance-page)的 Show the maintenance page 一節（英文）。
2. **避開不可變更的時間。** 這些時間列在[自動執行的時間](#what-runs-when)。
3. **先顯示維護頁。** 變更完成後，關閉維護頁並立即搜尋一次。如果沒有結果，就重新顯示維護頁。

<a id="names-in-the-commands"></a>

### 指令中的名稱

維運頁面的指令使用相同的名稱。每次在主機上開啟新的 shell 時，請先設定這些名稱。第一段指令可以填好後存放在你們自己的維運筆記中，需要時直接貼上：

```sh
export KUBECONFIG=~/.kube/depositarai    # kubectl 和 helm 連線到叢集時使用的檔案
SITE_NAMESPACE=  # 網站在 k3s 中的命名空間，查詢指令為 helm list --all-namespaces
HELM_RELEASE=    # 發行名稱，使用相同的指令查詢
REFRESH_ROOT=    # 存放每晚更新狀態檔的資料夾
SITE_LEASE=      # 站台鎖檔案的絕對路徑，所有維運人員都必須使用同一個
OBS_NAMESPACE=   # 監控所在的命名空間，使用相同的指令查詢
OBS_RELEASE=     # 監控的發行名稱
```

如果網站是以 [`install`](operations/install.md)（英文）安裝的，請略過這兩段指令，改用[安裝頁的指令](operations/install.md#set-the-names)（英文），並閱讀[這類網站的差異](#on-a-site-from-install)。

`SITE_LEASE` 可以是任何空白檔案，但所有維運人員都必須能讀取。不要使用以 `~` 開頭的路徑，因為每個帳號會因此使用不同的檔案，兩個人就可能同時取得站台鎖。`REFRESH_ROOT` 須自行輸入，不要從每晚更新的設定檔複製，否則 shell 會執行該檔案中的內容。

第二段指令不需要修改。`COMMIT` 是網站目前執行的版本。`as_refresh` 會以執行每晚更新的帳號，在這個版本的資料夾中執行指令：

```sh
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r .sourceRevision)
as_refresh() {
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "$COMMIT" "$@"
}
```

在前置機器上，只需要設定 `EDGE_TLS_VM_DIR`，也就是執行中的 proxy 所使用的資料夾。

`KUBECONFIG` 的檔案由 k3s 產生，但只有 root 可以讀取，因此需要先為你的帳號複製一份，每次更新 k3s 之後再重新複製。如果你的家目錄位於網路儲存空間，請改用主機磁碟上的資料夾：

```sh
mkdir -p ~/.kube
sudo install -m 600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/depositarai
```

<a id="on-a-site-from-install"></a>

### 以 install 安裝的網站

以 [`install`](operations/install.md)（英文）安裝的網站，請使用[安裝頁的指令](operations/install.md#set-the-names)（英文）設定名稱。這類網站有三項差異：

- **以 `install` 取代 `make release`。** 文件中寫 `make release` 的地方，請改為[執行 `install`](operations/install.md#start-the-installation)（英文）。執行期間不會開始每晚更新，因此不必先停用排程。
- **沒有前置機器，就沒有維護頁。** 文件要求顯示維護頁時，請改為通知使用網站的人，並結束[連線到網站的指令](operations/install.md#open-a-way-to-the-site)（英文）。文件要求關閉維護頁時，再重新執行該指令。前置機器的檢查可以略過。站台鎖和其他步驟都不變。
- **每晚更新以你自己的帳號，在 `~/depositarAI` 中執行。** 這裡的程式碼必須與網站的版本相同，否則當晚不會執行每晚更新。因此執行 `git pull` 之後，請在同一天執行 `install`。如果 `install` 中途停止，請再執行一次，否則當晚也不會執行。

## 發行新版

**如果網站是以 `install` 安裝的**，請改為依照 [Get a new version](operations/update-the-site.md#get-a-new-version)（英文）進行。本節的步驟適用於以 `make release` 發行的網站。

發行約需十分鐘，期間訪客會看到維護頁。原因、完整步驟和各種結果的處理方式，詳見[發行與退回](operations/release.md#the-steps)（英文）。步驟摘要如下，其中的英文名稱都是該頁的小節：

1. **準備。** 開啟 `tmux`，設定[指令中的名稱](#names-in-the-commands)，再依照 [Prepare](operations/release.md#prepare) 取得最新的 `main`。
2. **確認變更的內容。** 這個步驟不會變更網站，只會列出將更換的映像和設定。如果出現預期之外的項目，就先停止並查明原因。如果包含模型的映像，須[先詢問舊的模型](operations/release.md#when-the-image-of-a-model-changes)：

    ```sh
    make release ARGS="--pull-only $SITE"
    ```

3. **取得站台鎖，並顯示維護頁。** 在準備發行的 shell 中取得站台鎖。如果沒有顯示任何內容，代表[其他人正持有站台鎖](operations/release.md#if-somebody-else-has-the-lease)：

    ```sh
    exec 8<"$SITE_LEASE"
    flock --exclusive --nonblock 8 && echo "You have the site lease."
    ```

    接著在前置機器上執行下列指令，以顯示維護頁：

    ```sh
    echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
    ```

    用瀏覽器開啟網站，確認出現維護頁後再繼續。

4. **停用每晚更新的排程，然後發行。** 最後出現 `release_receipt` 即代表成功：

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    發行失敗時，程式通常會自動退回舊版。此時須查看最後一行訊息，並依照 [How it ended](operations/release.md#how-it-ended) 處理。

5. **比較模型的回答。** 只有更換模型的映像時，才需要這個步驟。以相同的問題詢問新的模型，並與舊模型的回答比較。
6. **關閉維護頁，並立即搜尋一次。** 如果沒有結果，就重新顯示維護頁，並[退回舊版](#go-back)。關閉維護頁的指令同樣在前置機器上執行：

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **完成發行。** 下列指令會重新啟用每晚更新的排程：

    ```sh
    as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
    ```

    最後以 `exec 8<&-` 歸還站台鎖，並依照 [Finish](operations/release.md#finish) 記錄這次發行。

<a id="go-back"></a>

## 退回舊版

如果訪客看到的內容有誤，請先顯示維護頁。臺灣時間 3:25 到 4:48，也就是 19:25 到 20:48 UTC 之間，則須保留維護頁，並等到每晚更新結束。

如果網站是以 `install` 安裝的，請[以 `install` 退回舊版](operations/update-the-site.md#go-back-to-the-version-before)（英文）。其他網站則從頭依照[發行與退回](operations/release.md#go-back)的 Go back 一節（英文）進行。兩者都說明如何查出前一個版本的 commit，再重新安裝該版本。不要從上一節的步驟開始，因為那些步驟會取得最新的 `main`。

**退回舊版前**

- 請[手動移除](operations/withdraw-a-dataset.md)每個必須繼續隱藏的資料集。來源一旦重新公開，舊版就會立即讓訪客搜尋到資料集，可能仍顯示舊內容。
- 請備份每晚更新資料夾中的 `files.json`。舊版會忘記已讀過哪些檔案。
- 請使用舊版的設定。舊版不接受 `reread_per_night`。
- 請另外[確認每晚更新的憑證到期日](operations/k3s-update.md#4-see-that-it-worked)（英文）。舊版沒有到期提醒。

## 搜尋結果中找不到資料集

請在完整的程式碼資料夾中執行。你需要搜尋 API 的設定、掛載的檔案和網路存取權限。請用測試問題和資料集名稱或 ID。這個指令會執行一次搜尋，顯示資料集在哪一步被排除。

```sh
python3 scripts/depositarai.py explain-search 'rainfall' 'rain-1' --top-k 5
```

## 立即移除某個資料集

用兩個指令就能[將資料集移出搜尋](operations/withdraw-a-dataset.md)，約一分鐘後生效。如果每小時的檢查正在執行，最多需要等待 21 分鐘。如果每晚更新正在執行，則須等到臺灣時間 4:48，也就是 20:48 UTC。

如果發布者已將資料集刪除或改為不公開，每小時的檢查會自動將它移出搜尋。不過，如果其他程式正在使用同一個鎖，檢查就會略過這一次，檢查也可能失敗。因此遇到重要的資料集時，請自行搜尋確認。如果仍找得到，就使用上述的兩個指令。

**如果沒有啟用每晚更新，就沒有每小時的檢查，上述的兩個指令也無法使用。** 如果設定為 `refresh: {enabled: false}`，請先[啟用每晚更新](operations/nightly-refresh.md#turn-it-on-or-off)，`install` 會產生這兩個指令需要的檔案。如果這台主機無法使用每晚更新，請顯示維護頁，等到來源已經移除該資料集，再[重新建立資料集目錄](operations/update-the-site.md#make-the-catalog-anew)。

資料集重新公開後，要等下一次每晚更新完成才會重回搜尋，這樣訪客不會看到舊的內容。你手動移除的資料集則不會自動恢復。

## 處理告警

所有告警都由 Healthchecks 以電子郵件寄出。主旨以 `DOWN` 開頭代表發生問題，以 `UP` 開頭代表問題已經解除，其後是告警的名稱。告警解除之前，不會再寄出第二封信。

收到告警時，請先開啟網站並搜尋一次，以判斷問題的影響。如果出現不熟悉的錯誤代碼或訊息，可以在[訊息與代碼](operations/messages.md)中查詢，該頁目前只有英文版。

| 處理時限 | 信件主旨 | 意思 |
| --- | --- | --- |
| **立即處理** | [`depositar-office-vm`](operations/alarms.zh-TW.md#depositar-office-vm) | 前置機器無法開啟網站，訪客很可能也無法使用。先在前置機器上檢查。 |
| **立即處理** | [Search workload has unready…](operations/alarms.zh-TW.md#search-workload-has-unready-or-missing-pods) | 搜尋所需的程式尚未就緒。如果程式剛重新啟動，幾分鐘內會自行恢復。 |
| **立即處理** | [Half or more of edge turn responses…](operations/alarms.zh-TW.md#half-or-more-of-edge-turn-responses-are-5xx) | 至少一半的搜尋回應是伺服器錯誤（5xx）。其他類型的失敗不計入。 |
| **立即處理** | [Many searches show only plain results](operations/alarms.zh-TW.md#many-searches-show-only-plain-results) | 半小時內，至少有三次搜尋未能使用回答模型，而且占需要該模型的搜尋一半以上。模型可能停止回應，也可能是同時搜尋的人數過多。 |
| **當天處理** | [Log collection interrupted](operations/alarms.zh-TW.md#log-collection-interrupted) | 連續五分鐘無法取得紀錄收集程式或其中一個儲存服務的監控資料。 |
| **當天處理** | [Grafana](operations/alarms.zh-TW.md#grafana) | 已有 15 分鐘沒有收到 Grafana 的回報。修復之前，Grafana 的告警都不會寄出，因此須自行查看網站是否正常。 |
| **當天處理** | [Dataset visibility check stale](operations/alarms.zh-TW.md#dataset-visibility-check-stale) | 已有三小時沒有檢查哪些資料集不再公開。 |
| **當天處理** | [`depositar-k3s-refresh`](operations/alarms.zh-TW.md#depositar-k3s-refresh) | 最近一次每晚更新失敗、暫停等待確認、延遲或沒有執行，或是已有 50 小時沒有成功。須在下一次每晚更新於臺灣時間凌晨 3:30 開始之前查看。 |
| **視情況** | [Product certificate expires…](operations/alarms.zh-TW.md#product-certificate-expires-within-30-days) | 網站的憑證即將到期。剩 30 天時，在兩週內處理。剩 7 天時，當天處理。從剩 14 天開始，就無法發行，每晚更新也會停止。 |
| **視情況** | [k3s certificate ends…](operations/k3s-update.md#the-alarm) | k3s 本身的憑證即將到期。剩 90 天時，在幾週內安排一小時處理。剩 14 天時，在幾天內處理。到期後無法發行，每晚更新也會停止。更新或重新啟動 k3s 時，憑證會自動換新。 |
| **視情況** | [k3s image filesystem…](operations/alarms.zh-TW.md#k3s-image-filesystem-at-75-percent) | 存放映像的磁碟空間不足。使用量達 75% 時，在幾天內處理。達 80% 時，當天處理，並且不要匯入映像或發行。 |
| **視情況** | [Sustained public entry…](operations/alarms.zh-TW.md#sustained-public-entry-admission-rejections) | 請求過快或過多，入口已拒絕其中一部分，被拒絕的人需要自行重試。確認他們是否為真正的訪客。 |
| **通常無須處理** | [Public entry abuse signal](operations/alarms.zh-TW.md#public-entry-abuse-signal) | 有人以異常的方式搜尋，入口不一定會阻擋。信中的 `rule` 說明異常的類型。 |

Grafana 的告警信在結尾的 **Last Ping Body** 下方，另有一行文字：

| 文字 | 意思 |
| --- | --- |
| `active` | 告警已經發生。 |
| `no measurement` | 無法取得測量值，因此不能確定網站是否正常。先檢查網站，再檢查監控的 Pod。 |
| `over` | 告警已經解除。 |
| `over`，但主旨為 `DOWN` | 網站沒有問題。這個告警已有一年沒有變化，而 Healthchecks 最多只等待一年。在該告警的頁面按 **Ping Now!** 即可。 |

開始修復之前，請先取得站台鎖，再顯示維護頁，並停用每晚更新的排程。完整步驟和原因詳見[修復之前](operations/recovery.zh-TW.md#before-you-repair-something)。

在[設定電子郵件通知](operations/alarms-by-e-mail.zh-TW.md)之前，Grafana 的告警只會顯示在 Grafana 中。設定完成後，可以[傳送測試告警](operations/alarms-by-e-mail.zh-TW.md#send-a-test-alarm)，確認能收到通知。

<!-- English: 39ce8cc2a129 -->
