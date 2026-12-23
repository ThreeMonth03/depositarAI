# 搜尋容量與排隊

本頁說明一個 release 同時能處理多少搜尋、超過時使用者看到什麼、哪些設定可以調整，
以及怎麼在測試站量測。實際量到的數字留在對應 Issue／PR，不寫在這裡。

## 容量模型

GPU 上的規劃模型與 reranker 是瓶頸。每個 API worker 預設同時執行一輪 AI 搜尋。
API 保留一個等待位置給私有搜尋。公私請求各自依到達順序執行，兩邊都在等待時，
先接手最早排隊的公開請求，再交替服務。隊伍收不下或等太久的搜尋改做一般搜尋
（`degraded`），只用 CPU 上的關鍵字與向量檢索。

```mermaid
flowchart LR
    B[瀏覽器] -->|搜尋 429 busy：自動重試，公眾入口退回額度| W[網站 BFF]
    W -->|X-Depositar-Client／Client-Network| Q[API 等待隊伍]
    Q -->|預設一次一輪| G[GPU 模型與 reranker]
    Q -->|收不下或等太久| P[一般搜尋：BM25 與向量，CPU]
```

| 項目 | 預設 | 行為 |
|---|---|---|
| 同時執行 | 1 輪 | 由 Helm values 的 `aiConcurrency.max_inflight_turns` 決定。 |
| 等待位置 | 4 個 | 公開搜尋最多占 3 個等待位置。每個 client 最多占一個位置（排隊或執行中）；入口回報來源網段時，同一網段也只占一個等待位置。 |
| 等待上限 | 30 秒 | 計入原本 120 秒的搜尋總期限；BFF 125 秒、代理 130 秒、瀏覽器 135 秒的期限不變。 |
| 超過上限 | 一般搜尋 | 隊伍已滿、同一 client 已有搜尋在排隊／執行、同一網段已有搜尋在排隊，或等待逾時時，立即改做一般搜尋，回 200 與 `status: "degraded"`。 |
| 一般搜尋 | 2 輪 | `PLAIN_SEARCH_SLOTS`；每個網段（沒有網段時每個 client）同時最多 1 輪。只用原文查詢，不套條件、不重新排序、不產生 AI 摘要，也不改變搜尋條件。若這輪只是回答「是」確認起訖順序，或只表示不限時間，改搜被回答的原句（確認起訖時已排好順序），不只搜「是」這類字。滿了或同一網段已有一般搜尋在跑，才回 429 `busy`（附 `Retry-After`）。 |
| `Retry-After` | 2～30 秒 | 近期每輪搜尋秒數的加權平均，無條件進位；尚無紀錄時為 2 秒。 |
| 網站 BFF | 不排隊 | 只限制同時開著的上游請求（預設 10 個），避免超過 API server 的 16 個連線；其餘交給 API 判斷，不會兩層排隊。 |

估算方式：若一輪搜尋約需 *t* 秒，滿載時每分鐘約完成 60／*t* 輪；排在第 *k* 位的搜尋
約等 *k*·*t* 秒才開始。以 *t* ≈ 7 秒為例，第 4 個等待位置約等 28 秒，接近等待上限。

排隊中的搜尋在 30 秒內取得名額才開始，否則改收到一般搜尋結果。開始後仍受
120 秒總期限約束。
只有一個 client 持續送搜尋時，另一個 client 通常只需等它目前那一輪，
約一輪搜尋的時間後開始。

單輪設定下，未快取的 `/readyz` 排在等待中的搜尋之前，最多等 4 秒讓執行中的那一輪結束；
等不到就回 503（`Retry-After: 2`），不會因搜尋持續湧入而永遠排不到。readiness 成功後快取
30 秒。多輪設定下 readiness 使用獨立請求位，等候共用 embedding 槽最多四秒。
容量造成的 503 不應觸發自動重啟或 GPU 修復。

AI 摘要另有一個名額，由網站的公平隊伍分配：最多 4 個等待、每個 owner 與每個來源網段各
一個位置、最多等 15 秒，所以同一網段的許多身分輪流時只占一個位置。每輪搜尋最多一次摘要，
所以摘要數量也受搜尋額度限制。等待 15 秒加上摘要的 35 秒上游期限，仍在代理的 130 秒內。

