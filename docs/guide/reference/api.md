# The API

This page is for you if you want to call the search from a program. It explains which
way is open to you, shows a request and its reply, and says what to do when something
fails.

## Who may call it

Which way you take depends on the site. Most programs need the first one:

| You want to | Use |
| --- | --- |
| Work with the datasets in your own program | The whole catalog as one file, `/catalog.sqlite.gz` on the site. No key is needed. The operator decides whether the site [offers this file](../operations/nightly-refresh.md#offer-the-catalog-as-a-file); without it, the address answers 404. A new one comes with each refresh, usually every night. The [skill][skill] explains its tables. |
| Search on a site that you run yourself | The [interface of the website](#what-the-browser-uses), from the machine of the site. No puzzle is needed there. |
| Search on somebody else's site | The page in a browser. Programs can't get in, because the entry asks each browser to solve a puzzle. |

**The search API itself is closed to your own programs,** also on your own site. The
network rules of the cluster let only the website server through, and the Helm chart has
no setting that changes this. This page describes it for people who change the website
server or test the search API.

## Your first request

The smallest request has only a question. It goes to `/v1/turn` with POST, and the
service key stands in the header `Authorization`:

```json
{"query": "找 2024 年的氣候資料"}
```

You can try it on your own machine, with a few invented datasets and without a GPU.
[Set up Python](../development.md#set-up-the-python-checkout), and start the search API
in the folder of the repository:

```sh
PYTHONPATH=src python3 -B -m uvicorn --factory tests.support.web_fixture:conversation --port 8001
```

You don't have to get a key for it. This example always has the same one, 64 times the
digit 1. On a site, the key is a secret that only the two servers have.

Save this program outside the repository, and run it in another terminal with the same
Python. It searches for climate data of 2024:

```python
import json

import httpx

reply = httpx.post(
    "http://127.0.0.1:8001/v1/turn",
    headers={"Authorization": "Bearer " + "1" * 64},
    json={"query": "找 2024 年的氣候資料"},
    timeout=60,
)
print(json.dumps(reply.json(), ensure_ascii=False, indent=2))
```

You see this reply, here with only the first of five cards and without the fields that
you rarely need:

```json
{
  "status": "ok",
  "message": "找到 5 筆資料集。",
  "reason": "none",
  "state": {
    "topic": "氣候",
    "time": {"start": "2024", "end": "2024"},
    "formats": null,
    "extensions": null,
    "unapplied_time": null
  },
  "search": {
    "cards": [{
      "rank": 1,
      "dataset_id": "00000000-0000-0000-0000-000000000002",
      "title": "第 2 個氣候資料集",
      "url": "https://data.depositar.io/dataset/dataset-2",
      "snippet": "這是第 2 個候選資料的連續證據,包含 ERA5 與 WRF。",
      "organization_title": "研究機構 2",
      "resource_formats": ["CSV", "PDF"],
      "metadata_modified": "2026-09-10T00:00:00",
      "temporal_coverage": {"start": "2020", "end": "2025",
                            "status": "complete", "source": "metadata"},
      "resource_context": [],
      "condition_status": "match",
      "condition_parts": {"time": "match"}
    }],
    "relevant_count": null,
    "rerank_status": "applied",
    "warnings": ["unknown_condition_results_retained"]
  },
  "notices": [],
  "timing_ms": {"total": 206.231}
}
```

The search understood the topic 氣候 (climate) and the year 2024, and found datasets
whose data covers 2020 to 2025.

### Fields of a request

| Field | Meaning |
| --- | --- |
| `query` | What somebody typed, up to 512 characters. Always needed. The search looks for the first 64 words of the subject. |
| `state` | The `state` of the last reply, for a [follow-up](#ask-a-follow-up) |
| `earlier_topics` | The subjects of up to five earlier searches, newest first, each up to 128 characters. Only together with `state`. With them, the search notices a question about an earlier list. |
| `top_k` | How many cards you want, from 1 to 20. Without it, you get 5. |
| `context` | The time and place of the asker, for words such as "last year": `{"reference_time": "2026-10-16T08:00:00+00:00", "timezone": "Asia/Taipei"}` |

A field that isn't in the contract is refused. All fields are in [types.py].

## Ask a follow-up

The search API remembers nothing. Send back the `state` that you got, together with the
new message:

```json
{
  "query": "只要 CSV",
  "state": {"topic": "氣候", "time": {"start": "2024", "end": "2024"},
            "formats": null, "extensions": null, "unapplied_time": null}
}
```

The new reply has the topic and the year from before, and also the format. `changes`
says what the message did:

```json
{
  "added": {"formats": {"mode": "any", "include": ["CSV"], "exclude": []}},
  "removed": {},
  "kept": {"time": {"start": "2024", "end": "2024"}}
}
```

In the real reply, each of the three has all fields of `state`, and those without a
value are `null`. Send `state` back as it is. If you want to change a condition
yourself, do it in the next message or with an [edit](#conditions).

## Conditions

`state` holds the conditions that are in force:

| Field | Example |
| --- | --- |
| `time` | `{"start": "2015", "end": "2020-06"}`. Either end can be `null`. |
| `formats` | `{"mode": "any", "include": ["CSV", "JSON"], "exclude": ["ZIP"]}`. With `all`, a dataset needs every format of `include`. |
| `extensions` | The same, for endings such as `csv.gz` |
| `publisher`, `data_type`, `language` | The same, always with `any`, and with the exact words of the catalog |
| `licence` | The same, with IDs such as `cc-by`. `open` stands for all licences that allow commercial use. |
| `file_access` | The same, with `available`, `on_request` or `none` |
| `place` | `county:` and the code of an area, such as 67000 for Tainan. `near:` and the code also takes its neighbours. A box on the map is possible, too. |
| `unapplied_time` | A date in the lunar calendar. It is only searched as text. |

A dataset must meet all conditions. [When a dataset fits](results.md#when-a-dataset-fits)
explains this, also for datasets that don't name a year or a format.

The condition bar on the page changes one condition without a message. For that, a
request has an `edit` in place of the `query`, always with a `state`:

```json
{
  "edit": {"op": "add", "value": {"group": "formats_include", "values": ["CSV"], "mode": "any"}},
  "state": {"topic": "氣候", "time": {"start": "2024", "end": "2024"},
            "formats": null, "extensions": null, "unapplied_time": null}
}
```

The answer model doesn't read anything then. The kinds of edits are in
[condition_edits.py].

## What comes back

Look at `status` first:

| `status` | Meaning | What to do |
| --- | --- | --- |
| `ok` | The search ran, or a question about a dataset was answered. | Show `search.cards`. An answer about one dataset has no `search`, but `message`, and below it `quotes`, `catalog_sources` or both. A number such as `[1]` in the message means an entry of `catalog_sources`. |
| `clarification_required` | The message doesn't say what data is meant. | Show `message`. The next message goes on from the same `state`. |
| `rejected` | This is no search for data, or the files of a dataset don't have the answer. `reason` says why. | Show `message`. With the reason `distress`, somebody may want to die or to hurt themselves, so show where to get help. |
| `degraded` | Only a [plain search](limits.md#when-many-people-search) ran. | Show the cards, and say that the conditions weren't used. |
| `unavailable` | The search couldn't finish. The HTTP status is 503. | Keep the old `state`, and offer to try again. |

If `reason` is `earlier_search`, the question was about a dataset of an earlier search, and
nothing was searched. Show `message`, and keep the current list. `plan.earlier_search` says
which of the `earlier_topics` it was, counted from one. The website turns it into
`result.earlier_search_version` for its page, which then offers **Go back to this search**.

Show each entry of `notices` above the results. They name what the program understood
but couldn't use, for example a date that doesn't exist.

### Relevant and weaker results

The first `relevant_count` cards are [relevant](results.md#what-counts-as-relevant), and
the others are weaker:

| `relevant_count` | What to show |
| --- | --- |
| Less than the number of cards | The weaker cards apart from the others |
| `0` | That nothing really fits, and then the weaker cards |
| `null` | All cards in their order. There were no scores, as in the example. |

### Fields of a card

- `condition_parts` says for each condition whether the dataset fits (`match`) or
  whether that can't be known (`unknown`). `condition_status` is the result of all.
- `temporal_coverage` is the period of the data, not the date of the last change. Its
  `status` is `complete`, `partial`, `absent` or `invalid`, and `source` says whether the
  period comes from the catalog (`metadata`) or from the `title`.
- `licence` is `{"id": "cc-by"}` for a licence that [choices.py] names, `{"text": "…"}` with
  the words of the publisher for another one, and `null` if the catalog has none.
- `file_count` is the number of files and links of the dataset.
- `notes` says what a visitor should know before opening the dataset. Each note has a
  `condition` and one of its values, such as `file_access` and `on_request`, and [choices.py]
  has the text for both. Some have a `url`, which is the page of the publisher.
- `resource_context` has up to three files with their column names or the beginning of
  their text, if the catalog [has them](catalog.md#contents-of-csv-and-pdf-files).

### Quotes

A [question about a dataset](questions.md#a-question-about-a-dataset) can get up to three
`quotes`. Each has the `dataset_id`, the `dataset_title`, the `file` with its link, and
the `text`, word for word. For a CSV file, `text` is the list of the column names.

Titles, descriptions and quotes come from many publishers. Treat them as untrusted text,
and never as HTML.

## When it fails

An error looks like this:

```json
{"error": {"code": "invalid_request",
           "message": "Request fields do not match the search contract."},
 "request_id": "cc5af96ea1e34506bf096447ae3e4564"}
```

| HTTP status | Code | What to do |
| --- | --- | --- |
| 400, 408, 411, 413, 415, 422 | `invalid_request` and others | Correct the request. Trying again doesn't help. |
| 401 | `unauthorized` | Check the service key. |
| 429 | `busy` | The search hasn't started. Wait as many seconds as `Retry-After` says, and try again a few times at most. |
| 503 | `unavailable` | A part of the site is missing. Try again later. |
| 500, or no reply | `internal_error` | Note the `request_id`, and look for it in the [logs](logs.md#follow-one-request). |

The body must be JSON in UTF-8 with a correct `Content-Length`, without compression and
without duplicate keys.

## The summary

`POST /v1/overview` writes the AI summary for datasets that a search has found:

```json
{
  "query": "氣候",
  "catalog_manifest_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "dataset_ids": ["00000000-0000-0000-0000-000000000001",
                  "00000000-0000-0000-0000-000000000002"]
}
```

| Field | Meaning |
| --- | --- |
| `query` | The topic of the search |
| `catalog_manifest_sha256` | From `search` in the reply. If the catalog has changed since then, there is no summary. |
| `dataset_ids` | The first relevant cards, at most five, in their order |
| `confirmed_sources` | The places in this list, from 1, of the datasets that meet all conditions. Leave it out if there were no conditions. |
| `output_language` | `zh-TW` or `en`. Without it, the language of the query decides. |

The reply has a `status`: `ok` with `sentences`, `none` if no sentence passed the
[checks](results.md#what-is-checked), or `unavailable` with the HTTP status 503. Each
sentence has `text` and `sources`, the places of its datasets in your list.

## Other addresses

| Address | What it says |
| --- | --- |
| `GET /healthz` | The process runs. No key is needed. |
| `GET /readyz` | The catalog and the models answer. If not, the log says `not ready:` with the reason. |
| `GET /v1/version` | The versions of the code, the catalog and the contract, and the list of [withdrawn datasets](catalog.md#datasets-that-disappear) |

## What the browser uses

The page talks to the website server, not to the search API. The website server keeps the
conversation, so the browser sends only a token and a number:

| Request | What it does |
| --- | --- |
| `GET /api/access` | Confirms access with `access_verified` and gives the limits. It checks no quota. |
| `POST /api/session` | Starts a conversation and returns a `token` |
| `POST /api/turn` | Searches, or changes one condition |
| `POST /api/overview` | Gets the summary of the last search |
| `GET /api/session` | Asks what became of a search when the connection broke |
| `PATCH /api/session` | Stops [sharing the search](logs.md#shared-searches) |
| `DELETE /api/session` | Ends the conversation |

To try it, start the example site. It prints its address:

```sh
PYTHONPATH=src python3 -B -m tests.support.web_spec_server
```

This program starts a conversation and searches in it. Put the address into `site`:

```python
import httpx

site = "http://127.0.0.1:PORT"
with httpx.Client(base_url=site, headers={"Origin": site}, timeout=60) as page:
    token = page.post("/api/session", json={}).json()["token"]
    page.headers["Authorization"] = f"Bearer {token}"
    question = {"query": "找颱風路徑", "version": 0, "timezone": "Asia/Taipei"}
    print(page.post("/api/turn", json=question).json())
```

For a shared search, send the `consent_version` of the words the visitor read. The
policy lists the accepted `consent_versions`. The reply gives the `shared_search_id`
for deletion. A `network_limit` stops sharing for this search.

`version` is the number of the last answer. If another tab was faster, the reply is 409
`session_changed`, so an old page can't overwrite a newer search. `Origin` must be the
address of the site.

The replies leave out what only operators need, such as the versions of the code and the
time of each step. [public-schema.json] describes them, and `make format` writes the
TypeScript types from it.

**On your own site,** open the [way to the site](../operations/install.md#open-a-way-to-the-site)
with `kubectl port-forward`, and put `http://127.0.0.1:18083` into `site`. This way needs
no puzzle, so keep it on this machine. There, `/_depositar_operator/api/turn` in place of
`/api/turn` gives the full reply. The public entry never offers this address.
The page gets the condition IDs and bounds in `condition_editor`. The operator route
sends them in `X-Search-Condition-Editor`.

### If the connection breaks

A page can lose the reply of a search that has run. So it sends `X-Search-Turn` with the
version and a random number of its own. With `GET /api/session` and the same header, it
then gets the reply, or learns that the search never started. The public entry never
sends a search twice by itself, because each one counts toward the quota. The rules are
in [errors.ts] and [session.ts].

## When the format changes

A search reply has `api_version` set to `"1"`. In `/v1/version`, `free_text_search_answers`
is false. The site reports dataset summaries separately as `dataset_overview`. A turn
with `log_without_question` set to true can still leave its status and reason in the log.
The question and its conditions stay out of logs and shared records.

`conversation_contract_version` in `/v1/version` is the number of the contract. The
website server and the search API must have the same one, so they are always released
together. To change a field:

1. Change the types. For a card, these are `Card` in [schemas.py] and `_card` in
   [results.py], which fills it.
2. If the browser needs the field, add it in [public_models.py] too, for a card to
   `PublicCard`. The website server leaves out a field that isn't there, without an error.
3. Add a line to `CHANGES` in [version.py]. The number follows from it.
4. Run `make test TESTS=tests/website_backend/test_shared_sessions.py`. It fails until you
   also update the number and the fingerprint of the fields there.
5. Run `make format`, which writes the types for the page again.

A page that is still open after a release reads the replies of the newer site. So you can
add fields, warnings and reasons at any time. A field that goes or changes its meaning
must stay for one more release.

[skill]: https://github.com/ThreeMonth03/depositarAI/blob/main/skills/ckan-catalog/SKILL.md
[types.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/types.py
[choices.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/choices.py
[condition_edits.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/condition_edits.py
[public-schema.json]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/generated/public-schema.json
[errors.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/errors.ts
[session.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts
[schemas.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/schemas.py
[results.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/results.py
[public_models.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py
[version.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/transport/version.py
