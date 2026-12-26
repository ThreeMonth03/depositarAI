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
| `deferred` | There wasn't enough time or room for the new slot. | Nothing, if `last_success_at` is less than 50 hours old. Otherwise read `reason` in the log: `prepare_deadline` and `promotion_window_missed` are about time, and `scheduler_capacity` is about CPU, memory or GPUs. If a new site has no room in its second night, start `install` again. It stops the first search API, which nothing uses any more. |
| `paused` | The source looks wrong, and the refresh waits for you. | Look up `reason` [below](#it-has-paused). |
| `failed` | Something broke. | Read `stage`, `exception` and `error_code` in the log. The next table has the usual reasons. |

| If it has failed with | What to do |
| --- | --- |
| `outside_start_window` | The timer started at the wrong time. [Install it again](release.md#finish). |
| `product_operation_busy` | Another program had the lock. Find out who worked on the site at that time. The next night does it again. |
| `catalog_datasets_to_embed_limit` | More than 50 datasets need new vectors, and these are more than 5 % of all. One night may be too short for that. [Build the index again](#when-the-index-must-be-built-again). |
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
| `refresh_changed_limit` | More than 200 datasets have changed. | The same. If you have just released a new version, read first [what a new version does](#after-a-version-that-fills-a-new-field). |
| `refresh_unconfirmed_missing` | Twice, the source sent fewer datasets than it counted, and it doesn't confirm that all the missing ones are gone. | See whether the source works. The refresh tries again the next night. |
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
the source about each missing dataset before it takes it out. A new version of the program can
compare more than the one before, such as the size of a file. Then the refresh asks once more.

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
come first. A file that is too large for the rest of the night waits, and a smaller one goes first. A new site has none of these texts on its first day, and needs about half a year for
5,000 files.

It reads only files on the address of the CKAN site itself, and only if CKAN knows their size and
the time of their last change. A file at another address stays unread.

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

These limits are `refresh.files` in the settings file of `install`. You need to write only what you
change, for example `refresh: {enabled: true, files: {per_night: 0}}` to turn the reading off:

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

2. **Take it out.** This runs `withdrawals add` with the settings of the hourly check:

    ```sh
    dataset_id=    # the ID from step 1
    sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
      PATH=/usr/local/bin:$PATH
      check=$(sed -n "s/^ExecStart=//p" ~/.config/systemd/user/depositarai-k3s-visibility.service)
      check=${check%check-visibility}
      eval "${check%check} add --dataset-id \"\$1\""' _ "${dataset_id:?}"
    ```

    It must print `"status": "withdrawn"`. With `skipped`, another program has the lock, so run it
    again when that has ended. The hourly check begins at five past the hour and needs up to 21
    minutes. The nightly refresh ends by 20:48 UTC. With `failed`, [find the
    cause](#if-it-cant-be-taken-out).

3. **See that it is gone.** Search for it after a minute.

It stays out until you bring it back, with `remove` in place of `add`. That
doesn't ask the source, so look there first. Write down what you take out by hand, because the list
is gone if the disk is gone.

### If it can't be taken out

With `withdrawal_already_manual`, an earlier command has taken the dataset out. Visitors don't find
it any more, and there is nothing to repair.

With every other `reason`, expect that visitors can still find the dataset. **If you can't repair the
cause at once, [show the maintenance page](release.md#show-the-maintenance-page) until it is
repaired.**

With `withdrawal_dataset_invalid` or `withdrawal_dataset_unknown`, the ID is wrong, or the catalog
doesn't have it. Do step 1 again. With `withdrawal_list_full`, the list already holds 10,000 datasets,
and takes no more. Use `remove` for one that the source shows again, and run the command
again. With `k3s_visibility_blocked`, `cause` says what stopped the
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
| `api_key_unreadable` | The file in `api_key` is missing, others may read it, or it doesn't hold a key. | Put back the file that [the settings](#the-settings) name, with mode 0600. |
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

The logs name the datasets that a search has shown, but only by their ID. A [shared
search](../reference/logs.md#shared-searches) also has their titles, for seven days.

If the source gives the name of a deleted dataset to another public one, the hourly check doesn't
notice that the first one is gone. Then it stays in the search until the next refresh.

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

Before that, set the [names in the commands](../operations.md#names-in-the-commands). If your site
isn't from `install`, `REFRESH_CONFIG` is the path before `--record-scheduled-result` in the service:

```sh
as_refresh systemctl --user cat depositarai-k3s-refresh.service
```

## Make room on the disk

Once a month, look at the size of `cache` in the refresh root. Nothing deletes the old catalogs in
`cache/bundles` and `cache/snapshots`. One for 3,700 datasets has about 30 MB. When the disk gets
full:

1. Turn the timer off, and wait until the service has ended.
2. Move old catalogs to another disk, or delete them. They are read-only, so this needs `sudo`.
   These must stay: the ones that the record names as `active` and `previous`, the `seed` in the
   settings, and what `cache/latest.json` names.
3. Turn the timer on again.

The refresh cleans `cache/runs` itself and keeps the last 14 reports. `metadata_run_kept` or
`metadata_runs_kept` in its log means that it couldn't delete some. The volume of the index needs
room for three catalogs: the first one, the one in use, and the new one.

## When the index must be built again

The refresh [copies the vectors](../reference/catalog.md#change-how-it-is-built) of all datasets
that haven't changed. It can't do that when the model for the vectors changes, or the rules that
make the search text. Then the site needs a new first catalog, and nobody can search for hours while
you [make it anew](install.md#make-the-catalog-anew). If your site isn't from `install`, [rebuild it
from empty storage](recovery.md#rebuild-from-empty-storage) instead.

A record of more than 1 MiB doesn't get into the catalog. The result names up to 20 of them in
`oversized_record_ids`. If more than 5 records can't be used, and more than 2 % of all, the refresh
fails.

## Turn it on or off

[`install`](install.md#the-refresh-at-night) turns the refresh on with the first installation, as
the example settings say. The refresh runs as your account, and its root is the folder of the site.

- **Off:** write `refresh: {enabled: false}` into your settings, and start `install`. The site keeps
  its last catalog, and no program checks whether a dataset is still public.
- **On again:** write `refresh: {enabled: true}`, and start `install`. If the site is from the time
  before there was this setting, first type the last two commands of [Install
  Kubernetes](install.md#install-kubernetes).

### The folder for the result

Everybody may read this folder, because it holds only the status of the last run, its times, and why
it stopped. It must belong to the
account that runs the refresh. If this is yours:

```sh
sudo install -d -m 0755 -o "$(id -un)" /var/lib/depositarai-refresh-status
```

### Rights in the cluster

After `install`, the refresh uses the kubeconfig of your account, which may do everything. So you
need this part only if the refresh has an account and a Kubernetes user of its own, as on our site.
`REFRESH_KUBECONFIG` is the `kubeconfig` in [its settings](#the-settings). This shows the name of
the user:

```bash
refresh_user=$(as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth whoami \
  --output 'jsonpath={.status.userInfo.username}') && echo "$refresh_user"
```

This name must be in `refresh.user` in the values of the site. The chart then gives the user the
rights to build a new search API, move the Service to it and delete the old one, to see how much
room the node has, and to change the [list of withdrawn datasets](#prepare-the-list) and the
[notice](release.md#tell-visitors-about-the-work).

Then check each right. Set `list_name` to the ConfigMap in `inputs.eligibility`, and `notice_name`
to the one in `inputs.notice`:

```bash
may() {
  printf '%s: ' "$*"
  as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" --namespace "$SITE_NAMESPACE" auth can-i "$@"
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

`install` writes `refresh-settings.json` into the folder of the site, and writes it anew each time.
So change `my-site.yaml` and not this file. Only the account of the refresh may read it, and all
paths in it are absolute:

| Key | What it is |
| --- | --- |
| `environment` | The namespace of the site, and [your CKAN site](another-ckan-site.md) as JSON. Without it, the refresh takes `depositarai-shadow` and depositar. |
| `root` | The refresh root |
| `cache_claim` | The claim whose volume is the folder `cache` in the root |
| `kubeconfig` | The way into the cluster |
| `api_key`, `admin_password`, `ca` | The files with the key of the search API, the administrator's password for the index, and the CA of the index |
| `embedding`, `seed` | How the vectors were computed, and what the first catalog is |
| `files` | [How much a night may read](#how-much-a-night-may-read) |

### Prepare the list

The list is the key `withdrawn.json` in the ConfigMap `inputs.eligibility`. All search APIs read the
same one. In a new ConfigMap, write what `depositarai.eligibility.encode(0, {})` returns. Never
replace an existing list with an empty one, because withdrawn datasets would come back.

If the refresh has a user of its own, this user may change this ConfigMap and that of the notice, and
no other. The [check of its rights](#rights-in-the-cluster) shows this.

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
