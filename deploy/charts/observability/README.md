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
them and `collectCountry` into the ConfigMap `monitoring-records` in the namespace of the site. If
you change one of them, update the monitoring. The website reads them again by itself.
[What visitors can read about it](../../../docs/guide/operations/visitor-data.md#what-visitors-can-read-about-it)
lists the other sources of this page.

Each part needs a volume with a real limit, for example a file system of its own. A folder on a
shared disk doesn't stop when it is full, and the Pods check this when they start. The volumes stay
when you remove the release, and nothing deletes the data in them then.
[Take a part away for good](../../../docs/guide/operations/visitor-data.md#take-a-part-away-for-good)
says what to do.

## Install it

The monitoring is a release of its own, in a namespace of its own.
[values.yaml](values.yaml) explains the settings.

1. Bring the images of `images` onto the machine. The chart never downloads one.
2. Create the volumes, and a Secret for Grafana with the entry `admin-password`.
3. [Prepare the table of countries](#the-table-of-countries).
4. Write your values: `storageClassName`, `grafana.credentialsSecret`, and
   the address and port of the Kubernetes API in `apiServer`. The last two are in the
   EndpointSlice of the Service `kubernetes`, not in the Service itself.
5. Set the [names in the commands](../../../docs/guide/operations.md#names-in-the-commands),
   `KUBE_VERSION` to the version of your Kubernetes, and `OBS_SITE_VALUES` to the file with your
   values. Look at the result, and then install it with the same options and
   `helm upgrade --install`:

    ```sh
    helm template "$OBS_RELEASE" deploy/charts/observability \
      --namespace "$OBS_NAMESPACE" --kube-version "$KUBE_VERSION" \
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES" \
      --set-string "productNamespace=$SITE_NAMESPACE"
    ```

Keep `productNamespace` on every upgrade, also for metrics alone.

Before you install or upgrade, stop Kubernetes from giving each Pod of the monitoring namespace a
token for its interface. Only the parts that need one mount their own. The second command must
print `false`.

```sh
kubectl -n "$OBS_NAMESPACE" patch serviceaccount default --type=merge \
  --patch '{"automountServiceAccountToken":false}'
kubectl -n "$OBS_NAMESPACE" get serviceaccount default \
  -o jsonpath='{.automountServiceAccountToken}{"\n"}'
```

You need the right to create one Role, one RoleBinding and one ConfigMap in the namespace of the
site, because Alloy reads the logs of its Pods and the website reads the periods. With
`deploy/k3s/values-metrics.yaml` instead, you get only Prometheus and Grafana.

Grafana has no address on the network, because whoever opens it also sees the logs. Use
`kubectl port-forward`. The dashboard **Defenses by layer** is a good start: it counts events by layer,
including passed challenges. One request can count in more than one part.

## Local volumes on one node

k3s can run without a storage provisioner. For the default 58 GiB, mount four separate
filesystems under `/srv/monitoring`, one per row above. Give user 65532 write access.
Set `node` to the node's `kubernetes.io/hostname` label. With the names from step 5,
this prints four PersistentVolumes. Check them and apply the YAML before installation.

```bash
for pair in metrics=16 qa=24 access=16 grafana=2; do
  part=${pair%=*}
  cat <<EOF
---
apiVersion: v1
kind: PersistentVolume
metadata:
  name: ${OBS_RELEASE:?}-obs-$part
spec:
  storageClassName: observability-quota
  persistentVolumeReclaimPolicy: Retain
  capacity: {storage: ${pair#*=}Gi}
  accessModes: [ReadWriteOnce]
  claimRef:
    namespace: ${OBS_NAMESPACE:?}
    name: data-$OBS_RELEASE-obs-$part-0
  local: {path: /srv/monitoring/$part}
  nodeAffinity:
    required:
      nodeSelectorTerms:
        - matchExpressions:
            - key: kubernetes.io/hostname
              operator: In
              values: ["${node:?}"]
EOF
done
```

Use a release name of at most 43 characters here. Check that all four claims are
`Bound` with `kubectl --namespace "$OBS_NAMESPACE" get pvc`.

## Turn on more

| What you want | Setting |
| --- | --- |
| Alarms by e-mail | `grafana.healthchecks.secret`, see [the steps](../../../docs/guide/operations/alarms-by-e-mail.md). It can't be combined with `grafana.alertRulesConfigMap`. |
| Countries, without storing an address | `collectCountry` here, and `countryCollector.namespace` and `.release` in the chart of the site |
| Requests with address and browser | `observability_access` in the [`entryPolicy`](../../../docs/guide/reference/limits.md#quotas) of the site |
| Questions in full | `rawQuestionEvents` in the chart of the site |
| Alarms before a certificate ends, when Pods of the search aren't ready, and when many searches fail or give only plain results | `productHealth.secretNames` with the Secrets of the site that hold a certificate. An empty list turns all of these alarms off. For the machine in front of the site also `productHealth.edgeTargets`, each with `name`, `address`, `port` and `serverName`. |
| Disk space, including the disk with the images | [Set up the disk check on the host](../../../docs/guide/operations/open-to-visitors.md#set-up-the-checks-from-outside). |

Before you collect addresses or full questions,
[set up the deletion](../../../docs/guide/operations/visitor-data.md#set-up-the-deletion).

### Certificates of k3s

`scrapeK3sCertificates=true` gives an alarm 90 and 14 days before the first certificate of k3s ends.
Prometheus gets an account for it that can read only `/metrics` of the Kubernetes API. Whoever
installs the chart must be allowed to create this cluster role. To see whether it works, ask
Prometheus for the days that are left:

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
