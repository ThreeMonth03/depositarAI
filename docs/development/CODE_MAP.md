# Code map

Use this map to follow a search from the browser to the returned dataset cards
and AI overview, then trace the catalog that supplies their data. The
[architecture guide](../guide/architecture.md#what-happens-when-someone-searches)
shows the full request flow. If you are new to Django and DRF, start with
[reading the code](../guide/reading-the-code.md), which maps FastAPI ideas onto
this codebase.

The [planned Python package rename](https://github.com/ThreeMonth03/depositarAI/issues/838)
will move `search/` to `src/depositarai/` in one pass alongside a catalog recipe
change. See the [catalog recipe work](https://github.com/ThreeMonth03/depositarAI/issues/740).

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
| [search/operations/deployment/k3s_assets.py](../../search/operations/deployment/k3s_assets.py) | Configuration rendering for the office entry and the website gateway that forwards API requests to the BFF. |
| [deploy/config/public-entry/antibot/nginx.conf.template](../../deploy/config/public-entry/antibot/nginx.conf.template) | The edge routes for browser challenges and requests forwarded to APISIX. |

See [public entry and quotas](PUBLIC_ACCESS.md).

## Backend for frontend

| Source | What to look for |
| --- | --- |
| [search/web/app.py](../../search/web/app.py) | Django views for browser sessions, turns, and overviews. |
| [search/web/turn.py](../../search/web/turn.py) | Turn admission and session commits. The saved search supplies the separate overview request. |
| [search/web/redis_sessions.py](../../search/web/redis_sessions.py) | Versioned session storage. |
| [search/web/previous_results.py](../../search/web/previous_results.py) | What the next turn needs to know about the displayed results. |
| [search/web/upstream.py](../../search/web/upstream.py) | Private Conversation API client and response validation. |

See the [browser HTTP contract](../SEARCH_WEBSITE.md#browser-http-contract).

## Conversation engine

| Source | What to look for |
| --- | --- |
| [search/api/conversation/app.py](../../search/api/conversation/app.py) | The private turn and overview endpoints and their admission limits. |
| [search/api/conversation/engine.py](../../search/api/conversation/engine.py) | `ConversationEngine` coordinates scope, direct edits, the planner's roles, and the reply. |
| [search/api/conversation/second_opinion.py](../../search/api/conversation/second_opinion.py) | The question to the planner model before a message is refused. |
| [search/api/conversation/commit.py](../../search/api/conversation/commit.py) | Committed search conditions and the retrieval request. |
| [search/api/conversation/execute/search.py](../../search/api/conversation/execute/search.py) | Execution of a committed search through retrieval. |
| [search/api/conversation/wire_types.py](../../search/api/conversation/wire_types.py) | Saved search state and incoming turn requests. |
| [search/api/conversation/planner_models.py](../../search/api/conversation/planner_models.py) | The executed edits of a turn, which traces replay. |
| [search/api/conversation/file_edits.py](../../search/api/conversation/file_edits.py) | Typed file condition edits and their application to saved state. |
| [search/api/conversation/file_grounding.py](../../search/api/conversation/file_grounding.py) | Literal format and extension evidence, and file wording. |
| [search/api/conversation/catalog_edits.py](../../search/api/conversation/catalog_edits.py) | Exact catalog field edits shared by structured requests and plans. |
| [search/api/conversation/condition_edits.py](../../search/api/conversation/condition_edits.py) | Structured condition edit requests, validation, and application. |
| [search/api/conversation/turn_replies.py](../../search/api/conversation/turn_replies.py) | API and browser turn replies, including version resources. |
| [search/api/conversation/public_replies.py](../../search/api/conversation/public_replies.py) | Overview requests, replies, and citation limits, plus conversation notices. |
| [search/api/conversation/calendar.py](../../search/api/conversation/calendar.py) | The date of a text, and the notice for a converted or reordered period. |
| [search/api/conversation/calendar_eras.py](../../search/api/conversation/calendar_eras.py) | Year numerals, era tables, and Gregorian conversion. |
| [search/api/conversation/civil_dates.py](../../search/api/conversation/civil_dates.py) | Civil date parsing, scope, and period endpoints, plus literal lunar wording. |
| [search/api/conversation/calendar_ranges.py](../../search/api/conversation/calendar_ranges.py) | Month and season operand matching, range exclusions, and interval combination. |
| [search/api/conversation/calendar_masking.py](../../search/api/conversation/calendar_masking.py) | Offset-preserving title and quantity masking. |
| [search/api/conversation/calendar_cache.py](../../search/api/conversation/calendar_cache.py) | Lifecycle of the per-turn parser cache. |

The `turn` package reads the conditions of each message, asks the planner for
their roles, and applies them.

| Source | What to look for |
| --- | --- |
| [search/api/conversation/turn/mentions.py](../../search/api/conversation/turn/mentions.py) | `read_mentions` finds each written condition and its stored value. |
| [search/api/conversation/turn/operands.py](../../search/api/conversation/turn/operands.py) | Written dates, formats and suffixes with their stored values. |
| [search/api/conversation/turn/time_cues.py](../../search/api/conversation/turn/time_cues.py) | Open bounds, ranges and other wording around a period. |
| [search/api/conversation/turn/file_polarity.py](../../search/api/conversation/turn/file_polarity.py) | Whether the wording wants, excludes or drops a format. |
| [search/api/conversation/turn/wording.py](../../search/api/conversation/turn/wording.py) | Condition wording that the shared readers do not cover. |
| [search/api/conversation/turn/roles.py](../../search/api/conversation/turn/roles.py) | The turn kinds, and the roles that one mention may take. |
| [search/api/conversation/turn/ask.py](../../search/api/conversation/turn/ask.py) | The prompt, the constrained reply, and its reader. |
| [search/api/conversation/turn/apply.py](../../search/api/conversation/turn/apply.py) | `apply_roles` commits roles and names every unused condition. |
| [search/operations/evaluation/turn_roles.py](../../search/operations/evaluation/turn_roles.py) | Replay of recorded turns through this path, with rotated enums. |

See [conversation planning](CONVERSATION_PLANNING.md).

### Conversation tests

| Behavior | Test modules |
| --- | --- |
| When a refusal is overruled | [Second opinion](../../tests/api/conversation/test_second_opinion.py) |
| Planner cues, worker output and time budgets | [Cues](../../tests/api/conversation/test_conversation_cues.py), [planner](../../tests/api/conversation/test_conversation_planner.py) |
| Condition validation and literal evidence | [Condition edits](../../tests/api/conversation/test_conversation_condition_edits.py), [file grounding](../../tests/api/conversation/test_conversation_file_grounding.py), [places](../../tests/api/conversation/test_conversation_places.py) |
| Calendar parsing, follow-ups and committed coverage | [Calendar text](../../tests/api/conversation/test_conversation_calendar_text.py), [time](../../tests/api/conversation/test_conversation_time.py) |
| Mentions, roles and their application | [Mentions](../../tests/api/conversation/turn/test_mentions.py), [roles](../../tests/api/conversation/turn/test_apply.py) |
| Search topics, catalog fields and session translation | [Catalog](../../tests/api/conversation/test_conversation_catalog.py), [translation](../../tests/api/conversation/test_conversation_translation.py) |
| HTTP admission, public turn replies and overview handoff | [HTTP endpoints](../../tests/api/conversation/test_conversation_http_endpoints.py), [turn replies](../../tests/api/conversation/test_conversation_turn_replies.py), [overview handoff](../../tests/api/conversation/test_conversation_overview_handoff.py) |
| Shared HTTP setup | [Test support](../../tests/support/conversation_http.py) |

## Retrieval

| Source | What to look for |
| --- | --- |
| [search/api/retrieval/engine.py](../../search/api/retrieval/engine.py) | `RetrievalEngine.search` coordinates candidate retrieval, ranking, and result cards. |
| [search/api/retrieval/query.py](../../search/api/retrieval/query.py) | The OpenSearch queries and condition filters shared by keyword and vector recall. |
| [search/api/retrieval/pipeline.py](../../search/api/retrieval/pipeline.py) | The keyword and vector recall branches and their reciprocal rank fusion. |

## Reranking

| Source | What to look for |
| --- | --- |
| [search/api/retrieval/engine.py](../../search/api/retrieval/engine.py) | `rerank_candidates` groups candidates, combines reranker results, and retains fallback ordering when needed. |
| [search/reranker/server.py](../../search/reranker/server.py) | The reranker HTTP handler and inference admission. |
| [search/reranker/model.py](../../search/reranker/model.py) | The model that scores candidate passages. |

## AI overview

| Source | What to look for |
| --- | --- |
| [search/api/conversation/overview/__init__.py](../../search/api/conversation/overview/__init__.py) | `generate` asks the answer model which datasets fit and what they hold. |
| [search/api/conversation/overview/evidence.py](../../search/api/conversation/overview/evidence.py) | The catalog records of the returned cards. |
| [search/api/conversation/overview/sentences.py](../../search/api/conversation/overview/sentences.py) | The check of each explanation, and the sentence written with catalog facts. |
| [search/api/conversation/overview/reply.py](../../search/api/conversation/overview/reply.py) | Overview admission and reply assembly. |

See the [AI overview API](../API.md#ai-overview).

## Catalog build

| Source | What to look for |
| --- | --- |
| [search/operations/metadata/source.py](../../search/operations/metadata/source.py) | Paged CKAN metadata fetch and reconciliation. |
| [search/operations/metadata/sync.py](../../search/operations/metadata/sync.py) | Snapshot staging, bundle construction, and change detection. |
| [search/catalog/build/builder.py](../../search/catalog/build/builder.py) | Normalized catalog records, searchable documents, and the bundle manifest. |
| [search/operations/catalog/vectors.py](../../search/operations/catalog/vectors.py) | Index build and acceptance checks for the completed, write-blocked index. |
| [search/operations/catalog/writer.py](../../search/operations/catalog/writer.py) | OpenSearch bulk writes, embedding generation, and verified vector reuse. |

See [offline resource profiling](RESOURCE_PROFILES.md) for the file evidence a
bundle can include.

## Catalog refresh

| Source | What to look for |
| --- | --- |
| [deploy/systemd/depositarai-k3s-refresh.timer](../../deploy/systemd/depositarai-k3s-refresh.timer) | The daily k3s refresh schedule. |
| [search/operations/deployment/k3s_refresh.py](../../search/operations/deployment/k3s_refresh.py) | `prepare` checks sync changes and verifies a candidate. `promote` switches the serving Service in the quiet window and restores the previous route on failure. |
| [scripts/operations/heartbeat.py](../../scripts/operations/heartbeat.py) | The two outside checks: the website and the nightly refresh. |

See the [k3s refresh runbook](../guide/operations.md#k3s-refresh-retention).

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
