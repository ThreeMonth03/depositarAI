# How formats and years are known

A visitor searches for “CSV data for 2024”. For each dataset, the search decides whether it fits, doesn't
fit, or can't be known. This page says what counts as evidence for a file format and for a year.

All of it comes from the metadata, and from the [summaries](RESOURCE_PROFILES.md) of a few
files. The search opens no file. The [API reference](../API.md#format-conditions) says how
“any of”, “all of” and “without” are worked out from it.

## Formats

A dataset has a format if one of its files shows it in one of these ways:

| Evidence | Example | What doesn't count |
| --- | --- | --- |
| The format at the source | `CSV`, `.csv`, `text/csv`. Other names for the same thing are joined, such as `JPG` and `JPEG`, or `SHAPEFILE` and `SHP`. | Words that name no format, such as `DATA`, `OTHER` or `LINK`, lists such as `CSV, PDF`, and packed files such as `CSV.GZ` |
| The ending of the file name in the link | `report.pdf` | The host, and what follows `?` or `#` |
| The content, if there is a summary | The file was read as CSV or PDF | All other formats |

A file can have two formats. An entry `SHP` with the file `roads.zip` fits a search for SHP and one
for ZIP.

**If the source says one thing and the file another,** both count, unless there is more evidence for the
file. An entry `CSV` with the file `report.pdf` counts only as PDF, if its MIME type or its
content also says PDF.

### Which file names count

- **Files that were uploaded to the source site:** always, with any ending. Their links contain
  `/dataset/…/resource/…/download/`.
- **All other links,** also those to other pages of the source site: only if the ending is one of a
  known file format. In `index.php`, `d3.js`, `/v1.2` or `zenodo.1234567`, it isn't.
- **DOI and handle links, web archives, and links that contain another link:** never. They name a record
  and not a file.

A visitor can also ask for an ending itself, such as `.abc123`. `monitoring.csv.gz` has the endings
`gz` and `csv.gz`, but not `csv`.

### When “no CSV” is certain

Only if every file of the dataset is known: one of the three kinds of evidence names one clear
format, or the link leads to a known kind of web page, such as a video, a map, a dashboard or a photo
album. A single unknown file is enough for “can't be known”. A page in a cloud drive stays unknown,
because the file behind it could be anything.

## Years

The search looks at three places, in this order:

1. **The dates at the source.** They keep their precision: a year stays a year, and a missing end stays
   missing.
2. **The title,** only if the source has neither a start nor an end. Only years of the
   Taiwanese calendar count there.
3. **The names of the files.** They never make a dataset fit. They only turn “doesn't fit” into
   “can't be known”.

Example: a dataset says 20 to 26 March 2023, and its files have names with 2023, 2024 and 2025.

| Search | Result |
| --- | --- |
| 2023 | Fits |
| 2024 | Can't be known. The dates say no, but a file name says 2024. |
| 2015 | Doesn't fit |

The third place is there because the dates at the source often don't match the files. A year in a
file name can also be that of the publication, so it isn't enough for “fits”.

### Years in file names

A year is a number of four digits that stands alone, from 1950 to the year after the last change of
the dataset. So `v2023a`, `JPEG2000`, `20240320` and a plan for `2050` don't count. Only the name is
read, not the description or the link.

### Years in titles

The Taiwanese calendar (民國) counts from 1912, so the year 113 is 2024. These forms are read:

| Form | Example | Period |
| --- | --- | --- |
| Year of a budget or project | `111年度` | 2022 |
| Range | `108~109年度`, `104-111年` | 2019 to 2020, 2015 to 2022 |
| Month or day | `114年5月`, `民國110年1月14日` | May 2025, 14 January 2021 |
| Year alone | `113年-茅埔圳`, `Q2(114年)` | 2024, 2025 |

When in doubt, the title gives no period. That is the case if

- the number could be a count: `創校110年` (110 years since the school was founded),
- the years have a gap: `107年與110年`,
- the title also names another year: `112年度成果(2024年版)`.

Counts of years, decades and school terms are passed over: `100年來` (in the last 100 years),
`108年下學期`. Two digits count only with 民國, 年度 or a month.

**The year in a title is often that of the project.** The data itself can be some years older or younger.

## Change a rule

| Rule | File |
| --- | --- |
| Formats, endings, known web pages | `src/depositarai/catalog/formats.py` |
| Years in titles and file names | `src/depositarai/catalog/bundle.py` |
| What is written into the index | `src/depositarai/conditions/predicates.py` |

**A changed rule needs a new catalog.** The search compares each result from the index with its own
evidence, and fails if they differ. Raise `RECIPE_VERSION` as the
[development guide](../guide/development.md#run-tests-while-you-edit) says. The models aren't
affected.
