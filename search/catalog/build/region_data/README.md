# 內政部地名表

`places.tsv` 衍生自內政部地政司的 2026 年臺灣地區地名資料。
依[政府資料開放授權條款第 1 版](https://data.gov.tw/license)釋出，
使用者遵守條款即可利用。2026-12-10（UTC）下載的四份官方 CSV 如下。

| 資料集來源 | 本機檔名 | 原檔 SHA-256 |
| --- | --- | --- |
| [臺灣地區地名資料_行政區域類](https://data.gov.tw/dataset/40281) | `administrative.csv` | `a06ac609ef7513ad03b5930e408b0a2d874ef6bb7208da5c487c4dc4695b84db` |
| [臺灣地區地名資料_聚落類](https://data.gov.tw/dataset/53677) | `settlements.csv` | `5f69906f594a2d79338c0caf8bc8dd7ad2bc30823598f04df70f6722279a5efb` |
| [臺灣地區地名資料_自然地理實體類](https://data.gov.tw/dataset/40456) | `natural.csv` | `2c6ffdb9dd9286dc3e5559250606fc535046ef32a9bed3932affcd2092ca6262` |
| [臺灣地區地名資料_具有地標意義公共設施類](https://data.gov.tw/dataset/40454) | `landmarks.csv` | `540999da98fb8b08aa64c791c54f46f11113383d5bf618f21e66ea38281bca1e` |

從 repo 根目錄以指定的原檔重製衍生表。

```sh
python3 scripts/build_region_gazetteer.py /path/to/csvs \
  search/catalog/build/region_data/places.tsv
```

表的前段記錄行政區域類原有的縣市與鄉鎮市區代碼及名稱，
包括原檔沿用的部分舊制鄉鎮市區代碼。空行後為地名、判定用途及候選鄉鎮市區代碼。
同名和別名的來源列也參與查重。別名、座標及地名解說無須收入比對表。
建目錄時直接讀取本表。

- `places.tsv` SHA-256
  `63f182ac5af8b693babff4965f0ad08e4b407fb7f3adaa23350ee8fa19f0ce17`
