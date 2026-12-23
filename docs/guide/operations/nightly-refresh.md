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
| `deferred` | There wasn't enough time or room for the new slot. The old one stays. | Nothing after one night. After two, read `reason`: `prepare_deadline` and `promotion_window_missed` are about time, and `scheduler_capacity` is about CPU, memory or GPUs. |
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

The site must run already. Do these steps in this order:

1. **The account.** This is the
   [account of the site](install.md#prepare-the-host), whose UID is in `identity.uid`. Do
   everything on this page as this account, if the step says nothing else.
2. **Two folders.** One is the refresh root, for the record and the settings, with
   mode 0700. In it, `cache` is the folder of a volume of its own, because the search
   API reads the catalogs from there. Give `cache` a limit on the disk: a quota, or a
   file system in a file of fixed size that is mounted before the refresh starts. The
   other one is the [folder for the result](install.md#refresh-status-folder).
3. **Rights in the cluster.** The refresh needs a kubeconfig with its own user. In the
   namespace of the site, this user may:

   - read Pods, EndpointSlices, Deployments and Services
   - create and delete Deployments, ConfigMaps and Secrets
   - change the number of Pods of a Deployment, and the Service `conversation-api`

   It must also see how much room the node has, and change the list of withdrawn datasets.
   The chart gives it these rights. Write the name of the user into
   `refresh.capacityReader` and `eligibility.writer` in the values of the site. If they
   weren't there yet, release now, with an empty place for the refresh root. Then check it.
   The answers must be `yes`, `yes` and `no`:

   ```bash
   kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list nodes
   kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list pods --all-namespaces
   kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i create secrets --all-namespaces
   ```

4. **The settings,** a JSON file with mode 0600:

   | Key | What to write |
   | --- | --- |
   | `root` | The refresh root |
   | `cache_claim` | The claim whose volume is `cache` |
   | `kubeconfig`, `api_key`, `admin_password`, `ca` | Paths of files: the kubeconfig, the [API key](install.md#create-the-api-key), the administrator's password of the index, and its CA |
   | `embedding` | The part `embedding` of `inputs.json`, which you saved when you [built the catalog](install.md#install-the-job) |
   | `seed` | The first catalog: `bundle_id`, `manifest`, `vectors_sha256` and `documents` from the result of [the build](install.md#build-the-catalog), `bundle_path` for its folder, and `revision` for the commit of the running API |

   All paths are absolute.
5. **The image of the vectors.** Write the digest of the running image into
   `compared-embedding-digest`. It must be the one that built the index. `KUBECONFIG` is
   the file from step 3:

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" get deployment filtered-embedding --output json |
     jq -r '.spec.template.spec.containers[0].image | split("@")[1]' \
     >"$REFRESH_ROOT/compared-embedding-digest"
   ```

6. **The check.** [Check the refresh without running it](#check-it-without-running-it).
   **Stop if** it fails. A refresh would fail for the same reason.
7. **The timer.** With your own account, do [Prepare](release.md#prepare) and
   [step 1](release.md#1-see-what-would-change) of a release, for the commit that runs. This
   makes the checkout for the service and changes nothing on the site. Then install the
   units and turn on the timer. `REFRESH_CONFIG` is the settings file from step 4:

   ```sh
   as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units \
     /var/lib/depositarai-release/tools/bin/python3 "$REFRESH_CONFIG"
   ```

   It prints when the refresh runs next. This must be 19:30 UTC.
8. **The hourly check.** [Prepare the list](#prepare-the-list).

**Don't release before the first night is over.** The first run writes the record that a
release with a refresh needs. Without the record, the release refuses to start. From then on,
every release names the refresh root.

Look at the result after each of the first two nights.

## Check it without running it

This changes nothing. It checks the certificates, the index, and that the searches go
to the slot in the record. Use it at any time when the refresh isn't running.
`REFRESH_PYTHON` is the Python 3.13 that the service uses:

```sh
PATH=/usr/local/bin:/usr/bin:/bin \
  "$REFRESH_PYTHON" -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

## Withdraw a dataset

When a dataset is no longer public, the hourly check takes it out of the search. You
don't need a new catalog for that. You can also do it by hand, in the checkout of the
running release and as the refresh account. `refresh_config` is the settings file:

```sh
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" withdraw-dataset --dataset-id "$dataset_id"
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" restore-dataset --dataset-id "$dataset_id"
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

The refresh account must be able to change this one ConfigMap, and no other. `list_name` is
its name. The answers must be `yes` and `no`:

```sh
kubectl --kubeconfig "$REFRESH_KUBECONFIG" --namespace depositarai-shadow \
  auth can-i patch "configmap/$list_name"
kubectl --kubeconfig "$REFRESH_KUBECONFIG" --namespace depositarai-shadow auth can-i patch configmaps
```

Then start `depositarai-k3s-visibility.service` once as the refresh account. If it
works, turn on its timer. For the alarm, turn on `scrapeEligibility` in the monitoring,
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

## Look at the size of the cache

Once a month, look at the size of `cache`. The refresh deletes the records of old runs
itself, but not the catalogs in `cache/bundles` and `cache/snapshots`. If the disk gets full,
turn the timer off and wait until the service has ended. Then move old catalogs to another
disk. These must stay: the catalogs that the record names as `active` and `previous`, the
one of the `seed` in the settings, and what `cache/latest.json` names. Then turn the timer
on again.

The volume of the index needs room for three catalogs: the first one, the one in use,
and the new one.
