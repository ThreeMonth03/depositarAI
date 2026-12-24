# Settings

This page lists what you can set on a site. How to install one is in
[Install the site](guide/operations/install.md), and what the parts do is in the
[handbook](guide/index.md).

You set up a site with the values of its [Helm chart](../deploy/k3s/chart/values.yaml).
The comments there explain each switch. The chart turns the values into the
variables of the two programs, so you rarely set a variable yourself.

## Chart values without a default

The chart refuses to render without the ones that the site needs, and names the
missing one. All objects are in the namespace of the site.

| Value | What to give it |
|---|---|
| `placement.dataNodeLabel`, `placement.gpuNodeLabel` | The values of the node labels `depositarai-data` and `depositarai-gpu` |
| `identity.bundle`, `identity.manifest`, `identity.embeddingManifest` | SHA-256 of the catalog bundle, of its manifest and of the embedding model |
| `inputs.modelCache`, `catalogBundle`, `catalogDictionary`, `catalogDownload` | Names of PersistentVolumeClaims. Without `catalogDownload`, visitors can't download the catalog file. |
| `inputs.*Credentials`, `inputs.*TLS` | Names of Secrets. The file names in them are in [workloads.yaml](../deploy/k3s/chart/workloads.yaml). |
| `inputs.catalogSettings`, `queryBinding`, `eligibility`, `notice`, `entryMode` | Names of ConfigMaps |
| `inputs.entrySettings`, `gatewaySettings`, `sessionsSettings`, and `cutover.office.settings` | Nothing on a site with an office VM: [the release](guide/operations/release.md#the-steps) writes them. |
| `entryPolicy` | The [quotas of the public entry](guide/reference/limits.md#quotas) |
| `refresh.user` | The Kubernetes user of the nightly refresh. The chart gives it its rights. |
| `cutover.publicOrigin`, `cutover.nodeName` | The HTTPS address of the site and the name of its node |
| `cutover.office.*` | The [office VM](development/OUR_SITE.md#set-up-the-listener-on-the-host) |
| `trace.hostPath`, `trace.nodeHostname` | Only if visitors may [share their searches](guide/reference/logs.md#shared-searches) |

`catalogStaging` is only for [building the index](guide/operations/install.md#build-the-catalog)
on an empty volume.

## Variables of the search API

| Variable | Default | Meaning |
|---|---|---|
| `SEARCH_API_MANIFEST_SHA256` | none, required | SHA-256 of the catalog manifest |
| `SEARCH_API_EMBEDDING_MANIFEST_SHA256` | the digest in the code | SHA-256 of the embedding model that must be running |
| `SEARCH_API_BUNDLE_PATH` | `/catalog` | Folder of the catalog bundle |
| `SEARCH_API_RERANK_ENABLED` | `0`, chart `1` | `1` turns the reranker on |
| `SEARCH_API_RERANK_CANDIDATES` | `10`, chart `20` | How many results the reranker sorts, 1 to 20 |
| `SEARCH_API_TURN_SLOTS` | `1` | Searches at the same time, 1 to 4 (`aiConcurrency.max_inflight_turns`) |
| `SEARCH_API_SCOPE_SLOTS`, `SEARCH_API_ANSWER_SLOTS` | `1` | Calls to each language model at the same time, 1 or 2 (`aiConcurrency`) |

## Variables of the website server

| Variable | Default | Meaning |
|---|---|---|
| `WEB_ORIGIN` | none, required | Address that the browser uses, without path or credentials. Plain HTTP works only for `127.0.0.1`. |
| `WEB_UPSTREAM` | none, required | Address of the search API. It needs HTTPS, except for the `conversation-api` Service in the cluster. |
| `WEB_UPSTREAM_CA_FILE` | system CAs | CA file for an HTTPS `WEB_UPSTREAM` |
| `WEB_NATIVE_PUBLIC_ORIGIN` | none | HTTPS address of the public entry in front of the website |
| `WEB_EDGE_SECRET_FILE` | none | Key that proves that a request came through the public entry. It ties a session to its visitor. |
| `WEB_SESSION_REDIS_HOST`, `WEB_SESSION_REDIS_PASSWORD_FILE` | none | Redis for the sessions. Without it they are in memory and end with the process. |
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations/release.md#tell-visitors-about-the-work) |
| `WEB_TRACE_ROOT`, other `WEB_TRACE_*` | off | [Shared searches](guide/reference/logs.md#limits-of-a-record) and their limits |

Both programs read their service key from `/run/secrets/api_key`, take
`SOURCE_REVISION` from the chart, and have two switches for
[search events](guide/reference/logs.md#which-words-are-kept).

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
`/trace-policy.json` and the [routes under `/api/`](guide/reference/api.md#what-the-browser-uses). The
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
| `licence.id`, in CSV `licence_id` | A licence that this site knows, such as `cc-by` |
| `licence.text`, in CSV `licence_text` | Any other licence, in the publisher's own words. If no licence is listed, `licence` is `null` and both columns are empty. |
| `file_count` | How many files and links the dataset lists |
| `metadata.data_version` | The version of the catalog |

In CSV, the first row has the filters and versions (`record_type` is `metadata`), and each dataset
has a row of its own. A cell that a spreadsheet could take for a formula begins with `'`. JSON has
the original values. The list has at most the 20 datasets that the page shows.
