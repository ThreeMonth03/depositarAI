# 搜尋正確性與排序檢視

使用 `scripts/check_search_quality.py` 離線核對已取得的搜尋回應。工具重用產品的
日期與條件判定，不呼叫 HTTP、模型或 Docker，也不建立索引。適合在修改對話、
metadata 或排序程式前，保存同一組查詢的可重跑基準。

共用的計畫驗證、條件正規化與 digest 位於 `search.quality.contract`，
回應核對位於 `search.quality.evaluator.evaluate`。CLI 只負責有界檔案讀取、
參數與 JSON／退出碼；批次工具直接使用 domain 契約，不依賴 CLI 模組。

## 固定查詢集

[search-quality.json](../../tests/fixtures/search-quality.json) 是可重複使用的案例計畫，
包含查詢、預期行為與相關性判讀例子。涵蓋多輪年份／格式覆寫、獨立清除條件、
明確換主題、單側日期、民國紀年、無效日期、澄清及拒絕後繼續搜尋，另有六類
固定相關性案例。模型回應與實際卡片的判讀保存在 Git 外。

先檢查計畫，再將同一份計畫與實機擷取結果一起核對：

將 `private_dir` 設為存放品質擷取、題組與報告的私有目錄。

```bash
python3 scripts/check_search_quality.py --plan tests/fixtures/search-quality.json
python3 scripts/check_search_quality.py \
  --plan tests/fixtures/search-quality.json --input "$private_dir/search-capture.json"
```

第一個指令只驗證計畫格式，回報 `plan_valid` 與 `plan_sha256`；不代表模型通過。
第二個指令綁定 case ID、輪次、實際查詢及預期行為。漏掉 case 或尾端輪次會保留在
報告中，列為 `turn_not_captured`，不從分母消失；改寫查詢／預期或多出未規劃輪次
則拒絕輸入。計畫摘要使用排序 JSON key 的 UTF-8 內容計算，不受縮排影響。

每個 case 建立新 session，依序送出各輪，最後清除 session。查詢失敗時保存原始
失敗結果，尚未執行的輪次留缺；不要悄悄重試或把後續輪次往前遞補。跨版本比較
使用相同計畫摘要、catalog manifest、模型及 request policy，並另外保留來源版本。
人工判讀後可以修正不合理的預期，但須更換計畫摘要、重跑兩邊，不能只修改一邊。
更新現行案例檔後，既有擷取仍須搭配當時保存的計畫；新的計畫摘要需要重新擷取。
不能改寫舊擷取中的 `expected`，將原有結果套到修正後的預期。

也可以只核對一份自行擷取的回應：

```bash
python3 scripts/check_search_quality.py --input "$private_dir/search-capture.json"
```

JSON 報告寫到 stdout。退出碼 `0` 表示計畫格式有效或回應檢查通過，
`1` 表示有不符或無法核對項目，
`2` 表示輸入格式錯誤。每個 issue 都需要按回應、來源資料與部署版本定位，不能
只因一項失敗就斷言是搜尋演算法有 bug。

## 合併多批擷取

`scripts/check_search_batches.py` 先核對各批收據，再使用同一套 evaluator 評估完整
題組。輸入為完整 plan、各批原始 subplan，以及包含 `run.json`、`capture.json`、
`outcomes.json` 的私有目錄；一個 case 的完整對話只能屬於一批。

```bash
python3 scripts/check_search_batches.py \
  --plan "$private_dir/full-plan.json" \
  --batch "$private_dir/batch-a.json" "$private_dir/capture-a" \
  --batch "$private_dir/batch-b.json" "$private_dir/capture-b" \
  --output "$private_dir/quality-report.json"
```

輸入及輸出目錄須為目前使用者擁有的 `0700` 目錄，輸入檔須為 `0600`，路徑使用
絕對路徑。輸出必須是新檔，工具不覆寫既有報告。一般 stdout 僅含狀態、摘要與計畫
digest；詳細報告含 case、卡片與來源身分，寫入指定的 `0600` 檔案，勿提交 Git。

工具核對檔案 bytes／SHA256、實際 query／expected、outcomes 計數、來源／catalog／
模型／policy 的完整身分，以及回應的 revision／manifest。預設採第一份身分已驗證
的收據作為 baseline；也可用 `--baseline "$private_dir/identity.json"` 明確指定完整身分。
摘要與私有檔案權限無法證明收據作者身分；仍須由受控擷取流程保存證據。

