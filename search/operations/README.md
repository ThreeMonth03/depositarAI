# Product operations domain

`scripts/depositarai.py` launches the product CLI owned by [cli.py](cli.py).
Operations code prepares and verifies
metadata, catalogs, model services, releases and entry points with source-bound
receipts. For first private activation on a host with Docker, GPUs and models
already prepared, use `up-private` as described in the
[operations guide](../../docs/guide/operations.md). Granular commands remain for
diagnosis and explicit staged operations;
[PRODUCT_LIFECYCLE.md](../../docs/development/PRODUCT_LIFECYCLE.md) owns their
prerequisites, side effects and incomplete installer boundaries.

| Source | Responsibility |
|---|---|
| [cli.py](cli.py) | Argument parsing, command dispatch, safe diagnostics and exit codes |
| [config.py](config.py), [doctor.py](doctor.py) | Validate operator configuration and perform read-only preflight |
| [state.py](state.py), [lifecycle.py](lifecycle.py) | Private state, operation locks/receipts, metadata lifecycle and first private activation orchestration |
| [local_status.py](local_status.py) | Local preparation/activation records and recovery reasons; never live service health |
| [refresh.py](refresh.py) | Compose refresh preflight and per-run receipts; `lifecycle.refresh_catalog` runs the existing steps |
| [refresh_policy.py](refresh_policy.py) | Refresh change limits, diff review and busy receipts shared by both runtimes |
| [metadata/](metadata/sync.py) | Public source acquisition, bounded sync and metadata cache |
| [documents/](documents/controller.py) | Selected CSV/PDF acquisition, private content/profile caches and isolated resource extraction; no catalog activation |
| [jobs/queue.py](jobs/queue.py), [profiles.py](jobs/profiles.py), [execution.py](jobs/execution.py) | Private Pueue submission and durable job state, frozen fixed profiles, and native command/evidence adapters; domain commands retain their locks and runtime authority |
| [jobs/archive.py](jobs/archive.py), [sources.py](jobs/sources.py) | Archive one verified idle job and preserve a verified Git bundle before removing its owned source worktree; archived IDs retain their original evidence |
| [metadata/storage.py](metadata/storage.py) | Metadata/catalog private receipt IO, with the existing 4 MiB record limit and `SyncError` contract |
| [catalog/](catalog/execution.py) | Sealed source preparation, CPU runtime, import/reconciliation, permissions, projection, vector passes and leases |
| [catalog/commands.py](catalog/commands.py) | Catalog text-command runner and stdout validation; command selection and runtime authority stay with callers |
| [deployment/](deployment/composition.py) | Images/models, private release, gateway activation, product packages and offline restore |
| [payload/](deployment/payload/collect.py) | Product collection, closed manifest policy, archive validation, export and offline restore |
| [images/](deployment/images/staging.py) | Product image staging, controlled builds and completed source/image evidence; shared COPY/source contracts remain in source_bundle.py |
| [images/retention.py](deployment/images/retention.py) | Retire staged sources that no state record names, keeping every source a reader of completed evidence uses |
| [candidate/](deployment/candidate/controller.py), [batch/](deployment/candidate/batch/execution.py) | Shared-model CPU candidates, independently verified catalog authority and bounded private case capture |
| [frontend/](deployment/frontend/policy.py) | CPU development website admission, trace mounts and retained monitor receipt handling |
| [office_edge.py](deployment/office_edge.py), [office_edge_config.py](deployment/office_edge_config.py), [edge_tls_ssh.py](deployment/edge_tls_ssh.py) | Office HTTPS listener verification, maintenance, configuration and reverse transport |
| [edge_tls_assets.py](deployment/edge_tls_assets.py), [edge_tls.py](deployment/edge_tls.py) | Shared mTLS origin assets and legacy Docker origin sealing and ownership |
| [release/controller.py](deployment/release/controller.py), [runtime.py](deployment/release/runtime.py), [probe.py](deployment/release/probe.py) | Private CPU release startup and completed-release verification; startup owns model and HTTP acceptance |
| [gateway/preparation.py](deployment/gateway/preparation.py), [activation.py](deployment/gateway/activation.py) | Verify completed release authority without restarting services or repeating model acceptance; prepare routes and verify the routed website at first activation |
| [gateway/runtime.py](deployment/gateway/runtime.py), [probe_runtime.py](deployment/gateway/probe_runtime.py) | Routing profile and bounded loopback HTTP acceptance; probes do not grant routing authority |
| [deployment/runtime_docker.py](deployment/runtime_docker.py) | Shared local Docker client with fixed CLI environment, command/output accounting, client guards and bounded project container/network inventories; controllers retain runtime authority |
| [deployment/process_identity.py](deployment/process_identity.py) | Pure process-start digest shared by inference, CPU release and gateway proofs; callers validate snapshots and own restart and acceptance policy |
| [deployment/images/authority.py](deployment/images/authority.py) | Read and authenticate completed source/image evidence against the caller's source plan; no runtime mutation or GPU/model policy |
| [public_entry/profile.py](deployment/public_entry/profile.py), [host.py](deployment/public_entry/host.py) | Optional APISIX visitor entrance configuration and atomic private-material preparation |
| [public_entry/preflight.py](deployment/public_entry/preflight.py), [updates.py](deployment/public_entry/updates.py) | Private-backend admission and paired CPU website startup, update and manual rollback, retaining Redis quotas |
| [shared/](shared/private_io.py) | Private IO, bounded HTTP/JSON, process-pipe capture, source identity and runtime probes |

The CLI loads a command's domain when dispatching it. Help and argument parsing
do not import product configuration or deployment controllers. CLI tests
import `search.operations.cli` directly; the launcher only locates the
repository and invokes `main`.

