# The monitoring

This Helm chart shows how the site is doing, and raises an alarm when something is wrong. It
contains Prometheus for numbers, two Lokis for logs, Alloy as the collector, and Grafana to look
at all of it. What the alarms mean is in [Alarms](../../../docs/guide/operations/alarms.md).

## Data and storage

| Part | What is in it | Kept for at most | Disk |
| --- | --- | --- | --- |
| Prometheus | Numbers without persons: searches, errors, times, countries | 13 months (395 days) | 16 GiB |
| Question log store (qa) | One event per search, AI summary request, click and rating | 1 year (365 days) | 24 GiB |
| Access Loki | Signs of abuse, and requests with address and browser if you turn that on | 6 months (180 days) | 16 GiB |
| Grafana | Its users and settings, and notes in the charts for up to 7 days | – | 2 GiB |

`retentionDays` can be shorter, but not longer. If a disk gets full, old data goes earlier: a Loki
that is 70% full keeps less every 15 minutes, down to one day, and takes the normal time again
below 55%. Prometheus deletes its oldest data at 85% of its disk.

The page "Data and privacy" tells visitors these periods. For this, a chart that collects logs writes
them and `collectCountry` into the ConfigMap `monitoring-records` in the namespace of the site.
[What visitors can read about it](../../../docs/guide/operations/visitor-data.md#what-visitors-can-read-about-it)
lists the other sources of this page.

Each part needs a volume with a real limit, for example a file system of its own. A folder on a
shared disk doesn't stop when it is full, and the Pods check this when they start. The volumes stay
when you remove the release, and nothing deletes the data in them then.
[Take a part away for good](../../../docs/guide/operations/visitor-data.md#take-a-part-away-for-good)
says what to do.

## Install it

The monitoring is a release of its own, in a namespace of its own. [values.yaml](values.yaml) explains
the settings.

1. Do steps 1 to 3 of [Monitor a small site](../../../docs/guide/operations/monitoring.md). They choose
    the names, let the monitoring read the numbers of the search, and make a password and the volumes.
    For this version, write `metrics=16 qa=24 access=16 grafana=2` into the line that begins with
    `for`. This is 58 GiB.
2. Add to your settings where Kubernetes itself answers, because the collector asks it for the Pods
    of the site:

    ```sh
    kubectl get endpointslices --namespace default --output json \
      --selector kubernetes.io/service-name=kubernetes |
      jq -r '.items[0] | {address: .endpoints[0].addresses[0], port: .ports[0].port} |
        "apiServer: \(.)"' >> "$OBS_SITE_VALUES"
    ```

3. Get the images, and install the chart. The line before the last keeps Kubernetes from giving each
    Pod of this namespace a token. Only the parts that need one get their own:

    ```sh
    options=(deploy/charts/observability --namespace "$OBS_NAMESPACE"
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES"
      --set-string "productNamespace=$SITE_NAMESPACE")
    helm template "$OBS_RELEASE" "${options[@]}" \
      --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" |
      sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
      xargs -n 1 sudo "$(command -v k3s)" crictl pull
    kubectl --namespace "$OBS_NAMESPACE" patch serviceaccount default --type=merge \
      --patch '{"automountServiceAccountToken":false}'
    helm upgrade --install "$OBS_RELEASE" "${options[@]}" --wait --timeout 5m
    ```

**It worked if** you see `STATUS: deployed`, and all four claims are `Bound` in
`kubectl --namespace "$OBS_NAMESPACE" get pvc`. [Open
Grafana](../../../docs/guide/operations/monitoring.md#see-that-it-works). It lists 8 alarms now, and 14
with the [six about certificates and searches](#alarms-about-certificates-and-searches). If you take
datasets out by hand (`refresh.withdrawals: manual`), *Dataset visibility check stale* never ends, so
silence it there. The dashboard **Defenses by layer** counts events by layer, including passed
challenges. One request can count in more than one part.

**Do you have the small monitoring already?** Then make only the volumes `qa=24 access=16` in step 1,
and add `metrics: {quotaGiB: 4}` to your settings, because the volume of Prometheus keeps its size.

You need the right to create a ClusterRole, which can only read the numbers of k3s, and in the
namespace of the site one Role, one RoleBinding and one ConfigMap. Alloy reads the logs of its Pods,
and the website reads the periods.

Grafana has no address on the network, because whoever opens it also sees the logs.

### Local volumes on one node

If you have file systems of your own, mount them under `/srv/monitoring`, and leave out the commands
from `fallocate` to `mount` in the commands for the volumes. Use a release name of at most 43
characters. For another kind of storage, set `storageClassName`.

## Change a setting

Write it into the file with your settings. This gets the images, and then updates the monitoring: its
Pods start again, and the site goes on. The first file turns on what a new version has added. For the
[small version](../../../docs/guide/operations/monitoring.md), write `values-metrics.yaml` in its
place, because `values-observability.yaml` starts to collect logs:

```sh
options=(deploy/charts/observability --namespace "$OBS_NAMESPACE"
  -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES")
helm get values "$OBS_RELEASE" --namespace "$OBS_NAMESPACE" --output yaml |
  helm template "$OBS_RELEASE" -f - "${options[@]}" \
    --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" |
  sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
  xargs -n 1 sudo "$(command -v k3s)" crictl pull &&
helm upgrade "$OBS_RELEASE" "${options[@]}" --reset-then-reuse-values --wait --timeout 5m
```

Whatever isn't in the file stays as it was installed. So to take a setting back, write its default
from [values.yaml](values.yaml) into the file, and don't just delete the line. **A shorter
`retentionDays` also deletes the older data,** soon after the update and for good.

### Alarms about certificates and searches

Six alarms come before a certificate of the site ends, when Pods of the search aren't ready, and when
many searches fail or give only plain results. They need the names of the Secrets that hold a
certificate. This prints them as a line for your settings:

```sh
helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '[.inputs.catalogTLS, .inputs.gatewayTLS, .inputs.entryTLS, .entry.proxy.tls |
    strings | select(. != "")] | "productHealth: {secretNames: \(.)}"'
```

Write the line into the file, in place of an older one, and [update the monitoring](#change-a-setting).
Do this again when one of these Secrets gets another name. `install` gives a new name to every
certificate that it renews.

For the certificate of the machine in front, add `edgeTargets` to the same line, with one entry of
`name`, `address`, `port` and `serverName`.

## Turn on more

| What you want | Setting |
| --- | --- |
| Alarms by e-mail | `grafana.healthchecks.secret`, see [the steps](../../../docs/guide/operations/alarms-by-e-mail.md). It can't be combined with `grafana.alertRulesConfigMap`. |
| Countries, without storing an address | `collectCountry` and [the table of countries](#the-table-of-countries) here. In the chart of the site, `countryCollector.namespace` and `.release`. Leave these two out if the logs have the addresses. |
| Requests with address and browser | `observability_access` in the [`entryPolicy`](../../../docs/guide/reference/limits.md#quotas) of the site |
| Questions in full | `rawQuestionEvents` in the chart of the site |
| Disk space, including the disk with the images | [Set up the disk check on the host](../../../docs/guide/operations/open-to-visitors.md#set-up-the-checks-from-outside). |

Before you collect addresses or full questions,
[set up the deletion](../../../docs/guide/operations/visitor-data.md#set-up-the-deletion).

### Certificates of k3s

With `scrapeK3sCertificates`, an alarm comes 90 and 14 days before the first certificate of k3s ends.
Prometheus gets an account for it that can read only `/metrics` of the Kubernetes API. To see whether
it works, ask Prometheus for the days that are left:

```text
min(k3s_certificate_expiration_seconds) / 86400
```

[Update k3s](../../../docs/guide/operations/k3s-update.md) says what to do after an alarm.

### The table of countries

The country comes from a file on the machine, DB-IP Country Lite, under the licence CC BY 4.0. A new
one appears each month on the page of DB-IP, and you need no account for it.

1. Unpack it to `country.mmdb`, and compute its SHA-256.
2. Put it on a new volume that can only be read.
3. Set `geoip.claimName`, `geoip.edition` and `geoip.sha256`. The Pod compares the file with the
   digest before it starts. To go back, set the three old values.

## Change it

| You want to change | File |
| --- | --- |
| An alarm | `files/*alert*.yaml`. Each one links to its heading in the operations guide, and `lint` checks the link. |
| A chart | `dashboards/` |
| What is collected, and what is counted | `files/collector.alloy` |

The tests are in `tests/deployment/observability/`, which need no cluster, and in
`tests/integration/observability/`, which start Alloy and Loki with invented events. This runs all of
them:

```sh
make ci-dev LANES="observability-offline observability-producers"
```
