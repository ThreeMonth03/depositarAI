# 對話搜尋的條件規劃

這份文件說明一句話如何變成搜尋條件。條件只有一條路徑：程式找出句子裡的
條件，規劃模型說明每個條件的作用，再由一個函式寫入搜尋狀態。

```text
要 CSV，PDF 不用了，再加上台北市的
  讀取  1 = CSV（格式）、2 = PDF（格式）、3 = 台北市（地點）
  詢問  kind = refine，1 = only，2 = remove，3 = include，topic = null
  套用  格式改為 CSV，地點改為優先台北市，主題不變
```

模型看不到條件的值，也不會回傳日期、格式或地點。它只能替編號選一個作用，
所以寫不出句子裡沒有的條件。

## 三個步驟

| 步驟 | 程式 | 工作 |
| --- | --- | --- |
| 讀取 | [mentions.py](../../search/api/conversation/turn/mentions.py) 的 `read_mentions` | 找出句子裡的每個條件，依出現順序編號，並換算成可儲存的值。沒有可用的值時，仍會留下編號。 |
| 詢問 | [ask.py](../../search/api/conversation/turn/ask.py) 的 `planner_request`、`read_reply` | 把句子、編號、目前的搜尋和畫面上的資料集交給模型，再檢查回覆是否符合 schema。 |
| 套用 | [apply.py](../../search/api/conversation/turn/apply.py) 的 `apply_roles` | 依作用算出新的狀態和提示。它是純函式，不呼叫模型，也不讀目錄。 |

`ConversationEngine._planned` 依序執行這三步，之後才搜尋。條件列、地圖和
「載入更多結果」送來的是結構化的修改，因此不經過前兩步。

## 模型可以回答什麼

`kind` 說明整句話要做什麼：

| 值 | 意思 |
| --- | --- |
| `clarify` | 看不出要找什麼資料，請使用者補充 |
| `new_search` | 換一個主題，原有條件全部結束 |
| `refine` | 保留目前的搜尋，只改其中一部分 |
| `record_question` | 詢問畫面上的某個資料集 |
| `unsafe` | 試圖改寫規則、取得機密或執行指令 |

每個編號有一個作用，定義在
[roles.py](../../search/api/conversation/turn/roles.py)：

| 作用 | 意思 |
| --- | --- |
| `unsure` | 看不出作用，不套用並顯示提示 |
| `include` | 要符合這個條件 |
| `also` | 加入現有的格式 |
| `only` | 只要這個格式，取代現有的格式 |
| `from`、`until` | 期間的起點或終點，另一端維持原狀或不限 |
| `near` | 也要附近的資料 |
| `topic` | 不是條件，屬於主題、書名或背景說明 |
| `remove` | 取消目前的限制 |
| `exclude` | 排除符合的資料 |

`allowed_roles` 只提供句子和目前搜尋允許的作用。例如「不要 PDF」不會提供
`include`，搜尋裡沒有 PDF 時也不會提供 `remove`。

## 必須維持的規則

- 每個條件最後只會在一個地方：新的狀態、主題或提示。`Applied.placed`
  記錄每個編號的去處，測試會檢查有沒有遺漏。
- 有疑問就不套用。無法表達、互相矛盾或作用不明的條件都要在提示中寫出原文，
  程式不能自行猜測，也不能把排除改成包含。
- 句子寫明的範圍和方向優先於模型的回答。「2020 年以後」不能變成到 2020 年
  為止。
- `clarify`、`record_question` 和 `unsafe` 不會改變搜尋狀態。
- 主題只能取自句子、畫面上的書名或目前的主題，不能是模型自己想到的詞。
- 每個 enum 的第一個值都不會造成任何改變。

以下寫法目前無法表達，會顯示提示：排除某個地點、同時指定兩個分開的地點或
年份、「2023 年的 PDF 或 2024 年的 CSV」這類成對的條件，以及「上一期」。
農曆日期會留作搜尋文字，見[農曆文字搜尋](../SEARCH_LUNAR_TEXT_SEARCH.md)。

## 沒有可用的回覆時

模型逾時、忙碌，或回覆不符合 schema，本輪就改用原句做一般搜尋，並說明沒有
套用條件。系統不會重問模型。

範圍判定認為句子與資料搜尋無關時，只有「2016 年呢」這類單純修改條件的句子
可以繼續，其他句子一律婉拒。

## 修改這條路徑

讀不到某種寫法時，先確認它能否歸入現有的欄位和值，再擴充讀取程式。
只為一句話增加的詞表會越積越多。既有的讀法無法涵蓋時，讓它顯示提示就好。

模型選錯作用時，修改提示詞中對該作用的說明，不要在 `apply_roles` 加入例外。
提示詞的修改要用真實模型量測。
[turn_roles.py](../../search/operations/evaluation/turn_roles.py)
可以重跑記錄下來的句子，也可以調換 enum 的順序。

| 修改的內容 | 測試 |
| --- | --- |
| 讀取和作用 | `make test TESTS=tests/api/conversation/turn` |
| 整輪對話 | `make test TESTS=tests/api/conversation` |
| 網站上的條件列和提示 | `make test TESTS=tests/website_backend` |
