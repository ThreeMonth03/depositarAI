# 加入自己的代理與工具

本網站用來搜尋資料集，也可以回答其他訊息，例如「3 英尺是幾公尺？」。為此需要加入兩樣東西，而網站的程式碼不必修改：

- **代理**（agent）回答某一類訊息，寫在設定檔裡。
- **工具**（tool）替代理完成一件事，例如計算，或向其他服務查詢。工具以 Python 撰寫，也可以[取自 MCP 伺服器](#use-a-tool-of-an-mcp-server)。

本頁以長度換算為例說明兩者。範例檔案都在 [examples/agents](https://github.com/ThreeMonth03/depositarAI/tree/main/examples/agents) 資料夾。

<a id="what-happens-to-a-message"></a>
## 訊息如何處理

1. 網站先檢查訊息，與沒有代理時相同。不安全的訊息，以及需要關懷的人所寫的訊息，都不會交給代理。
2. 由模型決定誰來處理：你的某個代理，或是搜尋。也可以[讓訪客選擇](#who-chooses-the-agent)。
3. 代理依序使用工具，然後寫出回答。
4. 頁面顯示回答、工具的結果和代理的名稱。訪客按一下，就能將訊息改交給搜尋。若訊息沒有提到要找什麼資料，搜尋會請訪客說明。

代理失敗時，訊息也會交給搜尋。若只是工具失敗，模型會得知這件事，仍然可以回答。

<a id="before-you-start"></a>
## 事前準備

需要[安裝](install.md#get-the-code-and-the-tools)頁面中的程式碼和工具，不需要運作中的網站、顯示卡或語言模型。每次開啟新的終端機時，請先輸入：

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH
agents() { python3 ~/depositarAI/scripts/depositarai.py agents "$@"; }
```

接著建立一個空資料夾，之後的檔案都放在裡面。

<a id="write-a-tool"></a>
## 撰寫工具

工具是一個類別，包含三個部分：

- `purpose` 告訴模型這個工具的用途。
- `Input` 列出模型要填寫的欄位。
- `run` 執行工作。它會取得輸入，並傳回結果。

將以下內容存成 `my_tools.py`：

```python
from typing import Literal

from depositarai.extension import Form, Table, Tool, ToolError

METRES = {"metre": 1, "foot": 0.3048, "mile": 1609.344}


class Convert(Tool):
    purpose = "Convert a length into metres, feet and miles."

    class Input(Form):
        length: float
        unit: Literal["metre", "foot", "mile"]

    def run(self, request):
        if request.length < 0:
            raise ToolError("a length can't be negative")
        metres = request.length * METRES[request.unit]
        rows = [[unit, round(metres / m, 3)] for unit, m in METRES.items()]
        return Table(columns=["unit", "length"], rows=rows)
```

<a id="the-input"></a>
### 輸入

欄位的型別可以是 `str`、`int`、`float`、`bool`、`date`、`Literal[...]`、`list`，或另一個 `Form`。模型會填寫每一個欄位，有預設值的也不例外。若欄位可以留空，請寫成 `date | None`。若要向模型說明欄位的意義，請在欄位後面加上 Pydantic 的 `Field(description="...")`。

工具傳回的表格會原樣顯示在頁面上。若表格的文字要配合訪客的語言，也請加入一個欄位，由模型填寫：`language: Literal["zh", "en"]`。

模型知道訪客所在地的日期與時間。若結果與此有關，例如「圖書館現在有開嗎？」，請在工具中加入相應的欄位，由模型填寫。網站本身的時鐘採用 UTC。

<a id="a-file-of-your-own"></a>
### 讀取自己的檔案

工具可以讀取資料夾中的檔案，例如一份表格。網站在別的資料夾中執行，因此請以程式碼所在的位置指定檔案：

    Path(__file__).with_name("opening-hours.csv")

<a id="the-result"></a>
### 結果

| `run` 傳回 | 頁面顯示 |
| --- | --- |
| `Text(text="...")` | 文字 |
| `Table(columns=[...], rows=[...])` | 表格。`None` 會顯示為空白的儲存格。 |
| `List(items=[Item(text="...", note="...", url="https://...")])` | 清單。`note` 和 `url` 可以省略。連結必須是以 `https://` 或 `http://` 開頭的完整網址。 |
| 其他能轉成 JSON 的值，例如數字或 `dict` | 不顯示，只有模型會讀到。 |

沒有結果時，請引發 `ToolError` 並說明原因。模型會讀到這段文字，並可以改用其他輸入再試一次。其他錯誤的內容不會交給模型。

<a id="describe-the-agent"></a>
## 描述代理

在同一個資料夾中，將以下內容存成 `extensions.yaml`：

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

| 欄位 | 說明 |
| --- | --- |
| `chooser` | [由誰選擇代理](#who-chooses-the-agent)：`model`（模型）或 `visitor`（訪客） |
| `tools` | 每個工具的名稱和類別。`seconds` 可以調整工具的時間上限。 |
| `title` | 代理在中文頁面和英文頁面上的名稱 |
| `when` | 告訴模型哪些訊息要交給這個代理。請明確寫出訪客想要什麼，最多 500 個字元。 |
| `prompt` | 告訴代理的模型該做什麼。網站會補充工具的用法，並要求以訊息的語言回答。 |
| 代理的 `tools` | 可以使用的工具名稱，沒有則寫 `[]`。`catalog_search` 會搜尋你的資料集目錄，不必另外列在上方的 `tools`。 |
| `steps` | 代理處理一則訊息時最多可以使用幾次工具：1 到 8 次，省略時為 4 次。請比最複雜的問題所需的次數多留一到兩次。 |
| 代理的 `class` | [自訂檢查](#check-an-answer)，逐一檢查每則回答 |

文字中若有冒號或 `#`，請用引號括起來。

<a id="try-it"></a>
## 試用

以下三個指令都不需要模型。第一個指令會指出設定檔中的每個錯誤。設定檔正確之後，還會指出類別中的每個錯誤：

```sh
agents check extensions.yaml
```

第二個指令使用一個工具：

```sh
agents tool extensions.yaml convert '{"length": 3, "unit": "foot"}'
```

```text
The model reads: {"columns": ["unit", "length"], "rows": [["metre", "0.914"], ["foot", "3.0"], ["mile", "0.001"]]}
page:    unit | length
page:    metre | 0.914
page:    foot | 3.0
page:    mile | 0.001
```

第三個指令會走完整個回答過程，由你扮演模型。請在 `replies.yaml` 中寫下模型每一次的回覆：先寫要使用的所有工具，最後寫回答。回答中若有半形逗號，請加上引號。

```yaml
- uses: [{tool: convert, input: {length: 3, unit: foot}}]
- {answer: 3 feet are 0.914 metres.}
```

```sh
agents ask extensions.yaml "3 feet in metres?" --agent units --replies replies.yaml
```

以 `page:` 開頭的內容就是訪客看到的。若有錯誤，以 `why:` 開頭的那一行會說明原因。網站的紀錄只有錯誤的類別，因為原因中可能含有訪客寫的內容。

試用時，`catalog_search` 只會找到四個虛構的資料集，其順序與實際搜尋無關。時間則採用臺灣時間。

<a id="ask-the-real-model"></a>
### 詢問真正的模型

試用只能確認檔案能一起運作，無法確認模型會選對代理、填對欄位。若要確認，請指定模型服務，內容與網站設定中 `models` 之下的相同：

```sh
export SEARCH_API_ANSWER_API=openai
export SEARCH_API_ANSWER_ADDRESS=https://models.example/v1
export SEARCH_API_ANSWER_MODEL=the-name-at-the-service
```

若服務需要金鑰，請將金鑰存成 `/run/secrets/answer_model_key`。這個檔案只能由你自己讀取：

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/model-key.txt /run/secrets/answer_model_key
```

檢查訊息的模型也要以相同方式指定，但將 `ANSWER` 改為 `SCOPE`，檔名改為 `scope_model_key`。若網站設定中有 `scope: {use: answer}`，表示沒有另外的檢查模型，此時只需設定 `SEARCH_API_SCOPE_USE=answer`。

接著省略那兩個選項：

```sh
agents ask extensions.yaml "3 feet in metres?"
```

<a id="who-chooses-the-agent"></a>
## 由誰選擇代理

| `chooser` | 作用 |
| --- | --- |
| `model` | 由模型讀取每個代理的 `when` 後選擇。幾乎每則訊息都會因此多一次簡短的請求。模型沒有把握時，訊息會交給搜尋。 |
| `visitor` | 搜尋框下方會出現代理名稱的按鈕。訪客按下按鈕後，訊息才會交給代理。 |

**採用 `model` 時，建議一開始最多設定三個代理。** 代理愈多，模型愈常選錯。以下是我們在 2026 年 12 月以自己的回答模型 gpt-oss 20B 測得的結果：

| 網站的代理數量 | 交給正確代理的訊息 | 誤交給代理的搜尋 |
| --- | --- | --- |
| 1 | 12 則中的 12 則 | 168 則中的 1 則 |
| 3 | 36 則中的 32 則 | 168 則中的 1 則 |
| 8 | 96 則中的 79 則 | 168 則中的 1 則 |

這些數字不適用於其他模型，也不適用於其他代理。因此，採用 `model` 之前，以及每次增加代理之前，請用自己的訊息計算選對的比例。請將訊息寫在 `messages.yaml` 中，放在應該處理它的代理名稱之下。一般的搜尋則放在 `search` 之下：

```yaml
units:
  - 3 feet in metres?
  - 一英里是幾公里？
search:
  - rainfall in Tainan since 2015
  - 哪裡有公園樹木的調查資料？
```

```sh
agents choose extensions.yaml messages.yaml
```

這個指令會列出每則交給錯誤對象的訊息，最後統計每個代理選對、漏掉和誤收的訊息數。每一類請至少準備 20 則訊息。代理誤收搜尋，比漏掉一則訊息的影響更大。

<a id="check-an-answer"></a>
## 檢查回答

模型寫出的內容，不一定來自工具的結果。你可以撰寫自己的類別，在訪客看到之前檢查每則回答，或直接由程式寫出回答。`answer` 方法會傳回頁面要顯示的文字。若它引發 `ValueError`，訊息會交給搜尋。這時訪客往往只會看到搜尋請他說明要找什麼資料。因此，若你的類別能說出工具查到的內容，請改為傳回這些內容。

例如換算 3 英尺時，即使表格中是 0.914 公尺，模型仍可能寫成「3 英尺是 3 公尺」。以下範例不採用模型寫的文字，而是為每次 `convert` 寫出一句話：長度取自 `input`，換算結果取自表格。請存成 `my_agent.py`，並在代理的設定中加上 `class: my_agent.Careful`：

```python
from depositarai.extension import Agent, Turn


class Careful(Agent):
    def answer(self, turn: Turn) -> str:
        if turn.language == "zh":
            units = {"metre": "公尺", "foot": "英尺", "mile": "英里"}
            sentence = "{}約為 {}。（由程式換算）"
            between, gap = " 或 ", ""
            failed, empty = "這次換算失敗。", "沒有換算結果。"
        else:
            units = {"metre": "m", "foot": "ft", "mile": "mi"}
            sentence = "{} is about {}. (computed)"
            between, gap = " or ", " "
            failed, empty = "Conversion failed.", "No conversion."

        sentences = []
        for step in turn.steps:
            if step.error or "rows" not in step.result:
                sentences.append(failed)
                continue
            unit = step.input["unit"]
            source = f"{step.input['length']} {units[unit]}"
            values = [
                f"{length} {units[name]}"
                for name, length in step.result["rows"]
                if name != unit
            ]
            sentences.append(sentence.format(source, between.join(values)))
        return gap.join(sentences) or empty
```

| `turn` 的欄位 | 說明 |
| --- | --- |
| `message` | 訪客寫的內容，其中的全形數字和符號已轉為半形 |
| `language` | 訊息以中文為主時是 `zh`，否則是 `en` |
| `reply` | 模型寫的內容 |
| `previous` | 前一則訊息，僅限由代理回答的訊息，否則為空字串 |
| `now` | 訪客所在地的日期與時間，例如 `Friday 2026-12-25 14:30 (Asia/Taipei)` |
| `steps` | 每次使用工具的紀錄，包含 `tool`、`input`，以及 `result` 或 `error`。`Table` 是含有 `columns` 和 `rows` 的 `dict`，`List` 是含有 `items` 的 `dict`。MCP 伺服器的工具常傳回文字，其中可能含有 JSON。有 `error` 時，`result` 是 `None`。 |

<a id="build-a-flow-of-your-own"></a>
## 建立自己的流程

模型可以在一次回覆中使用多個工具。例如「地政事務所和圖書館各有多少人在等？」會使用兩次工具，由網站依序執行。我們在 2026 年 12 月以自己的回答模型 gpt-oss 20B 和兩個代理測量：需要使用一次工具的 12 項工作完成了 11 項，需要兩次的 6 項全部完成，需要八次的 2 項完成了 1 項。

**若某個步驟需要另一個步驟的結果，請寫成一個工具，一次完成。** 模型讀完結果後可以再次使用工具，但我們還沒有測量過效果如何。

設定檔也無法指定固定的步驟順序、投票，或詢問其他模型。這些都可以在一個工具中完成，因為 `run` 就是一般的 Python 程式。對網站而言，它只是一個步驟。

以下範例由三個模型投票，至少兩個模型意見相同時才有結果：

```python
class Vote(Tool):
    purpose = "Say whether a comment is praise or a complaint."
    seconds = 30

    class Input(Form):
        comment: str

    def run(self, request):
        service = self.services["models"]
        question = f"Say only praise or complaint: {request.comment}"
        votes = Counter(ask(service, model, question) for model in MODELS)
        [(word, count)] = votes.most_common(1)
        if count < 2:
            raise ToolError("the three models don't agree")
        return {"comment is": word, "votes": count}
```

`ask` 函式會向一個模型送出一次請求，內容請見 [my_flow.py](https://github.com/ThreeMonth03/depositarAI/blob/main/examples/agents/my_flow.py)。位址和金鑰的設定方式，請見下一節。

<a id="ask-another-service"></a>
## 使用其他服務

**工具會將資料傳送到哪些位址，都必須寫在 `extensions.yaml` 中，** 即使服務由你自己經營也一樣。網站只會為這些服務開放連線，「資料與隱私」頁面也會依此告訴訪客，誰會收到他們輸入的文字。

請將 `services:` 放在檔案開頭。你的檔案已經有 `tools:`，因此只要在它的下方加入 `vote:` 這一行。代理自己的 `tools` 清單中也要加入 `vote`，才能使用這個工具：

```yaml
services:
  models:
    address: https://models.example.org/v1
    provider: Example Ltd.
    keySecret: my-models-key
tools:
  vote: {class: my_flow.Vote, services: [models]}
```

| 欄位 | 說明 |
| --- | --- |
| `address` | 必須以 `https://` 開頭。私有 IPv4 位址和叢集內的服務除外，例如 `http://ollama.models.svc:11434`。 |
| `provider` | 服務的經營者，訪客會看到這個名稱。若由你自己經營，請寫 `own`，頁面就不會列出這項服務。 |
| `keySecret` | Kubernetes 中存放[金鑰](#give-the-files-to-the-site)的 Secret。服務不需要金鑰時可省略。 |
| 工具的 `services` | 這個工具使用的服務名稱。若有服務沒有任何工具使用，`agents check` 會回報錯誤。 |

在工具中，`self.services["models"].address` 是位址，`self.services["models"].key` 是金鑰。沒有金鑰時，後者是空字串。

在自己的電腦上試用時，請將金鑰存成檔案，檔名由服務名稱加上 `_service_key` 組成，此例為 `models_service_key`：

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/my-key.txt /run/secrets/models_service_key
```

<a id="use-a-tool-of-an-mcp-server"></a>
## 使用 MCP 伺服器的工具

許多服務透過 MCP（Model Context Protocol）提供工具。使用這類工具不需要撰寫 Python。你自己的程式也可以是 MCP 伺服器。

首先，向伺服器查詢它有哪些工具。請為服務取一個名稱，並寫出位址和經營者。若由你自己經營，請寫 `own`：

```sh
agents mcp maps https://maps.example.org/mcp "Example Maps"
```

這個指令會列出每個工具的設定：

```yaml
# The model follows the texts below. Read them, change what isn't right, and
# delete each tool that your agents don't need.
services:
  maps: {address: 'https://maps.example.org/mcp', provider: Example Maps}
tools:
  # The server says that this tool only reads (readOnlyHint).
  search_places:
    mcp: maps
    tool: search_places
    purpose: Find places by their name. Returns the area of each one in hectares.
    input:
      query: {type: string, description: A part of the name}
      kind:
        type: string
        enum: [park, lake]
        optional: true
      limit: {type: integer, description: 'default: 10, maximum: 50, minimum: 1', optional: true}
  # This tool may change something, so don't give it to a public site.
  # The server says nothing about this.
  delete_place:
    mcp: maps
    tool: delete_place
    purpose: Delete a place.
    input:
      name: {type: string}
```

請將這些內容存成 `maps.yaml`。**接著請讀一遍，因為模型會照著這些文字做。** 這些文字來自伺服器。不正確的地方請修改，不需要的工具請刪除。

除了這些文字，模型不會看到其他關於工具的說明。網站也不會再向伺服器查詢清單，因此沒有人能在事後增加工具或更改文字。伺服器有變更時，請重新執行這個指令。

| 欄位 | 說明 |
| --- | --- |
| `mcp` | 服務的名稱 |
| `tool` | 伺服器為工具取的名稱 |
| `purpose` | 告訴模型這個工具的用途 |
| `input` | 模型要填寫的欄位。`type` 可以是 `string`、`integer`、`number` 或 `boolean`。設定 `enum` 後，只能填寫列出的文字；`list: true` 表示可以有多個值；有 `optional: true` 的欄位，模型可以不填；有 `nullable: true` 的欄位必須填寫，但可以填空值（`null`）。 |

網站會先檢查輸入，再傳給伺服器。若伺服器的某個欄位無法用上述方式表示，指令會略過它，並說明原因。若工具少了這個欄位就無法使用，則會略過整個工具。

**開放給大眾的網站，請只使用讀取資料的工具。** 任何訪客都能讓代理使用它的工具，包括會寫入、寄送或刪除資料的工具。每個工具的上方都有伺服器對此的說明，但這只是伺服器自己的說法，重要時請另行查證。

現在可以試用工具。這個指令會向伺服器送出請求：

```sh
agents tool maps.yaml search_places '{"query": "lake", "kind": null, "limit": null}'
```

結果正確時，請將這些內容複製到 `extensions.yaml`，並在代理的 `tools` 清單中加入這個工具。若檔案已經有 `services:` 或 `tools:`，只要加入它下方的內容。之後，它就和自己寫的工具一樣。

- **頁面會顯示表格，** 條件是伺服器在 `structuredContent` 中傳回一列一列的資料，而且沒有超過[限制](#limits)。其他內容，例如文字和連結，只有模型會讀取。圖片、聲音和檔案則會略過。
- **沒有表格時，訪客只會看到模型寫的文字。** 若你知道結果的格式，請像 `Careful` 一樣[由程式寫出回答](#check-an-answer)。
- **若伺服器需要金鑰，** 請在執行指令之前，[依照上述方式](#ask-another-service)存成檔案，此例為 `maps_service_key`。金鑰會以 `Authorization: Bearer` 傳給伺服器，網站不支援其他登入方式。這時指令還會列出 `keySecret: maps-key`，也就是[稍後要為網站建立](#give-the-files-to-the-site)的 Secret 名稱。
- **若只有叢集內部能連到伺服器，** 請先建立通道。以位址 `http://maps.tools.svc/mcp` 為例，請在另一個終端機中執行以下指令，並讓它持續執行：

    ```sh
    export PATH=~/depositarai-tools/tools/bin:$PATH KUBECONFIG=~/.kube/config
    kubectl --namespace tools port-forward service/maps 8080:80
    ```

    接著在 `mcp`、`tool` 和 `ask` 指令加上 `--at maps=http://127.0.0.1:8080/mcp`。設定中仍使用真正的位址。

- **伺服器必須透過 HTTP 提供 MCP**（傳輸方式為「Streamable HTTP」）。網站無法以啟動程式的方式執行伺服器。

<a id="give-the-files-to-the-site"></a>
## 將檔案交給網站

1. 若服務需要金鑰，請存入 Secret。`SITE_NAMESPACE` 的設定方式請見[安裝網站](install.md#set-the-names)：

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" create secret generic my-models-key \
      --from-file=key="$HOME/my-key.txt"
    ```

2. 在 `~/my-site.yaml` 中，指定存放 `extensions.yaml` 和 Python 檔案的資料夾：

    ```yaml
    agents: {folder: /home/me/my-agents}
    ```

3. 重新執行 `install`：

    ```sh
    cd ~/depositarAI
    python3 scripts/depositarai.py install ~/my-site.yaml
    ```

`install` 會先執行與 `agents check` 相同的檢查，發現錯誤時不會變更任何內容。每次修改資料夾中的檔案後，請重新執行。若要移除代理，請刪除這一行再重新執行。

要[更換工具的金鑰](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#replace-the-key-of-a-model-service)時，請用 `extensions.yaml` 中的名稱。`install` 只會向模型提問，所以你要自己試用工具。

- **網站會取得直接放在這個資料夾中的檔案，** 總計最多 500 KB。這些檔案只有你能查看，因此存放在 Kubernetes 的 Secret 中。資料夾裡不能再有其他資料夾。檔名以句點開頭的檔案會留在你的電腦上。
- **你的程式可以匯入 Python 標準函式庫、`pydantic` 和 `depositarai.extension`。** 除此之外，網站沒有其他可以依賴的套件，`install` 也無法加裝。若工具需要其他套件，請自行執行一個裝有該套件的程式，再讓工具將它當成服務使用。`agents check` 會找出檔案開頭的錯誤 `import`。寫在方法中的 `import`，要等到工具執行時才會發現。

若不使用 `install`，而是自行啟動這兩個程式，請用 `SEARCH_API_EXTENSIONS_FILE` 和 `WEB_EXTENSIONS_FILE` 指定 JSON 格式的設定檔，並將 Python 檔案放在同一個資料夾。

<a id="limits"></a>
## 限制

| 項目 | 上限 |
| --- | --- |
| 訊息 | 512 個字元。代理還知道目前搜尋的主題；若前一則訊息由代理回答，也會知道那則訊息。更早的訊息則不知道。 |
| 工具 | 10 秒，可用 `seconds` 延長到 30 秒 |
| 代理的所有步驟 | 60 秒，最多使用 8 次工具。網站忙碌時可能較短，最少 20 秒，因為代理失敗時，還需要保留 40 秒給搜尋。 |
| 一則訊息的所有結果 | 模型最多讀取 8,000 個字元。同時使用多個工具時，各工具共用這些字元，並為之後每次可能的使用保留 500 個。結果較長時，模型只會讀到開頭，但頁面會顯示全部內容。 |
| MCP 伺服器的回應 | 256 KB |
| 一個代理的所有工具 | `purpose` 與欄位合計 16,000 個字元 |
| 回答 | 2,000 個字元 |
| 設定檔中的文字 | `title` 60 個字元，`when` 500 個，`prompt` 8,000 個，MCP 伺服器工具的 `purpose` 1,000 個 |
| 頁面 | 最後 4 個結果。表格最多 8 欄 50 列，每格最多 200 個字元，清單最多 20 項，文字最多 2,000 個字元。控制字元與改變文字方向的符號會自動移除。 |

<a id="before-visitors-use-it"></a>
## 開放給訪客之前

- **你的程式擁有網站的所有權限。** 它可以讀取網站的金鑰，也能連到相同的位址。請只安裝你信任的程式。只要設定了一項網際網路上的服務，你的程式就能連到所有公開位址的同一個連接埠，因為 Kubernetes 無法依主機名稱開放連線。
- **Python 無法中止執行中的函式。** 時間到了以後，回答會略過這個工具繼續進行，但函式仍在執行。若同一個工具有四次呼叫都沒有結束，在其中一次結束之前，網站不會再啟動它。向其他服務送出請求時，請一律設定時間上限。
- **每個類別只有一個物件，由所有訪客共用**，而且最多可能有四則訊息同時使用。因此，請勿將單一訊息的資料存放在 `self` 中。
- **有些程式在執行期間會讓整個網站停住**，例如很慢的正規表達式或非常大量的計算。用盡記憶體的程式也是如此。這類工作請放在獨立的程式中執行，再由工具向它查詢。
- **結果中可能含有指示**，例如來自網路的文字。提示詞會要求模型不要照做，但沒有其他機制可以阻止。不該出現的內容，請由自訂檢查拒絕。
- **請檢查網站的「資料與隱私」頁面。** 頁面會列出你的代理，以及除了你以外，還有誰會從代理的工具收到資料。頁面只知道 `extensions.yaml` 中的內容。若你自己的程式會將訪客輸入的文字再轉交給別人，請在 `provider` 中寫出對方的名稱。
<!-- English: c0916b9486a7 -->
