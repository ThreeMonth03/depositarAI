# 網頁使用的介面

如果你想用程式搜尋自己經營的網站，或修改網頁，可以使用這些介面。
網站伺服器會記住對話，所以你只要傳送權杖和版本號碼。

| 要求 | 用途 |
| --- | --- |
| `GET /api/access` | 用 `access_verified` 確認是否能使用網站，並取得次數限制 |
| `POST /api/session` | 開始對話，取得權杖 `token` |
| `POST /api/turn` | 搜尋或修改一項條件 |
| `POST /api/overview` | 取得上一次搜尋的摘要 |
| `GET /api/session` | 斷線後查詢搜尋結果 |
| `PATCH /api/session` | 停止分享搜尋紀錄 |
| `DELETE /api/session` | 結束對話 |

## 開始搜尋

把 `site` 換成你的網站網址。第一次搜尋的 `version` 是 0，之後請用上一次回答的版本。
如果另一個分頁先完成搜尋，舊版本會收到 409 `session_changed`。

```python
import httpx

site = "https://example.org"
with httpx.Client(base_url=site, headers={"Origin": site}, timeout=60) as page:
    token = page.post("/api/session", json={}).json()["token"]
    page.headers["Authorization"] = f"Bearer {token}"
    question = {
        "query": "找颱風路徑",
        "version": 0,
        "timezone": "Asia/Taipei",
        "locale": "zh-TW",
    }
    print(page.post("/api/turn", json=question).json())
```

搜尋或修改條件時，請用 `locale` 傳送網頁語言（`zh-TW` 或 `en`）。
如果你要分享搜尋紀錄，請在開始對話時傳送訪客讀過的同意書版本 `consent_version`。
回覆中的 `shared_search_id` 可用來申請刪除紀錄。

## 取得摘要

如果 `/api/turn` 的回覆有 `X-Search-Summary: manual`，請等訪客按下「產生 AI 摘要」。
再把 `{"version": 1, "locale": "zh-TW", "manual": true}` 傳給 `/api/overview`。
這時自動要求摘要會收到 409 `overview_unavailable`。

每次搜尋只能取得一次摘要。重複要求、已有新的搜尋，或沒有相關資料集時，也會收到
409 `overview_unavailable`。如果收到 429 `busy`，可以再試一次。

## 斷線後查詢

送出搜尋時，請加上 `X-Search-Turn` 標頭。例如第一次搜尋用 `v2:0:` 加上 32 個
從 0–9 和 a–f 隨機選出的字元。0 是版本號碼。斷線後，用同一個標頭送出
`GET /api/session`。

| 回覆 | 意義 |
| --- | --- |
| 搜尋結果 | 搜尋已完成。網站會保留回覆十分鐘。 |
| `{"status": "committed", "version": 1}` | 搜尋已完成。回覆已過期、資料集已撤下，或統計後資料集目錄或撤下名單有變動。請用這個版本繼續。 |
| `{"status": "failed"}` 和 `trace` | 搜尋已開始，但失敗了。 |
| 204，沒有內容 | 搜尋沒有開始。 |
| 429 `busy` | 搜尋還在進行，請再查一次。 |
| 409 `session_changed` | 對話已經有新的搜尋。 |

公開網站的網頁會省略 `v2:`，斷線後只查詢結果。這時 204 也可能表示搜尋失敗。

## 網站忙碌時

只要網站已經開始檢查問題的主題，`POST /api/turn` 即使回覆 429 `busy`，也會扣一次額度。
如果回覆有 `X-Depositar-Turn-Charged: 1`，請等訪客決定是否重試。
如果自動重試三次，同一個問題最多會扣四次額度。
如果這次沒有扣額度，網頁會依照 `Retry-After` 等待，最多自動重試三次。

[英文版](website-api.md)列出回覆格式和經營者使用的介面。
