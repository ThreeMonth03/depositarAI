# Architecture

depositar AI separates website interaction, search processing, and data
preparation. Users submit searches through the website. Its backend for
frontend (BFF) maintains temporary search conditions. The private
Conversation API coordinates retrieval and calls local models.

The BFF and Conversation API use Django and Django REST Framework. HTTP views
handle requests and responses, while separate Python modules handle
conversation, conditions, and retrieval. Async views use ADRF to preserve
timeouts and cancellation for model calls and other upstream requests. Both
services share HTTP infrastructure. The BFF handles browser identity and the
Conversation API uses private service credentials.

## How one search works

1. The React website sends a question or follow-up through the website gateway
   to the BFF.
2. The BFF retrieves the temporary search state, including the topic, coverage
   period, and formats.
3. The Conversation API interprets the current turn and validates its conditions.
   It asks for clarification if the request is ambiguous.
4. OpenSearch applies the same time and format filters to lexical and vector
   retrieval before returning candidates.
5. Haystack uses reciprocal rank fusion (RRF) to combine the ranked lists. The
   configured reranker reorders candidates before the API returns dataset cards.
6. In a separate request, the Conversation API asks the local LLM to summarize
   eligible cards and checks the overview against their metadata.

## Component responsibilities

| Component | Responsibility |
| --- | --- |
| React website | Accepts queries and displays progress, condition chips, and results for each turn. |
| Website gateway and BFF | Nginx serves and proxies website requests. The BFF manages temporary search state and calls the private API on the browser's behalf. |
| Conversation API | Interprets new searches and follow-ups, validates conditions, and coordinates retrieval and ranking. |
| OpenSearch and Haystack | OpenSearch stores the catalog index and runs bounded lexical and vector retrieval. Haystack RRF combines rankings. |
| Catalog build tools | Split archived text, generate embeddings through CPU Ollama, and use the OpenSearch bulk API to write and verify complete documents. |
| Local models and reranker | Interpret search intent, organize conditions, reorder candidates, and generate card-grounded overviews. |

The browser calls the website's `/api/session`, `/api/turn`, and
`/api/overview`. The BFF calls the private `/v1/turn` and `/v1/overview`
endpoints. Only server-side components hold service credentials.

## Where the data comes from

| Stage | Output and boundary |
| --- | --- |
| Metadata sync | `sync` downloads public metadata or reads a snapshot. It can import selected existing resource profiles. Source file downloads and parsing happen separately. |
| Offline resource profiling | `profile-resources` extracts selected CSV column names and bounded PDF text. Import the resulting profiles explicitly. |
| Candidate catalog | Archive metadata and profiles, import them into an isolated index, and generate vectors. The live catalog stays in place during preparation. |
| Activation | The API searches the index bound to its release after a maintainer activates that release. |

Search results reflect the active snapshot. Cards can flag conditions that
source metadata cannot confirm. Check the original dataset page for download
availability, fields, and terms of use.

The index primarily contains dataset descriptions and resource metadata. The
same catalog includes selected CSV column names and PDF text with their source
records. Lexical retrieval, vector retrieval, and the reranker use those bounded
excerpts and return results at dataset granularity. Time and place conditions
are derived independently of resource text.

See [resource profiling](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/RESOURCE_PROFILES.md)
for selection, caching, archiving, and rebuilding.

## Temporary search state and edge access

The BFF stores conditions and outstanding clarification prompts for the next
turn. Native releases use shared Redis for short-lived search state. Compatible
releases and supported service restarts can preserve that state. Start with
fresh conditions after a new search or session expiry.

At the public edge, Anubis verifies browsers and APISIX enforces per-client,
source-network, and site-wide limits. The BFF binds each search session to the
visitor's identity.

Keep models, retrieval services, and administrative operations behind the
website edge. See [deployment and operations](operations.md).

## Maintenance

Maintenance workflows handle data updates, indexing, model preparation, and
service startup. Search requests use the active runtime and catalog.

A daily `refresh-catalog` job can sync sources and activate a validated
catalog. See [daily catalog refresh](operations.md#catalog-daily-refresh) for
installation and troubleshooting.

See [development](development.md) for website, API, and data workflow changes.

[Handbook home](index.md) · [Search datasets](using-search.md)
