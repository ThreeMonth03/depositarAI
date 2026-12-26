# Add your own agents and tools

The site searches for datasets. It can also answer other messages, such as "3 feet in metres?".
You add two things for that, and the code of the site stays as it is:

- An **agent** answers one kind of message. You describe it in a settings file.
- A **tool** does something for an agent, such as a calculation or a request to another service.
  You write it in Python, or you [take it from an MCP server](#use-a-tool-of-an-mcp-server).

This page shows both with an example that converts lengths. Its files are in the folder
[examples/agents](https://github.com/ThreeMonth03/depositarAI/tree/main/examples/agents).

## What happens to a message

1. The site checks the message, as it does without agents. No agent gets a message that is unsafe
   or that comes from a person in distress.
2. A model chooses who takes the message: one of your agents, or the search. You can also
   [let the visitor choose](#who-chooses-the-agent).
3. The agent uses its tools, one after the other, and writes an answer.
4. The page shows the answer, the results of the tools, and the name of the agent. One click
   gives the message to the search instead. If the message names no subject for a search, the
   search asks for one.

If an agent fails, the message goes to the search, too. If only a tool fails, the model reads that
and can still answer.

## Before you start

You need the code and the tools from
[Install the site](install.md#get-the-code-and-the-tools). You don't need a running site, a graphics
card or a language model. In every new shell, enter this first:

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH
agents() { python3 ~/depositarAI/scripts/depositarai.py agents "$@"; }
```

Then make an empty folder for your files, and work there.

## Write a tool

A tool is a class with three parts:

- `purpose` tells the model what the tool is for.
- `Input` names what the model has to fill in.
- `run` does the work. It gets the input and returns the result.

Write this into `my_tools.py`:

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

### The input

A field can be `str`, `int`, `float`, `bool`, `date`, `Literal[...]`, a `list` or another `Form`. The
model fills in every field, also one with a default. If a field may stay empty, write
`date | None`. To explain a field to the model, write `Field(description="...")` from Pydantic
behind it.

The page shows a table as your tool returns it. If its words should be in the language of the
visitor, give the tool a field for that, too: `language: Literal["zh", "en"]`.

The model knows the day and the time where the visitor is. If a result depends on them, as for "Is
the library open now?", give the tool a field for them. The clock of the site itself runs in UTC.

### A file of your own

A tool can read a file that lies in your folder, for example a table. Name it by its place beside the
code, because the site runs in another folder:

    Path(__file__).with_name("opening-hours.csv")

### The result

| `run` returns | The page shows |
| --- | --- |
| `Text(text="...")` | The text |
| `Table(columns=[...], rows=[...])` | A table. `None` is an empty cell. |
| `List(items=[Item(text="...", note="...", url="https://...")])` | A list. `note` and `url` can be left out. A link is a whole address with `https://` or `http://`. |
| Anything else that fits into JSON, such as a number or a `dict` | Nothing. Only the model reads it. |

If there is no result, raise `ToolError` and say why. The model reads these words and can try
another input. It doesn't see the text of any other error.

## Describe the agent

Write this into `extensions.yaml`, in the same folder:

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

| Key | Meaning |
| --- | --- |
| `chooser` | [Who chooses the agent](#who-chooses-the-agent): `model` or `visitor` |
| `tools` | A name for each tool, and its class. `seconds` changes how long it may take. |
| `title` | The name of the agent on the Chinese and on the English page |
| `when` | Tells the model which messages the agent gets. Write what the visitor wants, and be exact. It has at most 500 characters. |
| `prompt` | Tells the model of the agent what to do. The site adds how to use the tools, and that the answer is in the language of the message. |
| `tools` of an agent | The names of the tools that it may use, or `[]`. `catalog_search` searches your catalog. It needs no entry under the first `tools`. |
| `steps` | How often the agent may use a tool for one message: 1 to 8, or 4 without this key. Give it one or two more than the largest question needs. |
| `class` of an agent | [Your own check](#check-an-answer) of each answer |

If a text has a colon or a `#`, put it in quotes.

## Try it

No model is needed for these three commands. The first one names every mistake in the settings file.
As soon as the file is right, it names every mistake in your classes:

```sh
agents check extensions.yaml
```

The second one uses a tool:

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

The third one plays a whole answer, and you are the model. Write into `replies.yaml` what the model
replies each time: first all the tools that it uses, and at the end its answer. Put an answer with a
comma in quotes.

```yaml
- uses: [{tool: convert, input: {length: 3, unit: foot}}]
- {answer: 3 feet are 0.914 metres.}
```

```sh
agents ask extensions.yaml "3 feet in metres?" --agent units --replies replies.yaml
```

The lines that start with `page:` are what a visitor sees. If something fails, a line with `why:`
gives the reason. The log of the site has only its kind, because a reason can contain what a visitor
wrote.

In a trial, `catalog_search` finds only four invented datasets. Their order says nothing about the
real search. The time is that of Taiwan.

### Ask the real model

The trial shows that your files work together. It doesn't show that the model chooses the right agent
and fills in the fields well. For that, name your model service, with the values that also stand under
`models` in the settings of your site:

```sh
export SEARCH_API_ANSWER_API=openai
export SEARCH_API_ANSWER_ADDRESS=https://models.example/v1
export SEARCH_API_ANSWER_MODEL=the-name-at-the-service
```

If the service needs a key, put it into the file `/run/secrets/answer_model_key`. Only you may be able
to read this file:

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/model-key.txt /run/secrets/answer_model_key
```

Do the same with `SCOPE` in place of `ANSWER`, and with the file `scope_model_key`, for the model that
checks each message. If your settings have `scope: {use: answer}`, there is no such model. Then only
set `SEARCH_API_SCOPE_USE=answer`.

Now leave out both options:

```sh
agents ask extensions.yaml "3 feet in metres?"
```

## Who chooses the agent

| `chooser` | What happens |
| --- | --- |
| `model` | A model reads `when` of each agent and chooses. This is one more short request for almost every message. If the model isn't sure, the search takes the message. |
| `visitor` | Buttons with the names of the agents are below the search box. A message goes to an agent only after a click on its button. |

**With `model`, start with at most three agents.** The more agents a site has, the more often the
model chooses the wrong one. We measured this in December 2026 with our own answer model, gpt-oss 20B:

| Agents on the site | Messages that reached the right agent | Searches that went to an agent |
| --- | --- | --- |
| 1 | 12 of 12 | 1 of 168 |
| 3 | 32 of 36 | 1 of 168 |
| 8 | 79 of 96 | 1 of 168 |

These numbers don't hold for another model or for other agents. So count with your own messages
before you use `model`, and again before you add an agent. Write the messages into `messages.yaml`,
below the name of the agent that should get them. Below `search`, write ordinary searches:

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

The command names each message that goes to the wrong place. At the end it counts, for each agent,
how many messages were right, how many it missed, and how many it got wrongly. Use at least 20
messages of each kind. An agent that takes searches away does more harm than one that misses a
message.

## Check an answer

A model can write something that no tool has returned. With a class of your own, you can check each
answer before a visitor sees it, or write it yourself. The method `answer` returns the words for the
page. If it raises `ValueError`, the message goes to the search. For many messages, the visitor then
only reads that the search needs a subject. So if your class can say what the tools found, return that
instead.

For 3 feet, a model could write "3 feet are 3 metres", although the table says 0.914. This example
doesn't use the words of the model. It writes one sentence for each use of `convert`, with the length
from `input` and the results from the table. Write it into `my_agent.py`, and add
`class: my_agent.Careful` to the agent:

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

| Field of `turn` | Meaning |
| --- | --- |
| `message` | What the visitor wrote. Full-width digits and signs are already ordinary ones. |
| `language` | `zh` if the message is mostly Chinese, otherwise `en` |
| `reply` | What the model wrote |
| `previous` | The message before, if an agent answered it. Otherwise it is empty. |
| `now` | The day and the time where the visitor is, as in `Friday 2026-12-25 14:30 (Asia/Taipei)` |
| `steps` | Each use of a tool, with `tool`, `input`, and `result` or `error`. A `Table` is a `dict` with `columns` and `rows`, and a `List` is one with `items`. A tool of an MCP server often gives a text, which can contain JSON. If there is an `error`, `result` is `None`. |

## Build a flow of your own

The model can use several tools in one reply. "How many people wait at the land office and at the
library?" becomes two uses, and the site runs them one after the other. We measured this in December
2026 with our own answer model, gpt-oss 20B, and two agents. It solved 11 of 12 tasks with one use, all
6 with two uses, and 1 of 2 with eight.

**If one step needs the result of another, write one tool that does both.** The model may ask again
after it has read the results, but we haven't measured how well that works.

There are also no settings for a fixed order of steps, for a vote, or for a question to another model.
A tool can do all of this, because `run` is ordinary Python. For the site, it is one step.

In this example, three models vote. The tool has a result only if two of them agree:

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

The function `ask` sends one request to a model. It is in
[my_flow.py](https://github.com/ThreeMonth03/depositarAI/blob/main/examples/agents/my_flow.py). The
next section says where it gets the address and the key.

## Ask another service

**Name each address that gets data from a tool in `extensions.yaml`,** also if you run the service
yourself. The site opens its network only for these services, and the page **Data and privacy** tells
your visitors who gets their words.

Put `services:` at the top of the file. Your file has `tools:` already, so add only the line that
starts with `vote:` below it. An agent can use the tool as soon as its own list has `vote`, too:

```yaml
services:
  models:
    address: https://models.example.org/v1
    provider: Example Ltd.
    keySecret: my-models-key
tools:
  vote: {class: my_flow.Vote, services: [models]}
```

| Key | Meaning |
| --- | --- |
| `address` | It needs `https://`, unless it is a private IPv4 address or a service in the cluster, such as `http://ollama.models.svc:11434`. |
| `provider` | Who runs the service, as your visitors see it. If you run it yourself, write `own`. Then the page doesn't name it. |
| `keySecret` | The Secret in Kubernetes that has [the key](#give-the-files-to-the-site). Leave it out if the service needs none. |
| `services` of a tool | The names of the services that this tool uses. `agents check` refuses a service that no tool uses. |

In the tool, `self.services["models"].address` is the address, and `self.services["models"].key` is
the key. Without a key, it is an empty text.

For a trial on your machine, put the key into a file with the name of the service, here
`models_service_key`:

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/my-key.txt /run/secrets/models_service_key
```

## Use a tool of an MCP server

Many services offer their tools over MCP, the Model Context Protocol. For such a tool, you write no
Python. A program of your own can be an MCP server, too.

First, ask the server for its tools. Give the service a name, and say where it is and who runs it.
If you run it yourself, write `own`:

```sh
agents mcp maps https://maps.example.org/mcp "Example Maps"
```

The command prints settings for each tool:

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

Save this as `maps.yaml`. **Then read it, because the model does what these texts say.** They come
from the server. Change what isn't right, and delete the tools that you don't need.

The model never sees another text about the tool. The site doesn't ask the server for its list
again, so nobody can add a tool or change a text later. If the server changes, start the command
again.

| Key | Meaning |
| --- | --- |
| `mcp` | The name of the service |
| `tool` | The name that the server gives the tool |
| `purpose` | Tells the model what the tool is for |
| `input` | What the model fills in. `type` is `string`, `integer`, `number` or `boolean`. With `enum`, only these texts are possible, and `list: true` means several values. The model may leave out a field with `optional: true`, and give no value (`null`) in one with `nullable: true`. |

The site checks the input before the server gets it. If a field of the server needs more than this,
the command leaves it out and says so. If the tool can't do without the field, it leaves out the tool.

**Give a site for the public only tools that read.** Every visitor can bring an agent to use its
tools, also one that writes, sends or deletes. Above each tool stands what the server says about
that. This is only its word, so look it up if it matters.

Now try a tool. This asks the server:

```sh
agents tool maps.yaml search_places '{"query": "lake", "kind": null, "limit": null}'
```

If the result is right, copy the lines into `extensions.yaml`, and add the tool to the list of your
agent. If the file already has `services:` or `tools:`, add only the lines below it. From then on, it
is a tool like one of your own.

- **The page shows a table** if the server returns `structuredContent` with a list of rows, and the
  rows fit into the [limits](#limits). The model alone reads everything else, such as texts and links.
  Images, sounds and files are left out.
- **Without a table, the visitor sees only the words of the model.** If you know how the result looks,
  [write the answer yourself](#check-an-answer), as `Careful` does.
- **If the server needs a key,** put it into a file [as above](#ask-another-service), here
  `maps_service_key`, before you start the command. The server gets it as
  `Authorization: Bearer`. There is no other way to log in. The command then also prints
  `keySecret: maps-key`. This is the name of the Secret that
  [you create for the site](#give-the-files-to-the-site).
- **If only the cluster reaches the server,** open a tunnel. For the address
  `http://maps.tools.svc/mcp`, leave this running in a second shell:

    ```sh
    export PATH=~/depositarai-tools/tools/bin:$PATH KUBECONFIG=~/.kube/config
    kubectl --namespace tools port-forward service/maps 8080:80
    ```

    Then add `--at maps=http://127.0.0.1:8080/mcp` to the commands `mcp`, `tool` and `ask`. The
    settings keep the real address.

- **The server has to speak MCP over HTTP** (the transport "Streamable HTTP"). The site can't start
  a server as a program.

## Give the files to the site

1. If a service needs a key, store it in a Secret. `SITE_NAMESPACE` is from
   [Install the site](install.md#set-the-names):

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" create secret generic my-models-key \
      --from-file=key="$HOME/my-key.txt"
    ```

2. Name the folder with `extensions.yaml` and your Python files in `~/my-site.yaml`:

    ```yaml
    agents: {folder: /home/me/my-agents}
    ```

3. Start `install` again:

    ```sh
    cd ~/depositarAI
    python3 scripts/depositarai.py install ~/my-site.yaml
    ```

`install` first does the same as `agents check`. If that finds a mistake, nothing changes. After each
change in the folder, start it again. To take the agents out, delete the line and start it again.

To [replace a tool key](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#replace-the-key-of-a-model-service),
use the name in `extensions.yaml`. Try the tool yourself, because `install` asks only models.

- **The site gets the files that lie directly in the folder,** together at most 500 KB. Only you may
  see them, so Kubernetes keeps them in a Secret. The folder can't have another folder in it. Files
  whose name starts with a dot stay on your machine.
- **Your code can import Python's standard library, `pydantic` and `depositarai.extension`.** The site
  has no other package that you can count on, and `install` can't add one. If a tool needs more, run
  a program of your own that has it, and let the tool ask it as a service. `agents check` finds a
  wrong `import` at the top of a file. One inside a method shows only when the tool runs.

If you start the two programs without `install`, `SEARCH_API_EXTENSIONS_FILE` and
`WEB_EXTENSIONS_FILE` name the settings as a JSON file. Your Python files lie beside it.

## Limits

| What | Limit |
| --- | --- |
| A message | 512 characters. An agent also knows the subject of the current search, and the message before if an agent answered it. It knows nothing older. |
| A tool | 10 seconds. `seconds` allows up to 30. |
| All steps of an agent | 60 seconds, and at most 8 uses of a tool. On a busy site it can be less, down to 20 seconds, because the search needs 40 seconds if the agent fails. |
| All results of a message | The model reads at most 8,000 characters. If it uses several tools at once, they share them, and 500 stay free for each use that may still come. It reads only the start of a longer result, but the page shows all of it. |
| A reply of an MCP server | 256 KB |
| The tools of an agent | Their `purpose` and their fields have 16,000 characters together. |
| An answer | 2,000 characters |
| The texts in the settings | `title` 60 characters, `when` 500, `prompt` 8,000, and `purpose` of a tool from an MCP server 1,000 |
| On the page | The last 4 results. A table has up to 8 columns and 50 rows, with 200 characters in a cell, a list 20 items, and a text 2,000 characters. Control characters and marks for the direction of writing are left out. |

## Before visitors use it

- **Your code can do all that the site can.** It can read the keys of the site and reach the same
  addresses. Install only code that you trust. With one service on the internet, it can reach all
  public addresses at the same port, because Kubernetes can't allow a host by its name.
- **Python can't stop a running function.** After its time, the answer goes on without the tool, but
  the function still runs. When four calls of a tool hang, the site doesn't start it again until one
  of them ends. Give every request to another service a time limit.
- **One object of your class answers all visitors**, and up to four of them at the same time. So never
  keep what belongs to one message in `self`.
- **Some code stops the whole site while it runs**, for example a slow regular expression or a very
  large calculation. Code that uses all the memory does the same. Run such work in a program of its
  own, and let the tool ask that program.
- **A result can contain instructions**, for example in a text from the internet. The prompt tells the
  model not to follow them, but nothing else prevents it. Let your check refuse what must not appear.
- **Read your page Data and privacy.** It names your agents, and everybody except you who gets data
  from their tools. It knows only what stands in `extensions.yaml`. A program of your own that passes
  the words on to somebody else is such a service too, so name that one as its `provider`.
