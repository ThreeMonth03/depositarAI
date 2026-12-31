# Withdraw a dataset

If a dataset is no longer public, the hourly check takes it out of the search by itself. A site
without the [nightly refresh](nightly-refresh.md) has no such check, so there you take out each one
yourself. This page is also for a dataset that must go now, or that you don't want to show. It needs
neither the site lease nor the maintenance page.

**If every minute counts,** first [shut visitors
out](open-to-visitors.md#shut-visitors-out-at-once). Without a machine in front, [close the way
in](../operations.md#on-a-site-from-install). While another program has the lock, the command below
answers `skipped` and withdraws nothing, so you must start it again. This can take 21 minutes, and
longer during the nightly refresh.

1. [Set the names in the commands](../operations.md#names-in-the-commands). `REFRESH_CONFIG` is the
   [settings file of the refresh](nightly-refresh.md#check-it-without-running-it). The command takes
   the site and the cluster from this file.
2. Give it the name of the dataset. This is the last part of its address at the source:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" add --dataset-name roadside-trees
    ```

3. It must print `"status": "withdrawn"` with the name and the ID. Write down both and your reason,
   and [save the list](#save-the-list). With `failed`, [find the cause](#if-it-cant-be-taken-out).
   After a minute, run this with the same name, type any question and press Enter:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py explain-search "$REFRESH_CONFIG" --question - --dataset roadside-trees
    ```

    **It is out of the search if** the [answer](messages.md#a-dataset-doesnt-appear) says
    `Withdrawn`. If you have shut visitors out, let them in again only then. Before you tell anybody
    that it is gone, look at [where it still is](#where-it-still-is).

With `skipped`, another program has the lock of the refresh, so try again when it has ended. The
hourly check needs up to 21 minutes, and the nightly refresh ends by 20:48 UTC [by
default](../operations.md#what-runs-when). If you hold this lock yourself for a repair, let go of it.

The dataset stays out until you bring it back, with `remove --dataset-id` and its ID in place of
`add --dataset-name` and its name. That doesn't ask the source, so look there first. Then save the
list again.

A dataset that the hourly check has taken out comes back by itself once it is public again, but not at
once. A catalog can still hold its old text. So it stays hidden until the catalog in use has read it
again. If the previous catalog holds another text of it, it stays hidden until that catalog is
replaced. If its old text may be shown again, `withdrawals … remove` ends the wait.

## If it can't be taken out

Expect that visitors can still find the dataset, except with `withdrawal_already_manual`. **If you
can't repair the cause at once, [shut visitors out](open-to-visitors.md#shut-visitors-out-at-once)
until it is repaired.**

| `reason` | What to do |
| --- | --- |
| `withdrawal_already_manual` | An earlier command has put the dataset on the list. Go on with step 3 above, and ask the site for it. |
| `withdrawal_not_listed` | You typed `remove`, and the dataset isn't on the list. Compare the ID with `list`. |
| `withdrawal_source_unavailable` | You typed `check`, and the source didn't answer. The hourly check asks it again. |
| `withdrawal_dataset_unknown`, `withdrawal_dataset_invalid` | The catalog has no dataset with this name or ID. Compare it with the address at the source. |
| `withdrawal_dataset_ambiguous` | Several datasets in the catalog have this name. Write `--dataset-id` and the ID in place of `--dataset-name` and the name. At the source, `/api/3/action/package_show?id=` with the name shows it as `id`. |
| `withdrawal_list_full` | The list already holds 10,000 datasets. `list` in place of `add --dataset-name` and the name shows them. Look for one that the source shows again, whose old text may be shown and whose `reason` isn't `manual`. Bring it back with `remove`, and run the command again. |
| `k3s_visibility_blocked` | Something stopped the command. Repair what `cause` says, and run the command again. |

| `cause` | What it means | What to do |
| --- | --- | --- |
| `slot_pending` | The last refresh was cut off. | [Finish it](recovery.md#finish-an-interrupted-refresh). |
| `kubernetes_unreachable` | k3s doesn't answer. | `sudo systemctl status k3s` says why. If it is only off, start it. After a restart of the machine, do [these steps](recovery.md#after-a-restart-of-the-machine) too. |
| `kubeconfig_unusable` | Kubernetes doesn't accept the kubeconfig of the refresh, or the file is missing. Usually its certificate has ended. | [See when it ends](k3s-update.md#4-see-that-it-worked), and make a new one for the same user. |
| `kubernetes_right_missing` | The user of the refresh may not read or change something. | [Check its rights](nightly-refresh.md#rights-in-the-cluster), and set `refresh.user` to its name. |
| `kubectl_failed` | The program `kubectl` is missing, or the site lacks one of its objects. | [See what is running](recovery.md#see-what-is-running). |
| `site_differs_from_record` | The searches go to another slot than the record of the refresh says, or the search API doesn't answer. | [See what is running](recovery.md#see-what-is-running), and compare the slot with `active` in `refresh.json`, or with `first` (`seed` on older sites) if there is no record. |
| `settings_unreadable` | The settings file isn't where the command looks for it, isn't valid JSON, or lacks a name. | Compare the path in `REFRESH_CONFIG` and the content with [the settings](nightly-refresh.md#the-settings). |
| `refresh_root_unusable` | The folder in `root` is missing, or others may open it. | It needs mode 0700, and must belong to the account of the refresh. |
| `api_key_unreadable` | The file in `api_key` is missing, others may read it, or it doesn't hold a key. | Put back the file that [the settings](nightly-refresh.md#the-settings) name, with mode 0600. |
| `catalog_unreadable` | The folder of the current catalog is missing or damaged. | [Leave this catalog](recovery.md#leave-a-wrong-catalog). |
| `list_not_changed` | Something else changed the list at the same moment, or the list is damaged. | Run the command again. If that doesn't help, [put a good list back](#put-the-list-back). |

The hourly check has the same causes. In `waiting_for_refresh`, its line counts the datasets that are
public again but still hidden. `site` shows this number too, and `withdrawals "$REFRESH_CONFIG" list`
shows their IDs. A night without changes keeps the previous catalog, so they wait longer.

If `k3s_refresh_catalog_file_failed` comes after the line of the command or of the check, visitors
can't download the catalog as a file until the next check that works. With `older_file_not_deleted`,
the program couldn't delete the file from before, so they may still get that one.

## Where it still is

The search shows it nowhere any more, but copies of it stay on the disk. This matters for personal
data:

| Place | When it is gone there |
| --- | --- |
| Search, excerpts and AI overviews | After about a minute |
| [The file for download](nightly-refresh.md#offer-the-catalog-as-a-file) | At once, because the command writes a new one, unless it prints [that it couldn't](#if-it-cant-be-taken-out). What visitors have already downloaded stays with them. |
| Open conversations | Up to three hours for a search, plus about an hour on disk |
| The catalog in use, and its index | After the next night with `refreshed`, but only if the source no longer shows the dataset. Otherwise each night copies it again. |
| The slot of the night before, and its index | One more night with `refreshed` later |
| Sentences that [AI found](nightly-refresh.md#let-ai-look-for-missing-entries), in `cache/found-facts` | After the next night in which the program runs. If you have turned it off, [delete the file](nightly-refresh.md#let-ai-look-for-missing-entries). Visitors no longer see them. |
| Old catalogs in `cache` | Never by itself |
| The first catalog, `first` (`seed` on older sites), and its index | Never by itself |

The logs name the datasets that a search has shown, but only by their ID. A [shared
search](../reference/logs.md#shared-searches) also has their titles, for seven days.

If the source gives the name of a deleted dataset to another public one, the hourly check doesn't
notice that the first one is gone. Then it stays in the search until the next refresh.

**To remove it from the disk,** first ask the publisher to delete it at the source. If the nightly
refresh is off, [make the catalog anew](update-the-site.md#make-the-catalog-anew) then. Otherwise
wait for two nights with `refreshed`. Set `dataset_id` to its ID. Then this lists the old catalogs
that still have it:

```sh
sudo find "$REFRESH_ROOT/cache" -name '*.gz' -exec zgrep -l -- "${dataset_id:?}" {} +
```

In `cache/snapshots`, delete only the listed files. In `cache/bundles`, delete only the folder
`sha256-…` of each listed file. [Make room on the disk](nightly-refresh.md#make-room-on-the-disk)
says how, and which catalogs must stay.

No command removes a single dataset from the first catalog. Visitors can't reach it, but it stays
until you [build a new one](nightly-refresh.md#when-the-index-must-be-built-again).

[Datasets that disappear](../reference/catalog.md#datasets-that-disappear) has the exact rules.

## Prepare the list

`install` makes the list. You need this part only if you release with `make release`.

The list is the key `withdrawn.json` in the ConfigMap `inputs.withdrawals`. All search APIs read the
same one. In a new ConfigMap, write what `depositarai.eligibility.encode(0, {})` returns. Never
replace an existing list with an empty one, because withdrawn datasets would come back.

If the refresh has a user of its own, this user may change only this ConfigMap and that of the
notice. It may also create and delete ConfigMaps and Secrets, because each catalog needs its own. The [check of its rights](nightly-refresh.md#rights-in-the-cluster) shows this.

An alarm can tell you when the hourly check stops. [Monitor a small site](monitoring.md) shows how to
install it. If you have a monitoring already, turn on `scrapeSearchApi` there, and set
`monitoringAccess.namespace` and `monitoringAccess.release` in the values of the site to where it runs.

## Save the list

Do this each time you take out a dataset or bring one back, and [keep the file on another
machine](install.md#keep-on-another-machine). Each copy gets a name of its own, and the last line
prints it after a check. **If it prints none,** there is no new copy, so keep the one before:

```sh
copy=~/withdrawn-$(date -u +%FT%H%M%S).json
list=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -er '.inputs.withdrawals // .inputs.eligibility') &&
  kubectl --namespace "$SITE_NAMESPACE" get configmap "$list" --output json |
  jq -ej '.data["withdrawn.json"] | select(fromjson.datasets)' > "$copy.part" &&
  mv "$copy.part" "$copy" && echo "$copy"
```

## Put the list back

You need this after an [installation on a new
machine](recovery.md#rebuild-from-empty-storage), or if the list is damaged. Keep the site closed
until you are done. If there is a damaged list, first note the IDs in it. `kubectl --namespace
"$SITE_NAMESPACE" get configmaps withdrawals eligibility --ignore-not-found --output yaml` shows
them. Then set `saved` to the path of your last copy:

```sh
list=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -er '.inputs.withdrawals // .inputs.eligibility') &&
  kubectl --namespace "$SITE_NAMESPACE" create configmap "$list" \
    --from-file=withdrawn.json="${saved:?}" --dry-run=client --output yaml |
  kubectl --namespace "$SITE_NAMESPACE" replace --filename - &&
  as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" list
```

1. The last line must say `listed`. If `kubectl` says `not found`, the list itself is gone, so write
   `create` in place of `replace`.
2. Compare the IDs marked `manual` with your own notes, and [take out](#withdraw-a-dataset) each one
   that is missing.
3. After a minute, [ask the site](messages.md#a-dataset-doesnt-appear) for one of them that the
   source still shows. **Open the site only if** the answer is `Withdrawn`.
