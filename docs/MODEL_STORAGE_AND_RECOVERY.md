# 模型、索引與復原素材

模型、catalog、私有設定與金鑰保存在 Git 外。日常準備與 catalog 重用見
[產品 CLI](development/PRODUCT_LIFECYCLE.md)及 [Catalog cache](development/CATALOG_CACHE.md)。

## 備份政策

測試站不另做備份。主機或儲存遺失時，從可信來源在新環境重建服務。
下表是各項工作的粗估時間，會隨下載速度、資料量及憑證簽發而變動。

| 資料 | 遺失時如何處理 | 所需時間 | 是否備份 |
|---|---|---|---|
| 程式碼 | 從 GitHub 取得部署用的已審核版本 | 數分鐘 | 否 |
| 模型 | 重新下載固定版本並驗證 digest | 數小時 | 否 |
| Catalog 與索引 | 從 depositar 公開來源重新同步，建立 metadata、索引與向量 | 數小時 | 否 |
| 設定與金鑰 | 按範本重寫設定、重新產生金鑰並重新簽發連線憑證 | 數小時 | 否 |
| 搜尋對話 | 對話僅保留 30 分鐘。遺失後由使用者開始新搜尋 | 即時 | 否 |
| 自願測試紀錄 | 遺失的紀錄不補回。新紀錄須重新取得同意 | 不適用 | 刻意不備份。最多保留七天，撤回時須刪除原件與匯出副本 |
| 額度與挑戰狀態 | 入口重建時從空白狀態開始 | 數分鐘（隨入口啟用） | 刻意不備份。補回過時的計數會讓剩餘額度不正確 |
| 評測證據與收據 | 取回已發布的去識別摘要，重跑評測與驗收以產生新證據和收據。已遺失的原件無法補回 | 數小時至數日 | 否 |

## 從零重建

全程使用同一個已審核來源版本及新建的私有 state，依序完成下列步驟。

1. 準備主機與 Docker。依[部署前置條件](guide/operations.md#先準備主機與設定)備妥運算與儲存。
2. 取得程式。依 [GitHub 的複製說明](https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository)取得 repository，選定已審核的部署版本。
3. 寫產品設定並準備站台金鑰及連線憑證。依[設定範本](guide/operations.md#先準備主機與設定)。
   有公眾入口時，依[入口憑證準備](guide/operations.md#first-native-public-entry)簽發憑證。
   辦公室入口另依 [VM 邊緣 HTTPS](guide/operations.md#office-edge-tls)準備 VM 和 origin 的憑證。
4. 下載並驗證模型。依[模型取得](#模型取得)下載固定版本，再依
   [部署指南](guide/operations.md#先準備主機與設定)做深度驗證。
5. 同步並建立 catalog。依[同步與候選索引](development/PRODUCT_LIFECYCLE.md#metadata-與候選索引)
   建立 metadata、索引與向量。
6. 建置應用映像。依[應用映像與推論](development/PRODUCT_LIFECYCLE.md#應用映像key-與推論)。
7. 啟動推論、release 與 gateway。依[首次啟用的分段操作](guide/operations.md#首次啟用私有網站)，
   先準備產品 API key，並在啟動 release 前建立 catalog 查詢權限。
   有公眾入口時，依[首次啟用公眾入口](guide/operations.md#first-native-public-entry)啟用全新入口。
8. 驗收。依[連線與試用](guide/operations.md#連線與試用)實際搜尋、追問並重設，
   有公眾入口時一併依[公眾入口驗證](guide/operations.md#first-native-public-entry)核對 HTTPS 與額度。
9. 恢復每日 refresh。依[排程安裝](development/DATA_FRESHNESS.md#安裝與停用)啟用，
   再按[排程驗證](development/DATA_FRESHNESS.md#驗證排程)確認。

## 何時重新評估

開始保存使用者帳號、付費紀錄、人工標註等無法重建的資料前，重新評估保存與復原需求。
若來源不再能重新取得，或重建耗時超出可接受的停機時間，也須重新評估。
院方備份服務可作為未來的備份目的地。

## 模型取得

原始碼不附帶模型權重。模型由下列上游提供，部署與再分發時分別遵守其授權及
使用條款；本專案程式碼的授權不會取代模型授權。

| 用途 | 上游來源 |
|---|---|
| Scope | [Mistral Ministral 3 8B Instruct 2512](https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512-GGUF) |
| Planner | [OpenAI gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b) |
| Embedding | [IBM granite-embedding-278m-multilingual](https://huggingface.co/ibm-granite/granite-embedding-278m-multilingual) |
| Reranker | [NVIDIA llama-nemotron-rerank-1b-v2 的固定版本](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443) |

Reranker 的固定版本同時提供 LICENSE 與 model card 中的 Llama 相關條款，使用前
須一起閱讀。下載與準備仍依程式中的固定 manifest、revision 及檔案雜湊驗證。

## 儲存分工

- 模型使用固定 manifest／blob digest，唯讀掛入對應服務。複製工具為
  `scripts/prepare_search_models.py`；先以 `--help` 確認參數，再選擇全新目的目錄。
- Metadata 快照、封存 bundle、索引／向量及操作收據各自保留來源身分。
  不能把模型快取、catalog cache 與 source checkout 混用同一目錄。
- OpenSearch 索引及向量放在 catalog 專用的 Docker local volume；metadata、模型、
  dictionary、配置與收據另存於私有路徑。索引資料獨立於 `state_root`。
- 真實 env、secrets 與安全設定以私有權限另存；不輸出完整 env 到 PR 或文件。

規劃容量時，同時計入模型原件及副本、metadata、索引、向量、失敗候選與交付包。
未來 PDF／CSV 內文索引需要另估原始檔、抽取文字及向量增長，不能沿用目前
metadata-only 的容量估計。

## 索引復原原則

索引遺失時，在新 catalog volume 依上述流程重建。接入 release 前，依
[產品 CLI](development/PRODUCT_LIFECYCLE.md#metadata-與候選索引)核對資料清單、文件內容與向量，
並依[查詢權限準備](development/PRODUCT_LIFECYCLE.md#應用映像key-與推論)核對索引投影及唯讀權限。

`package-product` 匯出來源、metadata、模型及映像素材。`restore-product` 核對素材
並還原來源，交接範圍見 [Product restore](development/PRODUCT_RESTORE.md)。索引、設定與憑證依前述步驟重建。
正式更新與切換由產品 CLI 管理，保留原 manifest、失敗紀錄及 active data 供核對。
