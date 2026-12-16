# Technical reference

Start with the [handbook](guide/index.md) to use, deploy, or develop depositar AI.
This index links developers and maintainers to configuration details and
component contracts. Each procedure and contract has one primary reference.

## Deployment and data management

| Topic | Reference |
|---|---|
| Product configuration and CLI | [Product lifecycle](development/PRODUCT_LIFECYCLE.md) |
| Docker and website configuration | [Deployment directory](../deploy/README.md), [website configuration](SEARCH_WEBSITE.md) |
| Office HTTPS | [VM edge](guide/operations.md#office-edge-tls) |
| Model and retrieval services | [Private runtime](development/PRIVATE_RUNTIME.md) |
| Development candidates that share models | [Shared backend](development/SHARED_BACKEND.md) |
| Existing frontend monitoring receipts | [Interpreting alerts](development/FRONTEND_MONITORING.md) |
| Catalog reuse and metadata comparison | [Catalog cache](development/CATALOG_CACHE.md), [sync and candidate indexing](development/PRODUCT_LIFECYCLE.md#metadata-%E8%88%87%E5%80%99%E9%81%B8%E7%B4%A2%E5%BC%95) |
| Data freshness, removals, and scheduled checks | [Data freshness and removals](development/DATA_FRESHNESS.md) |
| Offline CSV and PDF extraction and caching | [Resource profiles](development/RESOURCE_PROFILES.md) |
| Scheduling shared work on one host | [Private job queue](development/JOB_QUEUE.md) |
| Resuming vector generation and recovering from failures | [Catalog build](development/VECTOR_PASSES.md) |
| Product packages and source handoff | [Product restore](development/PRODUCT_RESTORE.md), [source package](development/SOURCE_PACKAGE.md) |
| Model and index storage | [Model storage and recovery](MODEL_STORAGE_AND_RECOVERY.md) |
| Visitor verification and public ingress | [Public access](development/PUBLIC_ACCESS.md) |
| Search capacity, queuing, and load testing | [Search capacity](development/SEARCH_CAPACITY.md) |

## API and code maintenance

| Topic | Reference |
|---|---|
| Private search HTTP contract | [Conversation API](API.md) |
| Parsing, validating, and committing conversational search conditions | [Conversation planning](development/CONVERSATION_PLANNING.md) |
| Search condition regressions and result checks | [Search quality](development/SEARCH_QUALITY.md) |
| Voluntary test traces and private maintenance | [Search traces](development/SEARCH_TRACES.md) |
| Browser sessions and the BFF | [Search website](SEARCH_WEBSITE.md) |
| Code responsibilities and dependency direction | [Search](../search/README.md), [API](../search/api/README.md), [catalog](../search/catalog/README.md), [operations](../search/operations/README.md) |
| Search and feedback events | [Event fields and configuration](development/app-events.md) |
| Shared modules and packaging | [Module boundaries](development/SOURCE_REFACTOR.md), [repository layout](development/REPOSITORY_LAYOUT.md) |
| Code and documentation style | [Style guide](../STYLE.md) |
| CI operation and timing diagnosis | [CI performance](development/CI_PERFORMANCE.md) |

## Product behavior and design

| Topic | Reference |
|---|---|
| Interaction and visual design | [Interaction design](SEARCH_WEBSITE_UX.md), [branding](SEARCH_WEBSITE_BRANDING.md) |
| Dates and calendars | [Calendar rules](SEARCH_WEBSITE_CALENDAR.md), [relative time](SEARCH_RELATIVE_TIME.md), [lunar dates in text search](SEARCH_LUNAR_TEXT_SEARCH.md) |

See the relevant contract or architecture page for current trade-offs and
limits. Use Git and pull requests for past implementations, experiments, and
measurements.