## Client 身分

網站 BFF 在每輪搜尋的私有 API 請求加上 `X-Depositar-Client`。它是 64 位 hex 的 HMAC，
金鑰是 BFF process 啟動時產生的亂數：

- 公眾入口：以 `guest:<id>` 或 `user:<id>` owner 計算，同一 owner 的 session 共用一個位置。
- 私有模式：沒有入口身分，以每個搜尋 session 的隨機 id 計算，每個 session 一個位置。
- API 看不到 subject 或 session token；BFF 重啟後產生的鍵與先前無關。

公眾入口另以 `X-Depositar-Client-Network` 告訴 BFF 來源網段，值是標準寫法的 IPv4 /24
或 IPv6 /48。BFF 只在入口金鑰驗證通過時採用它，
格式或前綴長度不符、重複，或匿名模式缺少它，就拒絕這個請求（401）；再以同一把亂數金鑰把網段算成 HMAC，用同名 header
送給 API，所以 API 看不到位址。同一網段的多個 owner 只占一個等待位置。私有模式不讀這個
header，行為與先前相同。

瀏覽器送來的同名 header 不會轉送：APISIX 會先刪掉，BFF 自己建立上游請求，私有 API 只接受
帶 service key 的呼叫。沒有 client header 的可信直接呼叫（例如 release probe）共用同一個位置。

