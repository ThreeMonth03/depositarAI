# Search and feedback events

The website server and the search API each write one line of JSON to stdout for every
search. The website server also writes one for each click on a result and for each rating.
Use these lines to see what people look for and whether they find it.

This page lists the settings and the fields. How long the lines are kept, and how to have
them deleted, is in [visitor data](../guide/operations/visitor-data.md). Requests and
signs of abuse have a log of their own, described in
[SECURITY.md](../../SECURITY.md#investigate-website-abuse).

## An example

Somebody asks `2020 年以後的水質 CSV，寄到 ann@example.org` (CSV files about water quality
since 2020, to be sent to an address). The website server writes this, here with line
breaks and without some of the fields:

```json
{
  "schema_version": 1,
  "source": "bff",
  "timestamp": "2026-12-24T03:42:07.271+00:00",
  "event": "turn",
  "request_id": "5f0c9a4be1d24c7a8b7a90f3f6f3c1de",
  "turn_version": 1,
  "question_analysis": "2020 年以後的水質 CSV,寄到 [EMAIL]",
  "status": "ok",
  "applied_conditions": {
    "time": {"start": "2020-01-01", "end": null},
    "formats": {"mode": "any", "include": ["CSV"], "exclude": []}
  },
  "relevant_count": 1,
  "duration_ms": 5310.4
}
```

## Settings

Give both programs the same values. With a value other than `0` or `1` they don't start.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEPOSITAR_APP_EVENTS` | `1` | `0` writes no events. Searches and ratings still work. |
| `DEPOSITAR_APP_EVENTS_RAW_TEXT` | `0` | `1` also writes the question as it was typed, in `question_raw`. |

On a site with the Helm chart, the value `rawQuestionEvents` sets the second variable for
both programs. It needs `sourceLogExpiryReady=true`. The chart has no value for the first.

With `DEPOSITAR_APP_EVENTS=0`, the website server also stops telling the public entry about
unsafe and repeated questions. The entry then no longer blocks a visitor after
[several unsafe questions](../guide/operations/alarms.md#public-entry-abuse-signal).

## Which words are kept

- **Masked:** in `question_analysis` and `applied_conditions`, `[EMAIL]`, `[PHONE]` and
  `[TAIWAN_ID]` replace e-mail addresses, telephone numbers and Taiwanese identity
  numbers. This finds the usual ways to write them. It doesn't find names or street
  addresses.
- **Only after a check:** the [answer model](../guide/architecture.md#the-turn) first judges
  whether the writer may be in distress. If so, neither program writes a `turn` event. If
  the model hasn't answered, for example because the site was busy, the question and the
  conditions are `null`.
- **After "search anyway":** a visitor can repeat a refused search. If the words weren't
  judged the first time, they stay out of this event too. Later events of the conversation
  can still have the years, the area or the formats that came from them.

## Fields

Every line has `schema_version` (`1`), `timestamp` (UTC), `source` (`bff` for the website
server, `api` for the search API) and `event`.

### `turn`: a search or a change of the conditions

| Field | Meaning |
| --- | --- |
| `request_id` | The same in both programs and in the logs of the entry |
| `session_id` | The conversation. Nobody can open the conversation with it. `null` for a call to the API that doesn't name one. |
| `turn_version` | The number of the answer in its conversation. `null` if there was no answer, and in all lines of the API. |
| `input_kind` | `text`, or `condition_edit` for a change in the row of conditions |
| `question_analysis` | The question, masked. `null` for a `condition_edit`. |
| `question_raw` | The question as it was typed, only if you turned it on |
| `status` | `ok`, `rejected`, `clarification_required`, `degraded` or `unavailable` as in the [API](../API.md), `error` for a request that failed, or `cancelled` |
| `reason` | Why there is no search or only a limited one, for example `off_topic`. For an `error`, its code. |
| `http_status` | The status of the reply. `null` if the request was cancelled. |
| `scope_outcome` | What came of a typed question: `search`, `catalog_metadata` (an answer about one dataset), `out_of_scope` or `unsafe`. Otherwise `null`. |
| `scope_verdict` | Only from the API: what the scope model said, `search`, `out_of_scope` or `unsafe` |
| `second_opinion` | Only from the API: what the answer model said about the same question, `data`, `nothing` or `forbidden`, or `failed` if it gave no answer |
| `scope_override` | `true` if the visitor chose to search anyway |
| `plan_action` | `new_search`, `refine`, `ask_about_identified_record` or `needs_file_contents`. `null` without a plan. |
| `plan_reason` | `none`. `null` without a plan. |
| `applied_conditions` | The conditions of the search |
| `dataset_ids` | The results. The website server lists them in the order of the page, the API in the order of its reply. |
| `relevant_count` | How many of them [count as relevant](../API.md#result-relevance). `0` means that all are weak, `null` that they have no scores. |
| `timing_ms` | Milliseconds for each step in the API |
| `duration_ms` | Milliseconds for the whole request in the program that wrote the line |

If `scope_verdict` isn't `search` but `status` is `ok`, the second opinion or the visitor
has turned a refusal into a search.

### `result_click` and `feedback`: what the visitor did with the results

Only the website server writes them.

| Field | Meaning |
| --- | --- |
| `request_id` | The request of the click, not the one of the search |
| `session_id`, `turn_version` | The conversation and the answer that the results belong to |
| `action` | `result_click`, or for a rating `helpful`, `not_helpful` or `not_relevant` |
| `dataset_id`, `rank` | The dataset and its place on the page, from 1. `null` for a rating of the whole answer. |
| `previous_action` | The rating from before, only if the visitor changed it |

### `model_exchange`: a call to a model

Only the API writes it, and only if one of its
[limits for simultaneous work](SEARCH_CAPACITY.md) is above 1. It has the `request_id`, the
`role` of the model, and the milliseconds of waiting (`queue_ms`) and of work
(`service_ms`).

### `app_event_drops`: lost events

`queue_drops_total` and `write_failures_total` count the lost events since the program
started, and `app_events_dropped_total` is their sum. A program writes this line when one
of the numbers has changed.

A search never waits for its event. Up to 256 events wait for one writer. If more come,
they are lost. When a program stops, the writer has 0.2 seconds for the rest.

## Count with them

- **Searches of visitors:** take the lines with `source=bff`. Those with `source=api` are
  the same searches seen from inside, and calls to the API that didn't come from the
  website. If the website server refuses a request before it has found the conversation,
  there is no line.
- **One request in both programs:** join by `request_id`.
- **Clicks and ratings of an answer:** join by `session_id` and `turn_version`.
- **Ratings:** only the last one counts for each `session_id`, `turn_version` and `rank`. In
  a sum, add one for each `action`, and take one away for each `previous_action`. To choose
  the same rating again writes nothing.

The [monitoring chart](../../deploy/charts/observability/README.md) stores `turn`,
`result_click` and `feedback`, and counts them for its dashboards.
