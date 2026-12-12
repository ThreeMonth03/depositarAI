# 臺灣地區搜尋範圍

## 固定來源

下載日期皆為 2026-12-12 UTC。

| 資料 | 來源及授權 | 原始檔 SHA-256 |
| --- | --- | --- |
| 直轄市、縣市界線（`COUNTY_MOI_1090820`） | [國土測繪中心縣市界](https://data.gov.tw/dataset/7442)，[下載](https://maps.nlsc.gov.tw/download/縣市界線%28TWD97經緯度%29.zip)，[政府資料開放授權條款第 1 版](https://data.gov.tw/license) | `0c6fca34a92b92ef3e9a41957e403cb89e814bb64942ca7c7e51c746f913d49d` |
| 鄉鎮市區界線（`TOWN_MOI_1120317`） | [國土測繪中心鄉鎮市區界](https://data.gov.tw/dataset/7441)，[下載](https://maps.nlsc.gov.tw/download/鄉鎮市區界線%28TWD97經緯度%29.zip)，[政府資料開放授權條款第 1 版](https://data.gov.tw/license) | `e028e5a750eee48cf7913330655e5e5c5bb1f176868fbd0afdfc661fca60557c` |
| 都市及區域發展統計彙編 | [國家發展委員會區域定義](https://www.ndc.gov.tw/Content_List.aspx?n=32630C8F2494504D)，[來源 PDF](https://ws.ndc.gov.tw/Download.ashx?icon=.pdf&n=MTEyX3BkZi5wZGY%3D&u=LzAwMS9hZG1pbmlzdHJhdG9yLzEwL3JlbGZpbGUvMC8xNTY3Ni85M2UyMmU1NC1hOTg2LTRhOTItYTk4ZS0wNjg1Y2Q3ZmY2YzUucGRm)，[CC BY 4.0 授權宣告](https://www.ndc.gov.tw/cp.aspx?n=3834119503953383) | `c83fd7b6318660ce3ba109e53109330eaf2b020a343cf7ffd1ae0b1eaec5f1e4` |

搜尋範圍採國發會統計的北、中、南、東四區。宜蘭縣列在北部，另有將
宜蘭縣列為東部的區域分類。依本產品的規則，澎湖縣、金門縣與連江縣
一併列入離島。

`areas.json` 記錄 22 個縣市與 368 個鄉鎮市區的名稱和鄰接代碼，鄰接取自
簡化前的共同邊線。`regions.json` 將五個區域對應至其縣市代碼。
`boundaries-0.json.gz.b85` 收錄鄉鎮市區 GeoJSON，供目錄建置與座標搜尋。
目錄配方綁定上述三個檔案。gzip 資料以 Base85 編碼供 Git 文字來源檢查。

在 Python 3.13 使用 PyShp 3.0.3、pyproj 3.7.2 和 Shapely 2.1.2 重建。
轉換來源 EPSG:3824 至 EPSG:4326，GeoJSON 使用經度、緯度順序及小數七位。
鄉鎮市區界線以保留拓撲的方式簡化，容差為 0.0002°（約 20 公尺）。
來源行政區資料如有自接觸，保留修正後的所有面。

```sh
python scripts/build_area_boundaries.py county.zip town.zip search/catalog/geo_data
```

離線比對完整界線時，使用固定目錄快照與上述鄉鎮市區原始檔。工具會回報
有效幾何數、完整界線的歸屬數，以及簡化後遺漏與額外增加的歸屬數。

```sh
python -m scripts.check_area_membership snapshot.jsonl town.zip
```

## 搜尋行為

區域、縣市和附近搜尋使用鄉鎮市區代碼集合。附近涵蓋該地所在行政區及其
鄰接區。臺灣座標沒有指定半徑時使用所在鄉鎮市區及其鄰接區。座標半徑須在
至少 1 公尺，過小時會詢問使用者。搜尋半徑上限為 50 公里，會在套用範圍時顯示。

目錄預先計算與發布者幾何相交或距離在界線簡化容差內的鄉鎮市區，推定位置
則直接使用行政區代碼。
索引保留有效的發布者幾何，供圓形搜尋使用。推定位置的圓形搜尋以圓形
相交的鄉鎮市區代碼篩選。無效發布者幾何列為位置未知並計數，含跨越換日線
且無法安全判定範圍的環。兩路召回排除已知位置在範圍外的資料。

## 固定產物 SHA-256

```text
fffcd50bb158e5027a817aca05f44783d424dbd4203801d526fc8a109f665faa  areas.json
ca6db028c8794724c71f5ef66025e34c35676018296637ed94c782411b4db494  boundaries-0.json.gz.b85
d80d213df42ee992ffb9fc17e7261b1344d1ead0f06d5cb241f24577a1e8494b  regions.json
```

## 網站底圖

世界圖層使用 [Natural Earth v5.1.2 的 1:110m 國家多邊形](https://github.com/nvkelso/natural-earth-vector/blob/v5.1.2/geojson/ne_110m_admin_0_countries.geojson)，
屬於[公有領域](https://www.naturalearthdata.com/about/terms-of-use/)。原始
GeoJSON SHA-256 為 `6866c877d39cba9c357620878839b336d569f8c662d3cfab4cb1dbe2d39c977f`。
臺灣圖層由上述固定鄉鎮資料產生，並依縣市合併出界線。僅為瀏覽而簡化圖層；
查詢使用索引內的 WGS84 幾何及固定鄉鎮代碼。

使用 Python 3.13 和 Shapely 2.1.2 離線重建兩個網站底圖產物。

```sh
python -m scripts.build_search_basemap ne_110m_admin_0_countries.geojson
```
