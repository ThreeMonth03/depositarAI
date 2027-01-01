# The API

This page is for you if you want to call the search from a program. It explains which
way is open to you, shows a request and its reply, and says what to do when something
fails.

## Who may call it

Which way you take depends on the site. Most programs need the first one:

| You want to | Use |
| --- | --- |
| Work with the datasets in your own program | The whole catalog as one file, `/catalog.sqlite.gz` on the site. No key is needed. The operator decides whether the site [offers this file](../operations/nightly-refresh.md#offer-the-catalog-as-a-file); without it, the address answers 404. It can do the same for a short time after a dataset was withdrawn. So look at `/catalog` from time to time, and replace your copy when there is a new file. The [skill][skill] explains its tables. |
| Search on a site that you run yourself | The [interface of the website](website-api.md), from the machine of the site. No puzzle is needed there. |
| Search on somebody else's site | The page in a browser. Programs can't get in, because the entry asks each browser to solve a puzzle. |

**The search API itself is closed to your own programs,** also on your own site. The
network rules of the cluster let only the website server through, and the Helm chart has
no setting that changes this. This page describes it for people who change the website
server or test the search API.

<a id="your-first-request"></a>

## Try the search API with invented data

**To search on your own site from a program, use the [requests of the
website](website-api.md) instead.** This section is for people who change our code. It
shows what the website server sends to the search API.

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
| `query` | The submitted question, up to 512 characters. The API standardizes characters and removes extra spaces and some invisible formatting. Always needed. |
| `locale` | Optional page language, `en` or `zh-TW`, for site steps, agent answers and catalog counts. |
| `state` | The `state` of the last reply, for a [follow-up](#ask-a-follow-up) |
| `previous_search` | The `retrieval_text` of the last reply. Only together with `state`. |
| `earlier_topics` | The subjects of up to five earlier searches, newest first, each up to 128 characters. Only together with `state`. With them, the search notices a question about an earlier list. |
| `earlier_searches` | The `state` of up to five earlier searches, newest first. Only together with `state`. With them, "back to the butterflies" brings that search back with its filters. |
| `top_k` | How many cards you want, from 1 to 20. Without it, you get 5. |
| `context` | The time and place of the asker, for words such as "last year": `{"reference_time": "2026-10-16T08:00:00+00:00", "timezone": "Asia/Taipei"}` |
| `previous_dataset_ids`, `focused_dataset_id`, `record_question` | What a [question about your cards](#ask-about-the-cards) needs |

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

In the real reply, each of the three has all fields of `state`. An unused `topic` is
`""` and other unused fields are `null`. Send `state` back as it is. If you want to change a condition
yourself, do it in the next message or with an [edit](#conditions).

Also send back `retrieval_text`, as `previous_search`. It keeps the words that the search [looked
for beside its topic](questions.md#words-that-the-topic-lost). `state` doesn't have them.

Send the new `state` with `"query": "改成 2022 年"` to change only the year.
The topic stays 氣候 and `changes.kept.formats` still includes CSV.

### Ask about the cards

Somebody has asked "Who published dataset 1?" and goes on with "When was it updated?" The API knows
neither your cards nor which one the last answer was about, so send both beside `state`:

```json
{
  "query": "When was it updated?",
  "state": {"topic": "氣候", "time": {"start": "2024", "end": "2024"},
            "formats": null, "extensions": null, "unapplied_time": null},
  "previous_dataset_ids": ["00000000-0000-0000-0000-000000000002",
                           "00000000-0000-0000-0000-000000000003",
                           "00000000-0000-0000-0000-000000000004"],
  "focused_dataset_id": "00000000-0000-0000-0000-000000000002"
}
```

- `previous_dataset_ids` has the IDs of up to 20 cards in the order of your page. Without them, the
  API takes the message for a search.
- `focused_dataset_id` is the `catalog_record_id` of the last reply. A number in the message, such
  as "dataset 3", counts more.
- `record_question` is the question before, if the API then asked which dataset is meant (`reason`
  is `catalog_reference`).

The example site has no model that chooses datasets, so try this on a site of your own.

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

Here, `retrieval_text` goes back under its own name, and for `restore` the one of the search that
you restore. The answer model doesn't read anything then. The kinds of edits are in
[condition_edits.py].

For place choices, send the `conversation_contract_version` from `/v1/version` in the
`X-Depositar-Turn-Contract` header on both requests. If a place name means several
places, `notice_details.notices` has an `ambiguous_place` notice. Its `params.value`
is the name, and `params.codes` has the codes of the places. To choose one, send the
`state` of the reply back with this edit:

```json
{"op": "add", "value": {"group": "place_choice", "name": "中正區", "code": "63000050"}}
```

## What comes back

Look at `status` first:

| `status` | Meaning | What to do |
| --- | --- | --- |
| `ok` | The search ran, or the site answered a question about the catalog or a dataset. | Show `search.cards`. An answer about one dataset has no `search`, but `message`, and below it `quotes` and `catalog_sources`, if there are any. A number such as `[1]` in the message means an entry of `catalog_sources`. |
| `clarification_required` | The message doesn't say what data is meant. | Show `message`. The next message goes on from the same `state`. |
| `rejected` | This is no search for data, or the files of a dataset don't have the answer. `reason` says why. | Show `message`. With the reason `distress`, somebody may want to die or to hurt themselves, so show where to get help. `about_site` names the section of the help or privacy page that answers a question about the site, such as `help#terms`. |
| `degraded` | Only a [plain search](limits.md#when-many-people-search) ran. | Show the cards, and say that the conditions weren't used. |
| `unavailable` | The search couldn't finish. The HTTP status is 503. | Keep the old `state`, and offer to try again. |

For `catalog_count` with a `search`, show `followup_notice` and the cards.
Without one, show `message` and keep the state and the current list. The
count covers the whole catalog before pagination. “How many of these have
CSV?” adds CSV to the current filters. A preferred place affects only the order.
A question with a new topic, such as “How many tide datasets are there?”, starts
from the whole catalog, as does a question with its own topic, place and year.
If other words could point at the shown list, a search answers instead.

With the header `X-Depositar-Turn-Contract: 40`, the reply lists the datasets when
at least one match is certain and the filters fit in one search. Its `state` is the
`scope` of `count_selection`. Save this selection with the list, and send it back
unchanged with a `repeat` or `restore` [edit](#conditions). With 39, the reply has only
the number and the selection, and a `restore` edit with its `scope` lists the datasets.

For water quality rivers, all three words must occur across the title and
description. Regular singular and plural forms count alike. For “water
quality” rivers, the quoted phrase must occur in one field, in that order.
The main translation can match on its own. Quoting the whole subject also
requires the translation as a phrase. Each dataset counts once. A full queue
can give a plain search instead.

If `reason` is `earlier_search`, the question was about a dataset of an earlier search, and
nothing was searched. Show `message`, and keep the current list. `plan.earlier_search` says
which of the `earlier_topics` it was, counted from one. The website turns it into
`result.earlier_search_version` and offers to run that search again.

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

With no cards, `filter_suggestions` can name up to four filters to remove.
`[{"group": "formats_include", "count": 6}]` means that six datasets match
the topic and all the other filters. The count uses titles, descriptions
and the main translation, with words counted across both fields. Send the usual edit to
remove that filter. Each offer can include an `example` that fits after
the edit. The index ranks up to three candidates per offer in one request.
If the lookup times out, the count remains.

If no single removal helps, `all` counts the topic alone. To remove all
filters, send a `restore` edit with just the topic in the restored state.
An empty list means no removal helps. With one to three cards, up to two
suggestions count extra matches across the catalog. The examples leave
out datasets already on the page.

### Values to choose from

`facets` counts the publishers, licences and similar values on the cards of this reply. For a
second value in the same filter, `alternatives` lists values without a number, for example
`{"publisher": ["East Lab"]}`. Datasets with these values match the topic and all other
filters. They aren't on the cards, because the filter still leaves them out.

### Fields of a card

- To cite a dataset, use `title`, the publisher in `organization_title` and the page of the
  dataset at `url`. `citation` can also have `author`, `version` and `doi`, if the catalog
  names them. No field says in which year the dataset was published.
- `condition_parts` says for each condition whether the dataset fits (`match`) or
  whether that can't be known (`unknown`). `condition_status` is the result of all.
- `temporal_coverage` is the period of the data, not the date of the last change. Its
  `status` is `complete`, `partial`, `absent` or `invalid`, and `source` says whether the
  period comes from the catalog (`metadata`) or from the `title`.
- `presentation.filename_years` can show requested years in file names outside
  the stated period. These years are unconfirmed. Without a stated period the
  card can list other file years too.
- `snippet_truncated: true` marks an excerpt cut by the server.
- `excerpt` in `resource_context` is the start of a PDF. It has `...` in place of a contact, and
  at its end if the catalog doesn't keep the rest.
- `licence` is `{"id": "cc-by"}` for a licence that [choices.py] names, `{"text": "…"}` with
  the words of the publisher for another one, and `null` if the catalog has none.
- `time_relation` describes a confirmed overlap when the dates allow it.
  The listed period `covers` the requested one, lies `inside` it, or overlaps
  only part of it (`partial`).
- `place_relation` is there if the search names a town or district. It says how the dataset fits:
  `town` (its area includes the town), `nearby`, `county_only` (only the county is known),
  `outside` or `unknown`.
- `file_count` counts the listed resources, including those without a link.
  `file_access` gives the catalog's access value when known.
- `notes` says what a visitor should know before opening the dataset. Each note has a
  `condition` and one of its values, such as `file_access` and `on_request`, and [choices.py]
  has the text for both. Some have a `url`, which is the page of the publisher.
- `presentation.process_step` gives the publisher's processing steps when
  they are separate from the fallback summary.
- `presentation.file_descriptions` pairs each file's `name` with the publisher's
  `text`. When the dataset has no description, remarks or processing steps,
  the card can show up to two such pairs, with the requested format first.
- `presentation.file_names` names one or two files if the card has no other text at all. Files
  that share the most words with the search come first, and words of the title don't count for
  this. If a name goes on after the title of the dataset with a space,
  an underscore, a colon or a hyphen, the title is left out. If the title and the rest are parts
  of one date or range, such as `2019-2020`, the name stays whole. The field came with version 40.
- In each CSV, `matching_columns` lists up to three zero-based indices in
  that file's `columns` that match the question.
- A CSV can have `csv_layout` with the original `column_count` and the
  one-based `positions` of the names in `columns`. The reader reports its
  `encoding`, `separator` (null for a single column) and physical
  `header_line`, counting from one. `certain` means one layout fit and
  at least two records confirmed the width. Older readings can lack it.
- `one_row` quotes a statement about a row from this file's description.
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
| 400, 411, 413, 415, 422 | `invalid_request` and others | Correct the request. Trying again doesn't help. |
| 408 | `request_timeout` | The request arrived too slowly. Send it again. |
| 401 | `unauthorized` | Check the service key. |
| 429 | `busy` | No search ran. With `X-Depositar-Turn-Charged: 1` the subject check already started. Wait as many seconds as `Retry-After` says, and try again a few times at most. |
| 503 | `unavailable` | A part of the site doesn't answer. Try again later. |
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
| `dataset_ids` | The first relevant cards, at most five, in their order. The website takes at most two of the same publisher. If the publishers of the cards are A, A, A, B and C, it sends cards 1, 2, 4 and 5. |
| `confirmed_sources` | The places in this list, from 1, of the datasets that meet all conditions. Leave it out if there were no conditions. With an empty list, there is no summary. |
| `output_language` | `zh-TW` or `en`. Without it, the language of the query decides. |
| `place` | The place that the search used, such as `county:63000`, if the query doesn't name it. The model then also reads how each dataset fits this place. |

The reply has a `status`: `ok` with `sentences`, `none` if no sentence passed the
[checks](results.md#what-is-checked), or `unavailable` with the HTTP status 503. Each
sentence has `text` and `sources`, the places of its datasets in your list. The website server
turns them into the numbers of the cards. In the example with A, B and C, source 3 is card 4.

Send `X-Depositar-Turn-Contract: 38` to receive the optional `field` of a sentence
with one source. For example, `"sources": [3], "field": "column"` points to a
column name on card 4. The field can be `title`, `description`, `publisher`,
`period`, `place`, `format`, `filename`, `column` or `excerpt`. The API leaves it
out when the checks cannot name one field.

## Other addresses

| Address | What it says |
| --- | --- |
| `GET /healthz` | The process runs. No key is needed. |
| `GET /readyz` | The catalog and the models answer. If not, the log says `not ready:` with the reason. |
| `POST /v1/dataset` | With `{"dataset_id": "…"}`, [how complete the description of a dataset is](../using-search.md#see-how-complete-a-description-is). The website makes the page `/dataset/` and the ID from it. `status` is `ok`, `not_found` or, with a 503, `unavailable`. From contract 41, a missing entry can have `found`, the sentences about it that [AI found elsewhere in the record](../operations/nightly-refresh.md#let-ai-look-for-missing-entries). |
| `GET /v1/version` | The versions of the code, the catalog and the contract, and the list of [withdrawn datasets](catalog.md#datasets-that-disappear) |

<a id="if-the-connection-breaks"></a>

## What the browser uses

The page talks to the website server and not to this API. [The requests of the
website](website-api.md) describes that way. A program on the machine of your own site can use it
too.

## When the format changes

A search reply has `api_version` set to `"1"`. In `/v1/version`, `free_text_search_answers`
is false. The site reports dataset summaries separately as `dataset_overview`. A turn
with `log_without_question` set to true can still leave its status and reason in the log.
The question and its conditions stay out of logs and shared records.

`conversation_contract_version` in `/v1/version` is the number of the contract. During a
release, the website server of the previous version still asks the new search API for a short
time. It names its number in `X-Depositar-Turn-Contract`, and the API answers in the form of that
number. Always send this header, because without it you get an older form. `SUPPORTED_CONTRACTS` in
[version.py] lists the numbers that work. To change a field:

1. Change the types. For a card, these are `Card` in [schemas.py] and `_card` in
   [results.py], which fills it.
2. If the browser needs the field, add it in [public_models.py] too, for a card to
   `PublicCard`. The website server leaves out a field that isn't there, without an error.
3. Add a line to `CHANGES` in [version.py]. The number follows from it. The number
   before it goes on working: `SUPPORTED_CONTRACTS` keeps it, and the tests read replies in its
   form. An older website refuses a field that it doesn't know, so
   [older_websites.py] takes a new one out of its reply. If a field takes work to fill, ask
   `reader_version` before that work, as `CheckDataset` in [app.py] does.
4. Save the new form once. In the [Python checkout](../development.md#set-up-the-python-checkout),
   run `PYTHONPATH=src:. python -B scripts/ci/source/freeze_contract.py`. It writes a file to
   `tests/website_backend/schemas`, which nobody changes afterwards.
   `make test TESTS=tests/website_backend/private_contract` compares the replies with
   every number that works.
5. Run `make format`, which writes the types for the page again.

A page that is still open after a release reads the replies of the newer site. So you can
add fields, warnings and reasons at any time. A field that goes or changes its meaning
must stay for one more release.

[skill]: https://github.com/ThreeMonth03/depositarAI/blob/main/skills/ckan-catalog/SKILL.md
[types.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/types.py
[choices.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/choices.py
[condition_edits.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/condition_edits.py
[schemas.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/schemas.py
[results.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/results.py
[public_models.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py
[version.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/transport/version.py
[app.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py
[older_websites.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/older_websites.py
