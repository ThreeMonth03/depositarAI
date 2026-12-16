# depositar AI

Find depositar datasets in natural language, then refine your topic, time range,
and file formats in conversation.

Search results appear as dataset cards with descriptions, resource formats, and
links to the original records. Follow up with "Use 2020 to 2024 instead" or
"CSV only" to refine the current search.

Search mainly uses dataset metadata. Maintainers can prepare selected CSV column
names and bounded PDF text excerpts offline, then add them to the catalog and
make them available by indexing and activating that catalog. Cards identify the
source files. Searches cover the active catalog. The service supports dataset
discovery and keeps conditions for the current search session. For CSV row
queries, file calculations, and questions about dataset contents, use the
original resources. See the [search guide](docs/guide/using-search.md) for
details.

The data source is public metadata from [depositar](https://data.depositar.io).
This independent search interface is unaffiliated with depositar and has no
official endorsement. Check each original dataset page for its terms of use.

The repository excludes model weights. Obtain the pinned versions before
deployment and follow each model's
[upstream licence and terms](docs/MODEL_STORAGE_AND_RECOVERY.md#%E6%A8%A1%E5%9E%8B%E5%8F%96%E5%BE%97).

## Start here

| Task | Read |
|---|---|
| Learn what the product does and how to use it | [Handbook](docs/guide/index.md), [search guide](docs/guide/using-search.md) |
| Run it on your own host | [Deployment and operations](docs/guide/operations.md) |
| Understand how components work together | [Architecture](docs/guide/architecture.md) |
| Change code or documentation | [Development guide](docs/guide/development.md), [contributing](CONTRIBUTING.md) |

The web and search back ends can run separately. The search API is reachable
through a restricted private connection. Maintainers provide the test URL. To
deploy on your own host, start with
[host and product configuration](docs/guide/operations.md#prepare-product-host),
then follow [first private activation](docs/guide/operations.md#first-private-activation).
See the [development guide](docs/guide/development.md#preview-handbook) for
documentation preview and checks.

## Source code

`web/` contains the React and TypeScript frontend. `search/api/` and
`search/web/` use Django and Django REST Framework for the search API and web
service. `search/operations/` contains data preparation and deployment tools.
[deploy/](deploy/README.md) contains deployment assets.

See the [search source map](search/README.md) for component responsibilities,
the [style guide](STYLE.md) for code and documentation conventions, and the
[technical reference](docs/REFERENCE.md) for API, operations, and design details.
