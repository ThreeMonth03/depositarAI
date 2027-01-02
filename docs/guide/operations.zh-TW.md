# 網站的日常維運

本頁說明維運網站時經常進行的工作：確認網站狀態、確認每晚更新是否成功、發行新版、退回舊版，以及處理告警。較少進行的工作另有專頁，例如[修復](operations/recovery.zh-TW.md)、[安裝](operations/install.md)、約需一週的[對外開放](operations/open-to-visitors.md)和[憑證](operations/certificates.md)。網站保存哪些訪客資料，以及如何刪除，詳見[訪客資料](operations/visitor-data.md)。你也可以測量[網站能同時處理多少搜尋](reference/limits.md#measure-it)，以及[搜尋結果的品質](reference/quality.md)。除了修復，這些頁面目前只有英文版。

**如果你還不熟悉這個網站，請先在主機上切換到程式碼的資料夾，並執行以下指令。** 它不會變更任何內容。第一行讓 shell 找得到 Helm 和版本夠新的 Python：

```sh
export PATH=~/depositarai-tools/tools/bin:/var/lib/depositarai-release/tools/bin:$PATH
python3 scripts/depositarai.py site
```

指令會列出網站目前的版本和資料集目錄、上次更新的結果、下次更新的時間、公開入口是否開放，以及其他指令需要的名稱。第一行會說明應閱讀手冊的哪些部分：以 `install` 安裝的網站，或以 `make release` 發行的網站。如果同一個叢集有兩個網站，請加上 `--namespace` 和 `--release`。`Kubeconfig` 是指令用來連線到叢集的檔案。**執行其他指令之前，請先以 `export` 將 `KUBECONFIG` 設為這個檔案，** `kubectl` 和 `helm` 才會連線到同一個叢集。如果你的網站在另一個叢集，請改設為該叢集的檔案，再執行一次。所有時間都是 UTC。這個指令不會檢查[前置機器](operations/machine-in-front.md)（英文）。

如果每晚更新的設定顯示為 `unknown`，請在 `site` 之後加上設定檔的路徑。如果更新已暫停，請依照 `Reason` 查看[處理方式](operations/nightly-refresh.md#it-has-paused)（英文）。最後幾行說明[網站的哪些部分可以使用](operations/messages.md#what-works-now)（英文）。

## 網站的組成

```text
訪客 → 前置機器 → 主機（k3s）

主機內部：入口 → 網站伺服器 → 搜尋 API → 索引和模型
```

| 名詞 | 意思 |
| --- | --- |
| 主機 | 執行整個網站的機器。主機上的 k3s 是小型的 Kubernetes，用來管理容器。 |
| 前置機器 | [訪客唯一能連線的機器](operations/machine-in-front.md)（英文）。它將請求轉送到主機，並在維護期間顯示維護頁。只供自己使用的網站沒有這台機器。 |
| Pod | 一個執行中的程式，例如搜尋 API 或網站伺服器。 |
| slot | 一份資料集目錄，以及它專用的索引和搜尋 API。每晚更新時會建立新的 slot，完成後再將搜尋切換過去。第一個名為 `first`，舊站沿用 `seed`。所有 slot 使用相同的模型。 |
| 發行 | 將新版程式部署到網站，英文稱為 release。發行由 Helm 執行。Helm 會保留最近十個版本，稱為 revision。 |
| 站台鎖 | 主機上的一個檔案，英文稱為 site lease。只有持有站台鎖的人可以變更網站。 |
| Healthchecks | 外部服務，會在發生問題時寄信通知你。前置機器、主機和 Grafana 都向它回報狀態。 |
| Grafana | 從網站內部監看搜尋、模型和憑證的程式。 |

各部分的作用詳見[運作方式](architecture.zh-TW.md)。

<a id="old-words"></a>

### 舊名稱

部分程式、檔案和告警的名稱仍沿用較早的用詞：

| 名稱中的字 | 意思 |
| --- | --- |
| `depositar-`、`depositar_` | depositar AI 這套軟體，而不是資料集目錄 depositar |
| `office`、`vm` | 前置機器。只有 `office-origin` 在主機上執行，負責接收前置機器轉送的請求。 |
| `bff` | 網站伺服器 |
| `native` | 網站本身。`native-gateway` 是網站在內部使用的憑證。 |
| `scope` | 判斷訊息是否在找資料的[小型模型](reference/questions.md#when-a-message-is-refused)（英文） |
| `filtered-embedding` | 比較意思所用的向量模型 |
| `shadow` | 網站本身，例如網路規則 `shadow-dns`。它不是測試用的複本。 |
| `eligibility` | [已移除的資料集](operations/withdraw-a-dataset.zh-TW.md)清單 |
| `visibility` | 每小時的檢查 |
| `trace` | [訪客分享給你的搜尋](operations/visitor-data.md#let-visitors-share-a-search)（英文） |
| `profile` | [每晚更新](operations/nightly-refresh.md#files-of-new-datasets)從檔案讀到的內容（英文） |

<a id="is-the-site-well"></a>

## 確認網站狀態

請開啟網站並搜尋一次，這是最可靠的檢查。接著執行下列兩個指令：

```sh
export SITE_NAMESPACE=    # site 輸出中的 Namespace
cat /var/lib/depositarai-refresh-status/last-run.json
kubectl --namespace "${SITE_NAMESPACE:?}" get pods
```

- 第一個指令顯示最近一次每晚更新的結果，說明見下一節。
- 第二個指令列出所有 Pod。`STATUS` 應為 `Running`，`READY` 的兩個數字應相同。已經結束的工作會顯示 `Completed`，屬於正常情形。

如果所有 Pod 都已就緒，搜尋卻仍然失敗，請[追蹤那一次請求](operations/alarms.zh-TW.md#follow-one-request)。如果可以搜尋但花費的時間太長，請[找出時間花在哪裡](operations/alarms.zh-TW.md#if-one-search-was-slow)。如果只有某個資料集沒有出現，請[查詢原因](operations/messages.md#a-dataset-doesnt-appear)。

除非另有說明，本頁的指令都在主機上執行。請使用你自己的帳號，並先切換到程式碼的資料夾。這些指令使用的其他名稱見[指令中的名稱](#names-in-the-commands)。

<a id="did-the-nightly-refresh-work"></a>

## 確認每晚更新是否成功

每晚更新的時間見[自動執行的時間](#what-runs-when)。請查看 `/var/lib/depositarai-refresh-status/last-run.json` 中的 `status`，並以 `ended_at` 的結束時間確認這是昨晚的結果。`last_success_at` 是最近一次成功的時間。如果每晚更新拒絕開始，原因會寫在同一個資料夾的 `last-refusal.json`。`site` 顯示最近一次執行的結果，只有拒絕的日期（UTC）比它晚時，才改為顯示拒絕的原因。`status` 有下列幾種：

| 結果 | 意思 | 處理方式 |
| --- | --- | --- |
| `refreshed` | 搜尋已切換到新的資料。 | 除非結果中有 [`next_step`](operations/nightly-refresh.md#see-whether-it-worked)，否則無須處理。 |
| `unchanged` | 來源沒有影響搜尋的變更。 | 與上一列相同。 |
| `deferred` | 時間或主機資源不足，因此當晚沒有切換，網站繼續使用舊資料。 | `last_success_at` 在 50 小時以內時，無須處理。超過 50 小時，或這個欄位是空的，就須查明原因。 |
| `skipped` | 每晚更新無法開始，或當晚的第一次執行在初期中斷。每天只會開始一次。 | 與 `deferred` 相同。 |
| `paused` | 每晚更新已暫停，等待你確認。 | 請依照[暫停原因](operations/nightly-refresh.md#it-has-paused)處理。 |
| `failed` | 每晚更新發生錯誤，或沒有在預定的時間開始。網站通常會繼續使用舊資料。 | 查看紀錄，找出停在哪個步驟。 |

如果檔案中有 `next_step`，請依照其中的指示處理。失敗的詳細原因在每晚更新的紀錄中：[`stage`](operations/nightly-refresh.md#see-whether-it-worked) 是停止的步驟，`reason` 或 `exception` 是失敗的原因。無論每晚更新以哪個帳號執行，都可以用下列指令查看紀錄：

```sh
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

如果 `site` 顯示 `interrupted`，表示每晚更新已開始，但沒有留下結果。請查看當天的紀錄。

如果更新服務已停止，而 `site` 仍顯示有待處理的 slot，請在當天[完成中斷的更新](operations/recovery.zh-TW.md#finish-an-interrupted-refresh)。在此之前，發行和每晚更新都會停止。兩個 slot 使用同一份清單時，每小時的檢查仍可移除資料集。

<a id="what-runs-when"></a>

## 自動執行的時間

以下是預設的時間。如果你的網站[更改了每晚更新的開始時間](operations/nightly-refresh.md#choose-when-it-starts)（英文），每晚更新、AI 尋找缺少的項目，以及不可變更網站的時間，都會跟著提早或延後。

| 工作 | 臺灣時間 | UTC | 內容 |
| --- | --- | --- | --- |
| 每晚更新 | 3:30–4:48 | 19:30–20:48 | 取得新的資料集目錄，約在臺灣時間 4:40 將搜尋切換過去。 |
| AI 尋找缺少的項目 | 4:55–7:15 | 20:55–23:15 | [開啟這項功能](operations/nightly-refresh.md#let-ai-look-for-missing-entries)（英文）後才會執行。這段時間的搜尋可能比較慢。 |
| 每小時的檢查 | 每小時的第 5 分鐘 | 相同 | 將已經不公開的資料集移出搜尋，最多需要 21 分鐘。 |
| 外部檢查 | 每五分鐘 | 相同 | 前置機器檢查網站能否開啟，主機檢查每晚更新的結果、憑證效期和磁碟空間。 |
| 刪除舊的紀錄 | 每天午夜，以主機的時鐘為準 | 相同 | 刪除[容器的舊紀錄](operations/visitor-data.md#what-is-kept-and-for-how-long)。 |

在下列時間，不可變更網站：

| 臺灣時間 | UTC | 不可進行的工作 |
| --- | --- | --- |
| 1:45–3:25 | 17:45–19:25 | 發行新版或更新 k3s。之後可能需要退回舊版，如此一來，當晚就不會執行每晚更新。[退回舊版](#go-back)本身則不受此限。 |
| 3:25–4:48 | 19:25–20:48 | 發行、修復或測試。 |

**如果訪客在每晚更新期間看到有誤的內容，** 請顯示維護頁，並等到更新結束。其他時間則可以立即[退回舊版](#go-back)或進行修復。這兩項工作都需要由你先停用每晚更新的排程，進行期間才不會開始每晚更新。

如果在每小時的檢查期間開始發行，發行會自動停止，並顯示與鎖有關的訊息。檢查結束後，再重新執行即可。

<a id="before-you-change-the-site"></a>

## 變更網站之前

1. **一次只由一人變更。** 先取得站台鎖。指令見[發行與退回](operations/release.md#show-the-maintenance-page)的 Show the maintenance page 一節（英文）。
2. **避開不可變更的時間。** 這些時間列在[自動執行的時間](#what-runs-when)。
3. **先顯示維護頁。** 變更完成後，關閉維護頁並立即搜尋一次。如果沒有結果，就重新顯示維護頁。

<a id="names-in-the-commands"></a>

### 指令中的名稱

維運頁面的指令使用相同的名稱。如果 `site` 的第一行寫著 `install`，請略過這裡的兩段指令，改用[安裝頁的指令](operations/install.md#set-the-names)（英文），並閱讀[這類網站的差異](#on-a-site-from-install)。

其他網站每次在主機上開啟新的 shell 時，請先設定這些名稱。第一段指令可以填好後存放在你們自己的維運筆記中，需要時直接貼上。大部分的值都可以從 `site` 的輸出取得：

```sh
export PATH=/var/lib/depositarai-release/tools/bin:$PATH    # Helm 和 Python 的位置
export KUBECONFIG=~/.kube/depositarai    # 必須是 site 顯示的 Kubeconfig
export SITE_NAMESPACE=  # site 輸出中的 Namespace
export HELM_RELEASE=    # Release
export REFRESH_ROOT=    # 每晚更新的帳號之後的 Folder
REFRESH_CONFIG=  # Refresh settings
export SITE_LEASE=/var/lib/depositarai-site.lock    # 站台鎖，所有維運人員都使用同一個檔案
OBS_NAMESPACE=   # 監控所在的命名空間，查詢指令為 helm list --all-namespaces
OBS_RELEASE=     # 監控的發行名稱，使用相同的指令查詢
```

所有維運人員的 `SITE_LEASE` 必須是同一個檔案，否則兩個人可能同時取得站台鎖。`site` 會顯示這台主機上是否有慣用的檔案。如果沒有，請詢問其他人使用哪一個。**如果聯絡不到任何人，就不要變更任何內容。** 只有[顯示維護頁](operations/open-to-visitors.md#shut-visitors-out-at-once)（英文）不需要站台鎖。新網站請建立一次這個檔案：`[ -e "$SITE_LEASE" ] || sudo install -m 0644 /dev/null "$SITE_LEASE"`。`REFRESH_ROOT` 須自行輸入，不要從每晚更新的設定檔複製，否則 shell 會執行該檔案中的內容。

第二段指令不需要修改。`COMMIT` 是網站目前執行的版本，由 Helm 提供，因此 `site` 顯示 `unknown` 時也能取得。`as_refresh` 會以執行每晚更新的帳號，在這個版本的資料夾中執行指令。如果沒有版本，它就會停止：

```sh
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.sourceRevision // empty')
as_refresh() {
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "${COMMIT:?}" "$@"
}
```

<a id="on-the-machine-in-front"></a>在前置機器上，只需要設定 `EDGE_TLS_VM_DIR`，也就是執行中的 proxy 所使用的資料夾。Docker 可以查出這個路徑，請自行輸入：

```sh
docker inspect --format \
  '{{range .Mounts}}{{if eq .Destination "/run/edge-tls"}}{{.Source}}{{end}}{{end}}' \
  "$(docker ps --quiet --filter name=depositar-office-edge)"
EDGE_TLS_VM_DIR=    # 上一個指令顯示的路徑
```

`KUBECONFIG` 的檔案由 k3s 產生，只有 root 能讀取。首次使用和每次更新 k3s 後，請為你的帳號複製一份。如果你的家目錄位於網路儲存空間，請改用主機磁碟上的資料夾：

```sh
mkdir -p ~/.kube
sudo install -m 600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/depositarai
```

<a id="the-version-of-helm"></a>

### Helm 的版本

每一版網站都附有測試過的 Helm，目前是 Helm 4。上面的指令會設定它的路徑，請不要改用其他版本。**如果你的網站是用 Helm 3 安裝的，不需要另外做任何事。** 兩者都能讀取對方儲存的紀錄，因此也可以退回使用 Helm 3 的版本。

每次安裝與發布都會加上 `--server-side=false`。否則每晚更新或維運人員改過叢集中的某個欄位後，Helm 4 會在該欄位停止。如果你自己用 `helm` 指令變更網站，也請加上這個選項。

<a id="on-a-site-from-install"></a>

### 以 install 安裝的網站

以 [`install`](operations/install.md)（英文）安裝的網站，請使用[安裝頁的指令](operations/install.md#set-the-names)（英文）設定名稱。這類網站有三項差異：

- **以 `install` 取代 `make release`。** 文件中寫 `make release` 的地方，請改為[執行 `install`](operations/install.md#start-the-installation)（英文）。執行期間不會開始每晚更新，因此不必先停用排程。
- **沒有前置機器，就沒有維護頁。** 文件要求顯示維護頁時，請改為通知使用網站的人，並在執行 `kubectl port-forward` [連線到網站](operations/install.md#open-a-way-to-the-site)（英文）的視窗按 Ctrl+C。接著執行 `pgrep -af port-forward`，結果中不能再有你的命名空間。如果是同事留下的連線，請以 `kill` 加上該行開頭的數字結束它。文件要求關閉維護頁時，再重新執行該指令。前置機器的檢查可以略過。站台鎖和其他步驟都不變。
- **每晚更新以你自己的帳號，在 `~/depositarAI` 中執行。** 這裡的程式碼必須與網站的版本相同，否則當晚不會執行每晚更新。因此[更新網站](operations/update-the-site.md#get-a-new-version)（英文）時，請在開始的當天完成。如果 `install` 中途停止，請再執行一次，否則當晚也不會執行。

## 發行新版

**使用 install 時**，請改為依照 [Get a new version](operations/update-the-site.md#get-a-new-version)（英文）進行。本節的步驟適用於以 `make release` 發行的網站。

發行約需十分鐘，期間訪客會看到維護頁。原因、完整步驟和各種結果的處理方式，詳見[發行與退回](operations/release.md#the-steps)（英文）。步驟摘要如下，其中的英文名稱都是該頁的小節：

1. **準備。** 開啟 `tmux`，設定[指令中的名稱](#names-in-the-commands)，再依照 [Prepare](operations/release.md#prepare) 取得最新的 `main`。
2. **確認變更的內容。** 這個步驟會下載映像，但不會變更網站。它會列出將更換的映像，以及將變更的設定名稱。如果出現預期之外的項目，就先停止並查明原因。如果包含模型的映像，請[先記下幾次搜尋的結果](operations/release.md#when-the-image-of-a-model-changes)：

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
    echo unknown >"${EDGE_TLS_VM_DIR:?}/maintenance"
    ```

    用瀏覽器開啟網站，看到「搜尋服務暫時無法使用」後再繼續。「服務暫時無法使用」是另一個頁面，代表網站沒有回應。

4. **停用每晚更新的排程，然後發行。** 最後以 `Result:` 開頭的那一行，會說明發行的結果：

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    如果結果不是 `the new version runs`，請在 [How it ended](operations/release.md#how-it-ended) 查詢處理方式。

5. **比較模型的回答。** 只有更換模型的映像時，才需要這個步驟。以相同的問題詢問新的模型，並與舊模型的回答比較。
6. **關閉維護頁，並立即搜尋一次。** 如果沒有結果，就重新顯示維護頁，並[退回舊版](#go-back)。關閉維護頁的指令同樣在前置機器上執行：

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **重新啟用每晚更新，並歸還站台鎖。** 指令見 [Finish](operations/release.md#finish) 一節。

<a id="go-back"></a>

## 退回舊版

如果訪客看到的內容有誤，請先[顯示維護頁](operations/open-to-visitors.md#shut-visitors-out-at-once)（英文）。如果只有摘要有誤，請改為執行 `python3 scripts/depositarai.py entry summaries-on-request`。搜尋可以繼續使用，但訪客按下按鈕後仍會看到摘要。摘要恢復正常之後，請以 `summaries-automatic` 換回原本的方式。如果[每晚更新](#what-runs-when)正在執行，則須等到更新結束。

如果網站是以 `install` 安裝的，請[以 `install` 退回舊版](operations/update-the-site.md#go-back-to-the-version-before)（英文）。其他網站則從頭依照[發行與退回](operations/release.md#go-back)的 Go back 一節（英文）進行。兩者都會說明如何查出前一個版本的 commit，並重新安裝該版本。不要從上一節的步驟開始，因為那些步驟會取得最新的 `main`。

## 立即移除某個資料集

**如果情況緊急，** 請先[停止對外服務](operations/open-to-visitors.md#shut-visitors-out-at-once)（英文）。接著執行一個指令，就能[將資料集移出搜尋](operations/withdraw-a-dataset.zh-TW.md)，約一分鐘後生效。指令需要資料集的名稱，也就是它在來源網站的網址的最後一段。如果每小時的檢查正在執行，最多需要等待 21 分鐘。如果[每晚更新](#what-runs-when)正在執行，則須等到更新結束。

如果發布者已將資料集刪除或改為不公開，每小時的檢查會自動將它移出搜尋。不過，如果其他程式正在使用同一個鎖，檢查就會略過這一次，檢查也可能失敗。因此遇到重要的資料集時，請自行搜尋確認。如果仍找得到，就使用上述指令。未啟用每晚更新的網站也能使用這個指令。這類網站沒有每小時的檢查，因此所有不應出現的資料集都須由你自行移除。

資料集重新公開後會自動恢復，但不會馬上出現，要先由每晚更新重新讀取。如果上一份資料集目錄還留有它的不同內容，這筆資料集會繼續隱藏，直到那份目錄被換掉。資料變動不多時，可能要等好幾週。如果舊內容可以公開，請用 `withdrawals … remove` 提早恢復。你手動移除的資料集不會自動恢復，須由你恢復。

## 處理告警

所有告警都由 Healthchecks 以電子郵件寄出。主旨以 `DOWN` 開頭代表發生問題，以 `UP` 開頭代表問題已經解除，其後是告警的名稱。告警解除之前，不會再寄出第二封信。

收到告警時，請先開啟網站並搜尋一次，以判斷問題的影響。如果出現不熟悉的錯誤代碼或訊息，可以在[訊息與代碼](operations/messages.md)中查詢，該頁目前只有英文版。

| 處理時限 | 信件主旨 | 意思 |
| --- | --- | --- |
| **立即處理** | [`depositar-office-vm`](operations/alarms.zh-TW.md#depositar-office-vm) | 前置機器無法開啟網站，訪客很可能也無法使用。先在前置機器上檢查。 |
| **立即處理** | [Search workload has unready…](operations/alarms.zh-TW.md#search-workload-has-unready-or-missing-pods) | 搜尋所需的程式尚未就緒。如果程式剛重新啟動，幾分鐘內會自行恢復。 |
| **立即處理** | [Half or more of edge turn responses…](operations/alarms.zh-TW.md#half-or-more-of-edge-turn-responses-are-5xx) | 至少一半的搜尋回應是伺服器錯誤（5xx）。其他類型的失敗不計入。 |
| **立即處理** | [Many searches show only plain results](operations/alarms.zh-TW.md#many-searches-show-only-plain-results) | 半小時內，至少有三次搜尋未能使用語言模型，而且占需要語言模型的搜尋一半以上。模型可能停止回應，也可能是同時搜尋的人數過多。 |
| **立即處理** | [Model call overdue or completion uncertain](operations/alarms.zh-TW.md#model-call-overdue-or-completion-uncertain) | 模型呼叫逾時，或同一用途在約五分鐘內有兩次呼叫失敗。 |
| **當天處理** | [Model missing from GPU](operations/alarms.zh-TW.md#model-missing-from-gpu) | 請確認模型有多少載入 GPU，並檢查上下文長度。 |
| **當天處理** | [Log collection interrupted](operations/alarms.zh-TW.md#log-collection-interrupted) | 紀錄收集程式或兩個紀錄儲存服務之一，已有五分鐘沒有運作或找不到。 |
| **當天處理** | [Grafana](operations/alarms.zh-TW.md#grafana) | 已有 15 分鐘沒有收到 Grafana 的回報。修復之前，Grafana 的告警都不會寄出，因此須自行查看網站是否正常。 |
| **當天處理** | [Dataset visibility check stale](operations/alarms.zh-TW.md#dataset-visibility-check-stale) | 已有三小時沒有檢查哪些資料集不再公開。 |
| **當天處理** | [`depositar-k3s-refresh`](operations/alarms.zh-TW.md#depositar-k3s-refresh) | 最近一次每晚更新失敗、暫停等待確認、延遲或沒有執行，或是已有 50 小時沒有成功。請在下一次每晚更新開始前查看。 |
| **視情況** | [`depositar-disk`](operations/alarms.zh-TW.md#depositar-disk) | 如果磁碟快滿了，或主機無法檢查磁碟，請在當天處理。如果所有代碼都以 `_warning` 結尾，請在幾天內處理。 |
| **當天處理** | [Product certificate source unreadable](operations/alarms.zh-TW.md#product-certificate-source-unreadable) | 請檢查信中所列的 Secret 或入口。 |
| **視情況** | [Product certificate expires…](operations/alarms.zh-TW.md#product-certificate-expires-within-30-days) | 網站的憑證即將到期。剩 30 天時，在兩週內處理。剩 7 天時，當天處理。從剩 14 天開始，就無法發行，每晚更新也會停止。 |
| **視情況** | [k3s certificate ends…](operations/k3s-update.md#the-alarm) | k3s 本身的憑證即將到期。剩 90 天時，在幾週內安排一小時處理。剩 14 天時，在幾天內處理。到期後無法發行，每晚更新也會停止。更新或重新啟動 k3s 時，憑證會自動換新。 |
| **視情況** | [Sustained public entry…](operations/alarms.zh-TW.md#sustained-public-entry-admission-rejections) | 請求過快或過多，入口已拒絕其中一部分，被拒絕的人需要自行重試。確認他們是否為真正的訪客。 |
| **通常無須處理** | [Public entry abuse signal](operations/alarms.zh-TW.md#public-entry-abuse-signal) | 有人以異常的方式使用網站，入口已將這位訪客封鎖 10 分鐘。信中的 `rule` 說明異常的類型。 |

Grafana 的告警信在結尾的 **Last Ping Body** 下方，另有一行文字：

| 文字 | 意思 |
| --- | --- |
| `active` | 告警已經發生。 |
| `no measurement` | 無法取得測量值，因此不能確定網站是否正常。先檢查網站，再檢查監控的 Pod。 |
| `over` | 告警已經解除。 |
| `over`，但主旨為 `DOWN` | 網站沒有問題。這個告警已有一年沒有變化，而 Healthchecks 最多只等待一年。在該告警的頁面按 **Ping Now!** 即可。 |

開始修復之前，請先取得站台鎖，再顯示維護頁，並停用每晚更新的排程。完整步驟和原因詳見[修復之前](operations/recovery.zh-TW.md#before-you-repair-something)。

在[設定電子郵件通知](operations/alarms-by-e-mail.zh-TW.md)之前，Grafana 的告警只會顯示在 Grafana 中。設定完成後，可以[傳送測試告警](operations/alarms-by-e-mail.zh-TW.md#send-a-test-alarm)，確認能收到通知。

<a id="close-the-site-for-a-day"></a>

## 關閉網站一天

如果必須立即停止對外服務，請略過其他步驟，直接[顯示維護頁](operations/open-to-visitors.md#shut-visitors-out-at-once)（英文）。如果是事先安排的關閉，請依照下列步驟進行：

1. 提前幾天在網站上[顯示公告](operations/release.md#tell-visitors-about-the-work)。
2. 當天[顯示維護頁](operations/release.md#show-the-maintenance-page)，並填入重新開放的時間。沒有前置機器的網站請[改用另一種做法](#on-a-site-from-install)。顯示維護頁之後，你會收到一次 `depositar-office-vm` 告警。
3. 主機保持開機。顯示維護頁期間，每晚更新、每小時的檢查，以及過期搜尋紀錄的刪除都會照常進行。如果主機必須關機，請先完成[關機前的準備](operations/visitor-data.md#after-a-time-offline)，開機後再進行[重新啟動之後的檢查](operations/recovery.zh-TW.md#after-a-restart-of-the-machine)。
4. 重新開放時，先用 `site` 查看網站的狀態，再[關閉維護頁](operations/release.md#take-the-page-off)，並立即搜尋一次。

<a id="change-a-key"></a>

## 更換金鑰

如果網站以 [`install`](operations/install.md)（英文）安裝，你可以單獨更換一組金鑰，例如懷疑有人取得了 `private` 資料夾的複本時。使用這組金鑰的程式會重新啟動，因此會有幾分鐘無法搜尋。

1. 切換到網站目前版本的程式碼資料夾，並[設定指令中的名稱](operations/install.md#set-the-names)（英文）。如果網站有公開入口，請先關閉，並等到出現 `Entry closed.`：

    ```sh
    python3 scripts/depositarai.py entry close
    ```

2. 產生新的金鑰，這裡以 `edge-key` 為例。結束時必須看到 `The site now uses the new edge-key.`：

    ```sh
    python3 scripts/depositarai.py install --rotate edge-key ~/my-site/site.yaml
    ```

3. 如果你關閉了入口，請重新開放，並從網站的網址搜尋一次。如果網頁無法開啟，可能是 `install` 也更換了 CA，請[重新建立接收連線的程式所用的 Secret](operations/machine-in-front.md#make-the-certificates)（英文）。

    ```sh
    python3 scripts/depositarai.py entry open
    ```

**如果中途停止，** 請執行不加 `--rotate` 的 `install`，直到完成為止。[退回舊版](operations/update-the-site.md#go-back-to-the-version-before)（英文）之前也必須先完成這一步，因為舊版無法讀取只更換了一半的憑證。完成後請再更換一次金鑰，因為上次可能在產生新金鑰之前就停止了。

| 名稱 | 用途 | 其他影響 |
| --- | --- | --- |
| `session_redis_password` | 儲存目前搜尋的資料庫的密碼 | 從公開入口進入的訪客會失去目前的搜尋。 |
| `api_key` | 搜尋 API 的金鑰 | 每晚更新執行過之後就無法更換。 |
| `native-gateway` | 網站內部使用的憑證 | |
| `edge-key` | 證明請求來自公開入口 | |
| `redis-password` | 儲存額度的資料庫的密碼 | |
| `antibot-signing-key` | 通過瀏覽器驗證的簽章 | 訪客須重新通過驗證。 |
| `guest-session-secret` | 識別每位訪客的簽章 | 訪客會失去目前的搜尋，額度也會重新計算。 |
| `public-edge`、`public-entry`、`public-edge-hop` | 公開入口的憑證 | |

從 `edge-key` 起的名稱只適用於有公開入口的網站。入口重新啟動後，遭到封鎖的瀏覽器可以再次進入。舊憑證在到期之前仍然有效，因此如果別人持有它的私鑰，請[更換 CA](operations/certificates.md#replace-a-ca)（英文）。

<a id="when-a-colleague-leaves"></a>

## 維運人員離職時

請趁對方還能回答問題時完成交接。

1. **找出以對方帳號執行的程式。** `site` 會顯示執行每晚更新的帳號。在主機和前置機器上執行 `ls /var/lib/systemd/linger`，可以列出哪些帳號的排程和通道不需要登入就會執行。請保留這類帳號，因為相關的程式和檔案都需要它。只要更換密碼和 SSH 金鑰即可。
2. **接手對方保管的內容。** 包括[設定、金鑰和清單](operations/recovery.zh-TW.md#what-to-keep-elsewhere)，以及 Healthchecks 和模型服務的帳號。執行 `as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" list` 時，[手動移除的資料集](operations/withdraw-a-dataset.zh-TW.md)會標示為 `manual`，請向對方問清楚移除的原因。
3. **停用原有的存取權限。** 刪除對方的其他帳號和 SSH 金鑰。kubeconfig 的複本最長一年內仍然有效，因此須[關閉 6443 連接埠](operations/install.md#close-the-ports)，不讓其他機器連線。如果對方能讀取 `private` 資料夾，請[更換網站的金鑰](#change-a-key)。接著更換[模型服務的金鑰](operations/models.md#replace-the-key-of-a-model-service)和 [ping key](operations/alarms-by-e-mail.zh-TW.md#change-the-ping-key)。如果對方持有某個 CA 的私鑰，也要[更換這個 CA](operations/certificates.md#replace-a-ca)。
4. **[修改](operations/release.md#change-a-setting) `operator.email`。** 只有在原本填寫對方的信箱時才需要。
5. **確認你能獨自操作。** 執行 `site`，再取得並歸還站台鎖。隔天早上[查看四項檢查](operations/alarms.zh-TW.md#read-both-checks)。

<!-- English: 5ceaeb9b458d -->
