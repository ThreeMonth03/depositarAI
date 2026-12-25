# Follow one search

This page follows one question through the code, from the search box to the
answer. It is for developers who want to know which function does what, or why a
search went wrong. You should know Python. [How it works](architecture.md)
explains the same way without code, and why it is built like this.

## One search, step by step

Our example is 「找 2016 年臺南的水質資料，只要 CSV」, which means "find water
quality data of Tainan from 2016, only CSV". Two programs handle it:

- The **website server** talks to the browser and remembers the search. Its code
  is in `src/depositarai/website_backend`. Logs and older texts call it BFF.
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
| It loads the session | `TurnView.post`, `_turn` | [website app.py] |
| It adds the search so far | `upstream_turn` | [user_turn.py] |
| It sends `POST /v1/turn` to the search API | `admitted_turn`, `Upstream.turn` | [website turn.py], [upstream.py] |

The search API remembers nothing. It gets the search so far with every question and
returns the new one, and the website server stores it.

### From the sentence to the conditions

A program finds the phrases that can be conditions, and numbers them:

```text
1 = 2016 年 (time)   2 = 臺南 (place)   3 = CSV (format)
```

The answer model then gives each number a role, such as `include` or `remove`, and
names the topic, 水質 (water quality). It never writes a year, a place or a format, so
it can't invent one.

| What happens | Function | File |
| --- | --- | --- |
| The search API checks its key | `BoundaryMiddleware` | [middleware.py] |
| The question waits for a free place | `ConversationEngine.turn` | [engine.py] |
| A program finds these phrases | `read_mentions` | [mentions.py] |
| Two models say whether this is a search for data | `classify`, `asks_for` | [scope.py], [second_opinion.py] |
| The answer model gives the roles and the topic | `planner_request`, `read_reply` | [ask.py] |
| A program applies the roles to the search | `apply_roles` | [apply.py] |

`ConversationEngine._planned` calls the last four in this order.
[How a question is read](reference/questions.md) explains the rules behind them.

### From the conditions to the cards

The search API looks for datasets in two ways at the same time: by the same words
and by a similar meaning. It joins the two lists, and the reranker puts the best
ones first.

| What happens | Function | File |
| --- | --- | --- |
| The topic is translated, because some datasets are described only in English | `topic_forms` | [engine.py] |
| The search starts | `execute_search`, `RetrievalEngine.search` | [search.py], [retrieval engine.py] |
| Both searches run in OpenSearch, with the conditions as filters | `retrieve_with_embedding` | [pipeline.py] |
| The two lists become one | `_reciprocal_rank_fusion` | [pipeline.py] |
| The reranker scores each dataset | `rerank_candidates` | [rerank.py] |
| The search API sorts the datasets, mainly by their scores, and leaves out the last ones | `render_cards`, `ordered_rows` | [cards.py], [ranking.py] |
| It moves some to the front, if the visitor asked for the newest data, named a place or loads more results | `_ordered` | [answer.py] |
| The website server puts the relevant ones that fit all conditions first | `_as_shown` | [website turn.py] |

The website server then removes all fields that the browser doesn't need
(`browser_turn` in [public_reply.py]), and the page shows the cards.
[How results are ordered and summed up](reference/results.md) has the details.

### The AI summary

If at least one card is relevant, the page sends a second request,
`POST /api/overview`. So nobody waits for the summary to see the cards.

| What happens | Function | File |
| --- | --- | --- |
| Before it sends the cards, the website server stores up to five relevant datasets for the summary, at most two of the same publisher | `_overview_request` | [website turn.py] |
| The page asks for the summary | `useOverviews` | [overview.ts] |
| The website server sends these datasets to the search API | `admitted_overview` | [website turn.py] |
| The answer model, or the model for the summary if there is one, describes up to three of them | `generate` | [overview ask.py] |
| A program checks each sentence and adds title, period and formats | `checked_sentences` | [sentences.py] |
| The website server gives each source the number of its card on the page | `_overview_sentences` | [website turn.py] |

### Calls to the models

All calls to a model or to OpenSearch go through `backend.call(name, …)`. Look for
the name to find the other side:

