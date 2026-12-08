# CI 操作與耗時排查

日常先執行直接涵蓋修改的檢查，合併前再確認該版本的必要 CI。
網站與核心政策分開檢查；快取只節省下載，不決定是否執行驗證。

Actions runner 固定使用 `ubuntu-24.04`，ShellCheck 使用固定 digest 的 0.10.0
容器。背景下載與中斷清理依賴 GNU `timeout` 的 process-group 行為；更換 runner
或 coreutils 供應者時，須完整驗證失敗、逾時與中斷案例，不能只延長 timeout。
產品映像內的 Python 與套件仍由各自的 image pin／lock 決定。

CI 的 Docker 建置用 BuildKit named context，將 Dockerfile 的官方基底映像對應
到 `mirror.gcr.io/library/` 上的相同 digest。Node、Python 探針和 ShellCheck
也以固定 digest 直接從公開鏡像取得。整合測試若需要沿用 Compose 與產品設定中的
映像名稱，由 GitHub 託管 runner 的 Docker Engine 優先向該鏡像拉取。Engine
在鏡像無法提供映像時會依相同 digest 向 Docker Hub 查詢。產品部署依照各自的
Dockerfile 與 Compose 設定取得映像。

`scripts/ci/registry.py` 對暫時性的 registry 錯誤最多重試三次。單批拉取
共用 180 秒上限，單次建置含重試共用 600 秒上限。排查時檢查日誌的映像名稱、
digest、來源與失敗階段。npm 快取只包含套件下載。若 registry 在 `python-images`
階段回傳 429，瀏覽器測試尚未開始。

`validate` 先以固定版本的 Gitleaks 掃描該 commit 的完整歷史，並驗證原始碼
打包，再平行執行核心 host、契約與 API 測試。契約分組執行 CI scope 與部署
candidate policy 的 Python 測試。這份暫存包不會上傳，交付 artifact 使用
[Source package](SOURCE_PACKAGE.md) workflow。

## 選擇檢查入口

| Gate | 用途與本機入口 |
|---|---|
| `validate` | 核心 Python、部署政策、來源封裝與 API；`make search-ci`。 |
| `core-host-contracts` | CI scope 與 deployment candidate policy；`bash scripts/search-ci.sh --phase host-contracts`。 |
| `private-website-oss-policy-common` | 網站共同檢查、fixture 映像建置與 intranet；`bash scripts/test-search-web.sh --suite oss-policy-common`。 |
| `private-website-oss-policy` | 其餘 Anubis runtime 類別；`bash scripts/test-search-web.sh --suite oss-policy-anubis`。 |
| `private-website-oss-policy-native` | `NativePublicGatewayTests`；`bash scripts/test-search-web.sh --suite oss-policy-native`。 |
| `private-website-oss-policy-runtime` | 其餘 policy 模組，涵蓋身分轉接、挑戰、第一跳預算、額度及本機 volume；`bash scripts/test-search-web.sh --suite oss-policy-runtime`。 |
| `private-website-oss-gateway` | 網站共同檢查與 gateway A 組；`bash scripts/test-search-web.sh --suite oss-gateway-a`。 |
| `private-website-oss-gateway-b` | 網站共同檢查與 gateway B 組；`bash scripts/test-search-web.sh --suite oss-gateway-b`。 |
| `private-website-browser` | 網站共同檢查、native gateway bootstrap 與真實 HTTP browser 流程；`bash scripts/test-search-web.sh --suite browser`。 |
| `private-website` | 彙整 policy 準備與三個 runtime 分組、gateway A／B 與 browser 的結果、scope、來源及 shard 識別。 |

`make search-web-ci` 執行完整網站流程，等同 `--suite all`；source package workflow
也使用完整流程。`--suite oss` 保留完整 OSS 流程，依序執行 intranet 與所有 OSS
runtime 案例。`--suite oss-policy` 和 `--suite oss-gateway` 分別依原順序執行完整
policy 或 gateway 案例。