## Retained k3s entry points

| Invoked command or job | Source path |
|---|---|
| Refresh timer and `--rollback` | [k3s_refresh.py](deployment/k3s_refresh.py) via [scripts/k3s_refresh.py](../../scripts/k3s_refresh.py) |
| Visibility timer and manual withdrawal or restoration | [k3s_visibility.py](deployment/k3s_visibility.py) via [scripts/k3s_visibility.py](../../scripts/k3s_visibility.py) |
| Model storage, workload ownership and GPU preflight | [k3s_preflight.py](deployment/k3s_preflight.py) |
| `depositarai notice --kubeconfig … --namespace … set\|show\|clear` | [cli.py](cli.py) dispatches to [k3s_notice.py](deployment/k3s_notice.py) |
| Chart seed Job with `depositarai stage-catalog --existing-service …` | [cli.py](cli.py) dispatches to [catalog/existing_service.py](catalog/existing_service.py) and the shared writer |

The preflight still reads Kubernetes, Docker and host ownership evidence.
The Docker evidence covers foreign workloads while the runtimes coexist.
The catalog path still imports mixed modules required by the pinned recipe,
including the existing model-volume module. Its Docker probe loads when
the legacy volume operation calls it.

The CLI keeps `--config … notice`, `--config … refresh-catalog` and
`--config … stage-catalog` available through their original options.
The k3s notice continues to use the shared record validation in
[site_notice.py](../web/site_notice.py).

The [checkout dependency tests][entrypoint-check] trace imports from the
retained roots and run their fixture commands in fresh interpreters that
reject Compose-operator imports. The static trace allows named edges in
mixed catalog and config modules for the legacy commands. The runtime tests
also check those edges when the k3s commands exercise the same modules.

[entrypoint-check]: ../../tests/unit/deployment/test_product_module_boundaries.py

## Shared operation contracts

CLI and lifecycle orchestration depend on domain modules. Sealed bundle and embedding contracts live in [search/catalog](../catalog/README.md); this operations domain
owns host preparation and runtime authority. Shared IO and metadata
acquisition must not depend on deployment controllers. Deployment code such as
[release/runtime.py](deployment/release/runtime.py) consumes verified catalog
state and uses [catalog/client_lease.py](catalog/client_lease.py) to verify leases.
The lease verifier imports deployment helpers from
[session_store.py](deployment/session_store.py) for project and network names and
[source_bundle.py](deployment/source_bundle.py) for image environment parsing.
A failed or uncertain receipt does not grant runtime authority, and a cached
catalog still undergoes compatibility and actual-runtime verification.
Shared HTTP types live in `search.transport.http`. Package initializers contain
documentation; callers import implementations from their owning modules.
Private service-key reads use [search/secrets.py](../secrets.py), separate from
operator receipt IO. Neither primitive depends on an API app or controller.
Data-producing source bytes remain bound to the catalog recipe. Review data
compatibility when changing them; do not relabel retained data as a new app version.

[bounded_process.py](shared/bounded_process.py) captures both pipes of an already
created process, enforces their combined byte cap and performs process-group
cleanup even if selector creation or closing fails. `images.build._run` and
`source_bundle._runner` retain process creation, environment/umask and final-wait
error handling; workflow budgets stay with their callers. API workers keep their
separate subprocess contract.
`runtime_docker.Docker` owns the shared runtime client. Release, gateway and
inference controllers use this client while retaining their own authority rules.
`images.authority.read_completed_images` reads source-bound staging/build receipts;
reading them does not prove that a deployment is running or healthy.
`catalog.commands` owns the text-command runner and its 4 MiB UTF-8 stdout check.
Metadata receipt IO belongs to storage; product-state schemas and image receipt
rules retain their own domains. Use these owners directly when updating callers,
rather than adding aliases for retired paths or test patches.

The package initializer contains documentation only. Import configuration from
`search.operations.config` and other domains explicitly, for example
`from search.operations.deployment.public_entry import profile`. Importing the
package does not load host configuration or start services.
Keep security checks at their actual trust boundaries rather than merging
similar-looking catalog, gateway and public-entry validators.

File and package names follow the [naming rules](../../STYLE.md#file-and-directory-names).

Tests are split into [operations](../../tests/unit/operations/),
[catalog](../../tests/unit/catalog/) and [deployment](../../tests/unit/deployment/)
policy/failure cases. [tests/integration/](../../tests/integration/) covers rendered
Compose and isolated real OSS bootstrap, update and manual rollback. Use existing
gates from [CI](../../.github/workflows/ci.yml); unit receipts alone do not prove a
live deployment is healthy.
Public-entry unit tests mirror the source domain in
[deployment/public_entry/](../../tests/unit/deployment/public_entry/); real OSS
cases live in [integration/public_entry/](../../tests/integration/public_entry/).
Gateway and private-release unit tests likewise live in
[deployment/gateway/](../../tests/unit/deployment/gateway/) and
[deployment/release/](../../tests/unit/deployment/release/).
Standalone frontend unit tests live in
[deployment/frontend/](../../tests/unit/deployment/frontend/).
Shared-model candidate and batch unit tests live in
[deployment/candidate/](../../tests/unit/deployment/candidate/).

Follow [private runtime](../../docs/development/PRIVATE_RUNTIME.md),
[catalog reuse](../../docs/development/CATALOG_CACHE.md),
[offline restore](../../docs/development/PRODUCT_RESTORE.md) and
[public access](../../docs/development/PUBLIC_ACCESS.md) for operational detail.
Public-entry update/rollback manages the separate CPU entrance; it does not
implement full-product catalog/model update or rollback.
