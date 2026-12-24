# Product observability

For k3s product collection, install a separate release in a private
observability namespace. The product namespace has a default-deny egress
policy. The observability namespace also denies egress by default. The chart
allows cluster DNS, specific release service ports, Alloy's access to the
Kubernetes API, the optional conversation API scrape, and Grafana's reports
to Healthchecks if they are on. The chart uses
ClusterIP services and accepts ingress from its own release pods.
Use authenticated Kubernetes port forwarding for Grafana access or have the
administrator provision an authenticated private route. Grafana access
includes both restricted Loki data sources.

## Data and storage

| Layer | Default age limit | Default hard volume budget | Content |
| --- | --- | --- | --- |
| Prometheus | 13 months (395 days) | 16 GiB | Aggregate turn quality, refusal and outcome categories, interactions, latency, dropped events, country totals and access or abuse counts |
| Q&A Loki | 1 year (365 days) | 24 GiB | Individual turn, click and feedback events. Optional unmasked questions and separately masked analysis fields |
| Access Loki | 6 months (180 days) | 16 GiB | Selected access records and abuse events. When enabled, client IP and User-Agent on edge traffic, with a country label derived locally |
| Grafana state | Annotations up to 7 days, capped by Access Loki | 2 GiB | Users and configuration, plus expiring dashboard, API and alert annotations |

The policy permits collection with finite retention for every data layer.
The table gives the maximum durations. For shorter windows, set the
corresponding `retentionDays` to a positive number of days at or below the
maximum. Prometheus removes the oldest blocks at 85 percent of its budget,
leaving room for the head and write-ahead log. The metrics-only k3s values
inherit the same expiry and set a smaller volume budget. Grafana disables
snapshots and query history so those features cannot keep extra copies.

Each Loki instance has its own volume, compactor and ingestion limits.
Its init container seeds the single tenant (`fake`) with the layer's
retention period. The global limit and query lookback carry the same ceiling.
At 70 percent usage the sidecar reduces the tenant's retention every
15 minutes, down to 24 hours. It restores the configured age below 55 percent.
The compactor removes old index entries and deletes marked chunks
asynchronously. Monitor compactor progress and disk space. Prometheus
expires whole blocks on its own cleanup cycle. Size pressure can shorten
all three windows.

With log collection on, the chart also writes the three periods and
`collectCountry` into the ConfigMap `monitoring-records` in the product
namespace. The website mounts only this object and shows the periods on its
page "Data and privacy". Update this release before the site if you change them.

Alloy looks up country at ingestion and increments counters for observed
requests by country. It also counts selected access and abuse events by
event type and emitting component. These metrics carry no client IP,
User-Agent, request ID or question text. Prometheus scrapes the counters
as traffic arrives, so aggregates continue to be queryable after the raw
access volume expires. They expire with the metrics layer after 13 months.
The country dashboard represents observed requests, including throttled
traffic samples.

In Grafana, open **Defenses by layer** and select **1h**, **24h**, or **7d**
in **Window**. Totals end at the dashboard's selected end time. Nginx and
APISIX publish cumulative counts once per minute, including requests skipped by
audit sampling. APISIX reports visitor, network, and site-wide quotas. Local
Nginx limits share one total. App and gateway panels count observed outcomes,
so collection gaps can affect totals and one request can appear at more than
one layer. The dashboard works with raw access collection off.

Create a storage class backed by individually bounded filesystems or quotas
reported by the filesystem. Each mount is checked on startup against its
budget. A normal local-path claim on a shared unbounded filesystem cannot
enforce the requested capacity. Provision and monitor each layer's volume
independently. Claims survive scale-down and release removal. Keep expiry
running while data on those claims is retained, or remove the data when
retiring the claims. Apply the original record deadlines to any backup
or copy. See the [operations checklist](../../../docs/guide/operations/visitor-data.md)
for the runtime log copies and cutover verification.

## Inputs and handoff