Policy 的共同契約、Python、Ruff、npm、TypeScript／Vite、映像建置與
image-owned import 檢查由 `oss-policy-common` 執行一次。三個 runtime 分組在
準備成功後平行啟動，各自載入同一個 workflow run 的來源綁定映像。
在本機執行個別分組前，先跑 `oss-policy-common` 準備映像。
Gateway A／B 與 browser 各自執行原有的共同檢查。

Gateway 更新測試依 module 分為兩組。

- A：`antibot_gateway` 的兩個案例。
- B：`identity_gateway` 的兩個案例與 `updates` 的一個案例。

intranet 只由 `oss-policy-common` 執行。每組內的完整 module／class fixtures 依序啟動與清理，
平行只發生在不同 runner，不共用 Redis、session、額度、憑證或可寫資料。
完整本機入口保留原 module 順序；hosted 分組各執行一次保留的 runtime 案例。變更案例時須同步檢查
[partition test](../../tests/test_search_ci_scope.py)。

正式映像先執行不掛入原始碼的 import 檢查。HTTP 測試使用繼承相同 runtime
來源層的 `tests` target，僅額外安裝測試依賴；HTTPX 與 ASGI Lifespan 負責測試
請求及 startup／shutdown，不將測試 client 或其生命週期工具加入正式映像。

只有 PR 可以由 [changed-scope.py](../../scripts/ci/changed-scope.py)略過確定無關的
網站 suite。`main` push 與手動執行維持完整檢查；未知路徑、缺少 base、
來源不符或無法讀取 diff 時也完整執行。Core `validate` 始終執行。
不要手動修改 scope output 來讓失敗的 suite 顯示 skipped。

文件另有 `Documentation` workflow。它只在 `docs/guide/`、`docs/requirements.lock`、
`mkdocs.yml` 或文件 workflow 改動時做 MkDocs strict build；技術參考或程式變更
未觸發這個 workflow，是正常的路徑選取。文件編輯入口見[開發指南](../guide/development.md)。

## 先確認正在看哪個版本

PR CI checkout 是 GitHub 的整合 merge revision，與 PR head 不同；`main` CI
checkout 則是合併後的實際提交。重跑或新增提交後，先核對 run 的 event、head
與 attempt，再讀取該次 job log，避免用前一輪結果判斷新程式。

網站 job 的 `CI_SOURCE sha=... tree=...` 必須與當次 checkout 一致，準備 job、
六個 runtime 分流與彙整的來源必須相同。Policy workers 提供
`shard_id=anubis`／`native`／`runtime`，
gateway workers 提供 `shard_id=a`／`b`。
彙整不接受缺少、重複或互換的 shard。文件 workflow 使用 `DOCS_SOURCE`。
來源／結果不全、scope 不一致、任一 suite 失敗或 workflow 取消，都不能視為成功。

## 判斷時間花在哪裡

先區分等待 runner 的排隊時間、checkout／下載等環境準備，以及實際測試。
網站 script 的紀錄格式如下：

```text
CI_SUITE suite=oss-policy-common
CI_PHASE phase=intranet-entry-runtime seconds=... exit=...
CI_TOTAL seconds=... exit=...

CI_SUITE suite=oss-policy-anubis
CI_PHASE phase=public-entry-runtime seconds=... exit=...
CI_TOTAL seconds=... exit=...

CI_SUITE suite=browser
CI_PHASE phase=browser-image seconds=... exit=...
CI_PHASE phase=browser-image-wait seconds=... exit=...
CI_TOTAL seconds=... exit=...
```

`CI_SUITE` 標明驗證範圍；只記錄實際執行的 phases，不把未跑項目填零秒。
`CI_TOTAL` 是 script 的時間，不含 workflow checkout、cache 或 runner 準備。
先比相同 suite 的總時間，再找最長的前景 phase；平行 jobs 不相加當成使用者等待。

