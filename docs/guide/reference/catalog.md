# The catalog

The site doesn't search the source itself, but a copy of its metadata. This page
explains where the records come from, how old they can be, and how you build a
catalog on your own disk.

## From the source to the index

Every night, the [refresh](../operations/nightly-refresh.md) takes these steps:

| Step | What happens | Code in `src/depositarai/` |
| --- | --- | --- |
| Download | The records of all public datasets are read twice and compared. Ten seconds pass between two requests, because the `robots.txt` of our source asks for it. | `operations/metadata_sync/source.py` |
| Build | A program leaves out contact details, works out period, formats and places, and writes a *bundle*: compressed JSON files with a manifest. | `catalog/build/builder.py` |
| Vectors | The text of each dataset is cut into pieces, and the embedding model turns each piece into a vector. Unchanged datasets keep theirs. | `operations/catalog/writer.py` |
| Index | OpenSearch gets a new index, which is checked and then locked. | `operations/catalog/vectors.py` |
| Switch | The searches go to the new index. The old one stays for the way back. | `operations/deployment/refresh/run.py` |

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
| A dataset is deleted or made private | After the next hourly check |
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
| Public | It comes off the list, unless a person has put it there. |
| An error or a timeout | The check stops and changes nothing. |

The search API reads the list at each request. A dataset on it takes no place in the
results, and it appears in no card and in no summary. After a change, it takes about a
minute until the API sees the new list.