The k3s metrics-only values render Prometheus and Grafana for stack
self-monitoring. To prepare the full k3s profile, render
`deploy/k3s/values-observability.yaml` against a separate release. Set
`productNamespace` to the product namespace and set `apiServer.address` to
the single-node k3s API backend address. Set `apiServer.port` to its HTTPS
port. Read the ready unicast IPv4 address and port from the EndpointSlice
for the `kubernetes` Service in the `default` namespace. The k3s policy
matches the backend address and port after Service DNAT. Update the values
if that endpoint changes. For example:

```sh
helm template "$OBS_RELEASE" deploy/charts/observability \
  --namespace "$OBS_NAMESPACE" --kube-version "$KUBE_VERSION" \
  -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES" \
  --set-string "productNamespace=$PRODUCT_NAMESPACE"
```

Provision bounded claims, the GeoIP claim and a Grafana credential secret
in the observability namespace. The Helm operator needs permission to
manage one Role and RoleBinding in the product namespace. Alloy runs in the
observability namespace and uses that Role to discover product pods and
read their logs. Kubernetes RBAC grants these reads at namespace scope.
The collector's pod selector and container filter limit what it ingests.
The chart uses its release namespace for discovery if `productNamespace`
is empty.

- Preload the digest-pinned images into the on-premises runtime. The chart
  uses `imagePullPolicy: Never`. Use a site values file to select the bounded
  storage class, product pod label selector, and existing Grafana credentials
  secret with an `admin-password` key.
- For the raw Q&A policy, enable `DEPOSITAR_APP_EVENTS_RAW_TEXT=1` on the
  API and BFF producers when collecting unmasked question text. The separate
  analysis fields mask recognized email, phone and Taiwanese national ID
  patterns. In the product k3s chart, `rawQuestionEvents=true` sets this
  variable for both producers and requires `sourceLogExpiryReady=true`.
  Set it after source-log expiry and access controls pass the operations
  checklist.
- For aggregate-only country collection, set `collectCountry=true` on this
  release. In the product chart, set `countryCollector.namespace` to the
  observability namespace and `countryCollector.release` to the observability
  release. The next product release renders the entry settings for it. The
  namespace-scoped UDP channel carries only a sampled public address or a
  marker for a private source. Alloy resolves each observation in memory,
  increments the country counter and discards the input. The country panel
  uses `private/unknown` for observations without a country. Leave
  `observability_access` off for this mode.
