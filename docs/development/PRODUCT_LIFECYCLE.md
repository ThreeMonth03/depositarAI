# Copy the metadata with `sync`

`sync` downloads the descriptions of all public datasets and builds a catalog bundle from
them. It never touches a running site. Use it to try a change of the build, to look at what is
new at the source, or to put [summaries of files](RESOURCE_PROFILES.md) into a bundle:

```sh
python3 scripts/depositarai.py sync --state-root "$state_root"
```

The site gets its catalog another way: at first with
[Build the catalog](../guide/operations/install.md#build-the-catalog), and then with the
[nightly refresh](../guide/operations/nightly-refresh.md). The refresh downloads with the same
code, so the [codes](#if-the-download-fails) below are also its codes.

You need [the tools](../guide/operations/install.md#get-the-tools) and a checkout without local
changes. A download takes some minutes, because the program waits 10 seconds between two
requests, as the source asks in its `robots.txt`.

## Options

| Option | What it does |
| --- | --- |
| `--state-root` | The folder for the downloads, the bundles and the receipts. Always needed. |
| `--snapshot` | Reads a JSONL file that you have, also with gzip, in place of the network |
| `--cache-ttl-seconds` | Uses the last download again if it is at most this old, up to 7 days. The default is 0: download each time. |
| `--profile-set`, `--profile-file`, `--profile-baseline-bundle` | Puts [summaries of files](RESOURCE_PROFILES.md#put-the-summaries-into-a-catalog) into the bundle. Without them, it has only descriptions. |
| `--baseline-bundle`, `--baseline-manifest-sha256` | Compares with this bundle and not with the last one. Take the digest from a record that you trust, not from the bundle. |

Give all paths in full, without `..` and without links.

**The folder.** It lies outside of the repository and belongs only to you (mode 0700). If it
doesn't exist yet, `sync` makes it, but only in a folder that also has the mode 0700. It takes no folder that has other
files in it. Always use the same one, because `sync` compares each result with the last. Don't move
it, and don't change files in it. After a change in how the catalog is built, the old bundle
can no longer be read, and `sync` stops, also with `--snapshot`. Then start with a new folder.

## What you get

The output is JSON. `bundle_path` and `manifest_sha256` say where the bundle is, and `diff` what
is new:

| `diff.status` | Meaning |
| --- | --- |
| `initial_snapshot` | The first time. There is nothing to compare with. |
| `no_search_change` | Nothing changed that a search could find or show |
| `review_required` | Look at `added`, `missing` and `changed`. The build itself can also have changed. |

A dataset counts as the same if its ID is the same, also with a new name. `missing` means only that
the source didn't list it any more, not why. `review_reasons` warns if 10 % or more are missing or if
there are more than twice as many as before.

How sure is the result? See `source_consistency`:

| Value | Meaning |
| --- | --- |
| `two_matching_full_scans` | `sync` read everything twice, and both were the same |
| `two_reconciled_full_scans` | Up to 10 datasets were in only one of the two. It then asked for each of these alone. |
| `offline_not_checked` | It comes from your file. Nobody asked the source. |

`source_observation` has the time in which the source was read. It is empty for a file of your own. If
an earlier download was used again, it still has the time of that download, and
`cache_used_at` the time of now. All times are seconds since 1970, by the clock of this machine.

**Records that are left out.** `source_count_checks` counts what the catalog can't read
(`refused_records`, with the reasons) and what is too big (`oversized_records`), and lists the first
20 IDs of each. If a page of the source has more than 8 MiB, `sync` asks for smaller ones, down to
one record. Everything else goes on. But if there are more than 5 and more than 2 % of all, the
download stops.

## If the download fails

The last result stays, and nothing half-done is used. `error_code` says what went wrong:

| Code | What to do |
| --- | --- |
| `timeout`, `source_http_5xx`, `source_connection_failed` | The source is slow or away. Try again later. |
| `source_page_missing`, `source_incomplete` | The source sent an incomplete page. Try again later. |
| `source_count_changed`, `source_content_changed` | Somebody changed datasets during the download. Try again. The number that the source gives may differ from what was read by 5 or 0.5 %. |
| `source_record_invalid` | Too many records can't be read, or one isn't public or has no ID. Look at `source_count_checks`. |
| Other `source_…` codes | The source answered in another way than before. Find out what changed there. |
| `clock_…` | The clock of this machine is wrong or jumped |

`sync` doesn't try again by itself, except for a site with a
[filter](../guide/operations/another-ckan-site.md). The nightly refresh tries up to two more
times. `sync-failure-….json` in the folder keeps the details, also for faults without a code.

**If `candidate_publish_started` is `true` there,** the download was fine, but `sync` failed while it
wrote the result, for example because the disk was full. Then `candidate.json` can already name the new
bundle. Repair the cause, and run `sync` again before you use one.

## Exit codes

The commands `sync`, `stage-catalog` and `profile-resources` print their result as JSON. If they fail, they
print JSON to stderr with `error_type`, and `error_code` if the fault is a known one. They never print
secrets, paths or texts of the catalog there.

| Exit code | Meaning | What to do |
| ---: | --- | --- |
| 0 | Done | |
| 1, `failed` | It didn't work | Keep the output and the folder, and find the reason first |
| 1, `partial` | `profile-resources`: some files failed | See [Look at the progress](RESOURCE_PROFILES.md#look-at-the-progress) |
| 2, `checkpoint` | `profile-resources`: more is left to do | Run the same command again |
| 2, with a line of usage | An option is wrong | Correct it |

Other commands explain their codes where they are used:
[`check-search-quality`](SEARCH_QUALITY.md#check-captured-replies),
[`search-traces`](SEARCH_TRACES.md#read-a-record) and
[`k3s-visibility`](DATA_FRESHNESS.md#if-the-check-fails).
