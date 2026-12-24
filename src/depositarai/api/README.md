# Search API domain

The Django/DRF conversation API is the only search HTTP application. The CPU BFF in
`src/depositarai/website_backend/` owns browser origin, temporary sessions and caller identity;
service-key authentication belongs to this private API.

| Source | Responsibility |
|---|---|
| [conversation/app.py](conversation/app.py) | Private `/v1/turn`, version and readiness endpoints |
| [conversation/](conversation/engine.py) | Reading, planning and committing the conditions of a turn, then the search |
| [conversation/wire/](conversation/wire/types.py) | The requests and replies of a turn. The website's image takes this folder too, so it imports nothing else from the conversation |
| [conversation/dates/](conversation/dates/calendar.py), [conversation/places/](conversation/places/matching.py) | Dates and places that a message names |
| [retrieval/](retrieval/engine.py) | Validated condition-aware retrieval, filtering, candidate ranking and result contracts; an internal library, without a separate HTTP app |
| [retrieval/results.py](retrieval/results.py) | Validated result cards and the bounded `ValidatedSearch` result contract |
| [retrieval/index.py](retrieval/index.py) | Fixed OpenSearch query-only client, embedding requests and sealed index/result validation |
| [retrieval/query.py](retrieval/query.py) | Literal lexical/vector query compilation with shared catalog and condition filters |
| [retrieval/pipeline.py](retrieval/pipeline.py) | Lexical and vector retrieval with the same index conditions, joined by reciprocal rank fusion |
| [shared/schemas.py](shared/schemas.py) | Strict model base used by API contracts |
| [shared/admission.py](shared/admission.py) | Bounded, per-client fair admission queue and immediate slots, without importing an engine |
| [shared/session_cache.py](shared/session_cache.py) | Translations and scores that later turns of a conversation reuse, kept in memory at most until the conversation expires; a browser reset only makes them unreachable |
| [shared/peers.py](shared/peers.py), [shared/model_transport.py](shared/model_transport.py) | Reviewed private peers and role-bound model requests |
| [shared/](shared/config.py) | Runtime settings, service-key middleware, readiness and subprocess worker IO |
| [worker.py](worker.py) | Bounded retrieval, scope-model, reranker and readiness operations |

Scope classification lives in [src/depositarai/scope.py](../scope.py). Shared model pins
and request limits live in [src/depositarai/model_policy.py](../model_policy.py); the
rules of the conditions live in `src/depositarai/conditions/`.

Requests flow from conversation to retrieval and narrow workers. Conditions,
HTTP, JSON and secret-file validation do not import an app factory or operator
controller. Every search uses OpenSearch lexical and vector retrieval, with
time/format conditions applied in the index before candidate limits. RRF
combines the two ranked lists. The configured reranker can then reorder them. The catalog builder handles bulk writes and document embeddings outside
the runtime query path. The shared embedding profile lives in
[catalog/embedding.py](../catalog/embedding.py).

HTTP views use ADRF for asynchronous DRF dispatch and share the Django settings
and ASGI lifecycle in `src/depositarai/http_server/`. The existing Pydantic request/response
contracts remain framework-independent. Neither HTTP service needs a relational
database. The public entrance verifies guests with Anubis.

Import each responsibility directly;
package initializers contain documentation or small static interfaces and do
not load models, read keys or start services.

Use `depositarai.api.shared.schemas.StrictModel`,
`depositarai.api.shared.admission.FairQueue` and `Slots`, `depositarai.transport.http`,
`depositarai.serialization.strict_json` and `depositarai.secrets.read_secret` as their
canonical owners. Retired module paths have no forwarding packages. Catalog
source identity is handled by the [catalog recipe](../../../docs/development/CATALOG_CACHE.md),
not by maintaining another API version.

API behavior and HTTP boundary tests live in [tests/api/](../../../tests/api/).
Import and image-closure checks live in
[tests/deployment/](../../../tests/deployment/); browser tests exercise
Nginx, BFF and API together. The groups in
[dependencies/pyproject.toml](../../../dependencies/pyproject.toml) pin what each image
installs.

The private wire contract is [API.md](../../../docs/API.md). Browser sessions and
website settings are documented in [SEARCH_WEBSITE.md](../../../docs/SEARCH_WEBSITE.md).
Deployment and activation belong to the
[product lifecycle](../../../docs/development/PRODUCT_LIFECYCLE.md).
