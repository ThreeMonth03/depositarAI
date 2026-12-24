# Search capacity

The site answers one search at a time with its models. Four more can wait. What doesn't fit
gets plain results, found without the models. This page explains how that works, how you find
out how many searches your hardware can do, and what you can change.

```mermaid
flowchart LR
    V[Visitor] --> W[Website server]
    W --> Q[Line in the search API]
    Q -->|one at a time| G[Models and reranker on the GPUs]
    Q -->|line full, or 30 seconds over| P[Plain search on the CPU]
    P -->|plain searches full| B[busy: the page tries again]
```

## What happens when many people search

1. **It runs.** A search starts at once if no other one is running.
2. **It waits,** for at most 30 seconds. There are four places, and one of them is kept for
   the private entry. A visitor can have one search in the line or running, and a network one in
   the line. So nobody can fill the line alone.
3. **It becomes a plain search.** The API looks for the words as they were typed, without
   conditions, reranker or AI overview. Earlier conditions are gone, and the page says so. The
   reply has the status `degraded`. Two of these can run at once, but only one from the public
   entry, so that the private entry keeps a place.
4. **It is refused** with 429 `busy`, if there is no room for a plain search either. The page
   tries again by itself, up to three times within a minute, and then shows a button. The quota
   for this search [comes back](PUBLIC_ACCESS.md#what-counts).

A change in the condition bar and “search anyway” never become a plain search. They go from
step 2 to step 4.

If one search takes 7 seconds, the site can do about eight or nine in a minute, and the last
one in the line waits 28 seconds.

The AI overview has a line of its own: one runs, four wait, for at most 15 seconds. Of each
network, one can wait.

The API recognizes a visitor and a network only by values that the website server makes with a
random key. So it knows that two searches come from the same place, but not from where. The key
is new after each restart. A visitor with a new identity also has a new place in the line, but
the same network.

## Measure it

Do this only on a site that you may load, while nobody else uses it:

```sh
python3 scripts/depositarai.py measure-search-capacity \
  --origin "$test_origin" --overview --output "$capacity_report"
```

It lets 1, 2, 4 and then 8 visitors search without a break, one minute each. Then it lets one
visitor flood the site while another one searches normally. Before it starts, it says how long this
can take. `--help` lists the options.

- If the address that you connect to differs from the origin of the site, add `--url`. For a
  certificate of your own, add `--ca-file`. If the site needs a cookie, put it into the variable
  `SEARCH_LOAD_COOKIE`.
- The public entry gives only the total time, and its quotas also count here. For the time of each step,
  use the private address of the website and add `--private-diagnostics`.
- After 20 unexpected errors, it stops and ends with 1.

| In the report | What it tells you |
| --- | --- |
| `completed_per_minute` | How many full searches the site can do |
| `latency_seconds` | How long they took, with the time in the line: half of them (`p50`), 95 of 100 (`p95`), and the longest |
| `degraded_ratio` | How many got plain results. A few can also come from an answer model that gave no plan twice. The log of the API has the reason (`conversation_degraded`). |
| `rejected_429_ratio` | How many were refused |
| `server_stage_median_ms`, `slowest_stage` | Where the time goes. `slowest_stage` is the step to look at first. |
| `flood.probe` | What the normal visitor got during the flood. It should have no 429. |

Write the result into the Issue or PR, with the version and the hardware, and keep the report itself
private. If you compare two versions, use the same questions in the same order, and start
both with an empty cache.

## Let more searches run at once

The Helm value `aiConcurrency` has five numbers, and all of them are 1:

| Value | Range | How many at once |
| --- | --- | --- |
| `max_inflight_turns` | 1–4 | Searches in the API |
| `scope_slots`, `scope_ollama_parallel` | 1–2 | Requests to the scope model, sent and computed |
| `answer_slots`, `answer_ollama_parallel` | 1–2 | Requests to the answer model, sent and computed |

**Higher numbers don't make a full GPU faster.** On our test site, two at once took the time from
each other, every search got slower, and fewer people got a full answer. More people need more
GPUs. After a change of the hardware, try it:

1. Raise only `max_inflight_turns`, [release](../guide/operations/release.md#the-steps), and measure.
2. Then raise one model, both of its numbers together. The slots can't be higher than what Ollama
   computes. The model loads again, so searches stop for a moment.
3. To go back, do it in the opposite order.

Keep one worker process for the API. Another worker would have a line of its own, and both would send
searches to the same GPU.

If a model doesn't answer in time, the API can't know whether it is still computing. With all
numbers at 1, the next request goes out at once, and may wait in Ollama. With a higher number, the
API waits five more seconds, and then counts the place as taken for as long as the answer could take.
In both cases the log says `model_completion_unconfirmed`.

### Times that are fixed in the code

A change of these needs a new release. The limits lie inside each other, so that the inner
part always gives up first. `tests/deployment/test_request_layers.py` checks this.

| Constant | Value | Where, in `src/depositarai/` |
| --- | ---: | --- |
| `SEARCH_WAITING` | 4 places | `api/shared/admission.py` |
| `SEARCH_WAIT_SECONDS` | 30 s | The same. Places × time of a search should be about this long. |
| `PLAIN_SEARCH_SLOTS` | 2 | The same |
| `TURN_DEADLINE_S` | 120 s, with the time in the line | `api/conversation/context.py` |
| `TURN_TIMEOUT` | 125 s | `website_backend/upstream.py`. The proxies wait 130 s, the browser 135 s. |
| `UPSTREAM_TURNS` | 10 searches that the website server passes on at once | `website_backend/app.py` |
| `OVERVIEW_WAITING`, `OVERVIEW_WAIT_SECONDS` | 4 places, 15 s | The same |

## Where the time goes

`timing_ms` in the reply of the API has the milliseconds of each step. `queue` is the time in the line,
and `total` is everything after it. The website shows only the total.

| Step | What runs |
| --- | --- |
| `scope`, `conversation_second_opinion` | Two models judge at the same time whether this is a search for data |
| `conversation_plan` | The answer model reads topic and conditions |
| `conversation_translate` | The answer model translates the topic, if needed |
| `search_retrieve` | Text search and vector search, partly at the same time |
| `search_condition_states` | Checks the conditions against the catalog |
| `search_rerank` | The reranker scores up to 40 datasets |

`search_total` already contains the last three. Compare `search_rerank` only between replies with
the same `rerank_status`: after a failure (`fallback`), it can be the time of the last attempt only.

The API keeps up to 2,048 scores of the reranker in memory. A follow-up about the same topic asks
only for the datasets that have none yet. A score belongs to one conversation and goes with it, and
all go when the API restarts. If you replace only the reranker, restart the API too, unless the new
one gives the same scores.

## When two releases share the reranker

During a [change of the version](../guide/operations/release.md) or the
[nightly refresh](../guide/operations/nightly-refresh.md), the old and the new API run side by side,
with one reranker. It works in small batches of up to four datasets, and the batches of both take
turns.

- If the reranker can't start within 2 seconds, it says `busy`. The API asks again after 0.25,
  0.5 and 1 second, as long as there is time.
- All attempts of a search together have 8 seconds, and the computing 6 of them.
- If this isn't enough, the search goes on with the order from the text and vector search. The reply
  has a warning: `rerank_busy`, `rerank_timeout`, or `rerank_unavailable` for any other error.
- A batch that hangs for 9 seconds ends the process, and Kubernetes starts it again.

A few of these warnings during a change are normal. If they stay, look at the GPU.
[The API reference](../API.md#responses-and-state) explains how the reranker estimates its time.
