# Recovery

This page is for the times when the site doesn't do what it should. First find
your case:

| What happened | Go to |
| --- | --- |
| The new version of the site has a problem. | [Going back to the version before](release.md#go-back) |
| The nightly refresh stopped in the middle, and its record has a `pending` slot. | [Finish an interrupted refresh](#finish-an-interrupted-refresh) |
| The refresh worked, but the new catalog is wrong. | [Leave a wrong catalog](#leave-a-wrong-catalog) |
| The machine was off. | [After a restart of the machine](#after-a-restart-of-the-machine) |
| A disk or a store is full. | [Full storage](#full-storage) |
| The index is damaged, or the disk is gone. | [Rebuild from empty storage](#rebuild-from-empty-storage) |
| A certificate ended. | [Certificates](certificates.md#renew-a-certificate) |
| A command failed, and you don't know what it means. | [What to do first](alarms.md#what-to-do-first) |

## Before you repair something

If visitors still get good results, there is no hurry. Do these steps in this order
before you change anything:

1. Set the names of [Prepare](release.md#prepare), with the commit that the site runs
   now, and [save what is running](#see-what-is-running).
2. Show [the maintenance page](release.md#2-show-the-maintenance-page) on the office
   VM. Open the public address, and go on only when you see the page there.
3. Wait two and a half minutes. A search that has already started can take two
   minutes, and it should still end well.
4. Turn off the timer of the nightly refresh. Wait until the second command prints
   `inactive` or `failed`, and until the list has no Job `catalog-staging` that still
   runs:

   ```sh
   as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
   as_refresh systemctl --user is-active depositarai-k3s-refresh.service
   kubectl --namespace "$SITE_NAMESPACE" get jobs
   ```

5. Take the site lease, so that nobody else changes the site at the same time.
6. <a id="hold-the-lock"></a>Hold the lock on the refresh root in a second window. It
   stays yours until you press Ctrl+C:

   ```sh
   sudo flock --exclusive --nonblock "$REFRESH_ROOT" sleep infinity
   ```

   If this ends at once, somebody else has the lock. Most often it is the hourly check
   for withdrawn datasets. It starts at five past every hour and can take 21 minutes.
   Wait for it, and never delete a file to get around it.

   A release and every `k3s-refresh` or `k3s-visibility` command take this lock
   themselves. Let go of it just before you run one of them.

Stay away from 19:25–20:48 UTC, when the refresh works.

### When you are done

Go back in the other order. The page stays on until steps 1 and 2 have passed:

1. [Compare what is running](#see-what-is-running) with what you saved.
2. Let go of the lock, and [check the route](nightly-refresh.md#check-it-without-running-it).
   The command passes only if the searches go to the right catalog, exactly one API
   answers them, and that API is ready.
3. Take the page off, and search through the public address. Then
   [read the check](alarms.md#read-both-checks) of the office VM. It must say `ok`.
4. Turn the timer on, and give back the lease.

**If one of these steps fails, show the page again, and leave the timer off.**

The check of the nightly refresh can still fail now, because it shows how the last night
ended. Only the next night can change that. Look at it after the next refresh.

### See what is running

This shows the releases of the site, the slot of the catalog, and whether an API behind
it is ready:

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" get service conversation-api \
  -o 'jsonpath={.spec.selector.depositarai-catalog-slot}{"\n"}'
kubectl --namespace "$SITE_NAMESPACE" get endpointslices \
  -l kubernetes.io/service-name=conversation-api
```

Before a repair, also save which API gets the searches. In the shell of the repair:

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

It prints the ID of the Service, its whole selector, and the labels of each Pod that it
leads to. After the repair, compare:

```bash
serving_api | diff "$SAVED_API" - && echo "The same API gets the searches."
```

**Stop if** the last line is missing. The check of the refresh looks only at the slot, so
it doesn't see when another line of the selector has changed. There are two exceptions. If
the repair moved the searches to another slot on purpose, only the name of the slot may
differ. If you built the site again, there is nothing to compare.

### The site record

Keep these facts in a private place that doesn't depend on the site. Without them,
you can't tell what "as before" means:

- the commit and the Helm revision of the last good release, and the file with the
  values
- the digests of the images and models
- the whole selector of the Service `conversation-api` and the labels of its Pods. Only
  the slot in them changes, with each new catalog.
- the ConfigMap with the read-only user
- which volume belongs to which claim, above all those of the index and of both
  Redis stores
- where the lock file of the site lease and the settings of the refresh are

The code comes from the public repository, and everything else can be
[built again](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md).
There is no backup.

## Finish an interrupted refresh

The refresh builds a new copy of the catalog, called a slot, and then moves the
searches to it. If it stops between the two, its record keeps the new slot as
`pending`. Then the next refresh doesn't start, and a release refuses.

[Prepare the repair](#before-you-repair-something), but don't hold the lock: this
command takes it. `REFRESH_CONFIG` is the
[settings file of the refresh](nightly-refresh.md#check-it-without-running-it):

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback
```

It moves the searches back to the old catalog, starts the old search API again if
it was off, checks its version and its answer, and removes the `pending` entry. All
is well if it prints `rolled_back`. Then [finish the repair](#when-you-are-done). If it
fails, the entry stays. Read `stage` and `exception` in the output, fix the cause, and run
it again.

## Leave a wrong catalog

After the switch, no command goes back to the catalog of the day before. Often you
don't need to:

- If single datasets must not appear, [withdraw them](nightly-refresh.md#withdraw-a-dataset).
  That works within minutes.
- If the mistake came from the source, the next refresh reads the source again.
- If the mistake came with a new version of the code, release a corrected version
  and wait for the next refresh.

If the site can't stay like this, the slot of the day before still exists until the
next refresh. Going back is work by hand, so
[prepare the repair](#before-you-repair-something).

**Stop if** one of these is missing: the old bundle, its index, its claim, its
read-only user with the rights for that index, or its API. Then
[rebuild](#rebuild-from-empty-storage) instead.

Afterwards, the selector of the Service, the record of the refresh and
`cutover.refreshSlot` in the Helm values must all name that slot. If one of them
differs, the next release refuses. Then [finish the repair](#when-you-are-done).

## After a restart of the machine

k3s starts everything by itself. When the models are in the GPUs again, after some minutes,
visitors can search. **So show the [maintenance page](release.md#2-show-the-maintenance-page)
before you turn the machine off, or as soon as you see that it was off.** It stays on until
the first four of these checks are done:

1. [What is too old is deleted](visitor-data.md#after-a-time-offline), and the timers for it
   are on. This comes first, because old data must not be used or collected again.
2. The node is `Ready`, and all Pods are `Running` and ready.
3. The claims of the index and of both Redis stores are bound to the same volumes
   as before.
4. [The version, the catalog and the selector](#see-what-is-running) are those of
   the site record, and the
   [check of the refresh](nightly-refresh.md#check-it-without-running-it) passes.
5. Take the page off. A search through the office entry shows results, and
   [the check of the office VM](alarms.md#read-both-checks) says `ok`.

Only then turn on the timer of the refresh, if you had stopped it. If the machine
went down during a refresh, look for a `pending` slot
[as above](#finish-an-interrupted-refresh), and look at the check of the refresh after the
next night.

## Full storage

### The disk with the images

The [alarm](alarms.md#k3s-image-filesystem-at-75-percent) comes at 75 % and at 80 %.
From 80 %, a release refuses to start. Above that, k3s starts to delete images that
no Pod uses, and those are the ones that you need for going back.

1. Don't release and don't import images until there is room.
2. Find out which disk it is. `findmnt --target` shows it for the folder with the
   images, which is `/var/lib/rancher/k3s` unless the settings of k3s say
   otherwise. It isn't always the disk of `/`.
3. Set `CHECK_ROOT` to a folder on that disk and go down one level at a time with
   `du -x -h -d 1 -- "$CHECK_ROOT"`. Look at old build and test caches, downloaded
   models that nobody uses, old catalogs, and logs.
4. Delete only what can be made again. Keep the images of the version before.

Measure again with the command that a release uses. It fails at 80 % or more, and
when it can't measure:

```sh
python3 -I -B deploy/charts/observability/files/image-filesystem.py check "$K3S_IMAGE_STORE"
```

### The data of the site

This shows how much a volume uses. Run it as root on the host, and set `data_path`
to the folder of the volume:

```sh
du -sh "$data_path"
df -h "$data_path"
```

| Data | Limit | What happens when it is full |
|---|---:|---|
| Quotas (`quota-redis`) | 512 MiB in total to start and to rewrite, 112 MiB for one file | Redis doesn't start, or the entry refuses new searches because it can't count them. |
| Running searches (`session-redis`) | 512 MiB. Nothing enforces it. | New searches fail when the disk is full. |
| Model files | 64 GiB | [The check](install.md#check-a-shared-host) refuses another copy above 95 % and warns above 80 %. |
| Folder of `sync` (`--state-root`) | 16 MiB and 128 receipts | `sync` stops with `product_operation_failed` and the `error_type` `ValueError`. Other faults look the same, so count the `op-*` files in the folder. |
| Searches that visitors shared | 100 MiB | No new ones are stored. The search still works. |

**If a Redis store grows,** its automatic rewrite probably fails. Redis writes every
change to a file and makes a new, small file from time to time: once an hour, and
when the file has at least 64 MiB and has doubled. After two hours without a new
file, the Pod isn't ready any more. Read its log. Never
delete one of the files under a running Redis. If `quota-redis` doesn't start any
more, you have two ways:

- Start with an empty volume. All visitors get their full quota again and must pass
  the browser check again. Nothing else is lost.
- Keep the counts: stop the entry, copy the files to another disk, let a second
  Redis with the same version rewrite the copy, check the counts, and put the
  result back.

**If `session-redis` lost its data,** its log has one of these lines. In both cases, look
first whether it has the right volume:

| Line in the log | What it means |
| --- | --- |
| `session_redis_empty_volume` | The volume is empty. This is normal on a new site. On any other, the running searches are gone, and visitors start again. |
| `session_redis_log_missing` | The volume has files, but not the ones that Redis needs. It doesn't start. If the right files can't be found, give it an empty volume. |

## Rebuild from empty storage

This is the installation without the preparation of the host. You need the commit
from the site record. Everything else is made again: models, catalog, certificates
and secrets. Running searches, quotas and passed browser checks are gone, and
visitors simply start again.

1. [Prepare the repair](#before-you-repair-something). The maintenance page stays on
   until the end.
2. Check that the Service `conversation-api` no longer exists in the namespace. The
   build refuses to start next to a running site.
3. [Create new volumes](install.md#create-the-volumes). Don't write over the old
   ones as long as they may help to find the cause.
4. [Write the settings and secrets](install.md#write-the-settings-and-secrets) from
   the values in the site record.
5. [Build the catalog](install.md#build-the-catalog) and
   [start the site](install.md#start-the-site). If the office VM still runs, leave out its
   setup, and keep its page on.
6. Give the refresh a new, empty folder, and
   [set it up](nightly-refresh.md#turn-it-on-for-the-first-time) with the numbers of the new
   catalog. The old record doesn't fit any more.
7. Check that [old data is deleted](visitor-data.md#set-up-the-deletion), because the
   volumes are new. Then take the page off and
   [search through the entry](office-entry.md#search-through-the-entry).

## Practise a rebuild

You can build a second index next to the live site. It has its own namespace and its
own volumes, and no visitor sees it. It shows you whether your notes are complete
and how long the build takes. It uses the embedding model of the live site, so
searches can get slower meanwhile.

You need 32 GiB for the index and 2 GiB for the work, both with 50,000 free inodes,
and 1.5 CPU cores and 10 GiB of memory for OpenSearch and the Job. Plan eight hours.
They must end before 19:25 UTC.

### Check that the time is enough

Run this in the shell before the practice. It defines `phase2_window`, which fails
if a step doesn't fit before the next refresh. Its three numbers are the seconds for
the step, for checking it and for undoing it. `mutate` checks the time and then runs
a command. Undoing is always allowed.

```bash
set -euo pipefail
export KUBECONFIG="$HOME/.kube/config"
umask 077
phase2_window() {
  local now opens clock reserve=0 seconds
  local day=86400 refresh_start=$((19 * 3600 + 25 * 60))
  local refresh_end=$((20 * 3600 + 48 * 60))
  if (( $# != 3 )); then
    printf '%s\n' 'Provide rollout, verification and rollback seconds.' >&2
    return 1
  fi
  for seconds in "$@"; do
    if [[ ! $seconds =~ ^[1-9][0-9]{0,4}$ ]]; then
      printf '%s\n' 'Each phase needs a positive budget in seconds.' >&2
      return 1
    fi
    reserve=$((reserve + seconds))
  done
  now=$(date -u +%s) || return 1
  opens=$(date -ud '2026-12-15 04:30 UTC' +%s) || return 1
  clock=$((now % day))
  if (( now < opens || (clock >= refresh_start && clock < refresh_end) )); then
    printf '%s\n' 'The maintenance window is closed.' >&2
    return 1
  fi
  if (( reserve >= (refresh_start - clock + day) % day )); then
    printf '%s\n' 'Rollout, verification and rollback must finish before 19:25 UTC.' >&2
    return 1
  fi
}
mutate() {
  phase2_window "${@:1:3}" || return 1
  shift 3
  "$@"
}
```

### Run the practice

1. [Copy the metadata](install.md#copy-the-metadata) as for an installation.
2. Set `REHEARSAL_NS=depositarai-bootstrap-drill`. Write a file `REHEARSAL_INPUTS`
   with the volumes and claims for that namespace: the index
   (`data-index-opensearch-search-0`), the code, the bundle, the word lists and the
   work folder. Every volume needs a new name and a folder of its own, with the owner and
   the mode from [Create the volumes](install.md#create-the-volumes). The file also
   has the settings, the certificates and the administrator's Secret for this
   OpenSearch.
3. Write a file `REHEARSAL_VALUES` with the names of these objects, the node labels,
   the digests of the same images as on the live site, and
   `identity.embeddingManifest`.
4. Set `SITE_LEASE` to the lock file of the site, and `LIVE_REFRESH_ROOT` to the
   folder of the live refresh. Nobody else may hold one of the two locks.
5. Run the block. It installs the Job and then waits for you. Read `render.yaml`: every
   object must be in the namespace of the practice, and none may be a route. In a second
   terminal,
   [check the certificate and the administrator](install.md#check-the-certificate-and-the-administrator)
   with the names of the practice.

**Stop with Ctrl+C if** that check fails, or if one of these is true later. Search the live
site for the same things at least 20 times before you start, and again and again while the
Job runs:

- one search in a hundred fails, or one percentage point more than before
- a search takes 25 percent or 250 ms longer than before
- the site runs another version than before
- a disk or the free CPUs come near their limit
- you can't measure one of these

If the check is good, type `ready`:

```bash
(
  set -euo pipefail
  ns=depositarai-bootstrap-drill
  live=depositarai-shadow
  k() { kubectl --request-timeout=30s -n "$ns" "$@"; }
  exec 8<"$SITE_LEASE" 9<"$LIVE_REFRESH_ROOT"
  flock -xn 8
  flock -xn 9
  phase2_window 36500 120 900
  kubectl create namespace "$ns"
  k create -f "$REHEARSAL_INPUTS"
  chart() {
    local action=$1
    shift
    helm "$action" bootstrap deploy/k3s/chart -n "$ns" \
      -f deploy/k3s/values-shadow-cpu.yaml -f "$REHEARSAL_VALUES" \
      -f "$BOOTSTRAP_RECORD/catalog-values.json" \
      --set catalogStaging.enabled=true,route.enabled=false,storage.index=32Gi \
      --set catalogStaging.allowRoutedBootstrap=true,catalogStaging.useLiveEmbedding=true \
      --set catalogStaging.embeddingCPU=2,catalogStaging.wallSeconds=36000 "$@"
  }
  chart template > "$BOOTSTRAP_RECORD/render.yaml"
  PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight \
    --release-tls "$BOOTSTRAP_RECORD/render.yaml" \
    --kubeconfig "${KUBECONFIG:?select the rehearsal kubeconfig}" --namespace "$ns" || exit 1
  chart install
  kubectl -n "$ns" rollout status statefulset/opensearch-search --timeout=5m
  settings=$(k get job/catalog-staging -o json |
    jq -er '.spec.template.spec.volumes[] | select(.name=="settings").configMap.name')
  k get "configmap/$settings" -o json |
    jq -er '.data["inputs.json"]' > "$BOOTSTRAP_RECORD/inputs.json"
  expected=$(jq -er '.embedding.services["ollama-embedding"].image' \
    "$BOOTSTRAP_RECORD/inputs.json")
  actual=$(kubectl -n "$live" get deployment/filtered-embedding -o json |
    jq -er '.spec.template.spec.containers[] | select(.name=="filtered-embedding").image')
  test "$actual" = "$expected"
  read -r -p 'Type ready after TLS, admin and live health checks pass: ' approval
  test "$approval" = ready
  phase2_window 36200 120 900
  policy=bootstrap-drill-to-embedding
  kubectl -n "$live" create -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: $policy
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: depositarai-shadow
      app.kubernetes.io/component: filtered-embedding
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: $ns
          podSelector:
            matchLabels:
              app.kubernetes.io/name: depositarai-shadow
              app.kubernetes.io/component: catalog-staging
      ports: [{port: 11434, protocol: TCP}]
EOF
  cleanup() {
    local status=0
    kubectl --request-timeout=45s -n "$live" delete networkpolicy "$policy" \
      --ignore-not-found || status=1
    if ! k get job/catalog-staging -o json | jq -e '.status.completionTime' >/dev/null; then
      k patch job/catalog-staging --type merge -p '{"spec":{"suspend":true}}' || status=1
      kubectl -n "$ns" wait --for=delete pod -l job-name=catalog-staging \
        --field-selector=status.phase!=Failed --timeout=120s \
        || test -z "$(k get pods -l job-name=catalog-staging -o name \
          --field-selector=status.phase!=Failed)" || status=1
    fi
    return "$status"
  }
  trap cleanup EXIT
  trap 'exit 130' INT TERM
  chart upgrade --set catalogStaging.suspend=false
  deadline=$((SECONDS + 36200))
  while (( SECONDS < deadline )); do
    condition=$(k get job/catalog-staging -o json |
      jq -r '.status.conditions[]? | select(.status=="True") | .type')
    if grep -qx Complete <<< "$condition"; then break; fi
    if grep -Exq 'Failed|FailureTarget' <<< "$condition"; then
      k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
      exit 1
    fi
    sleep 15
  done
  grep -qx Complete <<< "$condition"
  k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
  jq -e --slurpfile expected "$BOOTSTRAP_RECORD/inputs.json" '
    .status == "vectors-complete" and .known_id_hit and .write_block and
    .manifest_sha256 == $expected[0].manifest_sha256 and
    .document_count == $expected[0].document_count and
    .computed_documents == .document_count and .reused_documents == 0 and
    .vector_chunk_count == $expected[0].vector_chunk_count
  ' "$BOOTSTRAP_RECORD/stage.json"
  cleanup
  trap - EXIT
)
```

The block holds both locks until it ends. So the hourly check for withdrawn datasets can't
run, and after three hours
[its alarm](alarms.md#dataset-visibility-check-stale) comes. That is normal here.

When it ends, also after Ctrl+C, the block stops the Job and removes the rule that let it use
the live embedding model. Check that both have happened, that the site runs the same version
as before, and that a search is as fast as before.

Then write down how long each part took. The practice index and its volumes
stay until you delete the namespace and the folders.
