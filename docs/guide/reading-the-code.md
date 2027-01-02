# Follow one search

This page follows one question through the code, from the search box to the
answer. It is for developers who want to know which function does what, or why a
search went wrong. You should know Python. [How it works](architecture.md)
explains the same way without code, and why it is built like this.

## Five questions that a test answers

A test is often the shortest answer. Search the file for the name of the test.

| Question | Test | File |
| --- | --- | --- |
| Why was a message refused although one model allowed it? | `test_an_overruled_refusal_leads_to_a_search_or_a_refusal` | [test_second_opinion.py] |
| What is computed again when the title of a dataset changes? | `test_legacy_recipe_recomputes_only_the_changed_embedding_input` | [test_vectors.py] |
| What do I change to add a filter? | `test_one_more_choice_filters_without_a_new_index` | [test_choices.py] |
| Which card is "the second one"? | `test_the_second_one_is_the_second_card_of_the_page` | [test_card_order.py] |
| Can an old summary appear below a new search? | `test_a_new_turn_while_waiting_stops_the_old_summary` | [test_cancellation.py] |

## One search, step by step

Our example is 「找 2016 年臺南的水質資料，只要 CSV」, which means "find water
quality data of Tainan from 2016, only CSV". Two programs handle it:

- The **website server** talks to the browser and remembers the search. Its code
  is in `src/depositarai/website_backend`. In logs, `bff` stands for
  "backend for frontend", the server that works for the page.
- The **search API** reads the question and finds the datasets. Its code is in
  `src/depositarai/api`. Logs and older texts call it Conversation API.

### From the page to the search API

The page sends the sentence to the website server. The server adds the search so
far, which is the topic and the conditions in force, and passes everything on.

| What happens | Function | File |
| --- | --- | --- |
| The visitor sends a question, and the page opens a session if there is none | `submit`, `deliver` | [session.ts] |
| The page sends `POST /api/turn`, and tries again if the site is busy | `sendTurn` | [turn.ts] |
| The website server checks where the request comes from | `WebBoundary` | [boundary.py] |
| It loads the session | `TurnView.post`, `_turn` | [website app.py], [website turn.py] |
| It adds the search so far | `upstream_turn` | [user_turn.py] |
| It sends `POST /v1/turn` to the search API | `send_turn_and_update_session`, `Upstream.turn` | [website turn.py], [upstream.py] |

The search API remembers nothing. It gets the search so far with every question and
returns the new one, and the website server stores it.

### How the search API handles a message

A message goes through several steps. [flow.yaml] lists them in order. For each step, it names the
class that does the work, and the step that follows each possible result. The summary has a list of
its own, because it is a request of its own.

