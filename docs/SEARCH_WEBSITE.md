# 網站服務設定與 HTTP 契約

本頁供維護 React 網站、Nginx 與 CPU 網站後端（BFF）的人查閱。使用者操作見
[搜尋指南](guide/using-search.md)；元件與資料流見[架構概覽](guide/architecture.md)，
catalog、模型及服務平面的分工見[私有 runtime](development/PRIVATE_RUNTIME.md)。
網站後端使用 Django／DRF 與 ADRF，呼叫私有 Conversation API；瀏覽器不持有
服務 key，也不直接連線模型。React 靜態檔由 Nginx 提供，BFF 只提供健康檢查與
`/api/` 端點。BFF 只有 POST 接受 body；其他方法的 body 必須為空。

## 選擇執行入口

| 用途 | 入口與前提 |
|---|---|
| 完整產品私有試用 | 主機、GPU、模型及產品設定備妥後，依[部署指南](guide/operations.md)執行 `up-private`，串接 catalog 準備與首次啟用；入口是 `127.0.0.1:18083`。 |
| 開發用獨立 CPU 前端 | `bash scripts/search-web.sh up` 只建立網站與 Nginx，連到操作者核准的 HTTPS Conversation API；入口是 `127.0.0.1:18081`。 |
| 辦公室 HTTPS | [VM 邊緣入口](guide/operations.md#office-edge-tls)連至主機上的公眾入口，跟隨現役 release。 |
| 開發用實驗室 HTTP 試用 | `SEARCH_WEB_MODE=intranet-http bash scripts/search-web.sh up` 使用獨立 project、RFC1918 IP 與專用連接埠，並限制明確的實驗室來源 CIDR。 |

分段命令保留作診斷及明確的分段操作，前置條件見
[產品 CLI 參考](development/PRODUCT_LIFECYCLE.md)。
公開訪客驗證與額度管理由選用的[公眾入口](development/PUBLIC_ACCESS.md)負責。
獨立前端綁定於 loopback。

## 開發用獨立 CPU 前端

用於開發時分開執行網站與測試上游。開發主機需要 Docker／Compose、已提交且經 review 的來源，以及可存取的私有
HTTPS Conversation API。後端必須提供 `/v1/turn`、接受對應服務 key，TLS 憑證
須受前端容器信任。VPN／私網路由與 ACL 由主機或網路管理者核准；本工具不建立
VPN、不修改防火牆，也不提供外層 TLS。

複製[前端設定範本](../deploy/env/.env.search-web.example)到 Git 外的私有檔案，
再填入以下必要欄位，私有 CA 則依需要設定。預設設定檔是 checkout 根目錄的 `.env.search-web`；也可由
`SEARCH_WEB_ENV_FILE` 指定。

| 欄位 | 填寫方式 |
|---|---|
| `WEB_UID`、`WEB_GID` | 執行前端的非 root 數字 UID／GID；此使用者須可讀取服務 key。 |
| `WEB_API_KEY_FILE` | 已存在的私有服務 key 檔之絕對路徑；將 key 檔單獨唯讀掛入 BFF。 |
| `WEB_ORIGIN` | 瀏覽器實際使用的完整 origin；SSH tunnel 使用 `http://127.0.0.1:18081`。 |
| `WEB_UPSTREAM` | 操作者核准的 HTTPS API origin，例如 `https://private-api.example.org`；不可加路徑、帳密、query 或 fragment。 |
| `WEB_UPSTREAM_CA_FILE` | 選填；私有簽發者的 PEM CA certificate／bundle 絕對路徑。省略或留空時沿用公開 CA；只提供公開憑證，不放 TLS private key。 |

不需要 API env、catalog bundle、模型路徑或 GPU 設定。前端服務不分配 GPU，
也不啟動 Conversation API、Fess 或 OpenSearch。

```sh
cd /absolute/path/to/depositarAI
cp deploy/env/.env.search-web.example /absolute/path/private/search-web.env
chmod 600 /absolute/path/private/search-web.env
# 編輯上述五個欄位，並備妥可讀取的私有服務 key。
export SEARCH_WEB_ENV_FILE=/absolute/path/private/search-web.env
bash scripts/search-web.sh config
bash scripts/search-web.sh up
bash scripts/search-web.sh status
```

設定檔擁有上述欄位的值，shell 中同名環境變數不覆寫它們。
[啟動腳本](../scripts/search-web.sh)先 render Compose 並拒絕非 HTTPS 上游、
額外後端或不安全掛載，再以 `git archive HEAD` 建立兩個版本化前端映像。
Nginx 映像包含 React build，Django BFF 映像只包含網站 API；兩者使用同一個 Git
revision，並由同一份 Compose 啟動。更新或回退時一起選用同一版本的兩個映像，
期間可短暫中斷；BFF 重啟會清除 RAM 中的搜尋 session，使用者需開始新搜尋。
只有 Nginx 發布 `127.0.0.1:18081`，BFF 不發布 port。上游 client 驗證 TLS、
不跟隨 redirect，也不採用環境中的代理設定。

網站更新仍使用 `up`：先建置同一 Git 版本的兩個映像，再暫停入口，交給 Compose
重建 BFF 與 Nginx，等待 API 和首頁健康檢查。更新期間會短暫無法存取。
需要回退時，選回上一個已驗證的 Git commit，以原設定重新執行 `up`；保留舊映像，
不要在故障處理前清除它們。此操作不更新私有搜尋 API、模型或索引。

私有 API 由產品部署流程管理。API 契約改動時，先暫停外部入口，再協調更新 API
與採用對應契約的 BFF；完成搜尋驗證後才恢復入口。回退同樣須配對 API 與 BFF，
不能只切回網站映像；BFF 會拒絕不符合契約的上游回應並回報 503。

若私有 HTTPS API 使用內部 CA，在上述設定檔另加：

```dotenv
WEB_UPSTREAM_CA_FILE=/absolute/path/private/search-web/upstream-ca.pem
```

啟動腳本會自動加入私有 CA 的 Compose 設定，將此檔案唯讀掛載為
`/run/certs/upstream-ca.pem`，不把憑證寫入映像，也不建立不存在的 host 路徑。
BFF 以明確的 SSLContext 將私有 CA 加入原本的公開信任庫，仍驗證憑證鏈與上游
hostname；不支援關閉 TLS 驗證。檔案不存在、無法讀取或不是有效 PEM 憑證時，BFF 啟動
失敗。`SSL_CERT_FILE`、`SSL_CERT_DIR` 與 `HTTPS_PROXY` 等環境變數不取代此設定。
CA 檔須可由 `WEB_UID` 讀取；服務 key 另須由相同 UID 擁有，權限為 `0400` 或 `0600`。
更新 CA 內容後須重新啟動 BFF，才會載入新的信任憑證。
若部署帳號使用 UID／GID `1003`，請將 `WEB_UID=1003`、`WEB_GID=1003`，
並確認服務 key 的擁有者也是 `1003`。容器 `/healthz` 成功只代表網站程序可用，仍須
另做一次實際搜尋確認私有 API 的 TLS、key 與模型連線。

在自己的電腦建立 tunnel，將 `user@server` 換成前端主機：

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18081:127.0.0.1:18081 user@server
```

需要跳板時加上 `-J user@jump-host`。瀏覽器開啟 `http://127.0.0.1:18081`，
使用這個完整 origin；`http://localhost:18081` 不符合上述同源設定。
loopback 仍可由伺服器本機使用者存取。
若使用外層 HTTPS 入口，將 `WEB_ORIGIN` 改為該入口的 origin，並另行管理反向代理。

停止前端時，使用相同設定檔執行：

```sh
bash scripts/search-web.sh down
```

此命令移除前端 project 的容器與自有網路；後端 API 與資料由其原生命週期管理。
這個入口只部署 CPU 前端，沒有 `local`、`filtered` 或 `remote` 模式參數。

## 實驗室 HTTP 入口

此模式供已核准網段內的試用。瀏覽器使用 HTTP，不需要憑證；傳輸不加密。
BFF 到測試上游使用經驗證的 HTTPS。入口沿用上述兩個 CPU 容器，使用獨立的
`depositar-search-intranet` project，與 `depositar-search-web` 的設定及資源分離。
不修改或重載主機 Apache、其他站台、主機防火牆，也不需要新增 DNS 名稱。

需要 Docker Compose 2.24.4 以上。先確認開發主機的指定私有 IP 可由實驗室到達，
且專用連接埠未被使用。不要選用其他服務的 80、443 或既有 demo port。
將[內網範本](../deploy/env/.env.search-web-intranet.example)複製到 Git 外的私有目錄：

```sh
mkdir -m 700 /absolute/path/private/intranet
cp deploy/env/.env.search-web-intranet.example /absolute/path/private/intranet/web.env
chmod 600 /absolute/path/private/intranet/web.env
```

除原有 UID、GID、服務 key、HTTPS 上游與選填 CA 外，填寫：

| 欄位 | 用途 |
|---|---|
| `WEB_BIND_IP` | VM 已有的 RFC1918 IPv4，僅綁此位址。 |
| `WEB_PORT` | 未被使用的 1024–65535 專用連接埠。 |
| `WEB_ORIGIN` | 必須與上述位址、連接埠完全一致，例如 `http://10.20.30.40:18082`。 |
| `WEB_ALLOWED_CIDRS` | 管理者核准的 RFC1918 IPv4 來源 CIDR，以逗號分隔，例如 `10.20.30.0/24,10.20.40.8/32`。 |
| `WEB_ACCESS_FILE` | 私有目錄內 `intranet-allow.conf` 的絕對路徑；父目錄須已存在。 |

```sh
export SEARCH_WEB_MODE=intranet-http
export SEARCH_WEB_ENV_FILE=/absolute/path/private/intranet/web.env
bash scripts/search-web.sh config
bash scripts/search-web.sh up
bash scripts/search-web.sh status
# 回退時只移除此獨立入口；同樣保留上述 mode 與 env。
bash scripts/search-web.sh down
```

`config` 和 `up` 會先驗證完整 Compose，再產生明確允許、其餘拒絕的 Nginx
來源規則；非機密的 CIDR 規則檔設為 `0444`，父目錄維持私有。只有容器本機健康檢查另允許 loopback。
父目錄必須是目前帳號持有的 `0700`；完整祖先目錄只接受 root 或目前帳號持有，
一般祖先不得讓 group／other 寫入。可信任 owner 的 sticky 祖先可容納可信任帳號
持有的下一層目錄。Symlink、特殊檔、hardlink 或 owner／權限不符時拒絕產生／驗證政策，
不自動修正既有權限。`0444` 讓不同 UID 的非 root 容器仍能讀取非機密規則。

`up` 在 build 後及容器建立前只讀複驗政策；原生前端部署與回退也在 stop／up
邊界重驗。政策不符時不繼續 up。原子替換 host 檔案不會熱更新正在執行的 Nginx；
相同政策不重寫檔案，變更政策仍須正常部署並核對容器內的內容。

此流程須從 Docker 主機操作可信任的本機 daemon，並在部署存續期間維持路徑保護。
Host 檢查不會認證 remote daemon 或不同 mount／UID mapping 下的同名路徑。
目前帳號、root 及主機／儲存管理者仍屬可信任者；檢查依賴儲存系統確實執行
Linux POSIX 權限、ACL mask 與 sticky 語意。事後讀取 mounted file 不能證明服務
啟動前毫無暴露，也不代表 Nginx 已重新載入政策。

規則使用直接 TCP peer，不採信瀏覽器送來的 `X-Forwarded-For`。
若網路設備改寫來源，須先核對實際路由，不要將 Docker 網段或所有來源加入白名單。
變更 CIDR 後重新執行 `up`，讓入口重新載入規則。

`WEB_ACCESS_MODE=intranet-http` 只由此 Compose override 開啟；一般入口仍保留
原有 HTTP loopback／HTTPS 規則，BFF 仍精確比對 Origin。前端的畫面訊息 ID
不依賴 HTTPS 環境限定的瀏覽器 API；搜尋 token 的產生方式保持不變。

新入口驗收須從實驗室實際電腦開啟完整 `WEB_ORIGIN`，確認首頁、首問、追問與
重設；再從未核准的來源確認拒絕，並比較舊站網址及容器身分。容器 healthy
不等同於完成實驗室網路或搜尋驗收。新 BFF 必須與現役 API 使用相同介面版本；
不可將新版 BFF 直接接到舊版 API，應使用已驗證的相容來源版本。

## 獨立開發入口的瀏覽器驗收

本機或透過開發入口的 SSH tunnel 可執行[獨立 browser 驗收](../web/acceptance/run-private-runtime.mjs)。
它固定只送一輪「台灣空氣品質資料」搜尋，再清除 session；沒有模型查詢重試。
此流程不加入一般 fixture CI。先在 `web/` 安裝 lockfile 指定的開發套件，準備 Chromium，
先透過私有 release 探針及映像紀錄核對前端、BFF 與 API 來源版本，
再用下方方式算出瀏覽器應看到的資料版號：

```sh
cd /absolute/path/to/depositarAI/web
export DEPOSITAR_ACCEPT_PRIVATE_RUNTIME=1
export DEPOSITAR_EXPECT_DATA_VERSION=EXPECTED_PUBLIC_DATA_VERSION
acceptance_parent=$(mktemp -d /absolute/private/browser-XXXXXXXX)
export DEPOSITAR_PRIVATE_RUNTIME_OUTPUT="$acceptance_parent/result"
node acceptance/run-private-runtime.mjs
```

輸出父目錄須由執行帳號擁有且為 0700，`result` 不可已存在。使用 launcher 可在
Playwright 清理目錄之前拒絕舊輸出，保留原有證據。驗收核對資料版號、非空結果卡片（關聯較弱的結果須展開後全部可見）、
桌面與手機版、清除 session 及瀏覽器錯誤。私有輸出含截圖與瀏覽器驗收紀錄。

## 網站後端設定

設定由 [WebSettings](../search/web/upstream.py)驗證；正常產品 release 由生命週期
建立設定；獨立前端則由 Compose 傳入。

| 設定 | 契約 |
|---|---|
| `WEB_ORIGIN` | 完整且精確的 origin，不能有帳密、路徑、query 或 fragment。HTTPS 可用於外層入口；預設 HTTP 只接受 `127.0.0.1`，明確的 `intranet-http` 模式另接受核准的 RFC1918 IPv4 與專用 port。 |
| `WEB_UPSTREAM` | 固定的私有 API origin，不接受路徑、帳密、query 或 fragment。HTTP 唯一例外是同 Docker 網路的 `http://conversation-api:8000`；其他來源必須 HTTPS。 |
| `WEB_UPSTREAM_CA_FILE` | 選填的容器內 CA 檔絕對路徑，僅供 HTTPS 上游使用；獨立前端由啟動腳本固定為 `/run/certs/upstream-ca.pem`。 |
| `/run/secrets/api_key` | BFF 呼叫 `/v1/turn` 的服務 key，獨立前端由 `WEB_API_KEY_FILE` 唯讀掛入；遵守[私有 key 檔驗證](../search/secrets.py)，不得交給瀏覽器。 |
| `SOURCE_REVISION` | 啟動腳本與映像記錄 BFF 的來源版本，供私有 release 探針核對。 |
| `WEB_EDGE_SECRET_FILE` | 選用公眾入口的身分驗證設定。啟用後核對入口 subject 與 edge key，session 綁定訪客身分；由公眾入口流程管理。 |

模型分工由 runtime 管理。對話 planner 的參數主要定義於
[LocalPlanner](../search/planning/model.py)：`num_ctx=16384`、`num_predict=2048`、
`temperature=0`、`seed=11`；[Conversation worker](../search/api/conversation/worker.py)
指定 `think=low` 與模型常駐。調整參數應修改其 owner，不在網站另建一套設定。

## 瀏覽器 HTTP 契約

網站 API 由 [BFF app](../search/web/app.py)提供；私有 `POST /v1/turn` 與 `POST /v1/overview` 使用服務 key，
不經網站 Nginx 公開。網站 session 的 Bearer token 與這個 key 是兩種不同憑證。

| 請求 | 輸入與回應 |
|---|---|
| `GET /api/access` | 回報使用模式、身分和訪客額度政策。 |
| `POST /api/session` | 預設 body 為 `{}`；回傳臨時 `token`、初始 `version=0`、`expires_in`、`max_turns` 與擷取狀態。 |
| `GET /api/session` | 帶臨時 Bearer token，回報自己的擷取／刪除 metadata。私有搜尋以 `X-Search-Turn: <version>:<attempt>` 核對原輪次，也可在同一標頭以逗號分隔最多四個同輪次的候選。已提交時，只有符合其中一個候選才回傳結果或版本。仍在執行會回 429 `busy`。未提交時，以第一個候選回報 `status: "failed"` 或 204 和 `X-Search-Turn-Status: not_admitted`。 |
| `PATCH /api/session` | 帶臨時 Bearer token，body 僅接受 `{"capture":false}`；回報停止／刪除狀態並保留搜尋 session，可在 turn 尚未結束時使用。 |
| `POST /api/turn` | 帶臨時 Bearer token 與下方 JSON；回傳下一個 `version`、`result` 及實際 `context_used`。 |
| `POST /api/overview` | 帶臨時 Bearer token 與 `{"version":N}`，N 必須是最近一輪回傳的 `version`；回傳該輪相關結果的 AI 摘要。每輪只能要求一次；沒有相關結果、已要求過或版本不是最新時回 `409 overview_unavailable`，忙碌時回 `429 busy` 並可重試。不改變搜尋 session。 |
| `DELETE /api/session` | 帶臨時 Bearer token，清除本次搜尋；不需 JSON body。 |

帶 `Accept: application/json; depositar-access=3` 的存取查詢會回報
`trace_policy`。私有入口也可使用 `X-Depositar-Access-Version: 3`。
`GET /trace-policy.json` 提供同一份入口政策，無需訪客身分。政策包含從伺服器
TTL 換算的 `retention_days`、可用狀態及已設定的刪除信箱。
公開入口的設定條件見[公開入口額度](development/SEARCH_TRACES.md#公開入口額度)。

在建立新 session 時提交 `{"capture":true,"notice_version":"search-trace-v3"}`。
公開來源額度用完、擷取 session 已滿或擷取不可用時，分別以
`trace.capture_status` 回報 `visitor_limit`、`session_limit` 或 `unavailable`，
並依一般流程建立對話。如果一般對話也無法建立，回傳原有的 session 錯誤，
另帶一個表示未開始擷取的 `trace` 狀態。

```json
{"query":"河川水質觀測資料","version":0,"top_k":5,"timezone":"Asia/Taipei"}
```

- `/api/*` 不接受 query string；重複的 Origin、Host、Authorization、Content-Length
  或 Content-Type 會被拒絕。Origin 須精確符合 `WEB_ORIGIN`；唯讀的
  `GET /api/access`、`GET /api/session` 可省略 Origin，有帶錯誤 Origin 仍會拒絕。
- POST／PATCH 需 `application/json`、正確的 `Content-Length`，不接受 Content-Encoding。
  body 最多 4,096 bytes、讀取上限 5 秒；拒絕重複 JSON key 與 NaN／Infinity 常數。
- `query` 是 1–512 字元的單一搜尋問題，另經查詢字元驗證；`top_k` 是整數 1–20，
  預設 5；`version` 是整數 0–20；`timezone` 最多 64 字元，預設 `Asia/Taipei`，須通過 IANA 時區驗證。
  未知欄位一律拒絕，不能由請求選擇模型、工具、上游網址或生成參數。
- BFF 加入當下 UTC 參考時間；回應 `context_used` 含實際參考日期與時區。
  型別見[前端 API 型別](../web/src/api.ts)及[私有對話契約](API.md)。

網站回應與下載共用[公開欄位清單](../web/src/search/public-fields.json)。
搜尋與復原回應可附 `result.search.data_version`，格式為 `data-` 加上 24 位小寫
十六進位字元。匯出時使用同一個資料版號。網站顯示整輪耗時 `result.timing_ms.total`，
單位為毫秒。分階段計時可從私有 API 或同意式 trace 取得。
排序降級原因統一以 `rerank_fallback` 表示，網站顯示「本輪使用一般搜尋順序」。

### 資料版號查回方式

先依回報的網站和接收時間縮小範圍，再從私有 release 紀錄取得該時段可能服務的
catalog manifest SHA-256 及採用的服務密鑰版本。在有權讀取對應 BFF 密鑰檔的
私有環境，以相同函式為各個候選 manifest 算出版號並比對。匹配後，以該份 release
紀錄查回 catalog 快照、API 和 BFF 的來源版本。相同密鑰及 catalog 的多個 release
會共用版號，仍需用時間和部署紀錄辨別。密鑰輪替後，舊版號需比對當時的密鑰版本。

```python
from pathlib import Path

from search.secrets import read_secret
from search.web.public_reply import data_version

print(data_version(manifest_sha256, read_secret(Path(service_key_file))))
```

將 `manifest_sha256` 與 `service_key_file` 設為該私有 release 的對應值。
HMAC-SHA-256 使用十六進位解碼後的服務密鑰，訊息為
`depositar-public-data-v1:` 接 manifest 的 ASCII 字元。取輸出的頭 24 個
十六進位字元。若沒有有效的 manifest 或密鑰，回應會省略資料版號。

release 驗收與候選評測從私有 loopback 閘道、BFF 容器或核准的容器內網請求
`/_depositar_operator/api/session`、`/_depositar_operator/api/turn` 及
`/_depositar_operator/api/overview`。公眾入口與獨立網站入口拒絕這些路徑。
API 版本與 catalog 也可由有服務密鑰的營運工具透過私有 `GET /v1/version` 核對。

瀏覽器會在採用成功回應前驗證 session、版本及畫面實際使用的結果欄位。
HTTP 200 與 TypeScript 型別宣告不能取代這項執行期檢查；格式錯誤的回應不提交
session 或版本，也不渲染損壞的結果。新增而未使用的回應欄位可保留，避免把
後端的相容擴充當作錯誤。這是前端的消費邊界，完整業務驗證仍由 API 負責。

## 暫存狀態與錯誤處理

[Sessions](../search/web/sessions.py)使用 RAM，不設聊天資料庫。預設為
30 分鐘絕對有效期、不因追問續期，最多 20 輪；每個 BFF process 最多 1,000 個 session。
啟用入口身分時，每個 owner 最多 2 個 session；匿名模式每個來源網段最多 20 個。狀態只含主題／時間／格式等條件
與最多一筆待澄清輸入。BFF 重啟會清空；前端對話及結果也只放在頁面記憶體，
不寫 localStorage／sessionStorage，重新整理便開始新搜尋。

瀏覽器的存取確認、搜尋訊息、session 版本、到期與重設統一由
[`useSearchSession`](../web/src/search/session.ts)管理；畫面負責呈現狀態及
對話訊息。到期會清除本次搜尋與參考時間；先前請求的延遲成功或
失敗都不再改寫搜尋狀態，也不觸發重送。

每輪帶上前次回傳的 `version`。同 session 的競爭請求或舊版本不能覆寫新狀態；
正常回應（包括拒絕或澄清）會前進版本，拒絕不污染既有條件。
503／上游失敗不提交條件或版本。新搜尋會刪除舊 session，到期狀態另由定期清理回收。

| HTTP／情況 | 客戶端處理 |
|---|---|
| `/api/access` 回 401 | 顯示「暫時無法確認使用狀態」，可按「重新確認」。 |
| 搜尋請求回 401、409、410 | 顯示搜尋已到期或狀態不同步，請開始新搜尋。 |
| 429 `busy` | 服務暫時無法接受這輪搜尋。依 `Retry-After` 加上有上限的隨機延遲後自動重試。私有搜尋使用新的 attempt，公眾入口會退回 busy 請求計入的額度。 |
| 其他 429 | session 容量、`session_busy`、頻率或額度限制；顯示原因，由使用者稍候再送出。 |
| 400／411／413／415／422 | 修正請求格式、長度、欄位或時區。 |
| 私有搜尋遇到網路中斷、沒有錯誤碼的 502 或 503 | 顯示重新連線狀態。核對原輪次及 attempt，已提交就取回結果，只有確認從未受理才在約 10 秒內啟動重送。首輪起採有上限的指數退避與隨機延遲。重送後使用正常的搜尋期限，再次失聯時仍核對原 attempt。若 BFF 回報處理中，超過重送期限仍會繼續唯讀核對。 |
| 503 `upstream_unavailable` | 保留既有搜尋條件，提供手動重試。 |
| 409 `attempt_capacity` | 本輪的 attempt 紀錄已滿。當次手動送出可用舊格式再送一次，既有 attempt 仍受防重複保護。 |
| 維護模式、額度或頻率限制 | 顯示錯誤，等候使用者處理。 |
| 重試結束或無法確認本輪 | 確認未提交時，可手動重試同一輪並建立新的 attempt。無法確認時須開始新搜尋。 |

[前端錯誤策略](../web/src/api.ts)在所有模式自動重送搜尋與 AI 摘要的 `busy`。
接近等待期限時，額外隨機延遲會縮短，為服務端指定的等待時間保留重試機會。
公眾入口依 HTTP 請求預留額度，因此網路中斷與 502／503 不會觸發公眾搜尋的自動重送。
支援重新連線的私有搜尋 POST 使用 `X-Search-Turn: v2:<version>:<attempt>`。
BFF 取得執行權時會原子記下 attempt。上游以 `busy` 拒絕執行時，BFF 在釋放仍持有的執行權時一併移除該次登記。其餘已執行或狀態不明的識別碼保存到提交、重設或到期。
若舊版 BFF 拒絕 v2 標頭，首次送出可改用舊格式；該請求後續只核對結果。
舊版回傳的 204 缺少從未受理的標頭，因此瀏覽器只提供手動重試。若 POST 使用舊格式，即使新版 BFF 的查核有從未受理的標頭，也保留實際送出的 attempt。查核會帶上目前與最近最多三個待確認的 attempt，在一次唯讀請求內查核，請求期限為 10 秒。舊版 BFF 拒絕候選清單時，瀏覽器退回共用 10 秒預算的逐一查核。
BFF 不排隊，只限制同時開著的上游請求，
由私有 API 的有上限隊伍決定順序；容量、身分鍵與重試上限見[搜尋容量](development/SEARCH_CAPACITY.md)。
BFF 上游請求總期限 125 秒、回應最多 256 KiB；Nginx 等待上游 130 秒，
瀏覽器請求期限 135 秒。縮短外層期限時，要考慮本輪完成狀態不確定的處理。

## 呈現、資源與維護

資料集文字以純文字呈現；連結只接受 `https://data.depositar.io/dataset/` 下的網址，
拒絕帳密與非預設 port。網站的 CSP 限定同源 script／connect、禁止嵌入，並設定
`no-store`、`nosniff`、`no-referrer` 與停用地理位置等權限；style 仍允許 inline。
Nginx 只接受靜態檔的 GET／HEAD，提供正確 MIME；缺檔回 404，其他方法回 405，
不將未知 `/api/` 路徑改送首頁，也不公開隱藏檔或靜態根目錄外的檔案。
[Nginx 設定](../deploy/config/web-nginx/website.conf)拒絕 `/v1/` 並限制請求大小；公眾頻率與額度由 APISIX 管理。
access log 只記 request ID、method、status 與耗時，不記 IP、輸入、URL arguments、
Authorization 或 session token。Uvicorn 不開 access log；新增記錄時須保留這個界線。

| 獨立前端服務 | GPU | CPU 上限 | RAM 上限 |
|---|---:|---:|---:|
| Django BFF | 0 | 1 核 | 512 MiB |
| 網站 Nginx 與 React 靜態檔 | 0 | 0.5 核 | 64 MiB |

這些是前端 Compose 容器上限；模型與檢索資源由後端 runtime 管理。網站不提供
任意 tool／SQL、PDF／CSV 內文問答或空間距離篩選。時間與格式條件在 OpenSearch
檢索候選前套用。私有 API 以 `filter_scope` 回報 `index_prefilter` 或 `none`。
未知 metadata 可能保留並標記；不能把空結果解讀為整個資料庫
沒有符合資料。條件及候選範圍見[私有 API 契約](API.md)。

修改網站後使用 `make search-web-ci` 檢查 HTTP 契約、後端、格式、建置與真實
Nginx／BFF／API browser 流程；預設執行全部網站套件。模型品質需另以實際模型評估，
fixture 的成功不能代替準確度。使用範圍與日期細節由[搜尋指南](guide/using-search.md)
說明，網站體驗提案另見[UX 設計](SEARCH_WEBSITE_UX.md)。
