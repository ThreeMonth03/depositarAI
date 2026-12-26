# Withdraw a dataset

You can take a dataset out of search even with the [nightly refresh](nightly-refresh.md) off.
[Set the names](../operations.md#names-in-the-commands). If `install` made your site, set
`REFRESH_CONFIG=$REFRESH_ROOT/refresh-settings.json`. Otherwise use the [settings of the
refresh](nightly-refresh.md#check-it-without-running-it).

Use the last part of the dataset's address at the source:

```sh
as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" add --dataset-name roadside-trees
```

Look for `withdrawn` and search for it after a minute. With `skipped`, wait for the lock and try
again. With `failed`, [find the cause](#if-it-cant-be-taken-out).

A manual withdrawal stays until you use `remove --dataset-id` and its ID in place of `add` and its
options. Check the source first, because this command doesn't. Record manual withdrawals in case
you lose the disk.

When the timers run, the hourly check hides datasets that are no longer public. It lets a public
dataset return only after a later refresh has read it.

## If it can't be taken out

With `withdrawal_already_manual`, an earlier command has taken the dataset out. Visitors don't find
it any more, and there is nothing to repair.

With every other `reason`, expect that visitors can still find the dataset. **If you can't repair
the cause at once, [show the maintenance page](release.md#show-the-maintenance-page) until it is
repaired.**

With `withdrawal_dataset_invalid` or `withdrawal_dataset_unknown`, check the name or ID.
With `withdrawal_dataset_ambiguous`, get the ID from the source. Use `--dataset-id` and the ID
in place of `--dataset-name` and the name. With `withdrawal_list_full`, the list already holds 10,000 datasets. Check the source before using `remove` for a dataset that can return, then try again. With `k3s_visibility_blocked`, `cause` says what stopped the command. Repair it, and run the
command again:

| `cause` | What it means | What to do |
| --- | --- | --- |
| `slot_pending` | The last refresh was cut off. | [Finish it](recovery.md#finish-an-interrupted-refresh). |
| `kubernetes_unreachable` | k3s doesn't answer. | `sudo systemctl status k3s` says why. If it is only off, start it. After a restart of the machine, do [these steps](recovery.md#after-a-restart-of-the-machine) too. |
| `kubeconfig_unusable` | Kubernetes doesn't accept the kubeconfig of the refresh, or the file is missing. Usually its certificate has ended. | [See when it ends](k3s-update.md#4-see-that-it-worked), and make a new one for the same user. |
| `kubernetes_right_missing` | The user of the refresh may not read or change something. | [Check its rights](nightly-refresh.md#rights-in-the-cluster), and set `refresh.user` to its name. |
| `kubectl_failed` | The program `kubectl` is missing, or the site lacks one of its objects. | [See what is running](recovery.md#see-what-is-running). |
| `site_differs_from_record` | The searches go to another slot than the record of the refresh says, or the search API doesn't answer. | [See what is running](recovery.md#see-what-is-running), and compare the slot with `active` in `refresh.json`, or with `seed` if there is no record. |
| `settings_unreadable` | The settings file isn't where the command looks for it, isn't valid JSON, or lacks a name. | Compare the path in `REFRESH_CONFIG` and the content with [the settings](nightly-refresh.md#the-settings). |
| `refresh_root_unusable` | The folder in `root` is missing, or others may open it. | It needs mode 0700, and must belong to the account of the refresh. |
| `api_key_unreadable` | The file in `api_key` is missing, others may read it, or it doesn't hold a key. | Put back the file that [the settings](nightly-refresh.md#the-settings) name, with mode 0600. |
| `catalog_unreadable` | The folder of the current catalog is missing or damaged. | [Leave this catalog](recovery.md#leave-a-wrong-catalog). |
| `list_not_changed` | Something else changed the list at the same moment, or the list is damaged. | Run the command again. If that doesn't help, [look at the list](#prepare-the-list). |

The hourly check has the same causes. With `waiting_for_refresh` above zero, leave those datasets
out until a later refresh has read them. If `k3s_refresh_catalog_file_failed` comes after this line,
visitors can't download the catalog as a file until the next check that works. If that line also has
`older_file_not_deleted`, the program couldn't delete the file from before, so they may still get
that one.

## Where it still is

The search shows it nowhere any more, but copies of it stay on the disk. This matters for personal
data:

| Place | When it is gone there |
| --- | --- |
| Search, excerpts and AI overviews | After about a minute |
| [The file for download](nightly-refresh.md#offer-the-catalog-as-a-file) | At once, because the command writes a new one. What visitors have already downloaded stays with them. |
| Open conversations | After 90 minutes at most |
| The catalog in use, and its index | After the next night with `refreshed`, but only if the source no longer shows the dataset. Otherwise each night copies it again. |
| The slot of the night before, and its index | One more night with `refreshed` later |
| Old catalogs in `cache` | Never by itself |
| The first catalog, `seed`, and its index | Never by itself |

The logs name the datasets that a search has shown, but only by their ID. A [shared
search](../reference/logs.md#shared-searches) also has their titles, for seven days.

If the source gives the name of a deleted dataset to another public one, the hourly check doesn't
notice that the first one is gone. Then it stays in the search until the next refresh.

With the timers off, a withdrawal hides the dataset but leaves it on disk. To remove it, ask
the publisher to delete it and [make the catalog anew](update-the-site.md#make-the-catalog-anew).

**To remove it from the disk with the timers on,** first ask the publisher to delete it at the source, and wait for two
nights with `refreshed`. This lists the old catalogs that still have it:

```sh
sudo find "$REFRESH_ROOT/cache" -name '*.gz' -exec zgrep -l -- "${dataset_id:?}" {} +
```

Delete these files in `cache/snapshots`, and the whole folders in `cache/bundles`, as in [Make room
on the disk](nightly-refresh.md#make-room-on-the-disk).

No command removes a single dataset from the first catalog. Visitors can't reach it, but it stays
until you [build a new one](nightly-refresh.md#when-the-index-must-be-built-again).

[Datasets that disappear](../reference/catalog.md#datasets-that-disappear) has the exact rules.

## Prepare the list

`install` makes the list. You need this part only if you release with `make release`, or if the list
is damaged.

The list is the key `withdrawn.json` in the ConfigMap `inputs.eligibility`. All search APIs read the
same one. In a new ConfigMap, write what `depositarai.eligibility.encode(0, {})` returns. Never
replace an existing list with an empty one, because withdrawn datasets would come back.

If the refresh has a user of its own, this user may change this ConfigMap and that of the notice,
and no other. The [check of its rights](nightly-refresh.md#rights-in-the-cluster) shows this.

For the alarm, turn on `scrapeEligibility` in the monitoring, and set `eligibility.metricsNamespace`
and `eligibility.metricsRelease` in the values of the site to where the monitoring runs.

If the list is damaged, keep a copy of it, and put the last good one back.
