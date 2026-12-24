# Code map

Use this map to follow a search from the browser to the returned dataset cards
and AI overview, then trace the catalog that supplies their data. The
[architecture guide](../guide/architecture.md#what-happens-when-someone-searches)
shows the full request flow. If you are new to Django and DRF, start with
[reading the code](../guide/reading-the-code.md), which maps FastAPI ideas onto
this codebase.

## Browser

| Source | What to look for |
| --- | --- |
| [web/src/main.tsx](../../web/src/main.tsx) | The React search form and result view. |
| [web/src/search/session.ts](../../web/src/search/session.ts) | The session hook that submits turns and requests overviews for eligible results. |
| [web/src/api/turn.ts](../../web/src/api/turn.ts) | Turn submission, retry, and reconciliation against the browser API contract. |

## Gateway

| Source | What to look for |
| --- | --- |
| [deploy/k3s/chart/workloads.yaml](../../deploy/k3s/chart/workloads.yaml) | The k3s workloads for the office origin, edge Nginx, Anubis, APISIX, and website gateway. |
| [src/depositarai/operations/deployment/chart_assets.py](../../src/depositarai/operations/deployment/chart_assets.py) | Configuration rendering for the office entry and the website gateway that forwards API requests to the BFF. |
| [deploy/config/public-entry/antibot/nginx.conf.template](../../deploy/config/public-entry/antibot/nginx.conf.template) | The edge routes for browser challenges and requests forwarded to APISIX. |

See [public entry and quotas](PUBLIC_ACCESS.md).

## Backend for frontend

| Source | What to look for |
| --- | --- |
| [src/depositarai/website_backend/app.py](../../src/depositarai/website_backend/app.py) | Django views for browser sessions, turns, and overviews. |
| [src/depositarai/website_backend/turn.py](../../src/depositarai/website_backend/turn.py) | Turn admission and session commits. The saved search supplies the separate overview request. |
| [src/depositarai/website_backend/redis_sessions.py](../../src/depositarai/website_backend/redis_sessions.py) | Versioned session storage. |
| [src/depositarai/website_backend/upstream.py](../../src/depositarai/website_backend/upstream.py) | Private Conversation API client and response validation. |

See the [browser HTTP contract](../SEARCH_WEBSITE.md#browser-http-contract).

## Conversation engine

| Source | What to look for |
| --- | --- |
| [src/depositarai/api/conversation/app.py](../../src/depositarai/api/conversation/app.py) | The private turn and overview endpoints and their admission limits. |
| [src/depositarai/api/conversation/engine.py](../../src/depositarai/api/conversation/engine.py) | `ConversationEngine` coordinates scope, direct edits, the planner's roles, and the reply. |
| [src/depositarai/api/conversation/second_opinion.py](../../src/depositarai/api/conversation/second_opinion.py) | The question to the planner model about every typed message: is it a request for data, and does the writer need help? |
| [src/depositarai/api/conversation/file_quotes.py](../../src/depositarai/api/conversation/file_quotes.py) | Quotes from the files of the shown datasets: choosing the passages, asking the model for their numbers, and the reply. |
| [src/depositarai/api/conversation/commit.py](../../src/depositarai/api/conversation/commit.py) | Committed search conditions and the retrieval request. |
| [src/depositarai/api/conversation/changes.py](../../src/depositarai/api/conversation/changes.py) | Which conditions a message added, removed and kept. |
| [src/depositarai/api/conversation/execute/search.py](../../src/depositarai/api/conversation/execute/search.py) | Execution of a committed search through retrieval. |
| [src/depositarai/api/conversation/wire/types.py](../../src/depositarai/api/conversation/wire/types.py) | Saved search state and incoming turn requests. |
| [src/depositarai/api/conversation/wire/planner_models.py](../../src/depositarai/api/conversation/wire/planner_models.py) | The executed edits of a turn, which traces replay. |
| [src/depositarai/api/conversation/wire/file_edits.py](../../src/depositarai/api/conversation/wire/file_edits.py) | Typed file condition edits and their application to saved state. |
| [src/depositarai/api/conversation/file_grounding.py](../../src/depositarai/api/conversation/file_grounding.py) | Literal format and extension evidence, and file wording. |
| [src/depositarai/api/conversation/wire/catalog_edits.py](../../src/depositarai/api/conversation/wire/catalog_edits.py) | Exact catalog field edits shared by structured requests and plans. |
| [src/depositarai/catalog/choices.py](../../src/depositarai/catalog/choices.py) | The conditions that pick from the values of one catalog field: publisher, data type, and language. |
| [src/depositarai/api/conversation/wire/condition_edits.py](../../src/depositarai/api/conversation/wire/condition_edits.py) | Structured condition edit requests, validation, and application. |
| [src/depositarai/api/conversation/wire/turn_replies.py](../../src/depositarai/api/conversation/wire/turn_replies.py) | API and browser turn replies, including version resources. |
| [src/depositarai/api/conversation/wire/public_replies.py](../../src/depositarai/api/conversation/wire/public_replies.py) | Overview requests, replies, and citation limits, plus conversation notices. |
| [src/depositarai/api/conversation/dates/calendar.py](../../src/depositarai/api/conversation/dates/calendar.py) | The date of a text, and the notice for a converted or reordered period. |
| [src/depositarai/api/conversation/dates/calendar_eras.py](../../src/depositarai/api/conversation/dates/calendar_eras.py) | Year numerals, era tables, and Gregorian conversion. |
| [src/depositarai/api/conversation/dates/civil_dates.py](../../src/depositarai/api/conversation/dates/civil_dates.py) | Civil date parsing, scope, and period endpoints, plus literal lunar wording. |
| [src/depositarai/api/conversation/dates/calendar_ranges.py](../../src/depositarai/api/conversation/dates/calendar_ranges.py) | Month and season operand matching, range exclusions, and interval combination. |
| [src/depositarai/api/conversation/dates/calendar_masking.py](../../src/depositarai/api/conversation/dates/calendar_masking.py) | Offset-preserving title and quantity masking. |
| [src/depositarai/api/conversation/dates/calendar_cache.py](../../src/depositarai/api/conversation/dates/calendar_cache.py) | Lifecycle of the per-turn parser cache. |

The `turn` package reads the conditions of each message, asks the planner for
their roles, and applies them.

| Source | What to look for |
| --- | --- |
| [src/depositarai/api/conversation/turn/mentions.py](../../src/depositarai/api/conversation/turn/mentions.py) | `read_mentions` finds each written condition and its stored value. |
| [src/depositarai/api/conversation/turn/operands.py](../../src/depositarai/api/conversation/turn/operands.py) | Written dates, formats and suffixes with their stored values. |
| [src/depositarai/api/conversation/turn/time_cues.py](../../src/depositarai/api/conversation/turn/time_cues.py) | Open bounds, ranges and other wording around a period. |
| [src/depositarai/api/conversation/turn/file_polarity.py](../../src/depositarai/api/conversation/turn/file_polarity.py) | Whether the wording wants, excludes or drops a format. |
| [src/depositarai/api/conversation/turn/wording.py](../../src/depositarai/api/conversation/turn/wording.py) | Condition wording that the shared readers do not cover. |
| [src/depositarai/api/conversation/turn/roles.py](../../src/depositarai/api/conversation/turn/roles.py) | The turn kinds, and the roles that one mention may take. |
| [src/depositarai/api/conversation/turn/ask.py](../../src/depositarai/api/conversation/turn/ask.py) | The prompt, the constrained reply, and its reader. |
| [src/depositarai/api/conversation/turn/apply.py](../../src/depositarai/api/conversation/turn/apply.py) | `apply_roles` commits roles and names every unused condition. |
| [src/depositarai/operations/evaluation/turn_roles.py](../../src/depositarai/operations/evaluation/turn_roles.py) | Replay of recorded turns through this path, with rotated enums. |

See [How a message becomes search conditions](CONVERSATION_PLANNING.md).

### Conversation tests

| Behavior | Test modules |
| --- | --- |
| When a refusal is overruled, and when the site shows where to get help | [Second opinion](../../tests/api/conversation/test_second_opinion.py) |
| Quotes from the files of the shown datasets | [File quotes](../../tests/api/conversation/test_file_quotes.py) |
| Planner cues, worker output and time budgets | [Cues](../../tests/api/conversation/test_conversation_cues.py), [planner](../../tests/api/conversation/test_conversation_planner.py) |
| Condition validation and literal evidence | [Condition edits](../../tests/api/conversation/test_conversation_condition_edits.py), [file grounding](../../tests/api/conversation/test_conversation_file_grounding.py), [places](../../tests/api/conversation/test_conversation_places.py) |
| Calendar parsing, follow-ups and committed coverage | [Calendar text](../../tests/api/conversation/test_conversation_calendar_text.py), [time](../../tests/api/conversation/test_conversation_time.py) |
| The conditions that a reply names | [Changes](../../tests/api/conversation/test_changes.py) |
| Mentions, roles and their application | [Mentions](../../tests/api/conversation/turn/test_mentions.py), [roles](../../tests/api/conversation/turn/test_apply.py) |
| Search topics, catalog fields and session translation | [Catalog](../../tests/api/conversation/test_conversation_catalog.py), [translation](../../tests/api/conversation/test_conversation_translation.py) |
| HTTP admission, public turn replies and overview handoff | [HTTP endpoints](../../tests/api/conversation/test_conversation_http_endpoints.py), [turn replies](../../tests/api/conversation/test_conversation_turn_replies.py), [overview handoff](../../tests/api/conversation/test_conversation_overview_handoff.py) |
| Shared HTTP setup | [Test support](../../tests/support/conversation_http.py) |

## Retrieval

| Source | What to look for |
| --- | --- |
| [src/depositarai/api/retrieval/engine.py](../../src/depositarai/api/retrieval/engine.py) | `RetrievalEngine.search` coordinates candidate retrieval, ranking, and result cards. |
| [src/depositarai/api/retrieval/query.py](../../src/depositarai/api/retrieval/query.py) | The OpenSearch queries and condition filters shared by keyword and vector recall. |
| [src/depositarai/api/retrieval/pipeline.py](../../src/depositarai/api/retrieval/pipeline.py) | The keyword and vector recall branches and their reciprocal rank fusion. |

## Reranking

| Source | What to look for |
| --- | --- |
| [src/depositarai/api/retrieval/engine.py](../../src/depositarai/api/retrieval/engine.py) | `rerank_candidates` groups candidates, combines reranker results, and retains fallback ordering when needed. |
| [src/depositarai/reranker/server.py](../../src/depositarai/reranker/server.py) | The reranker HTTP handler and inference admission. |
| [src/depositarai/reranker/model.py](../../src/depositarai/reranker/model.py) | The model that scores candidate passages. |

## AI overview

| Source | What to look for |
| --- | --- |
| [src/depositarai/api/conversation/overview/ask.py](../../src/depositarai/api/conversation/overview/ask.py) | `generate` asks the answer model which datasets fit and what they hold. |
| [src/depositarai/api/conversation/overview/evidence.py](../../src/depositarai/api/conversation/overview/evidence.py) | The catalog records of the returned cards. |
| [src/depositarai/api/conversation/overview/sentences.py](../../src/depositarai/api/conversation/overview/sentences.py) | The check of each explanation, and the sentence written with catalog facts. |
| [src/depositarai/api/conversation/overview/reply.py](../../src/depositarai/api/conversation/overview/reply.py) | Overview admission and reply assembly. |

See the [AI overview API](../API.md#ai-overview).

## Catalog build

| Source | What to look for |
| --- | --- |
| [src/depositarai/operations/metadata_sync/source.py](../../src/depositarai/operations/metadata_sync/source.py) | Paged CKAN metadata fetch and reconciliation. |
| [src/depositarai/operations/metadata_sync/options.py](../../src/depositarai/operations/metadata_sync/options.py) | Checks of the sync options, before anything is written. |
| [src/depositarai/operations/metadata_sync/sync.py](../../src/depositarai/operations/metadata_sync/sync.py) | Snapshot staging, bundle construction, and change detection. |
| [src/depositarai/catalog/build/builder.py](../../src/depositarai/catalog/build/builder.py) | Normalized catalog records, searchable documents, and the bundle manifest. |
| [src/depositarai/operations/catalog/vectors.py](../../src/depositarai/operations/catalog/vectors.py) | Index build and acceptance checks for the completed, write-blocked index. |
| [src/depositarai/operations/catalog/writer.py](../../src/depositarai/operations/catalog/writer.py) | OpenSearch bulk writes, embedding generation, and verified vector reuse. |

A bundle can also have [summaries of CSV and PDF files](RESOURCE_PROFILES.md).

## Catalog refresh

| Source | What to look for |
| --- | --- |
| [deploy/systemd/depositarai-k3s-refresh.timer](../../deploy/systemd/depositarai-k3s-refresh.timer) | The daily k3s refresh schedule. |
| [src/depositarai/operations/deployment/refresh/run.py](../../src/depositarai/operations/deployment/refresh/run.py) | `prepare` checks sync changes and verifies a candidate. `promote` switches the serving Service in the quiet window and restores the previous route on failure. |
| [scripts/operations/heartbeat.py](../../scripts/operations/heartbeat.py) | The two outside checks: the website and the nightly refresh. |

See the [k3s refresh runbook](../guide/operations/nightly-refresh.md).

## Suggested reading order

1. Trace a submission from [Browser](#browser) through [Gateway](#gateway) to
   [Backend for frontend](#backend-for-frontend).
2. Follow a turn in [Conversation engine](#conversation-engine) from its
   private HTTP entry to the committed search conditions.
3. Follow those conditions into [Retrieval](#retrieval) and [Reranking](#reranking)
   to see how the cards are ordered.
4. Follow a returned card into [AI overview](#ai-overview) to see how evidence
   becomes a cited sentence.
5. Follow source metadata into [Catalog build](#catalog-build) and
   [Catalog refresh](#catalog-refresh) to see how a new index starts serving.

For local setup and checks, see the [development guide](../guide/development.md).
