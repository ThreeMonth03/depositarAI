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
4. 建置應用映像。依[應用映像與推論](development/PRODUCT_LIFECYCLE.md#應用映像key-與推論)。
5. 依[模型取得](#模型取得)下載固定版本，並準備產品模型目錄。
6. 從[同步 catalog](guide/operations.md#first-catalog-sync)接續建立
   catalog，再用 `doctor --deep` 核對新環境和模型。
7. 在排定的窗口依[分段啟用服務](guide/operations.md#first-private-activation)
   啟動推論、release 與 gateway，並在啟動 release 前建立 catalog 查詢權限。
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
| Embedding | [Google EmbeddingGemma 2](https://huggingface.co/google/embeddinggemma-2) 與 [固定的文字版 Q8_0 GGUF](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/blob/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf) |
| Reranker | [NVIDIA llama-nemotron-rerank-1b-v2 的固定版本](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443) |

Reranker 的固定版本同時提供 LICENSE 與 model card 中的 Llama 相關條款，使用前
須一起閱讀。下載與準備仍依程式中的固定 manifest、revision 及檔案雜湊驗證。

### 取得 Ollama 模型檔

Scope 與 planner 使用 Ollama Registry 的 manifest 和 blob。Embedding 使用已存入本機
快取的固定文字版 GGUF。準備所有模型檔時可使用新的私有目錄，無需啟動 Ollama 或占用 GPU。

| 用途 | Ollama 模型 | 部署前核對 |
|---|---|---|
| Scope | `ministral-3:8b-instruct-2512-q4_K_M` | `fetch`、`copy` 和 `doctor --deep` |
| Planner | `gpt-oss:20b` | `fetch`、`copy` 和 `doctor --deep` |
| Embedding | `embeddinggemma-2:270m-q8-local` | 從本機 GGUF 匯入並執行 `doctor --deep` |

上游可以把 `gpt-oss:20b` 等 tag 改指另一份 manifest。這個 checkout 使用
`deploy/models/ollama/` 內的原始 manifest，並以程式中的 pin 核對其 SHA-256。
`fetch` 依 manifest 裡的摘要向官方 Ollama Registry 取得 config 及各層 blob，
逐檔核對大小及 SHA-256，並保留授權層。下載只透過 HTTPS 連線至 Registry 與
工具內固定允許的 Ollama blob CDN。上游 tag 移動時繼續使用目前的 pin。
變更 pin 前須重新驗證新模型的品質。

將 `embedding_gguf` 設為本機快取中的文字版 GGUF 絕對路徑。這個檔案的 SHA-256 為
`2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135`，
大小為 309,855,456 bytes。匯入會驗證大小和雜湊，並安裝固定的 config、
context 參數及新舊兩種 Ollama manifest 路徑需要的相同 manifest。

先設定 `ollama_download_root`、`api_model_root` 與 `embedding_model_root` 為各自的
絕對路徑。後兩者須與產品設定相符。`api_model_root` 必須尚未存在，且其父目錄
須為操作帳號擁有的 0700 私有目錄。首次準備時建立以下兩個獨立目錄，再依序執行：

```sh
install -d -m 0700 -- "$ollama_download_root" "$embedding_model_root"
python3 scripts/prepare_search_models.py fetch --destination "$ollama_download_root"
python3 scripts/prepare_search_models.py fetch --model-set embedding \
  --source "$embedding_gguf" \
  --destination "$embedding_model_root"
python3 scripts/prepare_search_models.py copy \
  --source "$ollama_download_root" --destination "$api_model_root"
python3 scripts/prepare_search_models.py verify --destination "$api_model_root"
```

下載中斷時，使用同一目錄重跑對應的 `fetch`。通過重新核對的 blob 會跳過，未完成
的 blob 會從頭下載。沿用手動準備的快取時，`blobs` 與 `manifests` 下的每層既有
目錄也要由操作者擁有，且使用 `0700`。`doctor` 通過的目錄可能仍不符合 `fetch`
寫入前的檢查。若回報 `model_destination_directory_unsafe`，核對這些目錄的權限；
若快取已被其他操作使用，先複製到新的私有目錄，再調整副本並重跑 `fetch`。
若目錄內已有摘要或大小不符的檔案，保留該目錄供診斷，改用新的私有目錄重試。
若官方 Registry 無法供應固定摘要或回傳的 blob 核對失敗，停止模型準備並保留錯誤資訊。

`copy` 將 scope 和 planner 的檔案複製到新的 API 快取，並建立 `verify` 所需的
`verified-models.json`。Embedding 的匯入目錄可直接使用。備妥下節的 reranker 後，
以 `python3 scripts/depositarai.py --config "$product_config" doctor --deep`
核對產品設定中的三個模型目錄。

評估 C1 時，將經核對的 C1 Q8_0 GGUF 匯入新建的 `0700` 快取目錄：

```sh
python3 scripts/prepare_search_models.py fetch --model-set embedding-c1 \
  --source "$c1_gguf" --destination "$c1_embedding_root"
```

先將來源設定的 `embedding_model_root` 指向這個目錄，再依
[model volume 準備流程](guide/operations.md#local-model-volume)執行 `sync-model-cache`。
用收據中的 `model_digests` 與 `model_volume` 建立獨立的目標設定。
C1 和原版使用相同的模型名稱、提示與 768 維向量，catalog 配方以 Ollama
manifest SHA-256 區分兩者。

### 取得 NVIDIA reranker

從表中的固定 Hugging Face revision 下載 `config.json`、`llama_bidirectional_model.py`、
`model.safetensors`、`special_tokens_map.json`、`tokenizer.json` 與 `tokenizer_config.json`。
放在新建的 `reranker_model_root`，保持原始檔名。核對上游 revision 的檔案資料，
並以 `doctor --deep` 核對產品 pin。`model.safetensors` 的大小為
2,471,649,792 bytes，SHA-256 為
`7d60ff24db62fe6a639c4c6f4aeac3a3b32ed20939ab72a0be4b019c2219e5e0`。
若續傳後的 SHA-256 不符，即使檔案大小正確，也應另存並重新完整下載。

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
