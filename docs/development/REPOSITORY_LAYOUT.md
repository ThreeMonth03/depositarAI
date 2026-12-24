# 程式目錄與新增檔案規範

Repository 管理一套現行搜尋產品。`main` 是開發與交付基線；短期分支用於修改與
review，合併後不留長期分歧版本。舊程式與操作紀錄透過 Git 查閱，不另設封存程式區。

## 目錄用途

```text
depositarAI/
├── README.md                  產品範圍與閱讀入口
├── STYLE.md                   程式及文件寫法
├── Makefile                   測試、檢查、建映像與發行的指令
├── dependencies/              所有 Python 套件的版本與 lock
├── deploy/
│   ├── docker/                各服務 Dockerfile 與專屬 ignore
│   ├── k3s/                   站台的 Helm chart、GPU 與節點設定
│   ├── charts/                監控用的 Helm chart
│   ├── systemd/               主機上的排程：每日更新、撤下檢查、清除紀錄、心跳
│   ├── models/                模型來源、授權與 digest
│   ├── edge-tls/              辦公室 VM 與主機 HTTPS 代理設定
│   ├── config/                Nginx、OpenSearch 與公開入口的非私密設定
│   └── env/                   公開入口的設定範本
├── web/
│   ├── src/                   React 畫面、呈現元件及 HTTP client
│   │   └── search/            瀏覽器搜尋 session 與存取狀態
│   └── tests/                 Browser 行為與 HTTP 互動測試
├── src/depositarai/
│   ├── http_server/           Django／DRF 共用設定、ASGI 與 HTTP 支援
│   ├── api/
│   │   ├── conversation/      唯一搜尋 HTTP app、對話與條件狀態
│   │   ├── retrieval/         內部條件檢索、篩選、排序與型別
│   │   └── shared/            strict model、admission、設定與 worker IO
│   ├── website_backend/       CPU BFF、session 與私有 API client
│   ├── catalog/               封存資料、共用 embedding 與索引契約
│   │   └── build/             離線 metadata 正規化、封存及 builder CLI
│   ├── conditions/            搜尋條件：格式、日期、地點與請求時間，以及怎麼對上資料集
│   ├── quality/               離線品質計畫契約與回應核對，不操作服務
│   ├── trace/                 自願測試紀錄、私有保存與離線匯出
│   ├── scope.py               搜尋用途分類
│   ├── query_text.py          檢查並正規化查詢文字
│   ├── ollama.py              規劃、翻譯與摘要共用的模型
│   ├── model_policy.py        固定模型身分與 request 限額
│   ├── transport/             有界 HTTP transport
│   ├── serialization.py       純 strict JSON parsing
│   ├── site.py                讀取並檢查 site.json：CKAN 網站的網址、名稱和欄位對應
│   ├── private_files.py       檔案是否私有、讀取期間有沒有改變
│   ├── secrets.py             私有 service-key 檔案驗證與讀取
│   ├── reranker/              獨立重排服務
│   └── operations/
│       ├── cli.py             產品命令參數、dispatch 與安全診斷
│       ├── catalog/           索引寫入、投影與文件向量
│       ├── deployment/        站台的設定檔、憑證、公告與入口
│       │   ├── public_entry/  訪客驗證、配額與入口生命週期
│       │   ├── refresh/       每晚更新與每小時的資料集檢查
│       │   └── release/       發行：設定、事前檢查、Helm 與發行後的版本確認
│       ├── documents/         離線讀取 CSV 與 PDF
│       ├── evaluation/        用保存的回應評測搜尋
│       ├── metadata_sync/     公開來源、同步、快取與收據
│       ├── models/            下載與核對模型檔
│       └── shared/            私有 IO、有界 process 與 source identity
├── scripts/                   產品 CLI、CI 程式、主機工具及資料建置工具
│   ├── ci/                    可獨立執行的 CI helpers
│   ├── data/                  產生地圖、地名與社群圖片的工具
│   └── operations/            發行與主機上的排程工具
├── tests/                     測試；資料夾對應被測的套件或程式
│   └── integration/           以隔離容器執行的真實 OSS 案例
├── skills/                    給 Claude 與 Codex 查詢 catalog 的技能
├── .github/workflows/         CI、映像建置與掃描
└── docs/
    ├── guide/                 使用、部署、架構與開發指南
    ├── development/           CLI、維運及程式邊界參考
    └── REFERENCE.md           技術參考導覽
```

