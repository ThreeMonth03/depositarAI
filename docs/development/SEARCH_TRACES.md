# Shared searches

If a search goes wrong, its result alone rarely shows why. So a visitor can agree that we
keep one conversation, with everything that the site did in it. This page is for whoever
reads such records. It explains what visitors see, what is in a record, and the commands.

[Visitor data](../guide/operations/visitor-data.md#let-visitors-share-a-search) says how you
turn the sharing on. It is off at first.

## What a visitor sees

1. Before the first search, the visitor opens “Help improve search” and agrees. The text there
   says how long we keep the record. A conversation that has begun can't be shared any more.
2. The page shows a random ID for the record. It is no key: nobody can open or delete a
   record with it over the network.
3. “Stop sharing and delete this record” ends the recording at once and deletes the record
   shortly afterwards. The page says that it is deleted only when it is.
4. The page can't delete the record any more after the conversation has ended, after the page
   has been loaded again, or after a restart of the website server. Then the visitor writes to
   the address on the privacy page and names the ID, and you
   [delete the record](#delete-a-record). Otherwise the timer deletes it when its time is over.

Sharing never changes the results. If a record can't be written, the page says so, and the
search goes on. A shared conversation is held in the memory of the website server, so a
restart ends it.

### Limits for the public entry

Each network, an IPv4 `/24` or an IPv6 `/48`, can start one shared conversation in 24 hours.
Another visitor from the same network must wait, and neither a new cookie nor a deleted record
changes that. Whoever has to wait can still search, only without a record.

The counts are in the session Redis, under names that are made with `trace-allowance-key`. If
you replace this key, all networks may share again at once. Keep it when you change the
password of Redis.

The public entry offers the sharing only if the folder, the session Redis, this key and the
address for deletions are there. The private entry needs only the folder.

## What a record contains

One folder for each conversation, with a file `turn-NNN.json` for each message:

- The message as it was typed, without anything masked, and the conditions before and after it
- What the message changed, and the reply with its cards, scores and warnings
- For each step, whether it ran, failed, was skipped, or wasn't measured (`unmeasured`)
- What the text search and the vector search found, the joined order, which conditions
  each dataset met, and the order of the reranker
- How often and how long the models ran, and the count of tokens
- For each entry of the AI overview, why it was kept or dropped. The
  [API reference](../API.md#overview-validation-counts) explains the codes.
- The versions of the code and the catalog, and what is missing in this record
  (`unavailable_trace`)

It never contains cookies, keys, network addresses or the hidden thoughts of a model. But the
visitor can have typed anything, so treat each record as private.

A message about distress isn't recorded. If the visitor searches anyway after a refusal, and
no model has judged that message, the recording ends there.

The fields are in `src/depositarai/trace/contract.py`. The tools read only the
format of their own version. After a new version of the format, read an older record with the
code that wrote it. Deleting works with every format.

## Read a record

Run the commands as the user of the website server, with the
[tools](../guide/operations/install.md#get-the-tools) of the version that is running.
`trace_root` is the folder `records` inside `trace.hostPath`:

```sh
python3 scripts/depositarai.py search-traces inspect --root "$trace_root"
python3 scripts/depositarai.py search-traces replay --root "$trace_root" --session "$record_id"
python3 scripts/depositarai.py search-traces export --root "$trace_root" --session "$record_id" \
  --output "$private_dir/export"
```

| Command | What it does |
| --- | --- |
| `inspect` | Lists the records with their end (`expires_at`), and what is missing. It doesn't print what somebody typed. |
| `replay` | Prints a table with the first step that failed, for each message |
| `export` | Copies one record into a new folder that only you can read |

`replay` shows where something broke, not whether the result was good. If nothing failed but
something wasn't measured, it says `unknown`. It also reads an export: use `--export` with the
folder in place of `--root` and `--session`.

`complete` stays `false` while the website server that wrote the record is running, because it
could still add something. When the server stops, it closes the record. Don't restart the site
for that. Wait for the next release.

If a command fails, it prints only `trace_operation_failed` and ends with 2. Often the folder
has other rights than it should, the record has ended, or the output folder already exists.
Look at the folder, but don't loosen its rights.

## Delete a record

```sh
python3 scripts/depositarai.py search-traces delete --root "$trace_root" --session "$record_id"
python3 scripts/depositarai.py search-traces prune --root "$trace_root"
```

`delete` removes one record, and `prune` all that have ended. The website server does the
same as `prune` every 30 seconds, and a timer on the host once an hour, also while the site is off.

### What you must delete yourself

**The timer deletes only records in `trace_root`.** Everything that you make from a record also has
the words of a visitor, and nothing deletes it for you:

- the output folders of `export` and `quality`, and all copies of them,
- the plan for `quality`, because it repeats the messages,
- what is left of a command that failed. It clears its files away itself, but the folder can stay. If
  it was killed, files can still be in it, also with names such as `.capture-….json`.

Delete all of this before the record ends, and at once if the visitor takes it back. `export` and
`quality` print the end as `expires_at`, in seconds since 1970. Make no backup.

If something in the folder of a record isn't from the website, the timer leaves that folder alone and
writes `trace_prune_skipped` into its log.
[Visitor data](../guide/operations/visitor-data.md#let-visitors-share-a-search) says what to do then.

## Check the quality of a record

`quality` compares a record with what you expect, and writes the files `capture.json` and
`report.json`. First write down what you expect, in a plan as
[Search quality](SEARCH_QUALITY.md) describes it, before you look at the results:

```sh
python3 scripts/depositarai.py search-traces quality --root "$trace_root" \
  --session "$record_id" --output "$private_dir/quality" \
  --plan "$private_dir/plan.json" --case "$case_id" \
  --bundle "$private_dir/sha256-$bundle_id" --manifest "$manifest_sha256"
```

- The plan has one case, with the same messages from the first one on, and at most eight.
- The bundle is the catalog that the search ran on. Its manifest is in the record.
- The record must be `complete`. A message without a full search, or a gap, is refused.

The plan and the output lie outside of any Git repository, in folders that only you can read
(mode 0700). The file of the plan has the mode 0600. [Delete both](#what-you-must-delete-yourself) before the
record ends.

## Limits

| Variable of the website server | Default | What it limits |
| --- | ---: | --- |
| `WEB_TRACE_TTL_SECONDS` | 604800 | How long a record is kept: 7 days |
| `WEB_TRACE_MAX_TURNS` | 20 | Messages in a record |
| `WEB_TRACE_MAX_EVENT_BYTES` | 1048576 | One message: 1 MiB |
| `WEB_TRACE_MAX_SESSION_BYTES` | 8388608 | One record: 8 MiB |
| `WEB_TRACE_MAX_TOTAL_BYTES` | 104857600 | All records: 100 MiB |
| `WEB_TRACE_MAX_SESSIONS` | 100 | Number of records |
| `WEB_TRACE_QUEUE_ITEMS` | 16 | Messages that wait to be written |
| `WEB_TRACE_QUEUE_BYTES` | 16777216 | Their size: 16 MiB |
| `WEB_TRACE_SHUTDOWN_SECONDS` | 1 | Time to finish the records when the server stops |

The chart uses the defaults and has no values for them. If you start the website server with
other limits, the commands need them too. Write them into a file with the mode 0600, and add
`--limits "$private_dir/trace-limits.json"`. The names are those of the table without
`WEB_TRACE_`, in small letters: `{"max_total_bytes": 209715200}`.

Nothing is cut off to fit. If a message is too big, first the texts for the reranker and
then the steps are left out, and the record says so. If it is still too big, or the line is
full, the message is missing and the record has a gap.