Python 3.12 以上的 host unittest 及固定 Python 3.13 測試映像使用
`--durations 25`，列出每次 invocation 最慢的至多25個案例。host 先輸出
`CI_TIMING` 的實際 Python 版本與支援情形；較舊的受支援 host 保留原命令。
映像 interpreter 版本依該次來源的 Dockerfile pin 確認，不更換執行環境。
案例 duration 包含個別 cleanup，不代表完整 class/module fixture 成本；
`shared_fixtures=unknown residual=unknown` 保留尚未拆分的時間。

核心 script 在成功邊界輸出 `host-unit`、`python-syntax`、`catalog-config`、
`api` 或 `host-contracts`。本機 `--phase host` 保留完整 host 測試，hosted
`--phase host-core` 與 `--phase host-contracts` 各執行其中一部分。
某階段失敗時沿用原退出與清理行為，
未完成的 phase 不補零或列為成功，從失敗 step 與最後完成的 marker 定位。
計時報告不改測試選取、順序、fixture、skip 或驗收結果。

Playwright image 缺少時會背景下載，與前景工作重疊。`browser-image` 記下載時間，
`browser-image-wait` 才是 browser 仍被下載阻塞的時間，兩者不能重複加總。
已有 pinned image 時下載 phase 為零；下載失敗或逾時仍會令 gate 失敗。
npm cache 只保存下載內容，仍執行 locked install、格式與建置檢查。

Browser 使用單一 worker，直接連到使用正常 image entrypoint 的隔離 Nginx。
首頁、assets 與 API 請求都經過正式網站設定；案例不重啟 gateway，也沒有額外控制通道。
並發資源載入案例核對靜態檔不會被共享代理 IP 誤擋，其他案例驗證 HTTP、MIME、
安全標頭、缺檔、路徑限制及 API 路由隔離。

公眾頻率、帳號與額度限制由 APISIX 負責，在 OSS runtime suite 使用實際入口驗證。
內層 Nginx 不重複以代理 IP 計數，避免所有使用者共用一個限流預算。

## 失敗時從哪裡查

| 現象 | 先查什麼 |
|---|---|
| Job 還沒開始 | Actions queue／runner 狀態，先分清排隊與測試耗時。 |
| Image 或依賴下載失敗 | 失敗 step、pin、checksum、cache 與 registry 連線；不要略過完整性核對。 |
| `python-images`／`web-image` 慢 | Docker build 的 cache miss 與變更輸入，避免把無關來源放大成整包重建。 |
| Unit 或契約失敗 | 第一個 traceback、失敗案例及該 phase exit code；先在相同來源重現最小範圍。 |
| OSS readiness／bootstrap 失敗 | 該次隔離 fixture 的狀態與啟動 log，不延長所有 timeout 掩蓋真正錯誤。 |
| Browser 429 或偶發互相影響 | 先辨識回應來自 BFF、私有 API 或公眾 APISIX，再查並發與 fixture 殘留；公眾限流由 OSS suite 驗證。 |
| 分流成功但彙整失敗 | 各組 SHA／tree、scope、suite outcome、policy／gateway shard 識別與取消狀態。 |
| 中斷後仍有背景工作 | 該次 image pull、process group 與 fixture cleanup；只清理已辨識的本輪資源。 |

只在確認為暫時的 runner／網路問題後重跑，保留原失敗與新 attempt，避免把重跑
成功當成問題已修正。若是確定的程式 race，修正實際競爭條件並保留相關回歸案例。

評估加速時，記錄比較的來源、suite、cache 狀況、wall time 與 phases，放在 PR／CI
中供 review。以 run 開始至必要 gates 完成計算等待時間，另列各 runner 的執行時間總和，
區分縮短回饋與增加的 runner 成本。優先處理關鍵路徑上的下載、重複建置或昂貴
fixture；不要為了更漂亮的秒數少跑案例、放寬資源／安全限制，或新增另一套 CI 管理工具。
