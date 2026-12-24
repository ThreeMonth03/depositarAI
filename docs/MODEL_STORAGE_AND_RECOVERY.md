# Model storage and recovery

Keep models, the catalog, private configuration, and keys outside Git. See
[Install the site](guide/operations/install.md) for the inputs of a site and
the [catalog cache reference](development/CATALOG_CACHE.md) for catalog reuse.

## Backup policy

The k3s test site has no separate backups. If the host or storage is lost,
rebuild the service in a new environment from trusted sources. Download
speed, data volume, and certificate issuance affect the estimates below.

| Data | Recovery | Estimated time | Backup |
|---|---|---|---|
| Source code | Retrieve the reviewed deployment revision from GitHub. | Minutes | No |
| Models | Download the pinned versions and verify their digests. | Hours | No |
| Catalog and indexes | Sync from the public depositar source and rebuild metadata, indexes, and vectors. | Hours | No |
| Configuration and keys | Recreate configuration from templates, generate new keys, and reissue connection certificates. | Hours | No |
| Search sessions | Sessions last 30 minutes. Users can start a new search immediately after a loss. | Immediate | No |
| Voluntary test records | Obtain consent again for any new records. Lost records cannot be recreated. | Not applicable | Intentionally excluded. Retain records for up to seven days and delete originals and exports when consent is withdrawn. |
| Quota and challenge state | Start with empty state when rebuilding the entry point. | Minutes, as part of startup | Intentionally excluded. Old counters would make the remaining quota inaccurate. |
| Evaluation evidence and receipts | Retrieve published de-identified summaries, then rerun evaluation and acceptance to create new evidence and receipts. Lost originals cannot be recovered. | Hours to days | No |

## Rebuild from scratch

