# Catalog 建置與續跑

`build-vectors` 在候選 slot 建立實體索引
`depositar-catalog.<bundle-id>`。固定的字典、文字分析器、條件 mapping 和
768 維向量設定由 catalog 配方封存。建置器保留有序 UTF-16 切片，使用 slot
內部的 CPU Ollama 0.40.21 與 EmbeddingGemma 2 文字版 Q8_0 計算缺少的
向量，再以 dataset ID 寫入完整文件。文件使用
`title: {title} | text: {content}`，無標題時填 `none`。API 查詢使用
`task: search result | query: {query}`。配方記錄模型、manifest、維度、提示
格式與映像。只有相容配方、相同標題及相同順序的片段可沿用向量。

`--max-passes` 每輪預算最多新增 256 筆文件，預設 16 輪。
`--wall-seconds` 限制該次建置時間，預設 7200 秒。保持相同候選、來源和設定，
以同一命令接續一次 `checkpoint` 或中斷的建置：

```sh
python3 scripts/depositarai.py --config "$product_config" build-vectors
```

`vectors-complete` 表示全索引回讀通過，收據綁定 bundle、配方、執行中的
服務、文件清冊和向量摘要。檢查 `reused_documents + computed_documents
== document_count`，再以 `prepare-query` 獨立核對投影和查詢權限。

舊索引的收據仍可核對。回滾時恢復窗口內保留的舊 slot，窗口關閉後由
既有的 `stop-catalog` 和 retirement 流程處理。

## 在隔離環境比對同一份 bundle

使用相同快照、資源摘要和 profile 選項。在隔離環境先建置舊版，再以同一
設定建置重用版，讓新 slot 可讀取舊 `prepare-query` 完成的 `vector-cache`
和封存收據。空快取版使用獨立 state 與資源識別。保留三份完整收據及
bundle，核對 bundle 和 manifest 雜湊相同。

```sh
catalog_cli() (
  cd "$1" && shift
  python3 scripts/depositarai.py --config "$@"
)
catalog_cli "$OLD_SOURCE" "$WARM_CONFIG" stage-catalog --snapshot "$SNAPSHOT"
catalog_cli "$OLD_SOURCE" "$WARM_CONFIG" prepare-query
catalog_cli "$NEW_SOURCE" "$WARM_CONFIG" stage-catalog --snapshot "$SNAPSHOT"
catalog_cli "$NEW_SOURCE" "$WARM_CONFIG" prepare-query
catalog_cli "$NEW_SOURCE" "$COLD_CONFIG" stage-catalog --snapshot "$SNAPSHOT"
catalog_cli "$NEW_SOURCE" "$COLD_CONFIG" prepare-query
```

任一新版回報 `checkpoint` 時，先以同一設定續跑 `build-vectors` 到
`vectors-complete`，再執行 `prepare-query`。兩個新版都應有
`query-ready`，且重用版的 `reused_documents` 大於零，空快取版全部為 computed。

```sh
python3 -m scripts.ci.catalog-parity "$PARITY_SETTINGS" "$BUNDLE" "$MANIFEST_SHA256"
```

`PARITY_SETTINGS` 使用私有 JSON，包含 `old`、`reused`、`fresh`。
每組提供各隔離 OpenSearch 的 `peer`、`index`、`ca_file` 和
`password_file`。此重用比較需固定三組的 embedding 映像和模型雜湊。
預期回報 `parity-passed`、文件數、cache-hit 數及向量元素最大差值。

## 開發集、資源量測與測試站

在兩個隔離入口用 #499 的私有開發集工具各跑一次。替每個入口選用
該次部署的私有連線設定，參數使用同一份開發題組、判讀檔和基線。

```sh
python3 "$SCORER/run_dev_pilot.py" --live --questions "$DEV_QUESTIONS" \
  --expected-revision "$REVISION" \
  --expected-catalog-manifest-sha256 "$MANIFEST_SHA256" --output "$CAPTURE"
python3 "$SCORER/evaluate_dev.py" --questions "$DEV_QUESTIONS" \
  --qrels "$DEV_QRELS" --reuse-baselines "$BM25" "$E5" \
  --product-capture "$DEV_QUESTIONS" "$CAPTURE" --output "$SCORES"
```

比較兩份逐題成績，整體 nDCG@10 與 anchor hit rate 均須維持。
核對撤下資料集與已證實不符條件的命中，並說明所有退步題。
保留集由協調者按 #499 的封存流程執行一次。

在相同硬體、封存輸入、映像及冷暖條件下，分別量測舊版與新版的空快取
及 cache-hit 建置。將 `gnu_time` 設為 GNU time 的執行檔路徑。各次保留
`stage-catalog` JSON 與時間報告。建置結束
後，在 cgroup v2 的每個 catalog 容器採集記憶體峰值，等待就緒後採集
閒置值。舊版另記錄額外的建置服務。

```sh
"$gnu_time" -v -o "$TIME_REPORT" python3 scripts/depositarai.py \
  --config "$CONFIG" stage-catalog --snapshot "$SNAPSHOT" > "$BUILD_REPORT"
docker exec "$CONTAINER_ID" cat /sys/fs/cgroup/memory.peak
docker exec "$CONTAINER_ID" cat /sys/fs/cgroup/memory.current
```

若需續跑，也對各次 `build-vectors` 計時並將時間相加。收據記錄每次的
wall time、操作者 RSS 峰值以及每個服務的 peak／idle bytes。
用 build JSON 的 bundle、配方、模型及 cache-hit／computed 數綁定各次量測。

驗收通過後，由協調者依[跨模型停機流程](../guide/operations.md#embedding-model-cutover)
完成測試站切換。在目標 checkout 以獨立 state 的目標設定執行 `prepare-query`、
`build-images` 和 `prepare-secrets`，再用 `status` 與 `doctor --deep` 核對準備結果。
保留 `prepare-query` 的 `query-ready` 收據及切換寫入的 `active.json`。
在辦公室入口用瀏覽器搜尋，記錄該次請求與新版 slot 的繫結，再執行：

```sh
python3 scripts/depositarai.py --config "$TEST_CONFIG" status
python3 scripts/depositarai.py --config "$TEST_CONFIG" doctor --deep
```

預期 `status` 顯示新版 release 及 catalog，`doctor` 沒有 blocked 檢查。
