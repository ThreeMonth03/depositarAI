# Settings

This page lists what you can set on a site. How to install one is in
[Install the site](guide/operations/install.md), and what the parts do is in the
[handbook](guide/index.md).

You set up a site with the values of its [Helm chart](../deploy/k3s/chart/values.yaml).
The comments there explain each switch. The chart turns the values into the
variables of the two programs, so you rarely set a variable yourself.

## The settings of a new site

[my-site.yaml](../deploy/k3s/my-site.yaml) has the settings that a new site needs. The command
`install` reads it, and it can have every other value of the chart too:

| Value | What to give it |
|---|---|
| `site` | [Your CKAN site](guide/operations/another-ckan-site.md), as five keys or as a text in JSON. Without it, the site searches data.depositar.io. |
| `storage.folder` | An empty folder of this machine for all data and passwords. The chart then makes the volumes in it. |
| `models` | [Where the models run](#models) |
| `agents.folder` | The folder with [your own agents and tools](guide/operations/your-own-agents.md#give-the-files-to-the-site) |
| `publicEntry.enabled` | `false` until you [open the site to visitors](guide/operations/open-to-visitors.md) |
| `monitoring` | `false` as long as no monitoring collects the logs. The privacy page says so. |
| `requests` | The CPU and memory that stay free for each part. A smaller machine needs smaller numbers. |
| `refresh.root` | The folder of the [nightly refresh](guide/operations/nightly-refresh.md#turn-it-on-for-the-first-time), once it is on |

`install` calls the namespace and the Helm release `depositarai`. For other names, set the variables
`SITE_NAMESPACE` and `HELM_RELEASE` before you start it, and never change them later. Any namespace
works, except for `default`. But the nightly refresh finds only `depositarai-shadow`, so a site for
visitors needs this one.

## Chart values without a default

The chart refuses to render without the ones that the site needs, and names the
missing one. All objects are in the namespace of the site. `install` makes everything in
the first six rows, except for the labels and `catalogDownload`, which its site doesn't need.

| Value | What to give it |
|---|---|
| `placement.dataNodeLabel`, `placement.gpuNodeLabel` | The values of the node labels `depositarai-data` and `depositarai-gpu` |
| `identity.bundle`, `identity.manifest`, `identity.embeddingManifest` | SHA-256 of the catalog bundle, of its manifest and of the embedding model |
| `inputs.modelCache`, `catalogBundle`, `catalogDictionary`, `catalogDownload` | Names of PersistentVolumeClaims. Without `catalogDownload`, visitors can't download the catalog file, and **Help** doesn't offer it. |
| `inputs.*Credentials`, `inputs.*TLS` | Names of Secrets. The file names in them are in [workloads.yaml](../deploy/k3s/chart/workloads.yaml). |
| `inputs.catalogSettings`, `queryBinding`, `eligibility`, `notice`, `entryMode` | Names of ConfigMaps |
| `inputs.entrySettings`, `gatewaySettings`, `sessionsSettings`, and `cutover.office.settings` | Nothing on a site with an office VM: [the release](guide/operations/release.md#the-steps) writes them. |
| `entryPolicy` | The [quotas of the public entry](guide/reference/limits.md#quotas) |
| `refresh.user` | The Kubernetes user of the nightly refresh. The chart gives it its rights. |
| `cutover.publicOrigin`, `cutover.nodeName` | The HTTPS address of the site and the name of its node |
| `cutover.office.*` | The [office VM](development/OUR_SITE.md#set-up-the-listener-on-the-host) |
| `trace.hostPath`, `trace.nodeHostname` | Only if visitors may [share their searches](guide/reference/logs.md#shared-searches) |
| `sourceLogExpiryReady` | `true` once [the timer that deletes old logs](guide/operations/visitor-data.md#set-up-the-deletion) works. A public entry needs it, and so do questions that are stored in full. |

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
| `SEARCH_API_SCOPE_USE` | none | `answer` if the answer model does [the subject check](#let-the-answer-model-do-the-subject-check) (`models.scope.use`) |
| `RERANKER_DEVICE` | `cuda:0` | `cpu` if [the reranker runs on the CPU](#the-reranker-on-the-cpu) (`models.reranker.device`). The reranker needs the same value. |
| `SEARCH_API_ANSWER_*`, `SEARCH_API_SCOPE_*` and `SEARCH_API_SUMMARY_*` with `API`, `ADDRESS`, `MODEL` and `EFFORT`, and `SEARCH_API_RERANKER_ADDRESS` | our own models in the cluster | [Another place for a model](#models) (`models`) |
| `SEARCH_API_EXTENSIONS_FILE` | none | JSON file with [your own agents and tools](guide/operations/your-own-agents.md#give-the-files-to-the-site) |

## Variables of the website server

| Variable | Default | Meaning |
|---|---|---|
| `WEB_ORIGIN` | none, required | Address that the browser uses, without path or credentials. Plain HTTP works only for `127.0.0.1`. |
| `WEB_UPSTREAM` | none, required | Address of the search API. It needs HTTPS, except for the `conversation-api` Service in the cluster. |
| `WEB_UPSTREAM_CA_FILE` | system CAs | CA file for an HTTPS `WEB_UPSTREAM` |
| `WEB_NATIVE_PUBLIC_ORIGIN` | none | HTTPS address of the public entry in front of the website |
| `WEB_EDGE_SECRET_FILE` | none | Key that proves that a request came through the public entry. It ties a session to its visitor. |
| `WEB_SESSION_REDIS_HOST`, `WEB_SESSION_REDIS_PASSWORD_FILE` | none | Redis for the sessions. Without it they are in memory and end with the process. |
| `WEB_EXTENSIONS_FILE` | none | The same file as `SEARCH_API_EXTENSIONS_FILE`. The website reads only the names of the agents. |
| `WEB_PROJECTED_NOTICE_ROOT` | none | Folder with the [notice of the site](guide/operations/release.md#tell-visitors-about-the-work) |
| `WEB_TRACE_ROOT`, other `WEB_TRACE_*` | off | [Shared searches](guide/reference/logs.md#limits-of-a-record) and their limits |

Both programs read their service key from `/run/secrets/api_key`, take
`SOURCE_REVISION` from the chart, and have two switches for
[search events](guide/reference/logs.md#which-words-are-kept).

## Models

A search uses four models: the subject check, the answer model, the reranker and the embedding.
Without a setting, the first three run on NVIDIA cards of the cluster, [which a plug-in hands
out](development/OUR_SITE.md#hand-out-the-graphics-cards), and the embedding on the CPU. This section
is for operators who want something else.

### Use a service on the internet

With this in the values, a service answers instead of your own answer model:

```yaml
models:
  answer:
    api: openai
    address: https://models.example/v1
    model: the-name-at-the-service
    effort: low
    keySecret: answer-model-key
    provider: Example Models Ltd.
```

The service then gets the questions of your visitors, the subject of their search so far, and public
information about the datasets that they find, including passages from the files. Visitors have to
know that before they ask, so the page **Data and privacy** then names the service and says what it
gets. If it only does the subject check (`models.scope`, with the same settings), it gets the
question, the subject of the search and public information about datasets, but no files.

1. Put the key into a file with one line, and the file into a Secret:

   ```sh
   kubectl -n "$SITE_NAMESPACE" create secret generic answer-model-key \
     --from-file=key="$key_file"
   ```

2. Give the settings to the site, as in [Change a setting](guide/operations/release.md#change-a-setting).
3. [Test the models](#test-the-models).

| Setting | Meaning |
|---|---|
| `api` | `openai` for a service that speaks the format of OpenAI's `/chat/completions`. `ollama`, the default, is for the model that this project chose. The search checks its digest. |
| `address` | Where it answers, up to `/v1`. It needs `https://`, unless it is a private IPv4 address or a service in the cluster. Over `http://`, the key and the questions can be read on the way. An `https://` address avoids that. |
| `model` | The name of the model there. It must be able to reply in a JSON schema. |
| `effort` | How long the model may think: `low`, `medium`, or empty if it doesn't know this setting |
| `keySecret` | The Secret with the entry `key`. Leave it empty if the service needs none. |
| `provider` | Who runs the service, as the page **Data and privacy** shows it to visitors. The chart refuses `openai` without it. For a service on your own machines, write `own`. |

The network rules let the search reach a private IPv4 address only at its port. For a service in the
cluster, they open its whole namespace, so give the models a namespace of their own. For a name on
the internet, they open its port to all public addresses, because Kubernetes can't allow a host by
its name. The embedding always stays in the site.

### Let the answer model do the subject check

A model of its own checks whether a message asks for data. Without a card for it, the answer model
can do this alone:

```yaml
models:
  scope: {use: answer}
```

The answer model judges every message anyway, so this costs no extra call. A refused message can
still be searched with one click, except for one about private persons, harm or secrets. If the
answer model gives no usable reply, nothing is searched, and the page asks the visitor to try again.
Nobody has measured how well this works without a model of its own. [The test of the
models](#test-the-models) gives a first impression.

### Take another model for the summary

The answer model also writes the AI summary. With `models.summary`, a service of its own writes it,
for example a larger model:

```yaml
models:
  summary:
    api: openai
    address: https://models.example/v1
    model: the-name-of-a-larger-model
    keySecret: summary-model-key
    provider: Example Models Ltd.
```

It takes the settings of the table above. The chart starts no model for it, so it always needs
`api: openai` and an address, also for [a model on your own Ollama](#use-a-model-on-your-own-ollama).
The service gets the question, or the subject and filters of the search, and public information about
up to five datasets, including passages from their files. If it isn't your own service, the page
**Data and privacy** names it and says what it gets.

If your site runs an older version, bring it to this one first, and add `summary` in a second
release. A page that is still open from the older version doesn't know this entry, and can say that
no question goes to an outside service.

### Models at the same address

Requests to models at the same host and port wait in one line. Otherwise they would wait inside the
server, where the search can't give each visitor a fair turn. `aiConcurrency.answer_slots` says how
many of them run at once, one by default. If the server can work on two, set `answer_slots` and
`answer_ollama_parallel` to 2. Use the same host name in each entry, because the search can't know
that two names lead to the same server.

### Use a model on your own Ollama

A model of your own runs on Ollama, and the search uses its `/v1`:

```yaml
models:
  scope:
    api: openai
    address: http://ollama.models.svc:11434/v1
    model: my-subject-check
    provider: own
```

`own` is a promise to your visitors: this service runs on your own machines and passes no question
on. The chart accepts it only with a private IPv4 address or a service in the cluster.

- Set `OLLAMA_CONTEXT_LENGTH` in that Ollama. Its default can be 4,096 tokens. That is enough for the
  subject check, but the answer model needs 16,384.
- If the model of this project runs there, use `api: ollama` and the address without `/v1`, and
  nothing else.
- Ollama asks nobody for a key. Let only the search API reach it.

`models.reranker.address` is for our own reranker image on another machine, for example
`http://reranker.models.svc:8001`.

### Test the models

This command sends eight invented questions through the whole search, beside an empty catalog. Run
it before you open the site, and after each change of a model:

```sh
kubectl -n "$SITE_NAMESPACE" exec deployment/conversation-api -- \
  python -m depositarai.operations.shared.check_models
```

For each question you see whether the reply was right, the time, the calls and the tokens. At the end
stands `Good enough to open the site` or `Not good enough to open the site`. One wrong reply of eight
is allowed. The line before it, `Subject check`, says how many messages this check refused or let
through by mistake.

The nightly refresh starts a second search API with another name, such as
`conversation-api-0123456789abcdef`. If the first one is gone, `kubectl -n "$SITE_NAMESPACE" get
deployments` shows the name to use.

The test finds a model that can't do the work. It doesn't measure how good the results are, and it
leaves out the reranker. With a limited account, `--question 1` asks only one question, with 4 or 5
calls, and `--pause 60` waits a minute between two questions.

### How much quota a search needs

| Model | Calls for each search |
|---|---|
| Answer model | 4. One more if the search quotes files, and one more if the first plan can't be read |
| Subject check | 1, or 2 before it refuses a question. None with `use: answer`. |
| Model for the summary, if you set one | 1. The answer model then needs one less. |

A free account often allows about a hundred calls a day and a few thousand tokens a minute, for
example at [Groq](https://console.groq.com/docs/rate-limits). If one service does all of it, a search
takes 4 or 5 calls, so that is enough for this test, but only for about 20 searches a day. A public
site needs a paid account, with a limit for the cost that you set at the service. The
[quotas of the public entry](guide/reference/limits.md#quotas) keep single visitors from using it up.

A call that failed isn't repeated. If the service says how long to wait, the search doesn't call it
again before that.

### Choose the card or the CPU

For a model that the chart starts, `device` says where it runs. [Get its
files](../deploy/models/README.md) first:

```yaml
models:
  scope: {device: "0"}
  answer: {device: "1,2"}
  reranker: {device: "0"}
```

| `device` | Meaning |
|---|---|
| empty | The [plug-in](development/OUR_SITE.md#hand-out-the-graphics-cards) of Kubernetes gives the model whole cards of its own: two for the answer model, one for each of the others. |
| `"0"`, `"1,2"`, `GPU-…` | The cards with these numbers or names, as `nvidia-smi -L` lists them. Several models can share one. |
| `all` | All cards. For the reranker, this works only on a machine with one card. |
| `cpu` | No card |

With named cards, Kubernetes doesn't count who uses which. So name them for every model that uses
one, and check yourself that the memory is enough. Don't apply the files in `deploy/k3s/gpu/` to the
cluster, because they forbid named cards. The reranker can't use several cards, so the chart refuses
a list for it.

| Model | Memory on a card | On the CPU |
|---|---|---|
| Subject check | 5.8 GB | About 6 GB, a guess. With four cores of a Xeon E5-2620 v4, half of the messages took more than 52 seconds, but a search waits only 20. |
| Answer model | Up to 7.2 GB on each of two cards. On one card about 14 GB, a guess. | More than 16 GB, a guess, so raise `limits.answer-model.memory`. We guess that it is too slow for a search. |
| Reranker | 5.1 GB | About 7 GB and [much slower](#the-reranker-on-the-cpu), both a guess |
| Embedding | Its file has 0.3 GB. We haven't tried a card, and don't know whether its vectors are the same there. | The normal place |

What isn't called a guess was measured, on GTX 1080 Ti cards. Together the first three need about
25 GB, so one card with 24 GB is too small for them. Without any card, the subject check and the
answer model need a service. `limits` changes the most CPU and memory that a model may use.

### The reranker on the CPU

With `models.reranker.device: cpu`, the reranker needs no card. Its scores should stay nearly the
same, because the model and the precision of its numbers do. But it is much slower, so three things
change:

- A search waits up to 60 seconds for the reranker, and not 8.
- The reranker reads 20 datasets for each search, and not 40.
- After each dataset, it calculates whether the time is enough for the others. If not, it stops, and
  the results keep the order of the index. The reply of the search API then has the warning
  `rerank_timeout`.

A reranker at an `address` gets only the 8 seconds, also if it runs on a CPU.

Nobody has tried this with the real model yet. We guess that a dataset with a long description takes
2 to 3 seconds on eight cores of a new processor. With 3 seconds, the time isn't enough for 20 of
them. If you often see the warning, give the reranker more cores, for example with
`limits: {reranker: {cpu: "16"}}`. It starts one thread for each core, and rounds up: `2500m` gives
three threads. If this isn't enough, do without the reranker.

### Do without the reranker

`models.reranker.enabled: false` starts no reranker. The results then keep the order of the index,
and none of them is marked as a weak match. There is also no AI summary, because only datasets that
the reranker found relevant get into one. We haven't measured how much worse the results are.

### Several services behind one address

[LiteLLM](https://docs.litellm.ai/docs/simple_proxy) gives several vendors one address in the format
of OpenAI. You need it only if you want to change between them, or to set a limit for the cost in one
place. Run it only inside the cluster, with the newest version pinned by its digest and without its
admin page. It doesn't start without a key of its own, `LITELLM_MASTER_KEY`. Put the same key into
the Secret that `keySecret` names. The keys of the vendors stay with LiteLLM. Set `num_retries: 0`,
because each new try uses quota, and `drop_params: true`, because not every vendor knows `effort`. In
`provider`, name the vendors, not LiteLLM, and never write `own`.

### If something goes wrong

The log of the search API names the reason once, for example `answer model: the service refused the
key (HTTP 401)`. The test shows it after `Why:`.

| What you see | What to do |
|---|---|
| `refused the key` | Compare the Secret with the key of the service. After a change, [restart the search API](guide/operations/release.md#restart-one-part). |
| `refused the model or the form of the request` | Look up the name of the model, and whether it can reply in a JSON schema. |
| `has no quota left` | Raise the limit at the service. Until then, visitors get a plain search. If the model that does the subject check is the one without quota, they get no results, only a message that the search doesn't work at the moment. If it is the model for the summary, they get the results without a summary. |
| `has no such address or model`, `doesn't reply in the OpenAI format` | Look up the address and the name of the model. For most services, the address ends in `/v1`. |
| `the model refused to answer` | This can happen with a single question. If the test shows it, take another model. |
| No reason, but `no usable reply` | The model is too slow or broke off its reply. Try a lower `effort`. |
| The chart refuses the values | It names the setting and what it expects. |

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
