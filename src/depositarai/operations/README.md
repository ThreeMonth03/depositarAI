# The programs of an operator

`python3 scripts/depositarai.py --help` lists the commands. What an operator does with them is in the
[operations guide](../../../docs/guide/operations.md). The table says where their code is:

| Command | Code |
| --- | --- |
| `agents` | [agents/cli.py](agents/cli.py) |
| `install` | [deployment/install/run.py](deployment/install/run.py) |
| `try-fields` | [deployment/try_fields.py](deployment/try_fields.py) |
| `site` | [deployment/site.py](deployment/site.py) |
| `stage-catalog` | [metadata_sync/stage_catalog.py](metadata_sync/stage_catalog.py) and [metadata_sync/sync.py](metadata_sync/sync.py) |
| `k3s-refresh` | [deployment/refresh/run.py](deployment/refresh/run.py) |
| `k3s-difference` | [deployment/refresh/difference.py](deployment/refresh/difference.py) |
| `withdrawals` | [deployment/refresh/visibility.py](deployment/refresh/visibility.py) |
| `profile-resources` | [documents/batches.py](documents/batches.py) |
| `prepare-search-models` | [models/cli.py](models/cli.py) |
| `entry` | [deployment/public_entry/mode.py](deployment/public_entry/mode.py) |
| `request` | [deployment/request.py](deployment/request.py) |
| `visitor-data` | [deployment/release/visitor_data.py](deployment/release/visitor_data.py) |
| `explain-search`, `file-problems`, `catalog-report`, `find-facts` | [deployment/refresh](deployment/refresh/) |
| `edge-tls` | [deployment/edge_tls_cli.py](deployment/edge_tls_cli.py) |
| `index-tls` | [deployment/opensearch_tls.py](deployment/opensearch_tls.py) |
| `notice` | [deployment/notice.py](deployment/notice.py) |
| `measure-search-capacity` | [capacity.py](capacity.py) |
| `check-search-quality` | [evaluation/quality.py](evaluation/quality.py) |
| `shared-searches` | [../trace/cli.py](../trace/cli.py) |
| The [test of the models](../../../docs/guide/operations/models.md#test-the-models) | [shared/check_models.py](shared/check_models.py) |
| A release, `make release` | [deployment/release/run.py](deployment/release/run.py) |

The program of the website and the search API never import this package.
