# Settings

This page lists what you can set on a site. How to install one is in
[Install the site](guide/operations/install.md), and what the parts do is in the
[handbook](guide/index.md).

You set up a site with the values of its [Helm chart](../deploy/k3s/chart/values.yaml).
The comments there explain each switch. The chart turns the values into the
variables of the two programs, so you rarely set a variable yourself.

## The settings of a new site

[my-site/site.yaml](../deploy/k3s/my-site/site.yaml) has the settings that a new site needs, and the
command `install` reads your copy of it. The table explains them. Your copy can also have other
values from [values.yaml](../deploy/k3s/chart/values.yaml). Some of those are for the commands to
fill in. If you set one of them, `install` stops, names it, and says that you should delete it.

| Value | What to give it |
|---|---|
| `site` | [Your CKAN site](guide/operations/another-ckan-site.md), as a list of keys or as a text in JSON. Without it, the site searches data.depositar.io. |
| `page`, `operator` | [The title, the logo and the examples](guide/operations/another-ckan-site.md#the-title-the-logo-and-the-examples), and who runs the site |
| `storage.folder` | A folder of this machine for all data and passwords. At the first start, it is empty or has only the folder `models` with [the files of our models](../deploy/models/README.md). |
| `models` | [Where the models run](guide/operations/models.md) |
| `agents.folder` | The folder with [your own agents and tools](guide/operations/your-own-agents.md#give-the-files-to-the-site) |
| `publicEntry.enabled` | `false` until you [open the site to visitors](guide/operations/open-to-visitors.md) |
| `monitoringKeepsLogs` | `false` as long as no monitoring collects the logs. The privacy page says so. |
| `requests` | The CPU and memory that stay free for each part. A smaller machine needs smaller numbers. |
| `refresh.enabled` | `true` for the [nightly refresh](guide/operations/install.md#the-refresh-at-night), and `false` if the site keeps the catalog of its first day |
| `refresh.files` | [How much a night may read](guide/operations/nightly-refresh.md#how-much-a-night-may-read) of the files. Without it, the defaults. |

`install` calls the namespace and the Helm release `depositarai`. For other names, set the variables
`SITE_NAMESPACE` and `HELM_RELEASE` before you start it, and never change them later. Any namespace
works, except for `default`.

## Chart values without a default

The chart refuses to render without the ones that the site needs, and names the
missing one. All objects are in the namespace of the site. **On a site from `install`,** leave out
the inputs that the commands fill in, `identity.bundle`, `identity.manifest`,
`placement.nodeName`, `refresh.slot` and `refresh.firstSlot`. The comments in
`values.yaml` name the command for each value.

| Value | What to give it |
|---|---|
| `placement.dataNodeLabel`, `placement.gpuNodeLabel` | The values of the node labels `depositarai-data` and `depositarai-gpu` |
| `identity.bundle`, `identity.manifest`, `identity.embeddingManifest` | SHA-256 of the *bundle*, which is the folder with [the finished catalog](guide/reference/catalog.md), of its manifest and of the embedding model |
| `inputs.modelCache`, `catalogBundle`, `catalogDictionary`, `catalogDownload` | Names of PersistentVolumeClaims. Without `catalogDownload`, visitors can't download the catalog file, and **Help** doesn't offer it. |
| `inputs.*Credentials`, `inputs.*TLS` | Names of Secrets. The file names in them are in [workloads.yaml](../deploy/k3s/chart/workloads.yaml). |
| `inputs.catalogSettings`, `queryBinding`, `withdrawals`, `notice`, `entryMode` | Names of ConfigMaps. `withdrawals` is the list of [withdrawn datasets](guide/operations/withdraw-a-dataset.md#prepare-the-list). |
| `inputs.entrySettings`, `gatewaySettings`, `sessionsSettings`, and `entry.proxy.settings` | Nothing on a site with a [machine in front](guide/operations/machine-in-front.md): [the release](guide/operations/release.md#the-steps) writes them. |
| `entryPolicy` | The [quotas of the public entry](guide/reference/limits.md#quotas) |
| `refresh.user` | Name the Kubernetes user who needs refresh rights. The chart grants them to that user. Leave it empty if your kubeconfig already has those rights. |
| `entry.origin`, `placement.nodeName` | The HTTPS address of the site and the name of its node |
| `refresh.slot` | The release writes which copy of the catalog answers the searches. Such a copy is called a [slot](guide/operations/nightly-refresh.md). |
| `entry.proxy.*` | The [listener for the machine in front of the site](guide/operations/machine-in-front.md#set-up-the-listener) |
| `sharedSearches.hostPath`, `sharedSearches.nodeHostname` | Only if visitors may [share their searches](guide/reference/logs.md#shared-searches) |
| `logCleanupConfirmed` | `true` once [the timer that deletes old logs](guide/operations/visitor-data.md#set-up-the-deletion) works. A public entry needs it, and so do questions that are stored in full. |

## Variables of the search API

| Variable | Default | Meaning |
|---|---|---|
| `SEARCH_API_MANIFEST_SHA256` | none, required | SHA-256 of the catalog manifest |
| `SEARCH_API_EMBEDDING_MANIFEST_SHA256` | the digest in the code | SHA-256 of the embedding model that must be running |
| `SEARCH_API_BUNDLE_PATH` | `/catalog` | Folder of the catalog bundle |
| `SEARCH_API_RERANK_ENABLED` | `0`, chart `1` | `1` turns the reranker on |
| `SEARCH_API_RERANK_CANDIDATES` | `10`, chart `20` | How many results the search keeps for a page at least, 1 to 20. The reranker sorts up to twice as many, so 40 with the setting of the chart. |
| `SEARCH_API_TURN_SLOTS` | `1` | Searches at the same time, 1 to 4 (`aiConcurrency.max_inflight_turns`) |
| `SEARCH_API_SCOPE_SLOTS`, `SEARCH_API_ANSWER_SLOTS` | `1` | Calls to each language model at the same time, 1 or 2 (`aiConcurrency`) |
| `SEARCH_API_SCOPE_USE` | none | `answer` if the answer model does [the subject check](guide/operations/models.md#let-the-answer-model-do-the-subject-check) (`models.scope.use`) |
| `SEARCH_API_ANSWER_*`, `SEARCH_API_SCOPE_*` and `SEARCH_API_SUMMARY_*` with `API`, `ADDRESS`, `MODEL` and `EFFORT`, and `SEARCH_API_RERANKER_ADDRESS` | our own models in the cluster | [Another place for a model](guide/operations/models.md) (`models`) |
| `SEARCH_API_EXTENSIONS_FILE` | none | JSON file with [your own agents and tools](guide/operations/your-own-agents.md#give-the-files-to-the-site) |

## Variables of the website server

| Variable | Default | Meaning |
|---|---|---|
| `WEB_ORIGIN` | none, required | Address that the browser uses, without path or credentials. Plain HTTP works only for `127.0.0.1`. |
| `WEB_UPSTREAM` | none, required | Address of the search API. It needs HTTPS, except for the `conversation-api` Service in the cluster. |
| `WEB_UPSTREAM_CA_FILE` | system CAs | CA file for an HTTPS `WEB_UPSTREAM` |
| `WEB_MONITORING_KEEPS_LOGS` | 1 | Whether the privacy page says that monitoring keeps logs |
| `WEB_CATALOG_DOWNLOAD` | 1 | Whether Help offers the catalog download |
| `WEB_NATIVE_PUBLIC_ORIGIN` | none | HTTPS address of the public entry in front of the website |
| `WEB_EDGE_SECRET_FILE` | none | Key that proves that a request came through the public entry. It ties a session to its visitor. |
| `WEB_SESSION_REDIS_HOST`, `WEB_SESSION_REDIS_PASSWORD_FILE` | none | Redis for the sessions. Without it they are in memory and end with the process. |
| `WEB_EXTENSIONS_FILE` | none | The same file as `SEARCH_API_EXTENSIONS_FILE`. The website reads only the names of the agents. |
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations/release.md#tell-visitors-about-the-work) |
| `WEB_TRACE_ROOT`, other `WEB_TRACE_*` | off | [Shared searches](guide/reference/logs.md#limits-of-a-record) and their limits |

Both programs read their service key from `/run/secrets/api_key`, take
`SOURCE_REVISION` from the chart, and have two switches for
[search events](guide/reference/logs.md#which-words-are-kept).

<a id="use-a-service-on-the-internet"></a>
<a id="replace-the-key-of-a-model-service"></a>
<a id="let-the-answer-model-do-the-subject-check"></a>
<a id="take-another-model-for-the-summary"></a>
<a id="models-at-the-same-address"></a>
<a id="use-a-model-on-your-own-ollama"></a>
<a id="use-your-own-card-for-the-reranker"></a>
<a id="test-the-models"></a>
<a id="how-much-quota-a-search-needs"></a>
<a id="choose-the-card-or-the-cpu"></a>
<a id="do-without-the-reranker"></a>
<a id="several-services-behind-one-address"></a>
<a id="if-something-goes-wrong"></a>

## Models

[Choose the models](guide/operations/models.md) says which models a search needs, where each one can
run, and what each setting under `models` means.

## Passwords and network rules

Each part of a site has only the passwords that it needs:

| Part | What it has | What for |
|---|---|---|
| Browser | A session token and a cookie of the browser check (Anubis) | Shows the website server which session is its own, and passes the check at the entry |
| Quotas (APISIX) | The edge key, the password of the quota Redis, and a secret for the identities of visitors | Marks requests that passed the entry, and counts quotas |
| Website server | The service key, the password of the session Redis, and the edge key | Calls the search API, stores sessions, and checks that the identity of a visitor comes from the entry |
| Search API | The service key, and an OpenSearch account that may only search its own index | Accepts calls only from the website server, and searches the index |
| Nightly refresh | The OpenSearch administrator, the service key, and a Kubernetes account that may create a second search API and change its Service | Builds and checks the new catalog, then moves the searches to it |

[network.yaml](../deploy/k3s/chart/templates/network.yaml) forbids all traffic between the Pods, and
then allows single pairs. Only the website server reaches the search API, and only the search API
reaches the models and OpenSearch. The API also asks for the service key on every route except
`/healthz` and `/metrics`.

A browser reaches only the entry. Through it come the files of the page, `/healthz`,
`/trace-policy.json` and the [routes under `/api/`](guide/reference/website-api.md). The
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
| `resource_count` | How many resources the record lists, including entries without a link |
| `file_access` | `available`, `on_request` or `none`. Empty if the site has no value. |
| `area` | The counties on the card, or “Mapped area” if the area lies in no county, for example at sea. In the language of the page. Empty if the card shows no area. |
| `area_source` | Where the area comes from: `metadata` is the catalog record, `text` its title, description or tags, `files` the coordinates in the files. Empty if `area` is empty. |
| `metadata.data_version` | The version of the catalog |

In CSV, the first row has the filters and versions (`record_type` is `metadata`), and each dataset
has a row of its own. A cell that a spreadsheet could take for a formula begins with `'`. JSON has
the original values. The list has at most the 20 datasets that the page shows.
