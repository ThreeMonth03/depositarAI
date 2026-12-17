# Code map

Use this map to find the source that owns each stage of a search request and
the catalog it reads. Start with the reading order at the end if you are new
to the repository. For local setup and check commands, see the
[development guide](../guide/development.md).

## 1. Public entry and abuse protection

On k3s, the office TLS origin hands requests to the edge nginx. The edge uses
Anubis for the browser challenge and forwards allowed requests to APISIX.
APISIX uses Redis-backed quotas for session creation and search turns.
The chart groups the entry containers in one Pod and mounts their rendered
configuration from ConfigMaps. A separate nginx serves the browser assets
and forwards website API calls to the BFF.

| Module path | Responsibility |
| --- | --- |
| [deploy/k3s/chart/workloads.yaml](../../deploy/k3s/chart/workloads.yaml) | Lists the entry containers, ConfigMap mounts, and quota Redis workload. |
| [deploy/k3s/chart/templates/workloads.yaml](../../deploy/k3s/chart/templates/workloads.yaml) | Renders the Pod groups and mounts for the selected release profile. |
| [search/operations/deployment/k3s_assets.py](../../search/operations/deployment/k3s_assets.py) | Renders the private entry, office-origin, and website gateway ConfigMap data. |
| [deploy/config/public-entry/antibot/nginx.conf.template](../../deploy/config/public-entry/antibot/nginx.conf.template) | Defines the edge's challenge and proxy routes. |
| [deploy/config/public-entry/antibot/policy.json](../../deploy/config/public-entry/antibot/policy.json) | Defines the Anubis challenge policy. |
| [search/operations/deployment/public_entry/profile.py](../../search/operations/deployment/public_entry/profile.py) | Renders APISIX routes and attaches admission and quota rules. |
| [search/operations/deployment/public_entry/quota.py](../../search/operations/deployment/public_entry/quota.py) | Renders quota counters, rule selection, and refunds. |

## 2. Website

The React client opens a search session, sends turns, and shows results and
their overview. The Django backend for frontend (BFF) owns the session and
accepts browser requests. It sends turns to the private conversation API and
uses the saved search result to build a separate overview request.

| Module path | Responsibility |
| --- | --- |
| [web/src/main.tsx](../../web/src/main.tsx) | Starts the React app and renders the search page. |
| [web/src/search/session.ts](../../web/src/search/session.ts) | Tracks browser access, session versions, messages, and reset. |
| [web/src/api.ts](../../web/src/api.ts) | Sends browser requests, decodes responses, and classifies errors. |
| [search/web/app.py](../../search/web/app.py) | Defines Django views for browser access, sessions, turns, and overviews. |
| [search/web/turn.py](../../search/web/turn.py) | Commits admitted replies to the session and builds overview requests. |
| [search/web/redis_sessions.py](../../search/web/redis_sessions.py) | Stores versioned session state in Redis. |
| [search/web/upstream.py](../../search/web/upstream.py) | Calls the private API and validates replies before the BFF uses them. |

## 3. Conversation API

A turn enters the private Django API. The engine checks scope, handles direct
edits, and asks the planner for a proposal when needed. It checks the proposed
changes against the request and the prior state before committing search
conditions. Retrieval runs keyword and vector queries in OpenSearch, fuses
their ranks, and can rerank the candidates. The overview is a separate call
that drafts sentences from returned datasets and checks each cited claim
against the selected evidence.

