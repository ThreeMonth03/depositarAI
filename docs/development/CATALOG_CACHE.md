# Reuse catalog data across application releases

`stage-catalog` can reuse a completed catalog after an application, frontend or
gateway change. It retains the original catalog plan, images, build receipts
and query identities. New application images and release receipts still belong
to the current clean Git commit. For command/configuration details, use the
[product CLI reference](PRODUCT_LIFECYCLE.md); for the first deployment, start
with the [operations guide](../guide/operations.md).

## Normal development flow

Use the same private product configuration and state root:

Set `product_config` to the product settings and `catalog_snapshot` to the saved snapshot.

```bash
python3 scripts/depositarai.py --config "$product_config" stage-catalog \
  --snapshot "$catalog_snapshot"
python3 scripts/depositarai.py --config "$product_config" prepare-query
```

With identical metadata and compatible data-producing sources, preparation
selects an existing complete slot instead of creating one for the new app
commit. The writer rechecks its completion receipt with
`passes_this_invocation: 0`. The stage result reports the current
`source_revision`, original `catalog_revision` and actual `catalog_reused` flag.

The normal image, inference, release and gateway commands follow staging. Their
application source identity remains current; catalog provenance is not retagged.
Moving development to a different source checkout preserves the original
sealed Compose build-path metadata. Actual builds use the verified minimal
staged sources, and startup uses immutable images with `--no-build`; the old
checkout path is not used to build or authenticate current application code.

## Reuse unchanged text after a metadata update

`prepare-query` publishes a private, verified vector export. The next
`build-vectors` compares the exact ordered chunks for each unchanged text
under the pinned embedding profile. A verified Fess-era export is eligible
when the source evidence and current chunk boundaries agree. The completed
build reports `reused_documents` and `computed_documents`.
See [catalog build budgets and recovery](VECTOR_PASSES.md).

## Cache compatibility

Reuse requires the full metadata bundle path, manifest digest and document
count, plus compatible committed sources for:

- OpenSearch/Ollama Compose configuration, bootstrap and image builds;
- metadata generation, native writer and analyzer inputs;
- embedding model identity, chunk/vector recipe, projection, filters and ACL;
- the original private security material and rendered Compose configuration.

Compatibility checks the full bytes of every input in `backend.DATA_FILES`,
`STAGED_FILES` and `BUILD_FILES`, including the vector orchestration module.
The fixed vector profile, imported model identity and Compose inputs remain
bound. Source-boundary tests reject new unsealed external profile
dependencies. Reusing a compatible catalog still requires validating its
checkpoint and retained runtime evidence.

The sealed bundle builder and shared embedding protocol live in
`search/catalog/`. The catalog writer and runtime checks live in
`search/operations/catalog/`. API retrieval code stays outside the data recipe, so
a query change need not invalidate persisted data. Likewise,
`search/planning/predicates.py` projects the condition fields and is a recipe
input, while condition states and filters over those fields live in
`search/planning/conditions.py`, outside the recipe. Moving the data-producing
inputs changes their identity; no old-module forwarding or legacy hash allowlist
makes a prior slot compatible.

A changed data recipe creates a new slot. Missing original Git objects, dirty
current source or corrupted retained evidence is an error, not a cache hit.
Keep the original source history; the product's Git bundle includes it.

Only completed retained catalogs are selected automatically. A current commit's
partial slot can resume its own build. Automatic selection observes the slot
limit and leaves retirement to the operator.

## Catalog storage and bootstrap changes

The product configuration uses schema `2` with
`catalog_storage: "docker-volume"`. OpenSearch index data belongs to a fixed
catalog-specific Docker local volume. Its sealed identity, local driver,
labels, initialization receipt and actual mount must agree before startup or
reuse. Compose references that volume as external with `nocopy: true`; an
existing volume is not adopted by name alone.

Storage and bootstrap inputs belong to the catalog recipe. A change requires a
new catalog slot and index build. It does not itself
change the metadata builder: an intact sealed metadata bundle remains reusable
when its builder sources and manifest still pass validation. Keep its original
identity and snapshot rather than downloading the same source unnecessarily.

Old bind-based product state and runtime receipts are not migrated in place.
Prepare a private state root using the current
[configuration template](../../deploy/env/product.example.json), retain the old
state for handoff, and follow the normal preparation flow. Do not rewrite
`product.json`, catalog manifests or completion receipts, copy live index files,
or attach an old volume to make it appear to be a new completed catalog.

## When metadata generation sources change

`search.catalog.build` owns offline bundle generation. Its manifest binds the
exact builder source closure, package initializers and catalog identity policy.
The reader validates the manifest format, fixed policy and artifact integrity;
product restore independently checks the builder digest against committed source.
Changing these inputs changes the bundle and catalog recipe even if normalized
documents are identical. Prepare a new catalog slot and build its index. Compatible
exports can seed unchanged document vectors. The builder embeds the remainder.
An application-only change outside this closure can still use the normal reuse
flow described above.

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
bundle, and lifecycle sync automatically uses the previous staged metadata as
the diff baseline. That baseline is validated before either download or offline
build. An incompatible baseline therefore stops `sync` and `stage-catalog` even
with `--snapshot` or `--force`; the CLI does not provide a baseline-reset or
automatic migration option. Preserve the old state and running consumers, then
plan isolated metadata/catalog preparation and the deployment handoff. Building
a standalone bundle alone does not migrate product state or activate a release.

## Runtime checks before reuse

Reuse rechecks immutable images, original security/configuration, actual Docker
runtime and complete import/vector cleanup history. `prepare-query` and release
acceptance still scan the real index, check vectors/projection and positive and
negative permissions. A local completion receipt alone grants no live authority.

An attached release remains subject to the existing explicit client lease and
handoff rules. Reuse does not stop existing consumers, detach peers, recover
uncertain jobs or bypass storage write failures.

## Product packages and a fresh host

A package may contain current application source/images and compatible catalog
images from an earlier commit. `package.json.catalog.revision` and
`catalog-images.json.revision` record that original commit; the package's top
level revision records the application commit. Both image provenances and the
original image receipt are verified without relabelling images.

[Product restore](PRODUCT_RESTORE.md) verifies the package and restores source;
large models and `images.tar` remain in the retained package. It does not load
Docker images, install models in configured directories or establish runtime
authority. Keep the original package and reverify its assets before use.

Separately prepare the host, private product configuration, model directories
and required local images, including their runtime identity checks. Full
fresh-host installation and registry identity restore are not provided by
`restore-product`. Once those prerequisites are ready and metadata is synced
from the packaged snapshot, choose the package's original catalog revision
when preparing its fresh slot:

```bash
python3 scripts/depositarai.py --config "$product_config" prepare-index \
  --catalog-revision ORIGINAL_CATALOG_COMMIT
python3 scripts/depositarai.py --config "$product_config" build-catalog-images
python3 scripts/depositarai.py --config "$product_config" start-index
python3 scripts/depositarai.py --config "$product_config" build-vectors
python3 scripts/depositarai.py --config "$product_config" prepare-query
```

`build-catalog-images` seals the two service image identities. The
OpenSearch image also supplies the isolated volume ownership probe.
Use the [product operations guide](../guide/operations.md) for restoration
and activation of a packaged release.

## Keep development checks bounded

Use the [development guide](../guide/development.md) to select affected checks
and the [CI performance reference](CI_PERFORMANCE.md) for gate selection and
cache behavior. Real catalog/model acceptance is needed when data, models,
runtime or relevant contracts change; a cache hit does not replace it.
