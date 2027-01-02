# Logs and events

The website server and the search API write a line of JSON for each request and for each event of a
search. This page explains how you follow one search through these lines, what
the fields mean, and which words of a visitor are kept. How long the lines are kept is
in [Visitor data](../operations/visitor-data.md).

## Follow one request

An error, a refusal, a question of the site, a search of which a part failed, and a mail about a
missing dataset show the first 12 characters of the `request_id`. [Follow one
request](../operations/alarms.md#follow-one-request) has the command that finds its lines while they
are kept. Without the reference, [the words and the time](../operations/visitor-data.md#find-it)
lead to the question. If a line has an `upstream_request_id`, another part gave the request a new
ID, so follow both.

Each program writes these kinds of lines:

- **Request lines** say that a request came and how it ended. They never contain a
  question.
- **Search events** say what somebody looked for and whether the search found it.

Some names in these lines, such as `bff` and `scope`, are [old words](../operations.md#old-words).
`pool` is everybody in the same network.

A separate record exists only if a visitor agrees to it: a
[shared search](#shared-searches), with everything that happened inside.

## Request lines

The website and API give `event`, `route`, `status`, `duration_ms` and `request_id`.
A request can have several lines. The last is `request`. If something unusual happened, `source` is
a random name for the network of the visitor. In a [search event](#search-events), `source` names the
program that wrote it.

| `event` | Meaning |
| --- | --- |
| `request` | The request is done. |
| `queue` | A search had to wait. |
| `busy` | There was no place left, and the reply is 429. |
| `degraded` | The website returned a [plain search](limits.md#when-many-people-search). Count completed fallbacks on `turn` as below. |
| `rate_limit` | A visitor or a network already had a search in the line. |
| `quota` | On `web`, the conversation reached its turn limit. At `public-entry`, check the visitor, network and site quotas. Their default window is one hour. |
| `session_capacity` | The store refused a new search or an extension for lack of space. |
| `cancel` | The visitor left before the reply. |
| `redis_health` | The store of the conversations was checked, or it refused a command or gave no answer. The command can still have worked, and the search can still have an answer. |
| `upstream_503` | The website server received a 503 from the search API without an `X-Request-ID` header. |
| `challenge` | The entry asked whether the visitor has a pass. |

The programs of the entry write lines of the same kind. There, `challenge_passed`,
`challenge_failed`, `challenge_retry`, `challenge_rejected` and `challenge_error` tell how
the puzzle for the browser ended. `deny` means that the entry refused the request, and
`unavailable` that the program behind it didn't answer. If the connection ended before a
reply, `status` is empty.

Each program makes the name of a network with its own random key, and changes the key within a day.
So compare these names only within one program and one day.

If a program stops with an error, a line has `exception` with the kind of the error.
The code is in [request_audit.py].

### Why a search failed

The visitor gets the same general reply for every reason. The search API writes a warning that says
more, with the same `request_id`, for example
`{"event":"conversation_failed","stage":"eligibility_unavailable","request_id":"…"}`.
A warning never has the question. It is only in the log of the Pod, until the next refresh or
release replaces it. The monitoring keeps its codes in the [`turn` line](#fields-of-turn) of the API,
under `warnings`, `stage` and `cause`.

| `event` | What happened |
| --- | --- |
| `conversation_failed` | There was no search. `stage` says where it stopped. |
| `conversation_degraded` | The site had no plan, and [`cause`](../operations/alarms.md#many-searches-show-only-plain-results) says why. A first question then gets a plain search if there is room, and a follow-up no search. |
| `conversation_unplanned` | There was no usable plan, so the program applied the filters of the message itself. |
| `conversation_second_opinion_failed` | The answer model didn't judge the message, so the subject check decided alone. |
| `conversation_site_section_failed` | The answer model didn't find the section for a [question about the site](questions.md#questions-about-the-site), so the message got the reply that it would get without this request. |
| `conversation_translation_failed` | The site went on with the words as they were typed, in a search, a count or the files of a dataset. |
| `retrieval_degraded` | With `vector` as the `stage`, the search by meaning failed, so only the words counted. The embedding model or the index gave no usable answer in time, or had no place left. With `rerank`, the reranker failed, so the two searches chose the order. |
| `reranker_copy_failed` | One of two copies of the reranker didn't sort its part of a search. `copy` names it, and `kind` the error. If the other one did this part in time, the search lost nothing. |
| `conversation_catalog_answer_failed` | The answer model failed for a question about a dataset without files. The visitor got what the catalog says about it. |
| `conversation_file_quotes_failed` | A step in the files of a dataset failed. If `stage` is `rerank` or `translate`, the words of the question chose the passages. Otherwise the answer came without quotes. |
| `conversation_agent_failed`, `conversation_tool_failed` | [Your own agent](../operations/your-own-agents.md) or its tool failed. A tool also fails if it takes too long (`TimeoutError`, `ThreadTimeoutError`) or if all its threads are busy (`ThreadsBusyError`). |
| `conversation_agent_batch_interrupted` | The time of the question ran out while an agent used its tools. `completed` names those that had finished. |
| `overview_failed` | There was no AI summary. |
| `model_reply_failed` | A model's reply was empty (`empty_stop`), the site rejected it at the token limit (`length_stop`) or it had the wrong form or stopped too early (`invalid_output`). With `content_filter` as `stop`, the filter of a paid service stopped it. The site may have asked again. |

`kind` is the type of the error in Python. `BackendTimeout` means that a model or the index took too
long.

| `stage` | What failed |
| --- | --- |
| `scope` | The subject check. Look at its model. |
| A name with `conversation_` | A call to a language model, such as `conversation_plan` for the plan of the search |
| `retrieval_pipeline` | The search with a plan |
| `plain_search` | The search for the words as typed. The site falls back to it when a first question gets no place in time or no usable plan. |
| `eligibility_unavailable` | The API couldn't find out which datasets it may show, or read one that it had shown. Look at the catalog and the list of withdrawn datasets. |
| `retrieval_unavailable` | The API got no usable list from the index. Look at OpenSearch. |
| `condition_filter_unavailable` | The API couldn't check the conditions of the search for the datasets that it found. The index lacks the fields for them. |
| `browse_unavailable` | The API could not list the newest matches. Check the catalog and withdrawals. |

**Who may read them.** Only the people who run the site or handle an incident. They read
them on the machine or in the monitoring, and nowhere else.

## Search events

Somebody asks `2020 年以後的水質 CSV，寄到 ann@example.org` (CSV files about water
quality since 2020, to be sent to an address). The website server writes this line,
here without some of its fields:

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
  "has_search": true,
  "relevant_count": 1,
  "duration_ms": 5310.4
}
```

With events enabled, each program writes a `turn` for the searches it handles. A request refused
before that point gives `turn_refused` without the question. Its `reason` is the code of the error,
such as `session_expired`, or says what was wrong with the text: `query length`, `query characters`
for one without words, or `query invisible characters`. If the program couldn't take the whole
request, it is `body_limit` for one that is too large, `turn_deadline` if the time for the search
was over before it arrived, and `invalid_body` for any other cause. A request with a wrong key or an
invalid time limit has no such line, only its `status` in `request`. Only the website server knows
what the visitor did afterwards, and writes `result_click` and `feedback`.

### Fields of `turn`

| Field | Meaning |
| --- | --- |
| `source` | Writer of this event. `api` is the search API and `bff` the website server. |
| `session_id`, `turn_version` | The conversation, and the number of the answer in it. Nobody can open the conversation with this ID. In the lines of the API, the number is `null`. |
| `input_kind` | `text`, or `condition_edit` for a change in the condition bar |
| `question_analysis` | The question, masked |
| `question_raw` | The question as this program received it, only if you turned it on |
| `status`, `reason` | As in the [API](api.md#what-comes-back). Also `error`, with the code as the reason, and `cancelled`. |
| `warnings` | Which parts of the search failed: `vector_recall_unavailable`, `rerank_busy`, `rerank_timeout`, `rerank_unavailable`, `translation_unavailable` or `condition_filter_unavailable`. With `conditions_omitted` or `place_exclusion_unapplied`, a filter was left out. Without any of these, an empty list means that nothing was found. `unknown_condition_results_retained` isn't a failure: some descriptions don't say whether they meet a filter. |
| `stage`, `cause` | Only from the API: [where a search stopped](#why-a-search-failed), and why it had no plan |
| `scope_outcome` | `search`, `out_of_scope` or `unsafe`. For an answer without a new search, it is the `reason`, such as `catalog_metadata`. It is `null` for other replies. |
| `scope_verdict`, `second_opinion` | Only from the API: what the [subject check](questions.md#when-a-message-is-refused) and the answer model said, or `failed` if the answer model didn't answer. `this_site` means a [question about the site](questions.md#questions-about-the-site). The first one is the verdict after [rules](questions.md#when-a-message-is-refused) for titles, code and **Search for “…” anyway** have corrected it. If the answer model does the subject check too, the first one follows from the second. |
| `scope_override` | The visitor searched in spite of a refusal. |
| `plan_action` | `new_search`, `refine`, `ask_about_identified_record`, `ask_about_earlier_search` or `needs_file_contents` |
| `applied_conditions` | The conditions of the search |
| `dataset_ids` | The results. The website server lists them in the order of the page. |
| `has_search` | The turn replied with search results, even if the list was empty. |
| `relevant_count` | How many of them [count as relevant](results.md#what-counts-as-relevant) |
| `timing_ms`, `duration_ms` | Milliseconds for [each step](limits.md#where-the-time-goes), and for the whole request |

For a possible reversal, look for an API text turn with `scope_verdict` set to
`out_of_scope` or `unsafe`, `status=ok` and `has_search=true`. Check `second_opinion`,
`scope_override` and the plan.
A null verdict gives no evidence of a refusal. A condition edit can succeed without one.

### One plan or two

The answer model plans the search. If the site has a [question
model](../operations/models.md#let-a-small-model-read-the-questions), that one plans the
search for a first question. The API counts the calls to both under `model_calls.planner`.
In `{"attempts":2,"queue_ms":1400,"service_ms":3800}`, the two proposals
together waited 1.4 seconds for a free model and held it for 3.8 seconds.
`planner_retry_reason` says why the API asked again. It stays `null` if the
API stopped after the first reply.

| Reason | First reply |
| --- | --- |
| `place and period without a subject` | The message named a place and a period. The first reply left open whether the visitor wanted a new search. |
| `filters without a topic` | The plan had only filters, but the message had other words too. |
| `unusable count` | The first plan asked for a count, so the API asked for a search instead. |
| `unreadable reply` | The program couldn't read the plan. |
| `topic from elsewhere` | The topic may have come from a title. |
| `refused beside titles` | A title may have led to a refusal. |
| `refused by the plan alone` | The plan refused the message, although the answer model had read it as a question about data. |
| `refinement without a change` | The plan left the search as it was. |
| `asked for a subject` | The plan had no subject for a first message, although the message asks for data in words of its own. |

The API also counts `scope`, other calls to `answer`, `embedding` and
`rerank` separately. Calls can overlap. A failed wait counts as an attempt
and adds its wait. A missing measurement leaves the corresponding total
`null`. The website has no measurements of its own. Grafana shows the
95th percentile of measured planner times and second plans by reason
(`depositar_planner_retries_total`).

With `scrapeSearchApi`, Grafana also counts what the language models sent
back (`depositar_model_replies_total`), by stage and outcome. If a stage
asks twice, both replies count. Here, “complete” means that the reply has
the requested form.

| Outcome | Meaning |
| --- | --- |
| `used` | The reply has the requested form. The planner can still ask again, for example because the topic came from a title. |
| `cut_at_limit` | The model reached its token limit without a complete reply in the requested form. |
| `complete_at_limit` | The model reached its token limit with a complete reply in the requested form. Only the planner can use it. The usual checks still apply. |
| `thinking_only` | The model thought, and wrote nothing. |
| `empty` | The model wrote nothing at all. |
| `wrapped` | The JSON is right, but stands in a Markdown block or in quotation marks. The API doesn't use it. |
| `invalid_json` | The reply is no JSON. |
| `outside_schema` | The reply is JSON, but not in the requested form. |

With two copies of the reranker, `depositar_reranker_copy_failed_total` counts the parts of a search
that a copy didn't sort, by the name of the `copy`.

### Clicks and ratings

| Field | Meaning |
| --- | --- |
| `session_id`, `turn_version` | The answer that the results belong to |
| `action` | `result_click`, `helpful`, `not_helpful` or `not_relevant` |
| `dataset_id`, `rank` | The dataset and its place on the page. Both are `null` for a rating of the whole answer. |
| `previous_action` | The rating from before, if the visitor changed it |

### Other lines

- `overview` counts requests for a pending summary after the site checks
  ownership and turn version. A stale request leaves no such line. Join
  the summary to the search by `session_id` and `turn_version`. Each retry
  has its own `request_id` and `outcome`: `busy`, `cancelled`, `unavailable`,
  `none` for an empty reply, or `shown` for sentences sent to the page.
  `duration_ms` is the time of this request, with the wait for other summaries.
- `sentence_counts` in that line gives the number of drafts by
  [reason](results.md#why-a-sentence-is-missing). It is `null` if the check
  didn't run or the API didn't send counts. An empty object means the
  check had no drafts. If a dataset is withdrawn after the check, the
  counts stay but the site sends no sentences.
- `shared_search_failed` says that the website server couldn't write or delete a
  [shared search](#shared-searches). `step` says what it tried: `event` and `gaps` write a message
  or a note that one is missing, `seal` closes a record, `prune` removes the old ones, and `delete`
  the one of a visitor who stopped sharing. `kind` is the type of the error in Python. After the
  first line, only failed deletions get another one until a write works again. Look at the folder
  and its disk.
- `app_event_drops` counts lost events. A search never waits for its log line. If too
  many wait to be written, the next ones are lost.

## Which words are kept

- **Masked.** `[EMAIL]`, `[PHONE]` and `[TAIWAN_ID]` take the place of e-mail
  addresses, telephone numbers, and the numbers of Taiwanese IDs and residence
  permits. This finds the usual ways to write them. It doesn't find names or street addresses.
- **Only after a check.** The answer model first judges whether the writer may be in
  distress. If so, neither program writes a `turn` line. If the model hasn't answered,
  for example because the site was busy, the question and the conditions are `null`.
- **After a refusal.** If a visitor searches in spite of a refusal and no model has
  judged the words, they stay out of the line. Later lines of the conversation can
  still have the years or formats that came from them.

Two variables change what is written. Give both programs the same values:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEPOSITAR_APP_EVENTS` | `1` | `0` writes no search events. |
| `DEPOSITAR_APP_EVENTS_RAW_TEXT` | `0` | `1` also writes the question as it was typed. |

On a site with the Helm chart, `rawQuestionEvents` sets the second one. It works only
after you have [set up the deletion](../operations/visitor-data.md#set-up-the-deletion).
The code is in [app_events.py].

## Count with them

- **Searches of visitors:** count `source=bff` turns with `has_search=true`.
  For completed fallbacks, also require `status=degraded`.
  Grafana groups searches as `text`, `condition_edit` or `plain`.
  For older lines without the flag, Grafana counts `scope_outcome=search`,
  successful condition edits and degraded replies. The quality shares
  use only searches with a measured `relevant_count` and exclude samples
  from before the collector added `search_kind`.
- **One search in both programs:** join by `request_id` and follow any `upstream_request_id`.
- **Clicks and ratings of an answer:** join by `session_id` and `turn_version`.
- **Ratings:** only the last one counts. So add one for each `action`, and take one away
  for each `previous_action`.

With the [monitoring chart], Loki stores these lines, and Grafana shows the counts.
Grafana includes the first sample of a new series, except in the shares of
five minutes, as their descriptions say. Events lost before the first scrape
cannot be recovered.

## Shared searches

A result alone rarely shows why a search went wrong. So a visitor can agree that we keep
one conversation, with everything that the site did in it. This is off until you
[turn it on](../operations/visitor-data.md#let-visitors-share-a-search).

### What a visitor sees

1. Before the first search, the visitor opens "Help improve search" and agrees. The text
   says how long the record is kept. A conversation that has begun can't be shared any
   more.
2. The page shows a random ID for the record. Nobody can open or delete a record with it
   over the network.
3. "Stop sharing and delete this record" ends the recording at once and deletes the
   record shortly afterwards. The page says that it is deleted only when it is.
4. After the conversation has ended or the page was loaded again, the page can't delete
   the record any more. Then the visitor writes to the address on the privacy page and
   names the ID, and you delete the record. Without a request, a timer deletes it when
   its time is over.

Sharing never changes the results. Each network can start one shared conversation a day.
Deleting the record or the cookie doesn't change that.

### What a record contains

A record is a folder with one file for each message:

- the message as it was typed, without anything masked, and the conditions before and
  after it
- what both searches found, the order of the reranker, and which conditions each dataset
  met
- for each step, whether it ran, failed or was skipped, and how long it took
- for each sentence of the summary, why it was kept or dropped
- the versions of the code and the catalog

It never contains cookies, keys or network addresses. But a visitor can have typed
anything, so treat each record as private. A message about distress isn't recorded.

### Read a record

Run the commands as the user of the website server, with the
[tools](../operations/install.md#get-the-code-and-the-tools) of the version that is running.
`trace_root` is the folder `records` inside `sharedSearches.hostPath` of your Helm values, and
`record_id` is a `shared_search_id` from the output of `inspect`. It is the ID that the
visitor saw:

```sh
python3 scripts/depositarai.py shared-searches inspect --root "$trace_root"
python3 scripts/depositarai.py shared-searches replay --root "$trace_root" \
  --shared-search-id "$record_id"
```

`inspect` lists the records, their end and what is missing in them. The list leaves out some
records, and says how many on the error output:

- `trace_inspect_expired count=2`: their time is over, but they aren't deleted yet.
- `trace_inspect_skipped count=1`: a newer version wrote them, or they are damaged.

With `--shared-search-id`, the command fails for these records. If a file isn't even JSON,
the whole list fails. Then inspect the records one by one, and delete the damaged one. Their
IDs are the names of the folders in `trace_root`.

`replay` prints a table with the first step that failed, for each message. It says where
something broke, not whether the result was good.

The other commands need `--root "$trace_root"`, too:

| Other commands | What they do |
| --- | --- |
| `export --shared-search-id ID --output DIRECTORY` | Copies one record into a new folder. Give its absolute path, in a folder that only you can read, outside `trace_root` and outside every Git checkout. |
| `quality` | Compares a record with what you expect. [Check replies](quality.md#check-replies) shows the whole command. It ends with 1 if something is wrong, but with 0 if something couldn't be checked. |
| `delete --shared-search-id ID` | Deletes one record, also an expired or damaged one. If there is none with this ID, it prints `not_found` and ends with 1. |
| `prune` | Deletes all records whose time is over. The website server and a timer on the host do this by themselves. |

A record is `complete` only after the website server that wrote it has stopped. Don't
restart the site for that. If a command fails, it prints `trace_operation_failed` and
ends with 2. Often the folder has other rights than it should. Look at the folder, but
don't loosen its rights.

The tools read only the format of their own version. For an older record, use the code
that wrote it. Deleting works with every format.

### What you must delete yourself

**The timer deletes only records in `trace_root`.** Everything that you make from a
record also has the words of a visitor, and nothing deletes it for you:

- the output folders of `export` and `quality`, and all copies of them
- the plan for `quality`, because it repeats the messages
- what is left of a command that failed or was stopped

Delete all of this before the record ends, and at once if the visitor takes it back. The
commands print the end as `expires_at`. Make no backup.

### Limits of a record

`TraceLimits` in [limits.py] has all limits and their defaults. The website server reads
them from variables with the same names, such as `WEB_TRACE_TTL_SECONDS`. The chart uses
the defaults. If you start the website server with other values, write them into a JSON
file with the mode 0600, and give it to the commands with `--limits`.

Nothing is cut off to fit. If a message is too big, some steps are left out, and the
record says so. If it is still too big, the message is missing, and the record has a
gap.

The public entry counts the shared conversations of each network under names that are made
with `trace-allowance-key`. If you replace this key, all networks may share again at once.

[request_audit.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/request_audit.py
[app_events.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/app_events.py
[limits.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/trace/limits.py
[monitoring chart]: https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md