| Module path | Responsibility |
| --- | --- |
| [search/api/conversation/app.py](../../search/api/conversation/app.py) | Exposes private turn and overview views and applies admission limits. |
| [search/api/conversation/engine.py](../../search/api/conversation/engine.py) | Coordinates scope, planning, clarification, and turn execution. |
| [search/scope.py](../../search/scope.py) | Calls the Ollama scope model and validates its classification. |
| [search/api/conversation/worker.py](../../search/api/conversation/worker.py) | Sends the planning prompt and schema to the answer model. |
| [search/api/conversation/propose.py](../../search/api/conversation/propose.py) | Calls the planner, parses proposals, and handles retries. |
| [search/api/conversation/check/evidence.py](../../search/api/conversation/check/evidence.py) | Checks proposed changes against evidence from the turn. |
| [search/api/conversation/commit.py](../../search/api/conversation/commit.py) | Applies checked changes to search state and records condition outcomes. |
| [search/api/conversation/execute/search.py](../../search/api/conversation/execute/search.py) | Converts committed search state into retrieval requests. |
| [search/api/retrieval/index.py](../../search/api/retrieval/index.py) | Loads the catalog's index binding and queries OpenSearch. |
| [search/api/retrieval/pipeline.py](../../search/api/retrieval/pipeline.py) | Runs keyword and vector recall and combines ranks with reciprocal rank fusion. |
| [search/api/retrieval/engine.py](../../search/api/retrieval/engine.py) | Checks result conditions, calls the reranker, and shapes results and facets. |
| [search/api/conversation/overview/__init__.py](../../search/api/conversation/overview/__init__.py) | Selects evidence and coordinates model generation and sentence checks. |
| [search/api/conversation/overview/sentences.py](../../search/api/conversation/overview/sentences.py) | Checks citations and claims about dates, formats, and dataset contents. |
| [search/api/conversation/overview/reply.py](../../search/api/conversation/overview/reply.py) | Fills spare sentence slots from metadata and assembles the reply. |

## 4. Catalog

The metadata sync reads depositar's public CKAN catalog and builds a bundle
from a saved snapshot. Cleaning and enrichment produce search fields such
as file formats, time coverage, and spatial extent. A separate extraction
step prepares file excerpts, which the builder can include in search
documents. The daily k3s refresh carries eligible file profiles forward,
reviews changes, and builds a new index generation. It checks the candidate
API before switching the Service selector and verifies the route after the
switch. If promotion fails, it recovers the previous route.

| Module path | Responsibility |
| --- | --- |
| [search/operations/metadata/source.py](../../search/operations/metadata/source.py) | Fetches and reconciles paged CKAN metadata within a bounded request budget. |
| [search/operations/metadata/sync.py](../../search/operations/metadata/sync.py) | Locks the cache, stages snapshots, builds bundles, and reports changes. |
| [search/catalog/metadata.py](../../search/catalog/metadata.py) | Cleans source fields and derives coverage, extent, and search conditions. |
| [search/operations/documents/extractor.py](../../search/operations/documents/extractor.py) | Runs bounded extraction and validates the extractor output, including file excerpts. |
| [search/operations/documents/enrichment.py](../../search/operations/documents/enrichment.py) | Imports verified profiles for a specific catalog snapshot. |
| [search/catalog/build/builder.py](../../search/catalog/build/builder.py) | Assembles normalized records, search documents, and the bundle manifest. |
| [search/catalog/build/normalize.py](../../search/catalog/build/normalize.py) | Turns normalized metadata and file excerpts into search document text. |
| [search/catalog/embedding.py](../../search/catalog/embedding.py) | Defines the shared embedding model, request, and vector checks. |
| [search/operations/catalog/chunks.py](../../search/operations/catalog/chunks.py) | Splits document text and validates its chunks and vectors. |
| [search/operations/catalog/writer.py](../../search/operations/catalog/writer.py) | Writes keyword fields and vectors to OpenSearch, reusing verified vectors when possible. |
| [search/operations/catalog/vectors.py](../../search/operations/catalog/vectors.py) | Runs the index build and checks the completed, write-blocked index. |
| [deploy/systemd/depositarai-k3s-refresh.timer](../../deploy/systemd/depositarai-k3s-refresh.timer) | Schedules the k3s refresh once a day. |
| [search/operations/deployment/k3s_refresh.py](../../search/operations/deployment/k3s_refresh.py) | Stages the candidate index and API, switches the Service, and recovers failed switches. |

## 5. Models and serving

Ollama serves the scope and answer models. Planning and overview generation use
the answer model. A separate Ollama workload supplies embeddings for vector
queries and the daily catalog writer. The reranker has its own HTTP server.
The chart gives model workloads their service addresses, model mounts, and
runtime settings. The workload template also renders the model Services
and sets Ollama concurrency.

