# Withdraw a dataset

This page is for the operator of a site with the [nightly refresh](nightly-refresh.md). It says how
you take a dataset out of the search at once, and how long copies of it stay on the disk.

If a dataset is no longer public, the hourly check takes it out of the search by itself. If it is
public again later, it comes back after the next nightly refresh, so that visitors never see its old
text. A dataset that you took out yourself stays out.

To take one out now, you need only [`REFRESH_ROOT`](../operations.md#names-in-the-commands), and
none of the steps of a release:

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

## If it can't be taken out

With `withdrawal_already_manual`, an earlier command has taken the dataset out. Visitors don't find
it any more, and there is nothing to repair.

With every other `reason`, expect that visitors can still find the dataset. **If you can't repair
the cause at once, [show the maintenance page](release.md#show-the-maintenance-page) until it is
repaired.**

With `withdrawal_dataset_invalid` or `withdrawal_dataset_unknown`, the ID is wrong, or the catalog
doesn't have it. Do step 1 again. With `withdrawal_list_full`, the list already holds 10,000
datasets, and takes no more. Use `remove` for one that the source shows again, and run the command
again. With `k3s_visibility_blocked`, `cause` says what stopped the command. Repair it, and run the
command again:

| `cause` | What it means | What to do |
| --- | --- | --- |
| `slot_pending` | The last refresh was cut off. | [Finish it](recovery.md#finish-an-interrupted-refresh). |
| `kubernetes_unreachable` | k3s doesn't answer. | `sudo systemctl status k3s` says why. If it is only off, start it. After a restart of the machine, do [these steps](recovery.md#after-a-restart-of-the-machine) too. |
| `kubeconfig_unusable` | Kubernetes doesn't accept the kubeconfig of the refresh, or the file is missing. Usually its certificate has ended. | [See when it ends](k3s-update.md#4-see-that-it-worked), and make a new one for the same user. |
| `kubernetes_right_missing` | The user of the refresh may not read or change something. | [Check its rights](nightly-refresh.md#rights-in-the-cluster), and set `refresh.user` to its name. |
| `kubectl_failed` | The program `kubectl` is missing, or the site lacks one of its objects. | [See what is running](recovery.md#see-what-is-running). |
| `site_differs_from_record` | The searches go to another slot than the record of the refresh says, or the search API doesn't answer. | [See what is running](recovery.md#see-what-is-running), and compare the slot with `active` in `refresh.json`. |
| `settings_unreadable` | The settings file isn't where the command looks for it, isn't valid JSON, or lacks a name. | Compare the path in step 2 and the content with [the settings](nightly-refresh.md#the-settings). |
| `refresh_root_unusable` | The folder in `root` is missing, or others may open it. | It needs mode 0700, and must belong to the account of the refresh. |
| `api_key_unreadable` | The file in `api_key` is missing, others may read it, or it doesn't hold a key. | Put back the file that [the settings](nightly-refresh.md#the-settings) name, with mode 0600. |
| `catalog_unreadable` | The folder of the current catalog is missing or damaged. | [Leave this catalog](recovery.md#leave-a-wrong-catalog). |
| `list_not_changed` | Something else changed the list at the same moment, or the list is damaged. | Run the command again. If that doesn't help, [look at the list](#prepare-the-list). |

The hourly check has the same causes. If `k3s_refresh_catalog_file_failed` comes after this line,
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

**To remove it from the disk,** first ask the publisher to delete it at the source, and wait for two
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
