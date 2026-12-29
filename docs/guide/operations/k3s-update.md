# Update k3s

This page tells the operator of a site when to update k3s, and how. k3s is the small Kubernetes that
runs all parts of the site. Its own certificates are valid for one year. **It renews them only when
it starts, and only in their last 120 days.** If it runs on until they end, `kubectl`, releases and
the nightly refresh stop working, and nothing replaces a Pod that fails.

## When

| When | What to do |
| --- | --- |
| [The alarm](#the-alarm) says that a certificate ends within 90 days | Update k3s. If you have no time for that, [renew only the certificates](#renew-only-the-certificates). |
| [k3s](https://github.com/k3s-io/k3s/releases) or [Kubernetes](https://kubernetes.io/releases/patch-releases/) closes a security hole that concerns the site | Update soon. |
| Kubernetes ends the support for your minor version. For 1.36, this is on June 28, 2027. | [Change to the next minor version](#change-to-the-next-minor-version) before that day. |

Plan an hour, most of it for the checks: k3s itself is away for about ten seconds. [What runs
when](../operations.md#what-runs-when) has the times in which you must not start. The Pods go on
running while k3s is stopped, but visitors see the maintenance page.

## Encrypt the Secrets of an existing cluster

A new cluster encrypts the Secrets in its database from the start. **A cluster that exists already
first needs the steps of k3s for this,** before you add `--secrets-encryption` or the line
`secrets-encryption: true` to its settings. See how it is with yours:

```sh
sudo "$(command -v k3s)" secrets-encrypt status
```

If it says `Disabled`, follow [the steps for an existing
cluster](https://docs.k3s.io/cli/secrets-encrypt#enable-secrets-encryption-on-an-existing-cluster).
They restart k3s twice. Do this on another day than an update. The status must then be `Enabled`, and
the stage `reencrypt_finished`.

**The database still has the readable text of each Secret,** because k3s keeps the version before
the last one. So make new keys once more:

```sh
sudo "$(command -v k3s)" secrets-encrypt rotate-keys &&
  sudo systemctl restart k3s
```

k3s deletes the readable versions after 1,000 more changes in the cluster, which takes some hours.
The next day, delete the copies of the database from before, because they aren't encrypted.

## 1. Get the new version

1. Stay in the same minor version and take its newest release, for example `v1.36.8+k3s1` after
    `v1.36.7+k3s1`. Read the [notes](https://github.com/k3s-io/k3s/releases) of each release after
    yours. They link to the changes in Kubernetes: look there for **Urgent Upgrade Notes**.
2. Make a new folder on a disk of the host, because root often can't read a home folder on network
    storage:

    ```sh
    cd "$(mktemp -d /var/tmp/k3s-XXXXXX)" && pwd
    ```

3. Download `k3s` and `sha256sum-amd64.txt` of this release into the folder, and compare the program
    with the published checksum:

    ```sh
    sha256sum --check --ignore-missing sha256sum-amd64.txt
    ```

    **Go on only if** it prints `k3s: OK`.

## 2. Prepare the site

1. The [disk with the images](recovery.md#the-disk-with-the-images) must be below 80 %, because k3s
   also brings new images of its own parts. They are small, so write `check` in place of `reserve` in
   the first command there.
2. Do [all steps before a repair](recovery.md#before-you-repair-something).
3. Save what runs now, to compare it later:

    ```sh
    kubectl get pods --all-namespaces
    kubectl get nodes -o 'custom-columns=VERSION:.status.nodeInfo.kubeletVersion,CPU:.status.allocatable.cpu,GPU:.status.allocatable.nvidia\.com/gpu'
    ```

## 3. Change the version

Work as root in the folder with the download: `sudo -s` opens such a shell. These commands first
copy the old program and the database of k3s into a new folder under `/var/backups`, and print its
name. Write the name down: you need it to [go back](#go-back), and to delete the folder after a week.
It is no backup, because it is lost together with the disk. **The copy contains all Secrets of the
site,** so only root may read it.

```sh
K3S_BACKUP=/var/backups/depositarai-k3s-$(date -u +%Y%m%dT%H%M%SZ)
printf '%s\n' "$K3S_BACKUP"
mkdir -p -m 0700 "$K3S_BACKUP" &&
cp -a /usr/local/bin/k3s "$K3S_BACKUP" &&
systemctl stop k3s &&
cp -a /var/lib/rancher/k3s/server/db "$K3S_BACKUP" &&
install -m 0755 k3s /usr/local/bin/k3s &&
systemctl start k3s
```

If a command before `install` fails, k3s hasn't changed yet, and `systemctl start k3s` is enough. If
`install` or the last command fails, [go back](#go-back).

**The last command also succeeds if k3s fails some seconds later** and then starts again and again.
So wait for half a minute, and look at it:

```sh
sleep 30; systemctl show k3s --property ActiveState,NRestarts
```

**Go on only if** it prints `ActiveState=active` and `NRestarts=0`. Otherwise, save the reason, and
[go back](#go-back):

```sh
journalctl --unit k3s --since -5min |
  grep -E 'level=fatal|Shutdown request|Failed to start' | tail -n 3
```

### Renew only the certificates

`systemctl restart k3s` is enough for this, but only in their last 120 days: before that, it renews
nothing. Then do points 2 to 4 of [See that it worked](#4-see-that-it-worked).

## 4. See that it worked

1. The commands from step 2 show the new version, and as many CPUs and GPUs as before. After a minute
   or two, all Pods are `Running` and ready, and those named `helm-install-` are `Completed`. Only
   Pods in `kube-system` are new, and no other one has more `RESTARTS` than before.
2. Look at the certificates as root. Those of the CAs are valid for ten years, and **none of
    the others may have less than 120 days left:**

    ```sh
    /usr/local/bin/k3s certificate check --output table
    ```

3. **Copy the administrator's kubeconfig again** to every place where you use it. If k3s has renewed
    the certificates, `/etc/rancher/k3s/k3s.yaml` has a new one too. The old copies stop working when
    theirs ends, and no alarm looks at them. This renews the one that you use now, with your own
    account:

    ```bash
    NEW_KUBECONFIG=$(sudo cat /etc/rancher/k3s/k3s.yaml) &&
      install -m 0600 /dev/stdin "$KUBECONFIG" <<<"$NEW_KUBECONFIG"
    ```

4. The refresh has [a kubeconfig of its own](nightly-refresh.md#rights-in-the-cluster), and k3s
    doesn't renew that one either. If this shows a date before your next update, make a new one
    for the same user. If it shows no date, there is no certificate in it. If `install` made your
    site, the refresh uses your copy from point 3. In a new shell, set the [names in the
    commands](../operations.md#names-in-the-commands) first:

    ```bash
    REFRESH_KUBECONFIG=$(as_refresh jq -er .kubeconfig "$REFRESH_CONFIG") &&
      as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" config view --raw \
      -o 'jsonpath={.users[0].user.client-certificate-data}' |
      base64 -d | openssl x509 -noout -enddate
    ```

5. If the site has models on GPUs, [check
   them](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#check-the-models-on-the-gpus).
   Then [finish as after a repair](recovery.md#when-you-are-done).
6. Look at the refresh the next morning, because it is the first big job on the new version.
   After a week without trouble, delete the folder under `/var/backups` and the one with the
   download. Nothing else deletes them.

## Go back

Work as root, and set `K3S_BACKUP` to the folder whose name you wrote down.

**In the same minor version,** the old program is enough:

```sh
systemctl stop k3s &&
install -m 0755 "$K3S_BACKUP/k3s" /usr/local/bin/k3s &&
systemctl start k3s
```

**After a change of the minor version,** or if k3s doesn't start with the old program alone, it
needs its old database too:

```sh
systemctl stop k3s &&
install -m 0755 "$K3S_BACKUP/k3s" /usr/local/bin/k3s &&
mv /var/lib/rancher/k3s/server/db "$K3S_BACKUP/db-of-the-new-version" &&
cp -aT "$K3S_BACKUP/db" /var/lib/rancher/k3s/server/db &&
systemctl start k3s
```

If `cp` is interrupted, run only the last two commands again, because `mv` has done its part.

**Use the old database only while the maintenance page is still on.** The cluster forgets
everything since the copy, for example a release or the catalog of the last night.

Then look again whether k3s [stays active](#3-change-the-version), and do
[step 4](#4-see-that-it-worked).

## Change to the next minor version

The charts accept only the minor versions that they were tested with. If you update k3s first,
you can't release any more. So do it in this order:

1. Raise `kubeVersion` in the `Chart.yaml` of the
   [site](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/chart) and of the
   [monitoring](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/charts/observability),
   so that both accept the old and the new version. Test them with the new
   [schemas](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/k3s/schemas/README.md).
2. Release this commit.
3. Update k3s as above, one minor version at a time.

## The alarm

*k3s certificate ends within 90 days*, or *14 days*, comes from Grafana. It looks at the
certificate that ends first, and works only if the
[monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#certificates-of-k3s)
may read the dates.

- Update k3s, or [renew only the certificates](#renew-only-the-certificates). This also helps when a
  certificate has already ended.
- `NoData` means that nobody watches the dates now. Look at them with the command in
  [step 4](#4-see-that-it-worked).
- Ten years after the installation, the certificates of the CAs end. A restart doesn't renew
  them. k3s has [other steps](https://docs.k3s.io/cli/certificate) for that.
