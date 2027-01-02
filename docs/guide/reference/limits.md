# Limits and capacity

The models can do only a few searches at a time. This page explains what happens when
more people come, how visitors are counted, and how you find out what your hardware
can do. Two tables have the limits that visitors and operators ask about most:
[those that are fixed](#fixed-limits) and
[those that you can change](#limits-that-you-can-change).

## When many people search

```mermaid
flowchart TB
    V[Visitor] --> W[Website server]
    W --> Q[Line in the search API]
    Q -->|a place is free| G[Search with the models]
    Q -->|no place and no current search| S[Reserve a plain search place]
    S -->|place available| J[Subject check]
    J -->|data| P[Plain search on the CPU]
    J -->|distress or refusal| R[Help or refusal]
    J -->|no check| B
    Q -->|no place and a current search| B
    S -->|no place left| B[busy: the page tries again]
```

1. **The search runs** at once if a place is free.
2. **It waits** if all places are taken. The line has four places. One is kept for
   searches from the machine of the site itself, so three visitors can wait, for up to 30 seconds.
   Each visitor and each network can have only one search in the line.
3. **A first question can still be checked** if the line is full or the wait was too long.
   The API reserves a plain search place first. The separate subject model gets two seconds.
   It can return help or a refusal. Only an allowed question gets a plain search,
   without conditions, reranking or a summary. The reply says `degraded`.
4. **The page tries again** up to three times on an uncharged 429 `busy`. If the
   subject check started, the page offers a button right away. Otherwise it offers
   the button after the last retry.

Two places cover the check and the search together, and only one of them is open to the public
entry. While it is taken, one more first question, from another network, waits up to two seconds for
it. After that, the reply is `busy`, and the question doesn't count. The subject model keeps its own
limit.

If you already have a topic or are browsing the catalog, the API skips step 3.
Only the model that plans the search can tell a new topic from a follow-up. The same rule
covers a change in the condition bar and a search you ask for after a refusal.

The page shows the results first. When one search runs at a time and the summary
shares its only model slot, the API asks the page to try the summary again if
another search is running. The page tries up to three more times, then offers a
button. A summary already running can still delay the next search. With
`entry summaries-on-request`, each eligible turn without a click saves one summary
request and up to 30 seconds of work in the API. With a click the same single offer
applies.

## Fixed limits

An operator can't change these, because the chart has no setting for them. The page about
privacy tells visitors most of these numbers. The Python programs read them from
[`limits.json`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/limits.json).
`tests/test_limits.py` compares that file with this table, with the limits of the web page and
with most other places that repeat a number. After a change, run `make format`, which renews the
copy of the web page. The test then names each copy that you have to change yourself.

**A longer question needs more than a change of this file.** The reranker reads the search words
first and then the dataset, 512 tokens in all (`reranker/model.py`). More search words leave less
room for the dataset. The model for the [subject check](questions.md#when-a-message-is-refused)
has room for any 512 characters, but for few more, and a longer message ends with `unavailable`
(`SCOPE_NUM_CTX` in `model_policy.py`). A request has room for about 1,300 Chinese characters (4 KiB
in `website_backend/boundary.py`, in each nginx and in APISIX, which counts the quotas).

| Limit | Value | Name in `limits.json` |
| --- | --- | --- |
| Extensions of one search | 5 | `searchExtensions` |
| Time left when the page warns you | 120 seconds | `searchWarningSeconds` |
| Time from the first question, and time added by each extension | 30 minutes | `searchMinutes` |
| Questions and changed filters in one conversation | 20 | `searchQuestions` |
| Length of a question | 512 characters | `questionCharacters` |
| The pass from the puzzle is valid for | 24 hours | `passHours` |
| Time to solve the puzzle | 30 minutes | `checkMinutes` |
| A cookie remembers the page that the visitor came from, during the puzzle, for | 1 minute | `referrerMinutes` |
| After the puzzle, the page sends the question again by itself within | 2 minutes | `resendMinutes` |
| If the connection breaks, the page can still fetch the reply for | 10 minutes | `replyMinutes` |
| A network can share one new search for our tests in | 24 hours | `sharingHours` |
| Shared searches that are kept at the same time | 100 | `sharedRecords` |
| A shared search is deleted after | 7 days | `sharedRecordDays` |
| The logs show the same network under the same code for at most | 24 hours | `sourceKeyHours` |
| Similar requests are counted together, for a sample in the log, for | 2 minutes | `abuseSampleMinutes` |
| Unusual requests of a browser are counted for at most | 3 minutes | `abuseCountMinutes` |
| After too many of them, the browser is blocked for | 10 minutes | `abuseBlockMinutes` |
| Log files that each container keeps | 3 | `logFiles` |
| Size of one log file | 10 MiB | `logFileMebibytes` |
| Once a day, the node deletes finished log files that are older than | 24 hours | `logFileHours` |
| Notes in the charts of the monitoring are deleted after, at the latest | 7 days | `dashboardNoteDays` |
| The record of sent alarms is deleted after | 5 days | `alarmRecordDays` |

You write the number and the size of the log files into the configuration of k3s before you
[open the site to visitors](../operations/open-to-visitors.md#limit-the-logs-of-the-machine). Keep
these values, because visitors are told them.

### Limits for the speed

Each part in front of the website also limits how much comes in at once. An address is
often a whole school or office, so ten browsers behind one address can open the site at
the same time:

| Part and what it counts | From one address | From everybody |
| --- | --- | --- |
| Machine in front, connections | 16 | 4,096 |
| Machine in front, requests | 30 per second, 90 at once, 16 at the same time | |
| Machine in front, scripts and styles | 30 per second, 200 at once, 128 at the same time | 512 at the same time |
| Listener on the host, connections | | 48 |
| Browser check, connections | 12 | 16 |
| Browser check, requests | 20 per second, 40 at once | 100 per second, 100 at once |
| Browser check, new searches, overviews, conversations and ratings | 2 per second, 6 at once | |
| Browser check, scripts and styles | 20 per second, 120 at once | 50 per second, 120 at once, 12 at the same time |
| Browser check, the catalog file | 2 per minute, 2 more at once, 1 at the same time | 4 at the same time |
| Quotas (APISIX), requests to the API | 10 per second, 40 at once, from one network | |

`tests/deployment/test_request_layers.py` compares this table with the settings of the servers.

## Limits that you can change

| Limit | Default | Setting |
| --- | --- | --- |
| Searches of one visitor in an hour | 20 | `entryPolicy.quota_per_guest` |
| Searches of one network in an hour | 60 | `entryPolicy.quota_per_network` |
| Searches of everybody in an hour | 300 | `entryPolicy.quota_global` |
| New conversations of one visitor in an hour | 10 | `entryPolicy.session_per_guest` |
| New conversations of one network in an hour | 40 | `entryPolicy.session_per_network` |
| New conversations of everybody in an hour | 1000 | `entryPolicy.session_global` |
| The monitoring keeps its measurements for | 395 days | `metrics.retentionDays` |
| It keeps questions and answers for | 365 days | `questionLogs.retentionDays` |
| It keeps signs of abuse, and requests with their address if you turn that on, for | 180 days | `access.retentionDays` |

The settings of the monitoring are in
[its own chart](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md).
You can only make these three periods shorter.

### Quotas

The table above has the quotas of the public entry. Each search counts three times: for
the visitor, for the network, and for everybody together. New conversations are counted
in the same way. When a quota for searches is used up, the reply has the error code
`guest_quota_exceeded`, `pool_quota_exceeded` or `global_quota_exceeded`. For a new
conversation it is `quota_exceeded`, whichever quota it was.

This doubles the searches of one visitor. The two lines with `guest` are enough for that. The others
leave more room for several visitors in one network. [Change a
setting](../operations/release.md#change-a-setting) says how the site gets it:

```yaml
entryPolicy:
  quota_per_guest: 40
  quota_per_network: 150
  quota_global: 600
  session_per_guest: 20
  session_per_network: 80
```

Each click on **New search** opens a new conversation, so the example raises these too.

The numbers must fit together. In the same time, a visitor may not have more than the
network, and a network not more than a quarter of everybody. So 80 searches of a visitor in
two hours fit 60 of the network in one hour. If they don't fit, the message names the field.

- The windows are `quota_window_seconds` and `session_window_seconds`.
  For searches, `quota_guest_window_seconds`, `quota_network_window_seconds` and
  `quota_global_window_seconds` can each override the common window. Each counter resets
  at the next boundary of its own window.
- `tightened_quotas` is a second set of smaller numbers for bad days. You can
  [switch to it](../operations/alarms.md#close-or-limit-the-entry) without a release.

### Open conversations

A visitor can ask for more time in the last two minutes. The store refuses if more than
half its places are in use. Each extension keeps the same place and question count.
A search lasts at most three hours.

An open conversation keeps its place until it expires or the visitor starts a new search, even if
nobody searches in it. If a visitor opens more than the store allows, one that isn't in use ends,
usually the one that would expire first. One network can have 50 of the 1,000 places. So a higher
`entryPolicy.session_per_network` alone isn't enough for a larger group.
`session_capacity` means that the store refused a new search or an extension.
The hourly quotas count new conversations.

### What counts

A catalog count, a follow-up and a change of the conditions each count as a search. A summary doesn't, but
there is at most one for each search. A search also counts if it fails or gives only
plain results, because the counting happens before it runs.

A count comes back if the site was too busy to start work (`busy`), or there was no room
for the conversation (`session_capacity`, `session_busy`). Once the short subject check
starts, a busy reply keeps the count.

If the counts in Redis can't be reached, nobody can search, because there would be no
limit. Redis writes each count to the disk before it answers, so a restart loses
nothing.

## Who counts as one visitor

A visitor is a browser that has solved a small puzzle.

1. The browser check, a program named Anubis, gives the browser a pass.
2. APISIX makes an identity from the pass and puts it into an encrypted cookie. If the
   cookie is deleted, the same pass gives the same identity again.
3. The website server ties each conversation to this identity. So nobody can read a
   conversation with a copied token alone.

Without pass and cookie, the entry answers `403 challenge_required`, and the page leads
to the puzzle.

A network is the first part of the address: a `/24` for IPv4 and a `/48` for IPv6. That
is about one school, office or home. Redis stores no address, only a value that is made
from it with a secret.

The address comes from the connection, or from a proxy that the settings name. Such a proxy must
write the header `X-Real-IP` itself and replace what the browser sent there. The proxy on [the
machine in front of the site](../operations/machine-in-front.md) does this. From any other sender,
the entry ignores this header.

## Limits in the code

These limits protect the machine. A change of them needs a new release. The files are in
`src/depositarai/`.

| Constant | What it limits | File |
| --- | --- | --- |
| `SEARCH_WAITING`, `SEARCH_WAIT_SECONDS` | Places in the line, and the longest wait | `api/shared/admission.py` |
| `PLAIN_SEARCH_CAPACITY`, `PLAIN_WAIT_SECONDS` | Plain searches and the public wait | `api/shared/admission.py` |
| `CROWDED_CHECK_SECONDS` | Time for the short subject check | `api/conversation/message.py` |
| `SESSION_CAPACITY` | Conversations at the same time | `website_backend/session_limits.py` |
| `NETWORK_SESSION_CAPACITY` | Conversations of one network at the same time | `website_backend/session_limits.py` |
| `TURN_DEADLINE_S` | One search, with the wait | `api/shared/admission.py` |
| `TURN_TIMEOUT` | How long the website server waits for the search API | `website_backend/upstream.py` |
| `OVERVIEW_WAITING`, `OVERVIEW_WAIT_SECONDS` | The line for the summary | `website_backend/overview.py` |
| `REQUEST_DEADLINE_S` | The reranker, with all its attempts. On the CPU, it has more time. | `reranker/contract.py` |
| `MAX_INPUT_BYTES` | A PDF or CSV file that the [nightly refresh](../operations/nightly-refresh.md#files-of-new-datasets) reads: 64 MiB | `operations/documents/extractor.py` |

The time limits lie inside each other, so that the inner program always gives up first
and can still answer. `tests/deployment/test_request_layers.py` checks this for the
search API, the website server, the proxies and the page.

## Measure it

Do this only on a site that you may load, while nobody else uses it:

```sh
python3 scripts/depositarai.py measure-search-capacity \
  --origin "$test_origin" --output "$capacity_report"
```

First, more and more visitors search without a break. Then one visitor floods the site
while another one searches normally. If the site writes AI summaries, each visitor waits
for them too. The command says beforehand how long this can take, and stops after too
many unexpected errors.

To compare two settings, run it three times with `--scenario levels --levels 1,2,4`: with
the old setting, the new one, and the old one again. The first and the last run show how
much the times differ by themselves, so only what lies outside of both counts. Look at the
lists and at the summaries, because a setting can speed up one and slow down the other.

Use `--arrivals 2,3` instead for two visitors at the start and three evenly spaced
through the run. Each asks once. In a 60-second run, the last three arrive at 15, 30
and 45 seconds.

The report has one row per visitor in `arrivals`. The clock for each reply starts at
the planned arrival, so a late start counts too.

| In each row | What it tells you |
| --- | --- |
| `planned_seconds` | Seconds from the start of the run to the planned arrival |
| `start_lag_seconds` | Seconds from the planned arrival to the first request |
| `outcome` | `full` for a normal reply, `plain` for a plain search, `busy` for a busy site, `refusal` for another refusal, `error` for a failure or `skipped` if the visitor got no reply and no session code |
| `reply_seconds` | Seconds to the reply, including refusals and errors |
| `list_seconds`, `summary_seconds` | Seconds to the list and to the summary, each from the planned arrival. A missing result has `null`. |
| `summary_outcome` | The status and the code of the reply about the summary. With `0 cut`, the time of the run was over before the tool could ask, and with `0 interrupted`, the run had stopped early. |
| `server_stage_ms` | Milliseconds per step with `--private-diagnostics` when the visitor got a search reply |

`outcomes` counts visitors by outcome. `reply_seconds_by_outcome` gives the median
and maximum for each outcome. The report also gives these two numbers for lists and
summaries separately, omitting `null` times.

For the run with increasing numbers of visitors and the flood, look at these fields.

| In the report | What it tells you |
| --- | --- |
| `list_seconds`, `summary_seconds` | How many visitors got a list and a summary, and how long after they had sent the search. Plain results count as a list. `overviews` also counts the summaries that failed, and those that the tool didn't ask for: `0 cut` or `0 interrupted`. |
| `non_degraded_replies_per_minute` | Valid turn replies per minute, including refusals. Both this rate and `completed` exclude degraded replies. |
| `latency_seconds` | How long they took, with the wait: the middle one (`p50`), 95 of 100 (`p95`), and the longest |
| `degraded_ratio`, `rejected_429_ratio` | How many got plain results, and how many were refused |
| `slowest_stage` | The step to look at first |
| `flood.probe` | What the normal visitor got during the flood |

The quotas count here too. To see the time of each step, use the private address of the
website with `--url`, and add `--private-diagnostics`. When you compare two versions,
start both with an empty cache. Ctrl+C stops the tool at any time and ends its searches first.

### Where the time goes

`timing_ms` in the reply of the search API has the milliseconds of each step:

| Step | What runs |
| --- | --- |
| `queue` | Nothing. The search waits. |
| `scope`, `conversation_second_opinion` | Two models judge whether this is a search for data. |
| `conversation_site_section` | Only for a [question about the site](questions.md#questions-about-the-site): the answer model finds the section that answers it. |
| `conversation_plan` | The answer model reads the topic and the kind of the message. For a first question, the question model does this, if there is one. |
| `conversation_translate` | The answer model translates the topic. |
| `search_retrieve` | The search by words and the search by meaning |
| `search_condition_states` | The conditions are checked against the catalog. |
| `search_rerank` | The reranker scores the datasets. |

The API keeps the scores of the reranker for each conversation. So in a follow-up about the same
topic, the reranker scores only the datasets that it hasn't scored for this topic yet.

## Let more searches run at once

The Helm value `aiConcurrency` has five numbers:

| Value | How many at once |
| --- | --- |
| `max_inflight_turns` | Searches in the API |
| `scope_slots`, `scope_ollama_parallel` | Requests to the model for the subject check: sent, and computed |
| `answer_slots`, `answer_ollama_parallel` | Requests to the answer model, and to the question model if there is one: sent, and computed |

Requests to models [at the same address][same address] wait in one line, and `answer_slots`
counts for all of them.

**Higher numbers don't make a full GPU faster.** Two searches then take the time from
each other, and both get slower. More people need more GPUs. Our site runs two searches at
once since it has a [question
model](../operations/models.md#let-a-small-model-read-the-questions) and a [second copy of the
reranker](../operations/models.md#use-a-second-copy-of-the-reranker). With these, four people who
searched together got their lists and summaries sooner than with one search at a time. After a change
of the hardware, try it in this order:

1. Raise only `max_inflight_turns`, [release](../operations/release.md#the-steps), and
   measure.
2. Raise both numbers of one model together, and measure again. The model loads again,
   so searches stop for a moment.
3. If it got slower, go back in the opposite order.

Keep one worker process for the API. A second one would have a line of its own, and both
would send searches to the same GPU.

### When two versions share the reranker

During a release, the old and the new search API use the same reranker. If it is busy,
the API asks up to three more times, and then goes on with the order of
the two searches. The reply has one of the warnings `rerank_busy`, `rerank_timeout` or
`rerank_unavailable`. A few of these during a release are normal. If they stay, look at
the card or [the CPU](../operations/models.md#the-reranker-on-the-cpu).

[same address]: ../operations/models.md#models-at-the-same-address
