# 讀程式碼

[English](reading-the-code.md)

這一頁寫給會 Python、用過一點 FastAPI，但沒碰過 Django 的人。先把 FastAPI 的概念對到
這個專案的寫法，再從最小的端點一路看到完整的搜尋，最後教你用除錯器停在請求中間。

專案裡有兩個 Python 服務。**BFF**（backend for frontend）是網站自己的伺服器，
**搜尋 API**（Conversation API）是它後面真正做搜尋的服務。先看過
[系統架構](architecture.zh-TW.md)會比較好懂。這一頁最好開著程式碼對照著讀。

## 開始之前

照 [Development](development.md#set-up-the-python-checkout) 準備 Python 環境。這一頁的
東西都在自己的電腦上跑，不需要模型、GPU、Docker 或網站。

連結都指到 GitHub 的 `main`。文中提到類別或函式時，在檔案裡搜尋名字就好，行數會變，
名字比較不會。

## 先認識五個詞

| 詞 | 意思 |
| --- | --- |
| ASGI | 非同步的 Python 伺服器和網站程式之間的約定。網站程式就是一個 `app(scope, receive, send)`。FastAPI 的 app 是這樣，這裡的兩個服務也是。 |
| URLconf | Django 的路徑表，一個叫 `urlpatterns` 的清單，裡面是 `path("路徑", view)`。 |
| View 類別 | 用一個類別處理一個路徑，方法名稱就是 HTTP 方法，例如 `get`、`post`。`as_view()` 把它變成 Django 能呼叫的函式。每個請求都會建立新的物件。 |
| DRF 的 `APIView` | 會把 JSON 內容放進 `request.data`，也會把 `Response(data)` 變成 JSON 的 view 類別。 |
| ADRF | 小套件，讓 DRF 的方法可以寫成 `async def`。 |

這裡只用到 Django 的一小部分。沒有 `manage.py`、沒有資料庫、沒有 ORM，也沒有後台。設定
不在常見的 `settings.py` 變數裡，而是在
[`http_server/settings.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/settings.py)
呼叫一次 `settings.configure()`。網路上的 Django 教學很多會從資料庫講起，那部分可以跳過。

## FastAPI 的寫法，在這裡是什麼

| FastAPI | 這裡 | 去哪裡看 |
| --- | --- | --- |
| `app = FastAPI()` | `application([...])`，每個服務有自己的路徑表 | [`http_server/application.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/application.py) |
| 裝飾器 `app.get("/healthz")` | `path("healthz", Health.as_view())` | 兩個服務的 `app.py`，`create_app` 裡 |
| 處理請求的函式 | view 類別裡的 `async def get(self, request)` | 任何 view |
| `methods=["GET"]` | 類別上的 `http_method_names = ["get"]`，其他方法回 `405` | 任何 view |
| 參數寫 Pydantic 模型 | 方法開頭自己呼叫 `Model.model_validate(request.data)` | `SessionView.post` |
| `return {...}` | `return Response({...})` | 任何 view |
| `response_model=` | BFF 的 `WebsiteView.finalize_response` 把每個回覆過一次公開的 Pydantic 模型 | [`public_reply.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py) |
| `HTTPException` 和例外處理 | 共用父類別的 `handle_exception` | `PrivateView`、`WebsiteView` |
| `Depends(...)` | `as_view(...)` 的參數，或函式裡的變數 | [沒有 Depends 怎麼辦](#no-depends) |
| `request.state` | `request.scope["state"]`，在 Django 之前就填好 | `BoundaryMiddleware`、`WebBoundary` |
| `app.add_middleware(...)` | 用一個 ASGI 類別把 app 包起來 | 同上 |
| `lifespan=` | `application(..., lifespan=...)` | `create_app` |
| `TestClient(app)` | `ASGITestClient(app)` | [`tests/support/asgi_client.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/asgi_client.py) |
| `uvicorn main:app` | `uvicorn depositarai.website_backend.app:create_app --factory`，由 uvicorn 呼叫 `create_app()` 取得 app | [BFF 的 Dockerfile](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/docker/web/Dockerfile) |
| 自動產生的 `/docs` | 沒有。文件是手寫的 | [Conversation API](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/API.md)（英文） |

檢查資料都用 Pydantic，這一點和 FastAPI 一樣。

兩個服務的路徑表都在 `app.py` 接近最後的地方，從那裡看起：

| 服務 | 檔案 | 路徑 |
| --- | --- | --- |
| BFF | [`website_backend/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/app.py) | `healthz`、`api/access`、`trace-policy.json`、`api/session`、`api/turn`、`api/overview`、`api/interactions` |
| 搜尋 API | [`api/conversation/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py) | `healthz`、`metrics`、`v1/version`、`v1/eligibility`、`readyz`、`v1/turn`、`v1/overview` |

## 最小的端點：`/healthz`

搜尋 API 的路徑表長這樣：

```python
# src/depositarai/api/conversation/app.py，create_app() 裡
app = application(
    [
        path("healthz", Health.as_view()),
        path("metrics", eligibility_metrics, {"settings": settings}),
        path("v1/version", Version.as_view(service_settings=settings)),
        # …
    ],
    lifespan=lifespan,
    failure_response=internal_error,
)
return BoundaryMiddleware(
    app, key_file=settings.key_file, max_body_bytes=16 * 1024
)
```

處理它的類別只有四行：

```python
class Health(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]

    async def get(self, _request):
        return Response({"status": "ok"})
```

其他功能都來自父類別。由下往上看：

| 類別 | 出自 | 加了什麼 |
| --- | --- | --- |
| `View` | Django | `as_view()`，並依 HTTP 方法找到對應的函式 |
| `APIView` | DRF | `request.data`、`Response`、`handle_exception` |
| `AsyncAPIView` | ADRF | 可以寫 `async def` |
| `APIView` | [`http_server/views.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/views.py) | 只收送 JSON，關掉 DRF 自己的登入、權限和限速 |
| `PrivateView` | `api/conversation/app.py` | 把錯誤換成搜尋 API 的格式 |

關掉 DRF 的權限檢查，不代表沒有檢查。金鑰和內容大小在更前面就檢查了，請求到 Django 時
已經通過。

### 一個 `GET /healthz` 經過哪些地方

1. uvicorn 呼叫 `create_app` 回傳的東西，也就是包在最外面的 `BoundaryMiddleware`
   （[`api/shared/middleware.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/middleware.py)）。
2. 它給請求一個編號，擋掉格式不對的內容，並檢查服務金鑰。只有 `/healthz` 和 `/metrics`
   不用金鑰。
3. `http_server/application.py` 的 `Application` 把請求交給 Django。
4. 唯一的 Django middleware，`ApplicationMiddleware`，指定這次要用哪張路徑表。
5. Django 找到 `healthz`，建立一個新的 `Health` 物件。
6. DRF 看到是 `GET`，呼叫 `get`。
7. `{"status": "ok"}` 變成 JSON 送回去。

第 4 步為什麼需要？Django 平常整個程式只有一張路徑表。測試會在同一個程式裡同時開兩個
服務，如果共用一張表，後開的會蓋掉先開的。所以每個請求進來時，才決定用哪一張。

### 下一個：`/v1/version`

這個 view 需要設定值，可以看到東西怎麼傳進去：

```python
class Version(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]
    # Not ``settings``: DRF views read their framework settings from it.
    service_settings: Settings | None = None

    async def get(self, request):
        settings = self.service_settings
        # …
```

路徑表寫 `Version.as_view(service_settings=settings)`，Django 就把它放到每個新物件上。
類別裡要先寫好 `service_settings = None`，因為 `as_view()` 只接受已經存在的名字。不能叫
`settings`，那個名字 DRF 自己要用。

想看這兩個端點實際執行，跑
[`test_conversation_boundary.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/api/conversation/test_conversation_boundary.py)
裡的 `test_public_liveness_and_authenticated_current_endpoints`，方法在
[後面](#trace-with-a-test)。

<a id="no-depends"></a>

## 沒有 `Depends` 怎麼辦

FastAPI 每個請求都會處理一次 `Depends`。這裡只在 `create_app` 執行時接好一次，有兩種寫法：

- **寫在 `as_view` 裡**：`Turn.as_view(engine=engine, events=events, ...)`。
- **把類別寫在函式裡**：類別直接用外面函式的變數。BFF 的 `TurnView` 就寫在 `create_app`
  裡面，`SessionView` 寫在 `_session_view(...)` 裡面。

測試要換成假的東西，就傳給 `create_app`，作用和 `app.dependency_overrides` 一樣：
BFF 是 `create_app(settings=None, upstream=None, sessions=None, trace_sink=None)`，
搜尋 API 是 `create_app(settings=None, backend=None, queue=None)`。

每個請求自己的資料放在 `request.scope["state"]`：

| 名稱 | 誰放的 | 內容 |
| --- | --- | --- |
| `request_id` | [`http_server/abuse.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/abuse.py) 的 `RequestAudit` | 請求編號，紀錄和錯誤訊息都用它 |
| `access`、`owner`、`public_entry` | BFF 的 `WebBoundary` | 檢查過的訪客身分，以及是不是從公開入口來的 |
| `edge_identity`、`key_file` | BFF 的 `WebBoundary` | 檢查入口身分的物件和金鑰檔，整理回覆時會用到 |

## 四種方法都有的端點：`/api/session`

它管理瀏覽器的搜尋 session，也就是「這個人現在搜尋到哪裡」。

| 方法 | 做什麼 | 網頁什麼時候呼叫（[`session.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts)） |
| --- | --- | --- |
| `POST` | 開一個 session。可以選擇分享搜尋紀錄給維護者。 | 第一次搜尋之前，`submit` |
| `GET` | 看分享的狀態。帶 `X-Search-Turn` 時，找回沒收到的回覆。 | `pollTraceStatus`，以及 `web/src/api/turn.ts` 的 `sendTurn` |
| `PATCH` | 取消分享，內容只能是 `{"capture": false}` | `withdrawCapture` |
| `DELETE` | 清掉，重新開始 | `reset` |

`POST` 簡化後是這樣：

```python
async def post(self, request):
    choice = CaptureChoice.model_validate(request.data)
    # …
    access = request.scope["state"]["access"]
    store = captured if choice.capture else sessions
    # …
    opened = await store.open(
        access.principal.owner,
        network=access.network,
        capture=choice.capture,
        consented_at=utc_now(),
    )
    # …
    token, session = opened
    reply = {
        "token": token,
        "version": 0,
        # …
    }
    return Response(reply)
```

1. **檢查內容。** `CaptureChoice` 不接受多出來的欄位，也不會自動轉型。不合就丟出 Pydantic 的
   `ValidationError`，由 `WebsiteView.handle_exception` 變成 `422`。
2. **看是誰。** `access` 是前面檢查好的身分。session 屬於這個人，別人拿到 token 也不能用。
3. **選放哪裡。** 有分享的可能放在另一個地方，第一次讀可以先不管。
4. **開 session。** 拿到隨機的 token。放不下時會丟出 `SessionError`，變成錯誤回覆。
5. **回覆。** `finalize_response` 用 `PublicSession` 再檢查一次，只留下公開的欄位。這就是
   這裡的 `response_model`。

另外三個方法都很短，token 用 `_token(request)` 從 `Authorization: Bearer` 取得。

### session 存在哪裡

| 類別 | 什麼時候用 |
| --- | --- |
| [`Sessions`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/sessions.py) | 沒有設定 Redis 時，例如測試。放在記憶體裡。 |
| [`RedisSessions`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/redis_sessions.py) | 正式網站。放在 Redis，BFF 重開也還在。 |

後者繼承前者，方法都一樣，先讀 `Sessions` 比較簡單。
[`test_website.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/website_backend/test_website.py)
的 `test_turn_limit_stale_version_and_busy` 列出它會拒絕哪些情況：輪數用完、輪次不對、
上一個請求還沒做完。

## 跟著一次搜尋走

搜尋會經過兩個服務。每一步的意義在[系統架構](architecture.zh-TW.md)，這裡只說在哪個函式。

### 在 BFF

檔案都在 `src/depositarai/website_backend/`。

| 步驟 | 函式 | 檔案 |
| --- | --- | --- |
| 1. 收到 `POST /api/turn` | `TurnView.post` | `app.py` |
| 2. 檢查內容：是打字，還是按鈕改條件 | `_user_turn` | `app.py` |
| 3. 標記 session 忙碌，檢查 `version` | `_turn` | `app.py` |
| 4. 加上之前的條件，組成給搜尋 API 的請求 | `_upstream_turn` | `app.py` |
| 5. 呼叫搜尋 API，存下結果 | `admitted_turn`、`_commit` | `turn.py` |
| 6. 帶著服務金鑰送出 `POST /v1/turn` | `Upstream.turn` | `upstream.py` |
| 7. 整理成網頁看得到的回覆 | `finalize_response`、`browser_turn` | `app.py`、`public_reply.py` |

第 4 步用的 `TurnRequest` 是搜尋 API 定義的 Pydantic 模型。BFF 直接匯入，所以兩邊的格式
不會不一樣。

### 在搜尋 API

檔案都在 `src/depositarai/api/`。

| 步驟 | 函式 | 檔案 |
| --- | --- | --- |
| 8. 檢查服務金鑰 | `BoundaryMiddleware` | `shared/middleware.py` |
| 9. 檢查內容，開始處理 | `SlotSearch.post`、`Turn.run` | `conversation/app.py` |
| 10. 排隊，排不到就做簡易搜尋 | `ConversationEngine.turn`、`_admit_turn`、`_run` | `conversation/engine.py` |
| 11. 找出句子裡的時間、地點、格式，編上號碼 | `_planned`、`read_mentions` | `conversation/turn/mentions.py` |
| 12. 判斷是不是在找資料，再請模型說明每個號碼的用途 | `_judge`、`_propose` | `conversation/scope.py`、`conversation/turn/ask.py` |
| 13. 把模型的回答套進搜尋條件 | `_commit`、`apply_roles` | `conversation/turn/apply.py` |
| 14. 開始搜尋 | `execute_search` | `conversation/execute/search.py` |
| 15. 找、篩選、重排，做成卡片 | `RetrievalEngine.search` | `retrieval/engine.py` |
| 16. 關鍵字和向量一起找，再合併 | `retrieve_with_embedding`、`_reciprocal_rank_fusion` | `retrieval/pipeline.py` |
| 17. 回覆 | `SlotSearch.respond` | `conversation/app.py` |

從 `ConversationEngine.turn` 開始，只跟著它呼叫的方法走，需要時再打開其他函式。兩個線索：

**階段的名字。** 程式用 `observe_stage("Read")`、`"Check"`、`"Propose"`、`"Commit"` 標出
每個階段，搜尋時是 `"retrieval"` 和 `"rrf"`。搜尋這些字就能找到位置。

**呼叫模型和索引。** 全部經過 `backend.call(名稱, 內容, 期限)`，在
[`shared/backend.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/backend.py)
裡用另一個執行緒執行，超過期限就放棄。看名稱就知道去了哪裡：

| 名稱 | 在哪裡處理 | 呼叫 |
| --- | --- | --- |
| `scope` | `worker.py` 的 `run` | 範圍模型 |
| `conversation_` 開頭的五個 | `conversation/worker.py` 的 `dispatch` | 回答模型 |
| `retrieve` | `retrieval/index.py` 的 `search` | OpenSearch 和向量模型 |
| `rerank` | `worker.py` 的 `run` | 重排模型 |

第 11 到 13 步在[條件怎麼從訊息裡讀出來](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CONVERSATION_PLANNING.md)（英文）
有完整的例子。摘要的路比較短：BFF 的 `OverviewView`、`turn.py` 的 `admitted_overview`，再到
搜尋 API 的 `OverviewEngine.overview`。

## 新增一個端點

例如要加一個公開的 `/api/example`，下面每個地方都要改：

1. [`website_backend/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/app.py)：
   寫 view，在 `create_app` 加 `path(...)`，再把路徑加進 `_WEB_ROUTES`。漏了最後一步會回 `404`。
   如果是 `GET`，還要把路徑加進 `_admit` 裡的 `access_check`。瀏覽器對自己的網站送 `GET` 時
   不會帶 `Origin` 標頭，沒帶的請求只有列在那裡的路徑能通過，其他一律回 `403`。只有不會改動
   任何資料的 view 才能加進去。
2. [`public_models.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py)：
   寫出回覆有哪些欄位，加進
   [`public_reply.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py)
   的 `PUBLIC_RESPONSES`，並在 view 上設定 `public_reply`。
3. [`edge_assets.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/edge_assets.py)：
   加一行 `route(...)`。這一步最容易漏：BFF 的測試都會過，但正式網站的入口回 `404`。
4. [`http.conf`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/web-nginx/http.conf)
   和 [`abuse.conf`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/edge-tls/abuse.conf)：
   設定它在紀錄裡屬於哪一類。
5. [`endpoints.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/endpoints.ts)：
   從網頁呼叫它。

做完第 2 步，重新產生網頁用的 TypeScript 型別：

```sh
PYTHONPATH=src python3 -B -m scripts.ci.web.export_web_schema |
  (cd web && node generate-contract.js /dev/stdin)
```

最後跑下面的測試。其中幾個測試列著所有路徑和回覆欄位，要把新的加進去才會通過：

```sh
make test TESTS="tests/website_backend tests/deployment/public_entry"
```

如果搜尋 API 也要新的路徑，再改三處：
[`conversation/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py)
的 view 和 `path(...)`、
[`middleware.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/middleware.py)
的 `ROUTE_CLASSES`，以及
[`upstream.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/upstream.py)
裡呼叫它的方法。

<a id="trace-with-a-test"></a>

## 用測試停在請求中間

測試會在同一個程式裡建立真正的 app，只把慢的或外部的東西換成假的，所以不用開伺服器。
在專案根目錄、啟用環境後，跑一個測試（`-k` 後面是名字）：

```sh
python -m pytest tests/website_backend/test_website.py -k test_new_session_uses_public_fields
```

想停在裡面看，就在 `website_backend/app.py` 的 `SessionView.post`，
`CaptureChoice.model_validate` 的下一行加上 `breakpoint()`，再跑一次：

```text
(Pdb) p choice
CaptureChoice(capture=False, notice_version=None)
(Pdb) p sorted(request.scope["state"])
['access', 'edge_identity', 'key_file', 'owner', 'public_entry', 'request_id']
(Pdb) c
```

`p` 印出值，`n` 執行下一行，`s` 走進函式，`c` 繼續執行。看完記得刪掉 `breakpoint()`。

搜尋 API 也可以這樣看，假的模型在
[`dataset_fixtures.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/dataset_fixtures.py)
的 `ConversationHTTPFixture`。

## 建議的順序

1. 搜尋 API 的 `/healthz`：路徑、view、最外層的檢查。
2. `/v1/version`：設定怎麼傳進 view。
3. `/api/session`：檢查內容、訪客身分、公開的回覆、session。
4. 一次搜尋，照上面兩張表。
5. `src/depositarai/conditions/` 和 `src/depositarai/catalog/`：有哪些條件、條件怎麼對上資料集、讀資料集清單。
6. 最後才是 k3s：先看 [`deploy/k3s/chart/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/chart)
   的 `workloads.yaml`，再看[部署與維護](operations.md)。

`src/depositarai/operations/`（部署和每日更新的工具）和 `scripts/ci/`（檢查用的程式）先不用看，
要改到的時候再讀。
