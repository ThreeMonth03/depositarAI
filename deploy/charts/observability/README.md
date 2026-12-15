# Product observability

Include this chart in the k3s release namespace when the retention policy,
storage, and authorized Grafana access are ready. The chart uses ClusterIP
services and accepts internal observability traffic through a NetworkPolicy.
Use authenticated Kubernetes port forwarding for Grafana access or have the
administrator provision an authenticated private route. Grafana access
includes both restricted Loki data sources.

## Data and storage

| Layer | Default age limit | Default hard volume budget | Content |
| --- | --- | --- | --- |
| Prometheus | No time expiry | 16 GiB | Aggregate turn quality, fixed refusal and outcome categories, interactions, latency, application queue drops, and country counts |
| Q&A Loki | 365 days | 24 GiB | Versioned turn, click, and feedback events from the API and BFF |
| Access Loki | 180 days | 16 GiB | Edge traffic with country, IP and user agent, phase 3 block decisions, and APISIX denials |
| Grafana state | Managed locally | 2 GiB | Users, configuration and alert state |

Retention is expressed in days and can be set per environment. Set
`metrics.retentionDays` to zero for no time expiry. Prometheus removes the
oldest blocks at 85 percent of its budget, leaving room for head blocks
and the write-ahead log. The access volume holds raw client data for its
configured window. The surviving country series contain only totals.

Each Loki instance has its own volume, compactor and ingestion rate and burst
limits. At 70 percent usage, a sidecar starts reducing the effective age limit
in 15-minute steps down to 24 hours. Loki's compactor expires the oldest data
first and manages the index updates. The configured age is restored below
55 percent. The hard volume cap still applies during compaction and if the
most recent day fills the volume. Watch Loki ingestion errors and volume
usage when changing limits.

Create a storage class backed by individually bounded filesystems or quotas
reported by the filesystem. Each mount is checked on startup against its
budget. A normal local-path claim on a shared unbounded filesystem cannot
enforce the requested capacity. Provision and monitor each layer's volume
independently. Stateful claims are retained through scale-down and release
removal.

## Inputs and handoff

- Preload the digest-pinned images into the on-premises runtime. The chart
  uses `imagePullPolicy: Never`. Use a site values file to select the bounded
  storage class, product pod label selector, and existing Grafana credentials
  secret with an `admin-password` key. Alloy watches only the release namespace
  and reads the selected product containers' logs.
- For the raw Q&A policy, enable `DEPOSITAR_APP_EVENTS_RAW_TEXT=1` on the
  producers once approved. Phase 1 always masks recognized contact and ID
  patterns in the separate analysis fields. The raw volume and local
  container logs require the approved access and rotation controls.
- For country and client access collection, use the phase 3 entry renderer
  with `observability_access=true` after the storage and privacy controls
  are ready. The country dashboard counts observed requests, including
  the samples retained during throttling. The geographic filter metric
  counts turns with an applied place.
- Optionally provide `grafana.alertRulesConfigMap` containing the provisionable
  rules from `deploy/config/public-entry/abuse-alerts.yaml`. It uses the
  `observability-access` data source and needs a private notification contact.
  Keep logs and query text out of notifications and acceptance evidence.

## Country database update

The default is DB-IP Country Lite, December 2026, licensed CC BY 4.0.
Obtain the next monthly Country Lite MMDB archive from the provider's public
download page. Access requires no account. Keep the upstream archive name
and acquisition record in the private operator inventory.

Decompress it to `country.mmdb` and compute SHA-256 over that file. Stage it
read-only in a new local claim and record the claim name, edition and digest in
the release values. Update the chart defaults together when advancing the
default edition. The collector init container verifies the pin before
reading traffic. Use the previous claim and digest together for rollback.
Country lookup uses the mounted database and produces `ZZ` when the
address cannot be mapped.

## Offline checks

Run the chart tests with Helm and kubeconform available locally.
`promtool`, `alloy`, and `loki` can also check their rendered configuration
when their binaries are available. The tests use the vendored schemas,
a synthetic database byte fixture for the digest check, and static dashboard
JSON. They do not make deployment requests.

With local `alloy` and `loki` binaries on PATH, run the abuse alert fixture
from the repository root. It evaluates the provisioned queries against
synthetic events in disposable loopback processes.

```sh
python3 -B -m unittest -v tests.integration.public_entry.test_abuse_alerts
```