| Name | Goes to | Function |
| --- | --- | --- |
| `scope` | The model for the [subject check](reference/questions.md#when-a-message-is-refused), if the site has one | `run` in [backend_operations.py] |
| `conversation_…` | Answer model. `MODEL_TASKS` lists the names. `conversation_overview` goes to the model for the summary, if there is one. | `ConversationBackend.dispatch` in [conversation_backend.py] |
| `retrieve` | OpenSearch and the embedding model | `search` in [index.py] |
| `rerank` | Reranker | `run` in [backend_operations.py] |

## Why did a search go wrong?

Find what you see on the page, and start with the function beside it. The tests
show the cases that are known already. `make test TESTS=…` runs them.

| What you see | Look here first | Tests |
| --- | --- | --- |
| Above the results, another year, place or format than the visitor wrote | `read_mentions` in [mentions.py] | `tests/api/conversation/turn/test_mentions.py` |
| The right condition, but it replaced another one or was left out | `apply_roles` in [apply.py], then the prompt in [ask.py] | `tests/api/conversation/turn` |
| A dataset of another year in the list | `_time_state` in [predicates.py] | `tests/conditions` |
| A normal question was refused | `_judge` in [engine.py] | `tests/api/conversation/test_second_opinion.py` |
| A dataset is missing | `_retrieve_with_embedding` in [pipeline.py], which finds the datasets, then `render_cards` in [cards.py], which cuts the list | `tests/api/retrieval` |
| A strange order | `_as_shown` in [website turn.py], which sorts last, then `_ordered` in [answer.py] and `ordered_rows` in [ranking.py]. The scores come from `rerank_candidates` in [rerank.py]. | `tests/website_backend/test_website.py`, `tests/website_backend/test_load_more.py`, `tests/api/retrieval` |
| "I searched using your original words", without conditions | `_run` in [engine.py]. The log has `conversation_degraded` with the cause. | `tests/api/conversation/test_degraded_search.py` |
| No summary, or a sentence without an explanation | `checked_sentences` in [sentences.py]. The website logs the reasons in `overview`. | `tests/api/conversation/test_overview.py` |
| An error message | The [log lines of this request](reference/logs.md#follow-one-request) | |

**Replaced or left out?** After a follow-up, the page says what the message did, for
example "Added: CSV. Removed: PDF." In the reply of the search API, `changes` has the
same as `added`, `removed` and `kept`. If a condition was replaced, the old one stands
under `removed` and the new one under `added`. One that was left out stands in none of the
three. A notice names it instead, for example with "Filters not applied: …".

If the visitor shared the search with us, its record shows what each step got and
returned. [Shared searches](reference/logs.md#shared-searches) says how to read it.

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

1. Add a line `breakpoint()` in `ConversationEngine._planned`, before
   `edits_only = …`.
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
    (Pdb) p state.time
    Interval(start='2022', end='2022', role='coverage')
    ```

4. Remove the line again.

## Add an endpoint

A new address such as `/api/example` needs a change in five places:

1. [website app.py]: write the view, and add its `path(…)` in `create_app`. In
   [boundary.py], add the address to `_WEB_ROUTES`. If it answers `GET`, add it to
   `access_check` too, but only if it changes nothing.
2. [public_models.py] and [public_reply.py]: describe the reply, add it to
   `PUBLIC_RESPONSES`, and set `public_reply` on the view.
3. [gateway_config.py]: add a `route(…)`. Without it, the tests of the website server
   pass, but the public site answers 404.
4. [http.conf] and [abuse.conf]: give the address a class for the logs.
5. [endpoints.ts]: call it from the page.

Then renew the TypeScript types with `make format`, and run the tests. Some of them
have a list of all addresses, and fail until yours is in it:

```sh
make test TESTS="tests/website_backend tests/deployment/public_entry"
```

If the search API needs a new address too, add it in [API app.py], in
`ROUTE_CLASSES` in [middleware.py], and in [upstream.py].

## If you know FastAPI

Both programs use Django with Django REST Framework, but only for requests and
replies. There is no database, no `manage.py` and no admin page. Start with
`create_app` near the end of [website app.py] or [API app.py].

| FastAPI | Here |
| --- | --- |
| The decorator `app.get("/healthz")` | `path("healthz", Health.as_view())` in `create_app` |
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
[website turn.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/turn.py
[upstream.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/upstream.py
[public_models.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py
[public_reply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py
[API app.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py
[middleware.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/middleware.py
[backend_operations.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/backend_operations.py
[conversation_backend.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/conversation_backend.py
[engine.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/engine.py
[mentions.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/mentions.py
[scope.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/scope.py
[second_opinion.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/second_opinion.py
[ask.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/ask.py
[apply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/apply.py
[search.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/search.py
[answer.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/answer.py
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
[http.conf]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/web-nginx/http.conf
[abuse.conf]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/edge-tls/abuse.conf
