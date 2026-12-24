# 系統架構

depositar AI 幫人在 [depositar](https://data.depositar.io) 找公開資料集。你用自己的話說想找什麼，網站把這句話整理成搜尋條件（主題、資料涵蓋的時間、檔案格式等等），再列出符合的資料集。接著可以繼續補充，例如「只要 CSV」。另外還會有一段 AI 摘要，每句話都標明出自哪個資料集。

這一頁說明系統有哪些部分、它們怎麼合作，以及為什麼這樣設計。想對照程式碼，接著看[讀程式碼](reading-the-code.zh-TW.md)。

## 整體長什麼樣子

系統分成兩條路：

- **搜尋**：有人在網頁上搜尋時，負責回答。
- **準備資料**：每天把 depositar 的資料整理好，給搜尋使用。

兩條路只在兩個地方碰頭：搜尋索引，和一份整理好的資料集清單（catalog bundle）。

```text
搜尋

  瀏覽器：React 網頁
     |
     |  HTTPS
     v
  入口：Nginx、Anubis、APISIX ---------------------> 額度用的 Redis
     |
     v
  網站的 Nginx
     |  提供網頁檔案，把 /api/* 往後轉
     v
  網站伺服器（BFF）：Django + DRF -----------------> session 用的 Redis
     |
     |  帶著服務金鑰
     v
  搜尋 API（Conversation API）：Django + DRF
     |
     +--> 範圍模型、回答模型（Ollama，GPU）
     +--> 重排模型（GPU）
     +--> 把問題轉成向量的模型（Ollama，CPU）
     +--> OpenSearch 索引 <-----------------------------+
     +--> 資料集清單（唯讀）<---------------------------+
                                                        |
準備資料                                                |
                                                        |
  depositar 的 CKAN API                                 |
     |  下載資料集說明                                  |
     v                                                  |
  資料集說明，加上選用的 CSV 欄位與 PDF 文字            |
     |  切段、算向量、寫入索引                          |
     v                                                  |
  放在備用位置的新清單與新索引 -------------------------+
     （每日更新確認沒問題後才切過去）
```

圖裡的名詞：

| 名詞 | 意思 |
| --- | --- |
| BFF | Backend for frontend，只為一個前端服務的伺服器。它記住每個人的搜尋進行到哪裡，並代替網頁去呼叫後面的服務。 |
| Django、DRF | Django 是 Python 的網站框架。DRF（Django REST Framework）讓它方便收送 JSON。這裡還用了 ADRF，讓處理請求的方法可以寫成 `async`。 |
| Conversation API | 真正做搜尋的服務。只有 BFF 能呼叫它。 |
| Ollama | 在自己的機器上執行語言模型的程式。 |
| OpenSearch | 搜尋引擎。可以用關鍵字找（BM25），也可以用向量找意思相近的。 |
| Catalog bundle | 整理好、不再更動的資料集清單。它的 SHA-256 說明現在用的是哪一版。 |
| Slot | 一整套搜尋 API，固定搭配一份清單和一份索引。新資料先放進備用的 slot。 |

## 按下搜尋之後

一次搜尋會送出兩個請求。第一個拿回資料集，第二個才要 AI 摘要，所以不必等摘要寫完就能看到結果。

### 拿到資料集

1. 網頁打開時，先用 `GET /api/access` 問目前能不能搜尋。第一次搜尋前，用 `POST /api/session` 開一個 session，拿到一組 token，之後的請求都帶著它。
2. 按下搜尋，網頁送出 `POST /api/turn`，內容是你打的字，以及這是第幾輪（欄位叫 `version`）。
3. 請求先到入口。Anubis 檢查瀏覽器有沒有通過驗證，沒有的話要先算一道小題目，用來擋大量的機器人。APISIX 認出是哪位訪客，並檢查三種額度：每個人、每個網路、全站。
4. BFF 檢查請求來自自己的網頁、訪客身分和 token 都對，再看 `version` 是不是目前這一輪。這樣重送的或晚到的舊請求，不會蓋掉新的結果。
5. BFF 把之前的搜尋條件加進去，帶著服務金鑰呼叫搜尋 API 的 `POST /v1/turn`。
6. 搜尋 API 讓請求排隊。每個人同時只能有一個請求，每個網路也只能有一個在等，所以一個網路塞不滿整條隊伍。隊伍滿了就改做**簡易搜尋**：不用 GPU 上的模型，直接拿原句去找，並在回覆裡註明。連這個也排不進去，才回 `429`，請你稍後再試。
7. 範圍模型判斷這句話是不是在找資料，回答模型同時也看一次。兩個都認為不是，才會婉拒；第一輪被婉拒時，還可以按「仍要搜尋」。如果有人寫到想傷害自己，網站不搜尋，改顯示固定的求助電話。
8. 程式先找出句子裡的時間、地點、格式和其他條件，編上號碼。回答模型不會自己寫條件，它只說這是新的搜尋還是補充、主題是什麼，以及每個號碼的用途，例如「要符合」或「排除」。條件不清楚或互相矛盾時就不使用，並告訴你是哪一個。如果看不出想找什麼資料，網站會問你。
9. 核對過的條件存成新的搜尋狀態。
10. OpenSearch 同時做兩種搜尋：關鍵字和向量，兩種都套用同樣的時間與格式條件。接著用 RRF（reciprocal rank fusion）合併：資料集在每份名單上得到 `1 / (60 + 名次)` 分，加起來排序。兩邊都排在前面的，就會更前面。
11. 重排模型（reranker）把問題和前幾名逐一對照，重新打分數。它太忙或太慢時，就用上一步的順序。
12. 搜尋 API 回傳資料集、新的條件和提醒。BFF 存下條件，只留下可以公開的欄位，再交給網頁。

### 拿到摘要

1. 有找到相關資料集時，BFF 會先記下「這一輪可以要摘要」。網頁接著呼叫 `POST /api/overview`，只能說是第幾輪、要哪種語言，不能指定要摘要哪些資料集。
2. BFF 排隊後呼叫 `POST /v1/overview`。每一輪只能要一次。
3. 回答模型挑出最符合的資料集，用幾個字說明各自有什麼。
4. 程式只留下說明裡的一句，並檢查裡面有沒有聯絡方式、連結、別的資料集名稱，以及資料裡查不到的數字、格式或名稱。它不檢查意思對不對。最後由程式組成句子：名稱、時間和格式取自資料，只有說明來自模型。摘要最多三句。

每個欄位的細節在 [Conversation API](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/API.md)（英文）。

## 每個部分負責什麼

| 部分 | 負責 |
| --- | --- |
| React 網頁 | 搜尋框、進度、條件、資料集卡片和摘要 |
| 入口 | Nginx 限制連線數和速度，Anubis 檢查瀏覽器，APISIX 認訪客並計算額度 |
| 網站的 Nginx | 提供網頁檔案，把 `/api/*`、`/healthz` 和 `/trace-policy.json` 轉給 BFF |
| BFF | 管理搜尋 session，檢查來源和身分，只讓固定的公開欄位出去 |
| Session Redis | 存搜尋 session。開啟 30 分鐘後失效，最多 20 輪。 |
| Conversation API | 理解問題、搜尋、排序、寫摘要。它自己只留短暫的快取，搜尋狀態由 BFF 每次帶來。 |
| 模型 | 範圍、回答、重排和向量模型，各自在自己的容器裡 |
| OpenSearch | 放資料集索引 |

<a id="why-bff"></a>

### 為什麼網頁和搜尋 API 中間要多一台伺服器

網頁也可以直接呼叫搜尋 API，但那樣每個人的瀏覽器都得有金鑰，任何人打開開發者工具就看得到。所以金鑰放在 BFF。另外兩件事也只有它適合做：記住每個人目前的搜尋條件，讓網頁沒辦法送出假的條件；以及決定哪些欄位可以離開網站。搜尋 API 因此完全不必管瀏覽器的事。

### 誰有哪些密碼

| 誰 | 有什麼 | 用來 |
| --- | --- | --- |
| 瀏覽器 | session token 和 Anubis 的 cookie | 說明自己是哪個 session，通過入口檢查 |
| APISIX | 入口金鑰、額度 Redis 的密碼、產生訪客身分用的密鑰 | 標記通過入口的請求，計算額度 |
| BFF | 服務金鑰、session Redis 的密碼、入口金鑰 | 呼叫搜尋 API、存 session、確認身分是入口給的 |
| Conversation API | 服務金鑰，以及只能查自己那份索引的 OpenSearch 帳號 | 只接受 BFF 的請求，查索引 |
| 每日更新 | OpenSearch 管理帳號、服務金鑰、可以建立備用服務並切換流量的 Kubernetes 帳號 | 建好、檢查、再切到新資料 |

### 瀏覽器碰得到什麼

瀏覽器只碰得到入口。經過入口能拿到的，是網頁檔案，以及 `/api/access`、`/api/session`、`/api/turn`、`/api/overview`、`/api/interactions`、`/healthz` 和 `/trace-policy.json`。搜尋 API、模型、OpenSearch 和兩個 Redis 都碰不到，因為有兩道關卡：

- Kubernetes 的網路規則預設全部擋掉，只開放列出來的組合。只有 BFF 能連搜尋 API，只有搜尋 API 能連模型和 OpenSearch。
- 搜尋 API 除了 `/healthz` 和 `/metrics`，每個路徑都要服務金鑰。

入口的設計見[公開入口與額度](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md)（英文）。

## 資料怎麼來

搜尋用的是某個時間點的資料，不是 depositar 當下的內容。每天更新一次。

| 階段 | 做什麼 |
| --- | --- |
| 下載說明 | `depositarai sync` 從 depositar 的 CKAN API 下載公開的資料集說明，存成一份新的清單。它不會動到正在使用的索引。 |
| 讀檔案內容（選用） | `depositarai profile-resources` 事先下載挑選過的 CSV 和 PDF，取出欄位名稱和一部分文字。搜尋當下不會下載或讀取檔案。 |
| 建索引 | 把每個資料集的文字切成小段，每段算一個向量，寫進新的 OpenSearch 索引。沒變的資料集沿用算過的向量。 |
| 每日更新 | 每天 19:30（UTC）開始。有影響搜尋的變動，才建一套新的並切過去。 |
| 下架 | 每小時檢查一次有沒有資料集改成不公開或被刪除。搜尋 API 每次都看這份名單，所以下架不必等重建索引。 |

搜尋結果的單位是整個資料集。時間和地點條件看的是資料集填寫的涵蓋範圍，不是檔案內容。沒填時間的資料集，如果標題寫了民國年（例如「114年」），就用標題的年份。要下載檔案或看授權，請到資料集的原始頁面。

### 換上新資料時，搜尋不會中斷

做法叫 blue-green：新的一套先在旁邊啟動，準備好了再一次切過去。

1. **檢查**：現在用的是哪個 slot？沒有影響搜尋的變動就到此為止。一次少了太多或變了太多資料集，就停下來等維護者看。
2. **建立**：做出新的清單和索引，在另一個 slot 啟動搜尋 API。舊的照常回答。
3. **確認**：等新的 slot 回報就緒，而且用的是正確的資料。
4. **切換**：在 20:40（UTC）開始的五分鐘內再檢查一次，然後改掉 `conversation-api` 這個 Service 的 selector。Kubernetes 的 Service 是固定的名字，selector 寫著它要找哪種標籤的程式。改這一處，之後的搜尋就都到新的那套。
5. **確認或還原**：檢查切換後的結果，有問題就改回去。成功的話，舊的那套留到下次更新。

延伸閱讀：[事先讀取檔案內容](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/RESOURCE_PROFILES.md)（英文）、[資料多新、下架多快](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)（英文）。

## 在哪裡執行

整個網站在一台主機上，用 k3s 管理。Kubernetes 是管理容器的系統：你告訴它要有哪些程式、各用多少資源，它負責啟動，壞了就重開。k3s 是它的精簡版。

所有設定寫在一份 Helm chart，也就是一組 Kubernetes 設定的範本：[`deploy/k3s/chart/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/chart)。先看裡面的 `workloads.yaml`，每個容器用多少 CPU 和記憶體、開哪個 port 都在那裡。

Pod 是 Kubernetes 啟動程式的單位，裡面有一個或多個容器：

| Pod | 裡面是什麼 |
| --- | --- |
| `public-edge` | 入口：Nginx、APISIX、Anubis |
| `web-nginx` | 網站的 Nginx |
| `web` | BFF |
| `conversation-api` | 正在使用的搜尋 API |
| `scope-model`、`answer-model`、`reranker` | 用 GPU 的模型 |
| `filtered-embedding` | 把問題轉成向量的模型，用 CPU |
| `opensearch-search` | OpenSearch |
| `session-redis`、`quota-redis` | session 和額度 |

容器映像由 CI 從 [`deploy/docker/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/docker) 建立，掃描過漏洞後放上 GitHub，發行時主機再下載。模型檔放在主機上，所以平常執行不必連到外面。每日更新和每小時的下架檢查，是主機上的 systemd 排程。

平常要做的事見[網站的日常維運](operations.zh-TW.md)，第一次啟動見[安裝](operations/install.md)，排程見[每晚更新](operations/nightly-refresh.md)（後兩頁是英文）。

## 為什麼這樣選

### 用 Django，不用 FastAPI

以後可能需要使用者登入，Django 已經有現成的。兩個服務共用 `src/depositarai/http_server/` 的 HTTP 設定。處理請求的方法都是 `async`，模型很慢時可以逾時或取消。討論在 [#838](https://github.com/ThreeMonth03/depositarAI/issues/838)。

### 用 REST，不用 GraphQL

只有一個網頁會用這些 API，路徑也不多。一次搜尋要跑好幾個模型，不是隨意組合欄位的查詢。入口按路徑計算額度，GraphQL 只有一個路徑，反而要另外設計怎麼算。

### 還沒有資料庫

資料集清單在檔案和 OpenSearch，session 和額度在 Redis，紀錄在監控系統，目前沒有東西需要資料庫。如果以後有登入，計畫是用 PostgreSQL 和 Django ORM。

### 模型都在自己的機器上

訪客打的字不會送到外面的模型服務。這個專案不使用中國公司開發的模型，也不使用以那些模型為基礎的模型。

| 用途 | 模型 | 開發者 |
| --- | --- | --- |
| 判斷是不是在找資料 | Ministral 3 | Mistral AI |
| 理解問題、翻譯、摘要 | gpt-oss 20B | OpenAI |
| 轉成向量 | EmbeddingGemma 2（270M） | Google |
| 重排 | Llama Nemotron Rerank 1B v2 | NVIDIA |

要換模型，照[換模型的步驟](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#change-a-model)做。

### 用 Pydantic 檢查資料，不用 DRF 的 serializer

專案裡本來就到處用 Pydantic。BFF 送出請求和搜尋 API 收到請求時，用的是同一個類別，所以格式只寫一次。

## 接著看什麼

| 想知道 | 看 |
| --- | --- |
| 一個請求在程式碼裡怎麼走 | [讀程式碼](reading-the-code.zh-TW.md) |
| 每一步在哪個檔案 | [Code map](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CODE_MAP.md)（英文） |
| 網頁和 BFF 之間的格式 | [Search website](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/SEARCH_WEBSITE.md#browser-http-contract)（英文） |
| 問題怎麼變成搜尋條件 | [步驟和例子](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CONVERSATION_PLANNING.md)（英文） |
| 環境、測試和檢查 | [Development](development.md)（英文） |

<!-- English: 23cca3f43a9a -->
