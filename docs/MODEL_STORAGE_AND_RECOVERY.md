# Model storage and recovery

Keep models, the catalog, private configuration, and keys outside Git. See the
[product CLI](development/PRODUCT_LIFECYCLE.md) and
[catalog cache reference](development/CATALOG_CACHE.md) for routine setup and
catalog reuse.

## Backup policy

The test site has no separate backups. If the host or storage is lost,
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

Use the same reviewed source revision and fresh private state throughout.

1. Prepare the host, Docker, compute, and storage. Follow the
   [deployment prerequisites](guide/operations.md#%E5%85%88%E6%BA%96%E5%82%99%E4%B8%BB%E6%A9%9F%E8%88%87%E8%A8%AD%E5%AE%9A).
2. [Clone the repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository)
   and select the reviewed deployment revision.
3. Write the product configuration and prepare site keys and connection
   certificates using the [configuration template](guide/operations.md#%E5%85%88%E6%BA%96%E5%82%99%E4%B8%BB%E6%A9%9F%E8%88%87%E8%A8%AD%E5%AE%9A).
   If you use a public entry, [issue its certificates](guide/operations.md#first-native-public-entry).
   For an office entry, follow [VM edge HTTPS](guide/operations.md#office-edge-tls)
   to prepare both VM and origin certificates.
4. [Build the application images](development/PRODUCT_LIFECYCLE.md#%E6%87%89%E7%94%A8%E6%98%A0%E5%83%8Fkey-%E8%88%87%E6%8E%A8%E8%AB%96).
5. [Download the pinned models](#obtain-models) and prepare their directories.
6. [Sync the catalog](guide/operations.md#first-catalog-sync), build it, and
   run `doctor --deep` to check the new environment and models.
7. During the scheduled window, [activate the services in stages](guide/operations.md#first-private-activation).
   Start inference, the release, and the gateway, and prepare catalog query
   permissions before starting the release. If needed, [activate a fresh public
   entry](guide/operations.md#first-native-public-entry).
8. Follow [connection and trial](guide/operations.md#%E9%80%A3%E7%B7%9A%E8%88%87%E8%A9%A6%E7%94%A8) to verify a
   live search, a follow-up, and a reset. If you use a public entry, also
   [verify HTTPS and quotas](guide/operations.md#first-native-public-entry).
9. Restore the daily refresh. [Install the schedule](development/DATA_FRESHNESS.md#%E5%AE%89%E8%A3%9D%E8%88%87%E5%81%9C%E7%94%A8)
   and [verify it](development/DATA_FRESHNESS.md#%E9%A9%97%E8%AD%89%E6%8E%92%E7%A8%8B).

## When to revisit the policy

Reassess retention and recovery before storing data that cannot be rebuilt,
such as user accounts, billing records, or human annotations. Reassess if the
source stops being available or the rebuild time exceeds acceptable downtime.
The institution's backup service is a possible future destination.

## Obtain models

The source repository ships without model weights. Follow each upstream
license and terms of use when deploying or redistributing its model. The
project's source terms do not supersede the model terms.

Update the [serving model manifest](../deploy/models/serving-manifest.json)
when changing a serving model or its pins. The unit suite compares the
recorded Ollama manifest digests and reranker file digests with the product
pins. It checks developer countries for both the serving model and its base.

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
| Scope | `ministral-3:ac8-r16-q4-k-m` | Import the local GGUF, then run `copy` and `doctor --deep`. |
| Planner | `gpt-oss:20b` | `fetch`, `copy`, and `doctor --deep` |
| Embedding | `embeddinggemma-2:270m-q8-local` | Import from the local GGUF and run `doctor --deep`. |

Upstream tags such as `gpt-oss:20b` can move. This checkout uses the original
manifests in `deploy/models/ollama/` and checks their SHA-256 against the
source pins. `fetch` obtains the planner blobs and the scope model's shared
template, parameters, and license layers by digest from the official Ollama
Registry. It checks every file's size and SHA-256. Downloads use HTTPS and
go only to the Registry and the Ollama blob CDN allowlisted by the tool.
Keep using the current pin if an upstream tag moves. Validate the new
model's quality before changing a pin.

Set `scope_gguf` to the absolute path of the merged
`ministral-r16-q4_k_m.gguf`. Use a standalone 5,198,393,184-byte file
with SHA-256 digest
`d98cbb86f1f4de79201085a29dbd1ffd80d3eeb8e455dbc6d29c8a6098c01c5e`.
`fetch` rebuilds the AC-8 serving store from the pinned config and manifest
and preserves the manifest SHA-256
`2bd1edd5e3312f8f7de0bba1ab4ddf5ca60e90b8e9c5122c45f31f1f82fd252d`.
`deploy/models/ollama/ministral-3/Modelfile` records the same template, parser,
and model defaults. Product scope requests set `num_ctx=4096`.

Set `embedding_gguf` to the absolute path of the cached text-only GGUF. The
file is 309,855,456 bytes and has SHA-256 digest
`2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135`.
Import checks the size and digest, installs the pinned config and context
parameters, and writes the same manifest at both the old and new Ollama
manifest paths.

Set `ollama_download_root`, `api_model_root`, and `embedding_model_root` to
absolute paths. The latter two must match the product configuration.
`api_model_root` must be absent, and its parent must be a private directory
owned by the operator with mode `0700`. For initial setup, create the two
separate directories shown here, then run the commands in order.

```sh
install -d -m 0700 -- "$ollama_download_root" "$embedding_model_root"
python3 -m scripts.prepare_search_models fetch \
  --source "$scope_gguf" --destination "$ollama_download_root"
python3 -m scripts.prepare_search_models fetch --model-set embedding \
  --source "$embedding_gguf" \
  --destination "$embedding_model_root"
python3 -m scripts.prepare_search_models copy \
  --source "$ollama_download_root" --destination "$api_model_root"
python3 -m scripts.prepare_search_models verify --destination "$api_model_root"
```

If a download is interrupted, rerun its `fetch` in the same directory.
It skips blobs that verify successfully and downloads incomplete blobs from
the beginning. In a manually prepared cache, the operator must own every
existing directory under `blobs` and `manifests`, with mode `0700`.
`fetch` checks these permissions before writing, even if `doctor` passed.
For `model_destination_directory_unsafe`, check the directory permissions.
If another operation uses the cache, copy it to a new private directory,
correct the copy, and rerun `fetch`. If a file already has the wrong size or
digest, keep that directory for diagnosis and retry in a new private
directory. If the official Registry cannot supply a pinned digest or a
returned blob fails verification, stop preparation and retain the error.

`copy` copies scope and planner files into the new API cache and creates
`verified-models.json` for `verify`. Use the embedding import directory
directly. After preparing the reranker below, run
`python3 scripts/depositarai.py --config "$product_config" doctor --deep`
to check all three model directories in the product configuration.

To evaluate C1, import the verified C1 Q8_0 GGUF into a fresh cache directory
with mode `0700`.

```sh
python3 -m scripts.prepare_search_models fetch --model-set embedding-c1 \
  --source "$c1_gguf" --destination "$c1_embedding_root"
```

Point `embedding_model_root` in the source configuration to this directory,
then run `sync-model-cache` using the
[model volume preparation steps](guide/operations.md#local-model-volume).
Use `model_digests` and `model_volume` from the receipt to write a separate
target configuration. C1 and the original use the same model name, prompts,
and 768-dimensional vectors. The catalog recipe distinguishes them by
Ollama manifest SHA-256.

### Obtain the NVIDIA reranker

Download `config.json`, `llama_bidirectional_model.py`, `model.safetensors`,
`special_tokens_map.json`, `tokenizer.json`, and `tokenizer_config.json`
from the pinned Hugging Face revision in the table. Place them in a fresh
`reranker_model_root` under their original filenames. Check the files against
the upstream revision and run `doctor --deep` to check the product pin.
`model.safetensors` is 2,471,649,792 bytes and has SHA-256 digest
`7d60ff24db62fe6a639c4c6f4aeac3a3b32ed20939ab72a0be4b019c2219e5e0`.
If a resumed download has the wrong digest, set it aside and download the
complete file again, even if its size is correct.

## Storage layout

- Mount models read-only into their services and pin the manifest and blob
  digests. Use `scripts/prepare_search_models.py` to copy them. Check its
  `--help` and select a fresh destination.
- Keep source identities for metadata snapshots, sealed bundles, indexes
  and vectors, and operator receipts. Keep the model cache, catalog cache,
  and source checkout in separate directories.
- Store OpenSearch indexes and vectors in a dedicated Docker local volume
  for the catalog, outside `state_root`. Keep metadata, models, dictionaries,
  configuration, and receipts in their own private paths.
- Store actual environment files, secrets, and security configuration with
  private permissions. Keep complete environment dumps out of PRs and docs.

Budget for original and copied models, metadata, indexes, vectors, failed
candidates, and delivery bundles. Future full-content PDF or CSV indexing
will require separate estimates for source files, extracted text, and
vector growth beyond the metadata-only estimates.

## Recover indexes

If indexes are lost, rebuild them in a new catalog volume using the steps
above. Before connecting a release, [verify the inventory, indexed
documents, and vectors](development/PRODUCT_LIFECYCLE.md#metadata-%E8%88%87%E5%80%99%E9%81%B8%E7%B4%A2%E5%BC%95),
then [verify the index projection and read-only
permissions](development/PRODUCT_LIFECYCLE.md#%E6%87%89%E7%94%A8%E6%98%A0%E5%83%8Fkey-%E8%88%87%E6%8E%A8%E8%AB%96).

`package-product` exports source, metadata, models, and image assets.
`restore-product` verifies the assets and restores the source. See
[product restore](development/PRODUCT_RESTORE.md) for the handoff scope.
Rebuild indexes, configuration, and certificates using the steps above.
Use the product CLI to update and switch releases. Keep the original
manifest, failure records, and active data for verification.
