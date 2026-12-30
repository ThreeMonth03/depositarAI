# Geographic search areas in Taiwan

The catalog uses these shapes of counties, townships and regions to say where a dataset belongs. You
need this page only to look up a source, or to build the files anew.

## Pinned sources

All sources were downloaded on 2026-12-12 UTC.

| Data | Source and license | Original SHA-256 |
| --- | --- | --- |
| Municipality, county, and city boundaries (`COUNTY_MOI_1090820`) | [National Land Surveying and Mapping Center county boundaries](https://data.gov.tw/dataset/7442), [download](https://maps.nlsc.gov.tw/download/%E7%B8%A3%E5%B8%82%E7%95%8C%E7%B7%9A%28TWD97%E7%B6%93%E7%B7%AF%E5%BA%A6%29.zip), [Open Government Data License, version 1.0](https://data.gov.tw/license) | `0c6fca34a92b92ef3e9a41957e403cb89e814bb64942ca7c7e51c746f913d49d` |
| Township, city, and district boundaries (`TOWN_MOI_1120317`) | [National Land Surveying and Mapping Center township boundaries](https://data.gov.tw/dataset/7441), [download](https://maps.nlsc.gov.tw/download/%E9%84%89%E9%8E%AE%E5%B8%82%E5%8D%80%E7%95%8C%E7%B7%9A%28TWD97%E7%B6%93%E7%B7%AF%E5%BA%A6%29.zip), [Open Government Data License, version 1.0](https://data.gov.tw/license) | `e028e5a750eee48cf7913330655e5e5c5bb1f176868fbd0afdfc661fca60557c` |
| Urban and Regional Development Statistics | [National Development Council regional definitions](https://www.ndc.gov.tw/Content_List.aspx?n=32630C8F2494504D), [source PDF](https://ws.ndc.gov.tw/Download.ashx?icon=.pdf&n=MTEyX3BkZi5wZGY%3D&u=LzAwMS9hZG1pbmlzdHJhdG9yLzEwL3JlbGZpbGUvMC8xNTY3Ni85M2UyMmU1NC1hOTg2LTRhOTItYTk4ZS0wNjg1Y2Q3ZmY2YzUucGRm), [CC BY 4.0 license notice](https://www.ndc.gov.tw/cp.aspx?n=3834119503953383) | `c83fd7b6318660ce3ba109e53109330eaf2b020a343cf7ffd1ae0b1eaec5f1e4` |

The licence of the boundaries asks for this statement:

> National Land Surveying and Mapping Center, Ministry of the Interior, 2020,
> 直轄市、縣市界線(TWD97經緯度), version 1090820, and 2023,
> 鄉鎮市區界線(TWD97經緯度), version 1120317. The Open Data is made available to
> the public under the Open Government Data License, User can make use of it
> when complying to the condition and obligation of its terms. Open Government
> Data License: https://data.gov.tw/license

Search uses the council's northern, central, southern, and eastern regions.
Yilan County belongs to the north in this classification. Some other
classifications place it in the east. The product groups Penghu, Kinmen,
and Lienchiang counties into an outlying islands region.

`areas.json` records the names and neighbor codes of 22 counties and cities
and 368 townships, cities, and districts. Neighbors share a boundary before
simplification. `regions.json` maps the five regions to their county and city
codes. `boundaries-0.json.gz.b85` holds township-level GeoJSON for catalog
builds and coordinate searches. The catalog recipe pins all three files.
The gzip data is Base85-encoded for Git text source checks.

The scripts below need the packages of our lock file, also those for maps.
[Set up the Python checkout](../../../../docs/guide/development.md#set-up-the-python-checkout)
says how to install and activate them.

Transform EPSG:3824 to EPSG:4326 and write GeoJSON in longitude, latitude order
with seven decimal places. Simplify township-level boundaries with a
topology-preserving tolerance of 0.0002° (about 20 meters). If a source
geometry touches itself, keep all polygon parts after repair.

```sh
python scripts/data/build_area_boundaries.py county.zip town.zip src/depositarai/catalog/geo_data
```

To compare against the full boundaries offline, use a pinned catalog
snapshot and the original township boundary file above. The tool reports
the number of valid geometries, memberships with the full boundaries, and
memberships lost or added by simplification.

```sh
PYTHONPATH=src python -m scripts.data.check_area_membership snapshot.jsonl town.zip
```

The command fails if a membership is lost, or if the snapshot doesn't have
the 700 valid geometries of the frozen catalog. For another snapshot, give
its number with `--geometries`.

For release acceptance, measure geometry work on the release snapshot
offline and require `over_budget=0`.

```sh
PYTHONPATH=src python3 -m depositarai.catalog.geometry_budget --uncapped SNAPSHOT
```

## Search behavior

Region, county, city, and nearby searches use sets of township-level
codes. Nearby covers the place's own area and its neighbors. Coordinates
in Taiwan with no radius use the containing area and its neighbors. If
the specified radius is below 1 meter, ask the user to clarify. The
maximum radius is 50 kilometers. The condition row says so when a search
uses it.

The catalog precomputes township-level areas that intersect publisher
geometry or are within the simplification tolerance. Inferred locations
use administrative codes directly.

The index stores valid publisher geometry for circular searches. For
inferred locations, the circle filters by intersecting township-level
codes. Invalid publisher geometry is counted and marked as an unknown
location, including rings that cross the antimeridian and whose extent
cannot be determined safely. Both retrieval paths exclude records with
known locations outside the search area.

## Pinned output SHA-256 digests

```text
fffcd50bb158e5027a817aca05f44783d424dbd4203801d526fc8a109f665faa  areas.json
ca6db028c8794724c71f5ef66025e34c35676018296637ed94c782411b4db494  boundaries-0.json.gz.b85
d80d213df42ee992ffb9fc17e7261b1344d1ead0f06d5cb241f24577a1e8494b  regions.json
```

## Website basemap

The world layer uses the public-domain
[Natural Earth v5.1.2 1:110m country polygons](https://github.com/nvkelso/natural-earth-vector/blob/v5.1.2/geojson/ne_110m_admin_0_countries.geojson).
See the [Natural Earth terms of use](https://www.naturalearthdata.com/about/terms-of-use/).
The source GeoJSON SHA-256 is
`6866c877d39cba9c357620878839b336d569f8c662d3cfab4cb1dbe2d39c977f`.
The Taiwan layer uses the pinned township data above, merged into county and
city boundaries. Simplified layers are for browsing. Search uses WGS84
geometry in the index and the pinned township codes.

Rebuild the basemap offline with the same packages. The page gets the area
names from `web/src/generated/`, which CI compares with these tables.

```sh
PYTHONPATH=src python -m scripts.data.build_search_basemap ne_110m_admin_0_countries.geojson
```