| Module path | Responsibility |
| --- | --- |
| [search/model_policy.py](../../search/model_policy.py) | Pins the planner model and scope model identities. |
| [search/operations/models/preparation.py](../../search/operations/models/preparation.py) | Stages and verifies local Ollama artifacts against their digests. |
| [search/api/shared/model_transport.py](../../search/api/shared/model_transport.py) | Sends bounded Ollama generation requests to the selected service. |
| [search/reranker/server.py](../../search/reranker/server.py) | Serves reranker requests and manages the inference slot. |
| [search/reranker/model.py](../../search/reranker/model.py) | Verifies model files and scores candidate passages. |
| [deploy/k3s/chart/templates/_helpers.tpl](../../deploy/k3s/chart/templates/_helpers.tpl) | Renders containers, model mounts, and runtime settings from workload definitions. |
| [deploy/k3s/chart/templates/network.yaml](../../deploy/k3s/chart/templates/network.yaml) | Limits which workloads can connect to the model services. |

## 6. Operations

The host and office heartbeats run outside the product chart. The notice
command updates the k3s ConfigMap and restarts the web Deployment so
the new Pods copy the notice file at startup. The separate observability chart has
an opt-in k3s profile for log collection, metrics, and dashboards. Start
with the product CLI to find the owner of an operator command.

| Module path | Responsibility |
| --- | --- |
| [scripts/depositarai.py](../../scripts/depositarai.py) | Starts the product CLI. |
| [search/operations/cli.py](../../search/operations/cli.py) | Parses arguments and dispatches to the command's owning module. |
| [search/operations/heartbeat/operator.py](../../search/operations/heartbeat/operator.py) | Manages the host and office heartbeat timers and reports their state. |
| [search/operations/heartbeat/runner.py](../../search/operations/heartbeat/runner.py) | Runs site probes, delivers heartbeat results, and records delivery status. |
| [search/operations/deployment/k3s_notice.py](../../search/operations/deployment/k3s_notice.py) | Shows or updates the notice ConfigMap and rolls the web Deployment after changes. |
| [search/web/site_notice.py](../../search/web/site_notice.py) | Validates the notice file and exposes the active notice to the website. |
| [deploy/k3s/values-observability.yaml](../../deploy/k3s/values-observability.yaml) | Enables the k3s log collection and dashboard profile. |
| [deploy/charts/observability/templates/config.yaml](../../deploy/charts/observability/templates/config.yaml) | Renders collector, storage, metrics, and dashboard configuration. |

Compose-era deployment code is legacy. Its removal is tracked in #710 AC-5.

## 7. Tests and CI

Start with the fast `make test` tier. The Makefile and pytest tier markers give
local runs and CI common entry points. Use the
[development guide](../guide/development.md#check-your-changes) for dependency
setup, the other targets, and their runtime requirements.

| Module path | Responsibility |
| --- | --- |
| [Makefile](../../Makefile) | Defines the fast and extended check targets used by maintainers and CI. |
| [conftest.py](../../conftest.py) | Assigns pytest tiers by path or marker and checks module coverage when asked. |
| [pyproject.toml](../../pyproject.toml) | Registers pytest tiers and suite markers. |
| [.github/workflows/ci.yml](../../.github/workflows/ci.yml) | Runs the targets in CI and sets each job's scope. |

## Suggested reading order

1. [deploy/k3s/chart/workloads.yaml](../../deploy/k3s/chart/workloads.yaml) for
   the service layout and model dependencies.
2. [web/src/main.tsx](../../web/src/main.tsx) for the user-facing search page.
3. [search/web/app.py](../../search/web/app.py) for the browser-to-API boundary.
4. [search/api/conversation/app.py](../../search/api/conversation/app.py) for
   the private turn and overview endpoints.
5. [search/api/conversation/engine.py](../../search/api/conversation/engine.py)
   for the decisions and state changes in a turn.
6. [search/api/retrieval/pipeline.py](../../search/api/retrieval/pipeline.py) for
   how keyword and vector results come together.
7. [search/api/conversation/overview/__init__.py](../../search/api/conversation/overview/__init__.py)
   for how search results become a cited overview.
8. [search/operations/metadata/sync.py](../../search/operations/metadata/sync.py)
   for how source data becomes a catalog candidate.
9. [search/operations/deployment/k3s_refresh.py](../../search/operations/deployment/k3s_refresh.py)
   for how that candidate starts serving requests.
10. [scripts/depositarai.py](../../scripts/depositarai.py) for the operator
    command entry point.