| 批次證據 | 評估方式 |
|---|---|
| `complete` 且 `identity_verified: true` | 納入 evaluator；品質斷言可以通過或失敗。 |
| `failed`、`quarantined` 或未提供的批次 | 整批不採用卡片，保留完整題組分母；即使部分查詢成功也不當成有效證據。 |
| 混用身分、改寫計畫、重複 case、缺檔或 hash 不符 | 拒絕輸入，不產生可用報告。 |

`evidence_missing_turn_count` 計算缺少可信證據的輪數，
`quality_failed_turn_count` 只計算可信回應的斷言失敗，避免把執行失敗歸因於模型。
單次報告與批次摘要都用 `summary.unmeasured_turn_count` 計算缺量測證據的輪數，
另於 `relevance_summary.evidence_missing_turn_count` 列出相關性缺證據的輪數。
全數通過時為 `passed`，有斷言失敗時為 `failed`，只有缺證據時為 `incomplete`。
退出碼依序為 `0`、`1`、`1`，拒絕輸入為 `2`。沒有提供的批次可以留缺；已提供的批次則必須帶齊固定三個檔案。

## 準備輸入

輸入是 `schema_version: 1` 與 `cases` 陣列；每個 case 包含唯一 `id` 與 `turns`。
一個 case 代表從新 session 開始、按順序送出的完整對話，BFF 回應的 `version`
應從 `1` 逐輪遞增。澄清與拒絕也是 HTTP 200 的一輪；服務不可用的 HTTP 錯誤
不增加版本，不能當成預期成功。每輪必須包含：

