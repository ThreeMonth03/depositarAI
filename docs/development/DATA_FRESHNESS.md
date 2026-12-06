# 資料新鮮度與撤下

Release 使用的 catalog 是某次完整掃描的封存快照；重建並切換之前，它不會隨來源改變。
這份文件說明各層資料何時可能過期、如何判定新增、變更與消失，以及已知的撤下如何
不必重建 catalog 就生效。命令細節見[產品 CLI](PRODUCT_LIFECYCLE.md)。

## 各層多久更新

| 資料 | 更新方式 | 最長預期延遲 |
|---|---|---|
| Dataset／resource metadata | `sync` 匿名完整掃描兩次並一致後封存，再經 `stage-catalog` 與 release 上線；由操作者手動執行 | 不承諾，取決於重建頻率 |
| CSV 欄名、PDF 節錄 | 離線 `profile-resources`；原檔取得 cache 24 小時 | 同上；通過身分核對不代表原檔未變 |
| Metadata TTL cache | `cache_ttl_seconds`，0–3600 秒 | 只重用先前觀測，不代表重新查過來源 |
| 撤下清單（自動） | `check-visibility`，範例 timer 每小時一次 | 設定上限約 70 分鐘（見下） |
| 撤下清單（人工） | `withdraw-dataset` | 下一個搜尋請求 |

自動撤下的 70 分鐘是設定值相加：間隔 1 小時、最多 5 分鐘隨機延遲、單次最多 5 分鐘。
它不是實測值，也只在檢查實際執行時成立：部署占用 product lock 時該次會跳過，
來源故障時清單不變，兩者都會再延後一個間隔。來源不提供資料被移除的時間，所以即使
檢查抓到真實的撤下，也算不出實際延遲；要實測，需要在已知時間撤下一筆測試資料。

## 身分與分類

