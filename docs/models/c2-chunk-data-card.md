# C2-chunk data card

C2-chunk uses the screened public B-v4 retrieval pairs from Arm B. Its
training inputs are public catalog metadata or public retrieval corpora.
The source ledger pins the snapshots, fields and terms for each source.
[Research #19](https://github.com/ThreeMonth03/depositarAI-research/issues/19) ·
[Research PR #20](https://github.com/ThreeMonth03/depositarAI-research/pull/20) ·
[Source and license ledger](https://github.com/ThreeMonth03/depositarAI-research/blob/8c24cad65d6c858216eb13aaa176a1eb992898fb/embedding/arm_b.toml)

| Public source | Training material |
| --- | --- |
| Taiwan Open Government Data | Catalog metadata and field-paired queries |
| US Data.gov | Catalog metadata and field-paired queries |
| Japan e-Gov | Central government catalog metadata and field-paired queries |
| data.europa.eu | Catalog metadata and field-paired queries |
| Malaysia data.gov.my | Catalog metadata and field-paired queries |
| DRCD | Chinese reading-comprehension pairs derived from Wikipedia |
| Mr. TyDi | Multilingual retrieval pairs and public Wikipedia passages |
| Wikidata | Labels paired across languages for the same entity |
| iTaigi | Public Taiwanese-language labels |
| Taiwan Indigenous Peoples dataset | Public official-name and metadata pairs |

Arm B excluded NTCIR-15 and JQaRA before the B-v4 recipe. Public
access and source permissions are recorded per source in the ledger.
[Arm B preparation report](https://github.com/ThreeMonth03/depositarAI-research/blob/8c24cad65d6c858216eb13aaa176a1eb992898fb/reports/phase-1-arm-b.md)

The C2-chunk preparation kept the B-v4 positive and mined negative
document assignments. For each document it selected the serving chunk
with the most distinct normalized query-character trigrams visible at
384 tokens, including title, template and special tokens. Short queries
used the whole normalized query. Ties used the first chunk in serving
order. Before screening, 27 positives and 2 negatives selected a later
chunk. The tokenizer truncated 659 of 9,692 chunk occurrences.

The development overlap check found zero prepared pairs matching its
140 queries. The coordinator reported zero held-out drops and excluded
100 probe near-duplicate query rows, removing their attached positive
and negative pairs in both matched arms.
[Research aggregate report](https://github.com/ThreeMonth03/depositarAI-research/blob/b0ce91cd39f63582d44f4105a6f25b8e3b952132/reports/embedding-c2-chunk.md)

| Unit | Before coordinator screening | Removed | Retained |
| --- | ---: | ---: | ---: |
| Query rows | 8,150 | 100 | 8,050 |
| Positive pairs | 9,030 | 111 | 8,919 |
| Explicit negatives | 662 | 9 | 653 |

The frozen development judgments and the sealed evaluation data are
kept separate from the training pairs. The
[model card](c2-chunk-model-card.md) records aggregate evaluation results.
