# 資料新鮮度與撤下

Release 使用的 catalog 是某次完整掃描的封存快照；重建並切換之前，它不會隨來源改變。
這份文件說明各層資料何時可能過期、如何判定新增、變更與消失、每日排程如何換上新的
catalog，以及已知的撤下如何不必重建 catalog 就生效。命令細節見
[產品 CLI](PRODUCT_LIFECYCLE.md)。

## 各層多久更新

| 資料 | 更新方式 | 最長預期延遲 |
|---|---|---|
| Dataset／resource metadata | [k3s 每日更新](../guide/operations/nightly-refresh.md) | 新版本切換後可查詢 |
| CSV 欄名、PDF 節錄 | 離線 `profile-resources` 擷取。每日同步沿用現役 catalog 內符合來源身分的摘要 | 新摘要須在離線擷取後隨 catalog 上線。每日同步依來源 metadata 核對身分 |
| Metadata TTL cache | `sync --cache-ttl-seconds`，最長七天，預設不重用 | 只重用先前觀測，不代表重新查過來源 |
| Withdrawal list (automatic) | The k3s visibility timer runs hourly | About one hour plus the check and kubelet projection delay |
| Withdrawal list (manual) | The k3s operator patches the shared ConfigMap | After kubelet projects the new data |

## 身分與分類

