# 搜尋容量與排隊

本頁說明一個 release 同時能處理多少搜尋、超過時使用者看到什麼、哪些設定可以調整，
以及怎麼在測試站量測。實際量到的數字留在對應 Issue／PR，不寫在這裡。

## 容量模型

GPU 上的規劃模型與 reranker 是瓶頸。每個 API process 一次只執行一輪搜尋；
其他搜尋在 API 內一條有上限的隊伍中等待，依到達順序輪流執行。

```mermaid
flowchart LR
    B[瀏覽器] -->|搜尋 429 busy：私有模式自動重試，公眾入口由使用者重試| W[網站 BFF]
    W -->|X-Depositar-Client| Q[API 等待隊伍]
    Q -->|一次一輪| G[GPU 模型與 reranker]
```

| 項目 | 預設 | 行為 |
|---|---|---|
| 同時執行 | 1 輪 | 由 `SEARCH_SLOTS` 決定，未經量測不調高。 |
| 等待位置 | 4 個 | 每個 client 最多占一個位置（排隊或執行中），所以先到先處理就是各 client 輪流。 |
| 等待上限 | 30 秒 | 計入原本 120 秒的搜尋總期限；BFF 125 秒、代理 130 秒、瀏覽器 135 秒的期限不變。 |
| 超過上限 | 429 `busy` | 隊伍已滿或同一 client 已有搜尋在排隊／執行時立即回 429；等待逾時也回 429。都附 `Retry-After`。 |
| `Retry-After` | 2～30 秒 | 近期每輪搜尋秒數的加權平均，無條件進位；尚無紀錄時為 2 秒。 |
| 網站 BFF | 不排隊 | 只限制同時開著的上游請求（預設 10 個），避免超過 API server 的 16 個連線；其餘交給 API 判斷，不會兩層排隊。 |

估算方式：若一輪搜尋約需 *t* 秒，滿載時每分鐘約完成 60／*t* 輪；排在第 *k* 位的搜尋
約等 *k*·*t* 秒才開始。以 *t* ≈ 7 秒為例，第 4 個等待位置約等 28 秒，接近等待上限。

有人持續送搜尋時，另一個 client 的搜尋最多排在每個其他 client 各一輪之後：
最晚 30 秒內開始，否則收到附等待提示的 429；開始後仍受 120 秒總期限約束。
只有一個 client 持續送搜尋時，另一個 client 通常只需等它目前那一輪，
約一輪搜尋的時間後開始。

未快取的 `/readyz` 排在所有等待中的搜尋之前，最多等 4 秒讓執行中的那一輪結束；
等不到就回 503（`Retry-After: 2`），不會因搜尋持續湧入而永遠排不到。readiness 成功後快取
30 秒，所以最多每 30 秒占用一次名額。容量造成的 503 不應觸發自動重啟或 GPU 修復。

AI 摘要另有一個不排隊的名額；每輪搜尋最多一次摘要，所以它的數量已受搜尋的公平排隊限制。

## Client 身分

網站 BFF 在每輪搜尋的私有 API 請求加上 `X-Depositar-Client`。它是 64 位 hex 的 HMAC，
金鑰是 BFF process 啟動時產生的亂數：

- 公眾入口：以 `guest:<id>` 或 `user:<id>` owner 計算，同一 owner 的 session 共用一個位置。
- 私有模式：沒有入口身分，以每個搜尋 session 的隨機 id 計算，每個 session 一個位置。
- API 看不到 subject 或 session token；BFF 重啟後產生的鍵與先前無關。

瀏覽器送來的同名 header 不會轉送；BFF 自己建立上游請求，私有 API 只接受帶 service key
的呼叫。沒有這個 header 的可信直接呼叫（例如 release probe）共用同一個位置。

限制：公平性只和身分一樣可靠。更換 cookie 的訪客會得到新的 owner，須由入口的限速與
共用池額度約束；私有模式下開多個 session 的 client 也會占多個位置。隊伍只在單一 API
process 內有效，多個 worker 或 release 不共用同一條隊伍。

## 使用者看到什麼

| 情況 | 畫面 |
|---|---|
| 在 API 隊伍中等待 | 與搜尋中相同的進度畫面；超過 10 秒提示「同時搜尋的人較多時會依序處理」。 |
| 私有模式收到 429 `busy` | 顯示「正在等候搜尋名額」及預計幾秒後自動重試；同一請求最多自動重送 3 次，每次最多等 15 秒，從送出起算 60 秒內停止。 |
| 公眾入口收到 429 `busy` | 不自動重送。說明這次搜尋還沒開始、條件沒有修改、每次重試都會計入搜尋額度，並依 `Retry-After` 倒數，由使用者按「重試這次搜尋」。 |
| 私有模式自動重試後仍忙碌 | 顯示忙碌說明、倒數與「重試這次搜尋」，條件不變。 |
| AI 摘要忙碌 | 所有模式都自動重試（摘要請求不計額度），之後才顯示「再試一次」。 |