**Without a readable list, there are no results.** The search then answers
`unavailable`, because finding nothing is better than showing what was withdrawn.
[Withdraw a dataset](../operations/nightly-refresh.md#withdraw-a-dataset) explains how
you do it by hand.

What a visitor has open or downloaded stays with the visitor. Also, a
[shared search](logs.md#shared-searches) keeps the IDs of the datasets that it had
shown, until it is deleted.

## Contents of CSV and PDF files

A description often doesn't say what is in the files. So a catalog can also hold the
column names of CSV files and the first text of PDF files. These words can be found,
and the card shows a part of them. A question about a dataset can be
[answered with quotes](questions.md#a-question-about-a-dataset) from them. The values in a
table are never stored.

The nightly refresh reads [some new files each
night](../operations/nightly-refresh.md#files-of-new-datasets). It keeps the contents that
the catalog of the site already has, as long as the entry of the file doesn't change.

A bundle holds the contents of at most three files for each dataset: up to 32 column
names of a CSV file, and up to 8,192 characters of a PDF file. The program that reads
the files is in `deploy/docker/extractor`. A bundle that you [build
yourself](#build-one-yourself) has no contents.

## Build one yourself

`sync` downloads all public records and builds a bundle from them. It never touches a
running site. Use it to try a change of the build, or to see what is new at the source:

```sh
python3 scripts/depositarai.py sync --state-root "$private_dir/sync"
```

You need [the tools](../operations/install.md#get-the-code-and-the-tools) and a checkout without local
changes. `$private_dir` is a folder outside the repository that nobody else may read. The
download takes some minutes.

The output is JSON:

| Field | Meaning |
| --- | --- |
| `bundle_path`, `manifest_sha256` | Where the bundle is, and its digest |
| `diff.status` | `initial_snapshot` the first time, `no_search_change`, or `review_required` with `added`, `missing` and `changed` |
| `source_consistency` | `two_matching_full_scans`, `two_reconciled_full_scans` if up to 10 datasets had to be asked for again, or `offline_not_checked` for a file of your own |
| `source_count_checks` | Records that were left out, because they can't be read or are too big |

A record of more than 1 MiB is too big. If a page of the source has more than 8 MiB,
`sync` asks for smaller ones, down to a single record. It stops if it has to leave out
more than 5 records and more than 2% of all.

Always use the same folder, because `sync` compares each result with the last one. After a
change in how the catalog is built, it can't read the old bundle any more, so start with
a new folder.

- `--snapshot FILE` reads a JSONL file that you have, without the network.
- `--cache-ttl-seconds 3600` uses the last download again if it is at most an hour old.

## Change how it is built

Suppose you change how a period is read from a title. The search compares each result
from the index with the rules of its own code, so an index that was built with the old
rule no longer fits. Therefore:

1. Raise `RECIPE_VERSION` in [identity.py].
2. Print the new digest of the sample, look at what has changed in the output, and then
   replace `SAMPLE_SHA256`:

    ```sh
    PYTHONPATH=src python3 -B -m scripts.ci.source.catalog_recipe_output
    ```

3. Say in the pull request what is different for visitors.

The next refresh then builds a new catalog, even if nothing changed at the source. The
same goes for the data files of the build, such as the table of places, and for the
settings of the index. A change that only affects how a question is read needs no new
version. CI compares the sample and fails if you forget it.

**What a refresh reuses.** It copies the vectors of all datasets with the same title and
text, if the embedding model, the template and the settings for the pieces are the same
too. It stops if more than 5% of the catalog needs new vectors. So a new embedding model
or template needs a
[catalog built from empty storage](../operations/recovery.md#rebuild-from-empty-storage).

## Codes

`sync` and the refresh print JSON. If they fail, `error_code` says why, and the last
good result stays.

### Exit codes

| Exit code | Meaning | What to do |
| ---: | --- | --- |
| 0 | It worked. | |
| 1 | It failed (`failed`). | Keep the output, and find the reason first. |
| 2 | An option is wrong. | Correct the option. |

### If the download fails

| `error_code` | What to do |
| --- | --- |
| `timeout`, `source_http_5xx` | The source is slow or away. Try again later. |
| `source_connection_failed` | The source is away, or there is no such host. Check `address`, and try again later. |
| `source_http_status` | `http_status` is the answer of the source. After 301 or 302, write the address that your browser ends at into `address`. After 403, the source refuses programs, so ask its administrator. After 404, `address` isn't the [start of a CKAN site](../operations/another-ckan-site.md). |
| `source_tls_certificate` | This machine doesn't trust the certificate of the source. Often the server doesn't send the whole chain. A browser hides this, so ask the administrator. For a CA of your own, name a file with its certificate in the variable `SSL_CERT_FILE`. |
| `source_page_missing`, `source_incomplete` | The source sent an incomplete page. Try again later. |
| `source_count_changed`, `source_content_changed` | Somebody changed datasets during the download. Try again. |
| `source_record_invalid` | Too many records can't be read, or one isn't public or has no ID. `refused_reasons` in `source_count_checks` counts the reasons. |
| Other `source_…` codes | The source answered in another way than before. Find out what changed there. |
| `clock_…` | The clock of this machine is wrong or jumped. |
| `io_failure` | This machine couldn't write or read a file. Look at the space on the disk and at the owner of the folder. |
| `sync_invalid`, `evidence_invalid` | An option or an earlier result in the folder is wrong. Start again with a new folder. |
| `unexpected_failure` | We didn't expect this. [Tell us](https://github.com/ThreeMonth03/depositarAI/issues) about it. |

`sync` doesn't try again by itself, but `install` and the refresh do, up to two more times. The
file `sync-failure-….json` in the folder keeps the details. For `install`, the file is
`failure.json`, and the message says where it is. If the file has
`candidate_publish_started: true`, the fault happened while the result was written, for
example because the disk was full. Repair that, and run `sync` again before you use a
bundle.

### If the hourly check fails

| `status` | Meaning |
| --- | --- |
| `checked` | All was checked. |
| `incomplete` | There were too many to ask. The clear answers count, and the next check goes on. |
| `anomaly` | More datasets are missing than 20 or 2% of the catalog, whichever is more. This looks like a fault at the source, so nothing was changed. |
| `failed` | The source didn't answer (`withdrawal_source_unavailable`), or something on the site stopped the check (`k3s_visibility_blocked`). [`cause` says what](../operations/nightly-refresh.md#if-it-cant-be-taken-out). |
| `skipped` | The refresh or another check is running. |

After `anomaly`, look at the source. If the datasets are really gone, you can
[accept the change](../operations/nightly-refresh.md#accept-a-large-change).

[identity.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/build/identity.py
