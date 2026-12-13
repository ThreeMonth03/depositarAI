# 部署資產

完整產品使用 [部署指南](../docs/guide/operations.md) 的 `scripts/depositarai.py`。
維護者提供一份 `product.json`，工具依 catalog、inference、release 和 gateway 的責任
產生 Compose；不用自行挑選或拼接 YAML。

辦公室 HTTPS 請依 [VM 邊緣設定](../docs/guide/operations.md#office-edge-tls)轉送到主機。
開發用 CPU 網站可依[網站設定](../docs/SEARCH_WEBSITE.md)執行 `scripts/search-web.sh`。

## 部署元件對照表

[`web/`](../web/) 是 React app，建置後由 `web-nginx` 提供靜態檔並代理網站 API。
[`search/web/`](../search/web/) 是 Django BFF，以 Compose 服務 `web` 執行，負責網站 API
與搜尋 session。

表中的產品設定以 [product.json 範本](env/product.example.json)為入口，產品 Compose 由
[composition.py](../search/operations/deployment/composition.py)依元件產生。開發用 CPU
網站使用 [search-web.sh](../scripts/search-web.sh)、[基礎 Compose](compose/compose.search-web.yaml)
與[環境範本](env/.env.search-web.example)，依用途加上同目錄的 overlays。

| 元件 | 映像配方 | Compose 與設定 | Python 維護入口 |
|---|---|---|---|
| Conversation API | [API Dockerfile](docker/api/Dockerfile)，預設 `production`，CI 使用 `tests` | 產生的產品 release Compose，API 環境設定見 [config.py](../search/api/shared/config.py) | [composition.py](../search/operations/deployment/composition.py) 產生，[release/controller.py](../search/operations/deployment/release/controller.py) 控制 |
| `web`（Django BFF） | [BFF Dockerfile](docker/web/Dockerfile) | 產生的產品 release Compose 或 [CPU 網站 Compose](compose/compose.search-web.yaml)，使用各自的產品或開發設定 | [composition.py](../search/operations/deployment/composition.py) 產生產品設定，[validate_search_web.py](../scripts/validate_search_web.py) 驗證開發 Compose |
| `web-nginx`（靜態檔與代理） | [Nginx Dockerfile](docker/web-nginx/Dockerfile)，包含 React app 建置 | 產生的產品 gateway Compose 或 [CPU 網站 Compose](compose/compose.search-web.yaml)，使用 [Nginx 設定](config/web-nginx/) | [composition.py](../search/operations/deployment/composition.py) 產生產品設定，[gateway/activation.py](../search/operations/deployment/gateway/activation.py) 啟用 |
| Reranker | [Reranker Dockerfile](docker/reranker/Dockerfile) | 產生的 inference Compose，模型由產品設定指定 | [composition.py](../search/operations/deployment/composition.py) 產生，[inference.py](../search/operations/deployment/inference.py) 控制 |
| Ollama 模型服務 | Compose 使用固定的上游映像 | 產生的 inference 與 release Compose，以及 [catalog Compose](compose/compose.catalog.yaml)，使用[模型 manifests](models/ollama/) | [composition.py](../search/operations/deployment/composition.py)、[catalog/backend.py](../search/operations/catalog/backend.py) |
| OpenSearch 與 CPU Ollama | [OpenSearch Dockerfile](docker/opensearch/Dockerfile) | [Catalog Compose](compose/compose.catalog.yaml)、[OpenSearch 設定](config/opensearch/) | [Catalog bootstrap](../scripts/bootstrap-catalog.sh) |
| 文件 extractor | [Extractor Dockerfile](docker/extractor/Dockerfile) | 單次容器工作，使用[記錄設定](docker/extractor/log4j2.xml)及工作參數 | [documents/extractor.py](../search/operations/documents/extractor.py) 建置及執行擷取 |
| 網站 session Redis | 固定的上游 Redis 映像 | Compose 與 Redis 設定由工具產生 | [session_store.py](../search/operations/deployment/session_store.py) 產生及控制 |
| 公開入口（APISIX、Anubis、配額 Redis） | 固定的上游映像 | 產生的入口 Compose、[設定範本](env/public-entry.example.json)與[入口設定](config/public-entry/) | [public_entry/profile.py](../search/operations/deployment/public_entry/profile.py) 和 [antibot.py](../search/operations/deployment/public_entry/antibot.py) 產生，[host.py](../search/operations/deployment/public_entry/host.py) 控制 |
| 辦公室 HTTPS 代理 | Compose 使用固定的上游映像 | [主機 Compose](edge-tls/native.compose.json)、[VM Compose](edge-tls/vm.compose.json)與[邊緣設定](edge-tls/) | [edge_tls_config.py](../search/operations/deployment/edge_tls_config.py) 產生設定，[edge_tls.py](../search/operations/deployment/edge_tls.py) 管理主機端 |

這些是同一產品的服務分工。API、網站、資料庫與模型分開配置資源及憑證；
搜尋只使用 Conversation API；條件檢索是它的內部模組。

## 檔案放置

- `docker/`：上述八種自建映像及各自的 build-context allowlist。
- `compose/compose.catalog.yaml`：產品 catalog 準備流程仍使用的索引配置。
- `compose/compose.search-web.yaml`：開發用 CPU 前端。
- `env/`：產品、公眾入口、catalog 與開發前端的非私密範本。
- `config/`：Nginx、OpenSearch 的設定。

產品 runtime 由工具產生，不另維護單輪 API 或 local／filtered 網站組合。
真實憑證、模型、索引與 runtime 資料保存在原始碼目錄之外。

## 容器映像弱點掃描

[Container image security](../.github/workflows/container-images.yml) 掃描 Linux amd64 的
產品映像。CI 使用實際建置的 runtime image ID 與部署設定中的上游 digest。完整 Trivy
JSON 附在各掃描工作，同一份結果也透過 SARIF 上傳 GitHub Code Scanning。

有修正版本的 HIGH 或 CRITICAL 發現會阻擋 CI。
[例外清單](../scripts/ci/container-allowlist.json) 逐一列出映像、套件類型、已安裝版本
及公告 ID。每組共用一項理由和 UTC 到期日期，例外於該日期結束時失效。
升級後請移除已解決的例外，並檢查新的固定 digest。

## 公開網站的中繼資料

公開入口把設定的 HTTPS authority 傳給 nginx。nginx 在服務首頁與
`/.well-known/security.txt` 時，用該 authority 取代來源檔內的
`depositarai.test`，讓 Open Graph 圖片網址及 security.txt 的 Canonical
與公開網址一致。更新安全聯絡資料時，也請檢查 `Expires` 日期。

公開入口直接把 `/robots.txt`、`/.well-known/security.txt` 與
`/social-preview.png` 交給網站 gateway。Anubis v1.28.1 與 v1.29.0 的
`SERVE_ROBOTS_TXT` 預設關閉，這三條路由也不執行 Anubis 驗證。請隨網站
映像更新重新產生公開入口路由。

若品牌圖示或名稱變更，安裝 librsvg 的 `rsvg-convert` 和 DejaVu Sans，
從 repository 根目錄執行 `python3 scripts/generate_social_preview.py`，
再提交重新產生的 `web/public/social-preview.png`。
