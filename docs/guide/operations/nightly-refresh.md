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
| `failed` | Something broke, it started outside its time (`outside_start_window`), or another program held the lock. The old slot stays. | Read `stage`, `exception` and `error_code`. If the record has a `pending` slot, [finish the refresh](recovery.md#finish-an-interrupted-refresh). |
| `skipped` | It has run today already, or somebody started it by hand at another time. | Nothing |

It pauses if something looks wrong at the source:

| `reason` | What it means |
| --- | --- |
| `refresh_missing_limit` | More than 20 datasets are gone. Often the source has a problem, and they come back the next night. Datasets that the hourly check has [taken out of the search](#withdraw-a-dataset) don't count. |
| `refresh_changed_limit` | More than 200 datasets changed. |
| `refresh_count_anomaly` | There are more than twice as many datasets as before. |
| `catalog_embedding_identity_changed` | The model for the vectors is another one than that of the index. |

There is one more limit. If more than 5 % of the datasets need new vectors, because they are
new or have a new text, the result is `failed` with the `error_code`
`catalog_shadow_cache_miss_limit`. One night may be too short for so many.

At a limit, the refresh stops every night until the source is as before, or until you do what
`next_step` in the result says. For the first two, you can
[accept the change](#accept-a-large-change). For the others,
[build the index again](#when-the-index-must-be-built-again).

A failed night never stops the site. The catalog is only a day older.

### Accept a large change

The nightly refresh stops at `refresh_missing_limit` or `refresh_changed_limit`. The hourly
check stops with `anomaly` if more than 20 datasets are missing at once, and more than 2 % of
the catalog.

1. **See what is different.** `REFRESH_CONFIG` and `as_refresh` are those of
    [the check](#check-it-without-running-it):

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG"
    ```

    For the refresh and for the check, this shows the last change that stopped it, with five
    examples. An old change stays in the list, so look at `found_at`. All IDs are in
    `differences.json` in the refresh root.

2. **Look at the source.** Open some of these datasets there. **Stop if** the source has a
    problem, for example if it shows only half of its datasets. When it is repaired, the next
    run goes on by itself.

3. **Accept it.** Copy the value of `difference`:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG" \
      --accept "$difference"
    ```

    It must print `"status": "accepted"`. With `unknown`, there is a newer change. Start
    again with step 1.

This holds for 30 hours, so for the next night, and only for the datasets as they were
found. What changes after that counts as usual. The hourly check still asks the source about
each missing dataset, about 100 in an hour, before it takes it out of the search.

If the log says `differences_unreadable`, nothing is accepted, and the usual limits hold.
Then delete `differences.json`. The next run that stops at a limit writes it again.

### What the refresh leaves out

A record of more than 1 MiB doesn't get into the catalog. If a page of the source has more
than 8 MiB, the refresh asks for smaller pages, and leaves out a record that is too large
even alone. The result names up to 20 of these records in `oversized_record_ids`. Each one
takes about four minutes. If more than 5 records can't be used, and more than 2 % of all, the
refresh fails.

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
    as_refresh "$REFRESH_PYTHON" -B -m depositarai.operations.deployment.release.run --refresh-units \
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
into `REFRESH_KUBECONFIG`, with mode 0600 and the account of the site as its owner. This
shows the name of the user:

```bash
refresh_user=$(as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth whoami \
  --output 'jsonpath={.status.userInfo.username}') && echo "$refresh_user"
```

This name must be in `refresh.user` in the values of the site. The chart then gives the user
the rights to build a new search API, move the Service to it and delete the old one, to see
how much room the node has, and to change the [list of withdrawn datasets](#prepare-the-list)
and the [notice](office-entry.md#show-a-notice). If the name isn't there yet, release it now.
The site has no refresh yet, so the place of the refresh root in the command is empty, and
the release [runs as you](release.md#what-the-host-needs):

```sh
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" \
  --set-string "refresh.user=$refresh_user"
```

**A site with an older refresh** has the name in `refresh.capacityReader`,
`eligibility.writer` and `notice.writer`. The user gets all rights from these too, so leave
them. The charts of older releases refuse `refresh.user`. So
[add it](release.md#change-a-setting) only when you no longer need to go back to one of them.

Then check each right. Set `list_name` to the ConfigMap in `inputs.eligibility`, and
`notice_name` to the one in `inputs.notice`:

```bash
may() {
  printf '%s: ' "$*"
  as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" --namespace depositarai-shadow auth can-i "$@"
}
for verb in get list watch create patch delete; do may "$verb" deployments.apps; done
for verb in create delete; do may "$verb" configmaps; may "$verb" secrets; done
for name in service/conversation-api "configmap/$list_name" "configmap/$notice_name"; do
  for verb in get patch; do may "$verb" "$name"; done
done
may list endpointslices.discovery.k8s.io
may list nodes
may list pods --all-namespaces
echo "These must be no:"
may create secrets --all-namespaces
for verb in get patch; do may "$verb" configmaps; may "$verb" secrets; done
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

A dataset that you withdraw stays out until you restore it. `restore-dataset` doesn't ask
the source, so look there first whether the dataset is public. After that, the hourly check
decides again.

[How fresh the results are](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)
has the exact rules. If the check hasn't worked for three hours, there is
[an alarm](alarms.md#dataset-visibility-check-stale).

### Prepare the list

The list is the key `withdrawn.json` in the ConfigMap `inputs.eligibility`. All search
APIs read the same one. In a new ConfigMap, write what
`depositarai.eligibility.encode(0, {})` returns. Never replace an existing list with an
empty one, because withdrawn datasets would come back.

The refresh account may change this ConfigMap and that of the notice, and no other. The
[check of its rights](#rights-in-the-cluster) shows this.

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
search text from the metadata. And it stops if more than 5 % of the datasets need new vectors.
Then [build the catalog](install.md#build-the-catalog)
again beside the running site, and
[practise it first](recovery.md#practise-a-rebuild).

## Clean the cache

Once a month, look at the size of `cache`. Nothing deletes the old catalogs in
`cache/bundles` and `cache/snapshots`. When the disk gets full, turn the timer off, and wait
until the service has ended. Then move old catalogs to another disk. These must stay: the
catalogs that the record names as `active` and `previous`, the one of the `seed` in the
settings, and what `cache/latest.json` names. Then turn the timer on again.

The refresh cleans `cache/runs` itself. It keeps the reports of its last 14 runs, and those that
`cache/latest.json` names. If it can't delete one, it still goes on. Then its log says
`metadata_run_kept` with the name of the folder, or `metadata_runs_kept` if it couldn't find
out which ones are old.

The volume of the index needs room for three catalogs: the first one, the one in use,
and the new one. The refresh never deletes the first one. It deletes another old one only after
it has checked that the searches go to a different one.
