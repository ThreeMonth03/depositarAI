# The programs of an operator

`python3 scripts/depositarai.py --help` lists the commands. What an operator does with them is in the
[operations guide](../../../docs/guide/operations.md). The table says where their code is:

| Command | Code |
| --- | --- |
| `sync` | [lifecycle.py](lifecycle.py) and [metadata_sync/](metadata_sync/sync.py) |
| `stage-catalog` | [catalog/existing_service.py](catalog/existing_service.py) |
| `first-catalog` | [first_catalog.py](first_catalog.py) |
| `k3s-refresh` | [deployment/refresh/run.py](deployment/refresh/run.py) |
| `k3s-difference` | [deployment/refresh/difference.py](deployment/refresh/difference.py) |
| `k3s-visibility` | [deployment/refresh/visibility.py](deployment/refresh/visibility.py) |
| `profile-resources` | [documents/controller.py](documents/controller.py) |
| `prepare-search-models` | [models/preparation.py](models/preparation.py) |
| `edge-tls` | [deployment/edge_tls_cli.py](deployment/edge_tls_cli.py) |
| `index-tls` | [deployment/opensearch_tls.py](deployment/opensearch_tls.py) |
| `notice` | [deployment/notice.py](deployment/notice.py) |
| `measure-search-capacity` | [capacity.py](capacity.py) |
| `check-search-quality` | [evaluation/quality.py](evaluation/quality.py) |
| `search-traces` | [../trace/cli.py](../trace/cli.py) |
| The [test of the models](../../../docs/REFERENCE.md#test-the-models) | [shared/check_models.py](shared/check_models.py) |
| A release, `make release` | [deployment/release/run.py](deployment/release/run.py) |

The program of the website and the search API never import this package.
