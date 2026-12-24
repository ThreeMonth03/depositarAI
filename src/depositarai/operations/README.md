# Product operations domain

`scripts/depositarai.py` launches the product CLI owned by [cli.py](cli.py).
See [Install the site](../../../docs/guide/operations/install.md) for how a site and
[its catalog](../../../docs/guide/operations/install.md#build-the-catalog) are made.
The CLI also syncs metadata offline and keeps receipts of each run.

| Source | Responsibility |
|---|---|
| [cli.py](cli.py) | Argument parsing, command dispatch, safe diagnostics and exit codes |
| [state.py](state.py), [lifecycle.py](lifecycle.py) | The `sync` command: private state, lock, receipts and metadata candidate |
| [first_catalog.py](first_catalog.py) | The two steps around the first index of a new site: copy the metadata, and create the read-only user |
| [refresh_policy.py](refresh_policy.py) | Refresh change limits, diff review and busy receipts shared by both runtimes |
| [metadata_sync/](metadata_sync/sync.py) | Public source acquisition, bounded sync and metadata cache |
| [documents/](documents/controller.py) | Selected CSV/PDF acquisition, private content/profile caches and isolated resource extraction; no catalog activation |
| [metadata_sync/storage.py](metadata_sync/storage.py) | Metadata/catalog private receipt IO and bundle manifests, with the existing 4 MiB record limit and `SyncError` contract |
| [catalog/](catalog/existing_service.py) | Build a catalog on k3s: writing documents, copying vectors, checking the index and its query account |
| [deployment/](deployment/chart_assets.py) | The files that the chart gets, certificates, the notice, the public entry and the office HTTPS |
| [deployment/release/](deployment/release/run.py) | A release: its settings, the checks before it, the Helm transaction and the check of the version that runs |
| [deployment/trial/](deployment/trial/run.py) | The trial on one machine: the checks, the downloads, the passwords, the build of the index and the removal |
| [deployment/refresh/](deployment/refresh/run.py) | The nightly refresh with its record, and the hourly check of the datasets |
| [office_edge_config.py](deployment/office_edge_config.py), [edge_tls_ssh.py](deployment/edge_tls_ssh.py) | Office HTTPS listener configuration and reverse transport |
| [edge_tls_assets.py](deployment/edge_tls_assets.py) | Shared mTLS settings for the k3s origin and office VM listener |
| [public_entry/profile.py](deployment/public_entry/profile.py) | Limits of the quotas and the allowlist that a site sets in Helm |
| [shared/](shared/bounded_json.py) | Bounded HTTP/JSON, process-pipe capture, source identity and runtime probes |

The CLI loads a command's domain when dispatching it. Help and argument parsing
do not import deployment controllers. CLI tests
import `depositarai.operations.cli` directly; the launcher only locates the
repository and invokes `main`.

## Retained k3s entry points

| Invoked command or job | Source path |
|---|---|
| Refresh timer and `--rollback` | [refresh/run.py](deployment/refresh/run.py) as `depositarai k3s-refresh` |
| Refresh record | [refresh/status.py](deployment/refresh/status.py) |
| Catalog file for download, after a refresh | [refresh/export.py](deployment/refresh/export.py) |
| Heartbeat timers on the host and the office VM | [scripts/operations/heartbeat.py](../../../scripts/operations/heartbeat.py) |
| Visibility timer and manual withdrawal or restoration | [refresh/visibility.py](deployment/refresh/visibility.py) as `depositarai k3s-visibility` |
| Model storage, workload ownership and GPU preflight | [release/preflight.py](deployment/release/preflight.py) |
| `depositarai notice --kubeconfig … --namespace … set\|show\|clear` | [cli.py](cli.py) dispatches to [notice.py](deployment/notice.py) |
| Chart seed Job with `depositarai stage-catalog --existing-service …` | [cli.py](cli.py) dispatches to [catalog/existing_service.py](catalog/existing_service.py) and the shared writer |

The preflight still reads Kubernetes, Docker and host ownership evidence.
The Docker evidence covers other workloads on the same host.

The k3s notice continues to use the shared record validation in
[site_notice.py](../website_backend/site_notice.py).

## Shared operation contracts

CLI and lifecycle orchestration depend on domain modules. Sealed bundle and embedding contracts live in [src/depositarai/catalog](../catalog/README.md); this operations domain
owns host preparation and runtime authority. Shared IO and metadata
acquisition must not depend on deployment controllers.
A failed or uncertain receipt does not grant runtime authority, and a cached
catalog still undergoes compatibility and actual-runtime verification.
Shared HTTP types live in `depositarai.transport.http`. Package initializers contain
documentation; callers import implementations from their owning modules.
Private service-key reads use [src/depositarai/secrets.py](../secrets.py), separate from
operator receipt IO. Neither primitive depends on an API app or controller.
Data-producing source bytes remain bound to the catalog recipe. Review data
compatibility when changing them; do not relabel retained data as a new app version.

[bounded_process.py](shared/bounded_process.py) captures both pipes of an already
created process, enforces their combined byte cap and performs process-group
cleanup even if selector creation or closing fails. Its callers create the
process, choose its environment and handle its exit. API workers keep their
separate subprocess contract.
Metadata receipt IO belongs to storage; product-state schemas retain their
own domain. Use these owners directly when updating callers,
rather than adding aliases for retired paths or test patches.

The package initializer contains documentation only. Import each domain
explicitly, for example
`from depositarai.operations.deployment.public_entry import profile`. Importing the
package does not start services.
Keep security checks at their actual trust boundaries rather than merging
similar-looking catalog, gateway and public-entry validators.

File and package names follow the [naming rules](../../../STYLE.md#file-and-directory-names).

Tests are split into [operations](../../../tests/operations/),
[catalog](../../../tests/catalog/) and [deployment](../../../tests/deployment/)
policy/failure cases. [tests/integration/](../../../tests/integration/) runs the real
OSS services in isolated containers. Use existing gates from [CI](../../../.github/workflows/ci.yml); unit receipts alone do not prove a
live deployment is healthy.
Public-entry unit tests mirror the source domain in
[deployment/public_entry/](../../../tests/deployment/public_entry/); real OSS
cases live in [integration/public_entry/](../../../tests/integration/public_entry/).

Follow [catalog reuse](../../../docs/development/CATALOG_CACHE.md) and
[public access](../../../docs/development/PUBLIC_ACCESS.md) for operational detail.
Public-entry update/rollback manages the separate CPU entrance; it does not
implement full-product catalog/model update or rollback.
