# Reuse catalog data

The site builds its catalog on k3s. The [nightly refresh](../guide/operations.md#k3s-refresh-retention)
builds each new version, and the
[bootstrap steps](../guide/operations.md#k3s-catalog-bootstrap) rebuild it from
empty storage. The commands that built a catalog in local Docker containers are
gone. Git history keeps them.

## What the refresh reuses

A new version copies the vectors of every dataset whose title and text didn't
change. The two versions must also use the same embedding model, document
template and chunk settings. The refresh computes vectors for the other
datasets, and it stops if they are more than 5% of the catalog.

The refresh checks what it copies. It reads the whole index in use again and
compares the vectors with the digest saved when that index was built. It also
reads every document it writes back from the new index before it uses that index.

A change to how the catalog is built needs a new `RECIPE_VERSION`. The
[development guide](../guide/development.md#run-tests-while-you-edit) says when to
raise it and how to check the result.

## When metadata generation sources change

`depositarai.catalog.build` builds the metadata bundle offline. The k3s refresh writes
`RECIPE_VERSION` into the manifest and rejects a bundle from another version.
The local `sync` command writes a digest of the builder's source files instead.
If you change one of those files, `sync` makes a different bundle even when the
documents are the same.

A verified original JSONL/gzip snapshot can be used explicitly with `--snapshot`
to rebuild offline. It is an input to a new bundle, not a cache hit or a new
verification that CKAN still exposes those datasets. Offline sync records
`source_consistency=offline_not_checked`. Keep the original snapshot digest and
provenance; do not rewrite an existing manifest or completion receipt.

Metadata observation receipts distinguish this import from online observation.
New schema-2 results retain a schema-1 `source_observation`: online matching
scans record an operator UTC interval; offline imports and old immutable
receipts have unknown source-observation times. These are not CKAN server
timestamps. TTL hits retain and verify the original evidence receipt, while
recording cache-use and decision times separately. They neither update the
original observation nor redefine `fetched_at`. Missing or invalid evidence in
the current schema fails closed, rather than falling back to unknown. See the
[sync receipt contract](PRODUCT_LIFECYCLE.md) for fields and failure handling.

Existing state also needs a deliberate handoff. TTL cache verifies its sealed
bundle, and `sync` automatically uses the previous staged metadata as
the diff baseline. That baseline is validated before either download or offline
build. An incompatible baseline therefore stops `sync` even with `--snapshot` or
`--force`. The CLI has no option to reset or migrate the baseline. Keep the old
state, and run `sync` with a new `state_root`.
