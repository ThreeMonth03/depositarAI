# Settings

Start with [Install the site](guide/operations/install.md). The [handbook](guide/index.md)
explains what each part does. The [chart defaults](../deploy/k3s/chart/values.yaml) show
what happens when you leave a setting out.

## The settings of a new site

Copy [my-site/site.yaml](../deploy/k3s/my-site/site.yaml) and edit your copy. The example
uses a model service, keeps the site private and turns on the nightly refresh.

### What you choose

| Value | What to give it |
|---|---|
| `operator` | For visitors, give your name and an email address for questions about their data. Add an HTTPS address in `security` for security reports or use the same email address. |
| `site` | [The CKAN catalog](guide/operations/another-ckan-site.md) to search. `install` refuses a new site without it. |
| `page` | [The title, logo, language and examples](guide/operations/another-ckan-site.md#the-title-the-logo-and-the-examples) that visitors see. |
| `storage.folder` | A folder on this machine for data and passwords. For a first install it must be empty or contain only the `models` folder with [your model files](../deploy/models/README.md). Never change the folder or the sizes under `storage` afterwards. The sizes don't limit the disk, so a new site can leave them out. |
| `placement` | If you use Kubernetes labels, give their values in `dataNodeLabel` and `gpuNodeLabel`. For named cards, change `gpuRuntimeClass` only if your machine uses a name other than `nvidia`, or [if your cluster has our rule about the GPUs](development/OUR_SITE.md#give-the-reranker-a-second-card). |
| `models` | [Where each model runs](guide/operations/models.md). The example uses the answer model for the subject check and skips the reranker and AI summary. |
| `identity.embeddingManifest` | Leave it empty, and `install` uses the model we chose. [r07](../deploy/models/README.md#use-r07-instead) is the only other one that the programs accept. Give the SHA-256 of its manifest, the file that lists its parts. A model of your own needs [a change of the code](development/MAINTAINING.md#adopt-or-change-a-model). |
| `agents.folder` | The folder with [your own agents, tools and search steps](guide/operations/your-own-agents.md#give-the-files-to-the-site), if you have any. |
| `publicEntry.enabled` | Keep `false` until you [open the site to visitors](guide/operations/open-to-visitors.md). The chart defaults to `true`. |
| `entry.origin`, `entry.proxy` | The HTTPS address visitors open and the settings of the [listener](guide/operations/machine-in-front.md#set-up-the-listener), the program that accepts requests from the machine in front. |
| `entryPolicy` | For a site with a listener, the [limits on searches and new conversations](guide/reference/limits.md#quotas). Omitted limits use the defaults, which `install --check` then shows. |
| `images.frontMachineListener` | For a listener, give the full name and digest of the `public-edge` image. The release keeps this version until you change it. |
| `inputs.catalogDownload` | Set to `cache` with `install` to [offer the catalog as a file](guide/operations/nightly-refresh.md#offer-the-catalog-as-a-file). The file appears after the first successful refresh. Leave it empty to hide the download. |
| `inputs.foundFacts` | Set to `cache` with `install` to [let AI look for missing entries](guide/operations/nightly-refresh.md#let-ai-look-for-missing-entries) of the descriptions every night. This needs one more model. Leave it empty to turn it off. |
| `refresh.enabled` | Set to `true` for the [nightly refresh](guide/operations/install.md#the-refresh-at-night) and hourly check for withdrawn datasets. Without it the site keeps the first day's catalog. For visitors, `install` requires this switch or `refresh.withdrawals: manual` if you remove withdrawn datasets by hand. |
| `refresh.files` | [How much a night may read](guide/operations/nightly-refresh.md#how-much-a-night-may-read). Set `per_night` to 0 to skip files. |
| `refresh.start` | [When the refresh starts](guide/operations/nightly-refresh.md#choose-when-it-starts), in UTC, such as `"07:30"`. Leave it out for 19:30. A release can't change it. |
| `refresh.user` | Only for a separate account, give the Kubernetes user that needs rights to refresh the catalog. |
| `monitoringAccess` | The `namespace` and the Helm `release` of [the monitoring](guide/operations/monitoring.md). It may then read the numbers of the search API, which its alarms about withdrawn datasets and models need. |
| `monitoringKeepsLogs` | What the privacy page says about logs in the monitoring, `false` if it collects none. This changes only the page. [`collectLogs`](../deploy/charts/observability/values.yaml) of the monitoring stops the collection itself. |
| `logCleanupConfirmed` | Set to `true` once you have tested [daily deletion of old logs](guide/operations/visitor-data.md#set-up-the-deletion). A public entry or full questions in logs require it. |
| `rawQuestionEvents` | Set to `true` only if you need to keep the original question beside the masked one. |
| `countryCollector` | To count visits by country, name the namespace and Helm release of the monitoring with the country collector. It works only without `entryPolicy.observability_access`. |
| `sharedSearches` | To [let visitors share searches](guide/operations/visitor-data.md#let-visitors-share-a-search), prepare the folder and check the hourly deletion timer first. |
| `requests`, `limits` | The CPU and memory that Kubernetes reserves for each part and the most a model may use. The example fits a machine with 16 GB and no cards. |
| `aiConcurrency` | How many searches and model calls can run at once. Each limit starts at one. |
| `restartNonce` | To [restart a program by hand](guide/operations/release-by-hand.md), give the name of its Deployment a new string. The listener is called `frontMachineListener` here, as in `images`. |

`install` calls the namespace and the Helm release `depositarai`. For other names, set the variables
`SITE_NAMESPACE` and `HELM_RELEASE` before you start it, and never change them later. Any namespace
works, except for `default`. If you use the GPU plug-in, [add yours to its
list](development/OUR_SITE.md#hand-out-the-graphics-cards) too.

### What the commands fill in

Leave out each line marked “Set by” in [values.yaml](../deploy/k3s/chart/values.yaml).
If you include one in your settings, `install` stops and names it. Some groups also have
choices of your own, such as `inputs.catalogDownload` and `images.frontMachineListener`.

If you install by hand, the chart names any missing values. If you delete the site's
namespace, its PersistentVolumes stay, and with `refresh.user` also one ClusterRole and its
binding, because these belong to no namespace. Here is what each generated value is for.

| Value | What the commands supply |
|---|---|
| `placement.nodeName`, `identity.uid`, `identity.gid` | The Kubernetes node and the numbers of the account and group that run the programs. |
| `identity.bundle`, `identity.manifest`, `storage.bundle` | The SHA-256 of the [finished catalog](guide/reference/catalog.md) and its manifest, and the folder within the catalog storage. |
| `agents.services`, `inputs.agents`, `inputs.serviceKeys` | The services from `extensions.yaml`, the Secret with the agent files and the names of the copies of service keys. |
| `entry.proxy.settings`, `countryCollector.entrySettings` | The settings of the listener and the entry settings for the country collector. |
| `images` | The release supplies the images of the site except for `frontMachineListener`. |
| `inputs.modelCache`, `inputs.catalogBundle`, `inputs.catalogDictionary` | Names of the storage claims for models, the catalog and the dictionary. |
| `inputs.*Credentials`, `inputs.*TLS` | Names of Secrets. [workloads.yaml](../deploy/k3s/chart/workloads.yaml) lists the files in them. |
| `inputs.catalogSettings`, `inputs.queryBinding`, `inputs.withdrawals`, `inputs.notice`, `inputs.entryMode` | Names of ConfigMaps, the settings that Kubernetes supplies as files. `inputs.queryBinding` tells the API which index to search. `inputs.withdrawals` lists [withdrawn datasets](guide/operations/withdraw-a-dataset.md#prepare-the-list). |
| `inputs.entrySettings`, `inputs.gatewaySettings`, `inputs.sessionsSettings` | Names of the settings for the entry, website and conversations. Always omit these with `install`. A release by hand without a listener can use your own ConfigMaps. |
| `refresh.slot`, `refresh.firstSlot` | The names of the copy that answers searches and the first copy of the catalog. |
| `onlyIndex`, `prepared`, `nameOverride` | Whether to start only the index and embedding model, whether the files are ready and which name to keep for an existing site. |
| `sourceRevision`, `inputChecksums` | The commit of the release and file hashes that restart programs when their files change. |

## Variables of the search API

| Variable | Default | Meaning |
|---|---|---|
| `SEARCH_API_MANIFEST_SHA256` | none, required | SHA-256 of the catalog manifest |
| `SEARCH_API_EMBEDDING_MANIFEST_SHA256` | the digest in the code | SHA-256 of the embedding model that must be running |
| `SEARCH_API_BUNDLE_PATH` | `/catalog` | Folder of the catalog bundle |
| `SEARCH_API_RERANK_ENABLED` | `0`, chart `1` | `1` turns the reranker on |
| `SEARCH_API_RERANK_CANDIDATES` | `10`, chart `20` | How many results the search keeps for a page at least, 1 to 20. The reranker sorts up to twice as many, so 40 with the setting of the chart, or 20 on the CPU. |
| `SEARCH_API_RERANKER_COPIES` | `1` | `2` if a second copy of the reranker, `reranker-2`, [has a card too](guide/operations/models.md#use-a-second-copy-of-the-reranker) (`models.reranker.device`) |
| `SEARCH_API_TURN_SLOTS` | `1` | Searches at the same time, 1 to 4 (`aiConcurrency.max_inflight_turns`) |
| `SEARCH_API_SCOPE_SLOTS`, `SEARCH_API_ANSWER_SLOTS` | `1` | Calls to each language model at the same time, 1 or 2 (`aiConcurrency`) |
| `SEARCH_API_SCOPE_USE` | none | `answer` if the answer model does [the subject check](guide/operations/models.md#let-the-answer-model-do-the-subject-check) (`models.scope.use`) |
| `SEARCH_API_ANSWER_*`, `SEARCH_API_SCOPE_*`, `SEARCH_API_QUESTION_*` and `SEARCH_API_SUMMARY_*` with `API`, `ADDRESS`, `MODEL`, `EFFORT` and `TEMPERATURE`, and `SEARCH_API_RERANKER_ADDRESS` | our own models in the cluster | [Another place for a model](guide/operations/models.md) (`models`) |
| `SEARCH_API_EXTENSIONS_FILE` | none | JSON file with [your own agents and tools](guide/operations/your-own-agents.md#give-the-files-to-the-site) |

## Variables of the website server

| Variable | Default | Meaning |
|---|---|---|
| `WEB_ORIGIN` | none, required | Address in the browser if you open the website directly, without path or credentials. Plain HTTP works only for `127.0.0.1`. With `WEB_PUBLIC_ORIGIN`, the address must be on `127.0.0.1`. |
| `WEB_UPSTREAM` | none, required | Address of the search API. It needs HTTPS, except for the `conversation-api` Service in the cluster. |
| `WEB_UPSTREAM_CA_FILE` | system CAs | CA file for an HTTPS `WEB_UPSTREAM` |
| `WEB_MONITORING_KEEPS_LOGS` | 1 | Whether the privacy page says that monitoring keeps logs |
| `WEB_ANSWER_PROVIDER`, `WEB_SCOPE_PROVIDER` | none | Who runs the answer model and the subject check, for the privacy page (`models`). `own` stands for a model of your own. The page needs both, or it can't say who gets the questions. |
| `WEB_SUMMARY_PROVIDER` | the one of the answer model | The same for a model that only writes the summary. Leave it out if there is none, because an empty value counts as unknown. |
| `WEB_CATALOG_DOWNLOAD` | 1 | Whether Help offers the catalog download |
| `WEB_OPERATOR_NAME`, `WEB_OPERATOR_EMAIL` | none | Who runs the site, for the privacy page (`operator`). Set both or neither. |
| `WEB_SOURCE_CODE` | our repository at `SOURCE_REVISION` | Where the link "Source code" of each page leads (`page.source_code`). Set it if you change the code. |
| `WEB_AI_SUMMARY`, `WEB_SHARING`, `WEB_PUBLIC_ENTRY` | 1 | Whether the pages mention AI summaries, shared searches and the browser check. `0` only takes the words away. |
| `WEB_LITERAL_SEARCH` | 0 | `1` on a site [without a language model](guide/operations/models.md#search-without-a-language-model). The pages then mention neither AI summaries nor shared searches. |
| `WEB_ENTRY_KEEPS_ADDRESSES` | 0 | Whether the privacy page says that the public entry logs addresses |
| `WEB_PUBLIC_ORIGIN` | none | HTTPS address that visitors open if the public entry is in front of the website (`entry.origin`). It needs `WEB_EDGE_SECRET_FILE`. |
| `WEB_EDGE_SECRET_FILE` | none | Key that proves that a request came through the public entry. It ties a session to its visitor. |
| `WEB_SESSION_REDIS_HOST`, `WEB_SESSION_REDIS_PASSWORD_FILE` | none | Redis for the sessions. Without it they are in memory and end with the process. |
| `WEB_EXTENSIONS_FILE` | none | The same file as `SEARCH_API_EXTENSIONS_FILE`. The website reads only the names of the agents. |
| `WEB_SUMMARY_MODE_FILE` | none | File with which `depositarai entry` switches between automatic summaries and summaries on request |
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations/release.md#tell-visitors-about-the-work) |
| `WEB_SHARED_SEARCHES_ROOT` | none | Folder for [shared searches](guide/operations/visitor-data.md#let-visitors-share-a-search). Without it, visitors can't share one. |
| `WEB_TRACE_*` | in the code | The [limits of a shared search](guide/reference/logs.md#limits-of-a-record), such as `WEB_TRACE_TTL_SECONDS` |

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

A browser reaches only the entry. Through it come the files of the page, `/healthz`, `/source`,
`/trace-policy.json` and the [routes under `/api/`](guide/reference/website-api.md). `/source` leads
to the source code of the running version. The privacy page reads `/trace-policy.json`: which records
the site keeps, who runs it, and on which terms visitors can [share a
search](guide/operations/visitor-data.md#let-visitors-share-a-search). The website's Nginx answers
`/v1/` with 404.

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
