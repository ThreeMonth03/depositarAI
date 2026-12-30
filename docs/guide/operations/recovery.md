# Repair

Something is broken, and visitors or the next night will notice it. If an e-mail brought you here,
read its part in [Alarms](alarms.md) first. Otherwise, find your case:

| What happened | Go to |
| --- | --- |
| The new version has a problem. | [Go back with `install`](update-the-site.md#go-back-to-the-version-before) if it made your site. Otherwise, [go back with a release](release.md#go-back). |
| The machine was off. | [After a restart of the machine](#after-a-restart-of-the-machine) |
| The refresh was cut off, and its record names a new catalog as `pending`. | [Finish an interrupted refresh](#finish-an-interrupted-refresh) |
| The refresh stopped because `refresh.json` is missing or old. | [The record is lost or old](#the-record-is-lost-or-old) |
| The refresh worked, but the new catalog is wrong. | [Leave a wrong catalog](#leave-a-wrong-catalog) |
| A disk is full, or Redis doesn't start. | [Full storage](#full-storage) |
| A graphics card fails. | [Use another model until you replace it](models.md#a-graphics-card-fails-or-is-replaced) |
| The index is damaged. | [Build it again](#the-index-is-gone-or-damaged) |
| The machine or its disk is gone. | [See what you lose](#what-cant-come-back), and then [start from nothing](#rebuild-from-empty-storage) |
| A certificate has ended. | [Renew it](certificates.md#renew-a-certificate) |

## Before you repair something

If visitors still get good results, there is no hurry. Do these steps in this order, but not [while
the refresh works](../operations.md#what-runs-when):

1. On the host, open `tmux`, so that a lost connection stops nothing.
2. Run [`site`](../operations.md) in your checkout and set the [names](../operations.md#names-in-the-commands).
3. [Take the site lease, and show the maintenance page](release.md#show-the-maintenance-page). Open
   the public address. **Go on only if** you see the page there. A site without a machine in front
   has no such page, so do [this instead](../operations.md#on-a-site-from-install), also when you
   are done.
4. [Save what is running](#see-what-is-running), and wait two and a half minutes. A search that has
   already started can take two minutes.
5. Note whether the timer of the refresh is on, and turn it off. Without a refresh, skip this step:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    as_refresh systemctl --user is-active depositarai-k3s-refresh.{timer,service}
    ```

    Repeat the second command until it prints `inactive` or `failed` twice. If the first of the two
    lines stays `active`, the timer is still on, so read what the first command said and don't go on.

6. <a id="hold-the-lock"></a>Hold the lock of the refresh in a second window, until you press
   Ctrl+C:

    ```sh
    sudo flock --exclusive --nonblock "$REFRESH_ROOT" sleep infinity
    ```

    If this ends at once without a message, another program has the lock. Usually it is the hourly
    check, which starts at five past and can take 21 minutes. Wait for it, and never delete a file
    to get around it. A release, `install` and the commands `k3s-refresh` and `withdrawals` take
    this lock themselves, so let go of it before you run one of them.

### When you are done

1. [Compare what is running](#see-what-is-running) with what you saved. If you moved the searches to
   another catalog on purpose, or built the site again, leave this out: the next step checks it.
2. Let go of the lock, and [check the refresh](nightly-refresh.md#check-it-without-running-it). This
   passes only if the searches go to the right catalog, and exactly one API answers them. Without a
   refresh, the [first commands below](#see-what-is-running) must show exactly one API with `true`.
3. Take the maintenance page off, and search at once. If there are no results, show the page again.
4. [Read the check](alarms.md#read-both-checks) of the machine in front. It must say `ok`.
5. Turn on the timer of the refresh, unless it was off before the repair, and give back the lease
    with `exec 8<&-`:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
    ```

**If a step fails, show the page again, and leave the timer off.** The alarm of the refresh can stay
until the next good night, because it shows how the last one ended.

### See what is running

This shows the releases of the site, the slot of the catalog, and each API behind it. `true` means
that this API is ready, and there must be exactly one:

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api \
  -o 'jsonpath={range .items[*].endpoints[*]}{.targetRef.name} {.conditions.ready}{"\n"}{end}'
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
    jq -e --sort-keys '[.items[] | select(.metadata.deletionTimestamp == null)
      | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))]
      | select(length == 1) | .[0].metadata.labels | del(.["pod-template-hash"])'
}
SAVED_API=$(mktemp) &&
  (set -o pipefail; serving_api | tee "$SAVED_API") &&
  test -s "$SAVED_API" || { rm -f -- "$SAVED_API"; unset SAVED_API; false; }
```

It prints the ID of the Service, its whole selector, and the labels of the Pod that is ready. **If no
API is ready, or more than one, it fails and saves nothing.** Then write down the slot, and repair the
site without this comparison. After the repair, the slot must be the same, and the first block must
show exactly one API with `true`. If you could save it, compare it in the same shell:

```bash
test -s "${SAVED_API:-}" &&
  (set -o pipefail; serving_api | diff "$SAVED_API" -) &&
  echo "The same API gets the searches."
```

**Stop if** the last line is missing.

## After a restart of the machine

k3s starts everything by itself, and some minutes later visitors can search. **So show the
[maintenance page](release.md#show-the-maintenance-page) before you turn the machine off, or as
soon as you see that it was off.** Leave it on until the first five of these are done:

1. [What is too old is deleted](visitor-data.md#after-a-time-offline). This comes first, because old
   data must not be used or collected again.
2. The node is `Ready`, and all Pods are `Running` with two equal numbers.
3. The claims of the index and of both Redis stores have the same volumes as before. This shows them:
   `kubectl --namespace "$SITE_NAMESPACE" get pvc`
4. The record of the refresh has no `pending` slot. It has one if the machine went down during a
   refresh. Then [finish this refresh](#finish-an-interrupted-refresh), or the next check fails.
   Leave the page on, and come back here for step 5.
5. Compare [`site`](../operations.md) with the last good version. The [check of the
   refresh](nightly-refresh.md#check-it-without-running-it) passes.
6. Take the page off, and search at once. This can take longer than usual, because the first
   search loads the local answer model. If there are no results, show the page again. [The
   check](alarms.md#read-both-checks) of the machine in front must say `ok`.

If you had turned off the timer of the refresh, turn it on now. If you took the site lease, give it
back with `exec 8<&-`.

## Finish an interrupted refresh

The refresh builds a new copy of the catalog, called a slot, and then moves the searches to it.
Before it builds the index, it notes the new slot as `pending` in its record. It removes this note
when the searches have moved. After a failure, it first checks that the old slot answers, and then
removes the note too.

If this check also fails, or if the refresh is cut off, the note stays. Until you clear it, no
refresh and no release starts. If both slots use the same list, the hourly check still takes out
private or deleted datasets. Restorations wait. You can still take out a dataset by hand if the
command can tell which slot serves the searches. Check the record:

```sh
sudo jq '{active: .active.slot, previous: .previous.slot, retiring: .retiring.slot, pending: .pending.slot}' \
  "$REFRESH_ROOT/refresh.json"
```

If `retiring` names a slot, the next refresh finishes removing it. You can no longer go back to it.

If `pending` isn't `null`, do [the steps before a repair](#before-you-repair-something), also if the
site works, because the searches move to another copy. Don't hold the lock, because the next command
takes it. `REFRESH_CONFIG` is the [settings file of the
refresh](nightly-refresh.md#check-it-without-running-it). First take out the datasets that are no
longer public. The old catalog can still show them:

```sh
as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
```

This can take 20 minutes. `status` and `reason` in the result say how you go on:

| Result | What to do |
| --- | --- |
| `incomplete` with `slot_pending` | Go on, also with the exit code 1. This is the normal result here. The source was asked about every dataset. |
| `incomplete` with `datasets_left` | There wasn't enough time for all datasets. Run the command again. |
| `anomaly` | So many datasets are missing that the command took none of them out. [Look at the source, and accept the change](nightly-refresh.md#accept-a-large-change) if they are really gone. Then run the command again. If the source is wrong, wait until it is repaired. |
| `skipped` | Another program has the lock. Wait for it, and run the command again. |
| `failed` | If the source doesn't answer (`withdrawal_source_unavailable`), go back first. The check after that asks it again. With another `reason`, [repair the cause](withdraw-a-dataset.md#if-it-cant-be-taken-out), and run the command again. |

Then go back:

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback
```

It moves the searches back to the old catalog and checks that it answers. **It worked if** it prints
`rolled_back`, or `nothing_pending` when you run it once more. Otherwise, read `stage` and
`exception`, repair the cause, and run it again.

<a id="ask-the-source-again"></a>**Before you open the site, ask the source once more** about the
datasets of this catalog:

```sh
as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
```

**Go on only if** it prints `checked`. If the source doesn't answer, leave the site closed, and run
the check again later. The table above explains `datasets_left`, `anomaly`, `skipped` and other
faults. After an interrupted refresh, there are then two ways to go on:

- **The machine has restarted:** leave the page on, and go on with step 5 of [After a restart of the
  machine](#after-a-restart-of-the-machine).
- **Otherwise,** [finish the repair](#when-you-are-done).

## Check the deletion contact

Before you go back to a release without `operator`, check the Secret `site-notice`. If visitors
can share searches, the website needs `trace-deletion-contact` to start. This is the address
where visitors can ask you to delete a shared search.

```sh
kubectl --namespace "$SITE_NAMESPACE" get secret site-notice \
  --output jsonpath='{.data.trace-deletion-contact}' | grep -q . && echo "has the entry"
```

If this prints nothing, restore the entry before you go back.

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## The record is lost or old

The refresh keeps its record in `refresh.json`: which catalog answers the searches, which one came
before, and which ones you rejected. It also notes the last switch between two catalogs. If the
file is missing or comes from before that switch, the refresh, the hourly check, `--use-previous` and
a release stop, so that a rejected catalog can't come back unnoticed. The searches go on.

1. Do [the steps before a repair](#before-you-repair-something).
2. Put the newest copies of `refresh.json` and `refresh-settings.json` back into the refresh root,
   with the owner of the folder and mode `0600`. The folder in `active` must be there too.
3. Run [`site`](../operations.md). It compares the record with the running site and says what still
   differs.

Don't put an old file for the catalog download back. The hourly check makes a
new one without the withdrawn datasets. If you have no copy of the record,
[make the catalog anew](update-the-site.md#make-the-catalog-anew).

## Leave a wrong catalog

Often you don't need to go back:

- A few datasets must not appear: [take them out](withdraw-a-dataset.md). This works
  within minutes.
- The source had a mistake: the next refresh reads it again.
- A new version of the code made the mistake: release a corrected one, and wait for the next
  refresh.

If the whole catalog is wrong, do [the steps before a repair](#before-you-repair-something).
Then restore the previous catalog and [finish the repair](#when-you-are-done). If you are
also going back to an older program, use only the catalog step below, with the timers off.

<a id="restore-the-previous-catalog"></a>

### Restore the previous catalog

Keep the running version checked out. Let go of the refresh lock, because the command takes it.
`REFRESH_CONFIG` is the [settings file of the refresh](nightly-refresh.md#check-it-without-running-it):

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --use-previous
```

It checks the old catalog and its index, starts its search API if that is off, and moves the
searches to it. Datasets that you or the hourly check have taken out stay out. **It worked if** it
prints `restored` or `already_restored`. Then [ask the source](#ask-the-source-again), and open the
site only after `checked`. If you are also changing the program, continue with the older version
now. Keep the page and the timers as they are.

**Until a night after a release ends with `refreshed`**, the site still searches the old
catalog. If the previous slot belongs to another release, the command changes nothing and
returns `{"status": "failed", "reason": "previous_release", ...}`. If the program is wrong,
go back with the serving catalog. If that catalog is wrong too, correct the source and
refresh it, or rebuild it with the version you need.

**If it fails,** keep the maintenance page on, and [look whether a slot is
`pending`](#finish-an-interrupted-refresh). If so, finish that refresh. If not, the old catalog can't
be used. Take out the wrong datasets, or wait for the next refresh with a corrected source or version.
If visitors can't use the site until then, [build a new catalog](#the-index-is-gone-or-damaged).

**From now on, the refresh waits for you,** so that the wrong catalog doesn't come back. Each night
ends with `paused` and `catalog_rejected`. When the source is right again, let it run. You can do this
at any time outside of the refresh:

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --resume
```

With `resumed`, the next night makes a new catalog. If the source still gives the same wrong one, the
refresh pauses again. Both commands can also print one of these:

- `refresh_disabled`: your settings turn the refresh off. These commands can't work then.
- `no_previous_catalog`: the record names no catalog to go back to. Look whether `REFRESH_ROOT` is the
  right folder before you build a new one.

## Full storage

### The disk with the images

A release needs room for its images: with 12 GB more, the disk must still be less than 80 % full.
From 85 % on, Kubernetes itself deletes images that no Pod uses, until the disk is at 80 % again. You
need those to go back, and would have to download them again. With less than 5 % free, it also ends
Pods. So first make room. Until then, don't release, don't go back, don't look at [what would
change](release.md#see-what-would-change), and don't import images, because all of these fill the
disk.

1. This finds the disk with the images, and prints how full it is and how many bytes are missing. If
    the node has all images of the version already, write `check` in place of `reserve`, which
    leaves out the 12 GB. In the same shell, `install` and a release measure this disk too. If your
    images are somewhere else, [set `K3S_IMAGE_STORE` in every
    shell](release.md#what-the-host-needs):

    ```sh
    export K3S_IMAGE_STORE="$(sudo findmnt -no TARGET --target /var/lib/rancher/k3s/agent/containerd)"
    python3 -I -B scripts/operations/image-filesystem.py reserve "$K3S_IMAGE_STORE"
    ```

    If it answers `Permission denied`, your account may not enter a folder on the way to the images.
    Usually this is the folder `agent` of k3s. Let your account pass through it, without reading it,
    and try again: `sudo setfacl -m "u:$USER:x" /var/lib/rancher/k3s/agent`. If the answer stays the
    same, `sudo namei -l "$K3S_IMAGE_STORE"` shows the rights of each folder on the way.

2. This lists candidates: images that no Pod uses, and that neither the version that runs nor the one
    before needs. It leaves out images without a name. [Step 3 of Go back](release.md#go-back) shows
    the revisions of these two versions. If there is no version before, write the same number twice:

    ```sh
    RUNNING=    # the Helm revision of the version that runs
    BEFORE=     # the one of the version before
    bash scripts/operations/unused-images.sh "$RUNNING" "$BEFORE"
    ```

    Other programs on this host can need an image too. Delete only what you know.

3. Delete them one at a time. `id` is the first word of the line, with `sha256:`. **Never delete
    files below `/var/lib/rancher` yourself,** or k3s doesn't find its images any more:

    ```sh
    sudo "$(command -v k3s)" crictl --timeout 5m rmi "${id:?}"
    ```

    Images share parts, so the disk gets less room than the list says. After the first image, look at
    the site before you go on. The alarm of this disk ends below 75 %.

4. If this isn't enough, look for something else on this disk. Begin with `$K3S_IMAGE_STORE` as
   `CHECK_ROOT`, and go down one level at a time:

    ```sh
    sudo du -x -h -d 1 -- "$CHECK_ROOT"
    ```

    Look for logs, models, and the catalogs of earlier nights. Delete only what can be made again.
    Keep the models of the version that runs and of the one before.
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
| Model files | 64 GiB. Nothing enforces it. | You can't copy another model. |
| Folder of `stage-catalog` (`--state-root`) | 16 MiB and 128 reports | `stage-catalog` stops with `product_operation_failed` and `ValueError`. |
| Searches that visitors shared | 100 MiB | No new ones are stored. The search goes on. |

**If a Redis store grows,** it can't write its new, smaller file, which it does once an hour. Its
log says why. Never delete a file under a running Redis.

**If `quota-redis` doesn't start any more,** delete its files. Everybody then has the full quota
again, and nothing else is lost. If a command fails, those after it don't run. Repair the cause, and
run all of them again:

```sh
kubectl --namespace "$SITE_NAMESPACE" scale statefulset/quota-redis --replicas=0 &&
  kubectl --namespace "$SITE_NAMESPACE" wait --for=delete pod/quota-redis-0 --timeout=5m &&
  volume=$(kubectl --namespace "$SITE_NAMESPACE" get pvc/data-quota-quota-redis-0 \
    --output 'jsonpath={.spec.volumeName}') &&
  quota=$(kubectl get "pv/${volume:?}" \
    --output 'jsonpath={.spec.local.path}{.spec.hostPath.path}') &&
  sudo rm -rf -- "${quota:?}/appendonlydir" &&
  kubectl --namespace "$SITE_NAMESPACE" scale statefulset/quota-redis --replicas=1
```

**If `session-redis` has lost its data,** first see whether it has the right volume. [Messages and
codes](messages.md#a-line-in-a-log) explains the lines in its log.

## What can't come back

There is no backup, because almost everything can be made again. [The installation](install.md)
does that, but it takes [some hours](install.md#tested). When a disk is gone, you lose this:

| What | What it means for you |
| --- | --- |
| Models, images, code | Nothing is lost. They come from the internet again. Only models of your own need a copy on another machine. |
| Catalog and index | Nothing is lost. The site reads the source again and computes everything. |
| Datasets that you took out by hand | They come back into the search, if they are still public at the source. So [save the list](withdraw-a-dataset.md#save-the-list) after each of them. |
| Open conversations and quotas | Visitors start again, with the full quota. |
| Searches that visitors shared | They are gone. |
| Logs and numbers of the monitoring | They are gone, for up to 13 months back. |
| The database of k3s, with all Secrets | You make all Secrets again. The copy that an [update of k3s](k3s-update.md#3-change-the-version) leaves under `/var/backups` doesn't help, because it is on the same disk. It holds all Secrets, so delete it yourself after a week. |
| The private keys of your CAs | You make new CAs, and all certificates again. Only a copy in another safe place prevents that. |
| Settings of the site and of the refresh | You write them again. Without your notes, this is the hard part. |

### What to keep elsewhere

[Keep on another machine](install.md#keep-on-another-machine) says when and how you copy the
settings and the list of withdrawn datasets. Save the private keys and the settings of the
monitoring off the host too. Keep the last good commit, Helm revision, image and model digests, API
selector and Pod labels, read-only user ConfigMap and volume assignments with them.

Two things aren't in `site.yaml`, so note them after each change:

- **The entry and the summaries:** `python3 scripts/depositarai.py site` shows their state after
  `Public entry` and `Summary`.
- **The machine in front:** its settings are in `nginx.conf` in [its
  folder](machine-in-front.md#change-the-settings-of-the-machine-in-front).

Copy `refresh.json` after every night and after every refresh command you run by hand.
Even a failed switch can leave a new mark when the site goes back to the same catalog.
Keep `refresh-settings.json` with the copy, and the [list of
withdrawals](withdraw-a-dataset.md#save-the-list).

If a copy stops with `No space left on device`, it isn't complete. Keep the older one, make room where
the copies are, and copy again. The list and the record are small, so save them first.

## The index is gone or damaged

- **Only the index is lost,** and `install` made the site: [make the catalog
  anew](update-the-site.md#make-the-catalog-anew). The settings, the keys and the list of withdrawn
  datasets stay.
- **The folder of the site or the whole machine is lost,** or the site isn't from `install`: [start
  from nothing](#rebuild-from-empty-storage).

Until the index is ready, nobody can search.

## Rebuild from empty storage

This makes the whole site again, from an empty machine or in a new folder on the old one. You need
[what you kept on another machine](install.md#keep-on-another-machine), and time for the vectors.
[What you need](install.md#what-you-need) says how long they take.

1. If the [machine in front](machine-in-front.md) still runs, [show its maintenance
   page](open-to-visitors.md#shut-visitors-out-at-once). It stays on until step 6.
2. **On a new machine,** [prepare it](install.md#prepare-the-machine) as on the first day. After
   [the commands for the code](install.md#get-the-code-and-the-tools), and before you install
   Kubernetes, switch to the version of your copy. Set `backup` to the path of your folder
   `my-site-before.…` first:

    ```sh
    cd ~/depositarAI &&
      git switch --detach "$(cat "${backup:?}/commit")" &&
      bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
    ```

    **If k3s still runs,** do [the other steps before a repair](#before-you-repair-something)
    instead, [save the list](withdraw-a-dataset.md#save-the-list) of withdrawn datasets, and look at
    the volumes with `kubectl get persistentvolumes`. **Go on only if** those of the site have the
    policy `Retain`, because their data then stays on the disk. Now remove the old site, and make a
    new folder. The names are those that `install` gives. If yours differ, write your own:

    ```sh
    helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --ignore-not-found &&
    kubectl --namespace "$SITE_NAMESPACE" delete deployments,pods --all &&
    kubectl --namespace "$SITE_NAMESPACE" delete pvc --ignore-not-found \
      models catalog cache dictionary \
      data-{index-opensearch-search,sessions-session-redis,quota-quota-redis}-0 &&
    kubectl delete persistentvolume --ignore-not-found \
      "$SITE_NAMESPACE"-{models,catalog,cache,dictionary,index,sessions,quota} &&
    existing=$(kubectl get namespace "$SITE_NAMESPACE" --ignore-not-found -o name) &&
    { test -z "$existing" || kubectl label namespace "$SITE_NAMESPACE" depositarai-folder-; } &&
    sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai-new &&
    printf new | install -m 0600 /dev/stdin /srv/depositarai-new/mark
    ```

    If a command fails, the ones after it don't run. Repair the cause, and run all of them again.
    The Secrets of the old site stay in the namespace. The last line lets the new folder take it
    over nevertheless. If `cache_claim` in the [settings of the
    refresh](nightly-refresh.md#the-settings) isn't `cache`, delete this claim and its volume too.

3. Put the folder `site` of your copy back as `~/my-site`, and write the new folder into
   `storage.folder`. If the site runs our own models, put [their
   files](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md) into the
   folder `models` in it.

    **On a new machine,** [prepare the cards](models.md#use-your-own-card-for-the-reranker) if models
    run on them. If the site has visitors, write `publicEntry: {enabled: false}` for now, and take
    out `entry`, `logCleanupConfirmed`, `countryCollector`, `rawQuestionEvents` and `sharedSearches`.

4. [Set the names](install.md#set-the-names) with the new folder. On a new machine, write the key of
   the model service into `~/model-key.txt` again, and [store it](install.md#store-the-key). Then
   [start the installation](install.md#start-the-installation). The refresh now runs as your
   account. If another account ran it before, its timers must stay off.
5. [Put the list of withdrawn datasets back](withdraw-a-dataset.md#put-the-list-back). Without a
   copy, [take out](withdraw-a-dataset.md) each of them by hand. Then [ask the source once
   more](#ask-the-source-again). **Go on only if** this prints `checked`. Now [open the
   site](install.md#open-the-site) on the machine itself, and search.
6. **For visitors on a new machine,** go through [Open the site to visitors](open-to-visitors.md)
   from the start, with your settings from before. The logs, the certificates of the listener
   and the monitoring need all of these steps again, so allow several days. Before you [let a few
   visitors in](open-to-visitors.md#let-a-few-visitors-in), set the entry and the summaries [as they
   were](alarms.md#close-or-limit-the-entry), because a new site begins with the usual quotas.

    **If k3s still ran,** check that [old data is deleted](visitor-data.md#set-up-the-deletion),
    because the volumes are new, and [finish the repair](#when-you-are-done).
