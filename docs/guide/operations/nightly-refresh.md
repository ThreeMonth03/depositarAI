# The nightly refresh

Run [`site`](../operations.md) to see the serving slot, the last result and the next start.

Every night, the site copies the metadata of all public datasets again. If something has changed, it
builds a new copy of the index and of the search API beside the old one, checks it, and then moves
the searches to it. Such a copy is called a slot. Until the last step, visitors use the old one.

**After a failed night, the site normally runs on with the old catalog,** so nobody has to get up
for it. **But see the same day whether [a slot is still
`pending`](recovery.md#finish-an-interrupted-refresh),** also if the searches work. With one, no
refresh and no release starts. The hourly check can still take datasets out if both slots use the
same list. You can still [take out a dataset](withdraw-a-dataset.md) yourself.

## What happens at night

All times on this page are those of a refresh that starts at 19:30 UTC, which is the default. If you
[choose another start](#choose-when-it-starts), they move with it.

| Time (UTC) | What happens |
| --- | --- |
| 19:30 | The refresh starts, and never later than 19:32. |
| until 20:35 | It reads the source twice, builds the new slot and checks it. |
| 20:40 | It checks the new slot again, and moves the searches to it. |
| 20:45 | The last moment for going back to the old slot |
| 20:46–20:48 | systemd stops a refresh that still runs, 76 minutes after its start. |
| 20:55–23:15 | If you want it, [AI looks for missing entries](#let-ai-look-for-missing-entries) of the descriptions. |

Don't release, repair or test from 19:25 to 20:48. [What runs when](../operations.md#what-runs-when)
has the exact limits, also in Taiwanese time.

A second timer runs every hour. It asks the source which datasets are still public, and [takes the
others out of the search](withdraw-a-dataset.md).

## Choose when it starts

19:30 UTC is 3:30 at night in Taiwan, but afternoon in New York. A site there writes this into its
`site.yaml`:

```yaml
refresh: {enabled: true, start: "07:30"}
```

1. Choose a time at which few people search, and write it into `site.yaml` as UTC. UTC has no summer
   time, so in summer the refresh starts an hour later by your own clock.
2. Look at [What runs when](../operations.md#what-runs-when), and wait if you must leave the site
   alone now. Then [start `install` again](install.md#start-the-installation). It prints
   `The site reads its catalog again every day at 07:30 UTC.`

**All other times of the night move too.** With 07:30, everything comes twelve hours earlier: the
searches move to the new catalog at 08:40. Don't release or update k3s from 05:45 on, and leave the
site alone from 07:25 to 08:48. Only the hourly check stays where it is.

**You can choose 00:30, 01:30 and so on, up to 19:30.** Then the hourly check is never in the way, and
the whole night lies within one day in UTC. If your time doesn't fit, `install --check` says so.

**After the change, `refresh_overdue` and `refresh_certificate_unavailable` can come once,** because
the next refresh may be more than 26 hours after the last one. Both end when it has worked.

**A release can't change the start.** On a site from `make release`, leave `start` out of your YAML.
Write it into the [settings of the refresh](#the-settings), and [install the timers
again](release.md#finish). If you go back to a version that doesn't know `start`, its timers start at
19:30 UTC as soon as they are on again.

## See whether it worked

For the result and the log, see [Did the nightly refresh work?](../operations.md#did-the-nightly-refresh-work).
Use the following tables for the details of a particular night.

| `status` | What it means | What to do |
| --- | --- | --- |
| `refreshed`, `unchanged` | It worked. With `unchanged`, there was nothing new for the search. | Nothing, unless there is a `next_step`. It names trouble with [the files of new datasets](#files-of-new-datasets) or [entries that many datasets lost](#entries-that-many-datasets-lost). |
| `skipped` | With `already_started`, it had started that day and was cut off early, or you have moved its start to a later time of the same day. It starts only once a day. The next table has the other reasons. | [See whether a slot is `pending`](recovery.md#finish-an-interrupted-refresh). If not, there is nothing to do, as long as `last_success_at` is less than 50 hours old. |
| `deferred` | There wasn't enough time or room for the new slot. | Nothing, if `last_success_at` is less than 50 hours old. Otherwise read `reason` in the log: `prepare_deadline` and `promotion_window_missed` are about time, and `scheduler_capacity` is about CPU, memory or GPUs. If a new site has no room in its second night, start `install` again. It stops the first search API, which nothing uses any more. |
| `paused` | The refresh waits for you. | Look up `reason` [below](#it-has-paused). |
| `failed` | Something broke. | First [see whether a slot is `pending`](recovery.md#finish-an-interrupted-refresh). Then read `stage`, `exception` and `error_code` in the log. The next table has the usual reasons. |

| `reason` or `error_code` | What to do |
| --- | --- |
| `refresh_space` | The disk has no room for a new catalog, so the refresh stopped before it changed anything. `next_step` says how much is missing. [Make room](#make-room-on-the-disk) before the next night. |
| `outside_start_window` | The timer started at the wrong time. [Install it again](release.md#finish). On a site from `install`, start `install` again instead. |
| `start_window_missed_after_lock` | It began on time, but had to wait too long for the machine. Look what else worked at that time. The next night does it again. |
| `k3s_refresh_file_limit_invalid` | A number under `refresh.files` in the settings is too small. `next_step` names it and the smallest one. Correct it, and start `install` again. |
| `k3s_refresh_start_invalid` | `start` in the settings isn't one of [the possible times](#choose-when-it-starts). Correct it, and start `install` again or [install the timers again](release.md#finish). |
| `k3s_refresh_settings_missing`, `k3s_refresh_input_missing` | A file is missing. `next_step` says which one. |
| `k3s_refresh_catalog_unreadable` | The folder of the catalog in use is missing or damaged. Put it back, or [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `k3s_refresh_journal_missing`, `k3s_refresh_journal_mismatch` | The record `refresh.json` [is lost or old](recovery.md#the-record-is-lost-or-old). |
| `k3s_refresh_revision_mismatch` | The code of the refresh isn't the version of the site. On a site from `install`, start `install` again. Otherwise, [give the refresh the version that runs](release.md#finish). |
| `product_operation_busy` | Another program had the lock. Find out who worked on the site at that time. The next night does it again. |
| `catalog_datasets_to_embed_limit` | More than 50 datasets need new vectors, and these are more than 5 % of all. One night may be too short for that. [Build the index again](#when-the-index-must-be-built-again). |

`stage` in the log says how far it came, and `seconds` how long each step took. These are the steps
in the order of the night:

| `stage` | What the refresh did there | If it has failed there, look at |
| --- | --- | --- |
| `config`, `initialize`, `certificates` | It read its settings and checked its certificates. | The settings file, and [the certificates](certificates.md#see-what-expires) |
| `verify_active` | It compared the site with its own record. | [What is running](recovery.md#see-what-is-running) |
| `disk_space` | It looked for room for a new catalog. | [The room on the disk](#make-room-on-the-disk) |
| `sync_source` | It read the source, and some files of new datasets. | Whether the source answers. The next night does it again. |
| `scheduler_capacity` | It looked for room for the new slot. | `reason` |
| `prepare_candidate`, `retire_previous`, `stage_candidate` | It wrote the new catalog, asked for the embedding model, deleted the slot before last, and built the new index. | The Pods `opensearch-search` and `filtered-embedding`, and the room on the disk |
| `deploy_candidate`, `candidate_readiness` | It started the new search API. | `kubectl describe pod` of the newest `conversation-api` |
| `wait_for_promotion` to `commit`, `recover` | It moved the searches, or went back. | Whether there is [a `pending` slot](recovery.md#finish-an-interrupted-refresh) |

### Entries that many datasets lost

When a source starts to write its dates or licences in another way, nothing fails. The datasets
only lose their period or licence in the search. So the refresh counts how many datasets no longer
state an entry that they stated the night before. From 10 datasets and 1 % on, it warns you. The
warning alone doesn't stop the refresh, and the next night no longer shows it.

`time 40/3699` in `next_step` means that 40 of 3,699 datasets no longer state a period. Open the
three named datasets at the source:

- The publishers have removed the period: there is nothing to do.
- The period is still there in another form: this version can't read that form. Please [open an
  Issue](https://github.com/ThreeMonth03/depositarAI/issues) with the old and the new form.

The names are the fields of [the report on descriptions](#see-how-complete-the-descriptions-are).

### It has paused

Start with the reason in `site` or the result of the refresh. A pause leaves the
serving slot in place.

| `reason` | What it means | What to do |
| --- | --- | --- |
| `catalog_rejected` | Somebody went back to the catalog of the night before. | When the source is right again, [let the refresh run](recovery.md#leave-a-wrong-catalog). |
| `refresh_baseline_missing` | The refresh could not compare the new catalog with the one that answers searches. | Run [`site`](../operations.md) and check the catalog named by `active` in `refresh.json`. Restore that copy before retrying. If the record is missing, [repair it](recovery.md#the-record-is-lost-or-old). If you have no copy, [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `refresh_recipe_changed` | The rules for building the previous catalog are older or unknown. The refresh needs your approval to delete it. | If you no longer want to go back, [accept it](#accept-a-large-change). |
| `refresh_missing_limit` | More than 20 datasets are gone, or the [catalog can't take their records](#when-the-index-must-be-built-again). Those that the hourly check has taken out don't count. That check has [a limit of its own](../reference/catalog.md#if-the-hourly-check-fails). | [Look at them, and accept it](#accept-a-large-change). |
| `refresh_changed_limit` | More than 200 datasets have changed. | The same. If you have just released a new version, read first [what a new version does](#after-a-version-that-fills-a-new-field). |
| `refresh_unconfirmed_missing` | The refresh couldn't confirm that every missing dataset is gone, for example because the source still calls one public. | See whether the source works. The refresh tries again the next night. If the datasets may leave the search, [accept the difference](#accept-a-large-change). |
| `refresh_count_anomaly` | There are more than twice as many datasets as before. | See whether the source is right. If so, [build the index again](#when-the-index-must-be-built-again). |
| `catalog_embedding_identity_changed` | The vectors of the index come from another model, or from another image of it. | If a release has just changed the image, [accept it first](release.md#after-a-change-of-the-embedding-image). Else [build the index again](#when-the-index-must-be-built-again). |

With `refresh_recipe_changed`, you can take your time. The alarm `refresh_failed` comes each night
until you decide, but the hourly check still takes withdrawn datasets out of both copies.

### Accept a large change

This is also for the hourly check, if its log says `anomaly`. The names are those of [the
check](#check-it-without-running-it).

1. **See what is different.** Check `found_at`, because old entries stay in the list.
   A change at the source shows up to five examples. An entry with `k3s-refresh-retirement` asks
   about the copy from before a new version: `catalogs.active` should be the slot that
   [`site`](../operations.md) prints, and `catalogs.previous` is the one that would be deleted.

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG"
    ```

2. **Look at the source.** Open some of these datasets there. **Stop if** the source has a problem,
   for example if it shows only half of its datasets. When it is repaired, the next run goes on by
   itself.
3. **Accept it.** Set `difference` to the value of the entry that you have checked. **With
    `k3s-refresh-retirement`, this command ends your way back.** The next refresh can then delete the
    catalog in `catalogs.previous`, even if its new index fails:

    ```sh
    as_refresh python3 -I -B scripts/depositarai.py k3s-difference "$REFRESH_CONFIG" \
      --accept "$difference"
    ```

    It must print `"status": "accepted"`. With `unknown`, there is a newer change, so start again
    with step 1.

Each approval lasts 30 hours and covers only the exact change. The hourly check still asks
the source about each missing dataset before it takes it out. A new version of the program can
compare more than the one before, such as the size of a file. Then the refresh asks once more.

If the log says `differences_unreadable`, delete `differences.json`. The next run that needs
approval writes it again.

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

Before deleting a previous catalog with an older or unknown recipe, the refresh pauses
with `refresh_recipe_changed`. [Accept it](#accept-a-large-change) when you no longer
want to go back.

The first catalog (`seed` or `first`) stays on disk, so the refresh doesn't pause to
delete it. After the second night that changes the catalog, `--use-previous` can only
reach the copy from the first changed night. It can no longer reach the first catalog.

## Files of new datasets

The search also finds words that are only in a file: the column names of a CSV file, and the
beginning of a PDF file. The refresh reads up to 30 files a night and keeps the text of up to three
files for each dataset. For 5,000 files, this takes about half a year.

**Which files it reads.** Only files at the address of the CKAN site itself, and only if CKAN knows
their size and the time of their last change. A file at another address stays unread, and so does one
of more than 64 MiB. If a file has very much text, only its beginning is read. If a PDF file takes too
long, the refresh usually keeps the text that it has read until then.

**In which order.** Every dataset gets a first file before any gets a second. If there are more files
than places, the night begins with the file that has waited longest, then the oldest retry and the
oldest file to read again. The other places go to new files, those that changed last first. A file that
needs more data or time than the night has left waits, and smaller ones still get their turn.

**When it reads a file again.** A new version of the reader can find more in some files: CSV files with
one column, without clear column names or with an uncertain layout, files whose encoding was a guess,
and PDF files with little text. A file that took the reader too long three times gets one more try.
The old text stays if the new one has fewer columns or is at least a tenth shorter, unless the new
column names are clearly better. An older CSV file has no description of its layout until it is read
again. A version that changes only how CSV files are read leaves the PDF files alone.

If the new catalog can't be built with the new texts, that night is lost, and the next one goes
without files. A file gets at most three tries with one version of the reader. `files` in the log says
what came out:

| In `files` | What it counts |
| --- | --- |
| `read` | Files whose text is in the new catalog |
| `partial` | PDF files in `read` with some pages that have no text, such as scanned ones |
| `time_cut` | PDF files in `read` that took too long, so only the beginning of their text is kept |
| `reread` | Old files that were read again |
| `kept` | Those of them that keep their old text, also because nothing has changed |
| `empty` | Files without any text, such as scans |
| `unknown_columns` | CSV files with data in which the column names can't be told |
| `unreadable` | Files that aren't what their format says, or that have a mistake inside |
| `failed` | Files that couldn't be downloaded or read. They get a second try after a day, and a third one after a week. |
| `causes` | Why they failed, for example `{"not-found": 3}`. A problem with `robots.txt` gives `{"robots": 1}` before any file gets a try. |
| `waiting` | Files that a later night may read. The number can grow when a retry is due. When a dataset has the text of three files, its other files no longer wait. |

If it ended early, `stopped_by` says why. The last four also stand as `reason` in `last-run.json`,
with `files_` before them:

| `stopped_by` | What it means | What to do |
| --- | --- | --- |
| `time_up` | The minutes that were left were too few for the other files. | Nothing. The rest comes in the next nights. |
| `many_changes` | So many datasets have changed at the source that there was no room for files. | Nothing |
| `many_failures` | Six files failed in one night, even if others were read in between. | Look at `causes` below. The other files wait for the next night. |
| `last_night_unused` | The night before read files, but its catalog didn't get to the site. This night goes without files, in case they were the reason. | Find out why that night failed. |
| `reader_not_started` | The Pod that reads the files wasn't ready within a minute. | Look at `kubectl --namespace "$SITE_NAMESPACE" describe deployment resource-extractor` and at the newest events. The Pod needs its image and 512 MiB of free memory. |
| `reader_failed` | Three files in a row broke the reader, or it didn't come back after one. | Nothing in the first two nights, because the same files get a second try. If it stays, the reader is broken, so open an Issue. |
| `source_refused` | Three source failures in a row, or `robots.txt` forbids files or can't be read. | Check `causes` below. If the source forbids file reading, [turn it off](#how-much-a-night-may-read). |
| `step_failed` | The program made a mistake. The log says `k3s_refresh_files_failed` and the kind of error. | If it stays, open an Issue. |

The refresh asks for a file without a text again only if its entry at the source changes, or if a new
version of the program may read more. The list of these files is `files.json` in the refresh root. To
ask for all of them again, for example after three nights that failed for another reason, delete it.
If the refresh can't read it, the log says `k3s_refresh_files_list_damaged`. The refresh then renames it to
`files.json.damaged` and starts a new list.

If a file is gone from the source, you don't have to do anything. For other failures, `next_step` in
the log names a first step. This command lists the missing files by publisher:

```sh
as_refresh python3 -I -B scripts/depositarai.py file-problems "$REFRESH_CONFIG" --cause not-found
```

For each file you see the dataset page, the HTTP status if known, the day and the number of tries.
Without `--cause not-found`, you see all counts. With `--json`, a program can read the list.

| Cause | What you can do |
| --- | --- |
| `not-found` (404 or 410) | Nothing if the file is gone. |
| `redirect` (3xx) | Ask the publisher for a direct link. The refresh stops at the redirect. |
| `invalid-url` | Ask the publisher to correct the link. The client refused it before sending a request. |
| `http` | Check the status with `file-problems --cause http`. For 400 or 414, ask the publisher to check the link. For 5xx, check the source. |
| `size`, `headers` | Ask the publisher to check the size or response headers. |
| `refused` (401, 403 or 429) | Check access and rate limits. A refusal may apply to every request from your site. |
| `connection`, `timeout`, `download` | Check the connection and whether the source answers in time. |
| `robots` | Check the source's `robots.txt`. |
| `reader`, `reader-timeout` | Check the reader as for `reader_failed` above. |

Only a failed connection or download, a timeout, a refusal or a 5xx counts towards the three
failures in a row that end the night. A missing file doesn't. If `address` shows an escape within an
escape, such as `%2520`, the link is probably wrong at the source.

The command reads only what the refresh has saved and asks no server. So a file that was missing
that night may be back. If the reading of files is off, the list has only the earlier tries and the
wrong addresses.

`k3s_refresh_reader_failed` in the log means that the refresh couldn't start or stop the Pod
`resource-extractor`. If it still runs in the morning, the next night stops it, unless you turn the
reading off. Then stop it yourself with
`kubectl --namespace "$SITE_NAMESPACE" scale deployment resource-extractor --replicas=0`.

### See how complete the descriptions are

This command counts what the publishers filled in, for the ten entries that visitors see under
**Description check**. [The rules](../using-search.md#see-how-complete-a-description-is) are the
same. It reads the saved catalog, and asks neither the source nor a model. It leaves out the
[withdrawn datasets](withdraw-a-dataset.md), so it needs the running site for their list:

```sh
as_refresh python3 -I -B scripts/depositarai.py catalog-report "$REFRESH_CONFIG"
```

With `--dataset` and an ID, you see one dataset, with the same words and points as its page at
`/dataset/` and the ID. With `--csv`, a spreadsheet can read the counts. **Given** gives a point and
**Found by the site** half a point. **Unreadable** gives none, because the entry isn't a date or a
shape, for example. You can tell the publisher about it.
[A link from your CKAN site](another-ckan-site.md#a-link-from-your-ckan-site) shows the publishers
the way to the page.

### Find uploads that may be advertising

With `--advertising`, the same command lists groups of uploads, and the language model of the site
says what it thinks of each one:

```sh
as_refresh python3 -I -B scripts/depositarai.py catalog-report "$REFRESH_CONFIG" --advertising
```

For example:

```text
Maybe advertising: loans.example, 3 datasets, no organisation, 2026-10-29 to 2026-11-02
  https://data.example.org/dataset/loan-rates  Loan rates by city
  https://data.example.org/dataset/loan-tips  Ten tips for a cheap loan
  https://data.example.org/dataset/loan-survey  Survey on loans 2026
Looks ordinary: river.example, 5 datasets, River Lab, 2026-03-01 to 2026-03-20
```

| Word | What it means |
| --- | --- |
| **Maybe advertising** | The uploads seem to bring visitors to a business. The model can be wrong, so look at the datasets before you [withdraw one](withdraw-a-dataset.md). |
| **Looks ordinary** | They seem to share data, and the website is their source or their project. This can be wrong too, so look at a group that you don't expect. |
| **No answer** | The model wasn't asked, or its reply was unusable. Look at the datasets yourself. If all groups say so, check the Pod `answer-model`. |

A group has at least three datasets of one organisation, or of none, that were created within 30
days and whose texts contain a link (`https://…`) to the same website. Links to your own site don't
count. **An empty list proves nothing:** links in files, and addresses without `http://` or
`https://`, aren't read. The addresses of the files don't count either, and uploads that link to
several websites can stand in several groups.

**Run it when few people search:** each question holds the model for about three seconds. The command
asks only gpt-oss 20B, because we have tested no other model for this, and only while it is on the
cards of this machine. Otherwise the first line says why there is no answer, for example while [AI
looks for missing entries](#let-ai-look-for-missing-entries).

The list is only for you. No page of the site calls a dataset advertising.

### Let AI look for missing entries

Often a publisher leaves the period or the place empty, but names it elsewhere in the record. If you
turn this on, a language model looks for such sentences every night. The [description
check](../using-search.md#see-how-complete-a-description-is) then shows them beside the missing entry,
with a note that AI can be wrong. **The score stays the same.**

**Our own site has it turned off.** We had decided beforehand that 95 % of the sentences must be
right. In the last count, it was 261 of 300, or 87 %. Places were nearly good enough. But the model
often took the year of a project or of a course for the period of the data. So if you turn it on,
read some of the pages yourself first, and see whether the sentences help your readers.

Only Gemma 4 26B can do this for now, because other models did worse in our first test. All tests
used the catalog of depositar. Two AI models judged each sentence, and a third one decided where they
disagreed. Right were:

| What it looked for | 100 records, December 2026 | 200 records with a PDF, December 2026 | 300 sentences from the whole catalog, January 2027 |
| --- | ---: | ---: | ---: |
| Place | 52 of 52 | 112 of 116 | 169 of 180 |
| Period | 24 of 26 | 47 of 53 | 92 of 120 |
| How the data were made | 57 of 61 | 124 of 169 | Not counted |

The page shows only periods and places. Two rules for periods came after the first tests: the
schedule of building works isn't the period of the data. And the stage of a project, such as "design
stage", needs a year, because it doesn't say when that was.

You need the [nightly refresh](#the-settings) and an [answer model on a card of this
machine](models.md#use-two-cards-in-one-machine). Gemma uses the same cards at night, and doesn't
answer your visitors. It takes 14.4 GB more on the disk. On our two cards it used 8.2 and 7.8 GB of
memory, about 16 GB together. So a single card with 16 GB may be too small, but we haven't tried one.

1. [Get the model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#model-for-missing-entries).
2. **On a site from `install`,** write `inputs: {foundFacts: cache}` into `~/my-site/site.yaml`, beside
   `catalogDownload` if you have that. Then start `install` again. The rest of these steps is for other
   sites.
3. Make the folder for the answers before the release. Otherwise Kubernetes makes it as root, and the
   program can't write there:

    ```sh
    as_refresh mkdir -m 0700 "$REFRESH_ROOT/cache/found-facts"
    ```

    If Kubernetes was faster, the log of the program shows `private_io_directory_unsafe`. Then give
    the folder to the account of the refresh:

    ```sh
    sudo chown --reference="$REFRESH_ROOT/cache" "$REFRESH_ROOT/cache/found-facts"
    sudo chmod 0700 "$REFRESH_ROOT/cache/found-facts"
    ```

4. Turn it on in a [release](release.md). `CACHE_CLAIM` is the `cache_claim` of [the
   settings](#the-settings):

    ```sh
    make release ARGS="$SITE --set-string inputs.foundFacts=$CACHE_CLAIM"
    ```

5. [Set the names](../operations.md#names-in-the-commands) again, so that `COMMIT` is the new version,
   and turn on the timer:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-find-facts.timer
    ```

The timer starts the program at 20:55 UTC, after the refresh. It asks only about records without an
answer: new ones, changed ones, and those that an earlier night didn't reach. If there are any, it
also asks again about those whose last answer was cut or damaged. After two hours it starts no new
record, and by about 23:15 UTC it has ended. If the time isn't enough for all, the next night goes
on, in another order. The last lines of its log say how many datasets have an answer, and whether
the answer model is loaded again:

```sh
unit=depositarai-k3s-find-facts.service
sudo journalctl --since "1 day ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

**During this time, a search can take longer.** Ollama keeps only one of the two models on the
cards, so the answer model must first come back. If Gemma is reading a record at that moment, the
search waits for that too. On our two cards, we measured 11 seconds for the change and up to 15 for
the record. In rare cases, the model changes twice within one search. The check of each message waits
for up to 30 seconds. If your cards need longer, the visitor reads "We couldn't complete your
search", and can try again. After a search, the program waits for five minutes before it goes on.

**However the program ends, the answer model comes back,** also after an error, a stop or a kill. For
this, systemd starts a second command, which tries again for about two minutes if the Pod of the
model isn't ready. If that fails too, or if the machine goes down, the next search loads the model,
and takes longer. So you don't have to do anything for it. Only if you start `find-facts` by hand,
run this afterwards:

```sh
as_refresh python3 -I -B scripts/depositarai.py find-facts "$REFRESH_CONFIG" --restore
```

**Do you want to release at this time?** A release and `install` refuse to start while the program
works. So stop it first. It keeps the answers that it has:

```sh
as_refresh systemctl --user stop depositarai-k3s-find-facts.service
```

If its time comes during a release, the program ends at once, and the next night goes on.

**To turn it off,** write `inputs: {foundFacts: ""}` into the settings of `install`, and start it again.
On another site, release with `--set-string inputs.foundFacts=`. Then the program ends at once every
night, and the page doesn't show the sentences any more. Delete the answers too, because nothing
updates them from now on:

```sh
as_refresh rm "$REFRESH_ROOT/cache/found-facts/answers.json"
```

If the program stops with an error, the site runs on, and the page still shows the answers about
records that haven't changed. The log says what went wrong, and [Messages and
codes](messages.md#a-line-in-a-log) explains it. The next night tries again.

### How much a night may read

These limits are `refresh.files` in the settings file of `install`. You need to write only what you
change, for example `refresh: {enabled: true, files: {per_night: 0}}` to turn the reading off:

| Limit | Default | Why |
| --- | --- | --- |
| `per_night` | 30 | So many files take about 7 minutes, and give the index about 200 new vectors. |
| `reread_per_night` | 3 | Of the files of a night, at most so many are old ones that are read again. New files are more useful. 0 turns this off. |
| `minutes` | 10 | The refresh has 25 minutes for reading the source, and the metadata takes about 7 of them. A file of 64 MiB needs about two and a half minutes, so with fewer than three it is never read. |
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

<a id="if-it-cant-be-taken-out"></a>
<a id="where-it-still-is"></a>

## Withdraw a dataset

If a dataset is no longer public, the hourly check takes it out of the search by itself. To do it
now, or to delete the copies too, follow [Withdraw a dataset](withdraw-a-dataset.md).

## Check it without running it

This checks the certificates, the index, and that the searches go to the slot in the record. It
changes nothing, and you can do it at any time when the refresh isn't running:

```sh
as_refresh python3 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

Before that, set the [names in the commands](../operations.md#names-in-the-commands). The command
takes the site and the cluster from the settings file. **It passed if**
the output says `"status": "ready"`. With `blocked`, `findings` names the certificate. With
`skipped`, another program has the lock of the refresh, perhaps your own [second window of a
repair](recovery.md#hold-the-lock).

Under `kubeconfig`, `days_left` is the number of days until the certificate or token expires,
rounded up. [Look up the code](alarms.md#depositar-refresh-certificate). The scheduled check needs
a result from the last 26 hours.

### Renew a token

`install` uses your kubeconfig. If you gave the refresh a token, renew it with the same
issuer and for the same user. Set `REFRESH_KUBECONFIG` to the path in [the settings](#the-settings).
[Check the user](#rights-in-the-cluster) before the token expires.

1. For a Kubernetes service account, the user is `system:serviceaccount:namespace:name`.
   Set `account_namespace` and `account` to those last two parts. As the administrator,
   ask for a new token. Keep the file private. The cluster decides how long it lasts:

    ```bash
    umask 077
    token=$(mktemp) &&
      kubectl --namespace "${account_namespace:?}" create token \
        "${account:?}" > "$token"
    ```

2. Give the refresh account the file privately. As that account, replace the current user’s
   `token` field or the file named by `tokenFile`. A relative path starts beside
   the kubeconfig.
   Keep the file at mode 0600. Remove the temporary copy.
3. [Check the user and its rights](#rights-in-the-cluster) again and repeat `--preflight`.
   The user must be the same. Read `days_left` to see when to renew again.

With `refresh_disabled`, your settings turn the refresh off. Then [see what is
running](recovery.md#see-what-is-running), and search on the site instead.

## Make room on the disk

The refresh starts only if the disk has twice the room of the present catalog and its index. `df -h
"$REFRESH_ROOT"` shows what is free. If the refresh can't measure the two, `next_step` says `Check
the catalog and index sizes`. Then see whether the [index is
damaged](recovery.md#the-index-is-gone-or-damaged).

Once a month, look at the size of `cache` in the refresh root. Nothing deletes the old catalogs in
`cache/bundles` and `cache/snapshots`. One for 3,700 datasets has about 30 MB. When the disk gets
full:

1. Turn the timer off, and wait until the service has ended.
2. Move old catalogs to another disk, or delete them. They are read-only, so this needs `sudo`.
   Keep the catalogs named by `active`, `previous`, `retiring` and `pending` in the record, `seed` in
   the settings and `cache/latest.json`.
3. Turn the timer on again.

The refresh cleans `cache/runs` itself and keeps the last 14 reports. `metadata_run_kept` or
`metadata_runs_kept` in its log means that it couldn't delete some. The volume of the index needs
room for three catalogs: the first one, the one in use, and the new one.

## When the index must be built again

The refresh [copies the vectors](../reference/catalog-build.md#what-a-refresh-reuses) of all
datasets that haven't changed. It can't do that when the model for the vectors changes, or the rules
that make the search text. Then the site needs a new first catalog, and nobody can search for hours
while you [make it anew](update-the-site.md#make-the-catalog-anew). If your site isn't from
`install`, [rebuild it from empty storage](recovery.md#rebuild-from-empty-storage) instead.

The refresh leaves a dataset out if the catalog can't take its record, for example with more than
128 keywords, and goes on with the others. The result names these datasets in `refused_record_ids`,
or in `oversized_record_ids` if the record has more than 1 MiB, but at most 20 in each. Those that
were in the last catalog count toward the limit of `refresh_missing_limit`. If more than 5 records
can't be used, and more than 2 % of all, the refresh fails.

## Turn it on or off

[`install`](install.md#the-refresh-at-night) turns the refresh on with the first installation, as
the example settings say. The refresh runs as your account, and its root is the folder of the site.

- **Off:** write `refresh: {enabled: false}` into your settings, and start `install`. If visitors can
  come in, add `withdrawals: manual` under `refresh`. If AI [looks for missing
  entries](#let-ai-look-for-missing-entries), also set `foundFacts: ""` under `inputs`. The site keeps
  its last catalog, and you can still [withdraw a dataset](withdraw-a-dataset.md) yourself.
- **On again:** write `refresh: {enabled: true}`, and start `install`. If the site is from the time
  before there was this setting, first type the last two commands of [Install
  Kubernetes](install.md#install-kubernetes).

### The folder for the result

Everybody may read this folder. It holds the last result, including counts and public dataset IDs
for lost entries. It must belong to the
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
room the node has, and to change the [list of withdrawn
datasets](withdraw-a-dataset.md#prepare-the-list) and the
[notice](release.md#tell-visitors-about-the-work).

Then check each right. Set `list_name` to the ConfigMap in `inputs.withdrawals`, and `notice_name`
to the one in `inputs.notice`:

```bash
may() {
  local reply
  reply=$(as_refresh kubectl --kubeconfig "$REFRESH_KUBECONFIG" \
    --namespace "$SITE_NAMESPACE" auth can-i "$@") || [[ $reply == no ]] || reply=?
  printf '%s: %s\n' "$*" "${reply:-?}"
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

**Stop if** an answer is missing or shows `?`. Every answer above `These must be no:` must be
`yes`, and every answer below it `no`.

### The settings

`install` writes `refresh-settings.json` into the folder of the site, and writes it anew each time.
So change `~/my-site/site.yaml` and not this file. Only the account of the refresh may read it, and
all paths in it are absolute. If the refresh is off, the file has only `environment`, `root`,
`kubeconfig`, `api_key` and `seed`, because [the command that takes out a
dataset](withdraw-a-dataset.md) needs nothing else:

| Key | What it is |
| --- | --- |
| `environment` | The namespace of the site, and [your CKAN site](another-ckan-site.md) as JSON. Files without `environment` use `depositarai-shadow` and depositar. |
| `root` | The refresh root, which is `REFRESH_ROOT` in the commands |
| `cache_claim` | The claim whose volume is the folder `cache` in the root |
| `kubeconfig` | The way into the cluster |
| `api_key`, `admin_password`, `ca` | The files with the key of the search API, the administrator's password for the index, and the CA of the index |
| `embedding`, `seed` | How the vectors were computed, and what the first catalog is. Its slot is `first` on a new site and `seed` on an older one. |
| `files` | [How much a night may read](#how-much-a-night-may-read) |
| `start` | [When the refresh starts](#choose-when-it-starts), if it isn't 19:30 UTC |

<a id="prepare-the-list"></a>

## Offer the catalog as a file

Visitors can download the whole catalog and search it with their own tools. Help then has a part with
the file `catalog.sqlite.gz`, the guide and the local search program, which you can [try with an
invented catalog](../try-it.md#try-the-tools-without-a-website). The page `/catalog` has the
same without JavaScript, and also the size and the date of the file. A program that reads the home
page finds the link to it there. To turn this on, name the claim of the cache once.
On a site from `install`, write `inputs: {catalogDownload: cache}` into `~/my-site/site.yaml`, and
start `install` again. On another site, do it in a [release](release.md). `CACHE_CLAIM` is the
`cache_claim` of the settings:

```sh
make release ARGS="$SITE --set-string inputs.catalogDownload=$CACHE_CLAIM"
```

The refresh writes the file at its end, without the withdrawn datasets. If nothing has changed since
the last night, the file stays as it is, and nobody has to download it again. A corrected English
name counts as a change: after `install`, the next hourly check writes it into the file. With the
refresh off, the file stays too, and a command that [withdraws a dataset](withdraw-a-dataset.md)
renews it. Before the site offers a new file, the refresh opens it with the previous version of the
search program, because people may still use that one.

If writing or this test fails, the refresh still counts as done, and the log says
`k3s_refresh_catalog_file_failed`. [Messages and codes](messages.md#a-line-in-a-log) says what to
do. The hourly check writes the file again when it is missing or no longer right.

In version 2, `site` gives the `schema_version` and a fresh `snapshot_id` for each copy.
The program uses that ID to detect old references. In `files`, `canonical_format` gives
the recognized format beside the publisher's spelling. For example, `text/csv` gives
`CSV`.

The filters for years, formats, publishers, licences, languages and data types choose the same
datasets as on the page, but ignore upper and lower case. For this, the file also has what the page
reads from a record: `start_year`, `end_year`, `file_years` and `filter_labels` in `datasets`,
`formats` and `formats_complete` in `files`. What the publisher wrote stands beside these. The labels
pass the same cleaning as the other columns.

The labels need a copy with `filter_facts` 2 in `site`, and a program that reads them. With an older
copy or an older program, these filters compare what the record says.

The file has what the site publishes, and what the refresh read from CSV and PDF files. Contact
persons, e-mail addresses and telephone numbers are left out as far as the program recognises them.
Names in descriptions stay, because authors belong to a record. Whoever wants a correction asks the
publisher of the dataset.

You can make such a file for any other CKAN site too, from its saved records and without the
contents of files:

```sh
PYTHONPATH=src python3.13 -m depositarai.catalog.export records.jsonl --site https://ckan.example.org
```

In such a file, the program compares only the declared dates and formats. For your own site, take the
file of the refresh, because this command doesn't know the `site.fields` of your settings.