- [PR #736](https://github.com/ThreeMonth03/depositarAI/pull/736) supplies
  the access-event producer and the `observability_access` switch.
  Once storage and source-log retention are verified and raw access
  collection has been approved, set `observability_access=true` in the entry
  renderer to collect client access and country totals. The geographic
  filter metric counts turns with an applied place.
- The full k3s profile sets `grafana.provisionAbuseAlerts=true` and mounts
  the bundled rules. They use the `observability-access` data source and
  accept pseudonymous abuse events with raw access collection disabled.
  Review alerts in Grafana and keep raw records and query text out of
  acceptance evidence. Sites that manage their own rule file can use
  `grafana.alertRulesConfigMap` with bundled rules disabled.

## Where the alarms go

Without further settings, alarms show only in Grafana, and the notes that Helm
prints say so. To get them by e-mail, set `grafana.healthchecks.secret` to a
Secret with the ping key of a Healthchecks project.
[The guide](../../../docs/guide/operations/alarms.md#get-the-alarms-by-e-mail)
has the steps, and says what leaves the site.

Grafana then reports each rule to the check that has the `uid` of the rule as
its slug. A rule that is always active is its sign of life. All of this is in
`files/notifications.yaml`, and there is no program behind it. It replaces the
notification policy that somebody made on Grafana's page. The setting can't be
combined with `grafana.alertRulesConfigMap`, which takes the whole folder that
these files are in.

## Product certificates and search availability

Enable `productHealth.secretNames` with the Secret names referenced by the
product release's Pod templates and Ingress TLS entries. Set the explicit
`productNamespace` and use the full log-collection profile. Update the list
when a release changes a Secret reference. The reader uses a dedicated
service account with namespace-scoped `get` permission for just those
names. It scans all PEM certificates in each Secret key, including chain
certificates, and exports only the expiry timestamp, Secret, key, subject CN
and SHA-256 fingerprint.

For edge listeners outside the product namespace, set
`productHealth.edgeTargets` with a unique `name`, a unicast IPv4 `address`,
a TLS `port`, and the DNS `serverName` sent as SNI. Use the approved edge
inventory. Each entry permits only its host and TCP port in the default-deny
policy. The reader measures the certificates offered on that listener
through a TLS handshake and can read the chain after expiry. The
`depositar_certificate_source_up` metric shows whether each Secret or
listener could be read. Check this metric and fresh expiry samples before
accepting a rollout.

Grafana warns at 30 days and alerts at critical severity at 7 days.
The named OpenSearch StatefulSet and conversation API Deployment report
whether their expected and observed Pods are Ready. A separate rule
evaluates the share of HTTP 5xx responses among the public edge's observed
2xx, 3xx and 5xx turn completions over two minutes. It uses the existing
edge audit records independently of raw access collection. Both of these
rules require two minutes of persistence and evaluate every 30 seconds.

One more rule reads the search records in the Q&A Loki. It fires when at least
three searches, and at least half of all that weren't refused, showed plain
results in the last 30 minutes.
[The guide](../../../docs/guide/operations/alarms.md#many-searches-show-only-plain-results)
says why. If the collector stops, this rule and the one about 5xx see no
searches and stay quiet. This rule also stays quiet if the site records no
searches (`DEPOSITAR_APP_EVENTS=0`).

## k3s image filesystem

Set `imageFilesystem.claimName` to enable collection and Grafana alerts at
75% and 80%. Use a pre-bound local claim on the node's image filesystem.
The Prometheus sidecar uses the chart's existing Python image and mounts the
claim recursively read-only. Prometheus scrapes it over Pod loopback, with
the existing Service, RBAC and NetworkPolicies.

To prepare the claim, find the folder where containerd keeps the images. Create an
empty folder on the same disk, which `findmnt --target` and `stat -c %d` confirm.
Nothing may be mounted below it, and other accounts must be able to read it. Make a
local volume for it that stays (`Retain`) and belongs to this node, and bind it to a
claim in the observability namespace. The sidecar reads only how full the disk is.
The value counts the space that is reserved for root as used, like the check before a
release. If Grafana shows No Data, look at the claim, the sidecar and the Prometheus
target. [Repair](../../../docs/guide/operations/recovery.md#the-disk-with-the-images)
says what to do when the disk gets full.

## Certificates of k3s

Set `scrapeK3sCertificates=true` to get an alarm 90 and 14 days before the first
certificate of k3s ends. k3s publishes the dates among its own metrics, so Prometheus
asks the API server at `apiServer` every two minutes and keeps only these values. It
gets a service account for this, and a cluster role that can read `/metrics` and
nothing else. The person who installs the chart must be allowed to create both. To see
whether it works, ask Prometheus for `min(k3s_certificate_expiration_seconds) / 86400`,
the days that are left. [Update k3s](../../../docs/guide/operations/k3s-update.md) says
what to do after an alarm.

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
python3 -B -m pytest tests/integration/observability/test_abuse_alerts.py
```

The producer fixture sends records from the application sink and rendered edge
log formats through the chart's Alloy pipeline. With Helm, Alloy, Loki,
and promtool on PATH, use Python 3.13 with the locked API dependencies and
PyYAML. The dashboard fixture evaluates each query against synthetic records. Set
`OBSERVABILITY_FIXTURE_MMDB` to the synthetic country database pinned in the
observability workflow.

```sh
python3 -B -m pytest tests/integration/observability/test_observability_pipeline.py
```
