# The catalog

The site doesn't search the source itself, but a copy of its metadata. This page
explains where the records come from, how old they can be, and how you build a
catalog on your own disk.

## From the source to the index

Every night, the [refresh](../operations/nightly-refresh.md) takes these steps:

| Step | What happens | Code in `src/depositarai/` |
| --- | --- | --- |
| Download | The records of all public datasets are read twice and compared. Ten seconds pass between two requests, because the `robots.txt` of our source asks for it. | `operations/metadata_sync/scan_pair.py` |
| Build | A program leaves out contact details, works out period, formats and places, and writes a *bundle*: compressed JSON files with a manifest. | `catalog/build/builder.py` |
| Vectors | The text of each dataset is cut into pieces, and the embedding model turns each piece into a vector. Unchanged datasets keep theirs. | `operations/catalog/writer.py` |
| Index | OpenSearch gets a new index, which is checked and then locked. | `operations/catalog/build_index.py` |
| Switch | The searches go to the new index. The old one stays for the way back. | `operations/deployment/refresh/promotion.py` |

A bundle never changes. Its manifest holds the digest of each file, and the digest of
the manifest names the exact version of the catalog. You find it as
`catalog_manifest_sha256` in replies and logs.

A visitor sees only a `data_version`, such as `data-3a9f24ba7a4472dbda3bf20a`. It is made
from the digest and the service key of the site. To find the catalog for it, calculate the
value for each catalog of that time and compare. Run this with `PYTHONPATH=src python3`:

```python
from pathlib import Path

from depositarai.secrets import read_secret
from depositarai.website_backend.public_reply import data_version

print(data_version(manifest_sha256, read_secret(Path(service_key_file))))
```

## How old a result can be

