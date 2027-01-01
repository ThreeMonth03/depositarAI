# Add your own agents and tools

The site searches for datasets. It can also answer other messages, such as "3 feet in metres?".
You add two things for that, and the code of the site stays as it is:

- A **tool** does something: a calculation, or a request to another service. It is a Python class,
  or it comes [from an MCP server](#tools-of-an-mcp-server).
- An **agent** answers one kind of message with the tools that you give it. It is an entry in a
  settings file.

The base classes are in
[extension.py](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/extension.py).
That file is all that your agents and tools may import from the site. It says what each method
gets and returns. If you want to change the search itself, for example the question that it gets or
a line about its results, read [Add a step of your own](../reading-the-code.md#add-a-step-of-your-own)
instead.

## What happens to a message

1. The site checks the message, as it does without agents. No agent gets a message that is unsafe
   or that comes from a person in distress.
2. A model chooses who takes the message: one of your agents, or the search. You can also let the
   visitor choose.
3. The agent uses its tools, one after the other, and writes an answer.
4. The page shows the answer, the results of the tools, and the name of the agent. As long as this
   is the latest reply, one click gives the message to the search instead.

If an agent fails, the site goes on as if it had no agents: it searches, or it refuses a message that
isn't about data. If only a tool fails, the model reads why and can still answer. If a search step of
your own fails, the visitor reads that the search is unavailable, and gets no results. In the log,
`conversation_failed` names the step.

## The settings

All files lie in one folder: your Python files, and `extensions.yaml`:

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

`my_tools.Convert` is the class `Convert` in the file `my_tools.py`. If you want to try the commands of
this page, take [my_tools.py](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/my_tools.py),
[messages.yaml](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/messages.yaml)
and [replies.yaml](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/operations/agents/fixtures/replies.yaml).

| Key | Meaning |
| --- | --- |
| `chooser` | `model`: a model reads `when` of each agent and chooses. This is one more short request for almost every message. If the model isn't sure, the search takes the message. `visitor`: buttons with the names of the agents are below the search box, and a message goes to an agent only after a click. |
| `tools` | A name for each tool, and its class. `seconds` changes how long it may take, and `services` names [the services](#other-services) that it uses. |
| `title` | The name of the agent on the Chinese and on the English page |
| `when` | Tells the model which messages the agent gets. Write what the visitor wants, and be exact. |
| `prompt` | Tells the model of the agent what to do. The site adds how to use the tools, and that the answer is in the language of the page. A request that doesn't name the language of the page gets the language of the message. |
| `tools` of an agent | The names of the tools that it may use, or `[]`. `catalog_search` searches your catalog and needs no entry under the first `tools`. |
| `steps` | How often the agent may use a tool for one message: 1 to 8, or 4 without this key |
| `class` of an agent | A subclass of `Agent` that checks each answer. When all tools in one reply work, you can offer an answer with `after_tools`. If it returns `None` or raises an error, the agent asks the model again. |

In `after_tools` you see the same shortened results as the model, so check `step.result` for a `note`.

**With `model`, start with at most three agents.** The more agents a site has, the more often the
model chooses the wrong one. We measured this in December 2026 with our own answer model, gpt-oss 20B:

| Agents on the site | Messages that reached the right agent | Searches that went to an agent |
| --- | --- | --- |
| 1 | 12 of 12 | 1 of 168 |
| 3 | 32 of 36 | 1 of 168 |
| 8 | 79 of 96 | 1 of 168 |

There are no settings for a fixed order of tools, for a vote, or for a question to a second model. A
tool can do all of this, because `run` is ordinary Python. If one step needs the result of another,
write one tool that does both.

## Other services

**Name each address that gets data from a tool,** also if you run the service yourself. The site opens
its network only for these services, and the page **Data and privacy** tells your visitors who gets
their words.

```yaml
services:
  models:
    address: https://models.example.org/v1
    provider: Example Ltd.
    keySecret: my-models-key
```

| Key | Meaning |
| --- | --- |
| `address` | It needs `https://`, unless it is a private IPv4 address or a service in the cluster, such as `http://ollama.models.svc:11434`. |
| `provider` | Who runs the service, as your visitors see it. If you run it yourself, write `own`. Then the page doesn't name it. |
| `keySecret` | The Secret in Kubernetes that has the key under the name `key`. Leave it out if the service needs none. |

A tool finds both in `self.services["models"]`, as `address` and `key`.

## Tools of an MCP server

Many services offer their tools over MCP, the Model Context Protocol. For these you write no Python.
`agents mcp` asks the server and prints the settings of each tool, for you to copy into
`extensions.yaml`. If your file has `services:` or `tools:` already, put the new entries below that
line, because each name may stand there only once. If one of your tools has the same name as a new one,
rename one of them. Before the first time, define the command `agents` as in [Try it](#try-it):

```sh
agents mcp maps https://maps.example.org/mcp "Example Maps"
```

**Read these settings, because the model does what their texts say.** They come from the server. Change
what isn't right, and delete the tools that you don't need. The site doesn't ask for the list again, so
nobody can change a text later.

**Give a site for the public only tools that read.** Every visitor can bring an agent to use its tools,
also one that writes, sends or deletes. Above each tool stands what the server says about that. This is
only its word.

- The page shows a table if the server returns `structuredContent` with a list of rows that fits [the
  page](#limits). The model alone reads everything else, also a list with more than 50 rows.
- A tool with an input that the site can't offer is left out. The printed settings say why.
- The server has to speak MCP over HTTP (the transport "Streamable HTTP"). It gets the key as
  `Authorization: Bearer`. There is no other way to log in.
- If only the cluster reaches the server, open a tunnel with `kubectl port-forward`, and add
  `--at maps=http://127.0.0.1:8080/mcp` to the commands.

## Try it

You need the code, but no running site. For Python, take the tools from [Install the
site](install.md#get-the-code-and-the-tools), or a [Python
checkout](../development.md#set-up-the-python-checkout) if you have one. In every new shell, enter
this first:

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH
agents() { python3 ~/depositarAI/scripts/depositarai.py agents "$@"; }
```

| Command | What it does |
| --- | --- |
| `agents check extensions.yaml` | Checks the settings, the files beside them, your classes, and your [search steps](../reading-the-code.md#add-a-step-of-your-own) if the folder has a `flow.yaml` |
| `agents tool extensions.yaml convert '{"length": 3, "unit": "foot"}'` | Uses one tool. Shows what the model reads, and after `page:` what a visitor sees. |
| `agents ask extensions.yaml "3 feet in metres?"` | Answers a message with your model service |
| `agents choose extensions.yaml messages.yaml` | Counts how often the model chooses the right agent. `messages.yaml` has a list of messages for each agent, and one for `search`. |

`agents check` first prints the steps of a search. With a `flow.yaml` of yours, it shows your steps and
those beside them, for example [`ours`](../reading-the-code.md#add-a-step-of-your-own):

```text
   ours: our_datasets.CountOurs <- search.reply | from ….turn_replies import TurnResponse
      counted: TurnResponse -> end
```

- `<-` names the step and the outcome that lead to yours, and the line to import what it gets.
- Below stands where each outcome leads. `unused` means that your file gives it no next step.
- `message.search differs from built-in (next)` means that your file changes `next` of our step
  `search`.
- `Missing from message: count` means that your file leaves out our step `count`.

If a class can't start, the terminal shows the error. The site logs only its kind and the name.

Before you use `chooser: model`, and before you add an agent, count with at least 20 messages of each
kind. An agent that takes searches away does more harm than one that misses a message.

`agents ask` can also do without a model: `--agent units --replies replies.yaml` plays the replies
from a file. `catalog_search` finds only four invented datasets in a trial.

Save the settings above as `~/my-site/agents/extensions.yaml` and put `my_tools.py` beside it.
Save this test as `~/my-site/test_units.py`. The tools really run.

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

Run this from the root of the repository. You should see one test pass.

```sh
PYTHONPATH=src python -m pytest ~/my-site/test_units.py
```

`agents ask` and `agents choose` take the address of the model from the environment, with the values
that also stand under `models` in the settings of your site:

```sh
export SEARCH_API_ANSWER_API=openai
export SEARCH_API_ANSWER_ADDRESS=https://models.example/v1
export SEARCH_API_ANSWER_MODEL=the-name-at-the-service
```

For the model that checks each message, do the same with `SCOPE` in place of `ANSWER`. If your
settings have `scope: {use: answer}`, set only `SEARCH_API_SCOPE_USE=answer`.

If your site searches another catalog than depositar, also [set
`DEPOSITAR_SITE`](another-ckan-site.md#give-the-keys-to-another-command). Without it, the
model reads examples from Taiwan, and "today" follows the clock of Taipei.

If a service needs a key, the commands read it from a file that only you can read:
`/run/secrets/answer_model_key`, `/run/secrets/scope_model_key`, or for the service `models` from above
`/run/secrets/models_service_key`:

```sh
sudo install -D -m 0600 -o "$(id -un)" ~/my-key.txt /run/secrets/models_service_key
```

## Give the files to the site

1. If a service needs a key, store it in a Secret. `SITE_NAMESPACE` is from
   [Install the site](install.md#set-the-names):

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" create secret generic my-models-key \
      --from-file=key="$HOME/my-key.txt"
    ```

2. Name the folder in `~/my-site/site.yaml`:

    ```yaml
    agents: {folder: agents}
    ```

    This is the folder `agents` beside `site.yaml`. For a folder in another place, write its whole
    path.

3. Start `install` again. It first does the same as `agents check`. If that finds a mistake, nothing
   changes:

    ```sh
    cd ~/depositarAI
    python3 scripts/depositarai.py install ~/my-site/site.yaml
    ```

Do this after each change in the folder. To take the agents out, delete the line and start `install`
again.

To [replace a tool key](models.md#replace-the-key-of-a-model-service),
use the name in `extensions.yaml`. Try the tool yourself, because `install` asks only models.

- **The site gets the files that lie directly in the folder,** together at most 500 KB. Only you may
  see them, so Kubernetes keeps them in a Secret. The folder can't have another folder in it. Files
  whose name starts with a dot stay on your machine.
- **Agents and tools can import Python's standard library, `pydantic` and `depositarai.extension`.**
  If a tool needs more, let it ask a service of your own. A search step can import all of
  `depositarai`.
- **A tool finds a file of yours beside its code**, as in
  `Path(__file__).with_name("opening-hours.csv")`.

If you start the two programs without `install`, `SEARCH_API_EXTENSIONS_FILE` and
`WEB_EXTENSIONS_FILE` name the settings as a JSON file. Your Python files lie beside it.

## Limits

| What | Limit |
| --- | --- |
| A message | 512 characters. An agent also knows the subject of the current search, and the message before if an agent answered it. It knows nothing older. |
| A tool | 10 seconds. `seconds` allows up to 30. `catalog_search` has 25. |
| Failures of one tool | After two, the agent does without it for the rest of the message. Finding nothing isn't a failure, and neither is an error that an MCP server reports. |
| All steps of an agent | 60 seconds, and at most 8 uses of a tool. On a busy site it can be less, about 10 seconds, because the search needs 40 seconds if the agent fails. |
| All results of a message | The model reads at most 8,000 characters. If it uses several tools at once, they share them. It reads only the start of a longer result. For a long list it reads numbered titles first, then the whole descriptions that fit. A note says if titles were shortened or how many descriptions were left out. Of a longer table, it reads the column names, the whole rows that fit, and how many rows there are. The page shows more, as the last row says. |
| A reply of an MCP server | 256 KB, or 4 MB for the list of its tools |
| The tools of an agent | Their `purpose` and their fields have 16,000 characters together. If these and the `prompt` leave the model fewer than 2,000 characters for results, the site refuses the settings and names the agent. |
| An answer | 2,000 characters |
| The texts in the settings | `title` 60 characters, `when` 500, `prompt` 8,000, and `purpose` of a tool from an MCP server 1,000 |
| On the page | The last 4 results that the page can show. A table has up to 8 columns and 50 rows, with 200 characters in a cell, a list 20 items, and a text 2,000 characters. |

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
  model not to follow them, but nothing else prevents it. Let your subclass of `Agent` refuse what must
  not appear: if its `answer` raises `ValueError`, the message goes to the search.
- **Read your page Data and privacy.** It names your agents, and everybody except you who gets data
  from their tools. It knows only what stands in `extensions.yaml`. If a program of your own passes the
  words on to somebody else, name that one as its `provider`.