限制：公平性只和身分一樣可靠。更換 cookie 的訪客會得到新的 owner，須由入口的限速與
共用池額度約束；私有模式下開多個 session 的 client 也會占多個位置。隊伍只在單一 API
process 內有效，多個 worker 或 release 不共用同一條隊伍。切換期間兩個 release 共用同一個
reranker，排序以有上限的等待與重問排隊，見
[兩個 release 共用 reranker](PRODUCT_LIFECYCLE.md#兩個-release-共用-reranker)。

## 使用者看到什麼

| 情況 | 畫面 |
|---|---|
| 在 API 隊伍中等待 | 與搜尋中相同的進度畫面；超過 10 秒提示「同時搜尋的人較多時會依序處理」。 |
| 隊伍收不下或等太久 | 回覆「目前使用人數多，先顯示一般搜尋結果；條件與 AI 摘要暫不套用，原搜尋條件維持不變。」結果上方標示「一般搜尋」與保留的條件，不顯示 AI 摘要。這輪計入額度與 20 輪上限。 |
| 收到 429 `busy`（一般搜尋也已滿） | 一般送出時，私有模式與公眾入口都會顯示「正在等候搜尋名額」及預計幾秒後重試。每輪最多自動重試 3 次，每次最多等 15 秒再加至多 0.5 秒的隨機延遲，從送出起算 60 秒內停止重試。私有搜尋若在斷線重送時收到 `busy`，後續重送沿用約 10 秒的重連預算。 |
| 自動重試後仍忙碌 | 顯示忙碌說明、倒數與「重試這次搜尋」，條件不變。 |
| AI 摘要忙碌 | 所有模式都自動重試（摘要請求不計額度），之後才顯示「再試一次」。 |

公眾訪客入口在 APISIX 以 HTTP 請求計算搜尋與 session 建立額度。
`busy` 表示 API 或網站沒有開始這輪搜尋，入口會退回這次請求計入的額度，所以自動重試不會
耗盡訪客的小額度；完成、失敗與逾時的搜尋照常計數。退回只認網站以入口金鑰簽出的證明，
瀏覽器無法偽造，詳見[公眾入口的配額語意](PUBLIC_ACCESS.md#控制範圍與配額語意)。
`/api/overview` 沒有計數器，AI 摘要遇到 `busy` 時在所有模式都自動重試。
額度、送出頻率、session 已滿與 `session_busy` 不自動重送。
私有搜尋的連線中斷與 502／503 依[網站的輪次核對流程](../SEARCH_WEBSITE.md#session-state-and-error-handling)復原。

## 調整

### 同時處理幾個搜尋

Helm values 的 `aiConcurrency` 有五個值：

| 欄位 | 範圍 | 作用 |
|---|---|---|
| `max_inflight_turns` | 1–4 | API 同時處理幾輪 AI 搜尋。 |
| `scope_slots` | 1–2 | 同時送幾個請求給判斷範圍的模型（scope）。 |
| `answer_slots` | 1–2 | 同時送幾個請求給 answer 模型。規劃、翻譯和摘要都用它。 |
| `scope_ollama_parallel` | 1–2 | scope 的 Ollama 同時算幾個請求。 |
| `answer_ollama_parallel` | 1–2 | answer 的 Ollama 同時算幾個請求。 |

`scope_slots` 和 `answer_slots` 不能大於同一個模型的 Ollama 平行數。重排和向量各固定一個。

**目前五個值都是 1。** 測試站試過改成 2，結果同一張卡上的請求互相搶運算，每一輪都變慢，
四個人同時搜尋時，反而有更多人等不到完整回答。想讓更多人同時得到完整回答，要加 GPU。
換了硬體再量一次：先只提高 `max_inflight_turns`，再一次調一個模型，兩個值一起改。
調回來時順序相反。改 scope 或 answer 會讓那個模型重新載入，搜尋會中斷一下。

模型有空時，不同網段輪流用，同一網段先到先用。請求逾時的時候，API 不知道模型是不是還在算：

- 前三個值都是 1 時，立刻讓下一個請求進來。它可能要在 Ollama 裡再等一下。
- 前三個值有一個大於 1 時，最多再等五秒。還是沒有結果，就先當作這個位置被占用。占用多久
  依輸出上限估計：每個 token 一秒，再加 30 秒。

兩種情況都會在日誌記下 `model_completion_unconfirmed` 和占用的秒數。

### 等待和期限

下列等待與期限是原始碼常數，修改後須建立新 release。

| 常數 | 位置 | 注意 |
|---|---|---|
| `SEARCH_WAITING` | `src/depositarai/api/shared/admission.py` | 位置數 × 一輪秒數應約等於等待上限，否則後段位置常會逾時。 |
| `SEARCH_WAIT_SECONDS` | 同上 | 必須明顯小於 `TURN_DEADLINE_S`，保留足夠的執行時間。 |
| `PLAIN_SEARCH_SLOTS` | 同上 | 一般搜尋同時執行的上限，用來限制 OpenSearch 與 CPU embedding 的負載。 |
| `TURN_DEADLINE_S` | `src/depositarai/api/conversation/context.py` | 從抵達 API 起算；要低於 BFF 的 125 秒上游期限。各層期限的先後由 `tests/deployment/test_request_layers.py` 檢查。 |
| `WAIT_SECONDS` | `src/depositarai/api/shared/readiness.py` | 加上 25 秒 backend 期限須小於 readiness 請求的 30 秒。 |
| `UPSTREAM_TURNS` | `src/depositarai/website_backend/app.py` | 預設為 API 可接受數量的兩倍；與 readiness、摘要合計須低於 API 的 16 個連線。 |
| `OVERVIEW_WAITING`、`OVERVIEW_WAIT_SECONDS` | `src/depositarai/website_backend/app.py` | 摘要隊伍的位置與等待上限；等待加 35 秒摘要期限須小於代理的 130 秒。 |
| `BUSY_RETRY_*` | `web/src/api/turn.ts` | 搜尋與 AI 摘要在所有模式自動重試的次數、單次等待與總時間。 |

增加 API worker 不會擴大同一條隊伍，而是另開一條互不知道的隊伍，並可能讓 GPU 同時處理
多輪搜尋。請維持單 worker，用 Helm values 的 `aiConcurrency` 調整容量。

## 每輪延遲

API 的 `timing_ms` 先以 `queue` 記錄入列到開始執行的等待時間，`total` 為取得名額後
到產生回覆的時間。進入模型流程的回合依序通過 `scope`、`conversation_plan`，確認主題後才視需要
執行 `conversation_translate`。這兩項與 AI 摘要共用 answer 槽，預設同時執行一項。
每一句輸入的文字也用 answer 槽執行 `conversation_second_opinion`，與 `scope` 同時開始，
通常約 0.4 秒，最多等 10 秒。它與 `scope` 使用不同的 GPU，所以大部分時間會重疊。訪客額度、請求限速和
搜尋隊伍都在 `scope` 之前檢查，所以大量送出離題的句子，不會比一般搜尋占用更多資源。
檢索用最終主題及已驗證的跨語言詞召回候選（`search_retrieve`）。同一批查詢文字的
CPU embedding 可與 OpenSearch 關鍵詞檢索重疊。每個 API process 只為一個檢索使用額外
的執行緒。兩路共用檢索期限，任一路失敗或逾時就停止安排後續請求，重疊名額保留到
在途工作收尾。該名額忙碌時，其他檢索照原順序執行。向量檢索使用該批 embedding，
融合依原查詢文字順序取每個文字的關鍵詞、向量排名。套用條件時先比對封存的欄位值
（`search_condition_states`），再排序（`search_rerank`）。

Each API process keeps up to 2,048 validated rerank scores in memory and drops
the least recently used first. Scores belong to one verified website session
and expire with it. The cache key also holds the catalog manifest, the reranker
model and its revision, the full rank query and the exact passage sent to the
model. Refining a condition retrieves and checks the candidates again. Once the
reranker has returned scores to the process, later turns in the same session
send only the passages without a score. Ranking uses the existing rerank slots,
and all batches and busy retries share the 8-second limit.

The cache ends with its process, so a new API release starts with an empty one.
Replacing only the reranker leaves the API and its cache running. Restart the
API as well if the new reranker scores differently for the same model revision.

排序器在同一請求內依序處理每批最多 4 筆段落，每筆截斷至 512 tokens，再向右填充至
批內最長長度。每個查詢與段落配對各自計分。若多筆批次發生 CUDA 記憶體不足，從該批
第一筆開始逐筆重試，餘下段落也逐筆執行。每個 micro-batch 依排隊順序取得 GPU 推論槽，
完成後釋放，逐筆重試也各自取槽。6 秒推論預算從首次取槽起算，包含後續排隊，且受
8 秒請求期限限制。首次取槽後，比較剩餘時間與完整批次數乘以單批估計的結果，
並計入最後一個未滿的批次。之後每批開始前再檢查該批的估計。排序器依批次筆數分開
記錄最近 120 秒內最多 32 批的實測耗時，取第 95 百分位作為估計，限制在
0.05 至 3 秒之間，無樣本時使用 0.75 秒。整組估時持續拒絕請求達 30 秒時，
允許一次只套用單批檢查的探測請求，以重新取樣。
GPU forward 無法安全搶占。估計偏低時，允許已開始的 forward 跑完，期限外最多再占用
一個 micro-batch。若推論卡住，由 watchdog 回收程序。
驗收時用相同題組核對排序，並在雙 release 負載下量測最長批次的 GPU 顯存峰值。

調整 reranker 映像時依 [k3s release 交易與容量預檢](../guide/operations.md#k3s-release-transaction)
升級，並依 [k3s release 回退](../guide/operations.md#k3s-release-rollback)回復。

沿用舊映像時，API 並送排序請求仍由同一把 GPU 鎖串行處理。沿用同 session 的分數
快取可省去重複推論，收益主要在同主題的追問。縮小冷查候選池可減少推論，但會降低
跨語言召回。

比較版本時，保持相同題組、順序、快取起始狀態與 release 並存條件。以私有 BFF 容器路徑
`POST /_depositar_operator/api/turn` 的 JSON 回覆取得各階段時間
`result.timing_ms`，並保留同輪
`result.search.rerank_status` 與 `result.search.warnings`。分開記錄首次查詢與細化查詢，
各階段報告 p50、p95、樣本數與缺值數。有排序計時的回合，將
`result.timing_ms.search_rerank` 按 `rerank_status` 分組後算 p50、p95。
`applied` 包含快取查找與各批排序。`fallback` 可能只留下最後一次排序呼叫的時間。
保留 `disabled`、`not_run` 及沒有搜尋結果的回合狀態。容量腳本的
`server_stage_median_ms` 是彙總的階段中位數，正式的分組 p50／p95 需使用逐輪回覆。
`search_retrieve` 為檢索整段經過時間，包含重疊的 embedding 和關鍵詞檢索。
`search_total` 已包含檢索、條件驗證與排序，勿與這些階段相加。兩個 release 並存時，
另記 `rerank_timeout` 警告的輪數、比例與分母。剩餘時間不足以准入或排序期限耗盡時，
排序器回 HTTP 504，對話回報 `rerank_timeout`，保留融合順序並捨棄整輪排序分數。
比較雙 release 負載時，使用測試端獨立量測記錄模型端逾時，再另列其他排序失敗。

## 量測

[`depositarai measure-search-capacity`](../../src/depositarai/operations/capacity.py) 透過網站 HTTP
模擬 1、2、4、8 個不停搜尋的 client，以及「一個 client 持續灌搜尋、另一個每隔幾秒搜尋」
的情境。一般網站回應只有整輪時間。階段統計須用私有診斷回應量測。
只在可以施加負載的測試站、事先約定的時段執行，期間不安排其他 GPU 工作。
將 `test_origin` 設為測試站 origin。

將 `capacity_report` 指向尚未存在的私有輸出檔。

```sh
python3 scripts/depositarai.py measure-search-capacity \
  --origin "$test_origin" \
  --levels 1,2,4,8 --duration 60 --overview \
  --output "$capacity_report"
```

- `--origin` 必須與網站設定的 origin 相同；實際連線位址不同時另加 `--url`。
- 公開模式的報告標示 `stage_timing: "not_measured"`（階段未量測），伺服器計時
  只統計整輪 `total`。在核准的 BFF 容器內網或私有 loopback 閘道上加
  `--private-diagnostics`，即可透過私有診斷 API 建立與清除 session、搜尋及取得
  摘要，報告會標示 `stage_timing: "private_diagnostics"` 並統計回應中的各階段耗時。
- 測試站另需 cookie 時，以環境變數 `SEARCH_LOAD_COOKIE` 提供；不接受命令列參數。
- 私有 CA 使用 `--ca-file`；不提供關閉憑證驗證的選項，也不使用環境中的 proxy。
- 每個情境最長 600 秒、最多 16 個 client；非預期錯誤累計達 `--max-errors`（預設 20）
  就停止全部 client，以結束碼 1 結束。開始前會印出最長執行時間。
- `--output` 只建立新檔（權限 600）；報告不含目標位址、token、cookie 或查詢文字。

每個情境的報告包含：

| 欄位 | 意義 |
|---|---|
| `completed_per_minute` | 每分鐘完成的 HTTP 200 搜尋（含澄清與拒絕回覆，不含一般搜尋）。 |
| `latency_seconds` | 完成搜尋從送出到收到回應的 p50、p95 與最大秒數，含 API 排隊；429 之後的等待另計為新的請求。 |
| `rejected_429_ratio` | 429 占全部搜尋請求的比例；`outcomes` 列出各狀態與錯誤碼次數，例如 `200 degraded`。 |
| `degraded`、`degraded_ratio`、`degraded_latency_seconds` | 改做一般搜尋的次數、比例與 p50／p95／最大秒數（含等待逾時前的排隊）。第一次搜尋時，如果規劃模型兩次都讀不出條件，也回 `degraded`（`reason` 為 `plan_unavailable`）；已有搜尋時則保留原本的搜尋與條件，回 503。報告不區分忙線與規劃失敗，比率異常時以 API 日誌 `conversation_degraded` 的 `cause` 分辨。 |
| `server_stage_median_ms` | API 回報的各階段中位數；`queue` 是排隊時間。 |
| `slowest_stage` | 中位數最長的元件階段（不含 `queue` 與各 total），作為瓶頸的第一個檢查點。 |
| `flood.probe` | 有人灌搜尋時另一個 client 的結果：延遲應在上面寫明的上限內，且沒有 429。 |

`slowest_stage` 只看 API 的時間分段；判斷 GPU 是否為瓶頸時，同時記錄當時的 GPU 使用率與
模型伺服器佇列。量測結果、目標 release 與比較條件記在 Issue／PR，原始報告放私有儲存。
