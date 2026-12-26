# The programs of an operator

`python3 scripts/depositarai.py --help` lists the commands. What an operator does with them is in the
[operations guide](../../../docs/guide/operations.md). The table says where their code is:

| Command | Code |
| --- | --- |
| `agents` | [agents/cli.py](agents/cli.py) |
| `install` | [deployment/install/run.py](deployment/install/run.py) |
| `site` | [deployment/site.py](deployment/site.py) |
| `stage-catalog` | [metadata_sync/stage_catalog.py](metadata_sync/stage_catalog.py) and [metadata_sync/sync.py](metadata_sync/sync.py) |
| `k3s-refresh` | [deployment/refresh/run.py](deployment/refresh/run.py) |
| `k3s-difference` | [deployment/refresh/difference.py](deployment/refresh/difference.py) |
| `withdrawals` | [deployment/refresh/visibility.py](deployment/refresh/visibility.py) |
| `profile-resources` | [documents/controller.py](documents/controller.py) |
| `prepare-search-models` | [models/preparation.py](models/preparation.py) |
| `edge-tls` | [deployment/edge_tls_cli.py](deployment/edge_tls_cli.py) |
| `index-tls` | [deployment/opensearch_tls.py](deployment/opensearch_tls.py) |
| `notice` | [deployment/notice.py](deployment/notice.py) |
| `measure-search-capacity` | [capacity.py](capacity.py) |
| `check-search-quality` | [evaluation/quality.py](evaluation/quality.py) |
| `shared-searches` | [../trace/cli.py](../trace/cli.py) |
| The [test of the models](../../../docs/guide/operations/models.md#test-the-models) | [shared/check_models.py](shared/check_models.py) |
| A release, `make release` | [deployment/release/run.py](deployment/release/run.py) |

The program of the website and the search API never import this package.