Dataset 以 CKAN UUID 為身分，名稱和網址只是屬性；`sync` 以 UUID 與正規化 document
digest 比對，改名仍是同一筆資料的修改。資源摘要以 resource ID 綁定，見
[資源摘要](RESOURCE_PROFILES.md)。時間覆蓋範圍保留來源的年、月或日精度，不補造缺失
端點；無法確認的條件標為 `unknown`，見 [API](../API.md)。觀測時間的語意（完整掃描、
離線、舊收據）見
[metadata 與候選索引](PRODUCT_LIFECYCLE.md#metadata-與候選索引)。

資源格式證據依來源分開保存。載入封存 bundle 時由已封存的 metadata 與資源摘要推導，
不下載或探測其他檔案；規則在 [formats.py](../../src/depositarai/catalog/formats.py) 與
[predicates.py](../../src/depositarai/planning/predicates.py)。兩者都屬於 catalog 資料配方，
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
同樣在載入 bundle 時推導。抽取規則在 [bundle.py](../../src/depositarai/catalog/bundle.py) 的
`file_years`，投影在 predicates.py，兩者都屬於 catalog 資料配方；查詢時的判定在
[conditions.py](../../src/depositarai/planning/conditions.py)，修改它不需重建 catalog。只讀資源名稱，不讀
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

宣告的開始與結束日期都空白時，標題寫明的民國年期間代替宣告期間；只要宣告了任一端
日期（即使無法判讀），就不讀標題。抽取規則在 bundle.py 的 `title_coverage`，同樣在載入
bundle 時推導；predicates.py 把它投影成與宣告期間相同的欄位並記下 `time_source`
為 `title`，所以預篩與最終複核沿用同一組時間規則。

兩條規則依序組合：先定出涵蓋期間（宣告期間；兩端都空白時才用標題期間），再拿檔名
年份檢查這段期間。檔名年份落在標題期間外時，與落在宣告期間外相同，只把 `outside`
改為 `unknown`，不產生新的 `match`。例如標題為 `113年度…`（2024）、附有 2023 年報告
檔的資料集，查 2023 年時是 `unknown` 而不是 `outside`。

民國 N 年即西元 N + 1911 年，讀取的寫法：

| 寫法 | 例子 | 期間 |
|---|---|---|
| 年度 | `111年度`、`110 年度` | 2022、2021 |
| 區間 | `108~109年度`、`104-111年`、`108年度至109年度` | 2019–2020、2015–2022、2019–2020 |
| 年月、年月日 | `114年5月`、`民國110年1月14日` | 2025-05、2021-01-14 |
| 單獨的「N年」 | `113年-茅埔圳…`、`Q2(114年)` | 2024、2025 |

規則刻意保守，無法確定時不給期間：

- 年份範圍與檔名年份相同，是 1950 到資料集最後修改年份的下一年；「百年」等中文數字
  不讀。前面緊接數字、英文字母、`.`、`+` 或「第」的數字是里程、編號或序數，例如
  `1K+450~1K+550`、`120k~140k`。
- 兩位數只在「民國」、「年度」或年月中算年份；區間沒有「年度」時兩端都要三位數，
  所以 `60-80年` 不算。單獨的「N年」要是三位數；後面接「來、前、後、以、間、內、多、
  餘、之、老、代、左右、歷史、紀念、週年、學期」（「前瞻」、「後續」、「代表」除外）時
  是年數、年代或學期（`100年來`、`120年歷史`、`108年下學期`），略過不計；接在中文字之後時可能是年數
  （`創校110年`）也可能是年份（`107年與110年`），無法判斷。
- 有無法判斷的數字、年份超出範圍、月份或日期不存在、區間不是由小到大、提到的年份
  不連續（`107年與110年`），或標題中 1950 到最後修改年份下一年的西元年份不在這些年份內
  （`112年度成果(2024年版)`）時，整個標題不給期間。
- 同一年列出幾個月（`111年5月及6月`）時只取年份。幾段一致的年份合併成一段，起點保留
  最早一段的精度，終點保留最晚一段的精度。

標題年份多半是計畫或工程的年度，同一年度的提報、維管紀錄或以災害年份命名的復建工程，
實際製作時間可能在前後幾年；量測與抽查見
[搜尋品質](SEARCH_QUALITY.md#標題民國年的時間證據)。

| 狀態 | 判定 | 處理 |
|---|---|---|
| 新增 | 新快照有、基準沒有的 UUID | `sync` 回報 `added`；下次 release 才上線 |
| 變更 | 同一 UUID，正規化 digest 不同 | `changed`；同上 |
| 未出現 | 新快照或公開列表中沒有 | 只是候選，不推論已刪除或轉私有 |
| 已撤下 | 以 UUID 匿名查詢得到 404、403，或資料標為 deleted／private | 寫入撤下清單，立即生效 |
| 來源不可用 | 列表失敗、逾時、5xx 或內容不符 | 不改清單，只記錄本次結果 |
| 歷史快照 | 舊 catalog、TTL cache、離線快照 | 不能讓已撤下的資料重新出現 |

## 撤下清單

On k3s, the ConfigMap named by `inputs.eligibility` holds the shared
`withdrawn.json` list and the last successful full check time in `checked_at`.
All API generations mount the same directory read-only. The search and
overview handlers reopen the list on every request. Kubelet projection adds
a delay before requests see a published update.

- 文字與向量檢索都在 OpenSearch 查詢裡排除撤下的資料集，所以撤下的資料不占候選
  名額：排在前面的撤下資料再多，候選仍由後面的公開資料補足。我們自己的索引用
  資料集 ID 比對，Fess 的索引用 catalog 驗證過的精確 `url` 欄位比對。
- 索引若仍回傳撤下的資料，表示查詢沒有套用排除條件，這次檢索的結果就全部不用。
  文字檢索發生這種情形時，搜尋回 `unavailable`；向量檢索發生時，只用文字檢索的
  結果，並記錄退回關鍵字搜尋。
- 取回候選後、條件檢查與 rerank 之前，再依重新讀取的清單複核一次，所以卡片、
  摘錄、AI 摘要都不會包含撤下的資料集；請求進行中才撤下的資料由這一步移除，該輪
  可能因此少幾筆。瀏覽器匯出只用已顯示的卡片產生，也不會包含它。
- 清單最多 10,000 筆（`depositarai.eligibility.MAX_DATASETS`），低於 OpenSearch 單一
  `terms` 查詢的預設上限 65,536（`index.max_terms_count`），也在 API 內部請求的
  大小限制內，所以兩路都能直接在查詢中排除，不需要事後翻頁補抓。
- 發布者、資料類型和語言條件排除的資料集，也列在同一份名單裡。查詢只帶比較短的
  一份：要排除的，或要保留的，所以最多是 catalog 的一半。catalog 有 10,000 筆時，
  最多帶 5,000 個 ID，約 200 KB。向量查詢只在向量過濾條件裡帶這份名單，外層不再
  重複。
- AI 摘要請求若含撤下的資料集，回應 `unavailable`。網站 session 只保存最新一輪的
  資料集 ID 30 分鐘，供稍後請求摘要；撤下後這個請求同樣被拒絕。
- 新部署必須提供明確的空清單。目錄或清單缺失、清單格式錯誤時，搜尋與摘要
  一律回 `unavailable`，`/v1/version` 回 503。
- `/v1/version` 的 `eligibility` 回報 `version`、`sha256` 與 `count`；release
  驗收要求它與掛載的檔案一致。
- The shared ConfigMap survives catalog promotions and rollbacks.

清單不改 bundle 或 OpenSearch 索引，撤下的資料仍留在這兩處，直到下次 catalog 重建
才從快照消失；但只要還在清單上，就不會出現在結果中。Server 沒有結果 cache。
同意擷取的測試 trace 會保存當時結果的資料集 ID，屬私有證據，七天後清除，
見[搜尋 trace](SEARCH_TRACES.md)。

## k3s visibility checks

The hourly check takes the refresh directory lock and verifies the routed
catalog. One anonymous `package_list` call identifies missing names. If more
than the larger of 20 or 2% of catalog entries are newly missing, the check
reports an anomaly and preserves the published list. A name change can still
leave a dataset public, so the checker confirms each candidate by UUID with
`package_show`. A definite private, deleted, 403 or 404 result adds an
automatic withdrawal. A definite active public result removes an automatic
withdrawal. The check asks only about datasets in the routed catalog, so the
number of its requests doesn't grow with the list. A withdrawn dataset that is
public again returns with the next nightly catalog, and the check after that
restores it. Manual withdrawals require an explicit restore.

Each check has 20 minutes and at most 100 confirmations. It waits ten seconds
before each confirmation, because the site's `robots.txt` asks for that. A
source error or an indeterminate confirmation aborts the check before it
writes. The check asks only while a slow answer still fits. If the
confirmation cap or the time leaves candidates unchecked, definite results are
published, the last successful full check time is preserved, and the next
check asks again. A busy refresh lock skips the run. The check holds that lock
too, so a manual withdrawal can find it busy. Try again when the check has
ended. A complete check advances `checked_at` even when the list does not
change. The Grafana rule alerts after three hours without a successful full
check.

See the [k3s withdrawal runbook](../guide/operations/nightly-refresh.md#withdraw-a-dataset) for
installation, manual withdrawal and restore, and incident recovery.

## 不在範圍內

- 已送到瀏覽器的內容和使用者已下載的匯出檔。
- 撤下以外的上游修改（標題、描述、資源）：要等下次 k3s refresh 換上新 catalog。
- 即時偵測：自動檢查只能縮短延遲，不能保證立即得知上游變更。