Dataset 以 CKAN UUID 為身分，名稱和網址只是屬性；`sync` 以 UUID 與正規化 document
digest 比對，改名仍是同一筆資料的修改。資源摘要以 resource ID 綁定，見
[資源摘要](RESOURCE_PROFILES.md)。時間覆蓋範圍保留來源的年、月或日精度，不補造缺失
端點；無法確認的條件標為 `unknown`，見 [API](../API.md)。觀測時間的語意（完整掃描、
離線、舊收據）見
[metadata 與候選索引](PRODUCT_LIFECYCLE.md#metadata-與候選索引)。

資源格式證據依來源分開保存。載入封存 bundle 時由已封存的 metadata 與資源摘要推導，
不下載或探測其他檔案；規則在 [formats.py](../../search/catalog/formats.py) 與
[predicates.py](../../search/planning/predicates.py)。兩者都屬於 catalog 資料配方，
修改規則須重建 catalog；reranker 映像不含它們，不會因此重啟 GPU 模型服務。

| 來源 | 取自 | 規則 |
|---|---|---|
| 宣告格式 | CKAN 資源的 `format` | 去掉開頭的點、轉大寫並合併別名（`JPG` 視為 `JPEG`、`SHAPEFILE` 視為 `SHP`）。只有單一明確代號才算；空白、清單、MIME、`CSV.GZ` 與 `DATA`、`OTHER`、`LINK`、`URL` 等泛稱都不算。 |
| 字面副檔名 | 資源 URL 路徑最後一段的檔名 | 不讀網域、查詢參數、片段或 MIME。轉成小寫，最多取三段，每段 1–16 個英數字；`monitoring.csv.gz` 同時有 `gz` 與 `csv.gz`。平台上傳檔一律採用其檔名，任何尾碼都算。外部連結只有最後一個尾碼在格式對照表（`EXTENSION_FORMATS`）中時才算可信檔名；`.php`、`.fcgi` 等伺服器程式、`d3.js` 之類的專案名稱、`/v1.2` 版本號與 `zenodo.1234567` 等編號都不算。DOI、handle、Wayback 的路徑，以及內嵌另一個 URL 的路徑，一律沒有可信檔名。 |
| 網頁連結 | URL 的網域與路徑 | 以固定的網域與路徑規則辨識影片、地圖瀏覽頁、故事地圖、儀表板、相簿、notebook、線上文件、社群貼文與資料集頁面。Google 地圖只認瀏覽路徑；「我的地圖」的 KML／KMZ 匯出、縮圖與圖磚是下載檔。雲端硬碟的檔案預覽、資料夾與其他網頁維持未知，不猜。 |
| 內容 | 已選取的[資源摘要](RESOURCE_PROFILES.md) | 固定版本的 extractor 已讀取內容並解析為 CSV 或 PDF。其他資源沒有內容證據。 |

一個資源的格式由各來源合併：宣告 `SHP` 而檔名是 `.zip` 時，兩種格式都成立。字面副檔名
只有在對照表中代表一種檔案格式時才算格式；`.aa` 這類分割檔、`.abc123` 等未知尾碼，以及
`csv.gz` 這類壓縮組合（與宣告的 `CSV.GZ` 相同）都不算。資源只要有一個來源給出明確格式，
或被辨識為網頁連結，就算已確認；每個資源都已確認時，資料集的格式資訊才算完整，也才能
判定「不含某格式」，規則見 [API](../API.md)。字面副檔名條件另外要求每個資源都有可信檔名
或屬於網頁連結。

宣告的涵蓋期間常與實際檔案不一致，上游不會修正，所以資源檔名中的年份另存為時間證據，
同樣在載入 bundle 時推導。抽取規則在 [bundle.py](../../search/catalog/bundle.py) 的
`file_years`，判定在 predicates.py，兩者都屬於 catalog 資料配方。只讀資源名稱，不讀
描述、網址或內容；只取前後不緊鄰英文字母或數字的四位數，範圍是 1950 到資料集最後修改
年份的下一年，所以 `v2023a`、`JPEG2000`、`20240320` 與規劃年 `2050` 都不算。範圍內的
編號無法和年份區分，不推算連續範圍。

檔名年份可能是出版或報告年份，所以不覆蓋宣告期間。投影以年為單位，把落在宣告期間外的
檔名年份存成索引欄位 `file_years_outside_coverage`：與宣告期間同一年的不算在外；只有
一端日期時只比那一端；日期缺漏或無效時為空。宣告期間證明時間條件不符時，只要其中有
一個年份落在查詢期間碰到的年份內，結果改為 `unknown`，否則仍是 `outside`。例如宣告
2023-03-20～26、檔名年份 2023–2025：查 2024 年為 `unknown`，查 2015 年仍是
`outside`。沒有開始日的查詢（「2018 年以前」）包含之前的所有年份，沒有結束日的查詢
包含之後的所有年份。宣告期間內的 `match` 照舊，檔名年份不會產生新的 `match`，沒有
宣告期間時仍是 `unknown`。文字與向量預篩用同一個年份區間條件排除，最終複核依同一規則。

| 狀態 | 判定 | 處理 |
|---|---|---|
| 新增 | 新快照有、基準沒有的 UUID | `sync` 回報 `added`；下次 release 才上線 |
| 變更 | 同一 UUID，正規化 digest 不同 | `changed`；同上 |
| 未出現 | 新快照或公開列表中沒有 | 只是候選，不推論已刪除或轉私有 |
| 已撤下 | 以 UUID 匿名查詢得到 404、403，或資料標為 deleted／private | 寫入撤下清單，立即生效 |
| 來源不可用 | 列表失敗、逾時、5xx 或內容不符 | 不改清單，只記錄本次結果 |
| 歷史快照 | 舊 catalog、TTL cache、離線快照 | 不能讓已撤下的資料重新出現 |

## 撤下清單

清單位於 `state_root/eligibility/withdrawn.json`，內容是固定格式的 JSON：每筆資料集
記錄證據（`not_found`、`private` 或 `manual`）與 UTC 觀測時間。同一份清單只有一種
位元組表示，因此檔案的 SHA-256 就是清單版本；每次變更另把整數 `version` 加一。

Release 以唯讀方式把 `eligibility/` 目錄掛進 conversation API，每個請求都讀取。

- 撤下的資料集在取回候選後、條件檢查與 rerank 之前移除，所以卡片、摘錄、
  AI 摘要都不會包含它。瀏覽器匯出只用已顯示的卡片產生，也不會包含它。
- AI 摘要請求若含撤下的資料集，回應 `unavailable`。網站 session 只保存最新一輪的
  資料集 ID 30 分鐘，供稍後請求摘要；撤下後這個請求同樣被拒絕。
- 目錄存在但沒有檔案，表示從未撤下任何資料。目錄不存在或檔案格式錯誤時，
  搜尋與摘要一律回 `unavailable`，`/v1/version` 回 503，不會改用舊清單。
- `/v1/version` 的 `eligibility` 回報 `version`、`sha256` 與 `count`；release
  驗收要求它與掛載的檔案一致。
- 清單屬於整個 state root，不屬於某個 catalog 或 release；換版、回退或重建都繼續
  套用。

清單不改 bundle 或 OpenSearch 索引，撤下的資料仍留在這兩處，直到下次 catalog 重建
才從快照消失；但只要還在清單上，就不會出現在結果中。Server 沒有結果 cache。
同意擷取的測試 trace 會保存當時結果的資料集 ID，屬私有證據，七天後清除，
見[搜尋 trace](SEARCH_TRACES.md)。

## 自動檢查

`check-visibility` 持有 product lock，依序：

1. 讀取現役與已 staged catalog 的資料集 UUID 與名稱。
2. 以一次 `package_list` 請求取得所有公開資料集名稱。
3. 名稱不在列表、也尚未撤下的資料集列為候選。候選超過 20 筆或 catalog 的 2%
   （取較大者）時，視為來源異常：不改清單，結束碼 1。
4. 對每個候選，以及每筆自動撤下的資料，用 `package_show` 依 UUID 查詢；每次最多
   100 次、總時限 120 秒，超出的留到下次。
5. 404、403、deleted 或 private 的候選寫入清單；自動撤下的資料再次觀察到公開時移出。
   其他回應（逾時、5xx、內容不符）都視為未知，維持原狀。
6. 有變更才以原子方式替換清單並寫一份 `check-visibility` 操作收據；每次結果另覆寫在
   `state_root/visibility-check.json`。

`package_list` 讀資料庫、`package_search` 讀搜尋索引，兩者筆數可能不同（撰寫時為
3,709 與 3,691），所以列表缺少某名稱只代表要查證，不直接撤下；改名的資料集查證後
仍公開，不會被撤下。來源不支援只回傳 ID 的 `package_search`，完整下載又太重，
不適合每小時執行。

Product lock 被占用時（例如部署進行中），該次回報 `skipped` 並以 0 結束，不等待。

## 人工撤下與恢復

```sh
python3 -I -S -B scripts/depositarai.py --config "$product_config" \
  withdraw-dataset --dataset-id DATASET_UUID
python3 -I -S -B scripts/depositarai.py --config "$product_config" \
  restore-dataset --dataset-id DATASET_UUID
```

- `withdraw-dataset` 只接受現役或已 staged catalog 中的 UUID，例如處理撤下請求。
  人工項目不會被自動檢查移出；原本是自動項目時，改為人工項目。
- `restore-dataset` 移除任何項目。來源仍不公開時，下次自動檢查會再撤下。
- 格式錯誤、不在 catalog、已人工撤下或不在清單時直接拒絕，不寫收據、不改清單。

## 安裝排程

範例在 `deploy/systemd/depositarai-visibility-check.{service,timer}.example`，
使用固定的 operator source 與私有設定路徑，與[前端監測](FRONTEND_MONITORING.md)
相同方式安裝成 user timer：

```sh
install -d -m 700 "$HOME/.config/systemd/user"
for unit in service timer; do
  install -m 600 \
    "/absolute/pinned/operator-source/deploy/systemd/depositarai-visibility-check.$unit.example" \
    "$HOME/.config/systemd/user/depositarai-visibility-check.$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now depositarai-visibility-check.timer
```

複製後把範例中的 `/absolute/...` 改成實際路徑。停止排程用
`systemctl --user disable --now depositarai-visibility-check.timer`；已撤下的資料
仍維持撤下，需要時以 `restore-dataset` 個別恢復。

## 觀測與故障

`status` 的 `withdrawals.list` 是目前清單的 `version`、`sha256` 與 `count`，
`withdrawals.last_check` 是最近一次檢查的結果、時間與筆數。

| 結果 | 意義與處理 |
|---|---|
| `checked` | 正常完成；`unknown` 大於 0 表示有查證沒有得到確定答案，下次重試 |
| `anomaly` | 缺漏過多，未改清單；先確認來源是否故障或大量改名 |
| `skipped` | Product lock 被占用，本次未執行 |
| `withdrawal_source_unavailable` | 公開列表無法取得或不完整；清單不變 |
| `withdrawal_catalog_unavailable` | 找不到現役或已 staged 的 catalog |
| `withdrawal_dataset_invalid`／`withdrawal_dataset_unknown` | 人工撤下的 UUID 格式錯誤或不在 catalog |
| `withdrawal_already_manual`／`withdrawal_not_listed` | 重複的人工撤下，或恢復不在清單上的資料 |

清單檔案損壞時，搜尋立即回 `unavailable`，`status` 的 `withdrawals.list` 顯示
`invalid`，撤下與檢查命令也拒絕執行。工具不會自動修復，以免把撤下的資料放回結果：
先保留損壞的檔案供查核，依操作收據與 `visibility-check.json` 確認應有的內容，再用
`search.eligibility.encode` 產生正確格式、權限 0600 的檔案替換。

## 不在範圍內

- 已送到瀏覽器的內容和使用者已下載的匯出檔。
- 撤下以外的上游修改（標題、描述、資源）：要等下次 `sync` 與 release。
- 即時偵測：自動檢查只能縮短延遲，不能保證立即得知上游變更。
