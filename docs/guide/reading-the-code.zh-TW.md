# 跟著一次搜尋讀程式碼

本頁以一個問題為例，說明從輸入到顯示結果，程式依序執行哪些函式。適合想了解各個函式的作用，或想找出搜尋為何出錯的開發者，並且需要懂 Python。[運作方式](architecture.zh-TW.md)說明同一段過程，但不談程式碼，並解釋為什麼這樣設計。

<a id="five-questions-that-a-test-answers"></a>
## 測試能回答的五個問題

想知道程式為什麼這樣做，看測試往往最快。請在檔案中搜尋測試的名稱。

| 問題 | 測試 | 檔案 |
| --- | --- | --- |
| 有一個模型允許，訊息為什麼仍被拒絕？ | `test_an_overruled_refusal_leads_to_a_search_or_a_refusal` | [test_second_opinion.py] |
| 資料集改了標題，哪些內容需要重新計算？ | `test_legacy_recipe_recomputes_only_the_changed_embedding_input` | [test_vectors.py] |
| 新增一種篩選條件要改哪裡？ | `test_one_more_choice_filters_without_a_new_index` | [test_choices.py] |
| 「第二筆」是指哪一張卡片？ | `test_the_second_one_is_the_second_card_of_the_page` | [test_card_order.py] |
| 舊的摘要會出現在新的搜尋下面嗎？ | `test_a_new_turn_while_waiting_stops_the_old_summary` | [test_cancellation.py] |

## 一次搜尋的每一步

我們用「找 2016 年臺南的水質資料，只要 CSV」當例子。處理它的有兩個程式：

- **網站伺服器**負責和瀏覽器往來，並記住這次搜尋。程式碼在 `src/depositarai/website_backend`，紀錄中的 `bff` 是 backend for frontend 的縮寫，指為網頁提供服務的伺服器。
- **搜尋 API** 負責讀懂問題、找出資料集。程式碼在 `src/depositarai/api`，紀錄檔和較舊的文件稱它為 Conversation API。

### 從網頁到搜尋 API

網頁把句子送到網站伺服器，網站伺服器補上目前搜尋的主題和已套用的條件，再一起交給搜尋 API。

| 做什麼 | 函式 | 檔案 |
| --- | --- | --- |
| 訪客送出問題，還沒有 session 時由網頁先建立一個 | `submit`、`deliver` | [session.ts] |
| 網頁送出 `POST /api/turn`，網站忙碌時會重試 | `sendTurn` | [turn.ts] |
| 網站伺服器檢查請求從哪裡來 | `WebBoundary` | [boundary.py] |
| 取出這次搜尋的 session | `TurnView.post`、`_turn` | [website app.py]、[website turn.py] |
| 補上目前的主題和條件 | `upstream_turn` | [user_turn.py] |
| 向搜尋 API 送出 `POST /v1/turn` | `send_turn_and_update_session`、`Upstream.turn` | [website turn.py]、[upstream.py] |

搜尋 API 不會記住任何事。每個問題都附上目前的主題和條件，搜尋 API 回傳更新後的內容，再由網站伺服器保存。

<a id="how-the-search-api-handles-a-message"></a>
### 搜尋 API 如何處理一則訊息

一則訊息會經過幾個步驟。[flow.yaml] 依序列出這些步驟，並寫明每個步驟由哪個類別執行，以及每種結果之後接哪個步驟。摘要是另一個請求，因此有自己的清單。

