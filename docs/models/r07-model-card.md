# The model r07

**r07 is for a search through descriptions of datasets by vectors alone.** Compare it with the model
without our training on your own questions first. If most of them are in English, start with the other
model.

r07 finds datasets by their meaning. It turns a question, or a part of a record, into 768 numbers,
its vector. A question and a record that fit together get similar vectors, also if they share no
word:

| Text | What r07 reads |
| --- | --- |
| Question `where are the solar panels` | `task: search result \| query: where are the solar panels` |
| Part of a record | `title: Rooftop photovoltaics \| text: Installed systems by district…` |

It is EmbeddingGemma 2 after our own training on [public data](r07-data-card.md). **Our own site
doesn't use it:**

- **Alone, r07 finds better** than the model without our training: 72.50 against 67.82 for 299 test
  questions (nDCG@10, 100 is the best). For the 48 English ones, it was worse, 76.92 against 79.22. For
  43 other English questions, which are public, it was better, 49.81 against 40.49.
- **In the whole search on depositar, it was slightly worse, perhaps by chance.** That also has a
  search by words and a model that puts the results in order. Two of 75 known datasets fell out of
  the first ten.

A site uses the model without our training, unless it [chooses
r07](../../deploy/models/README.md#use-r07-instead). Choose it only after a [comparison of your
own](../development/OUR_SITE.md#compare-two-embedding-models). [Its public page](https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2)
has the files. The name begins with "Llama" because the
[Llama 3.2 Community License](https://www.llama.com/llama3_2/license/) asks for it:
a reranker made from Llama 3.2 [filtered the training pairs](r07-data-card.md#how-the-pairs-were-chosen).
r07 contains no weights of Llama.

## How to use it

- Use the same model for the questions and the index. After a change of the model, build the whole
  index again.
- Keep the two formats above to the letter, and write `none` if a title is missing.
- Clean the question with the [rules of the product][query] and split long records like the product.
- Compare vectors by their dot product. A record gets the score of its best part.

A high score doesn't prove that a dataset answers the question. Check the place, the date and the
phase of the project in the record.

## The whole search

Vectors are one of several steps: the search also looks for words, and a second model puts the
results in order. These are the results of the whole search with the file for the product. Only the
embedding model differed. The best nDCG@10 here is 1.

| Measure | Questions | Without our training | r07 | Difference, with 95% interval |
| --- | --- | ---: | ---: | --- |
| nDCG@10 | Test, 75 | 0.9312 | 0.9265 | −0.0046 (−0.0418 to +0.0286) |
| Known dataset among the first ten | Test, 75 | 75 | 73 | −2 |
| 95% of the searches took at most, in seconds | Test, 75 | 6.35 | 6.95 | +0.60 |
| nDCG@10 | Development | 0.8593 | 0.8566 | −0.0027 (−0.0127 to +0.0063) |
| Known dataset among the first ten | Development, 102 with a known dataset | 98 | 98 | 0 |
| 95% of the searches took at most, in seconds | Development | 6.42 | 6.36 | −0.06 |

**We scored r07 once on the test, and it didn't pass.** Our rule from before asked for four things:

| Rule | r07 | |
| --- | --- | --- |
| nDCG@10 doesn't fall | −0.0046 | not met |
| The lower end of its interval is −0.03 or above | −0.0418 | not met |
| At most one known dataset less among the first ten | 2 less | not met |
| At most 10% slower | 9.5% | met |

The interval includes zero, so the fall of nDCG@10 can be chance. The index has the same size with
both models: 24,674 vectors of 768 numbers for 3,715 datasets. The questions here aren't those of
the next section. [Issue #698][decision] has the comparison.

## The vectors alone

Here nothing but the vectors orders the records. Scores go from 0 to 100, and higher is better.
nDCG@10 is high if the best records are near the top of the first ten. The column "Mean of three" is
the mean of three trainings that differ only in their random start. The study had planned its comparison
for this mean. "The file" is the first training alone, whose weights are in the file for the product. All
files have 8-bit weights.

| Questions | Language | Number | Without our training | Mean of three | The file |
| --- | --- | ---: | ---: | ---: | ---: |
| Test | All | 299 | 67.82 | 71.96 | 72.50 |
| Test | Traditional Chinese | 199 | 63.91 | 68.20 | 69.57 |
| Test | English | 48 | 79.22 | 79.47 | 76.92 |
| Test | Japanese | 30 | 77.94 | 82.61 | 85.81 |
| Test | Mixed | 22 | 64.47 | 75.02 | 71.18 |
| Development | All | 103 | 75.82 | 81.93 | 82.86 |
| Public | All | 104 | 42.27 | 50.53 | 51.35 |
| Public | English | 43 | 40.49 | 48.14 | 49.81 |
| Public | Japanese | 61 | 43.53 | 52.21 | 52.44 |

**On the test, the mean of three gained 4.14 points (1.84 to 6.38, p = 0.0008).** This was the
comparison that the study had chosen before. On the public questions, it gained 8.25 (4.20 to 12.20). On
the development questions, the lead of 6.11 (0.62 to 11.61) isn't certain after the correction for many
comparisons (p = 0.09). No comparison was planned for single languages.

| Vectors alone, test | Number | Without our training | Mean of three | The file |
| --- | ---: | ---: | ---: | ---: |
| MRR@10: how near the top the first good record is | 299 | 69.60 | 72.82 | 73.32 |
| Success@10: the record for which the question was written is among the first ten, and has the best grade | 300 | 79.00 | 80.22 | 80.67 |
| Recall@20: share of the good records among the first 20 | 299 | 82.00 | 85.97 | 86.27 |
| Recall@50: the same for the first 50 | 299 | 88.64 | 91.54 | 91.96 |
| That record in first place | – | not measured, because the study didn't plan it | – | – |

**Other models.** Nemotron-3-Embed-1B, a ready-made model with four times as many weights, scored
85.68 on the development questions and r07 82.00 as the mean of three, both in full precision. The difference can be
chance (−9.09 to 1.98). A search by words alone (BM25) scored 34.09 on the test. The [report of the
study][report] has all comparisons, and [its tables][tables] each training and language.

### Where the questions come from

- **Test:** 300 questions in 150 families, opened once on 2026-12-28. For one of them nobody knows a
  good record.
- **Development:** 109 questions that had already guided an earlier study. 103 of them have a good
  record. 16 of these follow another question, and the models got them without it.
- **Public:** topics of [NTCIR-16 Data Search 2][ntcir], which people graded. 104 of the 130 topics
  have a good record. The topics ask for government statistics, and only the graded records were
  ranked. 554 pairs of the training come from other topics of the same collection.

Two language models, Claude and Codex, wrote the test questions from records of the catalog. They
graded the results without knowing the system, and a third judgment decided if they disagreed. **No
person graded these results.** The interval comes from 10,000 random draws of whole families. It
covers other questions, but not another training.

## What it does worse

The numbers of this list are means of the three trainings, unless it says something else.

- **English questions gained almost nothing:** +0.25 points on the 48 of the test. The file alone lost
  2.30 points there, and won 9.32 on the 43 public ones. Success@10 fell from 91.67 to 88.19 in English
  (48 questions) and from 93.33 to 92.22 in Japanese (30).
- **So did records with a single part:** −0.25 points for the 124 questions that ask for one. If the
  record has several parts, r07 won 7.25 (175 questions).
- **Mixed with a search by words, little is left of the gain.** Both lists with equal weight gave
  55.90 with r07 and 53.97 without our training, a lead of 1.93 (0.24 to 3.67). The product mixes
  them in another way.
- **What it missed,** in a random sample of 12 test questions without a good result: it took another
  county, batch or phase of nearly the same project. For Chinese questions, it preferred Chinese
  records to the right English one. It also missed other names of a place, and details that are a
  small part of a record.
- **Not tested:** Dutch, and any other CKAN catalog. No question of the test follows another one.

The judges couldn't decide 138 results in the first tens of the model without our training, and 151
of the first training. They count as wrong.

## Training

| Setting | Value |
| --- | --- |
| Start | [EmbeddingGemma 2][base] of Google DeepMind, 270 million weights, revision `f9972ac22e696a105c482202646979e33e4b5a1e` |
| Data | All 14,514 [pairs of B-v5](r07-data-card.md) |
| What was trained | All weights of the text encoder, in 32-bit, with PyTorch 2.14.1 |
| Loss | [InfoNCE](https://arxiv.org/abs/1807.03748), temperature 0.02. Other known answers in the batch are left out. |
| Batch | 64 pairs in groups of 4 with [gradient caching](https://arxiv.org/abs/2101.06983), without hard negatives |
| Longest text | 96 tokens for a question, 384 for a document |
| Optimizer | [AdamW](https://arxiv.org/abs/1711.05101), learning rate 2.5e-5, weight decay 0.01 |
| Schedule | Warm up for 5% of the steps, then fall in a line to zero over three epochs |
| Time | 2.55 hours on a GTX 1080 Ti with 11 GB for the first training, which ran all three epochs. The other two stopped after the second and took 1.45 and 1.43 hours. |

The study tried 16 random recipes, first on 5,000 pairs. On 195 other questions, it chose the best
one and its second epoch, after 454 steps. Of the three trainings, the first one had the middle score
there. The study named it for the product before it opened the test. The [protocol][protocol] and the
[final settings][final] have the rest.

## Files and rights

| File | SHA-256 |
| --- | --- |
| Before our training, full precision | `197a32965d4b1105faf060417baa899e193fb73cd401f42ec9295234d5553d79` |
| Before our training, 8-bit | `2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135` |
| r07, full precision | `e38b464a8f02c92a9c8ba396fa45bf4a602561464735856a866033481c0279be` |
| r07, 8-bit, scored in the study | `d51c79a0e32f58095881afd489082442454f341e5a79dd8d0cd6c29f5ad32b55` |
| **r07, 8-bit, for the product** | `2751717b7c04c22bc7f67c16aaec05388d71aa3b43f08398e8cf5cb9755c9d6f` |

The last two have the same weights, but not the same bytes. The file for the product, 309,855,200
bytes, also has the languages, the tags and the chat template of Google's file. The study didn't
score it, but the whole search above ran with it. Its [manifest][file] is in this repository.

Google's model and r07 have the [Apache License 2.0][apache]. If you pass r07 on, keep its files `LICENSE`
and `NOTICE`. The [training data](r07-data-card.md) has terms of its own, and we [explain][weights]
what they ask from the weights. The [list of our models][manifest] has all models that a site can
run.

## Do it again

The [README of the study][readme] has the commands to train r07 and to repeat the public test. They
give the scored 8-bit file. The program [`embedding.product_file`][product] then makes the file for
the product from it and from Google's file. Two repeats on the same kind of card, a GTX 1080 Ti, gave
the same bytes as the study. Nobody has tried another kind.

The questions and grades of the test and of the development set stay private, so that no training can
learn them.

[decision]: https://github.com/ThreeMonth03/depositarAI/issues/698
[query]: ../../src/depositarai/catalog/query.py
[base]: https://huggingface.co/google/embeddinggemma-2/blob/f9972ac22e696a105c482202646979e33e4b5a1e/README.md
[apache]: https://www.apache.org/licenses/LICENSE-2.0
[weights]: https://github.com/ThreeMonth03/depositarAI-research/blob/main/docs/WEIGHTS.md
[manifest]: ../../deploy/models/serving-manifest.json
[file]: ../../deploy/models/ollama/embeddinggemma-2/270m-q8-r07.json
[final]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/final.toml
[protocol]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/docs/PROTOCOL.md
[tables]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/reports/embedding-second-round-tables.md
[readme]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/README.md#repeat-a-training-and-the-public-check
[report]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/reports/embedding-second-round.md
[ntcir]: https://huggingface.co/datasets/mpkato/ntcir_data_search
[product]: https://github.com/ThreeMonth03/depositarAI-research/blob/c82a009f3a07b3c0accce424c608ed6b374241ca/embedding/product_file.py
