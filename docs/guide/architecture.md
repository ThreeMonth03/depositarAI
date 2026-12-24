# Architecture

depositar AI helps people find public datasets in the
[depositar](https://data.depositar.io) catalog. A visitor describes the data
they need in their own words. The site turns that description into search
conditions, such as a topic, a coverage period and file formats, and shows
matching dataset cards. Follow-up messages refine the same search. A short AI
overview can then summarize the cards, with a citation on every sentence.

This page explains how the parts fit together and why. To trace the code
behind each step, read [Reading the code](reading-the-code.md) next.

## The big picture

The system has two paths:

- The **request path** answers visitors while they search.
- The **catalog path** prepares the data that the request path searches.

The two paths meet only at the search index and the catalog bundle.

```text
REQUEST PATH

  Browser: React app
     |
     |  HTTPS
     v
  Edge: Nginx, Anubis, APISIX ---------------------> quota Redis
     |
     v
  Website gateway: Nginx
     |  serves the React files and forwards /api/*
     v
  BFF: Django + DRF -------------------------------> session Redis
     |
     |  service API key
     v
  Conversation API: Django + DRF
     |
     +--> scope model and answer model (Ollama, GPU)
     +--> reranker (GPU)
     +--> query embedding model (Ollama, CPU)
     +--> OpenSearch index <----------------------------+
     +--> catalog bundle, read-only <-------------------+
                                                        |
CATALOG PATH                                            |
                                                        |
  depositar CKAN API                                    |
     |  metadata sync                                   |
     v                                                  |
  metadata snapshot + optional CSV/PDF profiles         |
     |  catalog build: chunks, embeddings, bulk write   |
     v                                                  |
  new bundle and index in a standby slot ---------------+
     (the daily refresh switches traffic to it)
```

A few terms from the diagram:

| Term | Meaning |
| --- | --- |
| BFF | *Backend for frontend.* A server that exists to serve one frontend. It owns the browser's session and calls private services for it. |
| Django, DRF | Django is a Python web framework. Django REST Framework (DRF) adds API views that parse and return JSON. Both services also use ADRF, which lets DRF views be `async`. |
| Conversation API | The private service that reads a search request, plans its conditions and runs the search. Only the BFF can call it. |
| Ollama | A server that runs language models on the local machine. |
| OpenSearch | The search engine that holds the catalog index. It supports keyword (BM25) and vector search. |
| Catalog bundle | A sealed, read-only directory of normalized dataset metadata. Its SHA-256 manifest identifies the exact catalog version. |
| Slot | One complete copy of the Conversation API, bound to one bundle and index. A new catalog starts in a standby slot. |

## What happens when someone searches

A search uses two HTTP requests. The first, a *turn*, returns the dataset
cards. The second asks for the AI overview of those cards.

### The turn

1. When the page loads, the React app calls `GET /api/access` to learn the
   visitor's access status. Before the first search, it opens a session with
   `POST /api/session`. The BFF replies with a session token. The app sends it
   as a bearer token on later calls.
2. The visitor submits text. The app sends `POST /api/turn` with the text and
   the session's turn number, called `version`.
3. The edge handles the request first. Anubis checks the browser's challenge
   cookie; a browser without one must first solve a short challenge. APISIX
   attaches a visitor identity and counts the turn against per-visitor,
   per-network and site-wide quotas.
4. The website gateway forwards the request to the BFF. The BFF checks the
   origin, the visitor identity and the session token. It marks the session
   busy and checks that `version` matches the session's current turn. A retried
   or out-of-order turn therefore cannot overwrite a newer one.
5. The BFF builds the private request. It adds the saved search state, such as
   the current topic and conditions. It sends the request to `POST /v1/turn` on
   the Conversation API, with the service API key.
6. The Conversation API waits for a place in its fair queue. Each visitor can
   have one turn waiting or running, and each source network holds at most one
   waiting place, so one network cannot fill the line. If the line is full,
   the API runs a *plain search* instead: it searches the raw text with the
   index and the CPU embedding model only, and marks the reply as degraded.
   When even that has no room, the BFF returns `429` with a retry hint.
7. The scope model checks that the text asks for datasets. The answer model
   reads the text at the same time. Only a request that both refuse as
   off-topic or unsafe gets a short refusal. An off-topic first turn also gets
   a one-click "search anyway" option. If the answer model finds that the
   person writes about hurting themselves, the site shows a fixed text with
   phone numbers for help instead of a search.
8. A program finds the times, places, formats and other conditions in the text
   and numbers them. The answer model never writes a condition. It says whether
   the text starts a new search or changes the one before, names the topic, and
   says what each number does, such as "must match" or "leave out". If a
   condition is unclear or contradicts another one, it isn't used, and a notice
   names it. If nobody could tell what data is wanted, the site asks.
9. The API commits the checked conditions into a new search state.
10. Retrieval runs two searches in OpenSearch: keyword search (BM25) and vector
    search over embeddings. Both apply the same time, format and withdrawal
    filters inside the index. *Reciprocal rank fusion* (RRF) then merges the
    ranked lists. Each dataset scores the sum of `1 / (60 + rank)` over every
    list it appears in, so a dataset ranked well by both searches rises.
11. The reranker reorders the top candidates. A *reranker* is a model that
    reads the query together with each candidate and scores how well they
    match. If it is busy or too slow, the fused order stands.
12. The API returns the cards, the new state and any notices. The BFF saves the
    state in the session, keeps only the public fields and replies to the
    browser.

### The overview

1. When a turn returns relevant cards, the BFF saves an overview request in the
   session. The browser then calls `POST /api/overview` with only the turn
   number and a language. It cannot choose which datasets to summarize.
2. The BFF waits in a short fair line, allowing one overview per turn, and
   calls `POST /v1/overview`.
3. The answer model picks the cards that fit the request and explains in a few
   words what each dataset holds.
4. The API keeps one sentence of the explanation. It checks it for contact
   details, links and titles of other listed datasets, and for numbers,
   formats and names that the catalog record lacks. It does not check the
   meaning. It then writes the sentence: the title, period and formats come
   from the catalog, the explanation from the model. The reply has at most
   three sentences.

The [Conversation API reference](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/API.md)
describes both requests field by field.

## Components and boundaries

| Component | What it does |
| --- | --- |
| React app | Shows the search box, progress, condition chips, cards and the overview. |
| Edge | Nginx limits connections and request rates. Anubis checks browsers. APISIX attaches visitor identities and counts quotas in its own Redis. |
| Website gateway | Nginx serves the built React files. It forwards `/api/*`, `/healthz` and `/trace-policy.json` to the BFF. |
| BFF | Owns search sessions, checks the origin and visitor identity, and limits every reply to a fixed set of public fields. |
| Session Redis | Stores search sessions. A session expires 30 minutes after it opens and allows up to 20 turns. |
| Conversation API | Plans each turn, runs retrieval and ranking, and writes checked overviews. The BFF sends the search state with each turn; the API keeps only short-lived caches. |
| Models | The scope model, the answer model, the reranker and the query embedding model. Each runs in its own container. |
| OpenSearch | Holds the catalog index for keyword and vector search. |

### Why a website server between the page and the API

The page could call the Conversation API directly, but then every browser would
need its key, and anyone could read the key there. The website server keeps the
key. It also remembers the search of each visitor, so the page can't send
invented conditions, and it decides which fields of a reply may leave the site.
The API in turn doesn't need to know anything about browsers.

### Who holds which credentials

| Holder | Credentials | Used to |
| --- | --- | --- |
| Browser | A session token and an Anubis cookie | Identify its session to the BFF and pass the edge check |
| APISIX | The edge key, the quota Redis password and a secret for visitor identities | Mark requests that passed the edge and count quotas |
| BFF | The service API key, the session Redis password and the edge key | Call the Conversation API, store sessions and confirm that identity headers came from the edge |
| Conversation API | The service API key and an OpenSearch account that may only search its own index | Accept calls only from the BFF and query the index |
| Catalog refresh | An OpenSearch admin account, the service API key and a Kubernetes account that may create standby workloads and patch the API Service | Build and verify a standby slot, then switch traffic to it |

### What the browser can and cannot reach

The browser can reach only the edge. Through it, the browser gets the React
files and the BFF's public routes: `/api/access`, `/api/session`, `/api/turn`,
`/api/overview`, `/api/interactions`, `/healthz` and `/trace-policy.json`. The
website gateway answers `404` for `/v1/` paths.

The browser cannot reach the Conversation API, the models, OpenSearch or either
Redis. Two layers enforce this:

- Kubernetes network policies deny all traffic between Pods except listed
  pairs. Only the BFF may connect to the Conversation API, and only the
  Conversation API may connect to the models and OpenSearch.
- The Conversation API requires the service API key on every route except
  `/healthz` and `/metrics`.

See [public entry and quotas](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md)
for the edge design.

## Where the data comes from

The catalog is a snapshot. Results reflect the catalog that is serving, not
the live source, until the next refresh switches to a newer one.

| Stage | What happens |
| --- | --- |
| Metadata sync | `depositarai sync` downloads public metadata from the depositar CKAN API, or reads a saved snapshot. It writes a new sealed bundle and never changes the live index. |
| Resource profiles (optional) | `depositarai profile-resources` downloads selected CSV and PDF files offline. Extractors based on Apache Tika pull out column names and bounded text. A later sync imports a chosen set of profiles into the bundle. Search requests never download or parse files. |
| Catalog build | The catalog writer splits each document's text into chunks and gets a vector for each chunk from the CPU embedding model. It writes complete documents into a new OpenSearch index with the bulk API, and can reuse verified vectors for unchanged documents. |
| Daily refresh | A timer starts the refresh at 19:30 UTC. It syncs the metadata and compares it with the serving bundle. When something searchable changed, it builds a candidate in a standby slot and switches to it. |
| Withdrawals | An hourly check lists datasets that became private or were removed at the source. The API reads this list on every request and drops those datasets, so a takedown applies without a rebuild. |

The index holds dataset descriptions and resource metadata, plus any selected
CSV column names and PDF text with their source files. Results are always whole
datasets. Time and place conditions come from each dataset's coverage metadata,
not from file text. If a dataset gives no dates, a year of the ROC calendar in its
title, such as 114年 (2025), counts as its period. Check the original dataset page for downloads, fields and
terms of use.

### The slot switch

The refresh uses a *blue-green* switch: it starts the new version next to the
old one and then moves traffic in a single step.

1. **Check.** The refresh confirms which slot is serving. If nothing
   searchable changed, it stops. If too many datasets went missing or changed
   at once, it pauses for a maintainer instead of building.
2. **Build.** It builds the new bundle and index, then starts a Conversation
   API Deployment for a new slot. The serving slot keeps answering searches.
3. **Verify.** It waits until the new slot reports ready with the expected
   catalog.
4. **Switch.** In a five-minute window that opens at 20:40 UTC, it checks the
   candidate again. It then changes the slot label that the `conversation-api`
   Service selects. A Kubernetes *Service* is a stable name that routes traffic
   to the Pods matching its selector, so this one change moves all new turns.
5. **Confirm or restore.** It verifies the new route. If the switch or that
   check fails, it restores the previous selector. After a successful switch,
   the old slot stays warm until the next refresh retires it.

For the contents of files, see
[summaries of CSV and PDF files](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/RESOURCE_PROFILES.md).
For delays and withdrawn datasets, see
[how fresh the results are](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md).

## How it runs

The site runs on one host, in a single-node k3s cluster. k3s is a small
Kubernetes distribution. One Helm chart in
[`deploy/k3s/chart/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/chart)
describes every workload. A *Helm chart* is a package of Kubernetes templates
and default values. The chart's `workloads.yaml` lists each container's CPU,
memory, ports and mounts. Its templates render the Deployments, Services and
network policies.

| Pod | Containers |
| --- | --- |
| `public-edge` | Nginx, APISIX and Anubis |
| `web-nginx` | The website gateway |
| `web` | The BFF |
| `conversation-api` | The Conversation API for the serving slot |
| `scope-model`, `answer-model`, `reranker` | GPU model servers |
| `filtered-embedding` | The query embedding model, on CPU |
| `opensearch-search` | OpenSearch |
| `session-redis`, `quota-redis` | Session storage and edge quota counters |

Container images are built from
[`deploy/docker/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/docker)
by CI, which scans them and publishes them to GitHub's container registry. A
release downloads them to the node. Model files come from a local model cache,
so serving needs no access to a model registry. The daily refresh and
the hourly withdrawal check run as systemd timers on the host.

[Look after the site](operations.md) has the daily work,
[install the site](operations/install.md) the first start, and
[nightly refresh](operations/nightly-refresh.md) the schedule.

## Design decisions

### Django and DRF, not FastAPI

The HTTP layer stays on Django. User login may be needed later, and Django's
built-in authentication fits that case. Both services share one HTTP layer in
`src/depositarai/http_server/`. Their views are `async` through ADRF, so slow model calls keep
their timeouts and can be cancelled. The maintainer recorded this decision on
[#838](https://github.com/ThreeMonth03/depositarAI/issues/838).

### REST and a BFF, not GraphQL

The site has one first-party client and a handful of endpoints. A search turn
is an expensive action that runs several models, not a flexible data query.
The edge counts quotas per path, and the BFF returns a fixed set of public
fields. A single GraphQL endpoint would hide that per-path structure and would
need its own query cost limits.

### No database yet

The service has no relational database and no Django models. Each kind of data
already has a store that fits it:

- the catalog lives in sealed bundles and OpenSearch;
- sessions and edge quotas live in Redis;
- logs and metrics go to the observability stack.

If user login arrives, the plan recorded on #838 is PostgreSQL with the Django
ORM and `django.contrib.auth`.

### Local models only

Every serving model runs on the product host, and no external model API
receives visitor text. The project does not serve models made by Chinese
developers or built on their weights.

| Role | Model | Developer |
| --- | --- | --- |
| Scope check | Ministral 3 | Mistral AI |
| Planning, translation and overviews | gpt-oss 20B | OpenAI |
| Embeddings | EmbeddingGemma 2 (270M) | Google |
| Reranking | Llama Nemotron Rerank 1B v2 | NVIDIA |

The pinned model identities live in
[`src/depositarai/model_policy.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/model_policy.py),
[`src/depositarai/catalog/embedding.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/embedding.py)
and [`src/depositarai/reranker/contract.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/reranker/contract.py).

### Pydantic for validation, not DRF serializers

Request and response shapes are Pydantic models, and the code has no DRF
serializers. Pydantic was already in use across the codebase, and its models
produce JSON Schema. The BFF builds its private requests with the same Pydantic
classes that the Conversation API validates, so one definition covers both
sides of that contract. This decision is also recorded on #838.

## Where to read next

| To learn | Read |
| --- | --- |
| How to trace a request through the code | [Reading the code](reading-the-code.md) |
| Which file owns each step | [Code map](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CODE_MAP.md) |
| The private API's requests and replies | [Conversation API](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/API.md) |
| The browser's HTTP contract | [Search website](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/SEARCH_WEBSITE.md#browser-http-contract) |
| How a message becomes search conditions | [The steps with an example](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CONVERSATION_PLANNING.md) |
| Setup, tests and checks | [Development](development.md) |

[Handbook home](index.md) · [Search datasets](using-search.md)
