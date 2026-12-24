# Technical reference

Start with the [handbook](guide/index.md) to use, deploy, or develop depositar AI.
This index links developers and maintainers to configuration details and
component contracts. Each procedure and contract has one primary reference.

## Deployment and data management

| Topic | Reference |
|---|---|
| Copying the metadata without a site | [Copy the metadata with `sync`](development/PRODUCT_LIFECYCLE.md) |
| Docker and website configuration | [Settings](#settings), [deployment directory](../deploy/README.md), [website](SEARCH_WEBSITE.md) |
| Office HTTPS | [VM edge](guide/operations/office-entry.md) |
| What a new catalog takes over from the last one | [Reuse catalog data](development/CATALOG_CACHE.md) |
| How old the data can be, and withdrawn datasets | [How fresh the results are](development/DATA_FRESHNESS.md) |
| Reading CSV and PDF files before a search | [Summaries of CSV and PDF files](development/RESOURCE_PROFILES.md) |
| Building the catalog and recovering from failures | [Nightly refresh](guide/operations/nightly-refresh.md), [build the catalog](guide/operations/install.md#build-the-catalog), [recovery](guide/operations/recovery.md) |
| Model and index storage | [Model storage and recovery](MODEL_STORAGE_AND_RECOVERY.md) |
| Quotas and visitors of the public entry | [Public access](development/PUBLIC_ACCESS.md) |
| Many searches at once, and load tests | [Search capacity](development/SEARCH_CAPACITY.md) |
| The one machine of our own test site: its CPUs, disturbing work, and temporary folders | [Only on our own machine](development/TEST_SITE_MACHINE.md) |

## API and code maintenance

| Topic | Reference |
|---|---|
| Private search HTTP contract | [Conversation API](API.md) |
| From a message to search conditions | [How a message becomes search conditions](development/CONVERSATION_PLANNING.md) |
| Evidence for a file format or a year | [How formats and years are known](development/FORMATS_AND_YEARS.md) |
| Checking replies, and judging a change of the ranking | [Search quality](development/SEARCH_QUALITY.md) |
| Searches that visitors share with us | [Shared searches](development/SEARCH_TRACES.md) |
| Browser sessions and the BFF | [Search website](SEARCH_WEBSITE.md) |
| Code responsibilities and dependency direction | [Search](../src/depositarai/README.md), [API](../src/depositarai/api/README.md), [catalog](../src/depositarai/catalog/README.md), [operations](../src/depositarai/operations/README.md) |
| Search and feedback events | [Event fields and configuration](development/app-events.md) |
| Folders, files at the top level, and places for new files | [Where things are](development/REPOSITORY_LAYOUT.md) |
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
| `inputs.entrySettings`, `gatewaySettings`, `sessionsSettings`, and `cutover.office.settings` | Nothing on a site with an office entry: [the release](guide/operations/release.md#the-steps) writes them. |
| `entryPolicy` | The [quotas of the public entry](development/PUBLIC_ACCESS.md) |
| `refresh.user` | The Kubernetes user of the nightly refresh. The chart gives it its rights. |
| `cutover.publicOrigin`, `cutover.nodeName` | The HTTPS address of the site and the name of its node |
| `cutover.office.*` | Address, port, VM and certificates of the [office entry](guide/operations/office-entry.md) |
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
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations/office-entry.md#show-a-notice) |
| `WEB_TRACE_ROOT`, other `WEB_TRACE_*` | off | [Shared searches](development/SEARCH_TRACES.md) and their limits |

Both programs read their service key from `/run/secrets/api_key`, take
`SOURCE_REVISION` from the chart, and have two switches for
[search events](development/app-events.md).

## Passwords and network rules

Each part of a site has only the passwords that it needs:

| Part | What it has | What for |
|---|---|---|
| Browser | A session token and an Anubis cookie | Shows the website server which session is its own, and passes the check at the entry |
| APISIX | The edge key, the password of the quota Redis, and a secret for the identities of visitors | Marks requests that passed the entry, and counts quotas |
| Website server | The service key, the password of the session Redis, and the edge key | Calls the search API, stores sessions, and checks that the identity of a visitor comes from the entry |
| Search API | The service key, and an OpenSearch account that may only search its own index | Accepts calls only from the website server, and searches the index |
| Nightly refresh | The OpenSearch administrator, the service key, and a Kubernetes account that may create a second search API and change its Service | Builds and checks the new catalog, then moves the searches to it |

[network.yaml](../deploy/k3s/chart/templates/network.yaml) forbids all traffic between the Pods, and
then allows single pairs. Only the website server reaches the search API, and only the search API
reaches the models and OpenSearch. The API also asks for the service key on every route except
`/healthz` and `/metrics`.

A browser reaches only the entry. Through it come the files of the page, `/healthz`,
`/trace-policy.json` and the [routes under `/api/`](SEARCH_WEBSITE.md#browser-http-contract). The
website's Nginx answers `/v1/` with 404.

## The downloaded list of results

A visitor can save the results as CSV or JSON. These fields need an explanation:

| Field | Meaning |
|---|---|
| `rank` | The number on the card |
| `condition_status` | `match` if the dataset surely fits the filters, `unknown` if one of them couldn't be confirmed, and `not_checked` after a plain search |
| `condition_parts`, in CSV `condition_parts_json` | The same for each filter |
| `relevance` | `relevant`, `weak`, or `not_judged` if the reranker gave no scores |
| `temporal_coverage.source`, in CSV `coverage_source` | `metadata`, or `title` if the period comes from the title |
| `metadata.data_version` | The version of the catalog |

In CSV, the first row has the filters and versions (`record_type` is `metadata`), and each dataset
has a row of its own. A cell that a spreadsheet could take for a formula begins with `'`. JSON has
the original values. The list has at most the 20 datasets that the page shows.
