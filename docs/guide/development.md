# 開發與文件

從 repository 根目錄執行以下命令。修改前先確認責任所在，完成小範圍檢查後，
再跑受影響的完整 gate；不需要為每次文字或結構整理重新啟動模型。

## 要改什麼，從哪裡找

| 修改內容 | 主要來源 | 對應測試 |
|---|---|---|
| 搜尋頁面、呈現與文案 | `web/src/main.tsx`、結果與進度元件 | `web/tests/` 的 Playwright 案例 |
| 瀏覽器存取確認、搜尋 session 與錯誤恢復 | `web/src/search/session.ts` | `web/tests/` 的 Playwright 案例 |
| BFF session、身分與私有 API client | `search/web/` | `search/tests/` 的 BFF 案例 |
| Django／DRF 設定、非同步 HTTP 與服務生命週期 | `search/http/` | `search/tests/test_http_application.py` |
| 多輪搜尋、時間與曆法 | `search/api/conversation/`、`search/planning/` | `search/tests/` 的對話案例 |
| OpenSearch 條件檢索、Haystack RRF 與重排 | `search/api/retrieval/` | `search/tests/` 的 retrieval 案例 |
| 離線品質計畫契約與回應核對 | `search/quality/` | `tests/unit/quality/` |
| API 共用設定、admission 與 worker 邊界 | `search/api/shared/` | `search/tests/` 的 API／worker 案例 |
| 離線 metadata 正規化與 bundle 建置 | `search/catalog/build/` | `search/tests/` 的 bundle 案例 |
| 封存資料與共用 embedding 契約 | `search/catalog/` | `search/tests/` 的 catalog 案例 |
| 產品 CLI、參數與退出碼 | `search/operations/cli.py` | `tests/unit/operations/` 的 CLI 案例 |
| Metadata、catalog 與部署操作 | `search/operations/` | `tests/unit/{operations,catalog,deployment}/` |
| Compose、映像與版本化設定範本 | `deploy/` | `tests/unit/deployment/`、`tests/integration/` |
| 開發及維護人員閱讀的指南 | `docs/guide/` | 下方 MkDocs strict build |

`scripts/depositarai.py` 是產品命令入口；參數解析、dispatch、診斷與退出碼由
`search.operations.cli` 負責。CLI 測試直接匯入這個模組。
命令選定後才載入對應 domain；`--help` 不載入產品配置或部署控制器。
配置、資料準備與部署政策放在所屬 operations domain。

Metadata builder 以 `python3 -m search.catalog.build` 執行，從既有快照建立封存資料；
正規化、snapshot IO、檔案發佈與來源身分各有明確 owner。下載、TTL cache 與差異報告
留在 `search/operations/metadata/`，封存資料 reader 留在 `search/catalog/bundle.py`。

前端的 `useSearchSession` 集中管理存取確認、session 版本、搜尋訊息、到期與重設。
`main.tsx` 負責搜尋畫面及訊息呈現；HTTP 型別、傳輸與錯誤分類留在
`web/src/api.ts`。修改互動時沿用這些分工，不在元件中另存一份 session 狀態。

Runtime 請求不匯入操作控制器；純 HTTP／JSON 等共用模組不依賴
app、模型或部署控制器。`__init__.py` 只放文件，不讀秘密或啟動服務。
搬移時更新所有呼叫端並刪除舊入口，不新增舊路徑相容包。

HTTP view 使用 Django REST Framework，透過 ADRF 呼叫非同步服務；共用 HTTP
設定放在 `search/http/`。沿用既有 Pydantic 契約，不以 DRF Serializer 另維護
一套相同的輸入規則。入口服務驗證公眾訪客，搜尋 session 留在 BFF；目前
不需要 Django 的帳號資料表、ORM 或資料庫 migration。

## 修改與檢查

先跑能直接涵蓋修改的測試。例如調整 import 邊界時，可以使用不啟動服務的檢查：

```sh
python3 -B -m unittest tests.unit.deployment.test_product_module_boundaries -v
```

Python 使用四個空白、雙引號與 Ruff 的 79 字元行寬。需要 formatter 時只格式化本次
修改的檔案；Ruff 版本以 `search/api/requirements-test.lock` 為準。已有對應依賴的
開發環境可直接執行 `ruff check` 與 `ruff format --check`；完整 gate 使用固定依賴。

Ruff 會檢查未使用的 import 與區域變數。另以 Vulture 檢查高信心的未使用參數
與無法執行的程式；已有 test lock 依賴的環境可執行
`bash scripts/ci/python-unused.sh`，完整 CI 也會執行。工具無法判斷所有跨模組入口、
動態註冊或僅被測試引用的功能。刪除整個模組前，仍須查明產品呼叫端、CLI、
Docker 與操作文件，不能只憑靜態掃描結果自動刪除。

網站的本機格式與建置檢查使用 Node24：

```sh
cd web
npm ci --ignore-scripts --no-audit --no-fund
npm run format:check
npm run lint
npm run build
cd ..
```

需要完整範圍時，在已備好 Docker／Compose 的環境執行：

```sh
make search-ci
make search-web-ci
```

`search-ci` 包含核心 Python、部署政策、來源封裝及 API 檢查；`search-web-ci` 包含
網站 build、真實 OSS 與 Nginx／BFF／API browser 流程。兩者用途不同，不能互相
替代。對話、日期與曆法回歸也在這兩條產品流程內，不需另一個研究環境。
隔離測試不等於產品服務已部署。

