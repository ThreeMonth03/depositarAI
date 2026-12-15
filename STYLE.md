# 程式與文件維護規範

本規範以降低單人維護及交接成本為目的。機械式規則以根目錄 `ruff.toml`、
固定版本的工具及 CI 為準；責任邊界、命名與說明是否清楚，由 review 判斷。
修改時先讀附近程式，規範改善逐批進行，不順便重排無關檔案。

## 檔案與目錄命名

- 目錄負責 domain，檔名描述該目錄內的責任，不重複父目錄前綴。
  例如 `deployment/public_entry/profile.py`、`host.py`、`preflight.py`、`updates.py`。
- 測試目錄對應來源 domain，保留 discovery 使用的 `test_` 前綴，例如
  `tests/unit/deployment/public_entry/test_profile.py`；共用 fixtures 依用途命名。
- 保留工具規定的檔名，例如 `__init__.py`、`Dockerfile`、配對的
  `Dockerfile.dockerignore` 與依賴 lock。不要為縮短名稱破壞工具的尋找規則。
- 平面的 `scripts/` CLI 保留可直接辨識用途的名稱，例如 `prepare_search_models.py`；
  從命令列呼叫時仍須能辨認操作對象。改名時同步處理 imports、測試入口與來源封裝。

## Python

- 使用四個空白縮排、UTF-8 及 LF，字串使用雙引號。Ruff formatter 與 E501
  共同檢查79字元行寬；formatter 無法折行的註解與字串需人工整理。
  URL 等情況沿用 E501 內建例外，不新增整批忽略規則。
- 函式與變數使用 `snake_case`，類別使用 `CamelCase`，常數使用 `UPPER_CASE`。
  名稱應讓讀者辨識用途，不用註解彌補含糊命名。
- import 應能看出依賴來源，避免 wildcard import。跨責任邊界使用明確路徑；
  package initializer 保持輕量，不在 import 時讀秘密、啟動模型或操作 Docker。
  搬移模組時同步更新呼叫端並刪除舊入口，不保留舊路徑轉接或測試專用 alias。
- 同一個步驟保持緊湊；較長函式以一個空行分隔不同步驟。
  當判斷、驗證、狀態轉換能獨立理解與測試時，將它們從 IO orchestration 抽出。
  不為每個 helper 新增 class、檔案或泛用 utils。
- 型別優先補在 HTTP 契約、跨模組介面與重要狀態。舊型別寫法在相關修改時整理，
  不為形式一致而一次要求整個專案通過 strict type checking。

Python lint 使用 `search/api/requirements-test.lock` 固定的 Ruff 與 Vulture。
`ruff.toml` 啟用 `E4`、`E7`、`E9`、`F`、`E501`、bugbear（`B`）、McCabe（`C90`）與 `PIE`。
`B023` 檢查閉包對迴圈變數的使用，初次量測有 256 筆既有命中，需逐案確認，
因此暫緩並列為後續候選。新增規則須另提變更，說明實際收益。

`search/catalog/formats.py` 讀取 `parts.port` 以驗證 URL port，Ruff 只在此檔
略過 `B018`。下次調整 catalog 配方時，將這段驗證改成明確的檢查，
保留相同的 `ValueError` 行為，並移除這個例外。

先在 repository 外建立並啟用 Python virtual environment，安裝同一份 lock 中的
lint 工具；不會安裝 API 或模型依賴：

```sh
python3 -m venv /absolute/private/lint-env
. /absolute/private/lint-env/bin/activate
bash scripts/ci/python-lint.sh install
make lint
```

`make lint` 執行 Ruff check、formatter check、Vulture 與複雜度檢查，不改來源或
安裝套件。需要套用格式時執行 `make format`，再檢查 diff。此命令會略過
catalog 配方輸入，CI 仍檢查這些檔案。兩個命令沿用已啟用環境中的同一個 `python3`，不需 Docker。
CI 使用相同入口與根目錄設定；只掛載部分來源的網站與曆法檢查也須掛載 `ruff.toml`。

`search`、`scripts`、`tests`、`deploy/docker` 的所有函式強制通過 McCabe
複雜度 10（Ruff `C901`），新檔案不需登記即納入。超過時依責任拆分，例如把一段
可獨立說明的檢查或請求抽成函式，或改用依事件分派的小函式；不加 `noqa`、分數基準或
整批忽略規則，catalog 資料配方（`search/operations/catalog/backend.py` 的
`DATA_FILES`）也沒有例外。配方檔案改動任何位元組都會讓既有 catalog 不相容，
純結構拆分應隨同一次配方變更提交，避免額外重建。

未使用的 import 與區域變數由 Ruff 的 `F401`、`F841` 檢查。
`bash scripts/ci/python-unused.sh` 使用固定版本的 Vulture，阻擋信心為100的
未使用參數與無法執行的程式。標準函式庫要求保留的 override／callback 參數，
例外僅限腳本列出的個別檔案與名稱；新增例外時須說明對應介面，不能全域略過。
低信心結果可供人工整理，不能直接作為刪除依據。工具只看靜態名稱引用，
整個功能是否仍被產品使用，須另查入口、動態載入與部署來源。

