# Technical reference

Start with the [handbook](guide/index.md) to use, deploy, or develop depositar AI.
This index links developers and maintainers to configuration details and
component contracts. Each procedure and contract has one primary reference.
Pages without a mark are in English.

## Deployment and data management

| Topic | Reference |
|---|---|
| Product CLI | [Product lifecycle](development/PRODUCT_LIFECYCLE.md) (中文) |
| Docker and website configuration | [Settings](#settings), [deployment directory](../deploy/README.md), [website](SEARCH_WEBSITE.md) |
| Office HTTPS | [VM edge](guide/operations.md#office-edge-tls) (partly 中文) |
| Model and retrieval services | [Private runtime](development/PRIVATE_RUNTIME.md) (partly 中文) |
| Catalog reuse and metadata comparison | [Catalog cache](development/CATALOG_CACHE.md), [sync and candidate indexing](development/PRODUCT_LIFECYCLE.md#metadata-%E8%88%87%E5%80%99%E9%81%B8%E7%B4%A2%E5%BC%95) (中文) |
| Data freshness, removals, and scheduled checks | [Data freshness and removals](development/DATA_FRESHNESS.md) (中文) |
| Offline CSV and PDF extraction and caching | [Resource profiles](development/RESOURCE_PROFILES.md) (中文) |
| Building the catalog and recovering from failures | [Nightly refresh](guide/operations.md#k3s-refresh-retention) (partly 中文), [build the catalog](guide/operations/install.md#build-the-catalog), [recovery](guide/operations/recovery.md) |
| Model and index storage | [Model storage and recovery](MODEL_STORAGE_AND_RECOVERY.md) |
| Visitor verification and public ingress | [Public access](development/PUBLIC_ACCESS.md) (中文) |
| Search capacity, queuing, and load testing | [Search capacity](development/SEARCH_CAPACITY.md) (中文) |

## API and code maintenance

| Topic | Reference |
|---|---|
| Private search HTTP contract | [Conversation API](API.md) |
| Parsing, validating, and committing conversational search conditions | [Conversation planning](development/CONVERSATION_PLANNING.md) (中文) |
| Search condition regressions and result checks | [Search quality](development/SEARCH_QUALITY.md) (中文) |
| Voluntary test traces and private maintenance | [Search traces](development/SEARCH_TRACES.md) (中文) |
| Browser sessions and the BFF | [Search website](SEARCH_WEBSITE.md) |
| Code responsibilities and dependency direction | [Search](../src/depositarai/README.md), [API](../src/depositarai/api/README.md), [catalog](../src/depositarai/catalog/README.md), [operations](../src/depositarai/operations/README.md) |
| Search and feedback events | [Event fields and configuration](development/app-events.md) (中文) |
| Shared modules and packaging | [Module boundaries](development/MODULE_BOUNDARIES.md) (中文), [repository layout](development/REPOSITORY_LAYOUT.md) (中文) |
| Code and documentation style | [Style guide](../STYLE.md) |
| CI operation and timing diagnosis | [CI scope](guide/development.md#ci-scope) |

## Product behavior and design

| Topic | Reference |
|---|---|
| Interaction and visual design | [Interaction design](SEARCH_WEBSITE_UX.md), [branding](SEARCH_WEBSITE_BRANDING.md) |
| Dates and calendars | [Calendar rules](SEARCH_WEBSITE_CALENDAR.md), [relative time](SEARCH_RELATIVE_TIME.md), [lunar dates in text search](SEARCH_LUNAR_TEXT_SEARCH.md) |

See the relevant contract or architecture page for current trade-offs and
limits. Use Git and pull requests for past implementations, experiments, and
measurements.

## Settings

You set up a site with the values of its [Helm chart](../deploy/k3s/chart/values.yaml).
The comments there explain each switch. The chart turns the values into the
variables of the two programs, so you rarely set a variable yourself.

### Chart values without a default

The chart refuses to render without the ones that the site needs, and names the
missing one. All objects are in the namespace of the site.

| Value | What to give it |
|---|---|
| `placement.dataNodeLabel`, `placement.gpuNodeLabel` | The values of the node labels `depositarai-data` and `depositarai-gpu` |
| `identity.bundle`, `identity.manifest`, `identity.embeddingManifest` | SHA-256 of the catalog bundle, of its manifest and of the embedding model |
| `inputs.modelCache`, `catalogBundle`, `catalogDictionary`, `catalogDownload` | Names of PersistentVolumeClaims. Without `catalogDownload`, visitors can't download the catalog file. |
| `inputs.*Credentials`, `inputs.*TLS` | Names of Secrets. The file names in them are in [workloads.yaml](../deploy/k3s/chart/workloads.yaml). |
| `inputs.catalogSettings`, `queryBinding`, `eligibility`, `notice`, `entryMode` | Names of ConfigMaps |
| `inputs.antibotStore` | Before the first `--pull-only` or release, create a Secret with one key, `antibot-redis-password`, and give its name. The password has 64 lowercase hexadecimal digits, for example from `openssl rand -hex 32`. The release makes its own Secret from it and uses that one from then on. |
| `inputs.entrySettings`, `gatewaySettings`, `sessionsSettings`, and `cutover.office.settings` | Nothing on a site with an office entry: [the release](guide/operations.md#k3s-release-transaction) writes them. |
| `entryPolicy` | The [quotas of the public entry](development/PUBLIC_ACCESS.md) |
| `eligibility.writer`, `notice.writer`, `refresh.capacityReader` | Kubernetes user names of the scheduled jobs |
| `cutover.publicOrigin`, `cutover.nodeName` | The HTTPS address of the site and the name of its node |
| `cutover.office.*` | Address, port, VM and certificates of the [office entry](guide/operations.md#office-edge-tls) |
| `trace.hostPath`, `trace.nodeHostname` | Only if visitors may [share their searches](development/SEARCH_TRACES.md) |

`catalogStaging` is only for [building the index](guide/operations/install.md#build-the-catalog)
on an empty volume.

### Variables of the search API

| Variable | Default | Meaning |
|---|---|---|
| `SEARCH_API_MANIFEST_SHA256` | none, required | SHA-256 of the catalog manifest |
| `SEARCH_API_EMBEDDING_MANIFEST_SHA256` | the digest in the code | SHA-256 of the embedding model that must be running |
| `SEARCH_API_BUNDLE_PATH` | `/catalog` | Folder of the catalog bundle |
| `SEARCH_API_RERANK_ENABLED` | `0`, chart `1` | `1` turns the reranker on |
| `SEARCH_API_RERANK_CANDIDATES` | `10`, chart `20` | How many results the reranker sorts, 1 to 20 |
| `SEARCH_API_TURN_SLOTS` | `1` | Searches at the same time, 1 to 4 (`aiConcurrency.max_inflight_turns`) |
| `SEARCH_API_SCOPE_SLOTS`, `SEARCH_API_ANSWER_SLOTS` | `1` | Calls to each language model at the same time, 1 or 2 (`aiConcurrency`) |

### Variables of the website server

| Variable | Default | Meaning |
|---|---|---|
| `WEB_ORIGIN` | none, required | Address that the browser uses, without path or credentials. Plain HTTP works only for `127.0.0.1`. |
| `WEB_UPSTREAM` | none, required | Address of the search API. It needs HTTPS, except for the `conversation-api` Service in the cluster. |
| `WEB_UPSTREAM_CA_FILE` | system CAs | CA file for an HTTPS `WEB_UPSTREAM` |
| `WEB_NATIVE_PUBLIC_ORIGIN` | none | HTTPS address of the public entry in front of the website |
| `WEB_EDGE_SECRET_FILE` | none | Key that proves that a request came through the public entry. It ties a session to its visitor. |
| `WEB_SESSION_REDIS_HOST`, `WEB_SESSION_REDIS_PASSWORD_FILE` | none | Redis for the sessions. Without it they are in memory and end with the process. |
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations.md#%E4%BA%8B%E5%85%88%E5%85%AC%E5%91%8A%E7%B6%AD%E8%AD%B7%E6%88%96%E6%9C%8D%E5%8B%99%E9%99%8D%E7%B4%9A) |
| `WEB_TRACE_ROOT`, other `WEB_TRACE_*` | off | [Shared searches](development/SEARCH_TRACES.md) and their limits |

Both programs read their service key from `/run/secrets/api_key`, take
`SOURCE_REVISION` from the chart, and have two switches for
[search events](development/app-events.md).