| What changes at the source | When the search shows it |
| --- | --- |
| A new dataset, or another title, description or file | After the next nightly refresh |
| A dataset is deleted or made private | After the next hourly check. If many are missing at once, it takes several, or [the check stops](#if-the-hourly-check-fails). |
| The columns of a CSV file, or the text of a PDF file | Some nights later, because each night reads only [some of the files](#contents-of-csv-and-pdf-files). |

Datasets are told apart by their ID. A new name or address is only a change of the same
dataset.

## Datasets that disappear

A check asks the source every hour which datasets are public. If one of ours is
missing there, the check asks for it alone, because it may only have a new name.
Then it changes the list of withdrawn datasets:

| Answer | What happens |
| --- | --- |
| Not found, deleted or private | The dataset goes on the list. |
| Public | It comes off the list when the catalog in use has read it again, and the one that you could go back to has too, or doesn't contain it. A dataset that a person has put on the list stays there. |
| An error or a timeout | The check stops and changes nothing. |

The search API reads the list at each request. A dataset on it takes no place in the
results, and it appears in no card and in no summary. After a change, it takes about a
minute until the API sees the new list.

**Without a readable list, there are no results.** The search then answers
`unavailable`, because finding nothing is better than showing what was withdrawn. The same
happens if a dataset goes on the list while a search is ranking it. The next search works.
[Withdraw a dataset](../operations/withdraw-a-dataset.md) explains how
you do it by hand.

What a visitor has open or downloaded stays with the visitor. Also, a
[shared search](logs.md#shared-searches) keeps the IDs of the datasets that it had
shown, until it is deleted.

## Contents of CSV and PDF files

A description often doesn't say what is in the files. So a catalog can also hold the
column names of CSV files and the first text of PDF files. These words can be found,
and the card shows a part of them. A question about a dataset can be
[answered with quotes](questions.md#a-question-about-a-dataset) from them. The values in a
table are never stored, unless a file has no column names and its first row is taken for them.

The nightly refresh reads [some new files each
night](../operations/nightly-refresh.md#files-of-new-datasets). It keeps the contents that
the catalog of the site already has, as long as the entry of the file doesn't change.

For a catalog that you build yourself, you do this by hand. The result stays on your
disk, because no command brings it into a site. You need [the
tools](../operations/install.md#get-the-code-and-the-tools), Docker, and the bundle from
[the next section](#build-one-yourself). `$private_dir` is a folder that belongs only
to you.

1. Write the IDs of the files into `resource-ids.json`, as a JSON list. The folder needs
   the mode 0700 and the file the mode 0600.
2. Make a plan. It downloads nothing yet, and prints `plan_sha256`:

    ```sh
    python3 scripts/depositarai.py profile-resources prepare \
      --bundle "$bundle_path" --expected-manifest-sha256 "$manifest_sha256" \
      --state-root "$private_dir/profiles" \
      --resource-id-file "$private_dir/resource-input/resource-ids.json"
    ```

    For files in Big5, add `--encoding cp950`. If the first line has no names, add
    `--header-policy absent`.

3. Read the files. Each run takes up to 20 of them and ends with 2 while some are left,
   so repeat it as long as it does. If it ends with 1 and the status `partial`, [some
   files couldn't be read](#if-a-file-cant-be-read), and you can go on without them:

    ```sh
    python3 scripts/depositarai.py profile-resources run \
      --bundle "$bundle_path" --state-root "$private_dir/profiles" \
      --expected-plan-sha256 "$plan_sha256"
    ```

4. Build a bundle with the contents. `profile_set_file` stands in the output of the last
   run, and `snapshot_path` in that of the first `stage-catalog`:

    ```sh
    python3 scripts/depositarai.py stage-catalog --state-root "$private_dir/sync" \
      --snapshot "$snapshot_path" --profile-set "$private_dir/profiles/$profile_set_file"
    ```

A plan belongs to one bundle. For newer metadata, make a new plan in a new folder.
`profile-resources derive` then takes over what hasn't changed. The options of all
commands are in `--help`.

A bundle holds the contents of at most three files for each dataset: up to 32 column
names of a CSV file, and up to 8,192 characters of a PDF file. The program that reads
the files is in `deploy/docker/extractor`.

The build also looks for [coordinates in these texts](results.md#places). It can't tell what
a coordinate belongs to. So if a file holds the forms of several projects, the dataset gets
the places of all of them.

## Build one yourself

`stage-catalog` downloads all public records and builds a bundle from them. It never touches a
running site. Use it to try a change of the build, or to see what is new at the source:

```sh
python3 scripts/depositarai.py stage-catalog --state-root "$private_dir/sync"
```

You need [the tools](../operations/install.md#get-the-code-and-the-tools) and a checkout without local
changes. The folder must lie outside the repository, and nobody else may read it. The
download takes some minutes.

The output is JSON:

| Field | Meaning |
| --- | --- |
| `bundle_path`, `manifest_sha256` | Where the bundle is, and its digest |
| `diff.status` | `initial_snapshot` the first time, `no_search_change`, or `review_required` with `added`, `missing` and `changed` |
| `source_consistency` | `two_matching_full_scans`, `two_reconciled_full_scans` if up to 10 datasets had to be asked for again, or `offline_not_checked` for a file of your own |
| `source_count_checks` | Records that were left out, because they can't be read or are too big |

A record of more than 1 MiB is too big. If a page of the source has more than 8 MiB,
`stage-catalog` asks for smaller ones, down to a single record. It stops if it has to leave out
more than 5 records and more than 2% of all.

Always use the same folder, because `stage-catalog` compares each result with the last one. After a
change in how the catalog is built, it can't read the old bundle any more, so start with
a new folder.

- `--snapshot FILE` reads a JSONL file that you have, without the network.
- `--cache-ttl-seconds 3600` uses the last download again if it is at most an hour old.

<a id="add-a-field-of-your-own"></a>
<a id="let-visitors-choose-by-a-field"></a>

## Change how it is built

[Change how the catalog is built](catalog-build.md) says what you do after a change of the program,
and how you add a field of your own or let visitors choose by it.

## Codes

`stage-catalog`, `profile-resources` and the refresh print JSON. If they fail,
`error_code` says why, and the last good result stays.

### Exit codes

| Exit code | Meaning | What to do |
| ---: | --- | --- |
| 0 | It worked. | |
| 1 | It failed (`failed`), or some files couldn't be read (`partial`). | Keep the output, and find the reason first. |
| 2 | More files are left (`checkpoint`), or an option is wrong. | Run the same command again, or correct the option. |

### If the download fails

| `error_code` | What to do |
| --- | --- |
| `timeout`, `source_http_5xx` | The source is slow or away. Try again later. |
| `source_connection_failed` | The source is away, or there is no such host. Check `address`, and try again later. |
| `source_http_status` | `http_status` is the answer of the source. After 301 or 302, write the address that your browser ends at into `address`. After 403, the source refuses programs, so ask its administrator. After 404, `address` isn't the [start of a CKAN site](../operations/another-ckan-site.md). |
| `source_tls_certificate` | This machine doesn't trust the certificate of the source. Often the server doesn't send the whole chain. A browser hides this, so ask the administrator. For a CA of your own, name a file with its certificate in the variable `SSL_CERT_FILE`. |
| `source_page_missing`, `source_incomplete` | The source sent an incomplete page. Try again later. |
| `source_count_changed`, `source_content_changed` | Somebody changed datasets during the download. Try again. |
| `source_record_invalid` | Too many records can't be read, or one isn't public or has no ID, name or type. `refused_reasons` in `source_count_checks` counts the reasons. |
| Other `source_…` codes | The source answered in another way than before. Find out what changed there. |
| `clock_…` | The clock of this machine is wrong or jumped. |
| `io_failure` | This machine couldn't write or read a file. Look at the space on the disk and at the owner of the folder. |
| `sync_invalid`, `evidence_invalid` | An option or an earlier result in the folder is wrong. Start again with a new folder. |
| `unexpected_failure` | We didn't expect this. [Tell us](https://github.com/ThreeMonth03/depositarAI/issues) about it. |

If the fault can pass, `install` and the refresh try again by themselves, up to two more times.
`stage-catalog` does so only if your settings have a `filter`. The file `sync-failure-….json` in the
folder keeps the details. For `install`, the file is `failure.json`, and the message says where it
is. If the file has `candidate_publish_started: true`, the fault happened while the result was
written, for example because the disk was full. Repair that, and run `stage-catalog` again before
you use a bundle.

### If a file can't be read

| Code | Meaning |
| --- | --- |
| `document_source_http_failed`, `…_timeout`, `…_incomplete` | The download failed. |
| `document_source_too_large`, `…_empty` | It has more than 16 MiB, or nothing in it. |
| `document_source_url_unsupported` | Only direct HTTPS links to files of the source site are allowed. |
| `document_source_url_malformed`, `…_headers_invalid`, `…_metadata_invalid` | The link, the answer or the entry is unusual. |
| `empty_text`, `unsupported_format`, `parse_error` | The PDF file has no text, the file isn't what its entry says, or it is damaged. |

With `--retry-failed`, a run tries failed downloads once more if that can help, after all new
files and up to three times in all for each file. Any other error stops the run, because it can
come from your disk or the network.

### If the hourly check fails

| `status` | Meaning |
| --- | --- |
| `checked` | All was checked. |
| `incomplete` | `reason` says why: there were too many to ask (`datasets_left`), or a slot is `pending` (`slot_pending`). Confirmed withdrawals count. During recovery, the time of the last full check stays the same. |
| `anomaly` | More datasets are missing than 20 or 2% of the catalog, whichever is more. This looks like a fault at the source, so nothing was changed. The nightly refresh has [a limit of its own](../operations/nightly-refresh.md#see-whether-it-worked). |
| `failed` | The source didn't answer (`withdrawal_source_unavailable`), or something on the site stopped the check (`k3s_visibility_blocked`). [`cause` says what](../operations/withdraw-a-dataset.md#if-it-cant-be-taken-out). |
| `skipped` | The refresh or another check is running. |

`waiting_for_refresh` counts the datasets that are public again but still hidden.

After `anomaly`, look at the source. If the datasets are really gone, you can
[accept the change](../operations/nightly-refresh.md#accept-a-large-change).
