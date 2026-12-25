# The nightly refresh

Every night, the site copies the metadata of all public datasets again. If something has changed, it
builds a new copy of the index and of the search API beside the old one, checks it, and then moves
the searches to it. Such a copy is called a slot. Until the last step, visitors use the old one.

**A failed night never stops the site.** The catalog is only a day older, so nobody has to get up
for it. Look at it before the next refresh starts.

## What happens at night

| Time (UTC) | What happens |
| --- | --- |
| 19:30 | The refresh starts, and never later than 19:32. |
| until 20:35 | It reads the source twice, builds the new slot and checks it. |
| 20:40 | It checks the new slot again, and moves the searches to it. |
| 20:45 | The last moment for going back to the old slot |
| 20:46 | systemd stops a refresh that still runs. |

Don't release, repair or test during this time. [What runs when](../operations.md#what-runs-when)
has the exact limits, also in Taiwanese time.

A second timer runs every hour. It asks the source which datasets are still public, and [takes the
others out of the search](#withdraw-a-dataset).

## See whether it worked

Read the result and the log on the host:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

| `status` | What it means | What to do |
| --- | --- | --- |
| `refreshed`, `unchanged` | It worked. With `unchanged`, there was nothing new for the search. | Nothing, unless `reason` starts with `files_`. Then it couldn't read [the files of new datasets](#files-of-new-datasets). |
| `skipped` | It had started already that day, and was cut off early. It starts only once a day. | Nothing, if `last_success_at` is less than 50 hours old |
| `deferred` | There wasn't enough time or room for the new slot. | Nothing, if `last_success_at` is less than 50 hours old. Otherwise read `reason` in the log: `prepare_deadline` and `promotion_window_missed` are about time, and `scheduler_capacity` is about CPU, memory or GPUs. |
| `paused` | The source looks wrong, and the refresh waits for you. | Look up `reason` [below](#it-has-paused). |
| `failed` | Something broke. | Read `stage`, `exception` and `error_code` in the log. The next table has the usual reasons. |

| If it has failed with | What to do |
| --- | --- |
| `outside_start_window` | The timer started at the wrong time. [Install it again](release.md#finish). |
| `product_operation_busy` | Another program had the lock. Find out who worked on the site at that time. The next night does it again. |
| `catalog_shadow_cache_miss_limit` | More than 5 % of the datasets need new vectors, and one night may be too short for that. [Build the index again](#when-the-index-must-be-built-again). |
| Anything else, and the record has a `pending` slot | [Finish the refresh](recovery.md#finish-an-interrupted-refresh). |

`stage` in the log says how far it came, and `seconds` how long each step took. These are the steps
in the order of the night:

| `stage` | What the refresh did there | If it has failed there, look at |
| --- | --- | --- |
| `config`, `initialize`, `certificates` | It read its settings and checked its certificates. | The settings file, and [the certificates](certificates.md#see-what-expires) |
| `verify_active` | It compared the site with its own record. | [What is running](recovery.md#see-what-is-running) |
| `sync_source` | It read the source, and some files of new datasets. | Whether the source answers. The next night does it again. |
| `scheduler_capacity` | It looked for room for the new slot. | `reason` |
| `prepare_candidate`, `retire_previous`, `stage_candidate` | It wrote the new catalog, deleted the slot before last, and built the new index. | The Pods `opensearch-search` and `filtered-embedding`, and the room on the disk |
| `deploy_candidate`, `candidate_readiness` | It started the new search API. | `kubectl describe pod` of the newest `conversation-api` |
| `wait_for_promotion` to `commit`, `recover` | It moved the searches, or went back. | Whether there is [a `pending` slot](recovery.md#finish-an-interrupted-refresh) |

### It has paused

It stops every night until the source is as before, or until you do what `next_step` in the result
says:

| `reason` | What it means | What to do |
| --- | --- | --- |
| `refresh_missing_limit` | More than 20 datasets are gone. Those that the hourly check has taken out don't count. | [Look at them, and accept it](#accept-a-large-change). |
| `refresh_changed_limit` | More than 200 datasets have changed. | The same. If you have just released a new version, read [this](#after-a-version-that-fills-a-new-field) first. |
| `refresh_count_anomaly` | There are more than twice as many datasets as before. | See whether the source is right. If so, [build the index again](#when-the-index-must-be-built-again). |
| `catalog_embedding_identity_changed` | The vectors of the index come from another model. | [Build the index again](#when-the-index-must-be-built-again). |

### Accept a large change

This is also for the hourly check, if its log says `anomaly`. The names are those of [the
check](#check-it-without-running-it).

1. **See what is different.** This shows the last change that stopped the refresh or the check, with
   five examples. An old change stays in the list, so look at `found_at`. All IDs are in
   `differences.json` in the refresh root:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG"
    ```

2. **Look at the source.** Open some of these datasets there. **Stop if** the source has a problem,
   for example if it shows only half of its datasets. When it is repaired, the next run goes on by
   itself.
3. **Accept it.** Copy the value of `difference`:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG" \
      --accept "$difference"
    ```

    It must print `"status": "accepted"`. With `unknown`, there is a newer change, so start again
    with step 1.

This holds for 30 hours, and only for the datasets as they were found. The hourly check still asks
the source about each missing dataset before it takes it out.

If the log says `differences_unreadable`, delete `differences.json`. The next run that stops at a
limit writes it again.

### After a version that fills a new field

A new version of the code can fill a field in many datasets at once, for example a location that it
finds in their files. The pull request says so, and `RECIPE_VERSION` in
[identity.py](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/build/identity.py)
is higher than before. Then the change isn't at the source, but it counts toward the same limit:

| When | What happens | What you do |
| --- | --- | --- |
| Release | The new version still uses the old catalog, so visitors don't see the new field yet. | Nothing |
| First night | The refresh stops with `refresh_changed_limit`. Visitors keep the old catalog. | [Accept the change](#accept-a-large-change) before the next night. The number should be about the one in the pull request. |
| Second night | The refresh builds the new catalog and moves the searches to it. | Search for something that only the new field can find. |

With 200 datasets or fewer, the first night already does what the second one does here.

From then on, [the way back](release.md#go-back) is longer, because the older version can't read the
new catalog.

## Files of new datasets

The search also finds words that are only in a file: the column names of a CSV file, and the
beginning of a PDF file. So each night, the refresh downloads up to 30 files whose text isn't in the
catalog yet. Each dataset gets one file before any gets its second, and the files that changed last
come first. A site that you [installed](install.md) yourself has none of these texts until you turn
the refresh on. For 5,000 files, it then needs about half a year.

A problem with one file doesn't change the rest of the night. If the new catalog can't be built with
the new texts, that night is lost, and the next one goes without files. The same file gets three
tries at most. `files` in the log says what came out:

| In `files` | What it counts |
| --- | --- |
| `read` | Files whose text is in the new catalog |
| `empty` | PDF files without text, such as scans. The refresh asks for them again only when their entry at the source changes. |
| `unreadable` | Files that aren't what their format says. The same holds for them. |
| `failed` | Files that couldn't be downloaded or read. They get a second try the next night and a third one a week later. |
| `waiting` | Files for later nights |

If it ended early, `stopped_by` says why. The last four also stand as `reason` in `last-run.json`,
with `files_` before them:

| `stopped_by` | What it means | What to do |
| --- | --- | --- |
| `time_up` | The minutes for the files were over. | Nothing. The rest comes in the next nights. |
| `many_changes` | So many datasets have changed at the source that there was no room for files. | Nothing |
| `last_night_unused` | The night before read files, but its catalog didn't get to the site. This night goes without files, in case they were the reason. | Find out why that night failed. |
| `reader_not_started` | The Pod that reads the files wasn't ready within a minute. | Look at `kubectl --namespace "$SITE_NAMESPACE" describe deployment resource-extractor` and at the newest events. The Pod needs its image and 512 MiB of free memory. |
| `reader_failed` | Three files in a row broke the reader, or it didn't come back after one. | Nothing in the first two nights, because the same files get a second try. If it stays, the reader is broken, so open an Issue. |
| `source_refused` | Three downloads in a row failed. Or the `robots.txt` of the source forbids files, or can't be read. | Open its `robots.txt` and one of the new files in a browser. If the source doesn't want this, [turn it off](#how-much-a-night-may-read). |
| `step_failed` | The program made a mistake. The log says `k3s_refresh_files_failed` and the kind of error. | If it stays, open an Issue. |

`files.json` in the refresh root is the list of files without a text. To ask for all of them again,
for example after three nights that failed for another reason, delete it. If the refresh can't read
it, the log says `k3s_refresh_files_list_damaged`. The refresh then renames it to
`files.json.damaged` and starts a new list.

`k3s_refresh_reader_failed` in the log means that the refresh couldn't start or stop the Pod
`resource-extractor`. If it still runs in the morning, the next night stops it, unless you turn the
reading off. Then stop it yourself with
`kubectl --namespace "$SITE_NAMESPACE" scale deployment resource-extractor --replicas=0`.

### How much a night may read

These limits are the part `files` of [the settings](#the-settings). You need to write only what you
change, for example `"files": {"per_night": 0}` to turn it off:

| Limit | Default | Why |
| --- | --- | --- |
| `per_night` | 30 | So many files take about 7 minutes, and give the index about 200 new vectors. |
| `minutes` | 10 | The refresh has 25 minutes for reading the source, and the metadata takes about 7 of them. |
| `mebibytes` | 200 | This is twice what 30 files usually have. It keeps a night with huge files short. |
| `pause_seconds` | 10 | depositar asks for this pause between two requests. If the `robots.txt` of the source asks for a longer one, the refresh keeps to that. |

### If a file is harmful

Anybody who can publish a dataset can publish a harmful file. So the refresh doesn't open the files
itself. It sends them to `resource-extractor`, a Pod that runs only during these minutes, with no
way into the network, no secrets and a user of its own. In it, each file gets a new process, which
ends after 25 seconds at the latest. If a file leaves another process behind, the whole container
ends and starts again.

One risk stays. A file that takes over its process can falsify its own text. If it also takes over
the service beside it, it can change the texts of the files that are read after it in the same
night. The refresh cleans all texts in the same way as the metadata, so the harm ends at wrong words
in the search.

## Withdraw a dataset

If a dataset is no longer public, the hourly check takes it out of the search by itself. To do it
now, you need only `REFRESH_ROOT`, and none of the steps of a release:

1. **Find its ID.** The name of a dataset is the last part of its address at the source, for example
   `roadside-trees`. This prints the ID, such as `0f8fad5b-d9cb-469f-a165-70867728950e`:

    ```sh
    dataset_name=roadside-trees
    catalog=$(sudo jq -r .active.bundle_path "$REFRESH_ROOT/refresh.json")
    sudo zcat "$catalog/source.jsonl.gz" |
      jq -r --arg name "$dataset_name" 'select(.name == $name) | .id'
    ```

2. **Take it out.** This starts the program of the hourly check, with the settings from its timer:

    ```sh
    dataset_id=    # the ID from step 1
    sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
      PATH=/usr/local/bin:$PATH
      check=$(sed -n "s/^ExecStart=//p" ~/.config/systemd/user/depositarai-k3s-visibility.service)
      eval "${check%check-visibility} withdraw-dataset --dataset-id \"\$1\""' _ "${dataset_id:?}"
    ```

    It must print `"status": "withdrawn"`. With `skipped`, another program has the lock, so run it
    again when that has ended. The hourly check begins at five past the hour and needs up to 21
    minutes. The nightly refresh ends by 20:48 UTC. With `failed`, [find the
    cause](#if-it-cant-be-taken-out).

3. **See that it is gone.** Search for it after a minute.

It stays out until you bring it back, with `restore-dataset` in place of `withdraw-dataset`. That
doesn't ask the source, so look there first. Write down what you take out by hand, because the list
is gone if the disk is gone.

### If it can't be taken out

With `withdrawal_already_manual`, an earlier command has taken the dataset out. Visitors don't find
it any more, and there is nothing to repair.

With every other `reason`, expect that visitors can still find the dataset. **If you can't repair the
cause at once, [show the maintenance page](release.md#show-the-maintenance-page) until it is
repaired.**

With `withdrawal_dataset_invalid` or `withdrawal_dataset_unknown`, the ID is wrong, or the catalog
doesn't have it. Do step 1 again. With `k3s_visibility_blocked`, `cause` says what stopped the
command. Repair it, and run the command again:

| `cause` | What it means | What to do |
| --- | --- | --- |
| `slot_pending` | The last refresh was cut off. | [Finish it](recovery.md#finish-an-interrupted-refresh). |
| `kubernetes_unreachable` | k3s doesn't answer. | `sudo systemctl status k3s` says why. If it is only off, start it. After a restart of the machine, do [these steps](recovery.md#after-a-restart-of-the-machine) too. |
| `kubeconfig_unusable` | Kubernetes doesn't accept the kubeconfig of the refresh, or the file is missing. Usually its certificate has ended. | [See when it ends](k3s-update.md#4-see-that-it-worked), and make a new one for the same user. |
| `kubernetes_right_missing` | The user of the refresh may not read or change something. | [Check its rights](#rights-in-the-cluster), and set `refresh.user` to its name. |
| `kubectl_failed` | The program `kubectl` is missing, or the site lacks one of its objects. | [See what is running](recovery.md#see-what-is-running). |
| `site_differs_from_record` | The searches go to another slot than the record of the refresh says, or the search API doesn't answer. | [See what is running](recovery.md#see-what-is-running), and compare the slot with `active` in `refresh.json`. |
| `settings_unreadable` | The settings file isn't where the command looks for it, isn't valid JSON, or lacks a name. | Compare the path in step 2 and the content with [the settings](#the-settings). |
| `refresh_root_unusable` | The folder in `root` is missing, or others may open it. | It needs mode 0700, and must belong to the account of the refresh. |
| `api_key_unreadable` | The file in `api_key` is missing, others may read it, or it doesn't hold a key. | [Copy it again](#the-settings). |
| `catalog_unreadable` | The folder of the current catalog is missing or damaged. | [Leave this catalog](recovery.md#leave-a-wrong-catalog). |
| `list_not_changed` | Something else changed the list at the same moment, or the list is damaged. | Run the command again. If that doesn't help, [look at the list](#prepare-the-list). |

The hourly check has the same causes. If `k3s_refresh_catalog_file_failed` comes after this line,
visitors can't download the catalog as a file until the next check that works. If that line also has
`older_file_not_deleted`, the program couldn't delete the file from before, so they may still get
that one.

### Where it still is

The search shows it nowhere any more, but copies of it stay on the disk. This matters for personal
data:

| Place | When it is gone there |
| --- | --- |
| Search, excerpts and AI overviews | After about a minute |
| [The file for download](#offer-the-catalog-as-a-file) | At once, because the command writes a new one. What visitors have already downloaded stays with them. |
| Open conversations | After 90 minutes at most |
| The catalog in use, and its index | After the next night with `refreshed`, but only if the source no longer shows the dataset. Otherwise each night copies it again. |
| The slot of the night before, and its index | One more night with `refreshed` later |
| Old catalogs in `cache` | Never by itself |
| The first catalog, `seed`, and its index | Never by itself |

The logs and [shared searches](../reference/logs.md#shared-searches) name the datasets that a search
has shown, but only by their ID.

**To remove it from the disk,** first ask the publisher to delete it at the source, and wait for two
nights with `refreshed`. This lists the old catalogs that still have it:

```sh
sudo find "$REFRESH_ROOT/cache" -name '*.gz' -exec zgrep -l -- "${dataset_id:?}" {} +
```

Delete these files in `cache/snapshots`, and the whole folders in `cache/bundles`, as in [Make room
on the disk](#make-room-on-the-disk).

No command removes a single dataset from the first catalog. Visitors can't reach it, but it stays
until you [build a new one](#when-the-index-must-be-built-again).

[Datasets that disappear](../reference/catalog.md#datasets-that-disappear) has the exact rules.

## Check it without running it

This checks the certificates, the index, and that the searches go to the slot in the record. It
changes nothing, and you can do it at any time when the refresh isn't running:

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

Before that, set the [names in the commands](../operations.md#names-in-the-commands).
`REFRESH_CONFIG` is the path before `--scheduled` in the service:

```sh
as_refresh systemctl --user cat depositarai-k3s-refresh.service
```

## Make room on the disk

Once a month, look at the size of `cache` in the refresh root. Nothing deletes the old catalogs in
`cache/bundles` and `cache/snapshots`. When the disk gets full:

1. Turn the timer off, and wait until the service has ended.
2. Move old catalogs to another disk, or delete them. These must stay: the ones that the record
   names as `active` and `previous`, the `seed` in the settings, and what `cache/latest.json` names.
3. Turn the timer on again.

The refresh cleans `cache/runs` itself and keeps the last 14 reports. `metadata_run_kept` or
`metadata_runs_kept` in its log means that it couldn't delete some. The volume of the index needs
room for three catalogs: the first one, the one in use, and the new one.

## When the index must be built again

The refresh [copies the vectors](../reference/catalog.md#change-how-it-is-built) of all datasets
that haven't changed. It can't do that when the model for the vectors changes, or the rules that
make the search text. Then the site needs a new first catalog, and visitors see the maintenance page
for hours while you [build it again](recovery.md#rebuild-from-empty-storage).

A record of more than 1 MiB doesn't get into the catalog. The result names up to 20 of them in
`oversized_record_ids`. If more than 5 records can't be used, and more than 2 % of all, the refresh
fails.

## Turn it on for the first time

**Not yet for every site.** The timers always ask depositar, and look for the site in the namespace
`depositarai-shadow`. So a site with [another catalog](another-ckan-site.md) or another namespace
can't have a refresh yet.

The site must run already. Do these steps in this order, with your own account:

1. **The account.** The refresh runs as the account of the site, whose UID is in `identity.uid`. This
    is the one that started `install`. Let its timers run without a login:

    ```sh
    loginctl enable-linger "$site_account"
    ```

2. **Two folders.** One is the refresh root, for the record and the settings, with mode 0700. In it,
   `cache` is the folder of a volume of its own, because the search API reads the catalogs from
   there. Give `cache` a limit on the disk: a quota, or a file system in a file of fixed size that
   is mounted before the refresh starts. The other one is the [folder for the
   result](#the-folder-for-the-result). All of them belong to the account of the site.
3. **The programs.** Set the [names in the commands](../operations.md#names-in-the-commands), and
    take the version that runs with `git switch --detach "$COMMIT"`. Then do [See what would
    change](release.md#see-what-would-change). This makes the checkout and the Python for the
    refresh, and changes nothing on the site. The next steps need these names too:

    ```sh
    REFRESH_PYTHON=/var/lib/depositarai-release/tools/bin/python3
    REFRESH_CONFIG=$REFRESH_ROOT/settings.json
    REFRESH_KUBECONFIG=$REFRESH_ROOT/kubeconfig
    ```

4. **Rights in the cluster.** [Give the refresh its own user](#rights-in-the-cluster).
5. **The settings.** [Write them](#the-settings).
6. **The image of the vectors.** [Write down its digest](#write-down-the-image-of-the-vectors).
7. **The checks.** [Check the refresh without running it](#check-it-without-running-it), and run the
    hourly check once by hand. It also reads the first catalog, as the refresh will. It may take 21
    minutes, and must print `"status": "checked"`:

    ```sh
    as_refresh "$REFRESH_PYTHON" -I -B scripts/depositarai.py k3s-visibility "$REFRESH_CONFIG" check-visibility
    ```

    **Stop if** one of the two fails. A refresh would fail for the same reason.

8. **The timers.** This installs the units and turns on the timer of the refresh:

    ```sh
    as_refresh "$REFRESH_PYTHON" -B -m depositarai.operations.deployment.release.run --refresh-units \
      "$REFRESH_PYTHON" "$REFRESH_CONFIG"
    ```

    It prints when the refresh runs next. This must be 19:30 UTC. Then turn on the timer of the
    hourly check:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
    ```

**Don't release before the first night is over.** The first run writes the record that a release
with a refresh needs. Without the record, the release refuses to start. From then on, every release
names the refresh root. In the settings file of `install`, this is `refresh.root`.

**After the first night, release once more.** The same commit is enough. The first search API,
`conversation-api`, belongs to the chart, and only a release stops it. Until then it keeps the
two CPU cores that the second night needs. On a host with just enough room, that night ends
with `deferred`. Later, each refresh first deletes the API that was replaced the night
before, and then starts a new one.

Look at the result after each of the first two nights.

### The folder for the result

Everybody may read this folder, because it holds only a status and two times:

```sh
sudo install -d -m 0755 -o "$site_account" /var/lib/depositarai-refresh-status
```

### Rights in the cluster

The refresh needs a kubeconfig with a user of its own, not that of an administrator. Put it into
`REFRESH_KUBECONFIG`, with mode 0600 and the account of the site as its owner. This shows the name
of the user:

```bash
refresh_user=$(as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth whoami \
  --output 'jsonpath={.status.userInfo.username}') && echo "$refresh_user"
```

This name must be in `refresh.user` in the values of the site. The chart then gives the user the
rights to build a new search API, move the Service to it and delete the old one, to see how much
room the node has, and to change the [list of withdrawn datasets](#prepare-the-list) and the
[notice](release.md#tell-visitors-about-the-work). If the name isn't there yet, release it now. The
site has no refresh yet, so the place of the refresh root in the command is empty, and the release
[runs as you](release.md#what-the-host-needs):

```sh
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" \
  --set-string "refresh.user=$refresh_user"
```

Then check each right. Set `list_name` to the ConfigMap in `inputs.eligibility`, and `notice_name`
to the one in `inputs.notice`:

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

The refresh account must be able to read all files that the settings name, and nobody else. So give
it copies of the API key, of the administrator's password for the index, and of the CA of the index.
Set `site_folder` to `storage.folder` of your settings:

```sh
for file in api_key index-admin index-ca/root-ca.pem; do
  sudo install -m 0600 -o "$site_account" -- "$site_folder/private/$file" "$REFRESH_ROOT/"
done
```

Then write `REFRESH_CONFIG`, a JSON file that belongs to the same account and has mode 0600. All
paths in it are absolute:

| Key | What to write |
| --- | --- |
| `root` | The refresh root |
| `cache_claim` | The claim whose volume is `cache` |
| `kubeconfig` | The file in `REFRESH_KUBECONFIG` |
| `api_key`, `admin_password`, `ca` | The three copies |
| `embedding`, `seed` | How the vectors were computed, and what the first catalog is. The next command prints both. |
| `files` | Only if you want to change [how much a night may read](#how-much-a-night-may-read) |

#### Read what the installation wrote down

`COMMIT` must be the version that the site runs now:

```sh
first=$site_folder/build/$(jq -r .bundle_id "$site_folder/catalog.json")
jq --arg revision "$COMMIT" --slurpfile service "$first/service.json" \
  --slurpfile build "$first/catalog-build.json" \
  '{embedding: $service[0].embedding, seed: {bundle_id, bundle_path, manifest, documents,
    $revision, vectors_sha256: $build[0].vectors_sha256}}' "$site_folder/catalog.json"
```

### Write down the image of the vectors

The vectors of a new dataset must come from the same image as those in the index. So the refresh
root has a file with the digest of this image:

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
`embedding.services["ollama-embedding"].image` in the settings of the refresh. That image built the
index.

### Prepare the list

The list is the key `withdrawn.json` in the ConfigMap `inputs.eligibility`. All search APIs read the
same one. In a new ConfigMap, write what `depositarai.eligibility.encode(0, {})` returns. Never
replace an existing list with an empty one, because withdrawn datasets would come back.

The refresh account may change this ConfigMap and that of the notice, and no other. The [check of
its rights](#rights-in-the-cluster) shows this.

For the alarm, turn on `scrapeEligibility` in the monitoring, and set `eligibility.metricsNamespace`
and `eligibility.metricsRelease` in the values of the site to where the monitoring runs.

If the list is damaged, keep a copy of it, and put the last good one back.

## Offer the catalog as a file

Visitors can download the whole catalog as `/catalog.sqlite.gz`, and search it with their own tools
or with the skill in `skills/ckan-catalog`. To turn this on, name the claim of the cache once, in a
[release](release.md). `CACHE_CLAIM` is the `cache_claim` of the settings:

```sh
make release ARGS="$SITE --set-string inputs.catalogDownload=$CACHE_CLAIM"
```

The refresh writes the file at its end, and withdrawn datasets are not in it. If that fails, the
refresh still counts as done, the log says `k3s_refresh_catalog_file_failed`, and the address
answers 404. The hourly check writes the file again when it is missing or no longer right.

The file has what the site publishes, and what the refresh read from CSV and PDF files. Contact
persons, e-mail addresses and telephone numbers are left out as far as the program recognises them.
Names in descriptions stay, because authors belong to a record. Whoever wants a correction asks the
publisher of the dataset.

You can make such a file for any other CKAN site too, from its saved records and without the
contents of files:

```sh
PYTHONPATH=src python3.13 -m depositarai.catalog.export records.jsonl --site https://ckan.example.org
```