CI 執行 100% 信心門檻的 Vulture 檢查。大規模移除程式碼後（例如 k3s 切換後
退役 Compose 部署程式，見 [#710](https://github.com/ThreeMonth03/depositarAI/issues/710)），
手動以 60% 信心門檻完整掃描 `search/` 與 `scripts/` 並逐筆審核。
2026-12-15 的掃描結果共 238 筆，其中 1 筆確認為未使用的程式碼。

## 註解與 docstring

程式名稱與結構描述做了什麼；註解補上原因、不變量或無法由型別表達的限制。
不替明顯的呼叫寫步驟旁白，也不寫對話、任務或 review 歷程。

重要公開介面使用 docstring，摘要用一句完整的動作說明；多行說明在摘要後空一行。
明顯易懂的函式可以省略，避免只為滿足形式而重複函式名稱。
必要時交代參數、回傳值、錯誤、單位、所有權、資料形狀及副作用。
參數需要逐項說明時使用 Sphinx 的 `:param name:`、`:return:`、`:rtype:` 欄位，
不在同一介面混用不同 docstring 格式。實作內的 `#` 註解解釋選擇與限制。

安全檢查的理由應留在對應程式附近。抽出共用驗證前，先確認不同呼叫端具有相同
信任邊界；保留拒絕條件、錯誤分類與失敗恢復契約。

## 文件

- 先說明讀者要完成的事情，再提供必要的背景與步驟。README 只保留產品介紹、
  使用範圍與閱讀入口；操作指南說明前置條件、指令、預期結果與故障處理。
- 產品手冊放在 `docs/guide/`，依使用、部署、架構與開發組織。
  其餘 API 細節、維運設定與設計背景由 [技術參考](docs/REFERENCE.md) 導覽。
- 架構文件描述現行元件責任、資料流與採用原因；未採用的提案留在 issue／PR。
  一項操作或介面只有一個主要說明位置，其他頁面提供連結。
- 測試結果、commit SHA、驗收清單與開發進度留在 PR／CI，產品指南不寫工作日誌。
  只在會影響讀者決策或操作時說明限制；不要把每項功能改寫成「哪些已驗證」。
- 文件只描述現行操作、契約與有用的設計取捨；退役入口與驗收歷程透過 Git 查閱。
  版本化量測 JSON 保留原始來源與比較條件，不把它們複製成另一份工作日誌。
- 保留 Markdown 與必要的中文內容。文件入口見 [docs/README.md](docs/README.md)，
  目錄與 package 邊界見 [repository layout](docs/development/REPOSITORY_LAYOUT.md)。

產品手冊使用 MkDocs 建置，來源只取 `docs/guide/`。
修改手冊時一併確認導覽、連結與本機預覽；編輯方式見開發指南。

## 網站

在 `web/` 執行 `npm run lint`，檢查產品源碼、測試、驗收腳本及根目錄的 JS／TS 設定。
`web/eslint.config.js` 採用 ESLint、typescript-eslint 與 React Hooks 的推薦規則。
產品的 TS／TSX 採用 `recommendedTypeChecked`，建置由 TypeScript 7 和 Vite 執行。
CI 在同一個網站 job 執行 `npm run format:check` 和 `npm run lint`，格式由 Prettier 檢查。
`web/tsconfig.json` 在產品 `src/` 啟用 `noUnusedLocals` 與 `noUnusedParameters`，
阻擋未使用的本機宣告與參數；仍被匯出的入口是否有用，須由呼叫端及 review 判斷。

## CI 檢查與基準

- Import Linter 執行 `.importlinter` 的兩條依賴契約。Ruff 搭配 reviewdog
  阻擋涵蓋 PR 或推送變更行的 import 排序診斷（`I`）。
- ShellCheck 檢查全樹受追蹤的 shell 腳本，Hadolint 檢查 Dockerfile，
  actionlint 檢查 GitHub Actions，yamllint 檢查部署 YAML 的語法與重複鍵。
  Helm 樣板沿用既有的 lint、render 與 kubeconform。
- 網站的 `npm run lint` 同時執行 ESLint 與 Knip。Knip 檢查未使用的 export
  與 type。ESLint 的 `web/eslint-suppressions.json` 記錄既有問題，
  CI 阻擋超過基準的診斷。修正後用 ESLint 的 `--prune-suppressions` 縮減基準。
- CI 檢查採唯讀模式。批次修正須排除 catalog 配方輸入，清單以
  `search/operations/catalog/backend.py` 為準。

## 提交與驗證

純格式、結構 refactor、行為修正分開提交。每批說明修改目的與已執行的驗證；
日常先跑受影響的測試，合併前完成必要完整檢查。`make search-ci` 對應核心 `validate`
gate；網站的 OSS／browser 分流及彙整另行確認，入口與選取規則以
[CI workflow](.github/workflows/ci.yml) 為準，不能用單一核心 gate 代替整套 CI。
測試應能抓到有意義的錯誤，保護行為、契約或證據，不固定無關段落的排版與複製份數。

新增產品 module 或搬檔時，須同時檢查來源 allowlist、Docker COPY 與 image import
驗證。GPU 實驗依推論、模型、檢索或效能改動決定，不把純格式與文件整理綁到全量重建。

可讀性與說明原則參考 [SOLVCON STYLE.md](https://github.com/solvcon/solvcon/blob/da2315ab2d37becd7d4f2124ae6f3857f0f508a2/STYLE.md)。
本專案的實際工具與驗證範圍以本檔、`ruff.toml` 及 CI 為準。
