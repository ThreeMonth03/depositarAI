# Nightly refresh

Every night, the site copies the metadata of all public datasets again. If something
changed, it builds a new copy of the search index and of the search API next to the
old one, checks it, and then moves the searches to it. Such a copy is called a slot.
Until the last step, visitors use the old one.

| Time (UTC) | What happens |
| --- | --- |
| 19:30 | The refresh starts. It doesn't start later than 19:32. |
| until 20:35 | It reads the source twice, builds the new slot and checks it. |
| 20:40 | It checks the new slot again and moves the searches to it. |
| 20:45 | The last moment for going back to the old slot |
| 20:46 | systemd stops a refresh that still runs. |

**Keep 19:25–20:48 UTC free.** No release, no repair and no test on the site then.

A second timer runs at five past every hour. It asks the source which datasets are
still public, and [takes the others out of the search](#withdraw-a-dataset).

## See whether it worked

The host reports the result to Healthchecks, which writes to you if something is
wrong. See [the alarm](alarms.md#depositar-k3s-refresh). To look yourself, read the
last lines of the log as the refresh account:

```sh
journalctl --user -u depositarai-k3s-refresh.service --since "3 days ago"
```

| `status` | What it means | What to do |
| --- | --- | --- |
| `refreshed` | The searches use the new catalog. | Nothing |
| `unchanged` | Nothing changed that matters for the search. | Nothing |
| `deferred` | There wasn't enough time or room for the new slot. The old one stays. | Nothing, if `last_success_at` in [the file with the result](alarms.md#depositar-k3s-refresh) is less than 50 hours old. If it is older or empty, read `reason`: `prepare_deadline` and `promotion_window_missed` are about time, and `scheduler_capacity` is about CPU, memory or GPUs. |
| `paused` | The refresh stopped so that you can look. The old slot stays. | See the next table. |
| `failed` | Something broke, it started outside its time (`outside_start_window`), or another program held the lock. The old slot stays. | Read `stage` and `exception`. If the record has a `pending` slot, [finish the refresh](recovery.md#finish-an-interrupted-refresh). |
| `skipped` | It has run today already, or somebody started it by hand at another time. | Nothing |

It pauses if something looks wrong at the source:

| `reason` | What it means |
| --- | --- |
| `refresh_missing_limit` | More than 20 datasets are gone. Often the source has a problem, and they come back the next night. |
| `refresh_changed_limit` | More than 200 datasets changed. |
| `refresh_count_anomaly` | There are more than twice as many datasets as before. |
| `catalog_embedding_identity_changed` | The model for the vectors is another one than that of the index. The index must be [built again](#when-the-index-must-be-built-again). |

The first three limits are in
[`refresh_policy.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/refresh_policy.py).
If the source really changed that much, the refresh pauses every night until a release
has higher limits.

A failed night never stops the site. The catalog is only a day older.

## Turn it on for the first time

**Not yet for another CKAN site than depositar.** The timers don't get its
[site file](another-ckan-site.md), so both would ask depositar.

The site must run already. Do these steps in this order, with your own account:

1. **The account.** The refresh runs as the
   [account of the site](install.md#prepare-the-host), whose UID is in `identity.uid`.
2. **Two folders.** One is the refresh root, for the record and the settings, with
   mode 0700. In it, `cache` is the folder of a volume of its own, because the search
   API reads the catalogs from there. Give `cache` a limit on the disk: a quota, or a
   file system in a file of fixed size that is mounted before the refresh starts. The
   other one is the [folder for the result](install.md#refresh-status-folder). All of them
   belong to the account of the site.
3. **The programs.** Do [Prepare](release.md#prepare) and
   [step 1](release.md#1-see-what-would-change) of a release, for the commit that runs. This
   makes the checkout and the Python for the refresh, and changes nothing on the site. Then
   set these names for the next steps:

   ```sh
   REFRESH_PYTHON=/var/lib/depositarai-release/tools/bin/python3
   REFRESH_CONFIG=$REFRESH_ROOT/settings.json
   REFRESH_KUBECONFIG=$REFRESH_ROOT/kubeconfig
   ```

4. **Rights in the cluster.** [Give the refresh its own user](#rights-in-the-cluster).
5. **The settings.** [Write them](#the-settings).
6. **The image of the vectors.** [Write down its digest](#write-down-the-image-of-the-vectors).
7. **The checks.** [Check the refresh without running it](#check-it-without-running-it), and
   run the hourly check once by hand. It also reads the first catalog, as the refresh will.
   It may take 21 minutes, and must print `"status": "checked"`:

   ```sh
   as_refresh "$REFRESH_PYTHON" -I -B scripts/depositarai.py k3s-visibility "$REFRESH_CONFIG" check-visibility
   ```

   **Stop if** one of the two fails. A refresh would fail for the same reason.
8. **The timers.** This installs the units and turns on the timer of the refresh:

   ```sh
   as_refresh "$REFRESH_PYTHON" -B -m depositarai.operations.deployment.k3s_release --refresh-units \
     "$REFRESH_PYTHON" "$REFRESH_CONFIG"
   ```

   It prints when the refresh runs next. This must be 19:30 UTC. Then turn on the timer of
   the hourly check:

   ```sh
   as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
   ```

**Don't release before the first night is over.** The first run writes the record that a
release with a refresh needs. Without the record, the release refuses to start. From then on,
every release names the refresh root.

Look at the result after each of the first two nights.

### Rights in the cluster

The refresh needs a kubeconfig with a user of its own, not that of an administrator. Put it
into `REFRESH_KUBECONFIG`, with mode 0600 and the account of the site as its owner. In the
namespace of the site, this user must be able to build a new search API, move the Service to
it, and delete the old one. The chart doesn't give it these rights. So write them into the
cluster yourself, with your administrator's `KUBECONFIG`:

```bash
REFRESH_USER=$(as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth whoami \
  --output 'jsonpath={.status.userInfo.username}') &&
kubectl --namespace depositarai-shadow apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: catalog-refresh}
rules:
  - {apiGroups: [""], resources: [pods], verbs: [list]}
  - {apiGroups: [discovery.k8s.io], resources: [endpointslices], verbs: [list]}
  - {apiGroups: [apps], resources: [deployments], verbs: [get, list, watch, create, patch, delete]}
  - {apiGroups: [""], resources: [configmaps, secrets], verbs: [create, delete]}
  - {apiGroups: [""], resources: [services], resourceNames: [conversation-api], verbs: [get, patch]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: catalog-refresh}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: catalog-refresh}
subjects:
  - {apiGroup: rbac.authorization.k8s.io, kind: User, name: "$REFRESH_USER"}
EOF
```

It must also see how much room the node has, and change the
[list of withdrawn datasets](#prepare-the-list). The chart gives it these rights, if the
values of the site name the user in `refresh.capacityReader` and `eligibility.writer`. If they
weren't there yet, release now, with an empty place for the refresh root.

Then check everything. Set `list_name` to the ConfigMap in `inputs.eligibility`:

```bash
may() {
  printf '%s: ' "$*"
  as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" --namespace depositarai-shadow auth can-i "$@"
}
for verb in get list watch create patch delete; do may "$verb" deployments.apps; done
for verb in create delete; do may "$verb" configmaps; may "$verb" secrets; done
for verb in get patch; do may "$verb" service/conversation-api; may "$verb" "configmap/$list_name"; done
may list endpointslices.discovery.k8s.io
may list nodes
may list pods --all-namespaces
echo "These must be no:"
may create secrets --all-namespaces
may get secrets
may patch configmaps
```

**Stop if** a line before `These must be no:` says `no`, or a line after it says `yes`.

### The settings

The refresh account must be able to read all files that the settings name, and nobody else.
So give it copies of the [API key](install.md#create-the-api-key), of the administrator's
password for the index, and of the CA of the index. These names are those of the
[installation](install.md#create-the-read-only-user):

```sh
for file in "$API_KEY_FILE" "$SHADOW_ADMIN_FILE" "$SHADOW_CA_FILE"; do
  sudo install -m 0600 -o "$site_account" -- "$file" "$REFRESH_ROOT/"
done
```

Then write `REFRESH_CONFIG`, a JSON file that belongs to the same account and has mode 0600.
All paths in it are absolute:

| Key | What to write |
| --- | --- |
| `root` | The refresh root |
| `cache_claim` | The claim whose volume is `cache` |
| `kubeconfig` | The file in `REFRESH_KUBECONFIG` |
| `api_key`, `admin_password`, `ca` | The three copies |
| `embedding` | The part `embedding` of `inputs.json`, which you saved when you [built the catalog](install.md#install-the-job) |
| `seed` | The first catalog: `bundle_id`, `manifest`, `vectors_sha256` and `documents` from the result of [the build](install.md#build-the-catalog), `revision` for the commit of the running API, and `bundle_path` |

`bundle_path` is the folder of the volume `inputs.catalogBundle`, the `BUNDLE_DIR` of the
installation. It belongs to the account of the site already. Don't write the folder in
`BOOTSTRAP_CACHE`, because only you can read that one.

### Write down the image of the vectors

The vectors of a new dataset must come from the same image as those in the index. So the
refresh root has a file with the digest of this image:

```bash
as_refresh bash -euc '
  set -o pipefail
  kubectl --kubeconfig "$1" --namespace depositarai-shadow \
    get deployment filtered-embedding --output json |
    jq -er ".spec.template.spec.containers[0].image | split(\"@\")[1]" \
    >"$2/compared-embedding-digest"' _ "$REFRESH_KUBECONFIG" "$REFRESH_ROOT"
as_refresh cat "$REFRESH_ROOT/compared-embedding-digest"
```

**Stop if** the last command shows another digest than
`embedding.services["ollama-embedding"].image` in `inputs.json`. That image built the index.

## Check it without running it

This changes nothing. It checks the certificates, the index, and that the searches go
to the slot in the record. Use it at any time when the refresh isn't running.
[Prepare](release.md#prepare) defines `as_refresh`, with the commit that runs. `REFRESH_CONFIG`
is the absolute path of the settings file:

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

If you don't know the path, look at the end of `ExecStart` in the installed service:

```sh
as_refresh systemctl --user cat depositarai-k3s-refresh.service
```

## Withdraw a dataset

When a dataset is no longer public, the hourly check takes it out of the search. You
don't need a new catalog for that. You can also do it by hand, with the names of
[the check](#check-it-without-running-it):

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-visibility "$REFRESH_CONFIG" \
  withdraw-dataset --dataset-id "$dataset_id"
as_refresh python3 -I -B scripts/depositarai.py k3s-visibility "$REFRESH_CONFIG" \
  restore-dataset --dataset-id "$dataset_id"
```

The search follows after about a minute, without a restart. To be sure, compare the
eligibility digest in the output with the one that the API names under `/v1/version`,
and search for the dataset.

A dataset that you withdraw stays out until you restore it. After that, the hourly
check decides again.

[Data freshness](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)
has the exact rules. If the check hasn't worked for three hours, there is
[an alarm](alarms.md#dataset-visibility-check-stale).

### Prepare the list

The list is the key `withdrawn.json` in the ConfigMap `inputs.eligibility`. All search
APIs read the same one. In a new ConfigMap, write what
`depositarai.eligibility.encode(0, {})` returns. Never replace an existing list with an
empty one, because withdrawn datasets would come back.

The refresh account may change this one ConfigMap, and no other. The
[check of its rights](#rights-in-the-cluster) shows both.

For the alarm, turn on `scrapeEligibility` in the monitoring,
and set `eligibility.metricsNamespace` and `eligibility.metricsRelease` in the values
of the site to where the monitoring runs.

If the list is damaged, keep a copy of it, and put the last good one back.

## Offer the catalog as a file

Visitors can download the whole catalog as `/catalog.sqlite.gz`, and search it with
their own tools or with the skill in `skills/ckan-catalog`. To turn this on, name the
claim of the cache once, in a [release](release.md). `CACHE_CLAIM` is the
`cache_claim` of the settings:

```sh
make release ARGS="$SITE --set-string inputs.catalogDownload=$CACHE_CLAIM"
```

The refresh writes the file at its end, and withdrawn datasets are not in it. If that
fails, the refresh still counts as done, the log says
`k3s_refresh_catalog_file_failed`, and the address answers 404. The hourly check
writes the file again when it is missing or no longer right.

The file has what the site publishes, and what the refresh read from CSV and PDF files.
Contact persons, e-mail addresses and telephone numbers are left out as far as the
program recognises them. Names in descriptions stay, because authors belong to a
record. Whoever wants a correction asks the publisher of the dataset.

You can make such a file for any other CKAN site too, from its saved records and
without the contents of files:

```sh
PYTHONPATH=src python3.13 -m depositarai.catalog.export records.jsonl --site https://ckan.example.org
```

## When the index must be built again

The refresh copies the vectors of all datasets that didn't change
([how](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CATALOG_CACHE.md)).
It can't do that when the model for the vectors changes, or the rules that make the
search text from the metadata. Then [build the catalog](install.md#build-the-catalog)
again beside the running site, and
[practise it first](recovery.md#practise-a-rebuild).

## Clean the cache

Once a month, count the folders in `cache/runs`, and look at the size of `cache`. Every
night adds a folder to `cache/runs`, and nothing deletes them. **At 128 folders, every refresh
fails,** with the stage `sync_source` and the exception `SyncError`. The old catalogs in
`cache/bundles` and `cache/snapshots` stay too.

Clean up before that, and when the disk gets full. Turn the timer off, and wait until the
service has ended. Then move old folders to another disk. These must stay:

- in `cache/runs`, the two that `cache/latest.json` names as `run_id` and `evidence_run_id`
- in `cache/bundles` and `cache/snapshots`, the catalogs that the record names as `active` and
  `previous`, the one of the `seed` in the settings, and what `cache/latest.json` names

Then turn the timer on again.

The volume of the index needs room for three catalogs: the first one, the one in use,
and the new one.
