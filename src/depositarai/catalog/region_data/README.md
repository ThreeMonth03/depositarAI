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
