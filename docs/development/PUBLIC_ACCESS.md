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
由 k3s native gateway
將流量送往現役 BFF。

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
turn 與 session 的視窗預設都是一小時，測試站的 turn 視窗設為兩小時。
隱私頁寫的是測試站的時段，調整視窗時也要同步更新（`web/src/privacy/policy.ts`）。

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

## 部署與驗收

依 [k3s 離線準備](../guide/operations.md#k3s-offline-prep) 產生入口設定，
並依 [辦公室入口驗收](../guide/operations.md#office-entry-smoke) 核對 TLS、
搜尋與配額。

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

本機可先拉取 `APISIX_IMAGE`、`REDIS_BASE`、`NGINX_BASE`、`ANUBIS_IMAGE` 和測試模組的
`PROBE_IMAGE` 所指定的映像，再以一般使用者執行同一模組：

```sh
DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME=1 \
  python3 -m unittest -v tests.integration.public_entry.test_anubis_identity
```

正式 HTTPS、手機及機構入口依發布計畫驗收。