各 domain 的短導覽見 [depositarai](../../src/depositarai/README.md)、[API](../../src/depositarai/api/README.md)、
[catalog](../../src/depositarai/catalog/README.md)及 [operations](../../src/depositarai/operations/README.md)。
產品 CLI、辦公室 HTTPS 與開發前端的入口見[部署資產](../../deploy/README.md)。各服務的
映像配方、設定與維護入口見[部署元件對照表](../../deploy/README.md#deployment-components)。

## 新檔案放哪裡

| 內容 | 位置與要求 |
|---|---|
| 畫面與呈現元件 | `web/src/`；browser tests 放 `web/tests/` |
| 瀏覽器搜尋 session、訊息與存取狀態 | `web/src/search/session.ts`；不依賴呈現套件 |
| 瀏覽器 HTTP 型別、傳輸與錯誤分類 | `web/src/api/http.ts`、`web/src/api/errors.ts` |
| BFF session、caller identity 與私有 upstream client | `src/depositarai/website_backend/` |
| 自願測試紀錄契約、私有保存與離線維護 | `src/depositarai/trace/`；BFF 接點留在 `src/depositarai/website_backend/` |
| Django／DRF 設定、HTTP 生命週期與共用 view 支援 | `src/depositarai/http_server/`；不匯入搜尋或維運 domain |
| 對話與 HTTP 契約 | `src/depositarai/api/conversation/` |
| OpenSearch 條件檢索、RRF 與重排 | `src/depositarai/api/retrieval/`；純條件／時間規則放 `src/depositarai/conditions/` |
| 封存資料與共用 embedding 契約 | `src/depositarai/catalog/`；與操作主機的 catalog orchestration 分開 |
| 離線 metadata 正規化與 bundle 建置 | `src/depositarai/catalog/build/`；下載、TTL cache 與 diff 放 `src/depositarai/operations/metadata_sync/` |
| API 共用邊界 | `src/depositarai/api/shared/`；不讓 BFF／readiness 反向依賴 engine |
| 產品 CLI 參數、dispatch 與退出碼 | `src/depositarai/operations/cli.py`；`scripts/depositarai.py` 為薄執行入口 |
| 資料準備及部署政策 | 所屬 operations domain |
| 產品映像及 ignore | `deploy/docker/<service>/`，明確指定 repository-root build context |
| 產品非私密設定 | `deploy/config/` |
| 文件 | 操作／使用指南放 `docs/guide/`，詳細參考由 `docs/REFERENCE.md` 導覽 |
| 原始量測及操作收據 | Git 外的私有儲存；保留來源版本、資料及比較條件 |

目錄表達 domain，檔名表達責任，不重複父目錄前綴。測試目錄對應來源，保留
`test_`；`Dockerfile`、`__init__.py` 及 lock 等工具規定名稱也保留。
平面 CLI 檔名要能辨認操作對象。完整規則見 [STYLE.md](../../STYLE.md)。

## Import 與封裝

使用現行模組的明確 import，搬移時同步更新呼叫端並刪除舊路徑，不新增轉接包或
`sys.path` 猜測。Catalog 與 operations initializer 只放文件。其他既有小型靜態介面也不載入 app、讀 key、
啟動 Docker 或初始化模型。

App、operator 與 tests 的封裝邊界見 [共用模組](MODULE_BOUNDARIES.md)。
搬移 runtime 來源時，一起檢查 source inputs、Docker COPY／ignore、CLI、CI 及
image 內 import。Catalog 資料配方另做[相容性核對](CATALOG_CACHE.md)；
保持原始資料 provenance，不以刪除校驗或改寫收據來避免重建。

## 分支、交付與實驗

- `main` 維護現行版本；功能與修正使用短期分支，完成 review 及必要 CI 後合併。
- Runtime 以固定 commit／image identity 部署；Git push 不直接等於服務已切換。
- 真實模型實驗先固定問題、metadata 與主要假設，再比較解析、召回、排序、延遲
  及資源成本。Fixture 成功不代表模型品質；失敗與澄清也要納入分母。
- 可公開的檢查結果留在 PR／CI；原始量測與操作收據放在 Git 外的私有儲存。
  操作文件描述目前怎麼做，不堆疊逐輪驗收紀錄。

CI 入口與選取見 [CI scope](../guide/development.md#ci-scope)。發行與回退見
[部署與維護](../guide/operations/release.md#the-steps)。

## Git 外的資料

模型、索引、metadata 快照、私密 env、key、runtime journal 及原始執行結果
放在專用外部儲存，不加入 Git。設定範本可以提交；`.gitignore` 不能取代內容審查。
來源整理不隨意搬動 live data、mount 或 runtime 目錄。
