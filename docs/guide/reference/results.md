# How results are ordered and summed up

This page answers two questions: why is this dataset in the list, and why does it
stand in this place? The last part does the same for the AI summary. The
[conditions](questions.md) and the topic are known at this point.

## When a dataset fits

For each condition, a dataset gets one of three answers:

| Answer | What happens |
| --- | --- |
| It fits (`match`) | The dataset stays in the list. |
| It doesn't fit (`outside`) | The dataset is left out. |
| It can't be known (`unknown`) | It stands behind those that fit, and its card says "Unconfirmed". |

We keep the unknown ones, because publishers often leave out the period or the
format. A visitor who misses them would never learn that they exist.

### Formats

Somebody searches for CSV. A dataset has this format if one of its files shows it
in one of these ways:

| Evidence | Example | What doesn't count |
| --- | --- | --- |
| The format in the catalog | `CSV`, `.csv`, `text/csv` | Words that name no format, such as `DATA`, lists such as `CSV, PDF`, and packed files such as `CSV.GZ` |
| The ending of the file name in the link | `report.pdf` | Links to a record, such as DOI and handle links, and links to web archives |
| The content, if it was [read](catalog.md#contents-of-csv-and-pdf-files) | CSV and PDF only | |

One file can have two formats. An entry `SHP` with the file `roads.zip` fits a
search for SHP and one for ZIP. If the catalog says CSV and the file is
`report.pdf`, both count too, unless the MIME type or the content also says PDF.
If the site read the file as CSV, the card shows CSV even when the link and MIME
type suggest PDF.

An ending counts only if we can trust the name. That is always so for files that
were uploaded to the catalog site. For other links, it must be the ending of a known
file format, because `index.php` or `zenodo.1234567` says nothing about the data.

To exclude CSV, every file of the dataset must be known. One unknown file is enough
for "can't be known".

### Years

The search looks at three places, in this order:

1. **The period in the catalog.** A year stays a year, and a missing end stays
   missing.
2. **The title,** only if the catalog has neither a start nor an end. For depositar, only
   years of the Taiwanese calendar count there, such as 「111年度」 for 2022. For another
   CKAN site, only years with four digits count.
3. **The names of the files,** only if the period says that the dataset doesn't fit.

A period only has to overlap. Data from 2020 to 2025 fits a search for 2024.

**What the names of the files change.** Suppose that the catalog says March 2023 for a
dataset, but one of its files is called `water_2024.csv`:

| Search | Answer | Why |
| --- | --- | --- |
| 2023 | It fits. | The period says so. |
| 2024 | It can't be known. | The period says no, but a file has this year in its name. Perhaps nobody has corrected the period since. So we keep the dataset, marked "Unconfirmed". |
| 2015 | It doesn't fit. | Neither the period nor a file has this year. |

A file name alone is never enough for "It fits", because it can also be the year in which
a report was published.

In doubt, a title gives no period. This is so if the number could be a count, as in
「創校110年」 (110 years since the foundation), if the years have a gap, or if the
title also names another year.

**A title gives the year only roughly.** It is often the year of the project, and the data can
begin earlier or end later. So the years around it can't be known, from one year before to three
years after. If the title says 2020:

| Search | Answer |
| --- | --- |
| 2020 | It fits. The card says that the year comes from the title. |
| 2019, 2021, 2022 or 2023 | It can't be known. We keep the dataset, marked "Unconfirmed". |
| Any other year | It doesn't fit. |

The name of a file is the label that the publisher gave it, not the name in its link. A
year there is a number of four digits that stands alone, from 1950 to the year after the
last change of the dataset. So `v2023a` and `20240320` don't count. For depositar, years of
the Taiwanese calendar count too, such as 「111年1月」 for 2022. A range gives only its
first and its last year.

### Licences

The catalog gives each licence an ID, such as `cc-by`, and says with `isopen` whether it
allows any use. A search for commercial use asks only for `isopen`.

Almost two thirds of our datasets name no licence, or only the ID `notspecified`. For
them it can't be known.

### Files that you can't download

Some records only describe a dataset, and none of its files has a link. The catalog sorts all
datasets into three groups:

| The record | What the result says | In the filter **File access** |
| --- | --- | --- |
| At least one file has a link | Nothing | Files provided |
| No file has a link, and the description of each one begins with 「未公開，意者請洽」 (not public, please contact) | "Files not public. Ask the publisher.", with a link to the page of the publisher | Not public (ask the publisher) |
| Any other record without a link, also one that lists no file | "No files provided." | No files provided |

So the site sends visitors to the publisher only if the publisher invites them. It doesn't look for
other words with this meaning, because "No files provided" is true for them too. A link to a known
kind of page, such as a video or a map, doesn't count as a file. The site doesn't test whether a
link still works.

A result without a file doesn't show how many files it lists, because the number would look
like an offer.

### Places

The search takes the location of a dataset from the first of these that has one:

1. **The shape or the box in the catalog.**
2. **Coordinates in its files,** if the site has
   [read them](catalog.md#contents-of-csv-and-pdf-files). They can be in TWD97, which are
   two numbers in metres, or in degrees.
3. **A town or a county in the title or the description.**
4. **A county in the tags.**

A circle or an area on the map finds a dataset if one of its points or shapes touches it. If only the
name of a town is known, the whole town must lie inside. If only a part of it does, the place is
unconfirmed. All other searches for a place, such as 「淡水區附近」, compare towns: those of the
points, and those that the text names.

Sometimes two of these places disagree:

- The title names only a landmark, and the description says that the place is in another town.
  Then the description counts, because two lakes can have the same name.
- The text names a town, and all coordinates in the files are in other towns of the county.
  Then only the county is sure. For a search for a town, the place is unconfirmed.

Coordinates in a file can be wrong, or belong to something else. So a point only counts if
it lies in Taiwan, and in the county that the record names. We skip a file that uses TWD67,
because this older system is about 800 metres off. A dataset with more than 20 points
probably isn't about one place, so it keeps the town that its text names, or none.

The card shows only the city or county, and says if we found it in the files or in the
text. It doesn't list the points, because a report can name the place of a protected animal
or plant. A quote from a public file can still contain a coordinate.

## Two searches, one list

One search looks for the same words, and the other for a similar meaning. Both use
the same conditions, and both leave out withdrawn datasets.

The search for words reads the title, the description, the tags, the groups, and what the site
has read in the files. A word in the title counts more than one in a long description. A
column called `waterTemp` is also found by "water" and by "temp".

Then the two lists become one:

1. Each search returns its 20 best datasets for each wording of the topic. If a place is a
   condition, each adds up to ten more from this place.
2. Reciprocal rank fusion (RRF) joins the lists. It looks only at the positions, so a
   dataset that stands high in both lists comes first.
3. The reranker reads the topic and the text of up to 40 datasets, and gives each one
   a score. On the CPU, it reads only the first 20. The best 20 stay. The page gets the first
   `top_k` of them, and the numbers beside the filters count only these.

Some datasets say little more than their title, and the names of their files say the rest, as in
`2019_water_temperature.csv`. The passage that the reranker reads has the file names that the
card shows in place of a text.

In its own language, the topic can have [words of the message](questions.md#words-that-the-topic-lost)
after it. The translations don't get them.

A dataset that only one search finds far down in its list can get lost in the second
step. That is why the reranker reads more datasets than it keeps.

If the search by meaning is too slow, the search by words goes on alone. If the
reranker fails or is too slow, the order of the second step stays. The reply of the
search API says so in `warnings` and `rerank_status`. If the reranker is turned off, only the
first `top_k` stay.

Without a topic, for example after `PDF` alone, there is nothing to compare. Then the
datasets that surely fulfil the conditions come first, and in each group those that were
updated last.

## Why the topic is translated

A Chinese question and an English description share no words, and the reranker also
gives such a pair a much lower score. So the answer model first translates the topic.
Both searches run with each wording, and each dataset is scored with the wording in its
own language.

A Chinese topic gets one English translation and at most two synonyms. The synonyms
only find datasets and never score them, because a wrong one could push the wrong
dataset to the top. If the translation fails or takes too long, the search goes on
with the words of the visitor.

A translation can be wrong, above all for the names of small places. This makes the
results worse, but it never changes the topic or the conditions that the visitor sees.

## What counts as relevant

A dataset is relevant if its score passes two limits: a fixed one, and one relative to
the best score of this search. The constants `CALIBRATED_RELEVANCE_FLOOR` and
`RELEVANCE_MARGIN` in [relevance.py] set them. We measured them only with the datasets of
depositar, so [judge the results](quality.md#judge-results) if you search another catalog.

One dataset can be relevant with a lower score, and then it stands first. There are two cases:

- The visitor named it, for example with its ID.
- No dataset passes the limits, and this one has the best score. It fits all conditions, among
  them a year or a format, and it is the only one with the topic in its title.

The cards then stand in this order:

1. Relevant datasets that fit all conditions
2. Relevant datasets of which something isn't known
3. Copies of a dataset that stands above
4. The weaker ones, their copies last. The page hides them behind a button, and nothing is
   removed.

The groups count more than the scores: a dataset of the second group never stands above one
of the first, even with a much higher score. Within a group, the scores decide, unless the
visitor asked for the newest data. Then the dates do. If the visitor named a place, its
datasets come first among those with almost the same score.

A dataset that the visitor named stands above all others only if it fits all conditions and
the message has its ID, or its title and at most one other word for every four words of the
title. In Chinese, each character counts as a word.

`relevant_count` in the reply says how many cards are relevant. It is `null` if there
were no scores.

Two programs do this. The search API sorts by the scores and counts scores that are almost
equal as the same. The website server then makes the groups above.

## Show more results

"Show more results" repeats the search with the same words and conditions and asks for
more cards. The cards on the page keep their order, and the new ones follow. There are two
exceptions:

- A card leaves the list if it isn't found again, for example after it was withdrawn.
- The groups above still count. Suppose that A and B are on the page. Both are relevant, but
  only A says which years it covers. If the new card C fits as well as A, the page shows A,
  C, B.

## The AI summary

The answer model, or [a model of its own for the summary][summary model], gets the first
relevant datasets, at most five, and at most two of the same publisher. It chooses up to
three and writes one short explanation for each. A program writes the rest:

```text
〈河川水質監測〉收錄全臺主要河川每月的採樣結果（2015–2020 年，CSV）。
 title          explanation                  period and formats
```

So the title, the period and the formats always come from the catalog, and each
sentence names its source.

### What is checked

A program checks each explanation before it is shown:

- It describes one of the datasets in the list, in the language of the answer.
- It has no contact details, links or markup, and no title of another dataset.
- Its numbers, formats and names in another script also stand in the record. If one
  doesn't, the text ends before it.
- On depositar, a recognized Taiwanese place needs evidence in the cited record.
  Otherwise only the title and facts stay. A town or the county shown on the card
  can support a county name.

The text of a record can influence the summary, because the model reads it. And the
program can't tell whether a true number describes the right thing, or whether "more than" is
true. So the page asks the reader to check the original record before quoting.

### Why a sentence is missing

The website's [summary event](logs.md#other-lines) counts drafts by reason.
A draft with a rejected explanation can also count as `metadata_fallback`
when the page gets its title and facts.

| Reason | Meaning |
| --- | --- |
| `kept` | The explanation passed and went to the page. |
| `metadata_fallback` | Only the title and facts went to the page. |
| `no_confirmed_source` | No dataset met all conditions. |
| `sentence_limit` | More than three datasets fit. |
| `no_match` | The model says that the dataset is about something else. |
| `invalid_sources` | The dataset isn't in the list or was described already. |
| `invalid_text` | The explanation is missing or didn't pass the checks. |
| `wrong_language` | The explanation isn't in the language of the answer. |

There is no summary at all if no dataset is relevant, if the model takes longer than
30 seconds, or if the search ran without the answer model.

## Change something

| You want to change | File | After it |
| --- | --- | --- |
| Which formats and endings are known | [formats.py] | Build a [new catalog](catalog-build.md). |
| How years are read from titles and file names | [coverage.py] | Build a new catalog. |
| When a period or a format fits | [predicates.py] | Build a new catalog. |
| How the lists are joined | [pipeline.py] | [Measure the results](quality.md). |
| What counts as relevant | [relevance.py] | Measure the results. A new version of the reranker needs new limits. |
| In which order the cards stand | `ordered_rows` in [ranking.py], then `as_shown` in [website turn.py] | `make test TESTS="tests/api/retrieval tests/website_backend/turn/test_card_order.py"` |
| What the summary says | [ask.py], [sentences.py] | `make test TESTS=tests/api/conversation/overview`, then read real summaries. |

[relevance.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/relevance.py
[ranking.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/ranking.py
[website turn.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/turn.py
[pipeline.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/pipeline.py
[formats.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/formats.py
[coverage.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/coverage.py
[predicates.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/conditions/predicates.py
[ask.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/ask.py
[sentences.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/overview/sentences.py
[summary model]: ../operations/models.md#take-another-model-for-the-summary
