# Get the model files

**For a site of your own, you need only [the reranker](#reranker) from this page,** and only if you
have [a card for it](../../docs/guide/operations/models.md#use-your-own-card-for-the-reranker). The command
[`install`](../../docs/guide/operations/install.md) gets the embedding model by itself. With
[two cards](../../docs/guide/operations/models.md#use-two-cards-in-one-machine), it also gets the
answer model. We haven't published the file for the subject check.

The page says where our four models come from, and how you put them into the folder `models` of
`storage.folder`. The commands check every file against a digest in the source code. You need no GPU
and no Ollama for them.

| Folder | Model | Source |
| --- | --- | --- |
| `api` | Subject check (`scope`), `ministral-3:ac8-r16-q4-k-m` | [Our training](https://github.com/ThreeMonth03/depositarAI-research/blob/4e61594e30fd97ab2729d91843c4d2eeb2abb915/scopeft/MODEL_CARD.md) of Ministral 3 8B |
| `api` | Answer model, `gpt-oss:20b` | [OpenAI](https://huggingface.co/openai/gpt-oss-20b) |
| `embedding` | Embedding model, `embeddinggemma-2:270m-q8-local` | [Google](https://huggingface.co/google/embeddinggemma-2), in [this text-only file](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/blob/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf) |
| `reranker` | Reranker, `llama-nemotron-rerank-1b-v2` | [NVIDIA](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443) |

**Licences.** This repository contains no weights. Each model has its own licence, which you must
follow when you use it or pass it on. [serving-manifest.json](serving-manifest.json) names them.
For the reranker, read its licence and also the terms of Llama in its model card.

<a id="scope-model-and-answer-model"></a>

## Subject check and answer model

This needs the file of the model for the subject check, which only the maintainers have.

1. Set `scope_gguf` to the absolute path of `ministral-r16-q4_k_m.gguf`. The file has
   5,198,393,184 bytes and this SHA-256:

    ```text
    d98cbb86f1f4de79201085a29dbd1ffd80d3eeb8e455dbc6d29c8a6098c01c5e
    ```

2. Choose two absolute paths. `ollama_download_root` is for the download, and
   `api_model_root` is the later folder `api`. The second one must not exist yet, and the
   folder above it must belong to you with the mode `0700`.

3. Download, copy and check:

    ```sh
    install -d -m 0700 -- "$ollama_download_root"
    python3 scripts/depositarai.py prepare-search-models fetch \
      --source "$scope_gguf" --destination "$ollama_download_root"
    python3 scripts/depositarai.py prepare-search-models copy \
      --source "$ollama_download_root" --destination "$api_model_root"
    python3 scripts/depositarai.py prepare-search-models verify --destination "$api_model_root"
    ```

`fetch` takes the answer model and the settings of both models from the registry of Ollama, by
digest and not by name, because a name such as `gpt-oss:20b` can later mean another file.

## Embedding model

1. Set `embedding_gguf` to an absolute path and download the file, about 310 MB:

    ```sh
    DOWNLOAD_MAX_SECONDS=7200 bash scripts/ci/install/install-common.sh \
      https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf \
      2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135 "$embedding_gguf"
    ```

2. Set `embedding_model_root` to the later folder `embedding`, and import the file:

    ```sh
    install -d -m 0700 -- "$embedding_model_root"
    python3 scripts/depositarai.py prepare-search-models fetch --model-set embedding \
      --source "$embedding_gguf" --destination "$embedding_model_root"
    ```

To compare this model with our own training of it, C1, use `--model-set embedding-c1` and another
folder. Give that folder to a test site as `embedding`, and set `identity.embeddingManifest` to the
digest of the C1 manifest. The search index must then be built with the same model.

## Reranker

Set `reranker_model_root` to the absolute path where the folder `reranker` belongs, for example
`/srv/depositarai/models/reranker`. This makes the folder and downloads six files, about 2.5 GB:

```bash
(
  set -euo pipefail
  install -d -m 0700 -- "$reranker_model_root"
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

## If something goes wrong

- **A download stops.** Run the same command again. `fetch` keeps the files that are complete. The
  reranker starts from the beginning. `DOWNLOAD_MAX_SECONDS` is the time for one file, and `0`
  means no limit.
- **`model_destination_directory_unsafe`:** each folder below `blobs` and `manifests` must belong to
  you, with the mode `0700`.
- **A file has the wrong size or digest.** Start again in a new folder. If it happens again, stop.
  The source has changed, or somebody has changed the file on the way.

To check a folder with Ollama files that is already on a volume, set `model_root` to it. The command
prints nothing if every file is there and intact:

```bash
(set -o pipefail
  cd "$model_root/blobs" &&
  find ../manifests -type f -exec jq -r '(.config, .layers[]).digest' {} + |
  sort -u | sed 's/^sha256:\(.*\)$/\1  sha256-\1/' |
  sha256sum --check --quiet)
```

The Pods don't check this. They become ready when Ollama lists the model, and the model for the
subject check also compares its manifest. So check the folder yourself after each copy.

[Change a model](../../docs/development/MAINTAINING.md#adopt-or-change-a-model) says which other
places name a model.