[flow.py] has `Piece`, the base class of all steps. A step declares what it takes (`Input`) and what
it can return (`Output`). `possible_models` names models only for the picture. It doesn't limit which
ones the step asks. To change the flow, change an arrow in `flow.yaml`, or name another class there.
An arrow can lead only to a step further down in the list. When the API starts, it checks that each
step gets the type that it takes. [A site can do the same](#add-a-step-of-your-own) without a change
here.

The first row of `message` and `literal` names two entries. `entry: {message: read, edit: edit}`
sends a message to `ReadMessage`, and a changed filter to `EditConditions`. For the picture,
`next` names the destination. If a step has several results, you can mark one
as `usual` in its class.
Two examples of other results:

- **Your site has agents:** `JudgeMessage` first hands the message to `AskAgents`.
- **Somebody asks how many datasets there are:** `CountCatalog` counts a supported request.
  If a condition cannot be checked, it explains why. If the message doesn't say what to count,
  `no_count` leads to `PlainSearch`, which searches with the filters already in force.
  To turn this off, remove the row `count` and the result `count` of `plan`.

**A step can't reach every message.** If `JudgeMessage` refuses a message, or finds that somebody is
in distress, the steps after it never see it. If the queue is full, a first question goes only as far
as `Judged`, with the separate subject model alone. If that allows it, the step that takes `NoPlan`
searches by words and meaning without planned conditions. A rule for every message belongs in
`send_turn_and_update_session` in [website turn.py].

In the [Python environment](development.md#set-up-the-python-checkout), this command draws the picture
from `flow.yaml` and the first sentence of each class:

```sh
PYTHONPATH=src python -m depositarai.api.conversation.show_flow
```

To draw a flow of your own, add `--folder` and its folder. For `literal`, set
`SEARCH_API_LITERAL_SEARCH=1`. Comments below the picture name the steps of ours that your list
leaves out.

The picture shows every possible way. One message takes only one of them. This test prints the way
of two messages:

```sh
make test TESTS=tests/api/conversation/flow/test_handbook.py::test_message_paths
```

```text
read —read→ judge —judged→ plan —planned→ apply —committed→ search —reply→ ok
read —read→ judge —refused→ unsafe
```

Both times, somebody asks for 「氣候」 (climate), and stand-ins answer for the models and the index.
Each arrow carries the result that a step returned, one of those under `next` in `flow.yaml`. The
first message ends with a list of datasets. For the second, the stand-in for the subject model
says that the message is unsafe: `JudgeMessage` refuses it, and no later step runs. After you
change a step of this repository, run the test again to see where a message goes now.

The thick line shows an ordinary search. The dashed arrow shows where the
engine restarts with `NoPlan` for a plain search when the queue is full and
the subject model accepts a first question. A frame stands for a file, and
a click on a step opens it.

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
    reply(["Results or an answer"]):::door
    message(["A visitor sends a message"]):::door
    message ==> step_read
    edit(["A visitor changes a filter"]):::door
    edit --> step_edit
    subgraph steps["<b>Handle a message or a changed filter</b> · MessagePiece"]
        subgraph file0["<b>Understand the message</b><br>message.py"]
            step_read["<b>ReadMessage</b><br>Find dates, places, formats and other filters in the message"]:::color0
            step_judge["<b>JudgeMessage</b><br>Decide whether the site may answer<br>Can end here: refused<br>Models: subject model (scope), answer"]:::color0
            step_agents["<b>AskAgents</b><br>Let an agent of this site answer, if one fits the question<br>Can end here: answered<br>Models: answer, embedding, reranker"]:::color0
        end
        subgraph file1["<b>Decide what the visitor wants</b><br>planning.py"]
            step_plan["<b>PlanSearch</b><br>Choose the subject of the search and the role of each filter<br>Can end here: refused<br>Models: question, answer"]:::color1
            step_answer["<b>AnswerAboutDataset</b><br>Answer a question about a dataset on the page<br>Models: answer"]:::color1
        end
        subgraph file2["<b>Count datasets that match the visitor’s question</b><br>catalog_counts.py"]
            step_count["<b>CountCatalog</b><br>Say how many datasets match<br>Can end here: answered<br>Models: answer"]:::color2
        end
        subgraph file3["<b>Set the subject and the filters</b><br>actions.py"]
            step_apply["<b>ApplyPlan</b><br>Turn the plan into the next search<br>Can end here: needs topic"]:::color3
            step_edit["<b>EditConditions</b><br>Check and apply the changed filter"]:::color3
        end
        subgraph file4["<b>Search the catalog</b><br>execute/search.py"]
            step_search["<b>Search</b><br>Find the datasets, sort them and remember this search<br>Models: answer, embedding, reranker"]:::color4
        end
        subgraph file5["<b>Search for the words as typed</b><br>execute/plain_search.py"]
            step_plain["<b>PlainSearch</b><br>Search for the words of the message as they stand<br>Models: embedding"]:::color5
        end
    end
    step_read ==> step_judge
    step_judge ==> step_plan
    step_judge -->|site has agents| step_agents
    step_agents --> step_plan
    step_plan ==> step_apply
    step_plan -->|about a dataset| step_answer
    step_plan -->|count| step_count
    step_plan -->|no plan| step_plain
    step_answer --> reply
    step_count -->|list matches| step_search
    step_count -->|no count| step_plain
    step_apply ==> step_search
    step_edit --> step_search
    step_search ==> reply
    step_plain --> reply
    step_judge -.->|queue full| step_plain
    overview(["AI summary"]):::door
    reply ==> summary_collect
    subgraph summarys["<b>Write the AI summary</b> · SummaryPiece"]
        subgraph file6["<b>Draft each sentence and check it</b><br>overview/ask.py"]
            summary_collect["<b>CollectRecords</b><br>Check that the datasets are still public, and read their records"]:::color6
            summary_write["<b>WriteDrafts</b><br>Write a draft of each sentence<br>Can end here: incomplete<br>Models: summary"]:::color6
            summary_check["<b>CheckSentences</b><br>Keep the sentences that the records support"]:::color6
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

### Add a step of your own

A site can have its own steps, without a change in this repository. They lie in [the folder of its
agents](operations/your-own-agents.md#the-settings), here `~/my-site/agents`. This step is the file
`our_datasets.py`. It writes a line below the AI summary:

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

Replace `org-1` by the `id` of your institute. It is in the reply of your CKAN to
`/api/3/action/organization_show?id=NAME`.

1. Copy the list `message` from [flow.yaml] into a `flow.yaml` in the same folder, or `literal` if
   your site has no language model. Your list replaces ours as a whole.
2. Change its end, so that the results of both searches go through your step. In `literal`, only
   change `next` of the row `search`, and add the row `ours`:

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

3. Check the folder, in the [Python environment](development.md#set-up-the-python-checkout) and from
   the root of the repository. The folder also needs an `extensions.yaml`, with only `{}` if your site
   has no agents. You should see `ours: our_datasets.CountOurs` in the list `message (flow.yaml)`:

    ```sh
    python scripts/depositarai.py agents check ~/my-site/agents/extensions.yaml
    ```

4. Write a test into `~/my-site/test_our_datasets.py`. [site_flow.py] runs the real steps with your
   folder. Only the models and the catalog are stand-ins. For the list `literal`, write
   `site_engine(…, literal=True)`:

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

5. Run it at the same place:

    ```sh
    python -m pytest ~/my-site/test_our_datasets.py
    ```

Then [give the files to the site](operations/your-own-agents.md#give-the-files-to-the-site). The
classes of the search can change with every version, unlike `depositarai.extension`. So run your test
again before each update.

`MessagePiece` in [flow.py] says where else a step can stand, for example to look for synonyms too.

**A step can't ask a service of yours.** The site opens its network only for the tools of agents. Put
the data into a file beside your code, and start `install` again whenever it changes.

#### Change the question

[short_names.py] writes out the short name of a project, so that a search for "WQ-7" looks for
"water quality monitoring". It has two steps. `ForSearch` stands before `ReadMessage`, so your
agents read the long name too. The AI summary of a new search gets the words as the visitor typed
them, so `ForSummary` changes them again before `CollectRecords`. Copy the file into your folder,
put your names into `NAMES`, and begin both lists of your `flow.yaml` like this:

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

In `literal`, `ForSearch` leads to `topic`, and there is no summary. Write this test into
`~/my-site/test_short_names.py`. It checks the question that our steps and the summary get. The words
for the index come from the answer model, and its stand-in here always chooses 氣候. So also try a
search on your site:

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

### From the sentence to the conditions

`ReadMessage` finds the phrases that can be conditions, and `PlanSearch` numbers them:

```text
1 = 2016 年 (time)   2 = 臺南 (place)   3 = CSV (format)
```

It asks the answer model to give each number a role, here `include` for all three, and to name the
topic, 水質 (water quality). For a first question, it asks the [question
model](operations/models.md#let-a-small-model-read-the-questions) instead, if the site has one. The
model never writes a year, a place or a format, so it can't invent one.

| What happens | Function | File |
| --- | --- | --- |
| `ReadMessage` finds these phrases | `read_mentions` | [mentions.py] |
| It reads periods, file formats, and which conditions to keep or lift | `_times`, `_files`, `kept_fields`, `lifted_fields` | [period_mentions.py], [file_mentions.py], [condition_names.py] |
| `JudgeMessage` asks two models whether this is a search for data | `classify`, `asks_for` | [scope.py], [second_opinion.py] |
| `PlanSearch` asks the model for the roles and the topic | `planner_request`, `read_reply` | [ask.py], [reply.py] |
| `ApplyPlan` applies the roles to the search | `apply_roles` | [apply.py] |

[How a question is read](reference/questions.md) explains the rules behind them. The words
themselves, such as the names of months, counties and file formats, are in the folder [words], in
one subfolder for each language. To add or change some, edit only these files. The comments in
`words/en` say what each file does.

### From the conditions to the cards

The search API looks for datasets in two ways at the same time: by the same words
and by a similar meaning. It joins the two lists, and the reranker puts the best
ones first.

In our example, 2016 and CSV are filters. 臺南 isn't one, because the question doesn't say "only
Tainan". So `_area_key` in [edits.py] makes `prefer:67000` of its value `county:67000`, although its
role is `include`. Datasets that name it come first, and others can follow.

| What happens | Function | File |
| --- | --- | --- |
| The topic is translated, because some datasets are described only in English | `topic_forms` | [search.py] |
| The search starts | `Search.run`, `RetrievalEngine.search` | [search.py], [retrieval engine.py] |
| The search asks the worker for candidates with `retrieve` | `request_candidates` | [candidates.py] |
| Both searches run in OpenSearch, with the conditions as filters | `retrieve_with_embedding` | [pipeline.py] |
| The two lists become one | `_reciprocal_rank_fusion` | [pipeline.py] |
| The reranker scores each dataset | `rerank_candidates` | [rerank.py] |
| The search API sorts the datasets, mainly by their scores, and leaves out the last ones | `render_cards`, `ordered_rows` | [cards.py], [ranking.py] |
| It moves some to the front, if the visitor asked for the newest data, named a place or loads more results | `_ordered` | [answer.py] |
| The website server puts the relevant ones that fit all conditions first | `as_shown` | [turn_replies.py] |

The website server then removes all fields that the browser doesn't need
(`browser_turn` in [public_reply.py]), and the page shows the cards.
The next question can point to a card. "The second one" means the second card on the
page, even if the search API returned it as the third.
`test_the_second_one_is_the_second_card_of_the_page` in
`tests/website_backend/turn/test_card_order.py` shows how this fits together.
[How results are ordered and summed up](reference/results.md) has the details.

### The AI summary

In the code, the AI summary is called overview. For a relevant card the page usually sends
`POST /api/overview` after the list arrives.
With `X-Search-Summary: manual` on the turn reply, it waits for **Generate AI summary**.
The click sends `manual: true`. The website checks the live setting again before using the
one offer, so an older page gets a quiet 409 while the offer stays available.

| What happens | Function | File |
| --- | --- | --- |
| Before it sends the cards, the website server stores up to five relevant datasets for the summary, at most two of the same publisher | `overview_request` | [website overview.py] |
| The page asks for the summary | `useOverviews` | [overview.ts] |
| The website server sends these datasets to the search API | `Overviews.queue` | [website overview.py] |
| The search API starts the steps under `summary` in [flow.yaml], and waits at most 30 seconds for all of them | `OverviewEngine.overview` | [overview reply.py] |
| It reads the records of the datasets, and makes sure that none was withdrawn | `CollectRecords` | [overview ask.py] |
| The answer model, or the model for the summary if there is one, describes up to three of them | `WriteDrafts` | [overview ask.py] |
| A program checks each sentence, and adds title, period and formats | `CheckSentences`, `checked_sentences` | [overview ask.py], [sentences.py] |
| The website server gives each source the number of its card on the page | `_overview_sentences` | [website overview.py] |

The page shows no summary if the answer of the model is incomplete, or if a dataset was withdrawn in
the meantime (503). If the visitor has already searched again when the page asks for it, the summary
is out of date (409). If the site is busy (429), the page asks up to three more times.

### Calls to the models

All calls to a model or to OpenSearch go through `backend.call(name, …)`. Look for
the name to find the other side. For `retrieve`, `SearchRun.call` in [search_run.py]
calls `LocalBackend.call` in [backend.py], which runs the work in a thread.
`ConversationBackend.dispatch` in [conversation_backend.py] passes it to
`RetrievalBackend.dispatch` in [retrieval_backend.py], then to `run` in
[backend_operations.py].

| Name | Goes to | Function |
| --- | --- | --- |
| `scope` | The [subject check](reference/questions.md#when-a-message-is-refused). When the line is full, the same model reads the first four choices of the second opinion once. | `run` in [backend_operations.py], `subject` in [second_opinion.py] |
| `conversation_…` | Answer model. `MODEL_TASKS` lists the names. `conversation_plan` of a first question goes to the question model and `conversation_overview` to the model for the summary, if there is one. | `ConversationBackend.dispatch` in [conversation_backend.py] |
| `retrieve` | OpenSearch and the embedding model | `retrieve_from_index` in [index.py] |
| `rerank` | Reranker | `run` in [backend_operations.py] |

### A new dataset overnight

The [timer] starts the [service], which runs `k3s-refresh`. Follow one new dataset
on a night when the catalog passes the checks.

| What happens | Function | File |
| --- | --- | --- |
| The command starts one refresh | `main`, `run`, `_night`, `refresh_once` | [refresh run.py] |
| The site fetches the descriptions and checks the changes | `prepare`, `prepare_catalog`, `sync` | [prepare.py], [sync.py] |
| The new dataset goes into a separate index | `build_candidate`, `stage`, `build`, `write_documents` | [candidate.py], [build_index.py], [writer.py] |
| After the new API passes its checks, searches move to it | `promote`, `Cluster.switch` | [promotion.py], [cluster.py] |

## Why did a search go wrong?

Find what you see on the page, and start with the function beside it. The tests
show the cases that are known already. `make test TESTS=…` runs them.

| What you see | Look here first | Tests |
| --- | --- | --- |
| Above the results, another year, place or format than the visitor wrote | `read_mentions` in [mentions.py] | `tests/api/conversation/turn` |
| The right condition, but it replaced another one or was left out | `apply_roles` in [apply.py], then the prompt in [prompts.py] | `tests/api/conversation/turn` |
| A dataset of another year in the list | `_time_state` in [predicates.py] | `tests/conditions` |
| A normal question was refused | Check both votes in `JudgeMessage` in [message.py] and the plan in [planning.py]. A failed plan can restore a refusal. | `tests/api/conversation/test_second_opinion.py` |
| A dataset is missing | [Ask the site](operations/messages.md#a-dataset-doesnt-appear) where the dataset falls out. Then check `_retrieve_with_embedding` in [pipeline.py] and `render_cards` in [cards.py]. | `tests/api/retrieval` |
| A strange order | `as_shown` in [turn_replies.py], which sorts last, then `_ordered` in [answer.py] and `ordered_rows` in [ranking.py]. The scores come from `rerank_candidates` in [rerank.py]. | `tests/website_backend/turn/test_card_order.py`, `tests/website_backend/test_load_more.py`, `tests/api/retrieval` |
| Plain results without conditions | `PlainSearch.run` in [plain_search.py] after a failed plan, or `_claim_turn_or_reserve_plain_search` in [engine.py] when the queue is full. `conversation_degraded` gives the cause of an attempt. Count only turns with `status=degraded` and `has_search=true`. | `tests/api/conversation/test_degraded_search.py` |
| No summary, or a sentence without an explanation | `checked_sentences` in [sentences.py]. The website logs the reasons in `overview`, which [website overview.py] writes. | `tests/api/conversation/overview` |
| An error message | The [log lines of this request](reference/logs.md#follow-one-request) | |

**Replaced or left out?** After a follow-up, the page says what the message did, for
example "Added CSV. Removed PDF." In the reply of the search API, `changes` has the
same as `added`, `removed` and `kept`. If a condition was replaced, the old one stands
under `removed` and the new one under `added`. One that was left out stands in none of the
three. A notice names it instead, for example with "Filters not applied: …".

If the visitor shared the search with us, its record has the evidence of the main steps: the
conditions before and after it, what both searches found, and the order of the reranker. [Shared searches](reference/logs.md#shared-searches) says how
to read it.

## Try it yourself

You need the [Python environment](development.md#set-up-the-python-checkout), but
no model and no running site.

### See what the program reads

This prints the conditions that the program finds in a sentence:

```sh
python - <<'END'
from depositarai.api.conversation.turn.mentions import read_mentions
for mention in read_mentions("找 2016 年臺南的水質資料，只要 CSV"):
    print(mention.field, mention.text, mention.values)
END
```

You should see these three lines:

```text
time 2016 年 ('2016', '2016')
place 臺南 ('county:67000',)
formats CSV ('CSV',)
```

### Stop inside a search

The tests run the real search API and replace only the models and OpenSearch. So
you can stop in the middle of a request:

1. Add a line `breakpoint()` in `apply_plan` in [actions.py], just after
   `previous = request.state`.
2. Run a test in which somebody asks for last year instead of 2022:

    ```sh
    python -m pytest tests/api/conversation/test_conversation_condition_edits.py \
      -k test_relative_time_switch
    ```

3. The test stops there. `p` prints a value, `n` runs the next line, `s` goes into
   a function, and `c` continues:

    ```text
    (Pdb) p request.query
    '改找去年'
    (Pdb) p [(m.text, m.values) for m in mentions]
    [('去年', ('2025', '2025'))]
    (Pdb) p previous.time
    Interval(start='2022', end='2022', role='coverage')
    ```

4. Remove the line again.

## Add an endpoint

A new address such as `/api/example` needs a change in five places:

1. [website app.py]: write the view. In `create_app`, add its `path(…)` and log
   class to `routes`. If it answers `GET` and changes nothing, add it to
   `access_check` in [boundary.py] too.
2. [public_models.py] and [public_reply.py]: describe the reply, add it to
   `PUBLIC_RESPONSES`, and set `public_reply` on the view.
3. [gateway_config.py]: add a `route(…)`. If it takes only POST, add its name to
   `POST_ONLY_APIS` in [policy.py] instead. The gateway and the browser check
   both use this list.
4. [audit-route.conf]: give the address the same log class as in Django.
   All three proxies use this map. For a new class, also check the list for
   defense counts in [collector.alloy].
5. [endpoints.ts]: call it from the page.

An address outside `/api/` also needs a `location` in the files beside [audit-route.conf], and an
entry in `BACKEND_PATHS` of `tests/support/web_spec_server.py`, which serves the browser tests.

Then renew the TypeScript types with `make format` and run the tests.
`test_routes.py` compares Django's addresses and methods with the gateway's.
`test_request_layers.py` checks the log classes, the browser check and the
request size limit:

```sh
make test TESTS="tests/website_backend tests/deployment/public_entry \
  tests/http_server/test_routes.py tests/deployment/test_request_layers.py"
```

If the search API needs a new address too, add its path and log class to
`routes` in [API app.py] and call it from [upstream.py].

## If you know FastAPI

Both programs use Django with Django REST Framework, but only for requests and
replies. There is no database, no `manage.py` and no admin page. Start with
`create_app` near the end of [website app.py] or [API app.py].

| FastAPI | Here |
| --- | --- |
| The decorator `app.get("/healthz")` | `path("healthz", HealthView.as_view())` in `create_app` |
| A function for a request | A method named after the HTTP method, such as `async def get(self, request)` |
| A Pydantic model as argument | `Model.model_validate(request.data)` at the start of the method |
| `response_model=` | `public_reply` on the view, checked in `finalize_response` |
| `Depends(…)` | Arguments of `as_view(…)`, or variables of `create_app` |
| `request.state` | `request.scope["state"]` |
| `HTTPException` | `problem(status, code)` in [boundary.py] |
| `TestClient(app)` | `ASGITestClient(app)` in `tests/support` |
| `/docs` | [The API](reference/api.md), written by hand |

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
[candidates.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/candidates.py
[search_run.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/search_run.py
[backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/backend.py
[retrieval_backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/retrieval_backend.py
[index.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/index.py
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
[predicates.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/conditions/predicates.py
[gateway_config.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/gateway_config.py
[policy.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/public_entry/policy.py
[audit-route.conf]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/web-nginx/audit-route.conf
[collector.alloy]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/files/collector.alloy
[planning.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/planning.py
[message.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/message.py
[scope.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/scope.py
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
[site_flow.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/site_flow.py
[short_names.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/api/conversation/fixtures/short_names.py