需要以少量真實查詢測試已審查的後端候選時，可使用
[共用現役後端的私有開發流程](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SHARED_BACKEND.md)。
候選保有獨立 CPU API/BFF，重用既有唯讀 index 與已駐留模型，不切換公眾入口。
這需要現役版本的凍結來源與完整部署證據；一般程式或文件修改仍先跑離線檢查。

新增或搬移 runtime 模組時，一起核對 source inputs、Docker COPY、專屬 ignore
與 image-owned import；host operator 與 test helpers 不應因此擴張線上映像。
更改 catalog 的資料格式、投影或向量 recipe，則另評估舊資料是否仍可重用。
Builder 來源及 package 邊界也納入 manifest 與資料配方；改動這些輸入時，即使
搜尋文件內容相同，仍須準備新 catalog，重新匯入並建立向量。

## CI 範圍判斷

核心 CPU gate 每次都完整執行。只有 pull request 中，`scripts/ci/changed-scope.py`
才能略過網站的專項步驟（各 website job 與彙總 job 仍會執行並回報）。僅文件、
`README.md`，或下列核心測試檔，在整個 PR 沒有其他變動時可略過。

- `tests/test_complexity.py`
- `tests/unit/deployment/test_python_lint_gate.py`
- `tests/unit/deployment/test_product_module_boundaries.py`

前兩個檔案由 lint job 執行，第三個由核心 host 測試執行。
`release/test_host` 會經由 `gateway.test_activation` 被網站 runner import，因此
不在名單內。新增名單項目前，先確認網站 runner、Dockerfile 與 production 程式都
沒有引用該檔，並使用精確路徑，不用目錄或 glob。

測試檔必須是既有一般檔案（mode `100644`）的內容修改，且新舊 mode 相同。新增、刪除、
搬移、mode 或型別變更、符號連結、空 diff、非 pull request、SHA 缺漏或不符、
無法解析的 diff 與任何未知路徑，都維持完整執行。
修改這個分類器本身會觸發完整 workflow，所以節省時間要由之後真正只改 fixture 的
PR 量測。

### 依賴漏洞更新

Dependabot 只開**安全更新**：套件有已知漏洞、而且已有修正版時，才自動開 PR 升級。
它目前讀得到 `web/package-lock.json`（npm）和 workflow 裡的 GitHub Actions；
Python 的 `.lock` 檔含雜湊，它不解析；容器映像也沒有 Dependabot 公告。這兩類改由下面的
Trivy 映像掃描涵蓋，修正時手動更新 lock 或映像 digest。

版本更新維持關閉：7 個 lock 檔加十多個映像會每週產生大量 PR，每個都要完整 CI
與審查，多半只換小版本。Dependabot 的 PR 怎麼處理，見 [AGENTS.md](https://github.com/ThreeMonth03/depositarAI/blob/main/AGENTS.md)；
追蹤 Issue 是 [#811](https://github.com/ThreeMonth03/depositarAI/issues/811)。

### 容器映像掃描

PR 的 Trivy workflow 比較 GitHub 合併預覽與 PR base。只建置或掃描輸入有變動的映像，
包括 Dockerfile、有效的 Docker build context、依賴 lock 或部署 chart 中各映像的 digest。
例如，修改打包進網站的前端資產會重建 `web-nginx`，只改網站測試或手冊則無需建置映像。
如果改動掃描 workflow、掃描工具、分類規則或例外檔，或無法取得可信的差異，則掃描所有
映像。

推送到 `main`、每晚 05:31 UTC 與手動執行都掃描完整的 14 個映像，以持續偵測新公告。
同一儲存庫的 PR 會為略過的 Trivy 分類上傳空的 SARIF，沿用原有的分類 ID，包括
reranker 的分片。這些空報告只代表 PR 略過建置或掃描。每次完整掃描會發布實際結果。
[GitHub SARIF 分類說明](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file#uploading-more-than-one-sarif-file-for-a-commit)

Extractor 在建置的下載階段重試 Maven 的連線錯誤與內容校驗失敗。每個 JAR 必須符合
Dockerfile 中固定的 SHA-256 才能進入 classpath。編譯與執行階段的建置指令維持離線。

<a id="preview-handbook"></a>

## 編輯與預覽手冊

這個手冊使用 MkDocs，來源僅限 `docs/guide/`。先建立獨立環境並安裝固定依賴：

```sh
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install --require-hashes -r docs/requirements.lock
.venv-docs/bin/python -m mkdocs serve
```

在瀏覽器開啟命令顯示的本機預覽網址。修改 Markdown 後會自動重新載入。
若透過 SSH 開發，請轉送遠端8000埠，保持預覽服務只綁定 loopback。

完成後做嚴格建置，確認頁面、設定及連結沒有警告：

```sh
.venv-docs/bin/python -m mkdocs build --strict
```

輸出位於 `site/`，與 `.venv-docs/` 一樣不提交。預覽與建置不會發布網站。
新增頁面時同步調整 `mkdocs.yml` 導覽；頁間使用 guide 內的相對連結，避免依賴
私有 checkout 路徑或 repo 外檔案。

## 文件寫給誰

手冊先說明讀者要做的事、必要條件與下一步。操作頁給可執行指令與失敗處理，
架構頁解釋責任與取捨；不要把任務進度、測試統計或版本驗收流水帳放進正文。
技術契約與內部 runbooks 由 `docs/REFERENCE.md` 導覽；退役操作與開發歷程透過 Git 查閱。
原始量測、模型實驗結果及操作收據放在 Git 外的私有儲存；測試使用可公開的合成 fixture。
真實設定、key、模型與索引不提交到 Git，也不放進文件輸出。

產品部署請看[部署與維護](operations.md)，系統分工請看[架構概覽](architecture.md)，
使用者操作請看[搜尋資料](using-search.md)。
