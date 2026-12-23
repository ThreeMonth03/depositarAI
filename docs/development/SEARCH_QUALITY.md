# 搜尋正確性與排序檢視

依[開發指南](../guide/development.md)安裝目前 checkout，再使用
`depositarai check-search-quality` 離線核對已取得的搜尋回應。工具重用產品的
日期與條件判定，不呼叫 HTTP、模型或 Docker，也不建立索引。適合在修改對話、
metadata 或排序程式前，保存同一組查詢的可重跑基準。

共用的計畫驗證、條件正規化與 digest 位於 `depositarai.quality.contract`，
回應核對位於 `depositarai.quality.evaluator.evaluate`。CLI 只負責有界檔案讀取、
參數與 JSON／退出碼。

## 固定查詢集

[search-quality.json](../../tests/fixtures/search-quality.json) 是可重複使用的案例計畫，
包含查詢、預期行為與相關性判讀例子。涵蓋多輪年份／格式覆寫、獨立清除條件、
明確換主題、單側日期、民國紀年、無效日期、澄清及拒絕後繼續搜尋，另有六類
固定相關性案例。模型回應與實際卡片的判讀保存在 Git 外。

先檢查計畫，再將同一份計畫與實機擷取結果一起核對：

將 `private_dir` 設為存放品質擷取、題組與報告的私有目錄。

```bash
depositarai check-search-quality --plan tests/fixtures/search-quality.json
depositarai check-search-quality \
  --plan tests/fixtures/search-quality.json --input "$private_dir/search-capture.json"
```

第一個指令只驗證計畫格式，回報 `plan_valid` 與 `plan_sha256`；不代表模型通過。
第二個指令綁定 case ID、輪次、實際查詢及預期行為。漏掉 case 或尾端輪次會保留在
報告中，列為 `turn_not_captured`，不從分母消失；改寫查詢／預期或多出未規劃輪次
則拒絕輸入。計畫摘要使用排序 JSON key 的 UTF-8 內容計算，不受縮排影響。

每個 case 建立新 session，依序送出各輪，最後清除 session。查詢失敗時保存原始
失敗結果，尚未執行的輪次留缺；不要悄悄重試或把後續輪次往前遞補。跨版本比較
使用相同計畫摘要、catalog manifest 及模型，並另外保留來源版本。
人工判讀後可以修正不合理的預期，但須更換計畫摘要、重跑兩邊，不能只修改一邊。
更新現行案例檔後，既有擷取仍須搭配當時保存的計畫；新的計畫摘要需要重新擷取。
不能改寫舊擷取中的 `expected`，將原有結果套到修正後的預期。

也可以只核對一份自行擷取的回應：

```bash
depositarai check-search-quality --input "$private_dir/search-capture.json"
```

JSON 報告寫到 stdout。退出碼 `0` 表示計畫格式有效或回應檢查通過，
`1` 表示有不符或無法核對項目，
`2` 表示輸入格式錯誤。每個 issue 都需要按回應、來源資料與部署版本定位，不能
只因一項失敗就斷言是搜尋演算法有 bug。

報告用 `summary.unmeasured_turn_count` 計算缺量測證據的輪數，
另於 `relevance_summary.evidence_missing_turn_count` 列出相關性缺證據的輪數。
全數通過時為 `passed`，有斷言失敗時為 `failed`，只有缺證據時為 `incomplete`。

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

用 `depositarai check-search-quality --plan … --input … --bundle … --manifest …` 讀取已判讀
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
`depositarai.reranker.contract.rebuild_replay()` 從證據及 bundle 重建評分配對和原始順序
的 `query`／`passages` 請求，可送給指定版本的 reranker。CPU 測試以假模型
比對原始及重建請求。歷史紀錄只有查詢雜湊、缺少版本或批次、版本／雜湊不符，
或容量不足而省略證據時，狀態為 `not_measured`，`missing` 列出缺項，
該輪不能通過相關性驗收。舊 trace 和一般網站擷取仍可核對原有的條件案例。

以 `python3 -m unittest tests.website_backend.test_website_trace` 執行 CPU 重播測試。
若重排服務未回報 digest，或快取分數與本輪使用不同模型／提示版本，該輪會省略
重播證據。

## 排序的改動怎麼評

上面的案例只檢查條件和少數幾類主題。要不要採用一個排序的改動，看的是另一組固定的
題目（[#499](https://github.com/ThreeMonth03/depositarAI/issues/499)）：

- 題目從真實的資料集反推，分成簡單、中等、困難、沒有答案和離題五層。
- 每題的候選資料集由幾種搜尋方法的前十名合併而成，再逐筆判讀有多相關，這樣新方法
  才不會因為找到別人沒找到的資料而吃虧。
- 判讀由兩個模型各自盲判，意見不同時再仲裁。**這不是人工標註**，讀數字時要記得。
- 題目分成兩份。開發集可以反覆使用；保留集只在決定採用前跑一次，寫改動的人看不到。

主要看 nDCG@10：相關的資料集有沒有排在前十名，而且排得夠前面。另外也看沒有答案的
題目有沒有老實說找不到，以及每輪要多久。題目和判讀放在 Git 外，每次的結果寫在該次
改動的 PR。

## 跨語言相關門檻

同一筆中文 metadata，用英文查詢評分會比用中文查詢低很多，而且每次差多少並不固定，
所以沒有一個跨語言的門檻可以同時留住相關的資料、擋掉無關的資料。API 改成先把主題
翻譯成資料的語言，再評分（見[結果相關性](../API.md#result-relevance)）。

翻譯會出錯，少見的拼音地名尤其容易寫成別的字，例如 Lyudao（綠島）。錯譯會影響中文
資料的召回和排序，但不會改動使用者的主題或條件。量測見
[#410](https://github.com/ThreeMonth03/depositarAI/pull/410) 和 [#421](https://github.com/ThreeMonth03/depositarAI/pull/421)。

分數的意義跟著 reranker 的版本走，所以換版本時要用開發集重新校準門檻。現在的門檻和
校準方式寫在
[schemas.py](../../src/depositarai/api/retrieval/schemas.py) 的 `RELEVANCE_FLOOR_OFFSET`。

## 標題民國年的時間證據

資料集沒有宣告涵蓋日期時，產品會讀標題裡的年份（見[身分與分類](DATA_FRESHNESS.md#身分與分類)）。
標題的年份多半是計畫或工程的年度，資料實際製作的時間可能差幾年，這類資料仍算符合
標題的年份。已經宣告日期的資料不看標題。量測見 [#431](https://github.com/ThreeMonth03/depositarAI/pull/431)。

## 跨語言檢索

只有英文 metadata 的資料和中文主題沒有共同的字，向量也常常不夠接近，文字和向量兩路
都找不到，反過來也一樣。所以每種說法都查兩路，再把所有排名以相同的權重合併：

- 中文主題另譯成英文，最多再加兩個同義詞或縮寫；其他語言的主題譯成中文。
- 合併後最多取 40 筆送 reranker，依分數保留前 20 筆。只取 20 筆時，在其中一路排得
  稍後的資料根本到不了 reranker。
- 同義詞和縮寫只用來找資料，評分用原主題或直譯。

多了英文說法的排名，偶爾會把原本找得到的中文資料擠出候選。量測見 [#435](https://github.com/ThreeMonth03/depositarAI/pull/435)。

## CPU 回歸測試

```bash
python3 -m unittest tests.quality.test_evaluator tests.quality.test_cli -v
```
