# 搜尋與回饋事件

Conversation API 與網站 BFF 將每筆事件寫成一行 UTF-8 JSON 到 stdout。
這些事件供維護者分析搜尋品質和使用者回饋。存取紀錄沿用既有的
[請求查詢機制](../../SECURITY.md#investigate-website-abuse)。

## 程序設定

| 環境變數 | 預設值 | 行為 |
| --- | --- | --- |
| `DEPOSITAR_APP_EVENTS` | `1` | `0` 停止該程序的搜尋與回饋事件並省略寫入佇列 |
| `DEPOSITAR_APP_EVENTS_RAW_TEXT` | `0` | `1` 在事件另附提問原文。分析欄位持續遮蔽符合格式的電子郵件、電話及臺灣身分證字號 |

停用事件時，搜尋和回饋端點照常運作。
對每個 API 或 BFF 程序設定相同值即可統一收集行為。集中收集時，逐筆事件最長保存
一年（365 天），包含啟用時附加的提問原文及另行遮蔽的分析欄位。

## 第 1 版事件欄位

每筆記錄有 `schema_version`（整數 `1`）、`timestamp`（UTC ISO 8601）、
`source`（`api` 或 `bff`）及 `event`。搜尋與互動事件另有
`request_id` 和 `session_id`。對話識別碼由伺服器為該次對話導出，
不包含網頁存取憑證。未帶對話識別碼的直接 API 呼叫使用 `null`。

| `event` | 專屬欄位 |
| --- | --- |
| `turn` | `input_kind`（`text` 或 `condition_edit`）、`question_analysis`、設定啟用時的 `question_raw`、`scope_verdict`、`second_opinion`、`scope_outcome`、`scope_override`、`plan_action`、`plan_reason`、`status`、`reason`、`http_status`、`applied_conditions`、`dataset_ids`、`relevant_count`、`timing_ms`、`duration_ms`、`turn_version` |
| `result_click` | `turn_version`、`action`（`result_click`）、`dataset_id` 和 `rank` |
| `feedback` | `turn_version`、`action`（`helpful`、`not_helpful` 或 `not_relevant`）、`dataset_id` 和 `rank`（回答回饋為 `null`）、替換回饋時的 `previous_action` |
| `app_event_drops` | 自程序啟動累計的 `app_events_dropped_total`、`queue_drops_total`、`write_failures_total` |

`scope_outcome` 記錄完成的搜尋（`search`）、資料集說明回答（`catalog_metadata`）
或範圍拒絕（`out_of_scope` 或 `unsafe`）。沒有可判定結果時為 `null`。
`scope_verdict` 是範圍判定的第一次結果（`search`、`out_of_scope` 或 `unsafe`）。
`second_opinion` 記錄規劃模型對同一句話的判斷（`nothing`、`forbidden`、`distress` 或
`data`），`failed` 表示沒有可用的回答。這兩欄只有 `source=api` 的紀錄才有值，沒有詢問時為
`null`。`scope_verdict` 不是 `search` 而 `status` 為 `ok`，表示原本的婉拒改成了搜尋。

規劃模型回答過，而且不是 `distress`，紀錄才會保存提問文字和 `applied_conditions`。
沒有回答的回合（例如忙碌或詢問失敗）這些欄位為 `null`，`input_kind` 仍為 `text`。
使用者按下「仍要搜尋」時，沿用第一次的判斷。之後的回合仍可能記下這句話設定的
年份、地區、格式或副檔名，但不會記下它的主題或原文。
`distress` 的回合只有一筆 `source=api` 的紀錄，`session_id` 為 `null`，因此無法連到
同一個人的其他搜尋。
回答未使用規劃時，`plan_action` 和 `plan_reason` 為 `null`。
結構化條件操作的提問欄位為 `null`。`applied_conditions` 的文字值也經過遮蔽。
`dataset_ids` 依回傳順序排列，互動的 `rank` 從 1 起算。
`relevant_count` 為 `null` 表示該回應未作相關性分級，0 表示沒有達到相關性門檻的結果。
`timing_ms` 保留引擎回應的階段計時。`duration_ms` 是該程序的測量時間。

同一對話、回合和目標只保留一項回饋。重複送出相同選項不會輸出新紀錄。
更改選項時，紀錄同時提供新選項和 `previous_action`，供統計加上新選項並扣除舊選項。
彙整歷史紀錄時，以 `(session_id, turn_version, rank)` 為回饋識別鍵。

以 `source=bff` 統計已取得搜尋對話的網頁請求，並以
`(session_id, turn_version)` 將互動連到已提交的回答。失敗或取消的搜尋版本為
`null`。私有 API 會記錄通過輸入驗證的呼叫，可用相同 `request_id` 連至 BFF
紀錄來分析各層結果。直接呼叫私有 API 的事件也會出現在 `source=api`。

每個程序最多緩衝 256 筆待寫入事件，另有一筆可能正在輸出。滿載會捨棄新事件。
背景執行緒負責遮蔽、序列化及寫入。計數器隨變更定期輸出，供日誌收集器擷取，
程序重啟會重置。集中收集限制與來源日誌的到期處理見
[觀測資料保存](../guide/operations.md#observability-retention)。