[flow.py] 中的 `Piece` 是所有步驟的基底類別。每個步驟都會宣告它接受的資料（`Input`）和可能傳回的結果（`Output`）。`possible_models` 只用來在流程圖上標示步驟可能詢問的模型，不會限制步驟詢問哪些模型。若要更改流程，請修改 `flow.yaml` 中的連線，或在那裡寫上另一個類別。連線只能通往清單中更後面的步驟。搜尋 API 啟動時，會檢查每個步驟收到的資料型別是否正確。[網站也可以有自己的步驟](#add-a-step-of-your-own)，不必修改本專案。

`message` 和 `literal` 的第一列會指定兩個起點。`entry: {message: read, edit: edit}` 會將訊息交給 `ReadMessage`，將條件變更交給 `EditConditions`。畫圖時，`next` 指定每種結果會交給哪個步驟。如果有多種結果，你可以在步驟的類別中用 `usual` 標示一般搜尋會走的路線。以下是另外兩種情況：

- **網站有代理：** `JudgeMessage` 會先將訊息交給 `AskAgents`。
- **訪客詢問有幾筆資料集：** `CountCatalog` 會統計符合條件的資料集。若有條件無法核對，就會說明原因。
  若看不出要統計什麼，`no_count` 會接到 `PlainSearch`，以目前的篩選條件搜尋。
  若要停用這項功能，請刪除 `count` 這一列，以及 `plan` 的 `count` 結果。

**並非每則訊息都會經過這些步驟。** 如果 `JudgeMessage` 拒絕訊息，或判斷訪客可能想傷害自己，後面的步驟就不會收到這則訊息。排隊名額已滿時，第一個問題只會執行到 `Judged`，而且只詢問獨立的主題模型。模型允許時，就和規劃失敗時一樣，由接收 `NoPlan` 的步驟做簡易搜尋，也就是比對文字和意思，但不套用條件。適用於所有訊息的規則，應寫在網站伺服器的 [website turn.py] 中的 `send_turn_and_update_session`。

在 [Python 環境](development.md#set-up-the-python-checkout)（英文）中，以下指令會依照 `flow.yaml` 和每個類別說明的第一句話畫出流程圖。最後的檔案提供中文譯文，省略時則顯示英文：

```sh
PYTHONPATH=src python -m depositarai.api.conversation.show_flow docs/guide/flow.zh-TW.yaml
```

若要畫出自己的流程，請加上 `--folder` 和資料夾的路徑。要畫 `literal` 的流程，請設定 `SEARCH_API_LITERAL_SEARCH=1`。圖後的註解會列出你的清單沒有包含的內建步驟。

流程圖畫出所有可能的路線，但一則訊息只會走其中一條。以下測試會印出兩則訊息實際經過的步驟：

```sh
make test TESTS=tests/api/conversation/flow/test_handbook.py::test_message_paths
```

```text
read —read→ judge —judged→ plan —planned→ apply —committed→ search —reply→ ok
read —read→ judge —refused→ unsafe
```

兩次的訊息都是「氣候」，模型和搜尋索引則由事先準備好的回覆代替。箭頭上的字是該步驟傳回的結果，也就是 `flow.yaml` 中 `next` 下的其中一項。第一則訊息最後得到資料集清單。第二則訊息則假設主題模型認為內容不安全，因此 `JudgeMessage` 拒絕回答，後面的步驟都不會執行。更改本專案的步驟之後，你可以再執行一次測試，看看訊息現在會走哪條路線。

粗線表示一般搜尋的路線。排隊名額已滿時，如果主題模型接受第一個問題，搜尋引擎就會沿著虛線箭頭，以 `NoPlan` 重新開始，執行簡易搜尋。每個色框代表一個檔案，按一下步驟就能開啟該檔案。

```mermaid
---
config:
  theme: base
  themeVariables:
    edgeLabelBackground: "#ffffff"
  flowchart:
    subGraphTitleMargin:
      top: 0
      bottom: 36
---
flowchart TB
    reply(["搜尋結果或回答"]):::door
    message(["訪客送出訊息"]):::door
    message ==> step_read
    edit(["訪客更改篩選條件"]):::door
    edit --> step_edit
    subgraph steps["<b>處理訊息或條件變更</b> · MessagePiece"]
        subgraph file0["<b>理解訊息</b><br>message.py"]
            step_read["<b>ReadMessage</b><br>找出訊息中的日期、地點、格式等條件"]:::color0
            step_judge["<b>JudgeMessage</b><br>判斷網站是否可以回答<br>可能在此結束：拒絕回答<br>模型：主題模型（scope）、回答"]:::color0
            step_agents["<b>AskAgents</b><br>如果有適合的代理，就交給它回答<br>可能在此結束：已回答<br>模型：回答、向量、重排"]:::color0
        end
        subgraph file1["<b>判斷訪客要什麼</b><br>planning.py"]
            step_plan["<b>PlanSearch</b><br>決定搜尋主題和每個條件的用途<br>可能在此結束：拒絕回答<br>模型：理解問題、回答"]:::color1
            step_answer["<b>AnswerAboutDataset</b><br>回答關於頁面上資料集的問題<br>模型：回答"]:::color1
        end
        subgraph file2["<b>統計符合你問題的資料集</b><br>catalog_counts.py"]
            step_count["<b>CountCatalog</b><br>回答有幾筆資料集符合<br>可能在此結束：已回答<br>模型：回答"]:::color2
        end
        subgraph file3["<b>設定主題與條件</b><br>actions.py"]
            step_apply["<b>ApplyPlan</b><br>依照規劃更新搜尋<br>可能在此結束：缺少主題"]:::color3
            step_edit["<b>EditConditions</b><br>檢查並套用變更的條件"]:::color3
        end
        subgraph file4["<b>搜尋資料集</b><br>execute/search.py"]
            step_search["<b>Search</b><br>找出資料集、排序，並記住這次搜尋<br>模型：回答、向量、重排"]:::color4
        end
        subgraph file5["<b>直接搜尋輸入的文字</b><br>execute/plain_search.py"]
            step_plain["<b>PlainSearch</b><br>直接以訊息的文字搜尋<br>模型：向量"]:::color5
        end
    end
    step_read ==> step_judge
    step_judge ==> step_plan
    step_judge -->|網站有代理| step_agents
    step_agents --> step_plan
    step_plan ==> step_apply
    step_plan -->|詢問某筆資料集| step_answer
    step_plan -->|詢問數量| step_count
    step_plan -->|無法規劃| step_plain
    step_answer --> reply
    step_count -->|列出資料集| step_search
    step_count -->|無法計算| step_plain
    step_apply ==> step_search
    step_edit --> step_search
    step_search ==> reply
    step_plain --> reply
    step_judge -.->|排隊名額已滿| step_plain
    overview(["AI 摘要"]):::door
    reply ==> summary_collect
    subgraph summarys["<b>撰寫 AI 摘要</b> · SummaryPiece"]
        subgraph file6["<b>逐句撰寫並核對</b><br>overview/ask.py"]
            summary_collect["<b>CollectRecords</b><br>確認資料集仍然公開，並讀取內容"]:::color6
            summary_write["<b>WriteDrafts</b><br>撰寫每一句的草稿<br>可能在此結束：無法完成<br>模型：摘要"]:::color6
            summary_check["<b>CheckSentences</b><br>只保留有資料佐證的句子"]:::color6
        end
    end
    summary_collect ==> summary_write
    summary_write ==> summary_check
    summary_check ==> overview
    classDef default fill:#fff,color:#1d1d1f,stroke-width:1.5px
    classDef door fill:#1d1d1f,color:#fff,stroke:#1d1d1f
    linkStyle default stroke:#6e6e73,color:#1d1d1f
    click step_read href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/message.py" _blank
    click step_judge href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/message.py" _blank
    click step_agents href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/message.py" _blank
    classDef color0 stroke:#0066cc
    style file0 fill:#eaf3fd,stroke:#eaf3fd,color:#0066cc
    click step_plan href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/planning.py" _blank
    click step_answer href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/planning.py" _blank
    classDef color1 stroke:#8944ab
    style file1 fill:#f6edfb,stroke:#f6edfb,color:#8944ab
    click step_count href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/catalog_counts.py" _blank
    classDef color2 stroke:#b25000
    style file2 fill:#fdf1e6,stroke:#fdf1e6,color:#b25000
    click step_apply href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/actions.py" _blank
    click step_edit href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/actions.py" _blank
    classDef color3 stroke:#1a7f37
    style file3 fill:#e9f6ec,stroke:#e9f6ec,color:#1a7f37
    click step_search href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/search.py" _blank
    classDef color4 stroke:#0a7a83
    style file4 fill:#e5f5f6,stroke:#e5f5f6,color:#0a7a83
    click step_plain href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/plain_search.py" _blank
    classDef color5 stroke:#a2004f
    style file5 fill:#fdeaf2,stroke:#fdeaf2,color:#a2004f
    style steps fill:#fbfbfd,stroke:#d2d2d7,color:#1d1d1f
    click summary_collect href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/ask.py" _blank
    click summary_write href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/ask.py" _blank
    click summary_check href "https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/ask.py" _blank
    classDef color6 stroke:#0066cc
    style file6 fill:#eaf3fd,stroke:#eaf3fd,color:#0066cc
    style summarys fill:#fbfbfd,stroke:#d2d2d7,color:#1d1d1f
```

<a id="add-a-step-of-your-own"></a>
### 加入自己的步驟

網站可以有自己的步驟，不必修改本專案。檔案放在[代理的資料夾](operations/your-own-agents.zh-TW.md#the-settings)，這裡以 `~/my-site/agents` 為例。以下是 `our_datasets.py` 的完整內容，這個步驟會在 AI 摘要下方加上一行字：

```python
"""Say how many datasets of a list are ours."""

from typing import ClassVar

from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.wire.turn_replies import TurnResponse

OURS = "org-1"


class CountOurs(MessagePiece):
    """Say how many of the relevant datasets are ours."""

    Input = TurnResponse
    Output: ClassVar = {"counted": TurnResponse}

    async def run(self, turn, value):
        if value.search is None:
            return "counted", value
        # The page shows these at once, and the others after a click.
        relevant = value.search.cards[: value.search.relevant_count]
        count = sum(card.organization_id == OURS for card in relevant)
        note = (
            f"Datasets from our institute in this list: {count}"
            if turn.locale == "en"
            else f"這份清單中，由本院發布的資料集有 {count} 筆"
        )
        return "counted", value.model_copy(update={"result_note": note})
```

請將 `org-1` 換成你的機構的 `id`。向 CKAN 查詢 `/api/3/action/organization_show?id=NAME`，回覆中就有這個 `id`。

1. 將 [flow.yaml] 的 `message` 清單複製到同一個資料夾的 `flow.yaml`。沒有語言模型的網站，請複製 `literal`。你的清單會取代整份內建清單。
2. 修改清單的結尾，讓兩種搜尋的結果都經過你的步驟。`literal` 清單只需要修改 `search` 那一列的 `next`，再加上 `ours` 這一列：

    ```yaml
      - id: search
        class: depositarai.api.conversation.execute.search.Search
        next: {reply: ours}
      - id: plain
        class: depositarai.api.conversation.execute.plain_search.PlainSearch
        next: {reply: ours}
      - id: ours
        class: our_datasets.CountOurs
        next: {counted: end}
    ```

3. 進入 [Python 環境](development.md#set-up-the-python-checkout)（英文），從專案的根目錄檢查資料夾。資料夾裡也要有 `extensions.yaml`，網站沒有代理時，內容只要寫 `{}`。你應該會在 `message (flow.yaml)` 清單中看到 `ours: our_datasets.CountOurs`：

    ```sh
    python scripts/depositarai.py agents check ~/my-site/agents/extensions.yaml
    ```

4. 將測試寫入 `~/my-site/test_our_datasets.py`。[site_flow.py] 會以你的資料夾執行真正的步驟，只有模型和資料集目錄是替身。使用 `literal` 清單時，請寫成 `site_engine(…, literal=True)`：

    ```python
    from pathlib import Path

    from tests.support.site_flow import search, site_engine


    def test_the_line_counts_our_datasets(monkeypatch):
        site = site_engine(Path.home() / "my-site/agents")
        # The invented datasets are from org-1 to org-5.
        monkeypatch.setattr("our_datasets.OURS", "org-1")
        _, reply = search(site, "氣候", locale="en")
        note = "Datasets from our institute in this list: 1"
        assert reply.result_note == note
    ```

5. 在同一個位置執行測試：

    ```sh
    python -m pytest ~/my-site/test_our_datasets.py
    ```

最後，[將檔案交給網站](operations/your-own-agents.zh-TW.md#give-the-files-to-the-site)。搜尋的類別和 `depositarai.extension` 不同，每次改版都可能改變，因此更新網站前，請再執行一次測試。

步驟還可以放在其他位置，例如用來一併搜尋同義詞。[flow.py] 中的 `MessagePiece` 有完整的說明。

**步驟無法向你的其他服務查詢。** 網站只會為代理的工具開放連線。請將資料存成檔案，放在程式碼旁邊，每次更新後重新執行 `install`。

<a id="change-the-question"></a>
#### 改寫問題

[short_names.py] 會將計畫的簡稱換成全名，因此訪客輸入「WQ-7」時，網站會搜尋「water quality monitoring」。檔案中有兩個步驟。`ForSearch` 放在 `ReadMessage` 之前，因此你的代理也會讀到全名。新搜尋的 AI 摘要取得的仍是訪客原本輸入的文字，所以要由 `ForSummary` 在 `CollectRecords` 之前再換一次。請將檔案複製到你的資料夾，在 `NAMES` 填入你的簡稱和全名，並將 `flow.yaml` 中兩份清單的開頭改成這樣：

```yaml
message:
  - entry: {message: names, edit: edit}
  - id: names
    class: short_names.ForSearch
    next: {written_out: read}
  # Then all rows of message, from read on

summary:
  - id: names
    class: short_names.ForSummary
    next: {written_out: collect}
  # Then all rows of summary
```

在 `literal` 清單中，`ForSearch` 的下一步是 `topic`，而且沒有摘要。將以下測試寫入 `~/my-site/test_short_names.py`，就能檢查內建步驟和摘要取得的問題。送往索引的字詞由回答模型決定，而測試中的替身一律選「氣候」，因此也請在你的網站上實際搜尋一次：

```python
from pathlib import Path

from tests.support.site_flow import search, site_engine, summarize


def test_both_read_the_long_name(monkeypatch):
    site = site_engine(Path.home() / "my-site/agents")
    monkeypatch.setattr("short_names.NAMES", {"WQ-7": "water quality"})
    for ask in (search, summarize):
        question, _ = ask(site, "WQ-7")
        assert question == "water quality"
```

### 從句子到條件

`ReadMessage` 找出句子裡可以作為條件的詞句，`PlanSearch` 再編上號碼：

```text
1 = 2016 年（時間）   2 = 臺南（地點）   3 = CSV（格式）
```

接著，它請回答模型決定每個號碼的用途，在這個例子裡都是 `include`，並指出主題是「水質」。如果網站另外設定了[理解問題的模型](operations/models.md#let-a-small-model-read-the-questions)（英文），第一個問題就由該模型決定。模型不會自己寫出年份、地點或格式，因此無法捏造條件。

| 做什麼 | 函式 | 檔案 |
| --- | --- | --- |
| `ReadMessage` 找出這些詞句 | `read_mentions` | [mentions.py] |
| 其中，期間、檔案格式、要保留或取消的條件各由一個檔案讀取 | `_times`、`_files`、`kept_fields`、`lifted_fields` | [period_mentions.py]、[file_mentions.py]、[condition_names.py] |
| `JudgeMessage` 請兩個模型判斷這是不是在找資料 | `classify`、`asks_for` | [scope.py]、[second_opinion.py] |
| `PlanSearch` 請模型決定用途和主題 | `planner_request`、`read_reply` | [ask.py]、[reply.py] |
| `ApplyPlan` 依照用途更新搜尋 | `apply_roles` | [apply.py] |

背後的規則請見[問題如何解讀](reference/questions.md)。月份、縣市、檔案格式等詞語都放在資料夾 [words]，每種語言各有一個子資料夾。要增加或修改詞語，只要編輯這些檔案；`words/en` 裡的註解說明每個檔案的用途。

### 從條件到卡片

搜尋 API 同時用兩種方式找資料集：一種比對相同的字詞，一種比對相近的意思。兩份結果合併後，再由重排模型把最合適的排到前面。

在這個例子裡，2016 年和 CSV 是篩選條件，臺南則不是，因為問題沒有說「只要臺南」。因此，雖然它的用途是 `include`，[edits.py] 的 `_area_key` 仍會把它的值 `county:67000` 改成 `prefer:67000`。標明臺南的資料集會排在前面，後面仍可能有其他地方的資料集。

| 做什麼 | 函式 | 檔案 |
| --- | --- | --- |
| 翻譯主題，因為有些資料集只有英文說明 | `topic_forms` | [search.py] |
| 開始搜尋 | `Search.run`、`RetrievalEngine.search` | [search.py]、[retrieval engine.py] |
| 以 `retrieve` 向背景執行緒要求候選資料集 | `request_candidates` | [candidates.py] |
| 在 OpenSearch 同時進行兩種搜尋，並用條件篩選 | `retrieve_with_embedding` | [pipeline.py] |
| 合併兩份結果 | `_reciprocal_rank_fusion` | [pipeline.py] |
| 重排模型為每個資料集評分 | `rerank_candidates` | [rerank.py] |
| 搜尋 API 主要依分數排序，並捨去最後面的資料集 | `render_cards`、`ordered_rows` | [cards.py]、[ranking.py] |
| 如果訪客要找最新的資料、指定了地點，或載入更多結果，再將部分資料集移到前面 | `_ordered` | [answer.py] |
| 網站伺服器把相關且符合所有條件的資料集移到最前面 | `as_shown` | [turn_replies.py] |

最後，網站伺服器移除瀏覽器不需要的欄位（[public_reply.py] 的 `browser_turn`），網頁再顯示卡片。下一個問題可以直接提到卡片。「第二筆」指的是網頁上的第二張卡片，即使搜尋 API 把它排在第三。`tests/website_backend/turn/test_card_order.py` 的 `test_the_second_one_is_the_second_card_of_the_page` 說明了整個過程。細節請見[結果如何排序和摘要](reference/results.md)。

### AI 摘要

在程式碼中，AI 摘要稱為 overview。只要有一筆相關的資料集，網頁通常會在顯示清單後送出 `POST /api/overview`。如果回覆的標頭有 `X-Search-Summary: manual`，網頁就會等你按下「產生 AI 摘要」才送出 `manual: true`。網站伺服器會在使用這次摘要機會前再次檢查設定。舊頁面會收到 409，靜默略過摘要，這次機會仍保留。

| 做什麼 | 函式 | 檔案 |
| --- | --- | --- |
| 網站伺服器在送出卡片之前，先為摘要存下最多五個相關的資料集，同一個發布者最多兩個 | `overview_request` | [website overview.py] |
| 網頁要求摘要 | `useOverviews` | [overview.ts] |
| 網站伺服器把這些資料集送到搜尋 API | `Overviews.queue` | [website overview.py] |
| 搜尋 API 執行 [flow.yaml] 中 `summary` 的各個步驟，總共最多等待 30 秒 | `OverviewEngine.overview` | [overview reply.py] |
| 讀取這些資料集的紀錄，並確認沒有任何一筆已經撤下 | `CollectRecords` | [overview ask.py] |
| 回答模型說明其中最多三個。如果另外設定了撰寫摘要的模型，則由該模型說明 | `WriteDrafts` | [overview ask.py] |
| 程式檢查每個句子，並補上標題、期間和格式 | `CheckSentences`、`checked_sentences` | [overview ask.py]、[sentences.py] |
| 網站伺服器把每個來源換成頁面上的卡片編號 | `_overview_sentences` | [website overview.py] |

如果模型的回答不完整，或資料集在這段期間撤下（503），頁面不會顯示摘要。如果網頁要求摘要時，訪客已經開始新的搜尋，這份摘要就過期了（409）。網站忙碌時（429），頁面最多會再試三次。

### 呼叫模型

所有對模型和 OpenSearch 的呼叫都經過 `backend.call(名稱, …)`。搜尋這個名稱，就能找到另一端。以 `retrieve` 為例，[search_run.py] 的 `SearchRun.call` 會呼叫 [backend.py] 的 `LocalBackend.call`，由它在另一個執行緒中執行。接著依序經過 [conversation_backend.py] 的 `ConversationBackend.dispatch` 和 [retrieval_backend.py] 的 `RetrievalBackend.dispatch`，最後到達 [backend_operations.py] 的 `run`。

| 名稱 | 呼叫對象 | 函式 |
| --- | --- | --- |
| `scope` | 判斷提問是否在找資料的模型，僅限另外設定了這個模型的網站。排隊名額已滿時，同一個模型會改為回答一次第二意見的前四個選項。 | [backend_operations.py] 的 `run`、[second_opinion.py] 的 `subject` |
| `conversation_…` | 回答模型。`MODEL_TASKS` 列出所有名稱。如果另外設定了模型，第一個問題的 `conversation_plan` 會呼叫理解問題的模型，`conversation_overview` 會呼叫撰寫摘要的模型。 | [conversation_backend.py] 的 `ConversationBackend.dispatch` |
| `retrieve` | OpenSearch 和向量模型 | [index.py] 的 `retrieve_from_index` |
| `rerank` | 重排模型 | [backend_operations.py] 的 `run` |

<a id="a-new-dataset-overnight"></a>

### 新的資料集如何在夜間加入

[timer] 會啟動 [service]，由它執行 `k3s-refresh`。下表說明在目錄通過檢查的夜晚，一筆新的資料集會經過哪些步驟。

| 做什麼 | 函式 | 檔案 |
| --- | --- | --- |
| 指令開始一次更新 | `main`、`run`、`_night`、`refresh_once` | [refresh run.py] |
| 網站取得資料集的說明，並檢查有哪些變動 | `prepare`、`prepare_catalog`、`sync` | [prepare.py]、[sync.py] |
| 新的資料集寫入另一份索引 | `build_candidate`、`stage`、`build`、`write_documents` | [candidate.py]、[build_index.py]、[writer.py] |
| 新的 API 通過檢查後，搜尋改用新的索引 | `promote`、`Cluster.switch` | [promotion.py]、[cluster.py] |

## 搜尋為什麼出錯

請在表中找出你在網頁上看到的情況，從旁邊的函式開始查。右欄的測試收錄了已知的情況，可以用 `make test TESTS=…` 執行。

| 你看到的情況 | 先看這裡 | 測試 |
| --- | --- | --- |
| 結果上方顯示的年份、地點或格式，和訪客寫的不同 | [mentions.py] 的 `read_mentions` | `tests/api/conversation/turn` |
| 條件讀對了，卻取代了別的條件，或沒有套用 | [apply.py] 的 `apply_roles`，再看 [prompts.py] 裡的提示詞 | `tests/api/conversation/turn` |
| 結果裡有其他年份的資料集 | [predicates.py] 的 `_time_state` | `tests/conditions` |
| 正常的問題被婉拒 | 先看 [message.py] 的 `JudgeMessage` 中兩個模型的判斷，再看 [planning.py] 的搜尋計畫。計畫失敗時，可能恢復原本的拒絕。 | `tests/api/conversation/test_second_opinion.py` |
| 少了某個資料集 | 先[用指令詢問網站](operations/messages.md#a-dataset-doesnt-appear)（英文），找出資料集在哪一步消失。程式先看尋找資料集的 `_retrieve_with_embedding`（[pipeline.py]），再看截取清單的 `render_cards`（[cards.py]） | `tests/api/retrieval` |
| 順序不合理 | 請由後往前查：先看最後排序的 `as_shown`（[turn_replies.py]），再看 `_ordered`（[answer.py]），最後看 `ordered_rows`（[ranking.py]）。分數來自 [rerank.py] 的 `rerank_candidates`。 | `tests/website_backend/turn/test_card_order.py`、`tests/website_backend/test_load_more.py`、`tests/api/retrieval` |
| 出現「這次直接以你輸入的文字搜尋」，條件沒有套用 | 回答模型無法解讀問題時，看 [plain_search.py] 的 `PlainSearch.run`。排隊名額已滿時，看 [engine.py] 的 `_claim_turn_or_reserve_plain_search`。紀錄檔中的 `conversation_degraded` 會寫出這次嘗試的原因。統計時只計入 `status=degraded` 且 `has_search=true` 的 `turn`。 | `tests/api/conversation/test_degraded_search.py` |
| 沒有摘要，或某一句沒有說明內容 | [sentences.py] 的 `checked_sentences`。原因寫在網站紀錄檔的 `overview` 事件，由 [website overview.py] 寫入。 | `tests/api/conversation/overview` |
| 出現錯誤訊息 | [這次請求的紀錄](reference/logs.md#follow-one-request) | |

**是取代，還是沒有套用？** 每次追問之後，網頁會列出這次的變動，例如「已加上 CSV。已移除 PDF。」搜尋 API 的回覆也在 `changes` 中以 `added`、`removed` 和 `kept` 列出相同的內容。如果條件被取代，原來的條件會列在 `removed`，新的條件會列在 `added`。沒有套用的條件不在這三項之中，而是由網頁上的提示說明，例如「未套用的條件：…」。

如果訪客同意提供那次搜尋的紀錄，裡面會有主要步驟的依據：之前和之後的條件、兩種搜尋找到的資料集，以及重排後的順序。閱讀方式請見[訪客提供的搜尋](reference/logs.md#shared-searches)。

## 自己試試看

你需要先準備 [Python 環境](development.md#set-up-the-python-checkout)，但不需要模型，也不需要架設網站。

### 看程式讀出哪些條件

以下指令會印出程式在句子裡找到的條件：

```sh
python - <<'END'
from depositarai.api.conversation.turn.mentions import read_mentions
for mention in read_mentions("找 2016 年臺南的水質資料，只要 CSV"):
    print(mention.field, mention.text, mention.values)
END
```

你應該會看到以下三行：

```text
time 2016 年 ('2016', '2016')
place 臺南 ('county:67000',)
formats CSV ('CSV',)
```

### 在搜尋途中暫停

測試會執行真正的搜尋 API，只替換模型和 OpenSearch。因此你可以在處理請求的途中暫停：

1. 在 [actions.py] 的 `apply_plan` 中，在 `previous = request.state` 後面加上一行 `breakpoint()`。
2. 執行一個測試。測試中的訪客原本找 2022 年的資料，後來改找去年：

    ```sh
    python -m pytest tests/api/conversation/test_conversation_condition_edits.py \
      -k test_relative_time_switch
    ```

3. 測試會在那一行暫停。`p` 印出值，`n` 執行下一行，`s` 進入函式，`c` 繼續執行：

    ```text
    (Pdb) p request.query
    '改找去年'
    (Pdb) p [(m.text, m.values) for m in mentions]
    [('去年', ('2025', '2025'))]
    (Pdb) p previous.time
    Interval(start='2022', end='2022', role='coverage')
    ```

4. 看完後刪除那一行。

## 新增一個端點

新增 `/api/example` 這類網址時，需要修改五個地方：

1. [website app.py]：撰寫 view，在 `create_app` 的 `routes` 裡加入 `path(…)` 和紀錄檔分類。如果它接受 `GET`，而且不會更動任何資料，也要加進 `access_check`。
2. [public_models.py] 和 [public_reply.py]：定義回覆的欄位，加進 `PUBLIC_RESPONSES`，並在 view 設定 `public_reply`。
3. [gateway_config.py]：加入 `route(…)`。如果這個網址只接受 POST，你只要在 [policy.py] 的
   `POST_ONLY_APIS` 加入名稱。API 閘道和瀏覽器驗證都會用這份清單。
4. [audit-route.conf]：把這個網址設成和 Django 相同的紀錄檔分類。三個 proxy 都用這份對照表。
   如果你新增了分類，也要檢查 [collector.alloy] 裡統計防護事件的清單。
5. [endpoints.ts]：從網頁呼叫它。

`/api/` 以外的網址還需要在 [audit-route.conf] 同一個資料夾的設定裡加入 `location`，也要加進 `tests/support/web_spec_server.py` 的 `BACKEND_PATHS`，瀏覽器測試會使用這個伺服器。

接著執行 `make format` 更新 TypeScript 型別，再執行測試。`test_routes.py` 會比對 Django 和 API 閘道的網址及方法。
`test_request_layers.py` 會檢查紀錄檔分類、瀏覽器驗證和請求大小上限：

```sh
make test TESTS="tests/website_backend tests/deployment/public_entry \
  tests/http_server/test_routes.py tests/deployment/test_request_layers.py"
```

如果搜尋 API 也需要新的網址，請在 [API app.py] 的 `routes` 裡加入網址和紀錄檔分類，再從 [upstream.py] 呼叫它。

## 如果你熟悉 FastAPI

兩個程式都使用 Django 和 Django REST Framework，但只用來處理請求和回覆，沒有資料庫、`manage.py` 或管理頁面。請從 [website app.py] 或 [API app.py] 接近結尾的 `create_app` 開始讀。

| FastAPI | 這裡的寫法 |
| --- | --- |
| 裝飾器 `app.get("/healthz")` | `create_app` 裡的 `path("healthz", HealthView.as_view())` |
| 處理請求的函式 | 以 HTTP 方法命名的方法，例如 `async def get(self, request)` |
| 以 Pydantic 模型當參數 | 方法開頭的 `Model.model_validate(request.data)` |
| `response_model=` | view 上的 `public_reply`，由 `finalize_response` 檢查 |
| `Depends(…)` | `as_view(…)` 的參數，或 `create_app` 裡的變數 |
| `request.state` | `request.scope["state"]` |
| `HTTPException` | [boundary.py] 的 `problem(status, code)` |
| `TestClient(app)` | `tests/support` 裡的 `ASGITestClient(app)` |
| `/docs` | 人工撰寫的 [API 說明](reference/api.md) |

[session.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts
[overview.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/overview.ts
[turn.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/turn.ts
[endpoints.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/endpoints.ts
[boundary.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/boundary.py
[website app.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/app.py
[user_turn.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/user_turn.py
[turn_replies.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/turn_replies.py
[website turn.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/turn.py
[website overview.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/overview.py
[upstream.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/upstream.py
[public_models.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py
[public_reply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py
[API app.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py
[backend_operations.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/backend_operations.py
[conversation_backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/conversation_backend.py
[actions.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/actions.py
[engine.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/engine.py
[mentions.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/mentions.py
[period_mentions.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/period_mentions.py
[file_mentions.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/file_mentions.py
[condition_names.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/condition_names.py
[words]: https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/words
[plain_search.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/plain_search.py
[search.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/search.py
[answer.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/answer.py
[overview reply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/reply.py
[overview ask.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/ask.py
[sentences.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/sentences.py
[rerank.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/rerank.py
[retrieval engine.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/engine.py
[pipeline.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/pipeline.py
[cards.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/cards.py
[ranking.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/ranking.py
[index.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/index.py
[predicates.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/conditions/predicates.py
[gateway_config.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/gateway_config.py
[policy.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/public_entry/policy.py
[audit-route.conf]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/web-nginx/audit-route.conf
[collector.alloy]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/files/collector.alloy

[message.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/message.py
[scope.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/scope.py
[planning.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/planning.py
[second_opinion.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/second_opinion.py
[ask.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/ask.py
[reply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/reply.py
[prompts.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/prompts.py
[edits.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/edits.py
[apply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/apply.py
[test_second_opinion.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/api/conversation/test_second_opinion.py
[test_vectors.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/deployment/k3s/refresh/test_vectors.py
[test_choices.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/catalog/test_choices.py
[test_card_order.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/website_backend/turn/test_card_order.py
[test_cancellation.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/website_backend/overview/test_cancellation.py
[flow.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/flow.py
[flow.yaml]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/flow.yaml
[candidates.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/candidates.py
[search_run.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/search_run.py
[backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/backend.py
[retrieval_backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/retrieval_backend.py
[timer]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/systemd/depositarai-k3s-refresh.timer
[service]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/systemd/depositarai-k3s-refresh.service.example
[refresh run.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/refresh/run.py
[prepare.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/refresh/prepare.py
[sync.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/metadata_sync/sync.py
[candidate.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/refresh/candidate.py
[build_index.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/catalog/build_index.py
[writer.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/catalog/writer.py
[promotion.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/refresh/promotion.py
[cluster.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/refresh/cluster.py
[site_flow.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/site_flow.py
[short_names.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/api/conversation/fixtures/short_names.py

<!-- English: c63733d3535b -->
