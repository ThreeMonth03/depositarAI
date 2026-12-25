# 紀錄與事件

網站伺服器和搜尋 API 會以 JSON 格式寫入請求紀錄和搜尋事件。這一頁說明你如何追查一次搜尋、各欄位的意思，以及網站會保留訪客輸入的哪些文字。保留期限請見[訪客資料](../operations/visitor-data.md)。

<a id="follow-one-request"></a>

## 追蹤這次請求

每個回應都有 `X-Request-ID` 標頭。入口、網站伺服器和搜尋 API 都會記下同一個 ID，讓你串起一次搜尋的紀錄。使用 k3s 的網站可以參考[追蹤這次請求](../operations/alarms.zh-TW.md#follow-one-request)的指令。

各程式會寫入兩種紀錄。

- **請求紀錄**記下收到什麼請求、如何結束。這裡不會出現問題的內容。
- **搜尋事件**記下訪客找什麼，以及搜尋是否找到資料。

訪客同意後，網站才會另外保留[訪客提供的搜尋紀錄](#shared-searches)，記下搜尋過程中的每個步驟。

<a id="request-lines"></a>

## 請求紀錄

每行都有 `event`、`route`、`status`、`duration_ms` 和 `request_id`。同一個請求可以有多行紀錄。每個請求結束時都會寫入 `request`，其餘事件只在特定情況下出現。

| `event` | 意思 |
| --- | --- |
| `request` | 請求已結束。 |
| `queue` | 搜尋需要排隊。 |
| `busy` | 目前沒有空位，回應為 429。 |
| `degraded` | 改用[一般搜尋](limits.md#when-many-people-search)。 |
| `rate_limit` | 同一位訪客或同一個網路已有搜尋在排隊。 |
| `quota` | 對話或搜尋次數已達上限。 |
| `cancel` | 訪客在收到回應前離開。 |
| `redis_health` | 已檢查儲存對話的服務，或無法連線到該服務。 |
| `upstream_503` | 網站伺服器收到搜尋 API 的 503 回應，其中沒有 `X-Request-ID` 標頭。 |
| `challenge` | 入口檢查訪客是否已通過驗證。 |

入口的程式也會寫入這類紀錄。`challenge_passed`、`challenge_failed`、`challenge_retry`、`challenge_rejected` 和 `challenge_error` 表示瀏覽器驗證的結果。`deny` 表示入口拒絕請求，`unavailable` 表示後方的程式沒有回應。如果連線在回應前中斷，`status` 會是空值。

請求紀錄的 `source` 是訪客網路的代碼，讓你找出來自同一個網路的紀錄。各程式用自己的隨機金鑰產生代碼，金鑰只存在記憶體中，最晚一天就會更換。因此這個代碼只能用來比對同一個程式一天內的紀錄。在[搜尋事件](#search-events)中，`source` 則表示寫入紀錄的程式。

如果程式因錯誤而停止，紀錄會在 `exception` 寫下錯誤類型。程式碼見 [request_audit.py]。

<a id="why-a-search-failed"></a>

### 搜尋為什麼失敗

如果搜尋在查找資料集時失敗，請用 `request_id` 在搜尋 API 的紀錄中找出對應的警告。例如 `conversation_failed request_id=… stage=eligibility_unavailable` 表示 API 無法確認哪些資料集可以顯示。警告是純文字。以下三種情況，訪客都會收到相同的回覆。

| `stage` | 失敗的步驟 |
| --- | --- |
| `eligibility_unavailable` | API 無法確認哪些資料集可以顯示。請檢查下架清單。 |
| `retrieval_unavailable` | API 無法取得可用的候選資料集清單。請檢查搜尋索引。 |
| `condition_filter_unavailable` | API 無法確認候選資料集是否符合條件。請檢查索引中的條件標記。 |

只有維運網站或處理事故的人可以在主機或監控系統上查看紀錄。

<a id="search-events"></a>

## 搜尋事件

假設訪客要找 2020 年以後的水質 CSV 檔，並要求寄到電子信箱。網站伺服器會寫下這一行，以下省略部分欄位。

```json
{
  "schema_version": 1,
  "source": "bff",
  "timestamp": "2026-12-24T03:42:07.271+00:00",
  "event": "turn",
  "request_id": "5f0c9a4be1d24c7a8b7a90f3f6f3c1de",
  "turn_version": 1,
  "question_analysis": "2020 年以後的水質 CSV,寄到 [EMAIL]",
  "status": "ok",
  "applied_conditions": {
    "time": {"start": "2020-01-01", "end": null},
    "formats": {"mode": "any", "include": ["CSV"], "exclude": []}
  },
  "has_search": true,
  "relevant_count": 1,
  "duration_ms": 5310.4
}
```

搜尋事件的 `source` 表示寫入紀錄的程式。`bff` 是網站伺服器，`api` 是搜尋 API。每次搜尋，兩個程式都會寫入一筆 `turn`。只有網站伺服器知道訪客接下來做了什麼，因此由它寫入 `result_click` 和 `feedback`。

<a id="fields-of-turn"></a>

### `turn` 的欄位

| 欄位 | 意思 |
| --- | --- |
| `session_id`、`turn_version` | 對話和其中第幾次回覆。光靠這個 ID 無法開啟對話。 |
| `input_kind` | `text` 表示文字，`condition_edit` 表示修改條件列。 |
| `question_analysis` | 遮蔽部分內容後的問題 |
| `question_raw` | 原始問題，只有你開啟此設定才會寫入 |
| `status`、`reason` | 見 [API](api.md#what-comes-back)。另外還有 `error`，原因是錯誤代碼，以及 `cancelled`。 |
| `scope_outcome` | `search`、`catalog_metadata`（回答單一資料集的問題）、`out_of_scope` 或 `unsafe` |
| `scope_verdict`、`second_opinion` | 只有 API 會寫入，分別是主題判斷模型和回答模型的判斷。沒有主題判斷模型時，第一個欄位依照第二個欄位填寫。 |
| `scope_override` | 訪客在遭到拒絕後仍選擇搜尋。 |
| `plan_action` | `new_search`、`refine`、`ask_about_identified_record` 或 `needs_file_contents` |
| `applied_conditions` | 搜尋採用的條件 |
| `dataset_ids` | 搜尋結果。網站伺服器依照頁面順序列出。 |
| `has_search` | 這次回覆有搜尋結果，即使清單是空的。 |
| `relevant_count` | [符合主題](results.md#what-counts-as-relevant)的資料集數量 |
| `timing_ms`、`duration_ms` | [每個步驟](limits.md#where-the-time-goes)和整個請求所花的毫秒數 |

如果 `scope_verdict` 的值不是 `search`，但 `status` 是 `ok`，就表示原本遭到拒絕的問題經過回答模型判斷或訪客選擇後，仍然進行了搜尋。

<a id="one-plan-or-two"></a>

### 一次或兩次搜尋規劃

API 的 `turn` 中，`model_calls.planner` 可能是 `{"attempts":2,"queue_ms":1400,"service_ms":3800}`。這表示兩次規劃共等了 1.4 秒，使用模型 3.8 秒。`planner_retry_reason` 說明為什麼 API 要再問一次。只問一次時，值為 `null`。

| 原因 | 第一次回覆 |
| --- | --- |
| `unreadable reply` | 程式無法讀取搜尋計畫。 |
| `topic from elsewhere` | 主題可能來自資料集標題。 |
| `refused beside titles` | 資料集標題可能讓模型拒絕搜尋。 |
| `refinement without a change` | 搜尋計畫沒有改變原有的搜尋。 |

API 也會分別統計 `scope`、其他 `answer` 呼叫、`embedding` 和 `rerank`。呼叫可以同時進行。等待失敗也算一次，並計入等待時間。缺少一次測量時，該項總計為 `null`。網站伺服器沒有自己的測量值。Grafana 顯示規劃時間的第 95 百分位數，並依原因統計第二次規劃的次數。

<a id="clicks-and-ratings"></a>

### 點擊與評價

| 欄位 | 意思 |
| --- | --- |
| `session_id`、`turn_version` | 這些結果屬於哪一次回覆 |
| `action` | `result_click`、`helpful`、`not_helpful` 或 `not_relevant` |
| `dataset_id`、`rank` | 資料集和它在頁面上的位置。評價整份回覆時，兩者都是 `null`。 |
| `previous_action` | 訪客更改評價時，記下先前的評價。 |

<a id="other-lines"></a>

### 其他紀錄

- `overview` 記下請求摘要的次數。網站會先檢查訪客身分和回覆版本，過期的請求不會留下紀錄。用 `session_id` 和 `turn_version` 比對摘要與搜尋。每次重試都有自己的 `request_id` 和 `outcome`，可能是 `busy`、`cancelled`、`unavailable`、`none`（回覆為空）或 `shown`（已將句子送到頁面）。
- 同一行的 `sentence_counts` 依[原因](results.md#why-a-sentence-is-missing)統計草稿句數。檢查未執行或 API 未提供數字時為 `null`，空物件表示沒有草稿。如果資料集在檢查後下架，網站會保留數字，但不會送出任何句子。
- `app_event_drops` 統計遺失的事件。搜尋不會等到紀錄寫入才結束。等待寫入的事件太多時，後面的事件會遺失。

<a id="which-words-are-kept"></a>

## 會保留哪些文字

- **遮蔽部分文字。** 網站用 `[EMAIL]`、`[PHONE]` 和 `[TAIWAN_ID]` 取代電子信箱、電話號碼、台灣的身分證字號和居留證號碼。網站能辨識常見的寫法，無法辨識姓名或地址。
- **先檢查再記錄。** 回答模型會先判斷訪客是否可能處於危機中。如果是，兩個程式都不會寫入 `turn`。如果模型還沒回答，例如網站忙碌時，問題和條件都是 `null`。
- **遭到拒絕後。** 如果訪客仍選擇搜尋，且沒有模型判斷過這段文字，紀錄中就不會有這些文字。後續對話的紀錄仍可能包含其中的年份或格式。

你可以用兩個變數調整紀錄內容。請讓兩個程式使用相同的設定。

| 變數 | 預設值 | 意思 |
| --- | --- | --- |
| `DEPOSITAR_APP_EVENTS` | `1` | 設為 `0` 時，不寫入搜尋事件。 |
| `DEPOSITAR_APP_EVENTS_RAW_TEXT` | `0` | 設為 `1` 時，也會寫入原始問題。 |

使用 Helm 時，`rawQuestionEvents` 控制第二個變數。你必須先[設定刪除作業](../operations/visitor-data.md#set-up-the-deletion)才能開啟。程式碼見 [app_events.py]。

<a id="count-with-them"></a>

## 用紀錄統計

- 要算出**訪客的搜尋次數**，請統計 `source=bff` 且 `has_search=true` 的 `turn)。Grafana 分為 `text`、`condition_edit` 和 `plain`。一般搜尋只算一次，即使它是修改條件後的回覆。對於沒有這個欄位的舊紀錄，Grafana 會計算 `scope_outcome=search`、成功修改條件和改用一般搜尋的回覆。品質比例只採用有測量 `relevant_count` 的搜尋，並排除收集程式新增 `search_kind` 之前的樣本。
- 要比對兩個程式的**同一次搜尋**，請用 `request_id` 串起紀錄。
- 要比對同一次回覆的**點擊與評價**，請用 `session_id` 和 `turn_version` 串起紀錄。
- **評價**只計算最後一次。每個 `action` 加一，每個 `previous_action` 減一。

使用[監控套件][monitoring chart]時，Loki 儲存紀錄，Grafana 顯示統計數字。對於搜尋、第二次規劃和摘要，Grafana 會計入每個新時間序列的第一筆樣本。第一次收集之前遺失的事件無法還原。

<a id="shared-searches"></a>

## 訪客提供的搜尋紀錄

只看結果通常很難知道搜尋為什麼出錯。訪客可以同意讓我們保留一段對話，連同網站在這段對話中做的每個步驟。這項功能預設關閉，你可以[開啟它](../operations/visitor-data.md#let-visitors-share-a-search)。

<a id="what-a-visitor-sees"></a>

### 訪客看到什麼

1. 第一次搜尋前，訪客開啟「協助改進搜尋」並同意分享。頁面會說明保留多久。對話開始後就不能再開啟分享。
2. 頁面會顯示這份紀錄的隨機 ID。任何人都無法只靠這個 ID 透過網路開啟或刪除紀錄。
3. 選擇「撤回並刪除紀錄」會立刻停止記錄，隨後刪除紀錄。頁面會等到刪除完成才顯示已刪除。
4. 對話結束或重新載入頁面後，訪客無法再從頁面刪除紀錄。這時訪客會寫信到隱私權頁面上的信箱，告訴你紀錄 ID，由你刪除。即使沒有收到請求，排程也會在期限到時刪除紀錄。

分享不會改變搜尋結果。每個網路每天可以分享一段對話。刪除紀錄或 Cookie 都不會重設次數。

<a id="what-a-record-contains"></a>

### 紀錄包含什麼

每份紀錄是一個資料夾，一則訊息一個檔案，內容包括以下項目。

- 訪客輸入的原始訊息，未遮蔽任何文字，以及訊息前後的條件
- 兩種搜尋找到的資料集、重新排序後的順序，以及各資料集符合哪些條件
- 每個步驟是否執行、失敗或略過，以及花了多久
- 摘要中每句話保留或刪除的原因
- 程式碼和資料集目錄的版本

紀錄中沒有 Cookie、金鑰或網路位址。但訪客可能輸入任何文字，因此請把每份紀錄當成私人資料。涉及危機的訊息不會記錄。

<a id="read-a-record"></a>

### 讀取紀錄

請用網站伺服器的執行帳號，執行目前版本的[工具](../operations/install.md#get-the-code-and-the-tools)。`trace_root` 是 Helm 設定 `trace.hostPath` 下的 `records` 資料夾。`record_id` 是 `inspect` 輸出中的 `shared_search_id`，也就是訪客看到的 ID。

```sh
python3 scripts/depositarai.py search-traces inspect --root "$trace_root"
python3 scripts/depositarai.py search-traces replay --root "$trace_root" --session "$record_id"
```

`inspect` 列出紀錄、結束時間和缺少的內容。`replay` 用表格列出每則訊息第一個失敗的步驟，讓你知道哪裡出錯。回覆的品質要另外判斷。

| 其他指令 | 用途 |
| --- | --- |
| `export --session ID --output DIRECTORY` | 將一份紀錄複製到只有你可以讀取的新資料夾 |
| `quality` | 將紀錄和[預期結果](quality.md#check-replies)比對 |
| `delete --session ID` | 刪除一份紀錄 |
| `prune` | 刪除所有到期的紀錄。網站伺服器和主機上的排程都會自動執行。 |

只有寫入紀錄的網站伺服器停止後，紀錄才會顯示 `complete`。請勿為此重新啟動網站。如果指令失敗，會印出 `trace_operation_failed` 並以代碼 2 結束。常見原因是資料夾權限有誤。請檢查資料夾，勿放寬權限。

工具只讀取同一版本的格式。舊紀錄請用當時寫入紀錄的程式碼讀取。各版本的格式都可以刪除。

<a id="what-you-must-delete-yourself"></a>

### 你必須自行刪除的資料

**排程只會刪除 `trace_root` 裡的紀錄。** 你從紀錄產生的資料也有訪客的文字，請自行刪除以下項目。

- `export` 和 `quality` 的輸出資料夾及所有副本
- `quality` 用的計畫，因為其中也有訪客的訊息
- 失敗或中止的指令留下的檔案

請在紀錄到期前刪除這些資料。如果訪客撤回同意，請立刻刪除。指令會在 `expires_at` 顯示到期時間。請勿備份。

<a id="limits-of-a-record"></a>

### 紀錄的限制

[limits.py] 中的 `TraceLimits` 列出所有限制和預設值。網站伺服器從同名變數讀取設定，例如 `WEB_TRACE_TTL_SECONDS`。Helm 套件使用預設值。如果你用其他設定啟動網站伺服器，請將設定寫入權限為 0600 的 JSON 檔案，再用 `--limits` 將檔案傳給指令。

網站不會截短內容來符合限制。訊息太大時，網站會略過部分步驟，並在紀錄中註明。如果仍然太大，就會略過整則訊息，紀錄中會留下一個缺口。

公開入口用 `trace-allowance-key` 產生的代碼，統計各網路分享了多少段對話。如果你更換這個金鑰，所有網路都能立刻再次分享。

[request_audit.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/request_audit.py
[app_events.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/app_events.py
[limits.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/trace/limits.py
[monitoring chart]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md

<!-- English: e8a2f84e76dd -->
