# Monitor a small site

Once [your site runs](install.md), two more programs can watch it. Prometheus reads the numbers
of the search every 15 seconds, and Grafana raises an alarm when

- the hourly check for [withdrawn datasets](withdraw-a-dataset.md) hasn't worked for three hours,
- a language model doesn't answer in time, or
- a language model on your own machine no longer runs on the graphics card.

This is the small version of our monitoring. It stores no questions and nothing else about visitors,
and shows its alarms only on the page of Grafana. It needs 6 GiB of disk space and room for three
images. You can have the [alarms by e-mail](alarms-by-e-mail.md) too.

It doesn't see the website or its entry, so none of its alarms tells you that visitors get errors.
A [check from outside](open-to-visitors.md#set-up-the-checks-from-outside) does. For logs and charts,
take the [full version](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md).

Work on the machine of the site, in the folder `~/depositarAI`. In each new shell, [set the names of
the site](install.md#set-the-names) and then these:

```bash
OBS_NAMESPACE=metrics OBS_RELEASE=metrics
OBS_SITE_VALUES=~/my-site/monitoring.yaml    # the settings of the monitoring
```

## 1. Let it read the numbers

Turn on the alarms in the settings of the monitoring. If you have this file already, for example
after a move to a new machine, leave this command out, because it writes the file anew:

```bash
echo 'scrapeSearchApi: true' > "$OBS_SITE_VALUES"
```

Add this to `~/my-site/site.yaml`, and [run `install` again](install.md#start-the-installation). Then
the search shows its numbers to this Prometheus, and to nobody else:

```yaml
monitoringAccess: {namespace: metrics, release: metrics}
```

## 2. Make a password for Grafana

```bash
kubectl create namespace "$OBS_NAMESPACE"
openssl rand -hex 32 | tr -d '\n' |
  kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-metrics-grafana \
    --from-file=admin-password=/dev/stdin
```

## 3. Give each program a disk of its own

If the monitoring fills its disk, the site must go on. So each program gets a file of a fixed size
that Linux uses like a disk, also after a restart. The last command tells Kubernetes about it:

```bash
node=$(kubectl get nodes --output json |
  jq -er '.items[0].metadata.labels["kubernetes.io/hostname"]')
for pair in metrics=4 grafana=2; do
  part=${pair%=*} size=${pair#*=}
  folder=/srv/monitoring/$part
  sudo mkdir -p "$folder"
  sudo fallocate --length "${size}GiB" "$folder.img"
  sudo mkfs.ext4 -q "$folder.img"
  echo "$folder.img $folder ext4 loop,nofail 0 0" | sudo tee -a /etc/fstab
  sudo mount "$folder"
  sudo chown 65532:65532 "$folder"
  kubectl apply -f - <<EOF
apiVersion: v1
kind: PersistentVolume
metadata:
  name: $OBS_RELEASE-obs-$part
spec:
  storageClassName: observability-quota
  persistentVolumeReclaimPolicy: Retain
  capacity: {storage: ${size}Gi}
  accessModes: [ReadWriteOnce]
  claimRef:
    namespace: $OBS_NAMESPACE
    name: data-$OBS_RELEASE-obs-$part-0
  local: {path: $folder}
  nodeAffinity:
    required:
      nodeSelectorTerms:
        - matchExpressions:
            - key: kubernetes.io/hostname
              operator: In
              values: ["$node"]
EOF
done
```

## 4. Get the images

Kubernetes doesn't download these images by itself. First see that [the disk with the
images](recovery.md#the-disk-with-the-images) has room:

```bash
helm template "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" \
  -f deploy/k3s/values-metrics.yaml -f "$OBS_SITE_VALUES" \
  --set-string "productNamespace=$SITE_NAMESPACE" |
  sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
  xargs -n 1 sudo "$(command -v k3s)" crictl pull
```

## 5. Install it

```bash
helm upgrade --install "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  -f deploy/k3s/values-metrics.yaml -f "$OBS_SITE_VALUES" \
  --set-string "productNamespace=$SITE_NAMESPACE" --wait --timeout 3m
```

**It worked if** you see `STATUS: deployed`. If not, this shows what each program says. `metrics` is
Prometheus:

```bash
for part in metrics grafana; do
  kubectl --namespace "$OBS_NAMESPACE" logs "$OBS_RELEASE-obs-$part-0" \
    --all-containers --prefix --tail 20
done
```

## See that it works

1. Open a way to both programs. If the machine has no browser, [open the same two ports from your own
   computer](install.md#open-a-way-to-the-site).

    ```bash
    kubectl --namespace "$OBS_NAMESPACE" port-forward --address=127.0.0.1 \
      "service/$OBS_RELEASE-obs-metrics" 9090 &
    prometheus_way=$!
    kubectl --namespace "$OBS_NAMESPACE" port-forward --address=127.0.0.1 \
      "service/$OBS_RELEASE-obs-grafana" 3000 &
    grafana_way=$!
    ```

    Go on when you see `Forwarding from 127.0.0.1:9090` and `Forwarding from 127.0.0.1:3000`. With
    `address already in use`, another program has the port and would get your password. Close that
    program, do step 5, and start again.

2. Go to `http://127.0.0.1:9090/targets`. Prometheus, Grafana and the search are **UP**.
3. Print the password, and log in as `admin` at `http://127.0.0.1:3000`:

    ```bash
    kubectl --namespace "$OBS_NAMESPACE" get secret depositarai-metrics-grafana \
      --output jsonpath='{.data.admin-password}' | base64 -d
    ```

4. **Alerting**, then **Alert rules**, lists the three alarms. On a new site, *Dataset visibility
   check stale* fires until the first check for withdrawn datasets. This runs one now, and some
   minutes later all three alarms are **Normal**:

    ```bash
    as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
    ```

5. Close the way again:

    ```bash
    kill "$prometheus_way" "$grafana_way"
    ```

[Alarms](alarms.md) says what to do when one fires.

## Update it

When you have [a new version](update-the-site.md#get-a-new-version) of the site, get its images and
install it. The settings, the password and the disks stay:

```bash
helm get values "$OBS_RELEASE" --namespace "$OBS_NAMESPACE" --output yaml |
  helm template "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" -f - \
    --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" |
  sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
  xargs -n 1 sudo "$(command -v k3s)" crictl pull &&
helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  --reset-then-reuse-values --wait --timeout 3m
```

**If a program doesn't start in the new version,** go back to the last one that worked. In this list,
its line says `deployed`:

```bash
helm history "$OBS_RELEASE" --namespace "$OBS_NAMESPACE"
```

Write the number of that revision in place of `1`. Kubernetes keeps a Pod that never got ready, even
with the old version back. So delete it, and a new one starts. For Prometheus, write `metrics` in
place of `grafana`:

```bash
helm rollback "$OBS_RELEASE" 1 --namespace "$OBS_NAMESPACE"
kubectl --namespace "$OBS_NAMESPACE" delete pod "$OBS_RELEASE-obs-grafana-0"
kubectl --namespace "$OBS_NAMESPACE" rollout status "statefulset/$OBS_RELEASE-obs-grafana" \
  --timeout=3m
```

When the last line says `complete`, the old version works again.
