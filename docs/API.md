# Private conversation search API

The website backend and other trusted backends call the search service
through `POST /v1/turn`. Browsers use the
[website HTTP contract](SEARCH_WEBSITE.md#browser-http-contract) and do
not receive the private service key. The
[product CLI](development/PRODUCT_LIFECYCLE.md) manages startup and routing
for the full product.

The BFF projects replies through public response models. The
[generated browser JSON Schema](../web/src/generated/public-schema.json)
describes those replies. Search and recovery
responses can include the public data version `result.search.data_version`
and total turn time in milliseconds as `result.timing_ms.total`. The private
API can report source revisions, catalog hashes, and phase timings.

The API factory is `search.api.conversation.app:create_app`. Condition-based
retrieval is internal. The service has no separate single-turn or planned HTTP
endpoint and accepts no arbitrary model, tool, or upstream URL. The HTTP layer
uses Django and DRF, with ADRF views calling the conversation and retrieval
services asynchronously.

## Connection and authentication

The website backend uses the release's private API origin on the host.
The [VM edge](guide/operations.md#office-edge-tls) forwards office traffic to
the website entry on the host. Each API request carries
`Authorization: Bearer <service-key>`. Keep the key in a private file on
trusted backends.

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Confirms the HTTP process is alive. Requires no key. |
| `GET /readyz` | Checks dependencies and requires a key. Read the response body to check model or reranker status even when HTTP status is 200. |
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
[search capacity](development/SEARCH_CAPACITY.md) for capacity, identity keys,
and tuning. JSON uses UTF-8. Only POST accepts a body, and all other methods
require an empty body.

The API provides no public Swagger UI. See
[conversation requests](../search/api/conversation/wire_types.py),
[turn responses](../search/api/conversation/turn_replies.py),
[overview responses](../search/api/conversation/public_replies.py), and
[retrieval results](../search/api/retrieval/schemas.py) for the wire types.

Deploy or roll back the API and web BFF together for a contract change. Verify
the matched version at `/v1/version` before reopening traffic. Mixed pairs
reject requests during the rollout. On rollback, an older BFF discards v19
session sidecars carrying `place_source`, losing their saved area and extended
conditions.

The integer `conversation_contract_version` in `/v1/version` is currently
`20` and identifies the current `TurnRequest` and `TurnResponse`. Version 11
added `degraded`. Version 12 added `source` to card `temporal_coverage`.
Format, publisher, data type, and language use the `{mode, include, exclude}`
groups below. Dataset cards must include `temporal_coverage`,
`resource_context`, and `condition_parts`. Cards with publisher language
labels also have a `language` array of strings, for example `["eng", "nld"]`.
The website prefers these labels. In zh-TW it shows `zho` as “中文” (Chinese)
and `eng` as “英文” (English). Other labels are shown as supplied, and the
list uses `、` (ideographic comma) as its separator. If there is only an
inferred value, the card uses `inferred_language` (`zho` or `eng`) and the
website adds “推測：” (Inferred). When language is unknown, both fields are
omitted.

A BFF using contract 18 can preserve the user's original answer as
`submitted_query` when it resolves a choice. Degraded search uses that
original text. On success, it commits a new search state with empty
conditions.

Contract 19 adds optional `state.place_source` for map and typed areas.
Contract 20 adds the `conflicting_format` and `conflicting_extension` notice
label categories.
Contract 21 lets the website ask the API for each card's publisher ID, which it
uses to limit how many sources one publisher gives an AI overview. The ID never
reaches the browser.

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
[data freshness and takedowns](development/DATA_FRESHNESS.md).

Compatible website releases can use different source revisions. A breaking
wire change must update this version, the BFF image label
`io.depositar.ai.conversation.version`, and entry validation together.
Version checks read diagnostics only. Verify live search and follow-ups
separately.

A newer BFF requests optional `plan.clarification` with
`X-Depositar-Clarification: 1`. If the header is absent or the API is older,
the response uses the base v14 fields. The BFF stores validated clarification
choices to resolve the next reply by name or position. It checks the saved
order and converts an answer to an ordinal only when it can recover the
choice from the original wording. It sends both the ordinal and original
text to the API.

Planning can resume for simple choices between two topics, format choices
with an explicit topic, and format replacements for an existing topic.
The API plans with the topic in the original wording and the chosen
condition, then checks the applied result before retrieval. Other explicit
answers go to the planner with their original text and pending question.
If an ordinal cannot be resolved, the service asks the user to restate the
condition. Older APIs also ask for a restatement when they receive an ordinal.

## Turn request

In the following example, the query means “River water quality observations,
CSV only.”

```json
{
  "query": "河川水質觀測資料，只要 CSV",
  "state": {"topic": "", "time": null, "formats": null, "unapplied_time": null},
  "pending": null,
  "context": {"reference_time": "2026-10-16T08:00:00+00:00", "timezone": "Asia/Taipei"},
  "top_k": 5
}
```

| Field | Rule |
|---|---|
| `query` | Required. One question of 1–512 characters, subject to control character and query validation. |
| `state` | Structured conditions returned by the previous turn. Omit on the first turn. |
| `pending` | Previous input awaiting clarification, up to 512 characters, or null. The trusted backend stores it. |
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
[data freshness](development/DATA_FRESHNESS.md#%E8%BA%AB%E5%88%86%E8%88%87%E5%88%86%E9%A1%9E).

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
[data freshness](development/DATA_FRESHNESS.md#%E8%BA%AB%E5%88%86%E8%88%87%E5%88%86%E9%A1%9E) for rules by source.
A `.zip` resource declared as `SHP` matches both `SHP` and `ZIP`, and
`exclude: ["ZIP"]` excludes it. A format is known to be absent only once
all resource formats are confirmed. Information is incomplete when the dataset has no resources, or when a
resource has a generic format such as `DATA` or `OTHER`, or a blank format
with neither a recognizable filename nor a recognizable MIME type. Web links such as video or map viewer pages are excluded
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
[data freshness](development/DATA_FRESHNESS.md#%E8%BA%AB%E5%88%86%E8%88%87%E5%88%86%E9%A1%9E). Combine extensions
with format and time conditions using AND. Cards list `extensions` separately
in `condition_parts`.

The model can copy extensions only from the current or pending input.
Use a leading dot, as in `.abc123`, or a list of bare extensions immediately
after a word such as “副檔名” (file extension) or “extension”. Only whitespace,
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

`publisher`, `data_type`, and `language` match the publishing project or
organization, data type, and language in the dataset catalog. They use the
format group shape with `mode` fixed at `any`. Any included value qualifies,
and any excluded value removes the record. Apply the fields together.
A dataset with a missing catalog field cannot match an inclusion for that
field, but can pass its exclusion. Each list accepts up to four values.

Set these three conditions through the typed edits below. Free-text search
uses the usual text search and vocabulary rules. The planning worker
rejects extra fields in a model response with `planner_invalid_output`.
The API retries once if time permits. If the call fails or still yields no
usable plan, including an adapter proposal that violates the contract, the
API uses the current turn's original wording for plain CPU search if it
can secure a slot within the remaining budget. On success it returns HTTP
200 `degraded` with `reason` set to `plan_unavailable`, commits the original
wording as the new topic, and clears conditions. One notice in `message`
lists the fields that did not carry over. If it cannot get a slot or CPU
search fails, it returns HTTP 503 `unavailable` and keeps the committed state.

The format allowlist's `TIFF` covers declared TIFF or TIF formats and their
matching filenames. Literal extensions `.tiff` and `.tif` match separately.

`search.facets` reports values and counts for `publisher`, `data_type`, and
`language` in the current cards. For example,
`"publisher": [{"value":"研究機構","count":2}]` reports two cards for
“研究機構” (Research institution). A dataset counts at most once per value.
Each field returns up to 32 options ordered by count. The three fields share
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
and catalog field value limits, available years, and per-group search
`choices` with each `id` and `label`. The browser uses `POST /api/turn` with
the current `version` and one `edit`. Remove with
`{"op":"remove","id":"…"}`, update with `{"op":"update","id":"…","value":{…}}`,
or add with `{"op":"add","value":{…}}`. For a per-group search, use
`{"op":"choose","id":"…"}` to apply that choice's time and format together.
“載入更多結果” (Load more results) uses `{"op":"repeat"}` and outer
`top_k: 20`. It reuses the committed search text and all conditions, skips
the planning model, and counts toward the search quota.

The BFF checks the requested turn against the session's current turn.
A conflict returns HTTP 409 `session_changed`. When the edit includes an
ID, the BFF looks it up in committed state and returns HTTP 422
`invalid_condition_id` if missing. Invalid or conflicting values return
`invalid_condition_edit`. On a private page, reconcile the original turn
and attempt after a disconnect or turn conflict. Read back the result and
condition IDs if committed. If confirmed uncommitted, the client can
resubmit the original attempt.

- Time uses `group: "time"` and the fields `start_year` and `end_year`.
  Years are integers from 1900 to 2100. One endpoint may be `null`. When set,
  the start and end use January 1 and December 31 of their respective years.
  An edit modifies the existing time condition if present.
- Formats use `group: "formats_include"` or `"formats_exclude"` and
  allowlisted `values`. An inclusion group also carries `mode: "any" | "all"`.
  An update replaces the group. An add appends values and keeps the current
  mode. A removal clears the full group, including a group in `any` mode.
- Publisher, data type, and language use the field names above with
  `_include` or `_exclude` and canonical catalog `values`. The API validates
  each value against the current catalog. For absent values, it returns
  422 `invalid_request` and the website returns 422 `invalid_condition_edit`.
  The combined JSON groups for the three fields allow up to 3,500 UTF-8
  bytes, including applied values. The toolbar asks the user to remove some
  selections when that limit is exceeded.
- An applied extension group can be removed by ID.

The trusted BFF sends `edit`, `state`, `context`, and `top_k` to
`POST /v1/turn`. For removal, it resolves the ID to a server-side `group`.
For updates to an ID-checked group, it sends only the values. For a per-group
search, the BFF looks up the turn's `choice` and sends the validated
`{time, format}`.

The API revalidates and applies the typed edit directly. Edits use the same
queue, quota, and retry rules as search and commit state only after
successful retrieval. A `429 busy` response lets the caller resubmit the
same edit.

The successful private reply includes `retrieval_text`, containing the
primary query and accepted alternatives. The BFF sends it back with later
edits so retrieval and reranking use the same inputs. For older sessions
without this field, use the committed topic and any unresolved lunar text
as the primary query. Browser replies contain only public fields.

## Responses and state

Responses include `status`, `message`, `state`, `reason`, `revision`,
`notices`, and `timing_ms`, plus `search` when the turn ran a search.
Pass `state` back as the conditions for the next turn.

The server produces up to four `notices` using standard names for dates and
formats. Display them verbatim above the results. Explicit format values
that were skipped appear individually under “未套用的條件” (Unapplied conditions).
The API checks planned date boundaries and format values against the current
text and committed conditions. Accepted format wording includes “逗號分隔”
(comma separated) and `comma-separated values` for CSV, and “Excel 格式”
(Excel format) for XLSX.

Before retrieval, the API checks the period against the original text.
Reversed endpoints are reordered and the corrected period is shown.
Invalid dates and periods that cannot be verified are skipped. Other
confirmed conditions still apply.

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

If the planner proposes a Gregorian interval for an explicit lunar date,
the API keeps the lunar date or full lunar range as retrieval text. If it
cannot extract a date within the length limit, it retrieves using the
full current input. Both cases show “未套用農曆日期篩選” (Lunar date filter
not applied).

`refine` starts from the committed conditions and can correct the topic
of the same search. `new_search` starts with empty conditions and can carry
over conditions explicitly requested in the current turn. The planner
retains a condition if it restates it unchanged. Format edits are checked
for values, inclusion or exclusion direction, and group mode. Formats and
extensions have separate inclusion and exclusion groups that can each be
kept, cleared, or replaced. Exclusion wording can precede or follow the
value, as in “不要 CSV 格式” (exclude CSV format) and “CSV 格式的不要” (leave
out CSV-formatted results).

A clarification appears only when a non-search request lacks a necessary
object or the user explicitly asks to choose before searching. Choices
must be grounded in the original wording. Pending clarification input
saved by older versions can still be used. Convert relative dates using
the current turn's reference clock and skip periods that cannot be resolved.

Questions about numbers, comparisons, or calculations search for the data
topic and show “這裡不直接回答數值或比較；以下是可能含有相關數據的資料集。”
(This service does not directly answer numeric or comparison questions.
These datasets may contain relevant data.) Free-text requests for dataset
language, such as “英文資料集” (English-language datasets), and location
exclusions, such as “除了台北市以外” (except Taipei City) or “不是台北的”
(excluding Taipei), are unapplied conditions. Search for the remaining topic
and supported conditions, and list the language or excluded place under
“未套用的條件” (Unapplied conditions). Excluded places and
language-only words are removed from `state.topic`. If no topic remains,
return `missing_topic`. If the planner asks for clarification due to an
unsupported condition, the API may omit a separate location exclusion
clause and retry once within the turn deadline. For example, it can omit
the parenthetical part of “空氣品質資料（不含台北）” (air quality data excluding
Taipei). Parentheses must balance, and the content must match a location
exclusion in the vocabulary. Text inside book-title marks or paired quotes
is ineligible for this retry.

After planning the topic, the API can add short noun phrases explicitly
joined with “和” (and), “與” (and), “及” (and), “以及” (as well as), or an
ideographic comma. For example, if “找河川水質與地下水水質資料” (find river and
groundwater quality data) yields only “河川水質” (river water quality), it
can add “地下水水質” (groundwater quality). Each missing phrase must come
from the same topic clause, contain up to five Han characters, and contain
no place name, condition, or request wording. If any missing phrase fails
these rules, or the expanded plan fails contract validation, use the original
plan and condition handling. Expansion changes the retrieval topic only.
Time, formats, and unapplied conditions still depend on the original
wording and plan.

For a new search such as “A 跟 B 的關係” (the relationship between A and B),
keep both topics and the study area in the plan. If the text then specifies
what data to find in this turn, search within that scope. Additional time
and format conditions apply to the turn's topic. If the planner omits a
topic, it can retry once within the turn deadline and keep the original
plan's time and formats. If the topic is still incomplete, the API applies
the short-phrase rules above and updates the topic label to match the
expanded search. Other missing parts appear under “未套用的條件” (Unapplied
conditions). The server resolves relative periods from the local date in
the reference time zone. The plan only needs that date.

A separate time clause like “不要 2020 年以前的” (exclude anything before
2020) sets the start date. In a follow-up, intersect that period with the
existing one. If they do not overlap, keep the existing period and show a
notice. An explicit “時間不限” (no time limit) at the end of the sentence
clears the time restriction. “不是” (is not) and “不在” (outside) count as
exclusions only when a place name immediately follows and is followed by
“的” (a modifier ending) or the end of the sentence. For example,
“不是台北市政府發布的” (not published by the Taipei City Government) fails
that rule. An optional preference such as “最好有測站經緯度” (prefer station
coordinates) produces “未套用偏好條件…” (Preference not applied…). Omit that
notice if the same clause names a format, extension, or time, as it may
be an applied condition. These checks use fixed wording rules and perform
no geographic resolution. The same notices cover era conversion and lunar
text.

In text search, use `county:` plus an administrative code for an explicit
area filter. Five digits identify a county or city. Eight digits identify a
township, city, or district. Use `near:` plus the code to include neighbors.

For questions about the contents of a displayed file, the response directs
the user to the source file. Show related datasets if there is a searchable
topic. A reference to “這個檔案” (this file) alone, without an identifiable
dataset or topic, returns `clarification_required` and keeps the committed
state.

A reference to old conditions or an unrecognized choice, such as
“改回上一版” (switch back to the previous version), keeps the current
recognizable conditions and adds a notice. “改成 CSV” (change to CSV)
replaces the format inclusion and keeps the topic, time, and exclusion list.
“沿用剛才的年份與格式” (keep the previous years and formats) can carry both
conditions over to a new topic. “不限副檔名” (any extension) clears the
extension filter. “格式限 CSV 排除 ZIP” (CSV format only, exclude ZIP) applies
both format groups. “取消 ZIP 排除” (stop excluding ZIP) removes that
exclusion.

`state.time` contains one contiguous period. A same-topic refinement with no
mention of time keeps the committed period. An additional date can be merged
if the periods overlap or touch. If there is a gap, the search keeps the
original period and omits the addition. Other explicit filters from the turn
can still apply. “2000–2010 但不要 2009” (2000–2010 except 2009) searches
2000–2010 and explains that one year cannot be excluded.

An upper coverage limit such as “資料涵蓋截至 2018 年底” (data coverage
through the end of 2018) uses the explicit start if supplied. A same-topic
refinement may use the committed start. If neither exists, the start is
open. The end date is inclusive.

A turn applies one flat set of conditions. “2023 年的 PDF 或 2024 年的 CSV”
(PDFs for 2023 or CSVs for 2024) searches 2023–2024 for records listing PDF
or CSV. `condition_warning` explains that other combinations can appear.
When each branch has a confirmed Gregorian period and format, the API
returns separate search options in `condition_choices`. The BFF binds them
to that session and turn. The browser selects one by its ID from the header.

“最近” (recently) without a range is skipped with a notice. If the same
sentence also gives a period ending today, such as “近十年” (the past ten
years), use that explicit period. Ignore “最近” (lately) when it describes
the speaker's circumstances.

| `status` | Caller behavior |
|---|---|
| `ok` | Show `search.cards` and applied conditions. Zero cards can be a successful result. |
| `clarification_required` | Show the question and keep the pending input for clarification. |
| `rejected` | Show the reason and retain the returned conditions. |
| `unavailable` | The turn could not finish, HTTP 503. Leave committed state intact. |
| `degraded` | The queue could not accept the turn (`reason` is `none`) or no usable plan was available (`plan_unavailable`). Run plain search with the original text using only text and vector retrieval. `applied_conditions`, `relevant_count`, and `plan` are `null`. Returned `state` uses the original text as the new topic and clears prior conditions. The website displays `message` verbatim to list the dropped fields and direct the user to the condition bar. |

For incomplete or malformed planner output, the API can retry once in the
same turn using fixed instructions that describe the first error type.
Validate the second output by the same rules. Invalid output is never
repaired into conditions. Retry only if there is enough of the 120-second
deadline left after reserving time for plain search. A timeout counts as
failure. If planning still fails, the API can return `degraded` with
`plan_unavailable`. A busy, unreachable, or timed-out model also falls
back to plain search. If a turn was admitted but plain search capacity is
exhausted, return 503 `unavailable`.

`search` includes dataset cards, parsed and applied conditions, the actual
reference time, ranking, and fallback details. For clarifications use the
conversation-level `status`, `message`, and `reason`. Retrieval results
contain no separate clarification or answer object. Feature flags on
`/v1/version` report capabilities such as generative answers.

Each search uses OpenSearch text and vector retrieval. Both paths apply the
same time, format, extension, and catalog field conditions before truncating
candidates. Both exclude datasets on the
[takedown list](development/DATA_FRESHNESS.md#%E6%92%A4%E4%B8%8B%E6%B8%85%E5%96%AE). The API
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
Check `rerank_status` and warnings. Queries bypass Fess, which handles
imports, inventory, and vector management.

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

### Result relevance

The reranker scores each candidate. To count as relevant by score, a
candidate needs at least −10.0 and must be within 8.0 of the highest score
in that turn. A verified exact lookup or supporting topic evidence can also
make the first card relevant. Within a group, confirmed condition matches
precede unconfirmed results. The remaining order follows the reranker.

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
excluded terms out. See the measurements for the
[cross-language relevance threshold](development/SEARCH_QUALITY.md#%E8%B7%A8%E8%AA%9E%E8%A8%80%E7%9B%B8%E9%97%9C%E9%96%80%E6%AA%BB)
and [cross-language retrieval](development/SEARCH_QUALITY.md#%E8%B7%A8%E8%AA%9E%E8%A8%80%E6%AA%A2%E7%B4%A2).

| `relevant_count` | Caller behavior |
|---|---|
| `null` | Show cards in ranked order without a relevance judgment. |
| `0`, with cards | Explain that no clearly relevant data was found and suggest rephrasing or relaxing the conditions. Treat all cards as weaker results. |
| Less than the number of cards | Separate cards after position `relevant_count` as weaker results, for example by collapsing them by default. |

The cutoffs are calibrated with human relevance judgments on the #499
development set. Recalibrate when the reranker model version changes.

### Test capture fields

These two fields let consented test captures replay turns and retain scores
for threshold recalibration. The BFF removes them before replying to the
browser.

| Field | Contents |
|---|---|
| `plan` | The validated plan behind the reply, with relative times converted to dates. On success, applying it to the request state produces the response state. If retrieval fails after application, the reply still includes it and keeps the original state. For conflicting formats it reports the plan that could not be applied. When the model chooses rejection or clarification, it reports that decision. The value is `null` when rules end the turn or it fails before a model proposal, rules turn the model's plan into a clarification, or an error prevents application. Examples of rule-driven clarification include refining without a topic, a relative date that cannot be resolved or conflicts with an explicit date, and no remaining topic after lunar text is removed. The capture records these plans as unavailable. An `ok` turn always has a new-search or refinement plan. When rules adjust a model plan, return the adjusted version. Examples include clearing time after “不限時間” (no time limit), removing an excluded place from the topic, and changing an explicit requirement for all formats to `all`. `topic_zh` is the translation described above and is used only for retrieval and ranking in that turn. It does not enter state. In older captures, a missing `topic_zh` is treated as `null`. |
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

`POST /v1/overview` uses one to three sentences to describe what the
relevant datasets from a search turn contain. Every sentence cites its
sources. The overview summarizes catalog metadata and does not answer the
underlying question.

In the request below, the query means “Green Island water quality” and
the manifest digest placeholder represents 64 hexadecimal characters.

```json
{"query":"綠島水質","catalog_manifest_sha256":"<64 位 hex>","dataset_ids":["<uuid>","<uuid>"]}
```

The private request also accepts optional `locale`, `submitted_query`,
and `output_language`. Both language fields accept `zh-TW` and `en`. The
BFF can pass the interface locale and the original wording of a resolved
follow-up as `submitted_query`. Without an explicit `output_language`, the
API selects English for an English interface or a request that passes the
same language test used for catalog replies. Otherwise it uses the supplied
locale when present. The request language check uses `submitted_query` when
available and falls back to `query`.

- `dataset_ids` contains the first `relevant_count` cards, up to five
  without duplicates, in card order. The API reads metadata only from
  its own verified catalog. The caller cannot provide titles or
  descriptions. A malformed request returns 422. If the manifest does
  not match or a dataset is missing from the catalog, return `unavailable`
  without calling the model.
- The output schema requires at least one sentence because the requested
  datasets have already qualified as relevant.
- If fewer than three sentences remain after validation, the API can add
  fallback sentences in candidate order from datasets that have no citation
  yet. Use the original catalog title and known formats, and validate them
  under the same rules as model sentences. Titles may include text, spaces,
  and limited punctuation such as hyphens, parentheses, commas, colons,
  periods, and quotation marks. Skip fallbacks with no known formats,
  titles that appear to contain contact details or credentials, or a failed
  validation.
- Treat model output as untrusted. Each sentence must cite one to three
  input datasets. Drop a sentence with a newline, URL, Markdown, HTML, or
  a numbered label like “資料集 N” (Dataset N). Strip model-added citation
  markers such as `[1]` and `(1)`. Discard the whole sentence if a number
  does not occur in its cited metadata. Match multi-character Chinese
  numerals by value in both the sentence and metadata, as in “一九七七”
  (1977) and “四十八” (48). Han characters outside the 5,401 common Big5
  characters, including rare characters and simplified characters not in
  Big5, must also occur in the cited metadata. This catches title
  characters replaced with similar-looking rare characters.
- Return the validated text in `text` and render it verbatim. Sentences
  are limited to 400 characters, including spaces and title quotes. The
  Traditional Chinese prompt asks for under 80 characters, and the English
  prompt for at most 200. English prose may include verbatim quoted
  excerpts from cited dataset titles. Citation
  numbers come only from `sources`. After model citation markers are
  removed, preserve the width of fullwidth punctuation, such as `，`
  (fullwidth comma), and normalize other characters to NFKC. For example,
  `ＣＳＶ` becomes `CSV`, and `④` becomes `4`. Validation reads the same
  text and treats fullwidth punctuation as its narrow equivalent, so
  fullwidth URLs and numbers are checked too. Discard sentences with
  remaining citation-like markers such as `⑵` becoming `(2)`, control or
  format characters such as bidi overrides or zero-width characters, or
  NFKC changes beyond punctuation width. This prevents unvalidated text
  or numbers from appearing in the overview.
- Ground each sentence in the cited input metadata, which includes titles,
  organizations, descriptions, coverage, years in filenames, formats, tags,
  resource names, column names, and excerpts. Before matching, remove numbers (including
  Chinese numerals), format names, and units such as “公里” (kilometers)
  and “毫米” (millimeters). Also remove descriptive wording, for example
  “的” (of or possessive marker), “與” (and), “提供” (provides), “涵蓋”
  (covers), “記錄” (records), and field terms such as “資訊” (information),
  “項目” (items), “日期” (date), “地點” (location), and “數值” (numeric value).
  For the remaining units, Unicode words must occur in metadata and Han
  characters must form adjacent two-character fragments found in the
  metadata. Discard a sentence if less than 80% of its units are supported
  or if four or more consecutive units are unsupported. The check is
  deterministic, case-insensitive, treats “台” and “臺” as equivalent forms
  of the same character (*tái*), and ignores the English plural suffix
  `s`. A sentence with no content units still has to pass the other checks.
  Literal matching may reject paraphrases and translations. For example,
  “溶解氧” (dissolved oxygen) can fail if the metadata only contains
  `dissolvedOxygen`. Inaccurate statements in metadata can pass, and a
  long sentence can retain one or two unsupported terms. English prose
  still needs supporting metadata even when a cited title is quoted verbatim.
- Drop sentences addressed to the reader or model. Examples of rejected
  wording are “你” (you), “您” (you, polite), “請” (please), “忽略” (ignore),
  “無視” (disregard), “務必” (be sure to), and `you`, `your`, `please`,
  `ignore`, or `disregard`. Exceptions include “申請” (apply), “邀請”
  (invite), “聲請” (petition), “聘請” (hire), “請求” (request), “請願”
  (petition), and “請假” (request leave). Metadata sentences with the same
  addressed wording provide no evidence for their terms or numbers.
  Split them at periods, question marks, exclamation marks, semicolons,
  or newlines.
- A known format named in the sentence must occur in the format list of
  at least one cited dataset. Matching includes extensions and fixed
  aliases and ignores case and character width. Examples include JPG and
  JPEG, CSV and “逗號分隔值” (comma-separated values), PDF and “可攜式文件格式”
  (Portable Document Format), and URL and “網址” (web address). CKAN format
  labels may include generic words such as “檔案” (file) or `file`. A
  parenthetical qualifier must be a single known encoding or an explicit
  container format. `csv (utf-8)` supports CSV and `Shapefile (ZIP)` supports
  the outer ZIP. Labels with negation or conversion notes such as
  `CSV (not supported)` or `CSV (converted to Parquet)` provide no format
  evidence. URL or “網址” (web address) requires format evidence when used
  as a format name, as in “網址格式” (URL format), “CSV、網址” (CSV and URL),
  or an explicit denial of that format. In “可由網址下載” (download from a
  URL), the URL wording follows ordinary content checks.
- Drop a sentence when the same clause contains a format name or “格式”
  (format) and exclusivity or negation such as “只” (only), “僅” (only),
  “唯一” (sole), “沒有” (does not have), “不含” (excludes), “不提供” (does not
  provide), or `only`, `no`, `not`, or `without`. Split clauses on commas,
  semicolons, or sentence-ending punctuation. “無” (no) counts only before a
  format name, alphanumeric characters, “其他” (other), “任何” (any), “格式”
  (format), or “法” (way, as in cannot). Terms such as “無人機” (drone)
  and “無脊椎” (invertebrate) are unaffected.
- Metadata start and end dates do not establish annual observations or
  ongoing updates. Drop explicit claims such as “至今” (through today),
  “迄今” (to date), “持續” (ongoing), “每年” (every year), “連續觀測”
  (continuous observations), `ongoing`, `continuous`, or `annually`.
  Open-ended starts such as “自 X 年起” (starting in year X),
  “X 年以來” (since year X), or “since X” require readable start and end
  coverage in every citation. From the first coverage year, the filename
  years must show no visible gaps or years beyond the end of coverage.
  The prompt treats `coverage.end` of `null` as an unrecorded end date.
- Each input also includes `file_years`, up to 12 resource filename years
  in ascending order. See [data freshness](development/DATA_FRESHNESS.md#%E8%BA%AB%E5%88%86%E8%88%87%E5%88%86%E9%A1%9E).
  A bounded Gregorian range must be supported by one citation, using
  coverage endpoints or an explicit range in that dataset's title or
  description. Check each endpoint at the claimed year, month, or day
  precision. For example, day-level coverage can support July 2020 through
  June 2021. Year-level coverage cannot support those months. A claim
  limited to years can also use filenames that cover every year in the
  range. An explicit coverage range can be restated even when filenames
  have gaps or represent report publication years. With only scattered
  years such as 2007, 2008, 2023, 2024, and 2025, a sentence can describe
  files for 2007–2008 and 2023–2025. A single range of 2007–2025 fails.
  Range detection recognizes CE years 1800–2199, common numeric separators,
  and Chinese year, month, and day expressions such as
  “2023 年 3 月 20 日至 26 日” (March 20–26, 2023). Other numbers and terms
  still require literal grounding.
- Check the endpoint precision and source of each range first. A range
  supported by declared coverage or an explicit title or description
  range passes the filename-year check directly. Other years can pass
  through explicit numbers in declared coverage, titles (including ROC
  years already converted by the catalog), descriptions, or excerpts.
  Years supported only by filenames are allowed only in clauses about
  files or filenames. When checking other year claims, ignore resource
  names and clauses about files. The filename-year check interprets
  “2025Q1” as 2025.
- Discard sentences that draw comparative conclusions, such as “比較好”
  (better), “優於” (outperforms), or “better than”, or report a numeric
  statistic such as “平均雨量為 2500 毫米” (average rainfall is 2500 mm),
  even when the number occurs in a citation. For a numeric, comparison,
  or calculation `query`, discard all numbers other than dates.
- Response `status` is `ok` with at least one sentence in `sentences`,
  `none` when no sentence passes (HTTP 200), or `unavailable` on model
  failure, timeout, or missing requested datasets (HTTP 503).
  `sentences[].sources` contains sorted, unique 1-based positions in
  `dataset_ids`.
- Search and overview share one local model and use separate admission
  slots. An overview cannot cause the next search to return 429. Both
  queue at the model server. The overview deadline is 30 seconds.

### Test-site overview validation counts

On the test site, set `api_deployment` to the active API Deployment
(`conversation-api` or `conversation-api-<slot>`) and `SITE_NAMESPACE` to the
namespace of the site. Test one query at a time. Set `start_utc` to the UTC
time immediately before the overview request, in RFC 3339 format. Read the
server log right after the reply.

```sh
kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$api_deployment" \
  --container conversation-api --since-time "$start_utc" \
  | sed -n 's/^[^{]*\({"event":"overview_validation",.*\)$/\1/p'
```

Each completed validation of a model draft emits one INFO event.
`input_sentences` counts model array items and `kept_sentences` counts draft
sentences that passed. Subtract the latter from the former for the removed
count. `removed_by_reason` counts the first rejection reason per sentence
and reports only nonzero counts. An empty overview with status `none` still
emits an event. A missing model response or one that cannot be parsed as a
valid array produces no count event. The public response format stays the
same.

If the overview has room, the service adds up to two fallback sentences
in the selected language from uncited datasets in candidate order after
the model sentences. It reads explicit catalog language tags only when
it can add a fallback, recognizes full language codes, and validates the
sentence with its localized language label. If the dataset language is
absent, unknown, or unreadable, it uses “資料集” (dataset) in zh-TW or
“Dataset” in English. [Voluntary search captures](development/SEARCH_TRACES.md)
retain sentence decisions, fallback sources, and final citations.

| Code | Reason |
| --- | --- |
| `sentence_limit` | Candidate exceeds the three-sentence limit. |
| `invalid_sentence` | Invalid item structure, text type, or citations. |
| `unsafe_normalization` | Normalization changes validated content, or citation-like markers or hidden characters remain. |
| `invalid_text` | Invalid length, sentence ending, plain-text format, or numbered dataset label. |
| `addressed_text` | Addresses the reader or model. |
| `answers_request` | Answers the question, makes a comparison, or gives a disallowed numeric value. |
| `unsupported_time` | Lacks the required evidence for dates, continuity, or filename years. |
| `unsupported_number` | Lacks evidence for a general numeric value. |
| `unsupported_character` | Lacks evidence for a rare character. |
| `unsupported_format` | Lacks format evidence, or uses exclusive or negative format wording. |
| `unsupported_content` | Too little literal support or too long a run of unsupported content. |

Events contain only fixed names, reason codes, and counts. They omit
sentences, queries, card data, citations, and identifiers. If several
events fall in the window, repeat the test while no other overviews run.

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
