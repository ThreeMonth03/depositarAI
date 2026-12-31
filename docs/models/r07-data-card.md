# The training data of r07

[r07](r07-model-card.md) learned from 14,514 pairs of a question and a document that answers it. The
set is called B-v5. It has public texts only, and no searches of our visitors:

| Question | Document |
| --- | --- |
| The title of a record, or its tags | The text of the same record |
| A question that a person wrote | The part of Wikipedia that answers it |
| The English or Japanese name of an article | The Chinese article |

**Use it to train, but not to test.** Most questions repeat words of their document, and nobody
checked every pair.

## Where the pairs come from

| Source | Pairs | Question and document | Terms |
| --- | ---: | --- | --- |
| Taiwan open-data portal | 4,990 | Chinese title and record | [Open Government Data License 1.0][taiwan] |
| DataCite | 2,670 | English title or tags and record | CC0 1.0 for metadata |
| Data.gov | 979 | English title or tags and record | US Government Work, CC0 or PDDL, for each record |
| Japan e-Gov | 747 | Japanese title or tags and record | [Public Data License 1.0][japan] |
| data.overheid.nl | 297 | Dutch title or tags and record | Only records with CC0 1.0 |
| [NTCIR-16 Data Search 2][ntcir] (`ecf8ed6`) | 554 | English or Japanese topic for training, and a record of Data.gov or e-Stat | CC BY 4.0 for topics and grades, the terms of Data.gov as above, and the [terms of e-Stat][estat] |
| [DRCD][drcd] (`b944790`) | 1,195 | Chinese question and Chinese Wikipedia | CC BY-SA 3.0 |
| [Mr. TyDi][tydi] (`1d43c80`) | 995 | English or Japanese question and Wikipedia in the same language | Apache 2.0 for the set, CC BY-SA 3.0 for the text of Wikipedia |
| [MKQA][mkqa] (`f964fe1`) with [pairs of Natural Questions][nq] (`f9e894e`) | 1,310 | Chinese, Japanese or Dutch translation and English Wikipedia | CC BY-SA 3.0 for both. The page of the pairs names no licence of its own. |
| Wikipedia and Wikidata | 777 | English or Japanese name of an article and Chinese Wikipedia | CC BY-SA 4.0 for Wikipedia, CC0 1.0 for Wikidata |

The records of Taiwan, Japan, the Netherlands and DataCite were saved on 2026-12-22. The [list of
sources][sources] has the eight repositories of DataCite, the exact versions and the hashes of the
files. The first five sources give 9,683 pairs: 8,168 with a title and 1,515 with tags. In the other
4,831, people wrote the question, the translation or the name. **No model wrote a question of the
set.**

## If you use the data

- Keep the notices of sources and licences, and name the provider. Say that government records were
  changed: the study shortened and split the texts.
- Cite the [paper of NTCIR][paper] if you use its topics or grades.
- The whole set has no single licence. The study reads the terms of e-Gov as covering the metadata,
  and took only records whose files are open as well.
- The [credits][credits] name 5,003 versions of Wikipedia articles. For DRCD they come from the copy
  of 2018-03-01, because the paper names one of 2017-03-20. In 3 of 1,425 texts of MKQA, the title
  differs from the linked one.

## How the pairs were chosen

- Records were drawn at random, with a limit for each publisher. Titles that differ only in their
  digits count as one.
- The [code of the product][product] prepared the text. In 2,077 pairs, the document is a later part
  of a long record.
- A topic of NTCIR can have more than one good record. So 122 topics give 510 of its 554 pairs.
- **No question of a test should be in the set.** The topics of the NTCIR test, their good records
  and similar titles are left out. The study also compared the texts with all of its test questions.
  That [check][screen] can miss other words for the same thing, translations and short texts.
- Questions that a model had written were dropped. 31 of 200 failed a blind check, and only 11
  failures were allowed. After stricter filters, 4 of 37 failed, which is above the limit of 5.5%.
- 13,956 pairs also name documents that don't fit. NVIDIA's reranker
  [`llama-nemotron-rerank-1b-v2`](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/tree/828765652b05bd439c9789d2a6d093db1caa1443)
  (OpenMDW-1.1 and the Llama 3.2 Community License) took out those that may fit. In the last check, 6 of 200 of them did fit.
  r07 didn't use them.

## Personal data

The imports leave out the fields for contacts. The study also searched for e-mail addresses, some
forms of phone numbers and names of profiles. Names without a label, citations, ORCID numbers and
public persons can remain, so **the set isn't guaranteed to be anonymous.**

## What is missing

- 67% of the questions are titles or tags. People ask in other words.
- No English or Japanese question belongs to a Chinese record. Such pairs are only about general
  knowledge and names of articles.
- Dutch is in the training, but in no test. The base model may already know the public texts.
- **More data didn't clearly help.** On the 195 questions that chose the model, training with only
  the 4,831 pairs of people had an nDCG@10 of 74.59, and training with all pairs 73.58. The
  [report][ablations] has more comparisons.

## Build it again

The [steps][rebuild] start from the saved copies. Two machines made the same file `ours.jsonl`, with
this SHA-256:

`c2e5a91c717be253d041a08b8bd25c2f25e895ab6839b5ff6b9f7261f25bfa43`

A new download of DataCite can differ, and other hardware can change the bytes. The file
`people.jsonl` has the 4,831 pairs alone. The [data card of the study][card] has every detail.
Report a mistake in the [Issues of the study][issues]. A correction becomes a new version.

[sources]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/bv5/bv5.toml
[taiwan]: https://data.gov.tw/license
[japan]: https://www.digital.go.jp/resources/open_data/public_data_license_v1.0
[ntcir]: https://huggingface.co/datasets/mpkato/ntcir_data_search
[estat]: https://www.e-stat.go.jp/terms-of-use
[drcd]: https://github.com/DRCKnowledgeTeam/DRCD
[tydi]: https://huggingface.co/datasets/castorini/mr-tydi
[mkqa]: https://github.com/apple/ml-mkqa
[nq]: https://huggingface.co/datasets/sentence-transformers/natural-questions
[paper]: https://research.nii.ac.jp/ntcir/workshop/OnlineProceedings16/pdf/ntcir/01-NTCIR16-OV-DATA-KatoM.pdf
[card]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/bv5/DATA_CARD.md
[credits]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/bv5/attribution.py
[product]: https://github.com/ThreeMonth03/depositarAI/tree/45b04995fbedf15113f2df3777e00b22f16a96f3
[screen]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/bv5/DATA_CARD.md#overlap-screen
[ablations]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/reports/embedding-second-round.md#the-ablations
[rebuild]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/bv5/DATA_CARD.md#rebuild-and-maintenance
[issues]: https://github.com/ThreeMonth03/depositarAI-research/issues
