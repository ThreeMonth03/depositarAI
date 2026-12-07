# 公眾入口：登入、使用額度與部署維護

公眾入口提供三種模式：`anonymous` 只有訪客、不設登入；`mixed` 讓訪客小額試用、
登入者取得較多額度；`login_required` 維持必須登入的行為。既有設定未指定模式時仍為
`login_required`。新範例採 `anonymous`，必須啟用 Anubis 挑戰，見
[匿名模式](#匿名模式挑戰綁定與來源網段)。登入使用 APISIX OIDC，計數使用
APISIX 原生 limit-count 與持久化 Redis；專案只實作身分與搜尋 session 的銜接、
設定渲染及錯誤提示，不自行維護密碼、OAuth 協定或另一套額度資料庫。

這個入口是另一組 CPU 服務，沿用已啟動的私有 conversation API。既有私有試用、
模型、索引與 active release 不因準備入口而切換。
**入口準備完成或離線測試通過，都不等於已對公眾開放**：正式網域、HTTPS 憑證、上游入口
及真實 OIDC client 仍須由部署者配置並驗收。這不是整套產品的新主機 installer。

| 操作者要做的事 | 閱讀位置 |
|---|---|
| 確認登入、配額與網路前提 | [元件與網路邊界](#元件與網路邊界)、[控制範圍與配額語意](#控制範圍與配額語意) |
| 評估只有訪客的公開方式 | [匿名模式](#匿名模式挑戰綁定與來源網段) |
| 第一次設定與啟動 | [同主機準備與啟動](#同主機準備與啟動) |
| 更新或回退網站版本 | [更新與人工回退](#更新與人工回退)、[私有版本與狀態](#私有版本與狀態) |
| 檢查可否放行流量或人工暫停 | [驗收與暫停](#驗收與暫停) |

## 元件與網路邊界

```mermaid
flowchart LR
    Browser[公眾瀏覽器] --> TLS[既有 HTTPS 對外入口]
    TLS --> Edge[Nginx：loopback 18084，連線與速率限制]
    Edge --> Anubis[Anubis：選用瀏覽器挑戰]
    Edge --> APISIX[APISIX：訪客身分／OIDC 與配額]
    APISIX --> Frontend[Native gateway 公開 listener]
    Frontend --> Web[現役 release 的 Django BFF]
    APISIX --> Redis[私有 Redis 使用額度]
    APISIX -. 登入模式 .-> OIDC[外部 OIDC 登入服務]
    Web --> Conversation[既有私有 conversation API]
    Conversation --> Search[私有模型與搜尋索引]
```

APISIX 採檔案設定的 standalone 模式，無需 etcd，停用 Admin API 與 control API。
這些是 [APISIX 部署模式](https://apisix.apache.org/docs/apisix/deployment-modes/)
及開源 [OIDC plugin](https://apisix.apache.org/docs/apisix/plugins/openid-connect/)
提供的功能。採用版本與映像 digest 固定在
[profile.py](../../search/operations/deployment/public_entry/profile.py)。

Redis 使用固定的 8.4.2 映像，選用其 AGPLv3 開源授權；Redis 8 同時提供其他授權
選項，不能把每個 Redis 版本都當作同一授權。
參考 [Redis 授權說明](https://redis.io/legal/licenses/)。

公眾只接觸 HTTPS 對外入口；啟用防爬時僅外層 Nginx 發布 `127.0.0.1:18084`，
APISIX 與 Anubis 不發布主機 port；未啟用時由 APISIX 發布同一 loopback port。
若關閉 `antibot_enabled`，該外層限速也不建立；這個模式只適合私有試用，或已由外部
HTTPS 代理提供登入前的全站／IP 速率與連線限制。APISIX 自己的 access 階段限速在 OIDC
之後，不能代替登入前的防護。
防爬、外層 Nginx 與 APISIX 共用獨立的 `antibot-gateway` 私有網路；APISIX 只信任
該網路中的 `public-edge` 提供的來源 IP。匿名模式必須設定 `antibot-gateway` 網段，
`public-edge` 固定使用該網段最後一個主機位址，其他容器只從前半段取得位址，APISIX 直接
信任這個位址；登入模式維持原有網路設定，APISIX 在啟動時解析 `public-edge` 主機名稱。外層只信任明確設定的 HTTPS 代理。
`public-web`、Redis、GPU 服務、OpenSearch、Fess 與管理介面都不發布主機 port。
同主機的 native gateway 使用現役 release 的 website network 與 BFF。
APISIX 使用固定的 Docker bridge 入口，每個 API 請求都由現役 BFF 核對入口金鑰和
已驗證的訪客或使用者身分。公開靜態檔也須通過現役 BFF 的金鑰檢查。

正式辦公室入口採用[VM HTTPS 邊緣代理](../guide/operations.md#office-edge-tls)，
在主機使用 [native gateway](#native-gateway)。獨立網站映像流程供同機候選使用。

## 控制範圍與配額語意

| 項目 | 預設與行為 |
|---|---|
| 公開瀏覽 | 首頁、靜態素材與說明可讀；開首頁只查 `/api/access`，不建立搜尋 session |
| AI 搜尋 | 同一組 `/api/session`、`/api/turn`、`/api/overview`；混合模式允許 guest 或已驗證 user，匿名模式只有 guest。每輪最多一次摘要，因此 turn 額度同時限制摘要次數，摘要不另計額度 |
| 每個訪客 | 每個視窗最多 3 次 turn（匿名模式每小時 20 次）；身分存於獨立加密 cookie，不以 IP 或瀏覽器指紋識別訪客；匿名模式另以來源網段計數 |
| 每個來源網段 | 僅匿名模式：同一 IPv4 /24 或 IPv6 /48 每小時最多 60 次 turn，見[匿名模式](#匿名模式挑戰綁定與來源網段) |
| 每個帳號 | 每個視窗最多 10 次 turn；使用驗證後的 issuer + sub |
| 訪客共用／登入者共用 | 僅混合模式：每個視窗分別最多 20／80 次，第一版不互相借用 |
| 公眾入口全站 | 每個視窗最多 100 次（匿名模式每小時 300 次）；同一條 turn 路由共用全站計數器 |
| session 建立 | 每個身分每 3,600 秒最多 10 次建立；全站最多 100 次建立（匿名模式另限每個來源網段 40 次，全站 1,000 次） |
| session 管理 | GET 讀自己的 metadata、PATCH 撤回擷取、DELETE 清除；保留身分與 Bearer owner 驗證，不消耗搜尋或 session 建立額度 |
| 暫存 session | 網站最多 1,000 個同時存活的搜尋 session；每個身分最多 2 個，匿名模式每個來源網段最多 20 個；30 分鐘期限與 20 輪上限保留 |
| 請求限速 | APISIX 每來源 IP 每秒 3 次、burst 12；匿名模式的 API 改為每個來源網段每秒 10 次、burst 40；防爬外層另有全站／IP 連線和速率限制 |
| 計數故障 | Redis 不可用時拒絕受配額控制的請求，沒有無限使用的降級路徑 |

計數的路由（建立 session 與 turn）回應時，入口只留下訪客自己的剩餘次數與各規則的
重置秒數；全站、共用池與網段的剩餘次數不送給瀏覽器，避免外人觀察整站用量。

上述額度是初始範例，可由單一設定檔調整。設定必須滿足訪客個人額度低於帳號額度、
各個人額度不大於對應共用池、兩個池相加不超過全站額度；匿名模式則為個人不大於網段、
網段的四倍不大於全站，也就是一個網段最多用掉全站的四分之一。匿名模式的 session 建立另有 `session_per_network`（預設 40）與
`session_global`（預設 1,000），與 `session_limit` 共用 `session_window_seconds`，
且須滿足 `session_limit` ≤ `session_per_network`、`session_per_network` × 4 ≤ `session_global`；
登入模式不接受這兩個欄位。

每條規則可用自己的視窗：`quota_individual_window_seconds`、
`quota_network_window_seconds`、`quota_pool_window_seconds`、
`quota_global_window_seconds`，各為 60–604,800 秒；未設定的規則使用
`quota_window_seconds`。登入模式預設 86,400 秒，即 UTC 午夜（台灣 08:00）重置；
匿名模式預設 3,600 秒，用完的額度在下一個整點恢復。每條規則各自依 Unix epoch 對齊：
counter key 以該規則的視窗編號結尾，剩餘秒數作為該 counter 的 TTL，不會因新身分、
新網段或池的第一個請求產生不同重置時間。視窗不同時，比較上下層的方法是看較窄的規則
在自己一個視窗內，較寬的規則最多放行多少：`窄額度 ≤ 寬額度 × ceil(窄視窗 ÷ 寬視窗)`。
例如個人每 10 分鐘 20 次可放在網段每小時 60 次之下；全站每 10 分鐘 50 次相當於
每小時最多 300 次，網段每小時 400 次則被拒絕。驗證失敗時入口不啟動。
固定視窗交界仍可能接連使用前後兩窗額度，短期限速及後端併發上限繼續保留。

換 IP、重設搜尋或重新登入不重置相同身分的配額。訪客 cookie 可被刪除，Google 帳號也
可能大量建立，因此它們都不代表唯一真人；共用池與全站上限才是限制總提交量的邊界。
既有私有試用仍限可信操作者，不能直接代理至外網來繞過公眾入口。
計數規則使用 APISIX 的 [limit-count plugin](https://apisix.apache.org/docs/apisix/plugins/limit-count/)。

配額計的是 HTTP turn 提交請求，**不是實測 GPU 秒數、模型呼叫數或成功搜尋數**。
入口先在 Redis 為每條規則各計一次（預留；匿名模式包含來源網段），才把請求轉給網站，所以同時湧入的請求不會超過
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
同一池或網段，以及各規則自己的同一視窗。每個 key 都以 epoch 視窗編號結尾，新視窗使用新的 key；跨過視窗邊界
才執行的退回只會找到已過期的舊 key，不退，也碰不到新視窗的計數。
Redis 中斷或 key 已過期時保留計數，只會多計、不會少計。
多個計數規則仍不是會自動回滾的交易；原生 limit-count 拒絕超額請求時也會累加 counter，
之後的退回可能被這些累加吸收，所以退回後的剩餘額度可能低於實際、不會高於實際。

公眾模式的前端和私有模式一樣，依 `Retry-After` 自動重送 `busy` 的搜尋，最多 3 次、
60 秒內停止；仍忙碌時顯示倒數，由使用者按「重試這次搜尋」。不計額度的 AI 摘要忙碌時
也自動重試。
混合模式的 turn 錯誤分成 `guest_quota_exceeded`、`user_quota_exceeded`、
`pool_quota_exceeded`、`global_quota_exceeded`；只有訪客個人額度用完提示可登入。
匿名模式的網段額度用完也回 `pool_quota_exceeded`，因為同一網段的人共用它。
小型回應 adapter 僅轉換原生 limit-count 的確定拒絕回應，不改計數，不把 BFF 的 `busy`
或 session 容量錯誤誤判為配額。額度用完的等待時間只是提示，前端不自動重送。

Redis 使用私有 bind mount、AOF、`appendfsync always` 與 `noeviction`，讓正常重啟沿用
計數；每次寫入同步到磁碟會增加延遲，仍需保留底層儲存的可靠性。
不可刪除 `redis-data`、執行清空資料或改用空目錄來更新入口，否則配額狀態會遺失。
Redis 的 key 只含額度種類、視窗編號、網站 bucket 與身分或網段的雜湊：訪客與帳號是
subject 雜湊，匿名模式的來源網段則是以訪客 secret 推導出的金鑰對網段算出的 HMAC，
所以 AOF 檔案不含 IP 位址或網段。每個 key 在自己的視窗結束時到期，AOF 改寫後便不再
保留；更換訪客 secret 會讓既有網段計數改用新名稱，等同重設網段額度。
額度與挑戰狀態刻意不備份。儲存遺失時依[從零重建](../MODEL_STORAGE_AND_RECOVERY.md#從零重建)
以空白狀態啟用入口，避免使用失準的舊計數。
參考 [Redis 持久化與 fsync 語意](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)。

## 初期容量與過載政策

需要追蹤到帳號時選 `login_required`，確認容量與入口保護後再評估 `mixed`；不設登入的
公開試用使用 `anonymous` 的短視窗與網段額度。這是部署建議，不變更既有設定的預設模式。
限速控制請求到達率，額度限制 HTTP attempt；兩者都不保證隨時有空位。

| 邊界 | 現有容量與期限 |
|---|---|
| 啟用防爬的外層 Nginx | 每 IP 20、全站 64 個並發連線；全站 100 requests/s，burst 100 |
| HTTP server | Web／API 各一個 worker；`--limit-concurrency` 分別為 32／16，並非 AI 工作數 |
| BFF turn | 不排隊；同一 app instance 最多 10 個開著的上游 turn，超過立即回 `429 busy` |
| 私有 API | 一次一輪；最多 4 個 client 排隊、每個 client 與每個網段各一個位置、最多等 30 秒；收不下或逾時改做一般搜尋（計數），一般搜尋也滿、或同一網段已有一般搜尋在跑時才回 `429 busy` 與 `Retry-After`；未快取的 `/readyz` 排最前、最多等 4 秒，否則回 503。見[搜尋容量](SEARCH_CAPACITY.md) |
| 健康與容量 | `/healthz` 只證明 liveness；cached readiness 不代表有空位，容量 503 不應觸發自動重啟或 GPU 修復 |
| Body | 公開入口與 BFF 上限 4 KiB，BFF 讀取期限 5 秒；私有 API 另有 8 KiB 邊界 |
| Turn 期限 | 私有 API 總期限 120 秒（含排隊）、BFF 上游總期限 125 秒；代理 read timeout 為 130 秒 |

代理 read timeout 不是端到端期限。上述隊伍、app slot 與 session 狀態只在各自程序內有效，
不協調其他 instance 或遠端 GPU 使用者；不可把增加 worker 當成擴充同一個容量池。
這與[私有離線工作佇列](JOB_QUEUE.md)分開，公眾 turn 不送入該佇列。

訪客與登入者共用池只隔離提交額度，不保留工作 slot，也沒有登入者優先、訪客只用空閒容量
或 priority queue。API 隊伍以 owner 為單位依到達順序輪流，每個來源網段也只占一個等待位置，
不區分訪客或登入者；訪客占滿等待位置時，登入者改收到一般搜尋。一般搜尋已執行，照常計數；
只有一般搜尋也收不下時才回 busy，這些 busy 與其自動重送不花額度。等待提示不保證稍後可用。

退回 busy 後仍有以下上限，濫用者無法以 busy 換取額外的模型工作：

- 每個請求在轉送前都先計數，同時進行的 turn 不超過剩餘額度；真正執行過的 turn 都留下計數。
- 忙碌請求雖不花額度，仍受 APISIX 每 IP 每秒 3 次、burst 12 的限速；啟用防爬時，外層另有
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

APISIX 處理 OIDC authorization code flow、state／nonce／PKCE 與安全登入 cookie，並驗證
issuer／audience。小段入口銜接程式只從驗證完成的 claims 取得 issuer 與 `sub`，產生穩定的
雜湊帳號鍵，清除外來身分標頭，再加入受保護的 subject 與入口金鑰。
訪客使用 lua-resty-session 的獨立加密 `__Host-depositar-guest` cookie；採安全亂數身分
（匿名模式改由通過的挑戰推導，見[匿名模式](#匿名模式挑戰綁定與來源網段)）、
Secure／HttpOnly／SameSite=Lax，與登入 cookie 分開。CPU BFF 的
[identity.py](../../search/web/identity.py) 同時驗證入口金鑰、身分類型、subject 與額度描述，
將搜尋 session 綁定 `guest:<id>` 或 `user:<id>`。公眾模式不接受空 owner；
其他身分即使取得搜尋 token，也不能讀取、撤回、使用或刪除該 session。

OIDC 登入 cookie 與搜尋 session bearer 各自處理；入口會保留 `/api/session`、`/api/turn`、`/api/overview` 的
`Authorization: Bearer <search-session>`，不以 provider token 覆蓋。
前端只將搜尋 token 與對話留在記憶體，不寫入 localStorage／sessionStorage。
登入、登出或其他分頁造成身分改變時，前端清除舊搜尋狀態並建立新對話，不移交原 token。
登入失效會拒絕請求，不靜默降回訪客沿用舊對話；搜尋 session 本身失效則提示「新搜尋」。
`GET /api/access` 回傳明確的 mode、principal、登入／登出路徑與額度政策，查詢不消耗額度；
它不是剩餘額度查帳端點。

`GET /api/session` 僅回報自己的擷取／刪除 metadata，可省略 Origin；有帶錯誤 Origin
仍會拒絕。`PATCH /api/session` 必須同 Origin，body 僅接受 `{"capture":false}`，
回報停止／刪除狀態並保留搜尋 session。兩者都需要有效的入口身分 cookie、搜尋
Bearer 與相同 `kind:subject` owner，可在 turn 尚未結束時使用，不呼叫搜尋上游或消耗
account／guest／pool／global turn 與 session 建立額度。搜尋額度已用盡或 quota Redis
不可用時仍可管理既有 session；每來源 IP 的有限請求速率、既有身分 cookie 更新與
到期 session 回收照常運作。

受支援的公眾設定與 host binding 未提供 trace 根目錄或 output mount，擷取預設
停用；符合 JSON 契約的 `capture=true` 要求會在配置 session 前回
`503 capture_unavailable`。session 管理路由沿用這個界線。

登入提供穩定的配額歸屬，**不證明是真人，也不防止多帳號、prompt injection 或大量
連線攻擊**。全站上限降低多帳號的運算消耗，原有輸入長度、嚴格 schema、固定上游、
最小索引權限、單一併發與逾時限制繼續提供程式邊界。這些限制不依賴模型遵守指令。

選用 Anubis 固定在 v1.28.1 與映像 digest，採 bbolt 持久化、獨立簽署金鑰及有限 CPU／記憶體。
外層 Nginx 對 session 建立、turn 與 overview 呼叫執行 auth_request（匿名模式另含
`/api/access`）；尚未通過或挑戰過期時，API
只回 `403 challenge_required` JSON，不把驗證 HTML 塞入搜尋回應。瀏覽器由明確的
`/verify` 新分頁完成挑戰後回首頁，原分頁保留問題與結果，必須由使用者再次提交。
登入入口也先驗證；OIDC callback 與登出保留原本的 state／nonce 處理。
Anubis cookie 過期不會自動重播 POST。登入成功不會跳過挑戰與總量控制。
挑戰過期後，GET／PATCH／DELETE `/api/session` 仍可在有效身分與搜尋 Bearer 下管理
自己的 session；建立 session、turn 與登入繼續要求挑戰。

PoW 只能提高自動抓取成本，不能保證擋住分散式爬蟲或證明是真人。
參考固定版本的 [Anubis 政策文件](https://github.com/TecharoHQ/anubis/blob/v1.28.1/docs/docs/admin/policies.mdx)。
大量流量若塞滿對外頻寬，本機容器無法自行解決；正式公開前仍需確認機構或上游
HTTPS 入口的流量保護與聯絡方式。

## 匿名模式：挑戰綁定與來源網段

`anonymous` 讓任何人不登入就能使用 AI 搜尋。設定不得含任何 `oidc_*` 欄位、帳號額度或
共用池欄位，否則拒絕啟動；必須提供 `guest_session_secret_file`，並啟用 Anubis
（`antibot_enabled` 與簽署金鑰）。`/auth/*` 沒有路由，回 404。

**要防的是 GPU 被占用，不是金錢成本。** 模型在本機 GPU 上一次只跑一輪；攻擊者想做的是
大量提交 turn，讓其他人一直等或收到 busy。下列規則限制每個訪客、每個來源網段及全站
每個視窗可提交的 turn 數；被退回的 busy 沒有執行模型。

| 規則 | 範例預設 | 作用 |
|---|---|---|
| 每個訪客 | 每小時 20 次 | 一次挑戰換得的身分最多能用多少 |
| 每個來源網段 | 每小時 60 次 | 大量解挑戰、換身分的人仍受所在網段限制 |
| 全站 | 每小時 300 次 | 所有人加起來的上限，也是分散攻擊下 GPU 工作量的最後上限 |
| session 建立 | 每個訪客每小時 10 次、每個來源網段 40 次、全站 1,000 次 | 挑戰很便宜，所以網段也限制能開多少 session；網站另限每個網段同時最多 20 個 session |

匿名模式沒有共用池：所有請求都是訪客，訪客池只會重複全站規則。
入口對網站如實報告 `anonymous`；網站只接受訪客身分，`/api/access` 不提供登入或登出
連結，額度提示只說明等待時間，不建議登入。網站映像須為版本 4；入口拒絕較舊的映像，
因為它們不認得 `anonymous`。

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
   - 有效的匿名訪客 cookie（與混合模式的 cookie 互不通用）：沿用該身分。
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

網站收到的網段標頭契約如下，三種模式都會送出：

| 項目 | 內容 |
|---|---|
| 名稱 | `X-Depositar-Client-Network`，恰好一個 |
| 值 | 正規 CIDR，只能是 IPv4 /24 或 IPv6 /48（6to4 改以 IPv4 /24 表示），例如 `203.0.113.0/24`、`2001:db8:abcd::/48`；與 Python `str(ipaddress.ip_network(value, strict=True))` 的結果相同，最多 64 字元 |
| 設定者 | 只有 APISIX 身分銜接程式，在清除瀏覽器標頭之後設定；含 `/api/access`、`/api/session`、`/api/turn`、`/api/overview` |
| 可信條件 | 只在同一請求的入口金鑰驗證通過時採用；匿名模式缺少這個標頭、格式或前綴長度不符時，網站回 401 |

### 剩下的風險

- **解挑戰很便宜。** 目前 Anubis 難度為 2，一般電腦不到一秒就能解完。每解一次就有新的
  訪客身分，所以個人額度不是安全邊界；真正的上限是網段與全站額度。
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

### 1. 準備外部登入與 HTTPS

匿名模式不需要登入服務，略過本節的 OIDC 部分，只完成最後的 HTTPS 代理要求。

沒有可用 SSO 時，可以先註冊 Google 的 **Web application** OAuth client；這是外部
身分服務，並非專案自行架設的開源帳號系統。到 Google Cloud 的 OAuth 設定建立
client，填入應用程式名稱、聯絡資訊與同意畫面，並把公開服務的完整 callback 註冊為：

```text
https://YOUR_PUBLIC_HOST/auth/callback
```

redirect URI 必須與入口設定完全相同，包括 scheme、host、port 與 path。
Google 的 discovery 是 `https://accounts.google.com/.well-known/openid-configuration`，
issuer 是 `https://accounts.google.com`。入口只要求 `openid` scope，使用穩定的 `sub`，
不需要 Google Drive 等 API 權限，也不依賴 email 作帳號鍵。
Google 的 Testing 清單不能作本產品的邀請名單：只要求 `openid`／email／profile
時有測試名單限制的例外。仍不公開的階段使用現有防火牆、VPN 或 SSH 私有入口；
不要以 Google Testing 當存取控制。參考 [Google Audience 規則](https://support.google.com/cloud/answer/15549945?hl=en)。
對公眾推出前，完成 provider 要求的正式發布設定。
參考 [Google OpenID Connect 設定](https://developers.google.com/identity/openid-connect/openid-connect)。

對外 HTTPS 代理必須將網站路徑轉送至 `http://127.0.0.1:18084`，保留登入 cookie 與
`Authorization`，以設定好的 host 轉送；覆寫 `X-Real-IP` 為實際訪客 IP，設定 HTTPS 的
forwarded scheme／port，清除訪客提供的 Forwarded／X-Forwarded 身分資訊。
`trusted_proxy_cidrs` 只填第一個接收公開流量的入口容器實際看到的代理來源：啟用防爬時是
外層 Nginx（`public-edge`），未啟用時是 APISIX；不能使用 `0.0.0.0/0`。
登入模式若空白，入口不信任轉送 IP，所有請求可能共用代理 IP 的限速桶。
匿名模式必須填寫，且每一項都須是 loopback 或私有位址（`10.0.0.0/8`、`172.16.0.0/12`、
`192.168.0.0/16`、`fc00::/7`），IPv4 前綴至少 /16、IPv6 至少 /48；範例中的
`REPLACE-WITH-PROXY-ADDRESS/32` 會讓驗證失敗，直到換成實際位址。
實際代理來源可能是 Docker bridge 位址（例如 `antibot-gateway` 網段的閘道位址），
不能單憑代理的 loopback 目標猜測。

本工具不綁定主機 443、不申請憑證、不修改 DNS 或機構防火牆。
缺少以上條件時只完成私有準備，不宣稱已能安全公開。

### 2. 建立私有設定與 secret files

從 [public-entry.example.json](../../deploy/env/public-entry.example.json) 建立 Git 外的
`/absolute/private/public.json`，填入真實 `public_origin`、client ID、secret file
路徑及 state root。所有路徑使用絕對路徑，不能使用 symlink 或與 repository 重疊；
設定檔與 secret files 應為操作帳號擁有的普通檔案，權限 `0600`（亦接受 `0400`），
其直接父目錄與 state directory 使用 `0700`。所有 secret file 路徑必須彼此不同。
不要將 secret 放進 Git、shell 命令參數、`.env` 範例或文件。

| Secret file 欄位 | 內容 |
|---|---|
| `oidc_client_secret_file` | 登入模式必要；Provider 發出的 client secret，單行、不含空白的 1–4,096 個可列印 ASCII 字元 |
| `oidc_session_secret_file` | 登入模式必要；新產生的 64 個小寫十六進位字元，用於登入 session |
| `edge_secret_file` | 另一組獨立的 64 個小寫十六進位字元，保護入口至 BFF 的身分 |
| `redis_password_file` | 另一組獨立的 64 個小寫十六進位字元，供 Redis ACL 使用 |
| `guest_session_secret_file` | 混合與匿名模式必要；獨立的 64 個小寫十六進位字元，供訪客 cookie 加密與匿名身分推導 |
| `antibot_signing_key_file` | 啟用防爬時必要（匿名模式必須啟用）；獨立的 64 個小寫十六進位字元，供 Anubis Ed25519 seed |

各個隨機 secret 可各自使用 Python `secrets.token_hex(32)` 產生，存檔時採 `0600`，
不要列印到日誌或覆寫既有檔案。Provider client secret 另行填入。
`oidc_ca_file` 僅供需要私有 CA 的 provider；未設定時使用映像內建系統 CA，TLS 驗證不關閉。

若 Docker 預設位址池不足，可用 `network_subnets` 明確指定小型私有 IPv4 網段；
匿名模式必須設定，且包含 `antibot-gateway`，入口才能固定外層 Nginx 的位址並辨認自己的
容器網段。以下只是設定範例：

```json
{
  "network_subnets": {
    "website": "10.253.250.0/28",
    "quota": "10.253.250.16/28",
    "outbound": "10.253.250.32/28",
    "antibot-gateway": "10.253.250.48/28"
  }
}
```

使用前確認不與現有 Docker networks、主機路由及機構網段重疊；範例不是已保留的機構
配額。設定支援 `/24` 至 `/28` 的私有 IPv4 網段，各網段不可互相重疊；`antibot-gateway` 僅在啟用防爬時使用。
這個方法不清除既有 networks、不修改 Docker daemon，也不搬動現役 catalog。

### Native gateway

在公眾入口設定加入 `native_gateway_subnet`，值為此主機上尚未使用的 RFC1918
`/29` 子網，並啟用 Anubis。以 `native_gateway_tls` 指向由本機 CA 簽發的
憑證世代目錄。對外 HTTPS 代理轉送到防爬入口。防爬代理透過本機連線取得
Anubis 檢查結果，透過 mTLS 送給 APISIX。APISIX 驗證防爬代理的用戶端憑證，
gateway 的公開 listener 驗證 APISIX 的用戶端憑證。各段都驗證服務端憑證。
公開 listener 與私有 listener 綁在不同的 bridge。Docker 只在主機 loopback
發布私有網站。APISIX 與現役 BFF 讀取同一份 `edge_secret_file`。

在產品設定加入 `native_public_entry`，值為同一份公眾入口設定檔的路徑。
用該產品設定準備並啟用 native gateway，再執行以下公眾入口命令。

```bash
python3 scripts/depositarai.py prepare-public-entry --entry-config "$entry_config" --native-gateway
python3 scripts/depositarai.py up-public-entry --entry-config "$entry_config" --native-gateway
```

前端與 BFF 映像隨 native release 建置。前端映像標籤
`io.depositar.ai.native-public.version` 標示元件支援的入口契約。啟動公眾入口前，
由 gateway 容器內的 loopback probe 驗證現役 BFF 的協定和入口金鑰。
切換、回退與中斷後的恢復會在路由變更前驗證現役 APISIX 的金鑰摘要，
並用同一把金鑰從目標 BFF 的 loopback 測試授權。切換及回退使用 `switch-gateway`，
APISIX、Anubis 與 Redis 留在原入口。遇到需執行 `stop-gateway` 的停機維護時，先
[停用入口並解除共用網路](../guide/operations.md#stop-native-public-entry)，待 gateway
啟用後再[重啟入口、恢復 HTTPS 並驗收](../guide/operations.md#restore-native-public-entry)。
首次啟用與資料遷移的順序見
[操作指南](../guide/operations.md#first-native-public-entry)。
有辦公室 VM 時，再依[邊緣部署步驟](../guide/operations.md#office-edge-tls)
設定 `edge_tls_subnet` 與專用 bridge。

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

```bash
python3 scripts/depositarai.py prepare-public-entry \
  --entry-config /absolute/private/public.json \
  --release-compose /absolute/private/release/compose.json \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID

python3 scripts/depositarai.py up-public-entry \
  --entry-config /absolute/private/public.json \
  --release-compose /absolute/private/release/compose.json \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID
```

準備命令只驗證映像與設定、產生 Compose，不啟動服務。啟動前會核對私有 backend
仍在指定的內部 network、健康、使用指定映像與 API key，且沒有對外發布 port。
第一次啟動拒絕接管既有同 project 容器或非空 Redis／Anubis 資料目錄。

Compose 負責建立 APISIX、Redis、Nginx 與 BFF。Nginx 只連入口的 `website` network，
沒有 API key、edge secret、GPU 或私有 backend network。BFF 在此網路使用 `web`
alias，另經指定的私有 release network 呼叫 conversation API。
APISIX 仍處理所有公開路由的登入、配額、身分清理與限速，再送往 Nginx。

## 跨主機準備與啟動

> **已取代，不再支援。** VM BFF 的跨主機托管流程保留供歷史查閱。
> 目前使用[辦公室 HTTPS 邊緣入口](../guide/operations.md#office-edge-tls)。

在前端 VM 執行相同的入口命令，以私有設定取代 GPU 主機上的 release Compose。
網頁、BFF、APISIX、Anubis 與 Redis 留在前端 VM；只有 BFF 經固定 HTTPS origin
連往核准的後端。瀏覽器仍只使用網站自己的 `/api/*`、`/auth/*`，不持有服務 API key。
不將 GPU Docker network 跨主機延伸，也不修改 GPU 主機的防火牆或服務。

前置條件：

- 前端 VM 的 host 與 BFF 容器都能解析並連到核准的 HTTPS 後端；來源須符合既有白名單。
- 已獨立取得後端的可信 API revision、catalog manifest、API key 與 CA 公開憑證。
  CA 私鑰留在後端，前端不需要它。API key 與 CA 複本皆放入操作帳號擁有的
  `0700` 私有目錄，檔案使用 `0400`／`0600`，不放進 Git。
- 後端 `/v1/version` 回傳整數 `conversation_contract_version: 12`。
  第 12 版使用 `{mode, include, exclude}` 格式與副檔名群組，卡片必須提供含 `source` 的 `temporal_coverage`、
  `resource_context` 與 `condition_parts`，搜尋結果必須提供 `relevant_count`，
  回合結果附上測試紀錄用的 `plan`（含 `topic_zh`）與 `rerank_scores`，忙碌時可回 `degraded`
  一般搜尋，並提供 `POST /v1/overview`；不接受第 1–11 版。
  舊版 API 不符合時，先協調 API／BFF 遷移，不停用這項檢查。
- BFF 映像另有 `io.depositar.ai.conversation.version=12`，其餘網站 image pair
  規則與上方相同。保留真實 HTTPS／OIDC 的前置設定與驗收。

將 [遠端 backend 範例](../../deploy/env/public-backend.example.json) 複製到
Git 外的私有目錄，填入核准的 HTTPS origin、預期身分及檔案路徑。origin 不含 path、
query、userinfo 或 fragment。設定檔本身使用 `0600`，直接父目錄使用 `0700`。

```bash
python3 scripts/depositarai.py prepare-public-entry \
  --entry-config /absolute/private/public.json \
  --backend-config /absolute/private/backend.json \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID

python3 scripts/depositarai.py up-public-entry \
  --entry-config /absolute/private/public.json \
  --backend-config /absolute/private/backend.json \
  --web-image sha256:YOUR_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_FRONTEND_IMAGE_ID
```

準備命令不連後端、不啟動服務。啟用及切版前，受限的主機端 probe 先核對 TLS、
匿名 version 回 401、帶 key 回 200，以及 API revision／manifest／契約版本。
BFF 啟動後再從實際容器內做同一檢查，通過才放行入口；probe 只 GET `/v1/version`，
不呼叫 `/readyz` 或 `/v1/turn`，不重新下載模型或建立索引。
HTTP redirect、錯誤 CA／hostname、逾時、回應過大或身分不符都會拒絕。

跨機 `public-web` 只連 `website` 與可出站的 `outbound` network，不加入
`existing-release`；靜態前端不取得 key、CA 或後端 network。
遠端 origin、預期 API／catalog 身分及 key／CA 內容一併封存，網站更新／回退不允許
順便改這些資料。後端遷移需另建候選設定與 state，再驗收切換，不改寫舊部署證據。

隔離 CPU 測試使用假的 HTTPS API／OIDC，不代表已完成前端 VM 到真實 GPU API 的
搜尋驗收。正式切換前仍須驗證真實搜尋、追問、配額、防爬、登入及人工回退。

## 更新與人工回退

第一版接受短暫維護中斷。更新會先關閉外層 Nginx（若啟用）與 APISIX 入口，再以 Compose 更新 Nginx/BFF
這兩個服務，等待 BFF 與前端首頁健康後重開入口，再檢查 loopback 首頁、health 與 JS／CSS 素材。
更新保留 Redis 與 Anubis 持久化資料，也不更新私有 API、catalog 或 GPU 服務。
跨機更新使用同一個 `--backend-config` 取代 `--release-compose`；回退直接使用
已封存的 remote binding，不重新選擇後端。
登入模式的 APISIX 在啟動時解析 `public-edge` 的可信來源 IP；若自行重建外層容器，
需隨後重啟 APISIX。匿名模式的外層位址固定，不受重建影響。正常部署工具會先啟動外層、再啟動 APISIX，維護時使用同一組工具。
搜尋 session 留在 BFF 記憶體，網站更新或回退後需要重新搜尋；OIDC 與配額另由入口保存。

```bash
python3 scripts/depositarai.py update-public-entry \
  --entry-config /absolute/private/public.json \
  --release-compose /absolute/private/release/compose.json \
  --web-image sha256:YOUR_NEW_BFF_IMAGE_ID \
  --web-nginx-image sha256:YOUR_NEW_FRONTEND_IMAGE_ID

python3 scripts/depositarai.py rollback-public-entry \
  --entry-config /absolute/private/public.json
```

更新僅允許網站映像與 revision 改變。OIDC、配額、Redis、secret 或私有 backend
設定若有變更，先安排獨立維護；不要把它混成網站更新。以相同版本執行
`update-public-entry` 只核對設定、私有 backend 與 HTTP，不重建網站服務。
首次部署後重跑 `up-public-entry` 仍可能暫停入口並重新執行同一組 Compose，保留 Redis；
不要將它當成無變更的狀態查詢。回退選擇先前保存的整組映像，不允許只換回其中一個。

在 APISIX 上游連線池加入 4 秒閒置期限前已準備的入口，重跑 `up-public-entry`
或執行 `update-public-entry` 時仍使用封存設定中的舊期限。要套用 4 秒期限，請以
含此設定的版本建立新的入口設定及 state root，依[同主機準備與啟動](#同主機準備與啟動)
或[跨主機準備與啟動](#跨主機準備與啟動)的流程執行 `prepare-public-entry` 和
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
| `antibot-data/` | Anubis bbolt 資料；啟用防爬時建立，更新與回退保留 |

部署命令使用同一把檔案鎖，防止兩個維護程序同時更新。版本資料可核對設定及來源，
不能取代線上狀態觀察；磁碟或設定損壞時先停止入口與調查，不修改 digest 假裝成功。
保留可回退的映像與版本檔，不要只刪其中一項。

## 驗收與暫停

loopback HTTP 檢查不代替正式 HTTPS/OIDC 驗收。開放流量前，從真正的外網入口檢查：

- 首頁、JavaScript、CSS 與圖片能載入，瀏覽器沒有 CSP 或 MIME 錯誤。
- `anonymous` 驗證：沒有通行 cookie 的 `/api/access` 回 `403 challenge_required`；
  `/verify` 完成挑戰後取得訪客身分；刪除訪客 cookie 但保留通行 cookie 時身分與剩餘
  額度不變，兩者都刪除則要求重新挑戰；`/auth/login` 回 404；畫面沒有登入或登出連結，
  額度提示不建議登入。
- `anonymous` 驗證網段：從兩個不同來源 IP 確認網段計數分開，同一網段換訪客身分仍共用
  網段額度；瀏覽器自帶 `X-Real-IP`／`X-Forwarded-For`／`X-Depositar-Client-Network`
  不改變網段。
- `mixed` 驗證訪客小額搜尋與個人配額用完的登入提示；`login_required` 驗證匿名及舊訪客
  cookie 皆被拒絕。兩種模式都須驗證登入、callback、登出與重新登入正常。
- `mixed` 驗證訪客池耗盡仍保留登入者池；共用池耗盡不誤導使用者登入。
- 啟用 Anubis 時，未通過挑戰的 session／turn 回 JSON，`/verify` 能完成挑戰，原問題只在明確重試時再送出。
- 兩種模式都以新來源 IP、多帳號驗證全站總量；`mixed` 另驗重建訪客 cookie 不能突破訪客池。
- 搜尋、追問、重設與帳號間 session 隔離正常。
- 額度用完、Redis 不可用、私有 backend 異常時，不會放行無限 AI 請求。
- 在受控的忙碌情境中，`busy` 的搜尋自動重送且不扣額度；完成、失敗與逾時的搜尋仍計數，
  瀏覽器收不到 `X-Depositar-Quota-Refund`。
- 只公開核准的 HTTPS 入口，沒有旁路可直接存取私有網站或管理介面。
- 未啟用 Anubis 時，先核對外部 HTTPS 代理確實提供登入前全站／IP 限速、連線限制及可信
  來源 IP；缺少任一項就不放行公開流量，不能拿 OIDC 後的 APISIX 限速代替。

過載驗收先用已就緒的隔離 CPU fixture 與假上游，最多兩個合成身分、8 個 HTTP 請求、
兩個並行請求，總截止 30 秒。這是 fixture 驗收界線，不是正式服務 SLA，也不是公開服務壓測：

1. 固定候選來源與設定，記錄上述請求／時間上限、配額、資源停止門檻及監看者。用 Event 阻塞第一個 turn，
   同一 session 的第二個 turn 應在兩秒內收到 `session_busy`、假上游呼叫數不增加；結束這組後才驗證
   解除阻塞能恢復。不同身分的排隊與 busy 由私有 API 決定，以 API 的測試驗證。
   假上游須在五秒內解除或取消，不能留下無期限等待；每個情境只跑一次。
2. 上游逾時、取消各驗一次本地 slot 清理，已通過入口的 attempt 不退款；只有證明未開始的
   `busy` 退回。Redis 不可用另驗一次
   fail-closed、假上游呼叫數不增，不宣稱故障時配額已寫入。都不自動重試；CPU 證據不代表
   真實 GPU 已取消或正式 HTTPS／OIDC 已驗收。
3. 真實入口／模型驗收另定總請求上限、總截止與資源門檻；busy 就停止增加請求，不提高併發。
   遇逾時、上游結果不明、Redis 故障或 CPU／記憶體／GPU／頻寬達停止門檻，先暫停入口並調查，
   不靠重送請求判斷是否恢復。頻寬保護與告警聯絡須由對外代理／機構上游負責。

需要人工暫停時，使用目前版本的 Compose：

```bash
docker compose -f /absolute/private/public-entry/versions/GENERATION/compose.json \
  stop public-edge public-entry
```

未啟用防爬時省略 `public-edge`。停止入口不刪除 Redis、Anubis 或版本資料。恢復之前先處理失敗原因；有 pending 版本時，
優先執行人工 rollback。不要使用 `down -v`、清空 Redis 或重建空的資料目錄。
若接下來要執行 `stop-gateway`，依
[native 入口停機流程](../guide/operations.md#stop-native-public-entry)移除入口容器，
讓 APISIX 解除共用網路連線。
HTTP 逾時、取消、本地 slot 釋放或停止入口，都不證明遠端 GPU 已停止或既有請求已完成。
恢復前須由操作者確認上游狀態；不因 readiness 快取成功就重新放流量。
`login_required` 可作為停用訪客的部署政策；已上線模式變更（包括改為或改離
`anonymous`）須另安排設定維護，不是只換網站映像，也沒有熱切換。
緊急暫停沿用上述全入口停止方式。

## 程式邊界與離線驗證

- `public_entry/identity.py`／`identity.lua`：將驗證過的登入 claims、訪客 cookie 或檢查通過的挑戰轉為可信 principal，並設定來源網段。
- `public_entry/quota.py`：唯一額度規則渲染；計數與原子寫入交給 APISIX／Redis。
- `public_entry/quota_response.lua`：將確定的原生配額拒絕轉成前端錯誤碼。
- `public_entry/quota_refund.lua`：只為網站證明未開始的 `busy` 退回同一請求預留的計數。
- `public_entry/antibot.py` 與模板：防爬服務與外層代理設定。
- `search/web/identity.py`／`sessions.py`：BFF 信任邊界、對話 owner 與 busy 證明；不維護另一份額度。
- `web/src/api.ts`／`search/session.ts`／`search-access.tsx`：型別化契約、身分切換與明確恢復操作。

現有 CPU 測試可驗證真實 APISIX／Redis／假 OIDC provider 與 Anubis；所有測試服務
使用獨立 Compose project、私有網路、不發布主機 port、不載入模型。瀏覽器整合使用
模擬搜尋上游。挑戰邊界測試在一個無網路的 OpenResty 容器中，執行渲染出的匿名模式外層
設定、各路由的邊界程式與身分銜接程式及真實加密 cookie；Anubis 的判定與 APISIX 本體由
替身代替。

網站 CI 的 `oss-policy` 另外以固定 digest 的 Anubis、正式渲染的 Nginx／APISIX 設定及
Redis 執行 `tests.integration.public_entry.test_anubis_identity`。測試解真實挑戰，檢查通行
cookie 的名稱、屬性與 24 小時期限，以及狀態查詢、建立 session 和搜尋收到的訪客身分。
重送竄改、逾期或從另一來源位址送來的通行證，必須回 `403 challenge_required`，且不能發出訪客 cookie。
逾期案例只縮短測試容器的通行期限，直接重送原先有效的通行證。

本機可先拉取 `APISIX_IMAGE`、`REDIS_IMAGE`、`NGINX_BASE`、`ANUBIS_IMAGE` 和測試模組的
`PROBE_IMAGE` 所指定的映像，再以一般使用者執行同一模組：

```sh
DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME=1 \
  python3 -m unittest -v tests.integration.public_entry.test_anubis_identity
```

正式 HTTPS、真實 Google client、手機與機構入口仍需個別驗收。
