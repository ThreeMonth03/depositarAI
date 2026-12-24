# Private conversation search API

The website backend and other trusted backends call the search service
through `POST /v1/turn`. Browsers use the
[website HTTP contract](SEARCH_WEBSITE.md#browser-http-contract) and do
not receive the private service key.

The BFF projects replies through public response models. The
[generated browser JSON Schema](../web/src/generated/public-schema.json)
describes those replies. Search and recovery
responses can include the public data version `result.search.data_version`
and total turn time in milliseconds as `result.timing_ms.total`. The private
API can report source revisions, catalog hashes, and phase timings.

The API factory is `depositarai.api.conversation.app:create_app`. Condition-based
retrieval is internal. The service has no separate single-turn or planned HTTP
endpoint and accepts no arbitrary model, tool, or upstream URL. The HTTP layer
uses Django and DRF, with ADRF views calling the conversation and retrieval
services asynchronously.

## Connection and authentication

The website backend uses the release's private API origin on the host.
The [VM edge](guide/operations/office-entry.md) forwards office traffic to
the website entry on the host. Each API request carries
`Authorization: Bearer <service-key>`. Keep the key in a private file on
trusted backends.

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Confirms the HTTP process is alive. Requires no key. |
| `GET /readyz` | Checks dependencies and requires a key. Read the response body to check model or reranker status even when HTTP status is 200. If a check of the catalog or a model fails, the log of the API has one line `not ready:` with the reason, and another only after the reason changes. A busy API answers 503 without this line. A good result is kept for 30 seconds. |
| `GET /v1/version` | Reports the source revision, catalog manifest, filter scope, and feature flags. Requires a key. |
| `POST /v1/turn` | Runs one search or condition edit. Requires a key. |
| `POST /v1/overview` | Produces a short cited overview of relevant datasets returned in a search turn. Requires a key. |

Use the exact paths shown, with no trailing slash. Once authenticated,
other paths return 404.

The API runs one search turn at a time. Other turns wait in a bounded FIFO
queue, with at most one place per client. The website sends an opaque client
key it generates in `X-Depositar-Client` as 64 lowercase hexadecimal
characters. Invalid values return 400. Other trusted callers may omit the
header and share one queue place. When the public entry reports the source
network, the website also passes its opaque key in
`X-Depositar-Client-Network` as 64 lowercase hexadecimal characters. Each
network gets at most one waiting place. Invalid values return 400 here too.
If the queue is full or a wait expires, the API may use `degraded` plain
search. Queue time counts toward the 120-second total deadline and appears
in milliseconds in `timing_ms.queue`. See
[search capacity](development/SEARCH_CAPACITY.md) for who waits, and how to let more searches
run at once. JSON uses UTF-8. Only POST accepts a body, and all other methods
require an empty body.

The API provides no public Swagger UI. See
[conversation requests](../src/depositarai/api/conversation/wire/types.py),
[turn responses](../src/depositarai/api/conversation/wire/turn_replies.py),
[overview responses](../src/depositarai/api/conversation/wire/public_replies.py), and
[retrieval results](../src/depositarai/api/retrieval/schemas.py) for the wire types.

Deploy or roll back the API and web BFF together for a contract change. Verify
the matched version at `/v1/version` before reopening traffic. Mixed pairs
reject requests during the rollout.

The integer `conversation_contract_version` in `/v1/version` identifies the
current `TurnRequest` and `TurnResponse`.
[version.py](../src/depositarai/transport/version.py) lists the changes and
calculates the version from them. A change needs a new entry there. Then
`test_wire_field_changes_require_a_contract_version` in
[test_shared_sessions.py](../tests/website_backend/test_shared_sessions.py)
fails until you update its number and its fingerprint of the fields. It keeps
both, so that a change of the fields without an entry can't pass.

A page that is still open after a release reads the replies of the newer site, so a
reply may gain fields, warnings, notices and reasons, but a field that goes or changes
its meaning stays for one more release.

Format, publisher, data type, language, and licence use the
`{mode, include, exclude}` groups below. Dataset cards must include `temporal_coverage`,
`resource_context`, and `condition_parts`. Cards with publisher language
labels also have a `language` array of strings, for example `["eng", "nld"]`.
The website prefers these labels. In zh-TW it shows `zho` as “中文” (Chinese)
and `eng` as “英文” (English). Other labels are shown as supplied, and the
list uses `、` (ideographic comma) as its separator. If there is only an
inferred value, the card uses `inferred_language` (`zho` or `eng`) and the
website adds “推測：” (Inferred). When language is unknown, both fields are
omitted.

A card's `licence` is `{"id": "cc-by"}` for a licence that
[choices.py](../src/depositarai/catalog/choices.py) names, `{"text": "…"}` with the
publisher's own words for any other, and `null` if the record gives none. The words
are not markup, and they can look like an ID. The licence filter uses the same value.
`file_count` is the number of files and links in the record. A reply that an older
site stored has neither field, and the page then says nothing about them.

The API reads every turn from its own text, the committed state, and the
displayed datasets. A degraded search uses the original text. On success, it
commits a new search state with empty conditions.

The optional `state.place_source` tells an area on the map from a typed one.
An edit can carry `previous_message` and `previous_dataset_ids`, which only
“載入更多結果” (Load more results) uses. The private reply can have
`ranking_query`. The website can ask the API for each card's publisher ID,
which it uses to limit how many sources one publisher gives an AI overview.
The ID never reaches the browser. A name in a card's `missing_links` can be
empty, and the page then says that the file is unnamed. The reply to a
follow-up has [`changes`](#changes-of-the-conditions).

A `rejected` turn can have the `reason` `distress`. The private reply can have
`private`: the caller must then not store the words of the message. With
`scope_override`, `judged` says that the first reply was not `private`.

The `/v1/turn` response size limit starts at 1 MiB, with an extra allowance
for the UTF-8 JSON bytes of the cards' `language` fields. Search results
include `relevant_count` (see [result relevance](#result-relevance)), and the
API offers `POST /v1/overview` (see [AI overview](#ai-overview)), signaled by
`dataset_overview` set to `true` in `/v1/version`. Turn results also include
`plan`, with `topic_zh` for retrieval and ranking, and the search's
`rerank_scores` (see [test capture fields](#test-capture-fields)). The website
uses them only in consented test captures and omits them from browser replies.

`eligibility` reports the current takedown list as `{version, sha256, count}`.
If the list cannot be read, `/v1/version` returns 503, and search and overview
return `unavailable` without falling back to an old list. Removed datasets
stay out of cards and overviews. See
[the list of withdrawn datasets](development/DATA_FRESHNESS.md#the-list-of-withdrawn-datasets).

Compatible website releases can use different source revisions. A breaking
wire change needs a new entry in the list of changes, together with its entry
validation.
Version checks read diagnostics only. Verify live search and follow-ups
separately.

## Turn request

In the following example, the query means “River water quality observations,
CSV only.”

```json
{
  "query": "河川水質觀測資料，只要 CSV",
  "state": {"topic": "", "time": null, "formats": null, "unapplied_time": null},
  "context": {"reference_time": "2026-10-16T08:00:00+00:00", "timezone": "Asia/Taipei"},
  "top_k": 5
}
```

| Field | Rule |
|---|---|
| `query` | Required. One question of 1–512 characters, subject to control character and query validation. |
| `state` | Structured conditions returned by the previous turn. Omit on the first turn. |
| `context` | Offset-aware RFC3339 time and an IANA time zone for this turn. Relative dates require a trusted reference time. |
| `top_k` | Maximum cards to return, as an integer from 1 to 20. Defaults to 5. |

Unknown fields are rejected. The request body limit is 16,384 bytes to
accommodate toolbar catalog field edits and applied search state. Send
`application/json` with a correct `Content-Length`. The API rejects compression,
duplicate JSON keys, NaN, Infinity, and query strings. It authenticates the
service key before processing input and reads the body within 5 seconds.

Time conditions match overlap with the period the data covers. The metadata
modification date plays no role. Each date represents a range at its original
precision. For example, `2022` spans 2022-01-01 through 2022-12-31. With both
endpoints present, the result is `match` if the latest possible start is on
or before the query end and the earliest possible end is on or after the
query start. A known start or end whose entire precision range falls inside
the query period also yields `match`, even when the other endpoint is
missing or less precise. For a query for 2022, coverage from `2022-02` with no
end gives `match`. For a query for June 2022, coverage from `2022` with no
end gives `unknown`, because the data may not cover June.

The API excludes known nonmatches even when fewer than `top_k` candidates
remain. It may retain candidates with insufficient date information as
`unknown`. A resource filename year inside the query period but outside the
declared period prevents the declared period from proving a nonmatch, so the
time condition becomes `unknown`. Filename years outside the query period
have no effect. A filename year alone cannot establish a match. See
[how years are known](development/FORMATS_AND_YEARS.md#years).

If both endpoints are absent, an explicit ROC period in the title stands in
for coverage, such as “111年度” (ROC year 111, 2022), “108~109年度” (ROC years
108–109, 2019–2020), or “114年5月” (May 2025). Apply the same rules to decide
`match`, `outside`, or `unknown`. A single declared endpoint is enough to
skip the title fallback. See the [search guide](guide/using-search.md) for
calendar, relative date, and clarification rules.

When the planner asks to clear a time condition, the API looks for the
cancellation in the current input. If it cannot verify it, search continues
with the committed time condition.

### Format conditions

`formats` is `null` (no format filter) or a dataset-level group with up to
four allowlisted formats per list.

```json
{"mode": "any", "include": ["CSV", "JSON"], "exclude": ["ZIP"]}
```

| Part | Match | Known nonmatch | Unknown |
|---|---|---|---|
| `include` + `any` | At least one requested format is present. | Format information is complete and none are present. | All other cases. |
| `include` + `all` | Every requested format is present. | Format information is complete and at least one format is absent. | All other cases. |
| `exclude` | Format information is complete and none of the excluded formats are present. | At least one excluded format is present. | All other cases. |

A format is present when any resource's declared format, literal file
extension, or recognized content supports it. See
[how formats and years are known](development/FORMATS_AND_YEARS.md) for the rules.
A `.zip` resource declared as `SHP` matches both `SHP` and `ZIP`, and
`exclude: ["ZIP"]` excludes it. A format is known to be absent only once
all resource formats are confirmed. Information is incomplete when the dataset has no resources, or when a
resource has a generic format such as `DATA` or `OTHER`, or a blank one, and
its filename and content name no format either. Web links such as video or map viewer pages are excluded
from the download-format completeness check.

Combine these parts and time conditions with AND. Exclude any known
nonmatch. Otherwise an unconfirmed part yields `unknown`. A single
`include` value normalizes `all` to `any`. A format cannot appear in both
lists.

Fixed expressions that explicitly require every listed format use `all`.
Examples include “要有 CSV 也要有 PDF” (must have CSV and also PDF),
“CSV 和 PDF 都要” (need both CSV and PDF), “同時有 CSV 和 PDF” (has CSV and PDF
at the same time), and “both CSV and PDF”. If the model's `include` lists
exactly those formats with `any`, the API changes it to `all` and returns the
adjusted `plan`. A bare list such as “有 CSV 和 PDF 的資料” (data with CSV and
PDF), or “任一即可” (either is fine), keeps the model's decision.

For follow-ups, the model can keep, clear, or replace `include` and
`exclude` independently. Restate the complete list to add or remove a
single format. If a format is both requested and excluded, skip the
conflicting edit and show a notice. Retained values support only their
original groups. A replacement instruction can quote format values. Text
inside book-title marks still represents a title.

### Extension conditions

`extensions` is `null` (no extension filter) or a group shaped like the
format group. It matches literal filename extensions outside the format
allowlist as well as within it.

```json
{"mode": "any", "include": ["abc123", "csv.gz"], "exclude": ["zip"]}
```

Values must be canonical lowercase alphanumeric strings with no leading dot.
They may contain up to three segments of 1–16 characters each, as in
`csv.gz`. Each list accepts up to four values. Invalid forms return 422.
Matching is exact against fixed index fields, with no prefix, wildcard, or
fuzzy match. `.xabc123` does not match `abc123`. `monitoring.csv.gz` matches
`csv.gz` and `gz`, and does not match `csv`.

`include` and `exclude` follow the same three-valued rules as formats.
An extension is known to be absent only when every resource has a trusted
filename or is an identifiable web link. Filenames come from the URL path
alone. An external link with a suffix that does not identify a known file
type, such as a DOI identifier or `.php`, has no trusted filename, so neither
presence nor absence can be confirmed. See
[which file names count](development/FORMATS_AND_YEARS.md#which-file-names-count). Combine extensions
with format and time conditions using AND. Cards list `extensions` separately
in `condition_parts`.

The API reads extensions only from the current input. Use a leading dot, as
in `.abc123`, or a list of bare extensions immediately after a word such as “副檔名” (file extension) or “extension”. Only whitespace,
colons, equals signs, and these words may appear before the first value:
“是” (is), “為” (is), “不是” (is not), “要” (include), “不要” (exclude),
“只要” (only), or “is”. Separate multiple values by commas, ideographic
commas, slashes, “和” (and), “與” (and), “及” (and), “或” (or), “and”, or “or”.
For example, “副檔名不要 zip、rar” means “exclude the extensions zip and rar”.
Bare words elsewhere do not count. In “我要 CSV 格式的資料，副檔名不要 .zip”
(CSV data without the .zip extension), only `zip` is stated as an extension.
In “副檔名要 csv，不要 zip” (extension csv, no zip), mark `zip` with a dot or
repeat “副檔名” (file extension) before it. Follow-ups may keep committed
values. Skip extension edits that exceed limits, are invalid, or cannot
be confirmed from the input. Apply other confirmed conditions. Deduplicate
extension values.

Bare format names such as `CSV` and `PDF` are format conditions.

### Catalog field conditions

`publisher`, `data_type`, `language`, and `licence` match the publishing
project or organization, data type, language, and licence in the dataset
catalog. They use the format group shape with `mode` fixed at `any`. Any
included value qualifies, and any excluded value removes the record. Apply
the fields together. A dataset without a publisher or data type cannot match
an inclusion for that field, but can pass its exclusion. A dataset without a
language or licence stays in the results as `unknown`. Each list accepts up
to four values.

A `licence` is an ID from CKAN's `license_id`, such as `cc-by`. The value
`open` stands for every licence for which CKAN's `isopen` is true. The ID
`notspecified` counts as no licence.

A message can ask for a language or a licence. The typed edits below set all
four conditions. In a message, the name of a publisher or a data type is only
searched for as text.

The planning worker rejects
extra fields in a model response with `planner_invalid_output`. The API
retries once if time permits. If the first reply has only an unusable topic,
such as one copied from a shown title, the second question gives the numbers
of the shown datasets without their titles. A first reply of `unsafe` while
datasets are shown gets the same second question, and the API refuses the
message only if both replies do. In a follow-up, the API then uses
the action and the roles of the second reply. The topic comes from the
message, after the committed topic in a refinement. If the call fails or still
yields no usable plan, including an adapter proposal that violates the
contract, the result depends on the committed state. With an earlier search,
the API returns HTTP 503 `unavailable` and keeps that search and its
conditions. In a first turn, it uses the original wording for plain CPU search
if it can secure a slot within the remaining budget. On success it returns
HTTP 200 `degraded` with `reason` set to `plan_unavailable` and commits the
original wording as the topic. If it cannot get a slot or CPU search fails, it
returns HTTP 503 `unavailable`.

The format allowlist's `TIFF` covers declared TIFF or TIF formats and their
matching filenames. Literal extensions `.tiff` and `.tif` match separately.

`search.facets` reports values and counts for `publisher`, `data_type`,
`language`, and `licence` in the current cards. For example,
`"publisher": [{"value":"研究機構","count":2}]` reports two cards for
“研究機構” (Research institution). A dataset counts at most once per value.
Each field returns up to 32 options ordered by count. The four fields share
a 48 KiB budget. Keep selected values first, even at zero count. Other
options must occur in returned cards.

When the response nears the size limit, drop unselected options first,
then compact repeated selected values in the private reply. The private
form `{"selected":0,"count":2}` indexes the field's `applied_conditions`
inclusion list followed by its exclusion list, starting at zero. The BFF
restores the full `value`. If the reply still exceeds the BFF limit after
facets are removed, omit some resource previews or format labels from
lower-ranked cards. Older saved responses can omit this field.

### Edit conditions from results

The website sends `condition_tools` in live and recovered search replies with
condition IDs for the current turn, selectable formats, per-group format
and catalog field value limits, and available years. The browser uses
`POST /api/turn` with the current `version` and one `edit`. Remove with
`{"op":"remove","id":"…"}`, update with `{"op":"update","id":"…","value":{…}}`,
or add with `{"op":"add","value":{…}}`.
“載入更多結果” (Load more results) uses `{"op":"repeat"}` and outer
`top_k: 20`. It reuses the committed search text and all conditions, skips
the planning model, and counts toward the search quota. The BFF also sends
the message that selected the displayed results, as `previous_message`, and
the IDs of these results in order, as `previous_dataset_ids`. The browser
can't set these fields. An added, updated or removed condition starts a new
list without them.

- A version that the message excludes stays out, and a title that it names
  stays first.
- The displayed cards keep their order, and the new ones follow. A dataset
  that isn't found again leaves the list, for example after a withdrawal.
- Relevant datasets come before weaker ones. When the reranker scored only one
  of the two searches, a displayed card can therefore move down or leave.
- The API searches for the first displayed dataset by its ID. When a message
  names two datasets by ID, the second one can leave. So can a named dataset
  that doesn't confirm a condition, because the page lists it later.

The BFF checks the requested turn against the session's current turn.
A conflict returns HTTP 409 `session_changed`. When the edit includes an
ID, the BFF looks it up in committed state and returns HTTP 422
`invalid_condition_id` if missing. Invalid or conflicting values return
`invalid_condition_edit`. On a private page, reconcile the original turn
and attempt after a disconnect or turn conflict. Read back the result and
condition IDs if committed. If confirmed uncommitted, the client can
resubmit the original attempt.

- Time uses `group: "time"` and the fields `start_year` and `end_year`.
  Years are integers from 1600 to 2100. One endpoint may be `null`. When set,
  the start and end use January 1 and December 31 of their respective years.
  An edit modifies the existing time condition if present.
- Formats use `group: "formats_include"` or `"formats_exclude"` and
  allowlisted `values`. An inclusion group also carries `mode: "any" | "all"`.
  An update replaces the group. An add appends values and keeps the current
  mode. A removal clears the full group, including a group in `any` mode.
- Publisher, data type, language, and licence use the field names above with
  `_include` or `_exclude` and canonical catalog `values`. The API validates
  each value against the current catalog. For absent values, it returns
  422 `invalid_request` and the website returns 422 `invalid_condition_edit`.
  The combined JSON groups for the four fields allow up to 3,500 UTF-8
  bytes, including applied values. The toolbar asks the user to remove some
  selections when that limit is exceeded.
- An applied extension group can be removed by ID.

The trusted BFF sends `edit`, `state`, `context`, and `top_k` to
`POST /v1/turn`. For removal, it resolves the ID to a server-side `group`.
For updates to an ID-checked group, it sends only the values.

The API revalidates and applies the typed edit directly. Edits use the same
queue, quota, and retry rules as search and commit state only after
successful retrieval. A `429 busy` response lets the caller resubmit the
same edit.

The successful private reply includes `retrieval_text`, containing the
primary query and accepted alternatives. The BFF sends it back with later
edits so retrieval and reranking use the same inputs. For older sessions
without this field, use the committed topic and any unresolved lunar text
as the primary query. `ranking_query` is the text that ranked the datasets.
It is left out when it is just the topic, and has more when the search prefers
a place: `高雄 舊航圖` for the topic `舊航圖`. The BFF uses it only for the summary
of that turn. Browser replies contain only public fields.

## Responses and state

Responses include `status`, `message`, `state`, `reason`, `revision`,
`notices`, and `timing_ms`, plus `search` when the turn ran a search.
Pass `state` back as the conditions for the next turn.

The server produces up to four `notices` using standard names for dates and
formats. Display them verbatim above the results. Conditions that were
skipped appear individually under “未套用的條件” (Unapplied conditions).
Conditions that stay in the topic, such as the year in “the 1999 harbor
survey”, and places without a filter, such as Japan, are named with
“只當成搜尋文字” (only searched as text). If a message says more than its
conditions but changes neither the topic, the conditions nor the order, a
notice says that the search is the same as before.
A program reads every date, format and place from the message. The planner
only chooses what each of them does, so no condition can have a value that
the message does not contain. Accepted format wording includes “逗號分隔”
(comma separated) and `comma-separated values` for CSV, and “Excel 格式”
(Excel format) for XLSX. The
page [How a message becomes search conditions](development/CONVERSATION_PLANNING.md) has an example.

Reversed endpoints are reordered and the corrected period is shown.
Invalid dates and periods that cannot be read are skipped with a notice.
Other confirmed conditions still apply.

A new session can browse by format, date, or area alone, for example `pdf`,
`2020年` (year 2020), or “臺南” (Tainan). In these responses `state.topic` is
empty and `state.browse` is `true`. Results are sorted from the most recently
updated catalog records to the oldest. Users can edit filters in the
condition bar or add a topic in the next turn.

Convert ROC and Japanese era years to CE arithmetically. Supported Japanese
eras are Meiji, Taishō, Shōwa, Heisei, and Reiwa. They accept “元年” (first
year), Arabic digits, and Chinese numerals. In a range, the end year can omit
the Japanese era explicitly given at the start. Two era years can refer to
the same CE year at a transition. A day must fall inside the era and a month
must overlap it. Interpret unmarked months and days in the Gregorian
calendar. For an explicit month and year, including `YYYY/MM` or
month-first forms, submit both endpoints as `YYYY-MM` and use the first and
last day of that month for retrieval.

An explicit lunar date or range stays in the search as retrieval text and
shows “未套用農曆日期篩選” (Lunar date filter not applied).

`refine` starts from the committed conditions and can correct the topic of
the same search. `new_search` starts with empty conditions, apart from those
that the message keeps and an area drawn on the map. A message that has only
conditions, such as “2016 年呢” (what about 2016?), always refines the search
in force. Formats and extensions have separate inclusion and exclusion
groups. Exclusion wording can precede or follow the value, as in “不要 CSV
格式” (exclude CSV format) and “CSV 格式的不要” (leave out CSV-formatted
results).

The API asks a question only when the message, the committed search, and the
displayed datasets do not say what data the user wants, or which displayed
dataset a question is about. It never offers numbered answers to choose from.
Relative dates use the current turn's reference clock and local time zone.

Questions about numbers, comparisons, or calculations search for the data
topic and show “這裡不直接回答數值或比較；以下是可能含有相關數據的資料集。”
(This service does not directly answer numeric or comparison questions.
These datasets may contain relevant data.) “英文資料集” (English-language
datasets) sets the dataset language. A search cannot exclude a location. For
“除了台北市以外” (except Taipei City) or “不是台北的” (not in Taipei), the
API searches for the rest and names the place under “未套用的條件” (Unapplied
conditions). If no topic and no condition remains, it returns
`missing_topic`.

The topic uses the words of the message. If the planner returns only
“河川水質” (river water quality) for “找河川水質與地下水水質資料” (find river
and groundwater quality data), the API adds the other part, which must stand
beside it and be joined by a word such as “和”, “與”, “及”, “or” or “and”.

“時間不限” (no time limit) clears the time restriction. An optional
preference such as “最好有測站經緯度” (prefer station coordinates) produces
“未套用偏好條件…” (Preference not applied…). An exclusion of dates, such as
“不要 2020 年以前的” (nothing from before 2020), is not applied and shows a
notice. When it names exactly the period in force, that period also ends.

In text search, use `county:` plus an administrative code for an explicit
area filter. Five digits identify a county or city. Eight digits identify a
township, city, or district. Use `near:` plus the code to include neighbors.

For questions about the contents of a displayed file, the response directs
the user to the source file. Show related datasets if there is a searchable
topic. A reference to “這個檔案” (this file) alone, without an identifiable
dataset or topic, returns `clarification_required` and keeps the committed
state.

A message that names no condition the API can read, such as “改回上一版”
(switch back to the previous version), keeps the committed conditions.
“改成 CSV” (change to CSV) replaces the format inclusion and keeps the topic,
time, and exclusion list. “沿用剛才的年份與格式” (keep the previous years and
formats) carries both conditions over to a new topic. “不限副檔名” (any
extension) clears the extension filter. “格式限 CSV 排除 ZIP” (CSV format
only, exclude ZIP) applies both format groups. “取消 ZIP 排除” (stop
excluding ZIP) removes that exclusion.

`state.time` contains one contiguous period. A same-topic refinement with no
mention of time keeps the committed period. Periods that overlap or touch
are joined, as in “再加上 2016 年” (also 2016) after 2010–2015. If there is a
gap, the search keeps the original period and names the addition in a
notice. Other explicit filters from the turn can still apply. “2000–2010 但
不要 2009” (2000–2010 except 2009) searches 2000–2010 and explains that the
exclusion was not applied.

An upper coverage limit such as “資料涵蓋截至 2018 年底” (data coverage
through the end of 2018) uses the explicit start if supplied, then the
committed start in a refinement. If the committed period starts later than
the new end, the start becomes open. The end date is inclusive.

A turn applies one flat set of conditions. “2023 年的 PDF 或 2024 年的 CSV”
(PDFs for 2023 or CSVs for 2024) pairs each period with a format, which one
set cannot express. The API applies none of the four and names them in a
notice.

“最近” (recently) without a range is skipped with a notice. If the same
sentence also gives a period ending today, such as “近十年” (the past ten
years), that period applies.

| `status` | Caller behavior |
|---|---|
| `ok` | Show `search.cards` and applied conditions. Zero cards can be a successful result. An answer about a shown dataset has no `search`: show `message` and `catalog_sources` instead. |
| `clarification_required` | Show the question. The next turn is read like any other, with the returned conditions. |
| `rejected` | Show the reason and retain the returned conditions. `distress` means that the person may want to die or to hurt themselves: show where to get help. The website's `version` then stays the same, because the turn changes nothing. |
| `unavailable` | The turn could not finish, HTTP 503. Leave committed state intact. |
| `degraded` | The queue could not accept the turn (`reason` is `none`) or a first turn had no usable plan (`plan_unavailable`). Run plain search with the original text using only text and vector retrieval. `applied_conditions`, `relevant_count`, and `plan` are `null`. Returned `state` uses the original text as the new topic and clears prior conditions, which `changes` lists as removed. `message` directs the user to the condition bar. |

For incomplete or malformed planner output, the API can ask once more in the
same turn, with a fixed note about what a usable reply needs. Validate the
second output by the same rules. Invalid output is never repaired into
conditions. Retry only if there is enough of the 120-second deadline left
after reserving time for plain search. A timeout counts as failure and is
not retried. If planning still fails, a message that has only conditions
applies those with a single possible meaning and names the others. Any other
message returns 503 `unavailable` when there is an earlier search, which
stays, and otherwise `degraded` with `plan_unavailable`. If a turn was
admitted but plain search capacity is exhausted, return 503 `unavailable`.

`search` includes dataset cards, parsed and applied conditions, the actual
reference time, ranking, and fallback details. For clarifications use the
conversation-level `status`, `message`, and `reason`. Retrieval results
contain no separate clarification or answer object. Feature flags on
`/v1/version` report capabilities such as generative answers.

Each search uses OpenSearch text and vector retrieval. Both paths apply the
same time, format, extension, and catalog field conditions before truncating
candidates. Both exclude datasets on the
[list of withdrawn datasets](development/DATA_FRESHNESS.md#the-list-of-withdrawn-datasets). The API
combines the candidates with RRF. `filter_scope` is `index_prefilter` when conditions
are applied and `none` when absent. Each path and the combined candidate set
are bounded. `condition_counts` refers only to this turn's candidates.

Each path retrieves up to 20 results, and RRF merges them by rank. The first
20 after fusion are roughly the top half from each path. A dataset found
only near the bottom of one path, such as a keyword-only result at rank 17,
can be lost. With reranking enabled, take up to 40 fused candidates and
send them to the reranker in batches of at most 20. Merge by score and keep
the top 20 as the turn's candidates. `candidate_count` and
`condition_counts` count only the retained candidates. If the reranker
does not run or fails, keep the first 20 in fused order. Plain search
(`degraded`) retrieves only 20 and skips the reranker.

`ranking` reports the RRF method or `nvidia-rerank` after a successful
rerank. If the reranker fails, keep RRF order and report the fallback.
Check `rerank_status` and warnings.

Reranker queueing, busy retries, and inference share one monotonic deadline.
Inference uses a shared slot and micro-batches of up to four candidates.
After acquiring the first slot, the reranker checks whether the estimated
time for all batches fits the remaining budget. It also checks each batch
against the remaining time before starting it. The estimate for a single
batch is capped at 3 seconds. If aggregate estimates have rejected requests
for 30 seconds, allow one probe that checks only individual batches. Timeout
or cancellation removes queued work for that request.

A GPU forward pass already in progress holds its slot until the batch
returns, up to one more micro-batch of runtime for that request. If CUDA
hangs, the watchdog terminates the process and the container restart
policy recovers it. Other requests keep their own candidates and scores.
When the current turn can still return a result, a reranker timeout is
reported as `rerank_timeout`.

### Changes of the conditions

The reply to a follow-up message has `changes`, which compares the conditions
before and after it value by value:

```json
{
  "added": {"formats": {"mode": "any", "include": ["CSV"], "exclude": []}},
  "removed": {"formats": {"mode": "any", "include": ["PDF"], "exclude": []}},
  "kept": {"time": {"start": "2015", "end": "2020"}}
}
```

Each part has the fields of `state`, always with an empty `topic`. The example
leaves out empty fields. A period, an area and a lunar date are one value
each. “CSV or PDF” turned into “CSV and PDF” is removed and added. When only
`kept` has values, the message changed no condition. The website always shows
these changes next to the condition bar, so a condition that was read wrongly
is visible. `changes` is absent for a first question, when there is no
condition before and after the message, for an edit in the condition bar, and
when the `reason` is `distress`.
When the first question gets a clarification, the next message counts as a
first question too, because no search was in force before it. The condition
bar shows the conditions that it applied.

### Result relevance

The reranker scores each candidate. To count as relevant by score, a
candidate needs at least −10.0 and must be within 8.0 of the highest score
in that turn. A verified exact lookup or supporting topic evidence can also
make the first card relevant. Within a group, confirmed condition matches
precede unconfirmed results. The remaining order follows the reranker.

The website server puts the relevant cards in the order of its page: the
confirmed ones, then the others, then the copies that the page folds. Weaker
cards keep their order, except that their copies come last. The numbers on the
cards, the sources of the summary, a follow-up about “the second one” and the
test captures all count in that order.

`relevant_count` is the number of relevant returned cards. The first
`relevant_count` cards are relevant, followed by weaker results. The cutoff
does not remove cards. The website collapses the weaker results by default
and offers a button to expand them. When no reranker scores were applied
because the reranker was disabled, failed, or was an older version, the
value is `null`.

A query and metadata in different languages often share few words and have
less similar vectors. Both retrieval paths can miss records, and records
that are equally relevant can score lower across languages. After planning,
the API makes a short model call to translate only the search topic.

- For topics where Han characters do not outnumber English words, kana,
  and Korean characters, request a Traditional Chinese `topic_zh`. Use it
  only if it passes query checks and is predominantly Chinese.
- For topics written in Chinese, request a direct English translation and
  up to two synonyms, scientific names, or abbreviations common in English
  metadata. Each must pass query checks, use only printable ASCII, and
  contain at least one letter. Reject all forms if the direct translation
  fails. Skip individually invalid or duplicate alternatives.

Both retrieval paths run once per accepted wording, for up to three
additional queries and four including the original, then combine all
rankings with RRF. When a candidate's title, tags, and description are in
a different language from the original topic, score it against the direct
English translation for Chinese topics or `topic_zh` for other topics.
Score other candidates against the original topic, then merge by score.
Synonyms and abbreviations are solely for retrieval. If translation fails,
exceeds 15 seconds, or is invalid, use the original topic for retrieval and
ranking and complete the search.

Search caches and diagnostics are isolated by session generation. A
correction that keeps the topic in the same session, such as `CSV only`,
may reuse the translation. The session store advances the generation on
reset. The API uses the generation attached to each turn for cache access.
Expiration clears the cache. A request without a valid session is handled
independently. The turn response omits English alternatives.

The API skips translation for turns containing location exclusions or
dataset language terms because it cannot verify that translations leave
excluded terms out. See
[why the topic is translated](development/SEARCH_QUALITY.md#why-the-topic-is-translated).

| `relevant_count` | Caller behavior |
|---|---|
| `null` | Show cards in ranked order without a relevance judgment. |
| `0`, with cards | Explain that no clearly relevant data was found and suggest rephrasing or relaxing the conditions. Treat all cards as weaker results. |
| Less than the number of cards | Separate cards after position `relevant_count` as weaker results, for example by collapsing them by default. |

The cutoffs are calibrated on the development set of
[#499](https://github.com/ThreeMonth03/depositarAI/issues/499). Models made its
relevance judgments, not people. See
[how a ranking change is judged](development/SEARCH_QUALITY.md#how-a-ranking-change-is-judged).
Recalibrate when the reranker model version changes.

### Test capture fields

These two fields let consented test captures replay turns and retain scores
for threshold recalibration. The BFF removes them before replying to the
browser.

| Field | Contents |
|---|---|
| `plan` | The edits between the request state and the response state, with relative times converted to dates. Applying it to the request state produces the response state. A question about a displayed dataset has the action `ask_about_identified_record` and the dataset's rank instead. The value is `null` when the turn changed nothing, for example after a refusal, a clarification, or a planner failure. An `ok` search always has a new-search or refinement plan. Older captures can hold refusals, clarifications, and fields that have since been removed. |
| `search.rerank_scores` | Reranker scores in card order, or `null` if there are no scores. With scores, `relevant_count` is the number of cards that reach the threshold. |

Each card's `temporal_coverage` comes from the same sealed catalog. It
reports the data's coverage independent of the query dates, without
substituting the creation or modification date.

```json
{
  "temporal_coverage": {
    "start": "2020",
    "end": "2025",
    "status": "complete",
    "source": "metadata"
  }
}
```

`start` and `end` are date strings at their original year, month, or day
precision, or `null` when missing. `status` reports the quality of these
fields independently of the query's `condition_status`. `source` describes
the date provenance. `metadata` is the declared coverage. `title` uses a
period from ROC dates in the title because both declared dates are absent,
for example “114年5月” (May 2025) becomes `2025-05`. With `title`, set
`status` to `complete` and match time conditions against that period. The
interface should identify the title as the source. Treat a missing
`source` in older captures as `metadata`.

`condition_parts` gives `match` or `unknown` for each applied condition,
for example `{"time": "match", "formats": "unknown"}`. The combined result
must equal `condition_status`. With no conditions it is `{}`. Use it to
name the uncertain condition, for example “格式待確認” (Format unconfirmed).

| `status` | Meaning |
|---|---|
| `complete` | Both dates parse and are in order. This alone makes no claim about observations throughout the query period. |
| `partial` | Only one valid endpoint is given. An absent end date gives no evidence that updates continue. |
| `absent` | Neither endpoint was supplied. |
| `invalid` | The dates do not parse in a supported format or occur in an invalid order. Show that coverage is unreadable and omit a coverage claim. |

This is a required field. Update or roll back the conversation API, BFF, and
frontend together so they use the same strict schema.

Each card has a required `resource_context` array with up to three entries,
or `[]` when no usable preview was selected. Entries contain only
`resource_id`, `name`, `format`, `url`, `columns`, and `excerpt`.
The example name means “Water quality observations.”

```json
{
  "resource_context": [{
    "resource_id": "11111111-1111-4111-8111-111111111111",
    "name": "水質觀測",
    "format": "CSV",
    "url": "https://data.depositar.io/dataset/water/resource/11111111-1111-4111-8111-111111111111",
    "columns": ["eventDate", "pH"],
    "excerpt": ""
  }]
}
```

CSV provides up to 32 column names, with up to 128 characters each and
2,048 characters in total. The index omits row values. For PDFs, `columns`
is empty and `excerpt` is the first 320 characters of the same normalized
text used in the index. Filenames are at most 160 characters. Links go to
the dataset's depositar resource page and keep original download URLs
private. Column names and excerpts provide verifiable source material.
They do not establish why a model matched a result or represent the full
file contents. The source digest, extractor identity, and retrieval time
stay in the sealed catalog's private provenance. Filters use dataset
metadata. Text extracted from files cannot override temporal coverage.

| HTTP | Caller behavior |
|---|---|
| 400, 408, 411, 413, 415, or 422 | Correct the format, length, field, or time zone before retrying. |
| 401 | Check the backend key and keep the key and authentication details out of browser responses. |
| 429 | The queue rejected the turn and plain search was also full, or a plain search for that network, or client when no network is given, was running. The turn has not started. Retry after the number of seconds in `Retry-After`, with a bounded retry count. When plain search has capacity, success returns 200 `degraded`. Losing capacity after the turn starts returns 503 `unavailable`. |
| 503 | A dependency or the turn is unavailable. Keep existing state and retry later. |
| 500, dropped connection, or unreadable response | Record the request ID. If the outcome is uncertain, the calling layer starts a new search. |

The error envelope contains `error.code`, `error.message`, and `request_id`.
The response also includes `X-Request-ID`. Use the code when handling errors.
Keep the service key and full input out of logs. The BFF manages session
version conflicts, expiry, and ownership. The private API is sessionless.

## AI overview

`POST /v1/overview` tells a person in one to three sentences which of the
relevant datasets from a search turn fit the request and what they hold.
Every sentence describes one dataset and cites it. The overview describes
the catalog metadata and does not answer the underlying question.

In the request below, the query means “Green Island water quality” and
the manifest digest placeholder represents 64 hexadecimal characters.

```json
{"query":"綠島水質","catalog_manifest_sha256":"<64 位 hex>","dataset_ids":["<uuid>","<uuid>"]}
```

The private request also accepts optional `locale`, `submitted_query`, and
`output_language`. Both language fields accept `zh-TW` and `en`. The BFF
passes the interface locale. For a new search, `query` is the message. A
follow-up such as “PDF only” can leave out what the search is about, and a
notice can already answer the message. The BFF then sends the `ranking_query`
of the reply, or the topic, as `query` and the message as `submitted_query`.
The model reads only `query`. Formats and years that
`submitted_query` names come first in the facts after a sentence. Without an
explicit
`output_language`, the API selects English for an English interface or a
request that passes the same language test used for catalog replies.
Otherwise it uses the supplied locale when present. The request language
check uses `submitted_query` when available and falls back to `query`.

- `dataset_ids` contains the first `relevant_count` cards, up to five
  without duplicates, in card order. The API reads metadata only from
  its own verified catalog. The caller cannot provide titles or
  descriptions. A malformed request returns 422. If the manifest does
  not match or a dataset is missing from the catalog, return `unavailable`
  without calling the model.
- `confirmed_sources` lists the datasets that meet all applied conditions, by
  their position in `dataset_ids`. The API describes them first, and returns
  no sentence unless it can describe one of them. The BFF leaves the field out
  when the search had no conditions. It sends an empty list when none of the
  datasets is confirmed, or when its session no longer has this information.
  A place that the search only prefers isn't a condition: the model alone
  judges whether a dataset is about it.
- The answer model returns one entry per useful dataset: its number, one
  short explanation of what the dataset holds, and whether it matches the
  request (`yes`, `partly` or `no`).
- The model reads the title, organization, description, tags, formats,
  resource names, columns and excerpts of each record. Contact details and
  site notices are removed first. Each record also lists the words of the
  request that it lacks, so that the model does not take them for contents
  of the dataset. If the input is longer than 32 KiB, its longest texts are
  shortened until it fits.
- The API writes everything else from the catalog record: the title, the
  recorded period, years in file names when the period lacks them (more than
  three as the first and the last), and up to three known formats, the
  requested ones first. A sentence reads
  “〈title〉explanation（period，format）。” in Traditional Chinese and `“title”
  explanation (period, format).` in English. Titles longer than about 80
  columns are shortened. Quotation marks in a title are changed so that it
  cannot end its own quotes, and a title that is a site notice is replaced
  by “this dataset”. An invalid period is left out. If a sentence is longer
  than the limit of 400 characters, formats and file-name years are left out
  first.
- An explanation is one sentence. What follows the first sentence end or line
  break is left out.
- An explanation is shown when it describes one of the listed datasets that
  no earlier entry describes; has at most 200 characters; has no contact
  detail, link, domain, markup or hidden character; does not have the title
  of another listed dataset or a phrase that starts the API's own sentences,
  such as “Also related:”; and is written in the output language. It may
  repeat the record, but not a text that the record dictates.
- An explanation ends before the first clause with a detail that the record
  lacks: a number, a file format, or a name in another script. Up to twenty,
  numbers in words equal digits: “three ferns” is in “三種蕨類”.
- An English explanation also ends before the phrase with a capitalized word
  that neither the record nor the request has, for example before “in the
  Beishi River basin”. The model often misspells or mistranslates Chinese
  names, so a place is named only as the publisher or the person wrote it.
  If fewer than three words are left, the explanation is not shown.
- A listed dataset is never left out because its explanation is missing or
  not shown. Without one, the sentence is the title with its facts:
  “〈title〉（period，format）。”
- These checks cannot tell whether a true number or name describes the right
  thing, and they do not compare the meaning of the explanation with the
  record.
- The overview has up to five candidates. The limit per publisher can take
  one from below the fifth card. The text of one record can influence which
  candidates the overview names, so it can keep fitting datasets out of it.
  In our tests it did not change what the overview says about another
  dataset, and the list of results below stays complete and in the same
  order. We tested nine changes against this: each one helped too little,
  made ordinary overviews worse or made them slower, so we keep the present
  design.
- Entries that match come before entries that match partly, and entries with
  another subject are left out. Among entries with the same verdict, those
  that meet the applied conditions come first, and then the order of the
  search results decides.
- One lead stands before the first partial match, because the title and the
  facts look the same for both. After a full match it is “另外可參考：” or
  “Also related: ”. Without one it is “這筆資料可能只符合部分需求：” or “This
  may only partly match your request: ”, or with several datasets
  “以下資料可能只符合部分需求：” or “These may only partly match your request:
  ”. The model sometimes calls a fitting dataset a partial match, so the
  lead says “may”.
- If no entry matches, or none of the matches meets the applied conditions,
  the text describes only the closest dataset. If the verdict of that entry
  is `no`, the text adds that this dataset does not seem to fit: “The closest
  match is “title”, but it doesn’t seem to fit your request exactly. It
  explanation (period, format).” or
  “最接近的是〈title〉，但看起來不完全符合你的需求。這筆資料explanation
  （period，format）。” A missing or unknown verdict adds nothing. The text
  never says that no result matches, because the model can overlook a match.
- If conditions were applied, the entries for datasets that meet all of them
  are chosen before the others, and the overview is empty if there is none.
- Response `status` is `ok` with at least one sentence in `sentences`,
  `none` when no sentence passes (HTTP 200), or `unavailable` on model
  failure, timeout, or missing requested datasets (HTTP 503).
  `sentences[].sources` contains sorted, unique 1-based positions in
  `dataset_ids`.
- Search and overview share one local model and use separate admission
  slots. An overview cannot cause the next search to return 429. Both
  queue at the model server. The overview deadline is 30 seconds.

### Overview validation counts

For each checked model reply, the `conversation-api` container writes one
INFO line with the event `overview_validation`. `input_sentences` counts the
model's entries and `kept_sentences` counts the explanations that are shown.
`removed_by_reason` counts the other entries by reason. A missing or
unreadable model reply writes no line. The line has only fixed names and
counts, without text, queries or identifiers.

To read the counts of one query, set `start_utc` to the UTC time before the
request, in RFC 3339 format, `api_deployment` to the active API Deployment
(`conversation-api` or `conversation-api-<slot>`), and `SITE_NAMESPACE` to
the namespace of the site:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$api_deployment" \
  --container conversation-api --since-time "$start_utc" \
  | sed -n 's/^[^{]*\({"event":"overview_validation",.*\)$/\1/p'
```

| Code | Reason |
| --- | --- |
| `sentence_limit` | More than three entries match. |
| `no_match` | The dataset has another subject. |
| `invalid_sources` | The dataset is missing, not in the list or already described. |
| `invalid_text` | The text is missing or too long, has a contact detail, link, markup, hidden character or the title of another listed dataset, or no clause is left after the checks for numbers, names and formats. |
| `wrong_language` | The text is not in the output language. |

[Voluntary search captures](development/SEARCH_TRACES.md) keep the reason for
each entry and the final citations. There, `no_confirmed_source` marks
entries that were dropped because no shown dataset met all conditions, or
because a dataset was withdrawn before the reply. `metadata_fallback` marks a
dataset that is named without an explanation.

## Rendering and data permissions

Treat all titles, snippets, and metadata as untrusted and escape them as
text. Dataset links must use approved depositar HTTPS paths. Search uses a
public metadata snapshot. Integrations must verify that data are still
visible under the source ACLs before displaying them.

The model helps determine intent, arrange conditions, and draft validated,
cited overviews of returned datasets. The service can search CSV columns
and PDF excerpts already included in the catalog. Arbitrary tools,
free-form answers, questions about full file contents, persistent
conversation memory, and geographic distance filters are outside this API.
