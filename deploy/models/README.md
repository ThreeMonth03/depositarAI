# Get the model files

**For a site of your own, you need only [the reranker](#reranker) from this page,** and only if it
runs on [your own card](../../docs/guide/operations/models.md#use-your-own-card-for-the-reranker) or
[the CPU](../../docs/guide/operations/models.md#the-reranker-on-the-cpu). The command
[`install`](../../docs/guide/operations/install.md) gets the embedding model by itself. With
[two cards](../../docs/guide/operations/models.md#use-two-cards-in-one-machine), it also gets the
answer model. With one card, it can get
[the model for the subject check](../../docs/guide/operations/models.md#use-our-model-for-the-subject-check)
or [the one for the questions](../../docs/guide/operations/models.md#let-a-small-model-read-the-questions).
If AI should look for missing entries at night, get [one more model](#model-for-missing-entries).

The page says where our models come from, and how you put them into the folder `models` of
`storage.folder`. The commands check every file against a digest in the source code. You need no GPU
and no Ollama for them.

| Folder | Model | Source |
| --- | --- | --- |
| `api` | Subject check (`scope`), `ministral-3:ac8-r16-q4-k-m` | [Our training](https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b) of Ministral 3 8B |
| `api` | Answer model, `gpt-oss:20b` | [OpenAI](https://huggingface.co/openai/gpt-oss-20b) |
| `api` | Question model, `bolt-e4b:question-v1-q4-k-m` | [Our training](#question-model) of [Nemotron 3.5 Bolt E4B](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-BF16) by NVIDIA |
| `api` | Model for missing entries, `gemma4:26b-a4b-it-qat` | [Google](https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf) |
| `embedding` | Embedding model, `embeddinggemma-2:270m-q8-local` | [Google](https://huggingface.co/google/embeddinggemma-2), in [this text-only file](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/blob/6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf) |
| `reranker` | Reranker, `llama-nemotron-rerank-1b-v2` | [NVIDIA](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443) |

**Licences.** This repository contains no weights. Each model has its own licence, which you must
follow when you use it or pass it on. [What the licences
ask](../../docs/guide/operations/models.md#what-the-licences-ask) says what that is.

<a id="scope-model-and-answer-model"></a>

## Subject check and answer model

1. Set `scope_gguf` to an absolute path, and download the file of the model for the subject check
   from [its page](https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b).
   It has 5,198,393,184 bytes:

    ```sh
    DOWNLOAD_MAX_SECONDS=7200 bash scripts/ci/install/install-common.sh \
      https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b/resolve/v1/depositarai-request-filter-ministral-3-8b-Q4_K_M.gguf \
      d98cbb86f1f4de79201085a29dbd1ffd80d3eeb8e455dbc6d29c8a6098c01c5e "$scope_gguf"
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

## Model for missing entries

At night, the model Gemma 4 26B can [look for the missing entries of
descriptions](../../docs/guide/operations/nightly-refresh.md#let-ai-look-for-missing-entries). Its
files go beside those of the answer model, and take 14.4 GB more.

1. Set `api_model_root` to the absolute path of the folder `api`, for example
   `/srv/depositarai/models/api`. It must already have the answer model.

2. This downloads the model and puts its three small files beside it:

    ```bash
    (
      set -euo pipefail
      umask 077
      model=gemma4/26b-a4b-it-qat
      page=https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf
      file=d1c082be9cf3c8a514acf63b8761f4b41935842e/gemma-4-26B_q4_0-it.gguf
      weights=3eca3b8f6d7baf218a7dd6bba5fb59a56ee25fe2d567b6f5f589b4f697eca51d
      config=e76e3cf8f109c01fd5a4a9a9ac776ef6b1b4a7db20b4509964e2a3bbbd944862
      template=b507b9c2f6ca642bffcd06665ea7c91f235fd32daeefdf875a0f938db05fb315
      DOWNLOAD_MAX_SECONDS=7200 bash scripts/ci/install/install-common.sh \
        "$page/resolve/$file" "$weights" "$api_model_root/blobs/sha256-$weights"
      cp "deploy/models/ollama/$model.config.json" "$api_model_root/blobs/sha256-$config"
      printf '{{ .Prompt }}' >"$api_model_root/blobs/sha256-$template"
      manifest=$api_model_root/manifests/registry.ollama.ai/library/$model
      mkdir -p "${manifest%/*}"
      cp "deploy/models/ollama/$model.json" "$manifest"
    )
    ```

3. [Check the whole folder](#if-something-goes-wrong), and restart Ollama, so that it finds the new
   model:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" delete pod \
      --selector app.kubernetes.io/component=answer-model
    ```

`prepare-search-models verify` accepts only the two models from above in this folder, so check it
before you add this one or the question model.

## Question model

[`install`](../../docs/guide/operations/models.md#let-a-small-model-read-the-questions) gets this
model by itself. If you use `make release`, put it into the folder `api` first, 6.2 GB. Do steps 1
and 2 [from above](#model-for-missing-entries) with these lines instead of those with the same names:

```bash
model=bolt-e4b/question-v1-q4-k-m
page=https://huggingface.co/threemonth03/depositarai-question-reader-nemotron-3.5-bolt-e4b
file=b156517304cf88b35fd245d953468554120d0dbb/depositarai-question-reader-nemotron-3.5-bolt-e4b-Q4_K_M.gguf
weights=1efd259690589bb2ec0c90e7916d624698ec5f04dfd1e8b39d8385c34e88619f
config=eebfca9875e0e7d84a0dfc1b104bba3cafb65ab6ceb9539c1c972b7aa5723b32
```

[Check the whole folder](#if-something-goes-wrong) before you change the setting.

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

### Use r07 instead

[r07](../../docs/models/r07-model-card.md) is this model after our own training. **Our own site
doesn't use it.** Alone, r07 found datasets better in our test, but not with questions in English.
Together with the search by words and the reranker, it was slightly worse on depositar, perhaps by
chance: two of 75 known datasets fell out of the first ten.

So before you choose it, [compare both
models](../../docs/development/OUR_SITE.md#compare-two-embedding-models) with questions about your
own datasets. The settings of the site name the model:

```yaml
identity: {embeddingManifest: 4069ae9b7c907a15b61f04f33491804583c546d81fd829720114b02ae2a2ad20}
```

The file is on [the page of the
model](https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2). Download it
instead of the one in step 1 above:

```sh
DOWNLOAD_MAX_SECONDS=7200 bash scripts/ci/install/install-common.sh \
  https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2/resolve/v1/Llama-depositarai-dataset-search-embeddinggemma-2-Q8_0.gguf \
  2751717b7c04c22bc7f67c16aaec05388d71aa3b43f08398e8cf5cb9755c9d6f "$embedding_gguf"
```

**For a new site,** do step 2 from above with this file and `--model-set embedding-r07`. Add the line
to `site.yaml`, and start `install`.

**A site that already runs** has an index with the vectors of the other model. It must be made anew,
and nobody can search until that has ended, often for hours. Put the model there first:

1. Do step 2 with the file of r07, `--model-set embedding-r07` and the new folder `embedding-r07`
   beside `embedding`.
2. Exchange the folders. The site runs on with the old model until its program restarts:

    ```sh
    cd /srv/depositarai/models &&
    mv embedding embedding-before && mv embedding-r07 embedding
    ```

3. Add the line to `site.yaml`, and start `install --check`. It stops if the folder has another
   model than the settings.
4. [Make the catalog
   anew](../../docs/guide/operations/update-the-site.md#make-the-catalog-anew).

To go back, exchange the folders again, delete the line, and do step 4 again. If you use `make
release` and not `install`, no program looks into the folder. A release only stops with
`catalog_embedding_mismatch` if the index has the vectors of the other model.

## Reranker

This downloads six files, about 2.5 GB. If your site has another folder than `/srv/depositarai`,
change the first line. Only your account can read the files afterwards, as `install` wants it:

```bash
reranker_model_root=/srv/depositarai/models/reranker
(
  set -euo pipefail
  umask 077
  install -d -m 0700 "${reranker_model_root%/*}" "$reranker_model_root"
  cd ~/depositarAI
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

The Pods don't check this. They become ready when Ollama lists the model. Those of the models that
we trained also compare its manifest. So check the folder yourself after each copy.

[Change a model](../../docs/development/MAINTAINING.md#adopt-or-change-a-model) says which other
places name a model.
