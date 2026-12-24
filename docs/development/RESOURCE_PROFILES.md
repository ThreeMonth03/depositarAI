# Summaries of CSV and PDF files

Often the description of a dataset doesn't say what is in its files. `profile-resources`
downloads files that you choose, and takes the column names of a CSV file or the first text of a
PDF file. Put into a catalog, these words can be found, and the card shows a part of them.

This runs by hand and long before any search. A search never downloads or reads a file.

**New summaries don't reach a running site.** The commands here make a catalog on your own disk. The
[nightly refresh](../guide/operations/nightly-refresh.md) only takes over those that the catalog of
the site already has, as long as the entry of the file stays the same at the source.

## Make summaries

You need [the tools](../guide/operations/install.md#get-the-tools), Docker with BuildKit, and curl. Use an
account that may start containers, but not root. Then:

1. **Get a catalog without summaries,** with [`sync`](PRODUCT_LIFECYCLE.md). Note `bundle_path`,
   `manifest_sha256` and `snapshot_path`. You need the same bundle until the end.
2. **Choose the files.** Write their resource IDs into a file. The folder has the mode 0700 and the
   file 0600, and both lie outside the repository:

   ```sh
   install -d -m 700 "$private_dir/resource-input"
   (umask 077; cat > "$private_dir/resource-input/resource-ids.json" <<'JSON'
   ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
   JSON
   )
   ```

3. **Make a plan.** This downloads nothing yet. Note its `plan_sha256`:

   ```sh
   python3 scripts/depositarai.py profile-resources prepare \
     --bundle "$bundle_path" --expected-manifest-sha256 "$manifest_sha256" \
     --state-root "$private_dir/profiles" \
     --resource-id-file "$private_dir/resource-input/resource-ids.json"
   ```

   For CSV files in Big5, add `--encoding cp950`. If their first line isn't a line of names,
   add `--header-policy absent`. The program can't know this. Both count for the whole plan.
4. **Run it.** One run does up to 20 files, one after another. Repeat the same command
   until nothing is left:

   ```sh
   python3 scripts/depositarai.py profile-resources run \
     --bundle "$bundle_path" --state-root "$private_dir/profiles" \
     --expected-plan-sha256 "$plan_sha256"
   ```

   The first run builds the program that reads the files, and needs the network for that. At the end,
   it prints `profile_set_file`, the list of all summaries.

### Look at the progress

```sh
python3 scripts/depositarai.py profile-resources status \
  --state-root "$private_dir/profiles" --expected-plan-sha256 "$plan_sha256"
```

| `status` | Exit code of `run` | Meaning |
| --- | ---: | --- |
| `checkpoint` | 2 | More files are left. Run it again. |
| `completed` | 0 | Every file was read. Some can still be without text. |
| `partial` | 1 | Done, but some files failed (`failed_count`). You can use the others. |

If a run is cut off, start it again. It goes on with the file that wasn't finished.

## Put the summaries into a catalog

```sh
python3 scripts/depositarai.py sync --state-root "$private_dir/sync" \
  --snapshot "$snapshot_path" --profile-set "$private_dir/profiles/$profile_set_file"
```

`snapshot_path` is the one from step 1, because summaries and descriptions must come from the same
download. The report lists each file as `included` or `skipped`, with the reason.

- Name the list each time. Without it, the new catalog has no summaries.
- For a few single files, use `--profile-file` in place of `--profile-set`, up to 20 times.
- If the code that builds catalogs has changed since step 1, also add `--profile-baseline-bundle`
  with the old bundle. Both must have the same content.

## When a file fails

One bad file doesn't stop the rest. Its code says why:

| Code | Meaning |
| --- | --- |
| `document_source_http_failed`, `document_source_timeout`, `document_source_incomplete` | The download failed |
| `document_source_too_large`, `document_source_empty` | More than 16 MiB, or nothing |
| `document_source_headers_invalid`, `document_source_metadata_invalid` | The answer or the entry at the source is unusual |
| `document_source_url_unsupported` | The link leads to another place. Only direct HTTPS links to files of the source site are allowed, without `?` and without redirects. |
| `document_source_url_malformed` | The link is broken. Trying again can't help. |

Add `--retry-failed` to try them again. Each file has three attempts.

These aren't failures of the download, and aren't tried again:

- `empty_text`: the PDF file has no text. It may be a scan. There is no text recognition.
- `unsupported_format`: the file isn't what its entry says, for example a web page called CSV.
- `parse_error`: the file can't be read. It counts in `failed_count`.

**Any other error stops the run,** because it can come from your disk, your network or the program,
and not from the file. Finished files stay. Find the reason, then run again. If the code is
`document_batch_helper_active`, a container of the last run still exists. Its name is in
`outcomes/` in the state folder.

## After new metadata

A plan belongs to one catalog. For a newer one, make a new plan in a new folder. If the files
didn't change, `derive` takes their summaries over without downloading:

```sh
python3 scripts/depositarai.py profile-resources derive \
  --source-bundle "$old_bundle" --source-state-root "$old_profiles" \
  --expected-source-plan-sha256 "$old_plan_sha256" \
  --bundle "$bundle_path" --state-root "$private_dir/profiles" \
  --expected-plan-sha256 "$plan_sha256"
```

It takes up to 20 files, 320 MiB and five minutes in one run, so repeat it as well. What it can't take
over stays open, and `run` does the rest. The encoding, the first line and the program that reads the
files must be the same in both plans. If the program has changed, only `run` helps.

A summary keeps the time when its file was downloaded. A download can be used again for 24 hours.

## What gets into the catalog

- At most three files of a dataset, and 30,000 in a plan
- From a CSV file, the names of up to 32 columns, never the values below them. Without a line of
  names, nothing.
- From a PDF file, up to 8,192 characters. The card shows the first 320.
- Without e-mail addresses, markup and control characters, and without the spaces that PDF files
  often have between Chinese characters

A summary changes only what can be found. The period, the place and the formats of a dataset still
come from its entry at the source. A dataset with a CSV and a PDF file matches “CSV”, also if only
the PDF file was read. A search can't ask for single lines of a table.

A question about a shown dataset can also be
[answered with quotes](CONVERSATION_PLANNING.md#questions-about-the-contents-of-files) from these
texts.

## Change the code

The program that reads the files is in `deploy/docker/extractor`, and the commands in
`src/depositarai/operations/documents`. `make test` runs only the tests without containers. The real
program runs in CI when its image is scanned, or on your machine:

```sh
python3 -B -m unittest tests.integration.documents.test_extractor
```
