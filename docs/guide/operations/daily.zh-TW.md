# 每天會用到的維運步驟

這頁只寫平常會做的事：看網站好不好、今晚的更新有沒有成功、發新版、退回舊版，還有收到
告警怎麼辦。安裝、憑證和重建這些不常做的事，在[英文的維運手冊](../operations.md)裡。

先認識幾個詞：

| 詞 | 意思 |
| --- | --- |
| 主機 | 跑整個網站的那台機器，上面有 k3s。k3s 是管理容器的系統。 |
| 辦公室 VM | 訪客連的是它。它把請求轉給主機，也負責顯示「維護中」的頁面。 |
| Pod | 一個跑起來的程式，例如搜尋 API 或網站伺服器。 |
| slot | 一份資料目錄加上讀它的搜尋 API。每晚更新時會做一份新的，好了再換過去。 |
| 發行（release） | 換上新版的程式。用 Helm 做，所以退得回去。 |
| 站台鎖 | 一次只讓一個人動網站。發行前拿，做完還。 |

下面的指令都在主機上，用你自己的帳號，在程式碼的資料夾裡執行。`SITE_NAMESPACE` 是網站在
k3s 裡的名稱空間，請先設好。

## 網站好嗎？

打開網站搜尋一次，這是最準的檢查。接著看這兩項：

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
kubectl --namespace "$SITE_NAMESPACE" get pods
```

- 第一個指令是昨晚更新的結果，下一節有說明。
- 第二個指令列出所有 Pod。`STATUS` 要是 `Running`，`READY` 的兩個數字要一樣。已經結束的
  工作顯示 `Completed`，那是正常的。

另外有兩個小程式每五分鐘檢查一次：辦公室 VM 看網站打不打得開，主機看昨晚的更新有沒有
成功。Grafana 則在裡面看搜尋、憑證和磁碟。壞了，Healthchecks 會寄信給你。

## 今晚的更新有沒有成功？

每天台灣時間凌晨 3:30 開始，4:40 左右換上新資料，4:48 以前一定結束。**3:25 到 4:48 不要
發行，也不要動主機。**

看 `/var/lib/depositarai-refresh-status/last-run.json` 裡的 `status`。`ended_at` 是結束的
時間，也要看，才知道這是不是昨晚的結果。`last_success_at` 是上次成功的時間：

| 結果 | 意思 | 要做什麼 |
| --- | --- | --- |
| `refreshed` | 換上新的資料了 | 不用做 |
| `unchanged` | 來源沒有會影響搜尋的變動 | 不用做 |
| `deferred` | 時間不夠，或主機騰不出資源，所以今晚不換，網站繼續用舊資料 | 看 `last_success_at`。不到 50 小時前就不用管。更久以前，或是空的，就要查 |
| `paused` | 一次變動太多，或向量模型換過了，所以停下來等你看 | 看是來源真的大改，還是資料抓壞了。真的大改，就[接受這次變動](nightly-refresh.md#accept-a-large-change) |
| `failed` | 出錯了，或沒在該開始的時間開始。網站繼續用舊資料 | 看紀錄，找出停在哪一步 |

`refreshed` 和 `unchanged` 都算成功。這個檔案不寫原因，原因在紀錄裡：`stage` 是停在哪一步，
`reason` 或 `exception` 是為什麼。紀錄用這個指令看，要用負責更新的帳號執行：

```sh
journalctl --user -u depositarai-k3s-refresh.service --since "3 days ago"
```

更新失敗不會讓網站停掉，只是資料舊一點，所以不用半夜起來修。

## 發行新版

大約十分鐘，這段時間訪客會看到維護頁。台灣時間凌晨 1:45 到 4:48 不要開始，每小時的前十分鐘也
不要。[Release the site](release.md#the-steps) 有原因、完整的步驟，以及每種結果該怎麼辦。
流程是這樣：

1. **準備。** 照 [Prepare](release.md#prepare) 取得最新的 `main`，再把要用的名稱設好，例如
   `SITE` 和 `as_refresh`。`as_refresh` 會用更新帳號執行後面的指令。
2. **看會換什麼。** 這一步不會動到網站，只列出會換的映像和設定。只要有一項你沒料到，就先
    停下來查清楚：

    ```sh
    make release ARGS="--pull-only $SITE"
    ```

3. **拿站台鎖，開維護頁。** 維護頁在辦公室 VM 上開：

    ```sh
    echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
    ```

    用瀏覽器打開網站，看到維護頁了才往下做。

4. **停掉更新的排程，然後發行。** 最後看到 `release_receipt` 就是成功：

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    失敗時，它多半會自己退回舊版。看最後一行寫什麼，再照
    [How it ended](release.md#how-it-ended) 做。

5. **換了模型的映像才要做：** 直接問模型同樣的問題，比較發行前後的回答。發行前的回答要在
   第 2 步先存好，做法見 [See what would change](release.md#1-see-what-would-change)。
6. **關掉維護頁，馬上搜尋一次。** 沒有結果就把維護頁開回來，然後退回舊版。關掉的指令一樣在
    辦公室 VM 上執行：

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **收尾。** 這會把每晚更新的排程開回來：

    ```sh
    as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
    ```

    最後還站台鎖，並照 [Finish](release.md#6-finish) 記下這次發行。

## 退回舊版

跟發行一樣，只是第 1 步改用舊的 commit。退回以後也要搜尋一次，並記下這次發行。

- 要退回的如果是**資料**，不是程式，見
  [Leave a wrong catalog](recovery.md#leave-a-wrong-catalog)。
- 發行指令本身壞了，才需要[用 Helm 手動退回](release.md#go-back-by-hand)。

## 收到告警

告警都是 Healthchecks 寄來的信。標題開頭是 `DOWN` 表示出事了，`UP` 表示已經好了，後面是告警的
名稱。同一個告警還沒好之前，不會再寄第二封。

先打開網站搜尋一次，就知道急不急。

| 信件標題 | 意思 | 急嗎？ |
| --- | --- | --- |
| [`depositar-office-vm`](alarms.md#depositar-office-vm) | 從辦公室打不開網站 | 急 |
| [Grafana](alarms.md#grafana) | 15 分鐘沒有 Grafana 的消息。它停了、沒在檢查，或是信送不出去。修好以前，下面的告警都不會寄來。 | 當天處理，這段時間自己多看網站 |
| [Search workload has unready…](alarms.md#search-workload-has-unready-or-missing-pods) | 搜尋的程式沒有就緒。剛重開機時，幾分鐘內會自己好。 | 急 |
| [Half or more of edge turn responses…](alarms.md#half-or-more-of-edge-turn-responses-are-5xx) | 搜尋的回應有一半以上是伺服器錯誤（5xx）。用別種方式失敗的搜尋不算在內。 | 急 |
| [Many searches show only plain results](alarms.md#many-searches-show-only-plain-results) | 半小時內至少有三次搜尋，而且至少一半，沒有用到回答模型，只用原文去找。被拒絕的問題不算。模型可能卡住了，也可能是太多人同時搜尋。 | 急 |
| [`depositar-k3s-refresh`](alarms.md#depositar-k3s-refresh) | 昨晚的更新失敗、停下來等你看、太晚或根本沒跑，或是超過 50 小時沒有成功 | 隔天處理 |
| [Dataset visibility check stale](alarms.md#dataset-visibility-check-stale) | 三小時沒檢查到哪些資料集已經下架 | 當天處理 |
| [Product certificate expires…](alarms.md#product-certificate-expires-within-30-days) | 憑證快過期。剩 14 天時就不能發行，每晚的更新也會停。 | 剩 30 天的信：兩週內。剩 7 天的信：今天 |
| [k3s certificate ends…](k3s-update.md#the-alarm) | k3s 自己的憑證快過期。過期後就不能發行，每晚的更新也會停。更新或重新啟動 k3s，它就會換新的。 | 剩 90 天的信：這幾週找一小時。剩 14 天的信：這幾天 |
| [k3s image filesystem…](alarms.md#k3s-image-filesystem-at-75-percent) | 放映像的磁碟快滿了。到 80% 就不能再匯入映像，也不要發行。 | 75% 的信：這幾天。80% 的信：今天 |
| [Public entry abuse signal](alarms.md#public-entry-abuse-signal) | 有人用不正常的方式搜尋。這只是通知，不一定有擋人，要看信裡的 `rule`。 | 通常不用做 |
| [Sustained public entry…](alarms.md#sustained-public-entry-admission-rejections) | 請求來得太快或太多，入口拒絕了一部分。被拒絕的人要自己再試一次。 | 看是不是真的訪客 |

Grafana 的告警，信的最後面 **Last Ping Body** 底下還有一行字：

| 信的內容 | 意思 |
| --- | --- |
| `active` | 告警發生了。 |
| `no measurement` | 量不到數字，所以不知道網站好不好。先看網站，再看監控的 Pod。 |
| `over` | 告警結束了。 |
| 標題是 `DOWN`，但內容寫 `over` | 沒有壞。這個告警安靜了一年，Healthchecks 最多只等這麼久。到它的頁面按 **Ping Now!** 就好。 |

動手修之前，先開維護頁、停更新的排程、拿站台鎖。順序和理由見
[Before you repair something](recovery.md#before-you-repair-something)。

### 第一次設定，還有試寄

沒設定以前，Grafana 的告警只會顯示在 Grafana 裡，不會寄信。設定只要做一次，指令都在
[Set it up](alarms.md#set-it-up)：

1. 在 Healthchecks 的專案設定裡建立兩把金鑰：API key 和 ping key。
2. 用 API key 一次建好 12 個檢查：每個告警一個，再加上 Grafana 自己和試寄用的。做完就撤銷這把
   API key。
3. 把 ping key 放進 k3s 的 Secret，不要寫進設定檔。
4. 在監控的設定檔寫上這個 Secret 的名稱，拿站台鎖，再用 Helm 更新監控。網站不會停。

試寄的做法在 [Send a test alarm](alarms.md#send-a-test-alarm)。在 Grafana 按 **Test**，會收到
`DOWN | Test alarm`。接著一定要到 Healthchecks 按 **Ping Now!**，收到 `UP | Test alarm` 才算
做完，不然下次試寄不會有信。
