# Repair

Something is broken, and visitors or the next night will notice it. If an e-mail brought you here,
read its part in [Alarms](alarms.md) first. Otherwise, find your case:

| What happened | Go to |
| --- | --- |
| The new version has a problem. | [Go back](release.md#go-back) |
| The machine was off. | [After a restart of the machine](#after-a-restart-of-the-machine) |
| The refresh was cut off, and its record has a `pending` slot. | [Finish an interrupted refresh](#finish-an-interrupted-refresh) |
| The refresh worked, but the new catalog is wrong. | [Leave a wrong catalog](#leave-a-wrong-catalog) |
| A disk is full, or Redis doesn't start. | [Full storage](#full-storage) |
| The index is damaged. | [Build it again](#the-index-is-gone-or-damaged) |
| The disk is gone. | [See what you lose](#what-cant-come-back), and then [start from nothing](#rebuild-from-empty-storage) |
| A certificate has ended. | [Renew it](certificates.md#renew-a-certificate) |

## Before you repair something

If visitors still get good results, there is no hurry. Do these steps in this order, but not [while
the refresh works](../operations.md#what-runs-when):

1. On the host, open `tmux`, go to your own checkout, and set the [names in the
   commands](../operations.md#names-in-the-commands).
2. [Take the site lease, and show the maintenance page](release.md#show-the-maintenance-page).
   Open the public address. **Go on only if** you see the page there.
3. [Save what is running](#see-what-is-running), and wait two and a half minutes. A search that has
   already started can take two minutes.
4. Turn off the timer of the refresh:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    as_refresh systemctl --user is-active depositarai-k3s-refresh.service
    ```

    Wait until the second command prints `inactive` or `failed`.

5. <a id="hold-the-lock"></a>Hold the lock of the refresh in a second window, until you press
   Ctrl+C:

    ```sh
    sudo flock --exclusive --nonblock "$REFRESH_ROOT" sleep infinity
    ```

    If this ends at once, another program has the lock. Usually it is the hourly check, which starts
    at five past and can take 21 minutes. Wait for it, and never delete a file to get around it. A
    release and the commands `k3s-refresh` and `k3s-visibility` take this lock themselves, so let go
    of it before you run one of them.

### When you are done

1. [Compare what is running](#see-what-is-running) with what you saved.
2. Let go of the lock, and [check the refresh](nightly-refresh.md#check-it-without-running-it). This
   passes only if the searches go to the right catalog, and exactly one API answers them.
3. Take the maintenance page off, and search at once. If there are no results, show the page again.
4. [Read the check](alarms.md#read-both-checks) of the office VM. It must say `ok`.
5. Turn on the timer of the refresh, and give back the lease with `exec 8<&-`:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
    ```

**If a step fails, show the page again, and leave the timer off.** The alarm of the refresh can stay
until the next good night, because it shows how the last one ended.

### See what is running

This shows the releases of the site, the slot of the catalog, and whether an API behind it is ready:

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api
```

Before a repair, also save which API gets the searches:

```bash
serving_api() {
  local service labels
  service=$(kubectl --namespace "$SITE_NAMESPACE" get service conversation-api --output json) &&
    labels=$(jq -er '.spec.selector | to_entries | map(.key + "=" + .value) | join(",")' \
      <<<"$service") &&
    jq --sort-keys '.metadata.uid, .spec.selector' <<<"$service" &&
    kubectl --namespace "$SITE_NAMESPACE" get pods --selector "$labels" --output json |
    jq --sort-keys '.items[].metadata | select(.deletionTimestamp == null)
      | .labels | del(.["pod-template-hash"])'
}
SAVED_API=$(mktemp)
serving_api | tee "$SAVED_API"
```

It prints the ID of the Service, its whole selector, and the labels of each Pod that it leads to.
After the repair, compare it in the same shell:

```bash
serving_api | diff "$SAVED_API" - && echo "The same API gets the searches."
```

**Stop if** the last line is missing. Only if you moved the searches to another slot on purpose, the
name of the slot may differ. If you built the site again, there is nothing to compare.

## After a restart of the machine

k3s starts everything by itself, and some minutes later visitors can search. **So show the
[maintenance page](release.md#show-the-maintenance-page) before you turn the machine off, or as
soon as you see that it was off.** Leave it on until the first four of these are done:

1. [What is too old is deleted](visitor-data.md#after-a-time-offline). This comes first, because old
   data must not be used or collected again.
2. The node is `Ready`, and all Pods are `Running` with two equal numbers.
3. The claims of the index and of both Redis stores have the same volumes as before.
4. [What is running](#see-what-is-running) is what you wrote down in the [site
   record](#the-site-record), and the [check of the
   refresh](nightly-refresh.md#check-it-without-running-it) passes.
5. Take the page off, and search at once. If there are no results, show it again. [The
   check](alarms.md#read-both-checks) of the office VM must say `ok`.

If the machine went down during a refresh, also look for a `pending` slot, as in the next part. If
you had turned off the timer of the refresh, turn it on now.

## Finish an interrupted refresh

The refresh builds a new copy of the catalog, called a slot, and then moves the searches to it. If
it stops between the two, its record keeps the new slot as `pending`. Until you clear this, no
refresh and no release starts, and the hourly check and the command to withdraw a dataset fail. This
shows whether there is one:

```sh
sudo jq '{active: .active.slot, previous: .previous.slot, pending: .pending.slot}' \
  "$REFRESH_ROOT/refresh.json"
```

If `pending` isn't `null`, do [the steps before a repair](#before-you-repair-something). Don't hold
the lock, because the next command takes it. `REFRESH_CONFIG` is the [settings file of the
refresh](nightly-refresh.md#check-it-without-running-it):

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback
```

It moves the searches back to the old catalog and checks that it answers. **If it prints
`rolled_back`,** [finish the repair](#when-you-are-done). If not, read `stage` and `exception`,
repair the cause, and run it again.

## Leave a wrong catalog

Often you don't need to go back:

- A few datasets must not appear: [take them out](nightly-refresh.md#withdraw-a-dataset). This works
  within minutes.
- The source had a mistake: the next refresh reads it again.
- A new version of the code made the mistake: release a corrected one, and wait for the next
  refresh.

If the site can't stay like this, the slot of the day before still exists until the next refresh. No
command goes back to it, so this is work by hand:

1. Do [the steps before a repair](#before-you-repair-something). Look at the old slot with
   `sudo jq .previous "$REFRESH_ROOT/refresh.json"`. **Stop if** its bundle, its index, its claim,
   its read-only user or its API is gone. Then only [Start from
   nothing](#rebuild-from-empty-storage) is left.
2. A release since the last refresh has stopped the API of the old slot, even if the release went
    back. Start this API again. Set `OLD_API` to `conversation-api-` and the name of the slot, or
    only to `conversation-api` if the slot is `seed`:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" scale --replicas=1 "deployment/$OLD_API"
    kubectl --namespace "$SITE_NAMESPACE" rollout status "deployment/$OLD_API"
    ```

3. Write the old slot into the selector of the Service `conversation-api`, the record of the
   refresh, and `cutover.refreshSlot` in the Helm values. All three must name the same one, or the
   next release refuses.
4. [Finish the repair](#when-you-are-done).
5. If you had to start the API again, it still has the images from before the release.
   [Release](release.md#the-steps) the version that runs once more.

## Full storage

### The disk with the images

From 80 percent on, a release refuses to start. A little above that, k3s deletes images that no Pod
uses, and you need those to go back. So don't release and don't import images until there is room.

1. Measure as a release does. This fails at 80 percent or more. `K3S_IMAGE_STORE` is the folder with
   the images, `/var/lib/rancher/k3s` if your settings of k3s don't say otherwise:

    ```sh
    python3 -I -B deploy/charts/observability/files/image-filesystem.py check "$K3S_IMAGE_STORE"
    ```

2. `findmnt --target "$K3S_IMAGE_STORE"` shows which disk it is. Set `CHECK_ROOT` to a folder on it,
   and go down one level at a time:

    ```sh
    du -x -h -d 1 -- "$CHECK_ROOT"
    ```

3. Look for old caches of builds and tests, models that nobody uses, logs, and the catalogs of
   earlier nights. Delete only what can be made again, and keep the images of the version before.
   [Some of the catalogs are still in use](nightly-refresh.md#make-room-on-the-disk).

### The data of the site

As root on the host, look at how much a volume uses. `data_path` is its folder:

```sh
du -sh "$data_path"
df -h "$data_path"
```

| Data | Limit | When it is full |
|---|---:|---|
| Quotas (`quota-redis`) | 512 MiB to start and to rewrite its file, 112 MiB for one file | Redis doesn't start, or the entry refuses new searches. |
| Open conversations (`session-redis`) | 512 MiB. Nothing enforces it. | New searches fail when the disk is full. |
| Model files | 64 GiB | [The check](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#check-a-shared-host) warns above 80 % and refuses another copy above 95 %. |
| Folder of `sync` (`--state-root`) | 16 MiB and 128 receipts | `sync` stops with `product_operation_failed` and `ValueError`. |
| Searches that visitors shared | 100 MiB | No new ones are stored. The search goes on. |

**If a Redis store grows,** it can't write its new, smaller file, which it does once an hour. Its
log says why. Never delete a file under a running Redis.

**If `quota-redis` doesn't start any more,** give it an empty volume. Everybody then has the full
quota again, and nothing else is lost.

**If `session-redis` has lost its data,** first see whether it has the right volume. [Messages and
codes](messages.md#a-line-in-a-log) explains the lines in its log.

## What can't come back

There is no backup, because almost everything can be made again. [The installation](install.md)
does that, but it takes hours or days. When a disk is gone, you lose this:

| What | What it means for you |
| --- | --- |
| The file of the [scope model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#scope-model-and-answer-model) | You can't download it, because we haven't published it yet. **Without a copy, you can't build the site again as it was.** So keep one on another machine. |
| The other models, images, code | Nothing is lost. They come from the internet again. |
| Catalog and index | Nothing is lost. The site reads the source again and computes everything, which takes more than ten hours. |
| Datasets that you took out by hand | They come back into the search, if they are still public at the source. So keep a list. |
| Open conversations and quotas | Visitors start again, with the full quota. |
| Searches that visitors shared | They are gone. |
| Logs and numbers of the monitoring | They are gone, for up to 13 months back. |
| The database of k3s, with all Secrets | You make all Secrets again. The copy from an [update of k3s](k3s-update.md#3-change-the-version) doesn't help, because it is on the same disk. It holds all Secrets, so delete it yourself after a week. |
| The private keys of your CAs | You make new CAs, and all certificates again. Only a copy in another safe place prevents that. |
| Settings of the site and of the refresh | You write them again. Without your notes, this is the hard part. |

### The site record

Write these down now, in a private place that doesn't depend on the site. They also tell you what
"as before" means after a repair:

- the commit and the Helm revision of the last good release, and the file with the values
- the digests of the images and models
- the selector of the Service `conversation-api`, and the labels of its Pods
- the ConfigMap with the read-only user
- which volume belongs to which claim, above all those of the index and of both Redis stores
- where the lock file of the site lease and the settings of the refresh are
- the datasets that you took out by hand
- as long as somebody works on the site: who has the lease, and why the maintenance page is on

## The index is gone or damaged

The index can be built again from the metadata that the machine still has. Until it is ready, the
site finds nothing. This way is for a site that `install` made, and that has no nightly refresh.
With a refresh, the newest catalog is in the folder of the refresh, so [start from
nothing](#rebuild-from-empty-storage) instead.

### Make room for a new index

This keeps the damaged index beside the new, empty folder. Set `site_folder` to `storage.folder` of
your settings:

```sh
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/opensearch-search --replicas=0
kubectl --namespace "$SITE_NAMESPACE" wait --for=delete pod/opensearch-search-0 --timeout=5m
mv "$site_folder/index" "$site_folder/index.$(date +%F-%H%M)"
mkdir -m 0700 "$site_folder/index"
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/opensearch-search --replicas=1
kubectl --namespace "$SITE_NAMESPACE" rollout status statefulset/opensearch-search --timeout=10m
```

Then [start the installation](install.md#start-the-installation) again. It sees that the index is
missing, computes the vectors and lets the site use the new index.

## Rebuild from empty storage

This makes the whole site again in a new folder. You need the site record, and time for the vectors.
[What you need](install.md#what-you-need) for an installation says how long they take.

1. If the office VM still runs, show its [maintenance page](release.md#show-the-maintenance-page).
   It stays on until the end.
2. If the machine or its disk is new, [prepare the machine](install.md#prepare-the-machine).
   If k3s still runs, do [the other steps before a repair](#before-you-repair-something) instead, and
   look at the volumes with `kubectl get persistentvolumes`. **Go on only if** those of the site have
   the policy `Retain`, because their data then stays on the disk. Now remove the old site, and make
   a new folder. The names are those that `install` gives. If yours differ, write your own:

    ```sh
    helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
    kubectl --namespace "$SITE_NAMESPACE" delete pvc --ignore-not-found models catalog dictionary \
      data-{index-opensearch-search,sessions-session-redis,quota-quota-redis}-0
    kubectl delete persistentvolume --ignore-not-found \
      "$SITE_NAMESPACE"-{models,catalog,dictionary,index,sessions,quota}
    kubectl label namespace "$SITE_NAMESPACE" depositarai-folder-
    sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai-new
    (umask 077 && printf new > /srv/depositarai-new/mark)
    ```

    The Secrets of the old site stay in the namespace. The last line lets the new folder take it
    over nevertheless. If the site has a nightly refresh, also delete its claim `cache_claim` and
    the volume of this claim.

3. Write the settings from the site record. `storage.folder` is the new folder, and `refresh.root`
   stays empty for now. If the site runs our own models, put [their
   files](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md) into the
   folder `models` in it.
4. [Set the names](install.md#set-the-names) with the new folder, and [start the
   installation](install.md#start-the-installation).
5. Give the refresh a new, empty folder, and [turn it on as for the first
   time](nightly-refresh.md#turn-it-on-for-the-first-time). The old record doesn't fit any more.
6. Take the datasets of your list [out of the search](nightly-refresh.md#withdraw-a-dataset) again.
7. Check that [old data is deleted](visitor-data.md#set-up-the-deletion), because the volumes are
   new.
8. Take the page off, and search at once. If there are no results, show it again.
