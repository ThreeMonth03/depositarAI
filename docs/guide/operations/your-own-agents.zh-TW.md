# 加入自己的代理與工具

本網站用來搜尋資料集，也可以回答其他訊息，例如「3 英尺是幾公尺？」。為此需要加入兩樣東西，而網站的程式碼不必修改：

- **工具**（tool）負責完成一件事，例如計算，或向其他服務查詢。工具是一個 Python 類別，也可以[取自 MCP 伺服器](#tools-of-an-mcp-server)。
- **代理**（agent）使用你指定的工具，回答某一類訊息。代理寫在設定檔裡。

基底類別都在 [extension.py](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/extension.py)。你的代理和工具只能從網站匯入這個檔案，其中說明了每個方法會取得什麼、傳回什麼。若要更改搜尋本身，例如改寫問題，或加上一行關於結果的說明，請閱讀[加入自己的步驟](../reading-the-code.zh-TW.md#add-a-step-of-your-own)。

<a id="what-happens-to-a-message"></a>
## 訊息如何處理

1. 網站先檢查訊息，與沒有代理時相同。不安全的訊息，以及需要關懷的人所寫的訊息，都不會交給代理。
2. 由模型決定誰來處理：你的某個代理，或是搜尋。也可以讓訪客選擇。
3. 代理依序使用工具，然後寫出回答。
4. 頁面顯示回答、工具的結果和代理的名稱。只要這仍是最新的回覆，訪客按一下，就能將訊息改交給搜尋。

代理失敗時，網站會照沒有代理的方式繼續處理：進行搜尋，或婉拒與資料無關的訊息。若只是工具失敗，模型會讀到原因，仍然可以回答。如果是你自己寫的搜尋步驟失敗，訪客會看到搜尋暫時無法使用的訊息，也不會有搜尋結果。紀錄中的 `conversation_failed` 會寫出是哪個步驟。

<a id="the-settings"></a>
## 設定

所有檔案都放在同一個資料夾，包括你的 Python 檔案和 `extensions.yaml`：

```yaml
chooser: model
tools:
  convert: {class: my_tools.Convert}
agents:
  units:
    title: {zh: 單位換算, en: Unit converter}
    when: The visitor gives a length and wants it in another unit.
    prompt: You convert lengths. Use convert for every number.
    tools: [convert]
```

`my_tools.Convert` 是 `my_tools.py` 檔案中的 `Convert` 類別。若要試用本頁的指令，請下載 [my_tools.py](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/my_tools.py)、[messages.yaml](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/messages.yaml) 和 [replies.yaml](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/replies.yaml)。

| 欄位 | 說明 |
| --- | --- |
| `chooser` | `model`：由模型讀取每個代理的 `when` 後選擇。幾乎每則訊息都會因此多一次簡短的請求。模型沒有把握時，訊息會交給搜尋。`visitor`：搜尋框下方會出現代理名稱的按鈕，訪客按下按鈕後，訊息才會交給代理。 |
| `tools` | 每個工具的名稱和類別。`seconds` 可以調整工具的時間上限，`services` 列出工具使用的[服務](#other-services)。 |
| `title` | 代理在中文頁面和英文頁面上的名稱 |
| `when` | 告訴模型哪些訊息要交給這個代理。請明確寫出訪客想要什麼。 |
| `prompt` | 告訴代理的模型該做什麼。網站會補充工具的用法，並要求模型以網頁的語言回答。請求沒有註明網頁的語言時，則使用訊息的語言。 |
| 代理的 `tools` | 可以使用的工具名稱，沒有則寫 `[]`。`catalog_search` 會搜尋你的資料集目錄，不必另外列在上方的 `tools`。 |
| `steps` | 代理處理一則訊息時最多可以使用幾次工具：1 到 8 次，省略時為 4 次 |
| 代理的 `class` | `Agent` 的子類別，用來檢查每則回答。模型在一次回覆中要求使用的工具都成功執行後，你可以用 `after_tools` 提出回答。回傳 `None` 或發生錯誤時，代理會再問模型。 |

你在 `after_tools` 中也會讀到縮短的結果，請查看 `step.result` 中的 `note`。

**採用 `model` 時，建議一開始最多設定三個代理。** 代理愈多，模型愈常選錯。以下是我們在 2026 年 12 月以自己的回答模型 gpt-oss 20B 測得的結果：

| 網站的代理數量 | 交給正確代理的訊息 | 誤交給代理的搜尋 |
| --- | --- | --- |
| 1 | 12 則中的 12 則 | 168 則中的 1 則 |
| 3 | 36 則中的 32 則 | 168 則中的 1 則 |
| 8 | 96 則中的 79 則 | 168 則中的 1 則 |

設定檔無法指定固定的工具順序、投票，或詢問第二個模型。這些都可以在一個工具中完成，因為 `run` 就是一般的 Python 程式。若某個步驟需要另一個步驟的結果，請寫成一個工具，一次完成。

<a id="other-services"></a>
## 其他服務

**工具會將資料傳送到哪些位址，都必須寫在設定檔中，** 即使服務由你自己經營也一樣。網站只會為這些服務開放連線，「資料與隱私」頁面也會依此告訴訪客，誰會收到他們輸入的文字。

```yaml
services:
  models:
    address: https://models.example.org/v1
    provider: Example Ltd.
    keySecret: my-models-key
```

| 欄位 | 說明 |
| --- | --- |
| `address` | 必須以 `https://` 開頭。私有 IPv4 位址和叢集內的服務除外，例如 `http://ollama.models.svc:11434`。 |
| `provider` | 服務的經營者，訪客會看到這個名稱。若由你自己經營，請寫 `own`，頁面就不會列出這項服務。 |
| `keySecret` | Kubernetes 中存放金鑰的 Secret，金鑰的名稱為 `key`。服務不需要金鑰時可省略。 |

在工具中，`self.services["models"]` 的 `address` 是位址，`key` 是金鑰。

<a id="tools-of-an-mcp-server"></a>
## MCP 伺服器的工具

許多服務透過 MCP（Model Context Protocol）提供工具。使用這類工具不需要撰寫 Python。`agents mcp` 會向伺服器查詢，並列出每個工具的設定，供你複製到 `extensions.yaml`。如果檔案裡已經有 `services:` 或 `tools:`，請將新的內容放在原有的那一行下面，因為每個名稱只能出現一次。新工具如果與原有的工具同名，請改掉其中一個名稱。第一次使用前，請先依照[試用](#try-it)一節定義 `agents` 指令：

```sh
agents mcp maps https://maps.example.org/mcp "Example Maps"
```

**請讀一遍這些設定，因為模型會照著其中的文字做。** 這些文字來自伺服器。不正確的地方請修改，不需要的工具請刪除。網站不會再向伺服器查詢清單，因此沒有人能在事後更改文字。

**開放給大眾的網站，請只使用讀取資料的工具。** 任何訪客都能讓代理使用它的工具，包括會寫入、寄送或刪除資料的工具。每個工具的上方都有伺服器對此的說明，但這只是伺服器自己的說法。

- 若伺服器在 `structuredContent` 中傳回一列一列的資料，而且不超過[頁面的上限](#limits)，頁面會顯示為表格。其他內容只有模型會讀取，包括超過 50 列的資料。
- 若網站無法提供某個工具所需的輸入，就會略過這個工具，並在列出的設定中說明原因。
- 伺服器必須透過 HTTP 提供 MCP（傳輸方式為「Streamable HTTP」）。金鑰會以 `Authorization: Bearer` 傳給伺服器，網站不支援其他登入方式。
- 若只有叢集內部能連到伺服器，請以 `kubectl port-forward` 建立通道，並在指令後面加上 `--at maps=http://127.0.0.1:8080/mcp`。

<a id="try-it"></a>
## 試用

只需要程式碼，不需要運作中的網站。Python 可以使用[安裝網站](install.md#get-the-code-and-the-tools)頁面中的工具；如果已有[開發用的 Python 環境](../development.md#set-up-the-python-checkout)（英文），也可以直接使用。每次開啟新的終端機時，請先輸入：

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH
agents() { python3 ~/depositarAI/scripts/depositarai.py agents "$@"; }
```

| 指令 | 作用 |
| --- | --- |
| `agents check extensions.yaml` | 檢查設定、同一資料夾中的檔案和你的類別。資料夾中若有 `flow.yaml`，也會檢查你的[搜尋步驟](../reading-the-code.zh-TW.md#add-a-step-of-your-own)。 |
| `agents tool extensions.yaml convert '{"length": 3, "unit": "foot"}'` | 使用一個工具，顯示模型讀到的內容。`page:` 之後是訪客看到的內容。 |
| `agents ask extensions.yaml "3 feet in metres?"` | 以你的模型服務回答一則訊息 |
| `agents choose extensions.yaml messages.yaml` | 統計模型選對代理的次數。`messages.yaml` 為每個代理列出一組訊息，另有一組屬於 `search`。 |

`agents check` 會先列出搜尋的各個步驟。如果你有自己的 `flow.yaml`，則只列出你的步驟，以及與它們相鄰的步驟，例如 [`ours`](../reading-the-code.zh-TW.md#add-a-step-of-your-own)：

```text
   ours: our_datasets.CountOurs <- search.reply | from ….turn_replies import TurnResponse
      counted: TurnResponse -> end
```

- `<-` 之後是前一個步驟和它的結果，再後面是匯入輸入型別的程式碼。
- 下一行列出每種結果接到哪個步驟。`unused` 表示你的檔案沒有為這種結果指定下一步。
- `message.search differs from built-in (next)` 表示你的檔案更改了內建步驟 `search` 的 `next`。
- `Missing from message: count` 表示你的檔案沒有列出內建步驟 `count`。

如果類別無法啟動，終端機會顯示檔名、類別名稱和錯誤訊息。網站的紀錄只有類別名稱和錯誤種類。

採用 `chooser: model` 之前，以及每次增加代理之前，請為每一類準備至少 20 則訊息並統計結果。代理誤收搜尋，比漏掉一則訊息的影響更大。

`agents ask` 也可以不使用模型：`--agent units --replies replies.yaml` 會依序採用檔案中的回覆。試用時，`catalog_search` 只會找到四個虛構的資料集。

將上面的設定存成 `~/my-site/agents/extensions.yaml`，把 `my_tools.py` 放在同一個資料夾。
將以下測試存成 `~/my-site/test_units.py`。工具會實際執行。

```python
from pathlib import Path
from tests.support.site_flow import route, site_engine


def test_units():
    site = site_engine(Path.home() / "my-site/agents")
    site.backend.agent_choice = {"agent": "units"}
    args = {"length": 3, "unit": "foot"}
    use = {"uses": [{"tool": "convert", "input": args}]}
    result = route(site, "3 feet in metres?", use, {"answer": "0.914 m"})
    result.check(
        ("read", "read"),
        ("agents", "answered"),
        forbidden=["plan"],
        calls=[("convert", args)],
    )
```

在程式碼庫的根目錄執行以下指令。你會看到一項測試通過。

```sh
PYTHONPATH=src python -m pytest ~/my-site/test_units.py
```

`agents ask` 和 `agents choose` 從環境變數取得模型的位址，內容與網站設定中 `models` 之下的相同：

```sh
export SEARCH_API_ANSWER_API=openai
export SEARCH_API_ANSWER_ADDRESS=https://models.example/v1
export SEARCH_API_ANSWER_MODEL=the-name-at-the-service
```

檢查每則訊息的模型也要以相同方式指定，但將 `ANSWER` 改為 `SCOPE`。若網站設定中有 `scope: {use: answer}`，只需設定 `SEARCH_API_SCOPE_USE=answer`。

若網站搜尋的不是 depositar，也要[設定 `DEPOSITAR_SITE`](another-ckan-site.zh-TW.md#give-the-keys-to-another-command)。否則，模型讀到的例子來自臺灣，「今天」也以臺北的時間為準。

若服務需要金鑰，指令會從只有你能讀取的檔案取得：`/run/secrets/answer_model_key`、`/run/secrets/scope_model_key`，或上述 `models` 服務的 `/run/secrets/models_service_key`：

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/my-key.txt /run/secrets/models_service_key
```

<a id="give-the-files-to-the-site"></a>
## 將檔案交給網站

1. 若服務需要金鑰，請存入 Secret。`SITE_NAMESPACE` 的設定方式請見[安裝網站](install.md#set-the-names)：

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" create secret generic my-models-key \
      --from-file=key="$HOME/my-key.txt"
    ```

2. 在 `~/my-site/site.yaml` 中指定資料夾：

    ```yaml
    agents: {folder: agents}
    ```

    這是 `site.yaml` 旁邊的 `agents` 資料夾。如果資料夾在其他位置，請寫出完整的路徑。

3. 重新執行 `install`。它會先執行與 `agents check` 相同的檢查，發現錯誤時不會變更任何內容：

    ```sh
    cd ~/depositarAI
    python3 scripts/depositarai.py install ~/my-site/site.yaml
    ```

每次修改資料夾中的檔案後，請重新執行。若要移除代理，請刪除這一行再重新執行。

若要[更換工具的金鑰](models.md#replace-the-key-of-a-model-service)（英文），請使用 `extensions.yaml` 中的名稱。`install` 只會向模型提問，因此請自行試用工具。

- **網站會取得直接放在這個資料夾中的檔案，** 總計最多 500 KB。這些檔案只有你能查看，因此存放在 Kubernetes 的 Secret 中。資料夾裡不能再有其他資料夾。檔名以句點開頭的檔案會留在你的電腦上。
- **代理和工具可以匯入 Python 標準函式庫、`pydantic` 和 `depositarai.extension`。**若工具需要其他套件，請自行執行一個裝有該套件的程式，再讓工具將它當成服務使用。搜尋步驟可以匯入 `depositarai` 的所有模組。
- **工具讀取自己的檔案時，請以程式碼所在的位置指定檔案，** 例如 `Path(__file__).with_name("opening-hours.csv")`。

若不使用 `install`，而是自行啟動這兩個程式，請用 `SEARCH_API_EXTENSIONS_FILE` 和 `WEB_EXTENSIONS_FILE` 指定 JSON 格式的設定檔，並將 Python 檔案放在同一個資料夾。

<a id="limits"></a>
## 限制

| 項目 | 上限 |
| --- | --- |
| 訊息 | 512 個字元。代理還知道目前搜尋的主題；若前一則訊息由代理回答，也會知道那則訊息。更早的訊息則不知道。 |
| 工具 | 10 秒，可用 `seconds` 延長到 30 秒。`catalog_search` 為 25 秒。 |
| 同一個工具失敗的次數 | 失敗兩次後，代理在這則訊息中不再使用該工具。查無結果或 MCP 伺服器回報錯誤，都不算失敗。 |
| 代理的所有步驟 | 60 秒，最多使用 8 次工具。網站忙碌時可能較短，約 10 秒，因為代理失敗時，還需要保留 40 秒給搜尋。 |
| 一則訊息的所有結果 | 模型最多讀取 8,000 個字元。同時使用多個工具時，各工具共用這些字元。結果較長時，模型只會讀到開頭；若是長清單，模型會先讀到編號與標題，再讀到放得下的完整說明。備註會告訴你標題是否縮短，或省略了幾則說明。若是表格，模型會讀到欄名、放得下的完整資料列，以及總共有幾列。頁面會顯示較多內容，上限請見最後一列。 |
| MCP 伺服器的回應 | 256 KB。工具清單則為 4 MB。 |
| 一個代理的所有工具 | `purpose` 與欄位合計 16,000 個字元。如果這些內容和 `prompt` 太長，使模型能讀取的結果不到 2,000 個字元，網站就會拒絕這份設定，並指出是哪一個代理。 |
| 回答 | 2,000 個字元 |
| 設定檔中的文字 | `title` 60 個字元，`when` 500 個，`prompt` 8,000 個，MCP 伺服器工具的 `purpose` 1,000 個 |
| 頁面 | 頁面能夠顯示的最後 4 個結果。表格最多 8 欄 50 列，每格最多 200 個字元，清單最多 20 項，文字最多 2,000 個字元。 |

<a id="before-visitors-use-it"></a>
## 開放給訪客之前

- **你的程式擁有網站的所有權限。** 它可以讀取網站的金鑰，也能連到相同的位址。請只安裝你信任的程式。只要設定了一項網際網路上的服務，你的程式就能連到所有公開位址的同一個連接埠，因為 Kubernetes 無法依主機名稱開放連線。
- **Python 無法中止執行中的函式。** 時間到了以後，回答會略過這個工具繼續進行，但函式仍在執行。若同一個工具有四次呼叫都沒有結束，在其中一次結束之前，網站不會再啟動它。向其他服務送出請求時，請一律設定時間上限。
- **每個類別只有一個物件，由所有訪客共用**，而且最多可能有四則訊息同時使用。因此，請勿將單一訊息的資料存放在 `self` 中。
- **有些程式在執行期間會讓整個網站停住**，例如很慢的正規表達式或非常大量的計算。用盡記憶體的程式也是如此。這類工作請放在獨立的程式中執行，再由工具向它查詢。
- **結果中可能含有指示**，例如來自網路的文字。提示詞會要求模型不要照做，但沒有其他機制可以阻止。不該出現的內容，請由你的 `Agent` 子類別拒絕：若它的 `answer` 引發 `ValueError`，訊息會交給搜尋。
- **請檢查網站的「資料與隱私」頁面。** 頁面會列出你的代理，以及除了你以外，還有誰會從代理的工具收到資料。頁面只知道 `extensions.yaml` 中的內容。若你自己的程式會將訪客輸入的文字再轉交給別人，請在 `provider` 中寫出對方的名稱。

<!-- English: 4f1de327ecc0 -->