Follow [Rebuild from empty storage](guide/operations/recovery.md#rebuild-from-empty-storage).
The models come from the sources below, and passwords, keys and certificates are new.
Bootstrap uses an isolated, donor-free Job, with the entrance closed and the
refresh timer disabled. Validate the index and issue its read-only query
binding before serving. Start sessions, quotas, and challenges from empty
state. Enable the single k3s refresh schedule after verifying private and
office traffic.

## When to revisit the policy

Reassess retention and recovery before storing data that cannot be rebuilt,
such as user accounts, billing records, or human annotations. Reassess if the
source stops being available or the rebuild time exceeds acceptable downtime.
The institution's backup service is a possible future destination.

## Obtain models

The source repository ships without model weights. Follow each upstream
license and terms of use when deploying or redistributing its model. The
project's source terms do not supersede the model terms.

### Change a model

A model's name and digests stand in more than one place. Change them together,
in one pull request:

| Model | Name and digests in the code | Ollama manifest |
|---|---|---|
| Scope and planner | [model_policy.py](../src/depositarai/model_policy.py) | [models/ollama/](../deploy/models/ollama/) |
| Embedding | [catalog/embedding.py](../src/depositarai/catalog/embedding.py) | [models/ollama/](../deploy/models/ollama/) |
| Reranker | [reranker/contract.py](../src/depositarai/reranker/contract.py), and the file digests in [reranker/model.py](../src/depositarai/reranker/model.py) | – |

1. Add the model to the [serving model manifest](../deploy/models/serving-manifest.json),
   with its source, its licence and the country of its developer. The unit tests
   compare the digests with the code. They also check the countries of the model
   and of its base.
2. For the scope model, change its name and digest in the health check in
   [workloads.yaml](../deploy/k3s/chart/workloads.yaml). For the embedding, change
   the name there, and set `identity.embeddingManifest` in the values of the site.
3. A new embedding needs a new index, because old and new vectors can't be
   compared. [Build the catalog](guide/operations/install.md#build-the-catalog) again.
4. For the reranker, calibrate the
   [relevance cutoffs](API.md#result-relevance) again.
5. Compare the search quality before and after. For a model that you trained,
   follow the [rules for adopting it](../CONTRIBUTING.md#adopting-a-trained-model).

| Role | Upstream source |
|---|---|
| Scope | [Merged rank-16 QLoRA for Ministral 3 8B Instruct 2512](https://github.com/ThreeMonth03/depositarAI-research/blob/4e61594e30fd97ab2729d91843c4d2eeb2abb915/scopeft/MODEL_CARD.md) |
| Planner | [OpenAI gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b) |
| Embedding | [Google EmbeddingGemma 2](https://huggingface.co/google/embeddinggemma-2) and the [pinned text-only Q8_0 GGUF](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/blob/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf) |
| Reranker | [Pinned NVIDIA llama-nemotron-rerank-1b-v2 revision](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443) |

Read both the reranker's LICENSE and the Llama terms in the model card at the
pinned revision. Downloads and setup verify the pinned manifests, revisions,
and file digests in the source.

### Obtain Ollama model files

Import the pinned scope and embedding GGUFs from local files and download
the planner from the Ollama Registry. You can prepare all files in fresh
private directories without starting Ollama or using a GPU.

| Role | Ollama model | Predeployment checks |
|---|---|---|
| Scope | `ministral-3:ac8-r16-q4-k-m` | Import the local GGUF, then run `copy` and `verify`. |
| Planner | `gpt-oss:20b` | `fetch`, `copy`, and `verify` |
| Embedding | `embeddinggemma-2:270m-q8-local` | Import from the local GGUF. `fetch` checks every file. |

Upstream tags such as `gpt-oss:20b` can move. This checkout uses the original
manifests in `deploy/models/ollama/` and checks their SHA-256 against the
source pins. `fetch` obtains the planner blobs and the scope model's shared
template, parameters, and license layers by digest from the official Ollama
Registry. It checks every file's size and SHA-256. Downloads use HTTPS and
go only to the Registry and the Ollama blob CDN allowlisted by the tool.
Keep using the current pin if an upstream tag moves. Validate the new
model's quality before changing a pin.

Set `scope_gguf` to the absolute path of the merged
`ministral-r16-q4_k_m.gguf`. Its address is `SCOPE_WEIGHTS_URL` in
[preparation.py](../src/depositarai/operations/models/preparation.py). As long as that is
empty, the file isn't public. Use a standalone 5,198,393,184-byte file
with SHA-256 digest
`d98cbb86f1f4de79201085a29dbd1ffd80d3eeb8e455dbc6d29c8a6098c01c5e`.
`fetch` rebuilds the serving store from the pinned config and manifest
and preserves the manifest SHA-256
`2bd1edd5e3312f8f7de0bba1ab4ddf5ca60e90b8e9c5122c45f31f1f82fd252d`.
`deploy/models/ollama/ministral-3/Modelfile` records the same template, parser,
and model defaults. Product scope requests set `num_ctx=4096`.

Set `embedding_gguf` to an absolute path for the text-only GGUF, and download it:

```sh
DOWNLOAD_MAX_SECONDS=7200 bash scripts/ci/install/install-common.sh \
  https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf \
  2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135 "$embedding_gguf"
```

This compares the file with its SHA-256 digest. The file is 309,855,456 bytes.
`DOWNLOAD_MAX_SECONDS` is the time limit for one file. `0` means no limit.
Import checks the size and digest, installs the pinned config and context
parameters, and writes the same manifest at both the old and new Ollama
manifest paths.

Set `ollama_download_root`, `api_model_root`, and `embedding_model_root` to
absolute paths. `api_model_root` must be absent, and its parent must be a private directory
owned by the operator with mode `0700`. For initial setup, create the two
separate directories shown here, then run the commands in order.

```sh
install -d -m 0700 -- "$ollama_download_root" "$embedding_model_root"
python3 scripts/depositarai.py prepare-search-models fetch \
  --source "$scope_gguf" --destination "$ollama_download_root"
python3 scripts/depositarai.py prepare-search-models fetch --model-set embedding \
  --source "$embedding_gguf" \
  --destination "$embedding_model_root"
python3 scripts/depositarai.py prepare-search-models copy \
  --source "$ollama_download_root" --destination "$api_model_root"
python3 scripts/depositarai.py prepare-search-models verify --destination "$api_model_root"
```

If a download is interrupted, rerun its `fetch` in the same directory.
It skips blobs that verify successfully and downloads incomplete blobs from
the beginning. In a manually prepared cache, the operator must own every
existing directory under `blobs` and `manifests`, with mode `0700`.
`fetch` checks these permissions before writing.
For `model_destination_directory_unsafe`, check the directory permissions.
If another operation uses the cache, copy it to a new private directory,
correct the copy, and rerun `fetch`. If a file already has the wrong size or
digest, keep that directory for diagnosis and retry in a new private
directory. If the official Registry cannot supply a pinned digest or a
returned blob fails verification, stop preparation and retain the error.

`copy` copies scope and planner files into the new API cache and creates
`verified-models.json` for `verify`, which reads every file again. Use the
embedding import directory directly. Rerun its `fetch` to check it again.

To check an Ollama model folder that is already on a volume, set `model_root`
to it. The command reads every file that a model manifest names. It prints
nothing if all of them are there and intact.

```bash
(set -o pipefail
  cd "$model_root/blobs" &&
  find ../manifests -type f -exec jq -r '(.config, .layers[]).digest' {} + |
  sort -u | sed 's/^sha256:\(.*\)$/\1  sha256-\1/' |
  sha256sum --check --quiet)
```

The Ollama pods also compare the model's manifest with its pinned SHA-256
before they become ready.

To evaluate C1, import the verified C1 Q8_0 GGUF into a fresh cache directory
with mode `0700`.

```sh
python3 scripts/depositarai.py prepare-search-models fetch --model-set embedding-c1 \
  --source "$c1_gguf" --destination "$c1_embedding_root"
```

Give a test release this directory as its `embedding` model folder, and set
`identity.embeddingManifest` to the SHA-256 of the C1 manifest. See
[Write the settings and secrets](guide/operations/install.md#write-the-settings-and-secrets).
C1 and the original use the same model name, prompts,
and 768-dimensional vectors. The catalog recipe distinguishes them by
Ollama manifest SHA-256.

### Obtain the NVIDIA reranker

Set `reranker_model_root` to the absolute path of an empty directory. This downloads the six
files that the [serving model manifest](../deploy/models/serving-manifest.json) names, about
2.5 GB, and compares each with its digest:

```bash
(
  set -euo pipefail
  export DOWNLOAD_MAX_SECONDS=7200
  jq -r '.[] | select(.role == "reranker") |
    (.upstream_source | sub("/tree/"; "/resolve/")) as $folder |
    .model_files[] | "\($folder)/\(.name) \(.sha256) \(.name)"' \
    deploy/models/serving-manifest.json |
    while read -r url digest name; do
      bash scripts/ci/install/install-common.sh "$url" "$digest" "$reranker_model_root/$name"
    done
)
```

It stops at the first file that is cut off or wrong, and names it. Then run it again. It
starts from the beginning. A file gets its final name only after this check. The reranker
compares every file with the product pins too, and doesn't start if one differs.

## Storage layout

- Mount models read-only into their services and pin the manifest and blob
  digests. Use `depositarai prepare-search-models` to copy them. Check its
  `--help` and select a fresh destination.
- Keep source identities for metadata snapshots, sealed bundles, indexes
  and vectors, and operator receipts. Keep the model cache, catalog cache,
  and source checkout in separate directories.
- Store OpenSearch indexes and vectors on dedicated, local k3s persistent
  volumes with a Retain policy. Keep metadata, models, dictionaries,
  configuration, and receipts in their own private paths.
- Store actual environment files, secrets, and security configuration with
  private permissions. Keep complete environment dumps out of PRs and docs.

Budget for original and copied models, metadata, indexes, vectors, failed
candidates, and delivery bundles. Future full-content PDF or CSV indexing
will require separate estimates for source files, extracted text, and
vector growth beyond the metadata-only estimates.

## Recover indexes

For a retained compatible catalog, use
[catalog promotion recovery](guide/operations/recovery.md#finish-an-interrupted-refresh).
If no compatible index survives, use
[empty-storage bootstrap](guide/operations/install.md#build-the-catalog) on new
storage. Verify the index and vectors, known-ID query, write block, and
read-only query binding before connecting the API.

Use the [site recovery procedure](guide/operations/recovery.md) for the
private handoff record, Helm rollback and checks before reopening traffic.