| 欄位 | 內容 |
|---|---|
| `query` | 當輪實際送出的文字，使用產品的 512 字及文字驗證；不以正規化後文字替換計畫中的原文。 |
| `expected` | 必填 `{time, formats, retain_topic}`；time 是 `{start, end}` 或 `null`，formats 是 `null` 或 `{mode, include, exclude}` 格式群組（見 [API](../API.md#format-conditions)），舊的格式陣列一律拒絕；可另加 `extensions`（`null` 或同形狀的副檔名群組，見 [API](../API.md#extension-conditions)），省略時視為 `null`；retain_topic 表示應保留上一輪已提交的主題。另見下表。 |
| `response` | 私有評測 BFF `/_depositar_operator/api/turn` 的 JSON 回應，包含 `version`、`result` 與實際 `context_used`；HTTP 錯誤也保留其回應 JSON。不要保存 Authorization、session token、cookie 或請求 headers。 |
| `source_metadata` | 以回傳 `dataset_id` 為 key，內容取自相同 catalog manifest 的 `bundle.condition_metadata`；至少包含原有的 `temporal`、`bbox`、`resource_formats`。新 catalog 另有逐資源的 `resource_evidence`（宣告格式、字面副檔名、網頁連結與內容辨識），用於判斷格式與副檔名資訊是否完整；較舊的擷取只有 `resource_declared_formats` 時只依宣告格式判斷，副檔名資訊一律不完整；兩者都缺少時視為不完整，排除條件只會得到 `unknown`。卡片的 `condition_parts` 也須與這份來源逐項相符。 |

計畫的 turn 只含 `query`、`expected`；擷取時加上 `response`、`source_metadata`。
`expected` 可以補充以下斷言：

| 欄位 | 用途 |
|---|---|
| `status` | 預設 `ok`；另可指定 `clarification_required` 或 `rejected`。 |
| `reason` | 預設 `none`，核對回應原因。澄清／拒絕必填，且必須是該狀態的產品原因，例如 `ambiguous_time`／`off_topic`。 |
| `topic_changed` | 預設 `false`；明確新搜尋可設為 `true`，要求主題異於上一個已提交主題，不能與 `retain_topic` 同時使用。 |
| `relevance_case` | 成功搜尋可指定相關性類別，以及附判讀理由和 `verdict` 的例子。啟用本輪的相關性計分和重播證據檢查。 |

不存在的日期使用 `invalid_date`，短年份未標示紀年使用 `ambiguous_era`，起訖時間
寫反使用 `reversed_time`，時間條件不夠明確使用 `ambiguous_time`。這些澄清原因分別
核對，不能互相替代。

`time` 只接受 `start`、`end`，以及可選的 `field: data_coverage`、
`relation: overlaps`、`endpoints: inclusive`。其他欄位（例如 `calendar`）會被拒絕，
不會在正規化時忽略；本契約不支援額外的曆法語意。

成功搜尋要求非空主題。澄清／拒絕允許新 session 的空主題，但整份搜尋 state
必須等於上次已提交的 state，`search` 必須為 `null`，`source_metadata` 為 `{}`。
這些輪次不改變後續比較使用的 state；下一個成功搜尋才能提交新 state。

限制為 8 MiB、32 個 case、每個 case 8 輪、每輪 20 張卡片。來源 metadata 與實機
revision／manifest／模型身分的取證應保存在 Git 外；工具核對輸入內容，不證明
來源檔案本身的真偽或現役部署狀態。

從候選評測擷取或從私有營運探針取得版本身分。網站公開的資料版號僅用於協助查找部署紀錄。

工具要求 API revision 為 40 位小寫十六進位、catalog manifest 為 64 位小寫
十六進位，且 result／search revision 相同。同一 case 的各輪必須使用相同的
revision 與 manifest，避免把不同部署或快照混成同一個對話基準；身分會列在報告中。
澄清／拒絕雖然沒有 search manifest，仍核對 API revision，不能掩蓋中途換版。

`retain_topic` 及 `topic_changed` 只檢查主題沿用／切換，不固定模型的主題措辭，
也不能證明主題解析語意正確。日期按產品的含端點重疊語意比較，不要求日期字串
補位方式相同。固定案例暫不涵蓋相對日期與農曆；擴充時必須一起記錄實際時鐘及
該類日期的產品語意，不能把執行當天偷偷當成固定答案。
本工具不評估未套用的農曆條件；成功回應含 `unapplied_time` 時會明列
`unapplied_time_not_evaluated`，不能只核對 civil time 後便算通過。

## 閱讀結果

- 正確性：比較預期、state、parsed／applied conditions；核對來源日期與格式、
  卡片順序／重複 ID，以及已知 outside 是否混入。
- 資訊可用性：`unknown_condition_fraction` 是最終卡片的 unknown 比例。
  缺少日期不是 outside，也不會自動算成正確性錯誤。完整的 2020～2025 年資料
  與 2024 年依既有重疊契約相符；建立／更新日期不能代替資料涵蓋期間。
- 排序：保留最終 ID、標題、涵蓋期間與順序，供人工判讀主題相關性。一般條件題組的
  `topical_relevance` 為 `not_evaluated`；指定相關性類別的題組依下節計分。

`candidate_count` 與 `condition_counts` 描述重排前的候選池，不是畫面的 top-k。
工具檢查候選計數的內部一致性，不能只從回傳卡片獨立驗證整個候選池。
但每種來源確認狀態的最終卡片數不能大於候選池該狀態的數量；最終卡片或候選池
有 unknown 時，回應也必須保留資訊不足的 warning。候選為零時可以沒有卡片，
候選為正數卻回傳零張卡片則不符合目前 top-k 契約。

測試紀錄保存最終 top-k 卡片的 reranker 分數。完整 branch 候選、RRF 候選
順序／分數與 reranker 對全部候選的排序列為 `unavailable_trace`。回應缺卡片分數時，
報告也列出 `reranker_scores`。比較 RRF 和加上 reranker 後的完整排序時，須另外保存
同一份候選與比較條件。

## 相關性案例與重播證據

| 類別 | 判讀依據 |
|---|---|
| 2021 空氣品質 | 英文 PM2.5 監測屬於空氣品質。年份另外查涵蓋期間。 |
| 2020–2025 水質 | 查是否有水質觀測。有日期的 HEIC 照片若缺描述與主題證據，標為無法判定。 |
| 台南歷史地圖 | 圖層只涵蓋花蓮或宜蘭且與台南矛盾時標為不相關。明確同時涵蓋台南和其他地方的圖層，按歷史地圖主題判讀。 |
| 土地利用 SHP | 台江國家公園的土地利用分區可切題。SHP 由格式證據另行核對。 |
| 2022 河川水質 CSV | 有採樣量測的河川水質資料切題。同年同格式的排水工程行政表，若沒有水質量測，標為不相關。 |
| 森林資源調查 PDF | 查報告有無調查方法或結果。首筆須相關，前五名須至少一筆相關。另核對 PDF。 |

用[同意式 trace 的 `quality` 匯出](SEARCH_TRACES.md#離線核對品質)，每次使用包含該
case 原樣內容的單案例計畫與對應 sealed bundle。盲評最終卡片時先核對來源，私下保存
理由與判讀者，並以 `plan_sha256 + case ID + turn + catalog manifest + dataset_id`
對應到擷取。跨版本比較先合併兩邊回傳的卡片並去重，再套用同一批判讀。把該輪回傳
卡片的判讀附在私有 `capture.json` 各輪的 `relevance_review`，保留原 `response`、
`source_metadata` 和 `expected`。合成範例如下。

```json
{
  "catalog_manifest_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "judgments": {"fixture-a": "relevant", "fixture-b": "irrelevant", "fixture-c": "undetermined"}
}
```

用 `check_search_quality.py --plan … --input … --bundle … --manifest …` 讀取已判讀
的副本與同一 sealed bundle。多個同 manifest 的案例可合併擷取的 `cases`，再提供
對應的完整計畫。`relevance` 逐輪列出下列結果，並由
`relevance_summary` 彙整已取得的判讀和證據。

- 標籤依照回應的 `relevant_count` 分組。相關卡片列在較弱組記一筆漏標，不相關卡片
  列在相關組記一筆誤標。無法判定與未判讀各自計數，都不記為誤標或漏標。
- 條件直接使用來源重算的 match、unknown、outside 或 not_checked。缺少條件證據時
  另列 unavailable。地名矛盾由主題判讀處理，產品的日期與格式條件沿用原契約。
- 前五名依最終卡片位置計算。`top5.relevant_hit_count` 計入判為相關的卡片，與產品
  標籤和條件是否確認無關。同時保留 `judged_count` 與首筆 verdict。這是回傳卡片的
  命中數，分母為回傳卡片。森林案例的 `top_five` 以首筆相關及至少一筆命中驗收；
  若已判讀的結果確定低於要求，驗收失敗。無法確定時列為未量測。
- 缺判讀、整輪只有無法判定的卡片、未提供實際標籤或重播證據時，該輪無法通過。
  若可判定的卡片出現漏標或誤標，該輪判為不符。

第 6 版同意式 trace 的 `rerank_replay` 保存重排採用的查詢原形與譯文，包含
實際傳入的正規化文字。只用於召回的同義詞不保存。版本身分包括模型 ID、
revision、權重 SHA-256、重排提示模板 SHA-256、passage 規則版本、bundle ID、
catalog manifest 和 release ID／來源 revision。逐筆輸入保存 dataset ID、查詢索引
及 passage SHA-256。`calls` 依呼叫順序保存每批輸入索引，包含未顯示的候選。
`cache_hits` 保存實際使用該 session 分數快取的輸入索引。每筆輸入必須在批次
或快取命中清單中恰好出現一次，漏記或重複都列為未量測。

離線評測比對 `inputs` 與同輪 `stages.rerank` 的完整候選 ID 集合，包含未顯示的
候選。缺少完整清單、集合不符、輸入為空或有查詢未被輸入引用時，該輪為
`not_measured`，其餘輪次繼續評測。一般條件計畫也會在受影響輪次的
`reranker_replay` 欄位記錄缺失，包括缺少完整候選清單的第 4、5 版重播。
第 6 版 trace 缺少 `stages` 或 `stages.status.rerank` 時，離線評測會將已重排
的輪次列為未量測，即使 `rerank_replay` 是 null。寫入驗證仍會拒絕這兩種缺漏。
評測也用同一 sealed
bundle 的文件重建 passage，核對各筆 SHA-256，並驗證模型、提示與 release 身分。
通過時 `reranker_replay.status` 為 `available`。
`search.reranker.contract.rebuild_replay()` 從證據及 bundle 重建評分配對和原始順序
的 `query`／`passages` 請求，可送給指定版本的 reranker。CPU 測試以假模型
比對原始及重建請求。歷史紀錄只有查詢雜湊、缺少版本或批次、版本／雜湊不符，
或容量不足而省略證據時，狀態為 `not_measured`，`missing` 列出缺項，
該輪不能通過相關性驗收。舊 trace 和一般網站擷取仍可核對原有的條件案例。

以 `python3 -m unittest search.tests.test_search_web_trace` 執行 CPU 重播測試。
若重排服務未回報 digest，或快取分數與本輪使用不同模型／提示版本，該輪會省略
重播證據。

## 跨語言相關門檻

Reranker 分數會隨查詢與 metadata 的語言改變。量測使用 26 組平行中英文主題
（例如「珊瑚礁調查」／coral reef survey data）與 7 組 catalog 沒有的主題（例如
火星探測車），每組固定最多 30 筆候選：20 筆以關鍵字選出的主題候選（其中最多
5 筆英文 metadata）與 10 筆隨機候選，中英文查詢評分同一批候選。Passage 由產品的
`passage()` 產生，reranker 為正式 revision `828765652b05`，在 CPU 上執行。
英文主題另有一個固定的人工中文說法（例如 coral reef survey data →
珊瑚礁調查資料），代表模型的 `topic_zh`。

參考答案是中文查詢在中文 metadata 上、以目前門檻 −2.0 的判斷，只是代理證據，
不是人工相關性標註。同一筆中文 metadata，英文查詢的分數比中文查詢低，差值中位數
−5.0（四分位 −7.6～−2.5）；中文查詢判為相關的 126 筆中，差值中位數 −7.6
（−11.7～−4.3）。位移大且分散，固定的跨語言門檻無法同時保留相關結果並排除
無關結果。

| 英文查詢的判斷方式 | 中文 metadata 判為相關：與參考一致（共 126）／多判 | 有相關結果的組（參考 22） | 前 5 名與中文查詢前 5 名重疊 |
|---|---|---|---|
| 目前：英文查詢，門檻 −2.0 | 26／1 | 10 | 67／130 |
| 跨語言門檻 −5 | 50／7 | 11 | 67／130 |
| 跨語言門檻 −7 | 64／18 | 17 | 67／130 |
| 中文說法評分中文 metadata（採用） | 55／5 | 14 | 85／130 |

相對門檻（與該組最高分相差 2～5 以內）讓 7 組不存在的主題全都出現「相關」
結果，因此不採用。其他方式在不存在的主題與隨機候選中都沒有判出相關結果；
無關候選在英文查詢下最高 −8.7，跨語言門檻 −7 只差 1.7，且這個值是用同一批
資料選出的。採用的方式不需另調參數，評分的 passage 總數不變，只把同一批候選
分成兩次 reranker 呼叫。

其餘落差主要來自中文說法本身：中文查詢判為相關的 126 筆，固定中文說法只有 55 筆
達到門檻，反之固定中文說法判為相關的 60 筆有 55 筆一致；例如「海洋溫度」與
「海水溫度」的分數就不同。

### 實機翻譯的效果

實機上規劃模型對英文主題的 `topic_zh` 幾乎都留空，所以改由 API 在規劃後另做一次
只翻譯主題的呼叫（見[結果相關性](../API.md#result-relevance)）。以下在測試站現役
release 上量測，翻譯與排序都用正式模型：翻譯為規劃模型 `gpt-oss:20b`，reranker
revision `828765652b05`，門檻 −2.0。每組候選是英文查詢經產品檢索取得的 20 筆，
也就是網站實際排序的候選（未加條件）。三種方式評分同一批候選：

- 之前：英文查詢評分全部候選。
- 之後：產品作法，中文 metadata 的候選改用翻譯結果評分，其餘仍用英文查詢。
- 參考：人寫的中文查詢評分全部候選。

查詢共 21 組：16 組以中文 metadata 為主的主題、3 組只有英文 metadata 的主題
（地震波形、聲景錄音、海龜目擊），以及日文、韓文各一組。另以 5 個 catalog 沒有的
主題作負例：bitcoin price、football league results、restaurant reviews、
smartphone sales ranking 與 Mars rover images。

| 中文 metadata 候選（共 310 筆） | 之前 | 之後 |
|---|---|---|
| 參考判為相關的 66 筆中未達門檻（不一致） | 45（68%） | 7（11%） |
| 參考未判為相關卻達門檻 | 7 | 0 |
| 前 5 名 `relevant_count` 為 0 的組（參考 3 組） | 11 | 4 |
| 前 5 名 `relevant_count` 合計（參考 53） | 28 | 55 |
| 負例 100 筆候選中達門檻 | 0（最高 −7.3） | 0（最高 −6.6） |

英文 metadata 的候選在之前與之後都用英文查詢評分，判斷不變；參考查詢對它們是
跨語言評分，不能當作答案。剩下 7 筆不一致都來自譯詞與參考不同：leopard cat
譯成「豹貓」（catalog 用「石虎」）、ocean temperature 譯成「海洋溫度」（「海水溫度」）、
rainfall 譯成「降雨」（「降雨量」）、indigenous peoples 譯成「原住民」（「原住民族」）。
landslide inventory 譯成非台灣用語「滑坡清單」，參考的「崩塌地目錄」也沒有相關結果。

翻譯呼叫（21 組加 5 個負例）中位數 2.1 秒、p90 4.4 秒、最長 5.9 秒；連同下述地名
測試共 65 次，最長 11.6 秒，都在 15 秒期限內。沿用主題的修正不再呼叫。Reranker 評分
的 passage 數不變；候選兼有中文與其他 metadata 時分成兩次呼叫，增加一次呼叫的固定
開銷。

地名：翻譯提示要求寫台灣通用名稱，不依字面或讀音拼湊。Green Island（綠島）、
Orchid Island（蘭嶼）、Kenting、Yushan、Xiaoliuqiu、Hualien 與 Tamsui 都譯對；舊提示把
Orchid Island 譯成「鴛鴦島」。Lyudao 仍被譯成「琉島」，Lienhuachih（蓮華池）、
Dongyanshan（東眼山）等較少見的拼音地名也會依讀音寫成別的字。要求不確定時保留原文、
或在提示中列出地名對照都沒有改善，後者反而把 Lyudao 寫成「蘭嶼」。錯譯影響中文
metadata 的排序與用譯文多找的候選（見下節），不改變主題或條件。

以上都是代理指標：以中文查詢在同一批候選上的 reranker 判斷為參考，不等於人工
相關性判讀。人工判讀池另外建立並分開報告。

## 標題民國年的時間證據

[標題期間](DATA_FRESHNESS.md#身分與分類)的量測使用 metadata 快照
`sha256-1ed14397…`（3,618 筆）與封存 bundle `3547b175`（manifest `5ffe48d4…`），
兩者結果相同：對 catalog 正規化後的標題執行 `title_coverage`，再以產品的投影與條件
規則比較狀態。

| 項目 | 資料集數 |
|---|---:|
| 沒有宣告任何涵蓋日期 | 2,567 |
| 其中標題給出期間（新增時間證據） | 148：單一年份 122、區間 18、年月 7、年月日 1 |
| 有宣告日期、標題也給出期間（不採用標題） | 35 |

逐筆人工核對全部 148 筆的標題與期間：年份、區間與月份都讀對，沒有把年數、里程或
編號讀成年份（148／148）。其中 25 筆的標題年份是計畫年度或事件年份，資料本身的時間
可能不同：13 筆是年度前一年就建立的提報紀錄（`112年度應急工程-…[提報階段]`，2022 年
建立），8 筆是年度之後的維管紀錄，4 筆是以災害年份命名的復建工程
（`112年第三次一般災害…復建工程`，2026 年建立）。它們仍符合標題年份的查詢；其中
11 筆的資源檔名寫有實際作業年份，查該年份時是 `unknown` 而不是 `outside`。

反向核對同時有宣告期間與標題期間的 35 筆：33 筆兩者重疊，24 筆的標題期間在宣告期間內。
不重疊的 2 筆是 `114年度…施工階段生態檢核`（宣告 2026-05～2027-05）與
`113年第4次一般災害…復建工程`（宣告 2025-01～02），分屬上述兩類。

標題含「數字＋年」卻沒有給出期間的 5 筆都是刻意排除的寫法：`23年來`、`長達47年`、
`30年的`（年數）、`108年下學期`（學期）與 `(施工階段114年)`（接在中文字之後，無法判斷）。

在封存 bundle 上比較 22 個時間條件（2010–2027 各年、2018 年以前、2023 年起、
2020–2022 年與 2025 年 5 月）：只有沒有宣告日期的資料改變狀態，`unknown` 變為
`match` 307 次、變為 `outside` 2,895 次；有宣告日期的資料完全不變。查 2023 年時 129 筆
改為 `outside`、18 筆改為 `match`，前者包含 6 筆
`雲林海口排水滯洪池太陽光電發電廠鳥類監測工作-114年／115年…`。13 筆的檔名年份落在
標題期間外，讓 17 組狀態維持 `unknown`。文字預篩、向量預篩、match／outside 篩選與
最終複核在 318,384 次比較（3,618 筆 × 22 個條件 × 4 種）中沒有不一致。

## 跨語言檢索

只有英文 metadata 的資料與中文主題字詞不同，向量也常不夠接近，兩路檢索都找不到；
反過來，英文主題也找不到只有中文 metadata 的資料。另一個缺口在合併：每路各取
20 筆，RRF 合併後只留前 20 筆，大約是每路各自的前 10 名，只在一路排第 11 名以後的
資料就到不了 reranker。現在的作法（見[結果相關性](../API.md#result-relevance)）是：

- 中文主題另譯成英文（直譯加最多兩個同義詞或縮寫），英文主題沿用 `topic_zh`；
  每個說法都查兩路，所有排名以相同權重 RRF 合併。
- 啟用 reranker 時取合併後最多 40 筆，每次最多 20 筆送 reranker，所有呼叫共用
  8 秒期限，依分數保留前 20 筆。
- 中文主題的英文 metadata 候選改用英文直譯評分，與英文主題的中文候選用 `topic_zh`
  對稱；同義詞與縮寫只用於檢索。

以下在測試站現役 release（完整 catalog）上量測，模型都是正式模型：翻譯為
`gpt-oss:20b`，嵌入為 `granite-embedding:278m`，reranker revision `828765652b05`，
門檻 −2.0。每個說法兩路各 20 筆的結果從現役 release 的索引取得，再用產品同一個
Haystack RRF 元件在本機合併；只用原主題時，45 組的合併順序都與 release 自己的
檢索結果相同。Reranker 分數由共用 reranker 對每筆候選與產品會用的評分文字算出，
再依分數保留前 20 筆。都沒有加條件，水質一例除外。

查詢與目標依規則選出，不經人工判讀：

- 中文主題 24 組（例如「空氣品質」「聲景錄音」「金魚」「新冠肺炎」），目標是
  title、tags 與描述完全沒有漢字、且英文內容符合該主題字詞的資料，共 118 筆；
  少數字詞誤中的資料已排除。
- 英文主題 9 組（例如 black-faced spoonbill、hot springs、old maps of Taiwan），
  目標是以中文為主、title 或 tags 含對應中文詞的資料，共 65 筆。
- 負例為 catalog 沒有的主題：中文 7 組（例如「比特幣價格」「演唱會門票」）、
  英文 5 組（例如 bitcoin price、Mars rover images）。

「相關」指 reranker 分數達門檻，是代理指標，不等於人工相關性判讀。三個狀態是：
之前（合併後取 20 筆、只用原主題檢索）、只加大候選池（取 40 筆）與全部改動。

| | 之前 | 只加大候選池 | 全部改動 |
|---|---|---|---|
| 中文主題：目標進入 reranker（共 118） | 28 | 30 | 100 |
| 中文主題：目標判為相關 | 3 | 3 | 70 |
| 中文主題：保留的 20 筆中相關（24 組合計） | 46 | 49 | 112 |
| 中文主題：前 10 名沒有相關結果的組 | 15 | 14 | 2 |
| 英文主題：目標進入 reranker（共 65） | 22 | 26 | 60 |
| 英文主題：目標判為相關 | 19 | 23 | 44 |
| 英文主題：保留的 20 筆中相關（9 組合計） | 34 | 40 | 67 |
| 英文主題：前 10 名沒有相關結果的組 | 4 | 4 | 1 |
| 負例：判為相關 | 0 | 0 | 0 |
| 負例：最高分，中文／英文 | −8.6／−9.6 | −8.6／−9.6 | −8.6／−7.6 |

例如「空氣品質資料」譯成 air quality data，PM2.5 感測資料的分數從原主題的 −3.7
升到 1.7；「金魚」的 11 筆英文資料原本都不在候選中，現在都判為相關。

代價與限制：

- 之前判為相關的 16 筆不再出現在保留的 20 筆中：11 筆仍達門檻，只是被分數更高的
  相關結果擠到第 20 名之後（「聲景錄音」「研究資料管理」各 5 筆、old maps of
  Taiwan 1 筆）；4 筆中文資料因合併多了英文說法的排名而掉出候選（「研究資料管理」
  「珊瑚礁魚類」各 2 筆）；1 筆因錯譯未達門檻：「南島語言分布」譯成
  Southern Island language distribution，唯一的相關結果從 1.9 降到 −8.4。
  「細懸浮微粒」譯成 fine suspended particles，也還找不到 PM2.5 資料。
- 新判為相關、但不在目標中的 22 筆大多切題（玉山國家公園聲景、鯉魚實驗、
  COVID-19 照片集、資料管理計畫、關渡紅樹林、日治時期地圖），少數存疑，例如
  groundwater 的「複合政策組合分析」。
- 同樣的候選若只用原主題評分英文 metadata，中文主題的目標判為相關只有 4 筆、
  保留的相關結果 49 筆，所以採用英文直譯評分。候選中的英文 metadata 判為相關的
  83 筆，73 筆只在英文直譯下達門檻、1 筆只在原主題下達門檻。
- 同義詞權重減半（全部說法合計與原主題相同）時，中文主題的目標進入候選 95 筆、
  判為相關 67 筆、保留的相關結果 108 筆，都比相同權重少，所以採用相同權重。

水質與 2020～2025 年條件（「找 2020 到 2025 年的水質資料」）：`jgl-1_wq` 與
`ltser-lyudao-water` 只在關鍵字一路排第 12、17 名，之前合併後排第 21、31 名而
被截掉。只加大候選池時它們進入 reranker，分數 2.9 與 1.3，排第 3、7 名；加上
英文說法 water quality 後合併排第 10、6 名，排序結果相同。保留的 20 筆中相關的
分別為 10、13 與 12 筆。

時間：中文主題的翻譯中位數 2.0 秒、p90 2.4 秒、最長 3.8 秒（94 次，含三個提示
版本的試跑），沿用主題的修正不再呼叫。嵌入一次請求算完所有說法，向量與逐一請求完全相同；每個說法的兩路
檢索各約 0.1 秒。Reranker 每輪的時間依 7 個查詢、各量 2 次：中位數從 2.4 秒增為
4.5 秒，最長從 2.9 秒增為 5.5 秒，分 2～3 次呼叫，都在共用的 8 秒期限內。每筆
passage 約 44～156 毫秒，中文 passage 較長、較慢。Reranker 同時忙於另一個 release
而需等鎖時，剩下的時間可能不足，該輪會保留合併順序並回報 `rerank_timeout`。

## 完整 catalog 的資料與快取量測

先固定 metadata snapshot、CSV／PDF 資源選取、解析政策及來源／模型身分，再
量測完整 catalog。下載、解析、索引與向量完成是不同階段；CSV 欄名或 PDF 摘要
可用不代表全文已索引。分母及略過原因見 [資源摘要](RESOURCE_PROFILES.md)，
重用規則見 [catalog cache](CATALOG_CACHE.md)。

建置使用獨立且長期保存的 product state，由部署流程安排新 catalog 的消費者
驗收與切換。向量 export 只會在同一個 state 下尋找，因此新 state 的第一次
新版完整 catalog 仍要正常建立，不能假設會自動找到其他實驗的快取。

| 比較 | 應保存的證據與解讀 |
|---|---|
| 第一次完整建置 | dataset／資源／可用摘要／chunk 數、下載與解析狀態分布、各階段與外層總耗時、索引及 export 占用空間。模型是否暖機另記錄。 |
| 完全相同 catalog 再執行 | `catalog_reused` 及跳過的工作；這是整份 catalog 重用，不能當成逐文件向量命中率。 |
| 同一 state 下建立新版 catalog | `vector-reuse/complete.json` 的 reused／new documents；命中率為 reused 除以兩者總數。保持文字的 metadata 更新應沿用向量，但要核對新的 metadata、ACL 與來源。 |
| Export 可保存範圍 | `vector-cache/manifest.json` 的 `cached_count`、`skipped_size_limit_count`、`record_bytes`；略過不代表資料未索引。現有 skip 計數合併單筆與總量上限，不能聲稱已分辨原因。 |
| 實際向量工作 | 各 pass 的 before／done／pending／progress、`no_op` 與 `elapsed_seconds`。新版全部命中時仍可能有一次合法 no-op pass，不能只靠 pass 數判斷是否重新 embedding。 |

向量 pass 時間包含協調與等待，不是純 embedding 時間；CLI 的完整稽核時間也
另列，不混入 API `timing_ms`。先以完整快照量測再估交付時間，小型命中或有限
資源樣本不能保證全量能在指定時限內完成。新 catalog 仍須用相同查詢集驗收，
逐文件重用正確並不等於搜尋品質通過。

CPU 回歸測試：

```bash
python3 -m unittest tests.unit.quality.test_evaluator tests.unit.quality.test_cli \
  tests.unit.quality.test_batches tests.unit.quality.test_batches_cli -v
```
