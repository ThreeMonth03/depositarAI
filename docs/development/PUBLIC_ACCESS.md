# 公眾入口：訪客驗證、使用額度與部署維護

公開版只提供訪客使用。入口由 Anubis 驗證瀏覽器，以 APISIX 原生 limit-count
和持久化 Redis 計算每位訪客、每個來源網段及全站的用量。搜尋 session 由 BFF 綁定
訪客身分；既有私有試用、模型、索引與 active release 繼續由各自的流程管理。

入口準備與離線測試使用既有 conversation API。正式公開前，由維護者配置網域、
HTTPS、可信代理及上游流量保護，並完成[驗收](#驗收與暫停)。

| 操作者要做的事 | 閱讀位置 |
|---|---|
| 確認驗證、配額與網路前提 | [元件與網路邊界](#元件與網路邊界)、[控制範圍與配額語意](#控制範圍與配額語意) |
| 了解訪客身分與來源網段 | [匿名模式](#匿名模式挑戰綁定與來源網段) |
| 第一次設定與啟動 | [同主機準備與啟動](#同主機準備與啟動) |
| 更新或回退網站版本 | [更新與人工回退](#更新與人工回退)、[私有版本與狀態](#私有版本與狀態) |
| 檢查可否放行流量或人工暫停 | [驗收與暫停](#驗收與暫停) |

## 元件與網路邊界

```mermaid
flowchart LR
    Browser[公眾瀏覽器] --> TLS[既有 HTTPS 對外入口]
    TLS --> Edge[Nginx：loopback 18084，連線與速率限制]
    Edge --> Anubis[Anubis：瀏覽器挑戰]
    Edge --> APISIX[APISIX：訪客身分與配額]
    APISIX --> Frontend[Native gateway 公開 listener]
    Frontend --> Web[現役 release 的 Django BFF]
    APISIX --> Redis[私有 Redis 使用額度]
    Web --> Conversation[既有私有 conversation API]
    Conversation --> Search[私有模型與搜尋索引]
```

APISIX 採檔案設定的 standalone 模式，無需 etcd，停用 Admin API 與 control API。
參考 [APISIX 部署模式](https://apisix.apache.org/docs/apisix/deployment-modes/)。
採用版本與映像 digest 固定在
[profile.py](../../search/operations/deployment/public_entry/profile.py)。

Redis 使用固定的 8.4.2 映像，選用其 AGPLv3 開源授權；Redis 8 同時提供其他授權
選項，不能把每個 Redis 版本都當作同一授權。
參考 [Redis 授權說明](https://redis.io/legal/licenses/)。

公眾只接觸 HTTPS 對外入口。獨立入口只由外層 Nginx 發布 loopback port，
APISIX 與 Anubis 留在私有網路。外層只信任明確設定的 HTTPS 代理，並限制每個
來源位址與全站的連線及請求速率。

Nginx、Anubis 與 APISIX 共用 `antibot-gateway` 私有網路。Nginx 的 `public-edge`
固定使用該網段最後一個主機位址，其他容器從前半段取得位址。APISIX 只信任這個
固定位址送來的來源 IP。`public-web`、Redis、GPU 服務、OpenSearch、CPU Ollama 與管理介面
都不發布主機 port。
同主機的 native gateway 使用現役 release 的 website network 與 BFF。
APISIX 使用固定的 Docker bridge 入口，每個 API 請求都由現役 BFF 核對入口金鑰和
已驗證的訪客身分。公開靜態檔也須通過現役 BFF 的金鑰檢查。

正式辦公室入口採用[VM HTTPS 邊緣代理](../guide/operations.md#office-edge-tls)，
在主機使用 [native gateway](#native-gateway)。獨立網站映像流程供同機候選使用。

## 控制範圍與配額語意

| 項目 | 預設與行為 |
|---|---|
| 公開瀏覽 | 首頁、靜態素材與說明可讀；開首頁只查 `/api/access`，不建立搜尋 session |
| AI 搜尋 | `/api/session`、`/api/turn`、`/api/overview`。每輪最多一次摘要，摘要不另計額度 |
| 每個訪客 | 每小時 20 次 turn；訪客身分存於獨立加密 cookie |
| 每個來源網段 | 同一 IPv4 /24 或 IPv6 /48 每小時 60 次 turn |
| 公眾入口全站 | 每小時 300 次 turn |
| session 建立 | 每小時每位訪客 10 次、每個網段 40 次、全站 1,000 次 |
| session 管理 | GET 讀自己的 metadata、PATCH 撤回擷取、DELETE 清除；驗證訪客身分與搜尋 Bearer，無須消耗額度 |
| 暫存 session | 網站最多 1,000 個同時存活的搜尋 session，每位訪客最多 2 個，每個來源網段最多 20 個；期限 30 分鐘，每個 session 最多 20 輪 |
| 請求限速 | APISIX 的 API 每個來源網段每秒 10 次、burst 40；外層另有全站及單一 IP 的速率和連線上限 |
| 計數故障 | Redis 不可用時拒絕受配額控制的請求，沒有無限使用的降級路徑 |

建立 session 與 turn 的回應只提供訪客自己的剩餘次數，以及各規則的重置秒數。
網段及全站的剩餘次數留在入口。

訪客個人額度不超過網段額度，網段額度最多為全站額度的四分之一。建立 session
也遵守這個比例。`session_limit`、`session_per_network` 和 `session_global` 共用
`session_window_seconds`。

每條 turn 規則可以有自己的視窗。個人、網段及全站分別使用
`quota_individual_window_seconds`、`quota_network_window_seconds`、
`quota_global_window_seconds`，各為 60–604,800 秒。未設定時使用
`quota_window_seconds`，預設 3,600 秒。每條規則各自依 Unix epoch 對齊。
counter key 以該規則的視窗編號結尾，剩餘秒數作為該 counter 的 TTL，不會因新身分、
新網段或池的第一個請求產生不同重置時間。視窗不同時，個人額度仍按自己的視窗
檢查與網段及全站額度是否相容。全站額度則按一個全站視窗檢查網段上限。
取可能與單一全站視窗重疊的最多網段視窗數，乘以每個網段視窗的額度。
這個合計不得超過全站額度的四分之一，正常與收緊額度都要通過檢查。
驗證失敗時入口不啟動。短期限速及後端併發上限繼續保留。

換 IP 或重設搜尋不會重置相同訪客的額度。刪除訪客 cookie 時，只要仍持有原先的有效
通行證，就會取得同一個身分。網段與全站額度限制總提交量。既有私有試用仍限可信操作者。
計數規則使用 APISIX 的 [limit-count plugin](https://apisix.apache.org/docs/apisix/plugins/limit-count/)。

配額計的是 HTTP turn 提交請求，**不是實測 GPU 秒數、模型呼叫數或成功搜尋數**。
入口先在 Redis 為每條規則各計一次（預留），才把請求轉給網站，所以同時湧入的請求不會超過
剩餘額度。只有網站證明「這輪從未開始」的 `429 busy` 會退回該請求預留的那一次；完成、
隊伍已滿時改做的一般搜尋（`degraded`）、失敗、逾時、輸入驗證錯誤、`session_busy`、版本衝突
與其他回應都照常計數。建立 session 只在網站已沒有空位、回 `429 session_capacity` 時退回，其餘照常計數。[退回外掛](../../search/operations/deployment/public_entry/quota_refund.lua)
的步驟如下：

1. 入口為每個已計數的 turn 與 session 建立產生 128-bit 隨機 nonce，放在 `X-Depositar-Quota-Nonce`
   送給網站；瀏覽器送來的同名標頭在每條路由都先清除。
2. 網站只在 API 或自身容量拒絕、這輪沒有執行，或沒有空位建立 session 時，回傳 `X-Depositar-Quota-Refund`：
   用入口金鑰對這個 nonce 算出的 HMAC-SHA256。
3. 入口只在狀態碼為 429 且證明完全相符時，於回應送出後把同一請求剛計入的每個 counter
   各減 1。Redis script 只減仍在有效期內的 key，不建立 key，也不讓計數低於 0。
   證明標頭一律不回傳給瀏覽器。

瀏覽器沒有入口金鑰，無法偽造證明；每個 nonce 只屬於一次請求，抄下的證明不適用於其他請求。
要退回的 key 由原生 limit-count 記下的 key 重建，對不上就不退，因此只會退回同一身分、
同一網段，以及各規則自己的同一視窗。每個 key 都以 epoch 視窗編號結尾，新視窗使用新的 key；跨過視窗邊界
才執行的退回只會找到已過期的舊 key，不退，也碰不到新視窗的計數。
Redis 中斷或 key 已過期時保留計數，只會多計、不會少計。
多個計數規則仍不是會自動回滾的交易；原生 limit-count 拒絕超額請求時也會累加 counter，
之後的退回可能被這些累加吸收，所以退回後的剩餘額度可能低於實際、不會高於實際。

公眾模式的前端和私有模式一樣，依 `Retry-After` 自動重送 `busy` 的搜尋，最多 3 次、
60 秒內停止；仍忙碌時顯示倒數，由使用者按「重試這次搜尋」。不計額度的 AI 摘要忙碌時
也自動重試。
訪客、網段及全站額度用盡分別回傳 `guest_quota_exceeded`、`pool_quota_exceeded`
與 `global_quota_exceeded`。
小型回應 adapter 僅轉換原生 limit-count 的確定拒絕回應，不改計數，不把 BFF 的 `busy`
或 session 容量錯誤誤判為配額。額度用完的等待時間只是提示，前端不自動重送。

Redis 使用私有 bind mount、AOF、`appendfsync always` 與 `noeviction`，讓正常重啟沿用
計數；每次寫入同步到磁碟會增加延遲，仍需保留底層儲存的可靠性。
不可刪除 `redis-data`、執行清空資料或改用空目錄來更新入口，否則配額狀態會遺失。
Redis 的 key 只含額度種類、視窗編號、網站 bucket 與身分或網段的雜湊：訪客以 subject 雜湊辨識，來源網段以訪客 secret 推導出的金鑰對網段算出的 HMAC，
所以 AOF 檔案不含 IP 位址或網段。每個 key 在自己的視窗結束時到期，AOF 改寫後便不再
保留；更換訪客 secret 會讓既有網段計數改用新名稱，等同重設網段額度。
額度與挑戰狀態刻意不備份。儲存遺失時依[從零重建](../MODEL_STORAGE_AND_RECOVERY.md#rebuild-from-scratch)
以空白狀態啟用入口，避免使用失準的舊計數。
參考 [Redis 持久化與 fsync 語意](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)。

## 初期容量與過載政策

限速控制請求到達率，額度限制 HTTP attempt；兩者都不保證隨時有空位。

| 邊界 | 現有容量與期限 |
|---|---|
| 外層 Nginx | 每 IP 20、全站 64 個並發連線；全站 100 requests/s，burst 100 |
| HTTP server | Web／API 各一個 worker；`--limit-concurrency` 分別為 32／16，並非 AI 工作數 |
| BFF turn | 不排隊；同一 app instance 最多 10 個開著的上游 turn，超過立即回 `429 busy` |
| 私有 API | 一次一輪；最多 4 個 client 排隊、每個 client 與每個網段各一個位置、最多等 30 秒；收不下或逾時改做一般搜尋（計數），一般搜尋也滿、或同一網段已有一般搜尋在跑時才回 `429 busy` 與 `Retry-After`；未快取的 `/readyz` 排最前、最多等 4 秒，否則回 503。見[搜尋容量](SEARCH_CAPACITY.md) |
| 健康與容量 | `/healthz` 只證明 liveness；cached readiness 不代表有空位，容量 503 不應觸發自動重啟或 GPU 修復 |
| Body | 公開入口與 BFF 上限 4 KiB，BFF 讀取期限 5 秒；私有 API 另有 8 KiB 邊界 |
| Turn 期限 | 私有 API 總期限 120 秒（含排隊）、BFF 上游總期限 125 秒；代理 read timeout 為 130 秒 |

代理 read timeout 不是端到端期限。上述隊伍、app slot 與 session 狀態只在各自程序內有效，
不協調其他 instance 或遠端 GPU 使用者；不可把增加 worker 當成擴充同一個容量池。
這與[私有離線工作佇列](JOB_QUEUE.md)分開，公眾 turn 不送入該佇列。

API 隊伍以 owner 為單位依到達順序輪流，每個來源網段也只占一個等待位置。
等待位置用完時改做一般搜尋並計數。一般搜尋也收不下時，回傳可退額的 busy。
等待時間是提示，稍後是否有空位仍以服務狀態為準。

退回 busy 後仍有以下上限，濫用者無法以 busy 換取額外的模型工作：

- 每個請求在轉送前都先計數，同時進行的 turn 不超過剩餘額度；真正執行過的 turn 都留下計數。
- 忙碌請求雖不花額度，仍受 APISIX 每網段每秒 10 次、burst 40 的限速；外層另有
  每 IP 20 個連線與全站 100 requests/s。網站每個 session 同時只處理一輪，其餘回
  `session_busy` 並計數；每個身分最多 2 個 session，建立 session 計數，只有網站沒有空位時退回。
- API 每個 owner 與每個網段只占一個等待位置、全部 4 個、最多等 30 秒；忙碌判斷只在記憶體中
  進行，不呼叫模型。
- 等待逾時或排不進隊伍的一輪改做一般搜尋並計數，所以占住等待位置不再是免費的。一般搜尋
  全站同時 2 輪，每個網段（沒有網段時每個 client）同時 1 輪；同一網段的第二輪回可退回的
  busy。AI 摘要在網站另有公平隊伍：同時 1 個、最多 4 個等待、每個 owner 與網段各一個位置、
  最多等 15 秒。
- 剩下的風險：許多網段的身分仍能用額度換一般搜尋，讓隊伍中的其他人較常拿到一般搜尋而非
  AI 結果；上限是各網段與全站額度。

## 身分、session 與惡意輸入

APISIX 清除瀏覽器送來的身分標頭，從有效訪客 cookie 或新通行證取得 subject，
再加入入口金鑰與來源網段。訪客 cookie 使用 lua-resty-session 加密，套用
Secure、HttpOnly、SameSite=Lax。BFF 驗證入口金鑰、訪客 subject、網段及額度描述，
將搜尋 session 綁定到 `guest:<id>`。其他訪客即使取得搜尋 token，也無法讀取、撤回、
使用或刪除該 session。

入口保留 `/api/session`、`/api/turn`、`/api/overview` 的
`Authorization: Bearer <search-session>`。搜尋 token 與對話留在瀏覽器記憶體。
身分改變時，前端清除舊搜尋狀態；搜尋 session 失效時提示「新搜尋」。
`GET /api/access` 回傳訪客身分與額度政策，查詢不消耗額度。

`GET /api/session` 僅回報自己的擷取／刪除 metadata，可省略 Origin；有帶錯誤 Origin
仍會拒絕。`PATCH /api/session` 必須同 Origin，body 僅接受 `{"capture":false}`，
回報停止／刪除狀態並保留搜尋 session。兩者都需要有效的入口身分 cookie、搜尋
Bearer 與相同 `kind:subject` owner，可在 turn 尚未結束時使用，不呼叫搜尋上游或消耗
訪客、網段或全站的 turn 與 session 建立額度。搜尋額度已用盡或 quota Redis
不可用時仍可管理既有 session；每來源網段的有限請求速率、既有身分 cookie 更新與
到期 session 回收照常運作。

公眾入口提供自願擷取需要以 `trace_directory` 掛載私有紀錄目錄、
具持久性的共用 session Redis、專用額度金鑰 `trace-allowance-key`，以及維護者
核准的刪除聯絡信箱 `trace-deletion-contact`。檔案格式與權限見
[私有搜尋測試紀錄設定](SEARCH_TRACES.md#native-release)。

公開入口缺少任一項設定時會關閉擷取選項。收到擷取請求時，若缺少設定、寫入程序
不可用或網段已達每 24 小時一段的額度，網站會依一般流程建立搜尋對話並回報未開始擷取。
若整個 session Redis 不可用，網站回傳 `503 session_store_unavailable`。
內網入口只需要紀錄目錄。未配置目錄時，擷取請求回傳 `503 capture_unavailable`。
已配置目錄但寫入程序不可用時，內網搜尋對話仍保留同意，並回報擷取暫時不可用。

Anubis 固定在 v1.29.0 與映像 digest，採 bbolt 持久化、獨立簽署金鑰及有限
CPU／記憶體。外層 Nginx 對狀態查詢、建立 session、turn 與 overview 執行
auth_request。需要新挑戰時，API 回傳 `403 challenge_required` JSON。搜尋頁沒有對話時，
前端在同一分頁自動導向 `/verify`。已有對話時保留畫面，由使用者按「重新驗證」才離開。
說明頁可直接開啟，離開說明返回搜尋時才會啟動驗證。

驗證固定導回 `/`。前端在離開前將未受理的文字查詢暫存在該分頁的 `sessionStorage`。
兩分鐘內經驗證導回首頁且存取檢查通過時，以新對話最多送出一次。超時或失敗時恢復草稿。
每個分頁在 10 分鐘內最多自動導向一次；冷卻中可手動重新驗證。

有效訪客 cookie 與同一搜尋 Bearer 可在挑戰過期後使用 GET／PATCH／DELETE
管理自己的搜尋 session。

原有的輸入長度、schema、固定上游、最小索引權限、併發與逾時限制仍適用。

PoW 只能提高自動抓取成本，不能保證擋住分散式爬蟲或證明是真人。
參考固定版本的 [Anubis 政策文件](https://github.com/TecharoHQ/anubis/blob/v1.29.0/docs/docs/admin/policies.mdx)。
大量流量若塞滿對外頻寬，本機容器無法自行解決；正式公開前仍需確認機構或上游
HTTPS 入口的流量保護與聯絡方式。

## 匿名模式：挑戰綁定與來源網段

公眾入口採 `anonymous`，必須啟用 Anubis。GPU 一次執行一輪，訪客、網段及全站
額度限制每個視窗內可提交的 turn 數。只有具備證明且從未執行的 busy 回覆退額。

| 規則 | 範例預設 | 作用 |
|---|---|---|
| 每個訪客 | 每小時 20 次 | 一次挑戰換得的身分最多能用多少 |
| 每個來源網段 | 每小時 60 次 | 大量解挑戰、換身分的人仍受所在網段限制 |
| 全站 | 每小時 300 次 | 所有人加起來的上限，也是分散攻擊下 GPU 工作量的最後上限 |
| session 建立 | 每個訪客每小時 10 次、每個來源網段 40 次、全站 1,000 次 | 挑戰很便宜，所以網段也限制能開多少 session；網站另限每個網段同時最多 20 個 session |

網站入口以 `anonymous` 回報訪客政策。畫面顯示使用額度與等待時間。

### 新身分必須來自剛通過的挑戰

1. 外層 Nginx 對 `/api/access`、建立 session、`/api/turn` 與 `/api/overview` 執行
   Anubis 檢查。檢查完成後，以 `auth_request_set` 把 Anubis 通行 cookie
   （`techaro.lol-anubis-auth-<8 位十六進位字元>`）的已簽署 `header.payload` 放進
   `X-Depositar-Challenge`。Cookie 標頭中只要有兩個以上同名或同前綴的候選 cookie，
   或值帶引號，就不放：Anubis 只檢查第一個同名 cookie，入口無法確定其他候選是否就是
   通過檢查的那一個。其他路徑一律送出空值，瀏覽器自帶的同名標頭永遠被覆寫。
2. `/api/access` 檢查失敗時仍轉給 APISIX，但先清掉剛讀到的值；這樣已有訪客 cookie
   的人不必重解挑戰就能讀取狀態。其他三條路徑檢查失敗時，外層直接回
   `403 challenge_required` JSON。
3. APISIX 的邊界程式先移除瀏覽器送來的所有 `X-Depositar-*` 標頭，再由身分銜接程式判斷：
   - 有效的訪客 cookie：沿用該身分。
   - 沒有 cookie，但有檢查通過的挑戰：身分為
     `HMAC-SHA256(K, "depositar-guest-challenge:" + 網站 bucket + ":" + header.payload)`，
     其中 `K = HMAC-SHA256(訪客 secret, "depositar-key:guest-challenge")`，所以加密 cookie
     的 secret 不直接用來推導身分；並發出 24 小時的加密 cookie，與 Anubis 通行 cookie 的
     24 小時期限相同。
   - 兩者皆無：回與外層相同的 `403 challenge_required` JSON，不建立身分。

Anubis 簽署的 payload 含有這次挑戰的唯一編號，簽章有效時內容就不會變。因此刪除訪客
cookie 後，同一張通行證只會換回**同一個身分與同一組計數**；要拿到新身分，必須重新解一次
挑戰。

### 來源網段

網段取自 nginx 已接受的來源位址：外層 Nginx 只從 `trusted_proxy_cidrs` 中的代理接受
`X-Real-IP`，再以自己的 `$remote_addr` 覆寫轉送給 APISIX；APISIX 只信任 `public-edge`
的固定位址。若 APISIX 看到的來源仍是可信代理或入口自己的容器網段，代表代理沒有送出訪客
位址，身分銜接程式回 503，不把這個請求算進任何網段。
瀏覽器送來的 `X-Real-IP`、`X-Forwarded-For`、`Forwarded` 都不會被採用。IPv4 取 /24；
IPv6 取 /48，也就是一個機構或家庭通常分到的整段位址；IPv4-mapped IPv6 與 6to4
（`2002::/16`）位址視為其中所含 IPv4 的 /24。

每個網段的額度不得超過全站額度的四分之一（turn 與 session 建立都是），所以至少要四個
網段才能用光全站額度。匿名模式的 API 請求限速也以網段計算：同一個 /48 換再多位址仍只算
一處。外層 Nginx 的速率與連線上限仍以單一位址計算，因為同一網段可能是整間學校或公司，
以網段限制連線會讓 NAT 後的使用者互相擠掉；網段層級的公平由額度與 APISIX 限速負責。

網站收到的網段標頭契約如下：

| 項目 | 內容 |
|---|---|
| 名稱 | `X-Depositar-Client-Network`，恰好一個 |
| 值 | 正規 CIDR，只能是 IPv4 /24 或 IPv6 /48（6to4 改以 IPv4 /24 表示）。與 Python `str(ipaddress.ip_network(value, strict=True))` 的結果相同，最多 64 字元 |
| 設定者 | 只有 APISIX 身分銜接程式，在清除瀏覽器標頭之後設定；含 `/api/access`、`/api/session`、`/api/turn`、`/api/overview` |
| 可信條件 | 只在同一請求的入口金鑰驗證通過時採用；匿名模式缺少這個標頭、格式或前綴長度不符時，網站回 401 |

### 剩下的風險

- **重解挑戰可取得新訪客身分。** Anubis 的 fast 挑戰對一般瀏覽器使用難度 4。
  非瀏覽器 User-Agent 或缺少 `Accept`、`Accept-Language` 任一標頭的請求使用難度 5。
  網段與全站額度限制反覆解題後仍可使用的容量。
- **網段不等於一個人。** 同一學校、公司或行動網路 NAT 後的人共用 60 次；擁有大量 /24
  或多個 IPv6 /48 的攻擊者能繞過網段額度，只受全站額度限制。外層 Nginx 以單一位址限速，
  同一個 /48 內輪換位址可以避開那一層，但避不開網段額度與 APISIX 的網段限速。
- **session 名額有限。** 網站最多同時保存 1,000 個 session，每個來源網段最多 20 個，
  所以單一網段解再多挑戰也只能占 20 個；網站沒有空位時回 `session_capacity`，入口退回
  這次建立的計數。擁有 50 個以上網段的攻擊者仍能占滿全部名額，直到 session 在 30 分鐘後
  到期；`session_per_network` 與 `session_global` 可調整建立額度。
- **分散式攻擊仍能耗盡全站額度。** 全站上限保證 GPU 每小時最多執行 300 輪，但攻擊者可以
  用光它，讓其他人收到 `global_quota_exceeded`。防止這種情況需要機構或上游 CDN 的
  流量保護，本機容器無法解決。
- **代理設定錯誤會讓網段失準。** 匿名模式拒絕空白、公網或過寬的 `trusted_proxy_cidrs`，
  並對仍來自代理或容器網段的請求回 503；但列入的代理若沒有覆寫 `X-Real-IP`，或同一主機上
  其他程式也能連到 loopback port，仍可能讓請求自稱任意來源。對外代理必須覆寫 `X-Real-IP`。

## 同主機準備與啟動

### 1. 準備 HTTPS

對外 HTTPS 代理將網站路徑轉送至入口設定的 IPv4 loopback HTTP 埠（預設 18084），保留訪客與瀏覽器驗證 cookie 與
`Authorization`，以設定好的 host 轉送；覆寫 `X-Real-IP` 為實際訪客 IP，設定 HTTPS 的
forwarded scheme／port，清除訪客提供的 Forwarded／X-Forwarded 身分資訊。
`trusted_proxy_cidrs` 填入外層 Nginx（`public-edge`）實際看到的可信代理來源，
只接受 loopback 或私有網段。使用辦公室專用 mTLS 時，以 `edge_tls_subnet` 提供唯一
代理來源，`trusted_proxy_cidrs` 留空。使用其他 HTTPS 代理時，
IPv4 前綴至少 /16、IPv6 至少 /48；範例中的
`REPLACE-WITH-PROXY-ADDRESS/32` 會讓驗證失敗，直到換成實際位址。
實際代理來源可能是 Docker bridge 位址（例如 `antibot-gateway` 網段的閘道位址），
不能單憑代理的 loopback 目標猜測。

由同主機直接接收訪客連線時，使用[同主機 HTTPS 第一跳](../guide/operations.md#native-first-hop-tls)
在 TLS 前套用每來源與全站連線上限。辦公室拓撲的來源限額由
[VM HTTPS 邊緣代理](../guide/operations.md#office-edge-tls)執行，主機 origin
另有全站上限。站內入口仍在讀完整請求標頭後才開始 HTTP 連線計數。

辦公室 origin 重新封存後會使用 nginx 1.30.9。應用版本回退時，請從支援該 origin
封存的新版 checkout 執行；若要回退維運 checkout，先還原它所對應的 origin
封存與映像。新版維運工具也支援保留既有的 1.30.4 origin 封存。

TLS 若由同主機的獨立代理終止，請在該代理套用與 VM 相同的
[HTTPS 回應政策](../../deploy/edge-tls/http.conf)。替換上游同名標頭，讓一般頁面、驗證、
重新導向及本地 4xx／5xx 都只有一組安全標頭。驗證頁的 CSP 允許同源資產、Blob worker 和內嵌字型。
保留版本化資產的快取標頭，API、驗證及錯誤用 `no-store`。參照
[HSTS 啟用與回退](../guide/operations.md#office-edge-hsts) 設定預設關閉、啟用一天且
限於主機名。以代理本身的配置檢查與重載命令套用，例如 Nginx 用 `nginx -t`、
`nginx -s reload`。從外部 HTTPS 驗證正常頁面、挑戰、重新導向及錯誤標頭，並在啟用
與回退後核對 HSTS 的值或缺席。

本工具不綁定主機 443、不申請憑證、不修改 DNS 或機構防火牆。
缺少以上條件時只完成私有準備，不宣稱已能安全公開。

### 2. 建立私有設定與 secret files

從 [public-entry.example.json](../../deploy/env/public-entry.example.json) 建立 Git 外的
`public.json`，填入實際 `public_origin`、secret file
路徑及 state root。所有路徑使用絕對路徑，不能使用 symlink 或與 repository 重疊；
設定檔與 secret files 應為操作帳號擁有的普通檔案，權限 `0600`（亦接受 `0400`），
其直接父目錄與 state directory 使用 `0700`。所有 secret file 路徑必須彼此不同。
不要將 secret 放進 Git、shell 命令參數、`.env` 範例或文件。

| Secret file 欄位 | 內容 |
|---|---|
| `edge_secret_file` | 另一組獨立的 64 個小寫十六進位字元，保護入口至 BFF 的身分 |
| `redis_password_file` | 另一組獨立的 64 個小寫十六進位字元，供 Redis ACL 使用 |
| `guest_session_secret_file` | 獨立的 64 個小寫十六進位字元，供訪客 cookie 加密與匿名身分推導 |
| `antibot_signing_key_file` | 獨立的 64 個小寫十六進位字元，供 Anubis Ed25519 seed |

各個隨機 secret 可各自使用 Python `secrets.token_hex(32)` 產生，存檔時採 `0600`，
不要列印到日誌或覆寫既有檔案。

既有設定若包含已退役的 OIDC 或帳號額度欄位，命令會回傳
`public_entry_oidc_retired`，並在 `remove_fields` 列出要移除的欄位名稱。
`oidc_*` 指其他同前綴的舊欄位。若收到 `public_entry_access_mode_retired`，
將 `access_mode` 設成 `anonymous`。以範例補齊訪客 secret、Anubis 與網路設定，
再依本節準備入口。入口拓樸修改需要獨立維護窗口，保留現有封存與持久化資料。

`network_subnets` 的欄位為 `website`、`quota`、`outbound`、`antibot-gateway`。
各填入獨立的私有 IPv4 網段，前綴為 `/24` 至 `/28`，並確認不與現有 Docker
networks、主機路由及機構網段重疊。`antibot-gateway` 讓外層 Nginx 使用固定
位址，也讓 APISIX 辨認自己的容器網段。

### Native gateway

下述 Compose 入口契約依[原始版本的部署手冊](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/development/PUBLIC_ACCESS.md#native-gateway)
及該版 checkout。現役站台依 [k3s 正式流量切換](../guide/operations.md#k3s-product-cutover)操作。

在公眾入口設定加入 `native_gateway_subnet`，值為此主機上尚未使用的 RFC1918
`/29` 子網。以 `native_gateway_tls` 指向由本機 CA 簽發的
憑證世代目錄。對外 HTTPS 代理轉送到防爬入口。防爬代理透過本機連線取得
Anubis 檢查結果，透過 mTLS 送給 APISIX。APISIX 驗證防爬代理的用戶端憑證，
gateway 的公開 listener 驗證 APISIX 的用戶端憑證。各段都驗證服務端憑證。
公開 listener 與私有 listener 綁在不同的 bridge。Docker 只在主機 loopback
發布私有網站。APISIX 與現役 BFF 讀取同一份 `edge_secret_file`。

在產品設定加入 `native_public_entry`，值為同一份公眾入口設定檔的路徑。
依[原始版本的首次啟用](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/guide/operations.md#first-native-public-entry)準備入口與 gateway。
變更公開路由時，依[原始版本的重新封存](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/guide/operations.md#rerender-native-public-entry)
更新封存。辦公室 VM 的入口與專用 bridge 見
[邊緣部署](../guide/operations.md#office-edge-tls)。

前端與 BFF 映像隨 native release 建置。映像的
`io.depositar.ai.native-public.version` 標籤標示入口契約。啟動及切換前，gateway
驗證入口金鑰摘要，並以目標 BFF 的 loopback 檢查授權。相容版本的
`switch-gateway` 會保留 APISIX、Anubis 與 Redis。

### 3. 為獨立網站建置同一版本的前端與 BFF

網站由兩個映像組成：`web-nginx` 內含 React 靜態檔；`web` 提供 Django BFF。
兩者使用同一個已提交的 Git revision，共同構成一版網站；不分開發布或猜測 mutable tag。

```bash
revision="$(git rev-parse HEAD)"
for role in web web-nginx; do
  git archive "$revision" | docker build \
    --build-arg "SOURCE_REVISION=$revision" \
    -f "deploy/docker/$role/Dockerfile" -t "depositar-public-$role:$revision" -
done
docker image inspect --format '{{.Id}}' "depositar-public-web:$revision"
docker image inspect --format '{{.Id}}' "depositar-public-web-nginx:$revision"
```

記下兩個 `sha256:<64 hex>` image ID。BFF 必須有
`io.depositar.ai.public-entry.version=4`；前端必須同時有該版本 4 與
`io.depositar.ai.frontend.version=1`，兩者來源 revision label 必須相同。
版本 4 的網站認得只有訪客的 `anonymous` 模式；自版本 3 起，BFF 會證明 busy 的 turn，
入口才能退回額度，前端也依此自動重送 busy。
舊 BFF／前端不相容，不混用映像。由先前來源準備的入口不能直接換成版本 4 的映像，
更新命令會拒絕；已封存的舊入口需另行安排設定遷移，並保留 `redis-data/`。
各規則改用自己的視窗標頭後，APISIX 路由與啟動腳本也不同，先前來源準備的入口同樣
須重新準備，不能只換網站映像。
這些建置不下載模型、不重建索引。

### 4. 準備並啟動入口

獨立候選使用該候選的 `compose.json`。入口設定獨立於產品 `--config`：

將 `entry_config` 與 `release_compose` 指向該候選的入口設定與 Compose 封存。

```bash
python3 scripts/depositarai.py prepare-public-entry \
  --entry-config "$entry_config" \
  --release-compose "$release_compose" \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID

python3 scripts/depositarai.py up-public-entry \
  --entry-config "$entry_config" \
  --release-compose "$release_compose" \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID
```

準備命令只驗證映像與設定、產生 Compose，不啟動服務。啟動前會核對私有 backend
仍在指定的內部 network、健康、使用指定映像與 API key，且沒有對外發布 port。
第一次啟動拒絕接管既有同 project 容器或非空 Redis／Anubis 資料目錄。

獨立入口的 BFF 唯讀掛載候選私有 API 所用產品 state root 的 `site-notice/`。
以相同產品設定執行 `notice set` 或 `notice clear`，即可更新該入口的站台公告。
準備時建立私有公告目錄，入口啟動前則核對封存的來源、唯讀掛載和目錄權限。

Compose 負責建立 APISIX、Redis、Nginx 與 BFF。Nginx 只連入口的 `website` network，
沒有 API key、edge secret、GPU 或私有 backend network。BFF 在此網路使用 `web`
alias，另經指定的私有 release network 呼叫 conversation API。
APISIX 執行訪客身分、配額、標頭清理與限速，再送往網站 Nginx。

## 更新與人工回退

第一版接受短暫維護中斷。更新會先關閉外層 Nginx 與 APISIX 入口，再以 Compose 更新 Nginx/BFF
這兩個服務，等待 BFF 與前端首頁健康後重開入口，再檢查 loopback 首頁、health 與 JS／CSS 素材。
更新保留 Redis 與 Anubis 持久化資料，也不更新私有 API、catalog 或 GPU 服務。
外層 Nginx 使用固定位址。部署工具先啟動外層，再啟動 APISIX。搜尋 session 留在
BFF 記憶體，網站更新或回退後需要重新搜尋；入口保留訪客配額與挑戰狀態。

```bash
python3 scripts/depositarai.py update-public-entry \
  --entry-config "$entry_config" \
  --release-compose "$release_compose" \
  --web-image sha256:YOUR_NEW_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_NEW_FRONTEND_IMAGE_ID

python3 scripts/depositarai.py rollback-public-entry \
  --entry-config "$entry_config"
```

更新僅允許網站映像與 revision 改變。配額、Redis、secret 或私有 backend
設定若有變更，先安排獨立維護；不要把它混成網站更新。以相同版本執行
`update-public-entry` 只核對設定、私有 backend 與 HTTP，不重建網站服務。

<a id="standalone-public-entry-reseal"></a>

若出現 `public_entry_profile_stale` 或原入口封存早於公告掛載，依
[保留狀態流程](../guide/operations.md#retire-legacy-public-entry)
預檢、停掉並封存原入口。從目標 checkout 沿用同一份入口設定與本節的獨立候選選項，
執行 `prepare-public-entry`。複製回 Redis 與 Anubis 資料，加上 `--reuse-stopped-state`
執行 `up-public-entry`。
首次部署後重跑 `up-public-entry` 仍可能暫停入口並重新執行同一組 Compose，保留 Redis；
不要將它當成無變更的狀態查詢。回退選擇先前保存的整組映像，不允許只換回其中一個。

在 APISIX 上游連線池加入 4 秒閒置期限前已準備的入口，重跑 `up-public-entry`
或執行 `update-public-entry` 時仍使用封存設定中的舊期限。要套用 4 秒期限，請以
含此設定的版本建立新的入口設定及 state root，依[同主機準備與啟動](#同主機準備與啟動)
的流程執行 `prepare-public-entry` 和
`up-public-entry`。在原主機重建時，先暫停對外流量，再用舊入口的現役 Compose
執行 `down` 移除同 project 的容器，保留封存設定、Redis 與 Anubis 資料。
新入口啟動後，完成[驗收與暫停](#驗收與暫停)所列的檢查再放行流量。

更新失敗回報 `deployment_failed`、退出碼 1，工具會盡力停止入口，**不自動回退**。
先查看 Compose 狀態與已保存的 `pending.json`，確認私有 backend 和磁碟正常，再執行
上面的人工 rollback。若工具無法成功送出停止命令，回報的
`entrance_stop_requested` 為 false，需由維護者立即確認對外入口已停止。

程序被強制終止後可能留下部分已更新的容器；Compose 更新本來就不是跨容器交易。
保留 `pending.json` 與所有版本資料，人工 rollback 會選擇這次更新前的版本。
不提供自動 recovery 或自動接管未知容器。首次啟動沒有前版可回退時，先修正故障，再以相同設定與兩個 image ID
重新執行 `up-public-entry`。它只接受已封存的同一個候選版本，Redis 使用
`--no-recreate` 保留原容器與資料；不接受趁重試更換映像或 secret。不要刪除
Redis 資料來重試。

## 私有版本與狀態

`state_root/public-entry/` 中的設定與版本資料都是私有檔案，不上傳 Git：

| 路徑 | 用途 |
|---|---|
| `compose.json`、`prepared.json`、入口配置 | 初始固定拓樸與配置的核對基準 |
| `versions/<generation>/compose.json`、`snapshot.json` | 一版網站的 Git revision、兩個 immutable image ID、Compose 與設定 digest |
| `active.json` | 最近成功完成 HTTP 檢查的版本及其前版 |
| `pending.json` | 尚未完成的候選版本及更新前版本；供人工回退選版 |
| `redis-data/` | 配額持久化資料；更新與回退保留原目錄 |
| `antibot-data/` | Anubis bbolt 資料；更新與回退保留 |

部署命令使用同一把檔案鎖，防止兩個維護程序同時更新。版本資料可核對設定及來源，
不能取代線上狀態觀察；磁碟或設定損壞時先停止入口與調查，不修改 digest 假裝成功。
保留可回退的映像與版本檔，不要只刪其中一項。

## 驗收與暫停

loopback HTTP 檢查不代替正式 HTTPS 與來源代理鏈驗收。開放流量前，從真正的外網入口檢查：

- 首頁、JavaScript、CSS 與圖片能載入，瀏覽器沒有 CSP 或 MIME 錯誤。
- 訪客可用有效的訪客 cookie 繼續使用原有身分。若沒有有效的訪客 cookie，也未通過挑戰，
  `/api/access` 回 `403 challenge_required`。在 `/verify` 完成挑戰後取得訪客身分。
  刪除訪客 cookie 但保留有效通行 cookie 時，身分與剩餘額度不變。
- 驗證網段：從兩個不同來源 IP 確認網段計數分開，同一網段換訪客身分仍共用
  網段額度；瀏覽器自帶 `X-Real-IP`／`X-Forwarded-For`／`X-Depositar-Client-Network`
  不改變網段。
- 未通過挑戰的 session／turn 回 JSON。空白搜尋同分頁自動驗證，有對話時保留畫面等待手動驗證。
  及時驗證返回且存取檢查通過時，未受理的文字查詢以新對話送出一次。
- 以多位訪客及多個來源網段驗證全站總量。確認搜尋、追問、重設及訪客間
  session 隔離正常。
- 額度用完、Redis 不可用、私有 backend 異常時，不會放行無限 AI 請求。
- 在受控的忙碌情境中，`busy` 的搜尋自動重送且不扣額度；完成、失敗與逾時的搜尋仍計數，
  瀏覽器收不到 `X-Depositar-Quota-Refund`。
- 只公開核准的 HTTPS 入口，沒有旁路可直接存取私有網站或管理介面。
過載驗收先用已就緒的隔離 CPU fixture 與假上游，最多兩個合成身分、8 個 HTTP 請求、
兩個並行請求，總截止 30 秒。這是 fixture 驗收界線，不是正式服務 SLA，也不是公開服務壓測：

1. 固定候選來源與設定，記錄上述請求／時間上限、配額、資源停止門檻及監看者。用 Event 阻塞第一個 turn，
   同一 session 的第二個 turn 應在兩秒內收到 `session_busy`、假上游呼叫數不增加；結束這組後才驗證
   解除阻塞能恢復。不同身分的排隊與 busy 由私有 API 決定，以 API 的測試驗證。
   假上游須在五秒內解除或取消，不能留下無期限等待；每個情境只跑一次。
2. 上游逾時、取消各驗一次本地 slot 清理，已通過入口的 attempt 不退款；只有證明未開始的
   `busy` 退回。Redis 不可用另驗一次
   fail-closed、假上游呼叫數不增，不宣稱故障時配額已寫入。都不自動重試；CPU 證據不代表
   真實 GPU 已取消或正式 HTTPS 已驗收。
3. 真實入口／模型驗收另定總請求上限、總截止與資源門檻；busy 就停止增加請求，不提高併發。
   遇逾時、上游結果不明、Redis 故障或 CPU／記憶體／GPU／頻寬達停止門檻，先暫停入口並調查，
   不靠重送請求判斷是否恢復。頻寬保護與告警聯絡須由對外代理／機構上游負責。

人工暫停獨立入口時，將 `active_entry_compose` 指向現役封存的 `compose.json`。

```bash
docker compose -f "$active_entry_compose" \
  stop public-edge public-entry
```

停止入口不刪除 Redis、Anubis 或版本資料。恢復之前先處理失敗原因；有 pending 版本時，
依[獨立網站回退](#更新與人工回退)處理。不要使用 `down -v`、清空 Redis 或重建空的資料目錄。
舊 Compose native 入口下架使用[原始版本的停機流程](https://github.com/ThreeMonth03/depositarAI/blob/9a1e590297c99d07b14ef4064ec105c959d21b44/docs/guide/operations.md#stop-native-public-entry)，
確認 APISIX 與共用 Docker 網路解除連線。
HTTP 逾時、取消、本地 slot 釋放或停止入口，都不證明遠端 GPU 已停止或既有請求已完成。
恢復前須由操作者確認上游狀態；不因 readiness 快取成功就重新放流量。
## 程式邊界與離線驗證

- `public_entry/identity.py`／`identity.lua`：將訪客 cookie 或通過的挑戰轉為可信身分，並設定來源網段。
- `public_entry/quota.py`：唯一額度規則渲染；計數與原子寫入交給 APISIX／Redis。
- `public_entry/quota_response.lua`：將確定的原生配額拒絕轉成前端錯誤碼。
- `public_entry/quota_refund.lua`：只為網站證明未開始的 `busy` 退回同一請求預留的計數。
- `public_entry/antibot.py` 與模板：防爬服務與外層代理設定。
- `search/web/identity.py`／`sessions.py`：BFF 信任邊界、對話 owner 與 busy 證明；不維護另一份額度。
- `web/src/api/`／`web/src/search/session.ts`／`web/src/search-access.tsx`：型別化契約、身分切換與明確恢復操作。

現有 CPU 測試可驗證真實 APISIX、Redis 與 Anubis；所有測試服務
使用獨立 Compose project、私有網路、不發布主機 port、不載入模型。瀏覽器整合使用
模擬搜尋上游。挑戰邊界測試在一個無網路的 OpenResty 容器中，執行渲染出的匿名模式外層
設定、各路由的邊界程式與身分銜接程式及真實加密 cookie；Anubis 的判定與 APISIX 本體由
替身代替。

網站 CI 的 `oss-policy-anubis` 與 `oss-policy-native` 使用固定 digest 的 Anubis、
正式渲染的 Nginx／APISIX 設定及 Redis，分別執行
`tests.integration.public_entry.test_anubis_identity` 的其餘類別與
`NativePublicGatewayTests`。測試解真實挑戰，檢查通行
cookie 的名稱、屬性與 24 小時期限，以及狀態查詢、建立 session 和搜尋收到的訪客身分。
重送竄改、逾期或從另一來源位址送來的通行證，必須回 `403 challenge_required`，且不能發出訪客 cookie。
逾期案例只縮短測試容器的通行期限，直接重送原先有效的通行證。

本機可先拉取 `APISIX_IMAGE`、`REDIS_IMAGE`、`NGINX_BASE`、`ANUBIS_IMAGE` 和測試模組的
`PROBE_IMAGE` 所指定的映像，再以一般使用者執行同一模組：

```sh
DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME=1 \
  python3 -m unittest -v tests.integration.public_entry.test_anubis_identity
```

正式 HTTPS、手機及機構入口依發布計畫驗收。
