# depositar AI

Conversational search for public datasets in the depositar catalog.

[![CI](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml)

## Screenshots

The screenshots show the Traditional Chinese interface, which is the default.
There is an English one too.

![Home page with the dataset search box and example searches](docs/assets/readme/home.png)

![Results for a search about historical maps and old photos of Tainan, with an AI summary, filters and a cited dataset card](docs/assets/readme/results.png)

## Features

- Describe a research topic in natural language to find datasets in the depositar catalog.
- Refine the coverage period, resource formats, or area with follow-up messages.
- Read an AI overview grounded in the displayed dataset cards, with links to its sources.
- Filter by area using a city or county, a rectangle on the map, or coordinates.
- Use the interface in Traditional Chinese (zh-TW, the default) or English (`?lang=en`).
- Browser verification and search quotas protect the service from abuse.

## Look at it in five minutes

You can open the website on your own machine with example data. It needs no
model, GPU, Docker or Kubernetes, only Linux on x86-64, Git,
[Node.js 24](https://nodejs.org/en/download) and
[uv](https://docs.astral.sh/uv/getting-started/installation/), which also gets
the right Python.

```sh
git clone https://github.com/ThreeMonth03/depositarAI.git
cd depositarAI
bash scripts/ci/install/install-npm.sh web
npm --prefix web run build
uv run --project dependencies --only-group checkout npm --prefix web run dev
```

Open the address after `Listening on` and search for `找河川水質資料` (river water
quality). For English, add `?lang=en` to the address and search for `river water
quality monitoring`. The datasets are invented and there are only a few, so this shows how the pages work, not how well the
search finds data. Ctrl+C stops it.

## How it works

```mermaid
flowchart LR
    Browser["Browser · React website"] --> Edge["Public edge · Anubis + APISIX"]
    Edge --> Web["Nginx website gateway + Django BFF"]
    Web --> API["Conversation API"]
    API --> Lexical["OpenSearch · lexical retrieval"]
    API --> Vector["OpenSearch · vector retrieval"]
    Lexical --> RRF["Reciprocal rank fusion"]
    Vector --> RRF
    RRF --> Rank["Reranker"]
    Rank --> Cards["Dataset cards"]
    Cards --> Web
    Cards --> Overview["Local LLM · checked AI overview"]
    Overview --> Web
    Depositar["depositar metadata"] --> Refresh["Catalog refresh"]
    Refresh --> Lexical
    Refresh --> Vector
```

## Models

| Role | Pinned model | Upstream licence or terms |
| --- | --- | --- |
| Scope classification | Fine-tuned Ministral 3 8B Instruct 2512 (`ministral-3:ac8-r16-q4-k-m`) | [Apache 2.0 base and serving model card](https://github.com/ThreeMonth03/depositarAI-research/blob/4e61594e30fd97ab2729d91843c4d2eeb2abb915/scopeft/MODEL_CARD.md) |
| Conversation planning and AI overview | OpenAI gpt-oss-20b (`gpt-oss:20b`) | [Apache 2.0](https://huggingface.co/openai/gpt-oss-20b/blob/main/LICENSE) |
| Text embeddings | Google EmbeddingGemma 2, text-only 270M Q8_0 (`embeddinggemma-2:270m-q8-local`) | [Apache 2.0 in the model card](https://huggingface.co/google/embeddinggemma-2) |
| Reranking | NVIDIA `llama-nemotron-rerank-1b-v2` (`828765652b05`) | [OpenMDW 1.1](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/blob/828765652b05bd439c9789d2a6d093db1caa1443/LICENSE), [model card and Llama terms](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/blob/828765652b05bd439c9789d2a6d093db1caa1443/README.md#licenseterms-of-use) |

Model weights are not included. Follow
[model storage and recovery](docs/MODEL_STORAGE_AND_RECOVERY.md) to obtain
and verify the pinned files before deployment.

## What the whole product needs

The [Helm chart](deploy/k3s/chart/workloads.yaml) runs everything on one Linux
x86-64 machine with k3s and NVIDIA GPUs:

| Part | Amount |
| --- | --- |
| GPUs | 4 cards: one for the scope model, two for planning and the overview, one for the reranker |
| GPU memory | The model files take 5.2 GB, 13.8 GB (shared by two cards) and 2.5 GB. In a test with eight people at once, no card used more than 6,881 MiB. |
| CPU | About 10.5 cores reserved, up to 43 when all models are busy |
| Memory | 72 GiB |
| Room for updates | 2.5 more cores and 2 GiB, because the nightly refresh and a release start a second copy of the API before they stop the old one |
| Disk | 32 GiB for the search index, 1 GiB for the two Redis stores, 22 GB for the models and about 12 GB for the images |

We don't know yet how small a card can be, or whether fewer cards are enough. We
also haven't measured the disk space for the earlier catalogs that the nightly
refresh keeps. [Install the site](docs/guide/operations/install.md) has the steps.

It is made for the depositar catalog, which runs on CKAN, open-source software for
data catalogs. [#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239) is about using it
with other CKAN sites.

## Status

depositar AI runs on a private test deployment. Public access has yet to open.

## Documentation

| Topic | Handbook | Reference |
| --- | --- | --- |
| Use depositar AI | [Get started](docs/guide/index.md), [search guide](docs/guide/using-search.md) | [Documentation index](docs/README.md) |
| Deploy and operate on premises with k3s and Helm | [Operations guide](docs/guide/operations.md), [installation](docs/guide/operations/install.md), [alarms](docs/guide/operations/alarms.md), [recovery](docs/guide/operations/recovery.md), [certificates](docs/guide/operations/certificates.md) | [Deployment assets](deploy/README.md), [model storage and recovery](docs/MODEL_STORAGE_AND_RECOVERY.md) |
| Understand the system | [Architecture](docs/guide/architecture.md) ([中文](docs/guide/architecture.zh-TW.md)), [reading the code](docs/guide/reading-the-code.md) ([中文](docs/guide/reading-the-code.zh-TW.md)) | [Conversation API](docs/API.md), [technical reference](docs/REFERENCE.md) |
| Develop and contribute | [Development guide](docs/guide/development.md), [preview the handbook](docs/guide/development.md#preview-handbook) | [Contributing](CONTRIBUTING.md), [style guide](STYLE.md), [search source map](src/depositarai/README.md) |

The operations guide mixes English and Chinese. Some reference pages are only in
Chinese, and the [technical reference](docs/REFERENCE.md) marks them.

## Data source and disclaimer

depositar AI uses public metadata from [depositar](https://data.depositar.io).
It is an independent search interface with no official affiliation or
endorsement. The original dataset pages provide each dataset's terms of use.

The active catalog contains dataset metadata and may include selected CSV
column names and bounded PDF text excerpts prepared offline. Dataset cards
identify the source files. Use the original resources to query rows or
calculate from the data. The [search guide](docs/guide/using-search.md)
describes search scope and temporary conversation state.

## Licence

There is no licence yet. Whether and how others may use the code is still open.
Until then, you can read it here, but you have no general permission to copy,
change or distribute it.
