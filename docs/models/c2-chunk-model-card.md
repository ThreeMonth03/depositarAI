# C2-chunk model card

C2-chunk is a non-default text retrieval candidate based on Google
EmbeddingGemma 2. It produces 768-dimensional normalized embeddings
for Taiwanese catalog search. The serving artifact is a text-only
271M-parameter Q8_0 GGUF. The Google base is Apache-2.0. The serving
manifest records the derived artifact's license as unverified.
[Google base model](https://huggingface.co/google/embeddinggemma-2) ·
[Research #19](https://github.com/ThreeMonth03/depositarAI-research/issues/19) ·
[Research PR #20](https://github.com/ThreeMonth03/depositarAI-research/pull/20)

## Training and export

Research trained on the public pairs described in the
[data card](c2-chunk-data-card.md). C2-chunk used serving-style chunks
with a 384-token document cap and a 48-token query cap. The matched
C1-refit arm used whole-document prefixes capped at 192 tokens. Both
used the two-epoch Phase 2b schedule with FP32 AdamW, peak learning
rate 0.00002, weight decay 0.01, 5% warmup with linear decay, batch
size 64, microbatch size 4 and seed 499. The contrastive objective
masked alternate chunks of a known positive document. Research selected
the epoch-one checkpoint.
[Measurement source](https://github.com/ThreeMonth03/depositarAI-research/commit/8c24cad65d6c858216eb13aaa176a1eb992898fb)

| Research fit | Wall time (min) | Peak reserved (GiB) | Peak allocated (GiB) |
| --- | ---: | ---: | ---: |
| C2-chunk | 45.82 | 8.54 | 7.76 |
| C1-refit | 32.76 | 6.48 | 5.91 |

The PyTorch checkpoint is a single safetensors file with SHA-256
`d6fb52fc613a4ebf4f296f37ddb85bc59ceef651fb39437d42e2d7a8afdf2759`.
The research model SHA-256,
`92c88622c1c36e8405cacd5fa7f95f70a42de1e860e335405317f41ca64fc856`,
hashes the bytes of the single research GGUF. A fresh export reproduced
that digest using `convert_hf_to_gguf.py` at b13033, the research wrapper
that retains the BF16 per-layer projection, and `llama-quantize` at
b12532. The incumbent GGUF does not record a converter version.
[Research export wrapper](https://github.com/ThreeMonth03/depositarAI-research/blob/8c24cad65d6c858216eb13aaa176a1eb992898fb/embedding/export.py) ·
[Converter b13033](https://github.com/ggml-org/llama.cpp/releases/tag/b13033) ·
[Quantizer b12532](https://github.com/ggml-org/llama.cpp/releases/tag/b12532)

The serving copy retains every tensor byte from the research GGUF. Its
413 tensor names, shapes and types, inference metadata and tokenizer
metadata match the incumbent. The model name and text-only tags describe
C2-chunk. Its file SHA-256 is
`ef367a92a95529789b823cf4a4b60ea15ff59dcf702039f9ebd463effbd7e0cb`
and its size is 309,855,200 bytes.
[Serving manifest](../../deploy/models/serving-manifest.json)

Use the same query prefix `task: search result | query: ` and document
template `title: {title} | text: {content}` as the incumbent. The
candidate uses the existing Ollama model name
`embeddinggemma-2:270m-q8-local` with a separately pinned Ollama manifest
and model tree. The catalog recipe includes the manifest digest. The
model preparation helper selects it explicitly with
`--model-set embedding-c2-chunk` and a fresh private staging directory.

## Research development results

Research ran four Q8_0 arms on 24,388 catalog chunks and 109 development
turns. It ranked datasets by their highest chunk cosine. Scores are
percentages and deltas are percentage points. Paired 95% percentile
intervals use 10,000 turn resamples with seed 499. Query p50 measures
warm single-query CPU latency with pretokenized input.
[Research #19 aggregate results](https://github.com/ThreeMonth03/depositarAI-research/blob/b0ce91cd39f63582d44f4105a6f25b8e3b952132/reports/embedding-c2-chunk.md#development-comparison)

| Metric | Turns | Base | Archived C1 | C1-refit | C2-chunk |
| --- | --- | --- | --- | --- | --- |
| nDCG@10 | 103 | 75.71 | 81.71 | 81.76 | 82.98 |
| Anchor@1 | 91 | 71.43 | 75.82 | 76.92 | 78.02 |
| Anchor@10 | 91 | 90.11 | 93.41 | 92.31 | 93.41 |
| Recall@20 | 103 | 88.02 | 92.03 | 93.33 | 93.17 |
| Recall@50 | 103 | 93.11 | 95.04 | 96.07 | 95.74 |
| Warm query p50 (ms) | 109 | 82.8 | 80.8 | 80.3 | 89.8 |
| Unjudged top-ten pairs | 109 | 2 | 7 | 63 | 70 |

The four arms retrieved 102 distinct unjudged turn–document pairs in their combined top tens.

| Metric | C2-chunk − C1-refit | C2-chunk − Base | C2-chunk − Archived C1 |
| --- | --- | --- | --- |
| nDCG@10 | +1.22 [+0.09, +2.66] | +7.27 [+2.63, +12.06] | +1.27 [-0.92, +3.47] |
| Anchor@1 | +1.10 [+0.00, +3.30] | +6.59 [-2.20, +15.38] | +2.20 [-2.20, +6.59] |
| Anchor@10 | +1.10 [+0.00, +3.30] | +3.30 [-1.10, +8.79] | +0.00 [-3.30, +3.30] |
| Recall@20 | -0.16 [-0.49, +0.00] | +5.15 [+1.97, +8.99] | +1.14 [-0.43, +3.56] |
| Recall@50 | -0.32 [-0.97, +0.00] | +2.64 [+0.21, +5.83] | +0.70 [-0.86, +2.97] |

| Metric | C1-refit − Base | C1-refit − Archived C1 | Archived C1 − Base |
| --- | --- | --- | --- |
| nDCG@10 | +6.05 [+1.48, +10.82] | +0.05 [-2.47, +2.50] | +6.00 [+1.69, +10.59] |
| Anchor@1 | +5.49 [-3.30, +14.29] | +1.10 [-3.30, +5.49] | +4.40 [-4.40, +13.19] |
| Anchor@10 | +2.20 [-3.30, +7.69] | -1.10 [-5.49, +2.20] | +3.30 [+0.00, +7.69] |
| Recall@20 | +5.31 [+2.11, +9.15] | +1.30 [-0.16, +3.72] | +4.01 [+1.27, +7.23] |
| Recall@50 | +2.96 [+0.46, +6.20] | +1.03 [+0.00, +3.03] | +1.93 [-1.54, +5.60] |

Product #698 later adjudicated the remaining 70 C2-chunk and 2 incumbent
top-ten pairs in the merged development reference. The reported dev
nDCG@10 comparison held after adjudication. These are vector-stage
measurements. End-to-end adoption depends on the product's hybrid and
reranked replay and its held-out assessment.
[Product #698](https://github.com/ThreeMonth03/depositarAI/issues/698)

## CPU embedding parity

The sample uses 100 distinct titles and 100 distinct first sentences from
the title and description fields of Taiwan's public catalog CSV.
Whitespace was collapsed. Eligible description sentences had 12 to 512
characters. Within each group, strings were ranked by SHA-256 of the
UTF-8 text with the prefix `c2pin698/title/` or `c2pin698/description/`,
and the first 100 were selected. The frozen CSV has SHA-256
`e2c34b4872f0021bc2731c9ab549c4009d78e9e7326d36bad0d61b3f2c13f873`.
[Public catalog export](https://data.gov.tw/datasets/export/csv)

Each text was embedded once with each product prompt. The document
prompt included the source title. PyTorch ran the checkpoint's
SentenceTransformers transformer, mean pooling and normalization on
CPU in FP32, with the pinned Hugging Face text tokenizer adding BOS
and EOS. llama.cpp b12532 ran the two GGUFs on CPU from raw text.
The incumbent FP32 reference was Google EmbeddingGemma 2 at
`f9972ac22e696a105c482202646979e33e4b5a1e`.
[Incumbent reference checkpoint](https://huggingface.co/google/embeddinggemma-2/tree/f9972ac22e696a105c482202646979e33e4b5a1e)

All 400 raw prompts per model produced the same token IDs in the two
runners. The table reports paired cosine similarity. The target is a
minimum of 0.99.

| Model | Prompt | Pairs | Min | p1 | Mean |
| --- | --- | ---: | ---: | ---: | ---: |
| C2-chunk | Both | 400 | 0.998779 | 0.999298 | 0.999649 |
| C2-chunk | Query | 200 | 0.999282 | 0.999422 | 0.999664 |
| C2-chunk | Document | 200 | 0.998779 | 0.999274 | 0.999634 |
| Incumbent A | Both | 400 | 0.999091 | 0.999635 | 0.999841 |
| Incumbent A | Query | 200 | 0.999636 | 0.999700 | 0.999855 |
| Incumbent A | Document | 200 | 0.999091 | 0.999534 | 0.999827 |

The minimum passed for both GGUFs. These measurements cover CPU
embedding parity. Product index mapping and the query path remain part
of AC-3.