公眾入口（`mixed`、`login_required`）在 APISIX 以 HTTP 請求計算搜尋與 session 建立額度，
被拒絕的請求也不退回；訪客額度又很小，自動重試可能一次用完一天的額度，所以只有不計額度的
私有模式會自動重試搜尋。網站還沒取得存取模式時，也當成會計額度。`/api/overview` 沒有計數器，
AI 摘要在所有模式都自動重試。額度、送出頻率、session 已滿、
`session_busy` 與 503 在任何模式都不自動重試，由使用者決定。

## 調整

這些是原始碼常數，修改後須建立新的 release；API 與網站各自採用自己版本的值。

| 常數 | 位置 | 注意 |
|---|---|---|
| `SEARCH_SLOTS` | `search/api/shared/admission.py` | 調高前先在測試站量測 GPU 記憶體、延遲與錯誤率。 |
| `SEARCH_WAITING` | 同上 | 位置數 × 一輪秒數應約等於等待上限，否則後段位置常會逾時。 |
| `SEARCH_WAIT_SECONDS` | 同上 | 必須明顯小於 `TURN_DEADLINE_S`，保留足夠的執行時間。 |
| `TURN_DEADLINE_S` | `search/api/conversation/engine.py` | 從抵達 API 起算；要低於 BFF 的 125 秒上游期限。 |
| `WAIT_SECONDS` | `search/api/shared/readiness.py` | 加上 25 秒 backend 期限須小於 readiness 請求的 30 秒。 |
| `UPSTREAM_TURNS` | `search/web/app.py` | 預設為 API 可接受數量的兩倍；與 readiness、摘要合計須低於 API 的 16 個連線。 |
| `BUSY_RETRY_*` | `web/src/api.ts` | 自動重試的次數、單次等待與總時間：搜尋只在私有模式，AI 摘要在所有模式。 |

增加 API worker 不會擴大同一條隊伍，而是另開一條互不知道的隊伍，並可能讓 GPU 同時處理
多輪搜尋；容量要靠量測後調整上述常數，不靠增加 worker。

## 量測

[`scripts/measure_search_capacity.py`](../../scripts/measure_search_capacity.py) 透過網站 HTTP
模擬 1、2、4、8 個不停搜尋的 client，以及「一個 client 持續灌搜尋、另一個每隔幾秒搜尋」
的情境。只在可以施加負載的測試站、事先約定的時段執行，期間不安排其他 GPU 工作。

```sh
python3 scripts/measure_search_capacity.py \
  --origin https://search.example.test \
  --levels 1,2,4,8 --duration 60 --overview \
  --output /absolute/private/capacity.json
```

- `--origin` 必須與網站設定的 origin 相同；實際連線位址不同時另加 `--url`。
- 測試站另需 cookie 時，以環境變數 `SEARCH_LOAD_COOKIE` 提供；不接受命令列參數。
- 私有 CA 使用 `--ca-file`；不提供關閉憑證驗證的選項，也不使用環境中的 proxy。
- 每個情境最長 600 秒、最多 16 個 client；非預期錯誤累計達 `--max-errors`（預設 20）
  就停止全部 client，以結束碼 1 結束。開始前會印出最長執行時間。
- `--output` 只建立新檔（權限 600）；報告不含目標位址、token、cookie 或查詢文字。

每個情境的報告包含：

| 欄位 | 意義 |
|---|---|
| `completed_per_minute` | 每分鐘完成的 HTTP 200 搜尋（含澄清與拒絕回覆）。 |
| `latency_seconds` | 完成搜尋從送出到收到回應的 p50、p95 與最大秒數，含 API 排隊；429 之後的等待另計為新的請求。 |
| `rejected_429_ratio` | 429 占全部搜尋請求的比例；`outcomes` 列出各狀態與錯誤碼次數。 |
| `server_stage_median_ms` | API 回報的各階段中位數；`queue` 是排隊時間。 |
| `slowest_stage` | 中位數最長的元件階段（不含 `queue` 與各 total），作為瓶頸的第一個檢查點。 |
| `flood.probe` | 有人灌搜尋時另一個 client 的結果：延遲應在上面寫明的上限內，且沒有 429。 |

`slowest_stage` 只看 API 的時間分段；判斷 GPU 是否為瓶頸時，同時記錄當時的 GPU 使用率與
模型伺服器佇列。量測結果、目標 release 與比較條件記在 Issue／PR，原始報告放私有儲存。
