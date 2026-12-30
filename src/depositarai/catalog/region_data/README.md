# Ministry of the Interior gazetteer

The catalog uses this list to find names of places in the texts of a dataset. You need this page
only to look up its source, or to build it anew.

`places.tsv` comes from the Department of Land Administration's 2026
Taiwan place name data. The
[Open Government Data License, version 1.0](https://data.gov.tw/license)
permits use under its terms. The four official CSV files were downloaded
on 2026-12-10 UTC.

| Source dataset | Local filename | Original SHA-256 |
| --- | --- | --- |
| [Taiwan place names: administrative areas](https://data.gov.tw/dataset/40281) | `administrative.csv` | `a06ac609ef7513ad03b5930e408b0a2d874ef6bb7208da5c487c4dc4695b84db` |
| [Taiwan place names: settlements](https://data.gov.tw/dataset/53677) | `settlements.csv` | `5f69906f594a2d79338c0caf8bc8dd7ad2bc30823598f04df70f6722279a5efb` |
| [Taiwan place names: natural geographic features](https://data.gov.tw/dataset/40456) | `natural.csv` | `2c6ffdb9dd9286dc3e5559250606fc535046ef32a9bed3932affcd2092ca6262` |
| [Taiwan place names: public facilities that serve as landmarks](https://data.gov.tw/dataset/40454) | `landmarks.csv` | `540999da98fb8b08aa64c791c54f46f11113383d5bf618f21e66ea38281bca1e` |

The licence of this data, and of the spellings below, asks for this statement:

> Department of Land Administration, Ministry of the Interior, 2026,
> 臺灣地區地名資料: 行政區域類, 聚落類, 自然地理實體類, 具有地標意義公共設施類, and
> 地名譯寫資料. The Open Data is made available to the public under the Open
> Government Data License, User can make use of it when complying to the
> condition and obligation of its terms. Open Government Data License:
> https://data.gov.tw/license

Rebuild the derived table from the repository root using the original files.

```sh
python3 scripts/data/build_region_gazetteer.py /path/to/csvs \
  src/depositarai/catalog/region_data/places.tsv
```

The first section records the codes and names from the administrative areas
file for counties, cities, townships, and districts, including some legacy
township-level codes used by the source. After a blank line, the table lists
place names, their use in matching, and candidate township-level codes.
Source rows with duplicate names or aliases also inform duplicate
detection. The matching table omits aliases, coordinates, and place name
descriptions. The catalog build reads the table directly.

The SHA-256 digest of `places.tsv` is
`63f182ac5af8b693babff4965f0ad08e4b407fb7f3adaa23350ee8fa19f0ce17`.

## Names of rivers, lakes and islands

`features.tsv` tells the translation of a search how a feature is called in the other language:
八掌溪 becomes Bazhang River, and "Pachang River" becomes 八掌溪. In a trial with 40 names on the
answer model of our site, 12 were right without the table and 40 with it.

Each of the 231 rows has six fields, separated by tabs: Wikidata ID, kind, Chinese name, English
name, other Chinese spellings and other English spellings. `|` separates the spellings.

| Source | File | SHA-256 |
| --- | --- | --- |
| [Wikidata](https://www.wikidata.org/): features in Taiwan with a Chinese and an English label ([CC0](https://creativecommons.org/publicdomain/zero/1.0/)) | `wd2.csv` | `c05a02eeb166ae31d3416a87ca2853072ea2c8aae062efed0d430ff5b134cf5a` |
| Ministry of the Interior: [spellings of place names](https://data.gov.tw/dataset/7064) ([Open Government Data License 1.0](https://data.gov.tw/license)) | `names.csv` | `6e352eaf6a6f2204975a5156d957f9b5803eb95dabce3aba137d53c8a9af4ba4` |

Both were downloaded on 2026-12-27. `wd2.csv` is the answer of the
[Wikidata Query Service](https://query.wikidata.org/) to `scripts/data/feature_names.rq`, as CSV, and
`names.csv` is the file of the Ministry. To build the table again, put them into one folder and run:

```sh
python3 -I scripts/data/build_feature_names.py /path/to/csvs \
  src/depositarai/catalog/region_data/features.tsv
```

The program follows these rules:

- A feature needs three linked articles, a mountain or mountain range ten.
- A spelling that belongs to two features, or to an administrative area, is left out. If the main
  name is such a spelling, the whole feature is left out.
- The Ministry's English spelling is used if there is exactly one. Otherwise the label of Wikidata
  is used.
- A river whose name ends in 溪 is found with River, Creek and Xi.
- Another Chinese name must share a character with the main name, apart from the ending. 帝王之山 for
  南湖大山 is left out.
- English names count only with these capitals, so that a "lotus pond" stays a pond.

The exceptions stand in the program, each with its reason. After a new download, read the changed
rows and those exceptions again.

The SHA-256 digest of `features.tsv` is
`5e16ddb292fb4885a3301a617a17a5541f8a9b23287ed8dd083e654071033c9f`.
