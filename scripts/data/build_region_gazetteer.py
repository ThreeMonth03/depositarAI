"""Build the offline table of place names.

The four CSV files come from Taiwan's Ministry of the Interior (MOI).
"""

import argparse
import csv
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

FILES = ("administrative", "landmarks", "natural", "settlements")
HAN = re.compile(r"[㐀-鿿\U00020000-\U000323af]{2,40}")
LANDMARK = re.compile(
    r"(?:園區|公園|[漁商]港|糖廠|國小|國中|車站|寺|宮|廟|城|"
    r"步道|濕地|燈塔|吊橋|大橋|水庫|風景區|農場|疏洪道)$"
)
NATURAL = re.compile(r"(?:潟湖|濕地|山|峰|島|嶼|潭|湖|灣|瀑布|峽谷|溪|河)$")
LINEAR = re.compile(r"(?:溪|河|橋|疏洪道|步道|國家公園|風景區)$")


def _name(value):
    return unicodedata.normalize("NFKC", value.strip()).replace("台", "臺")


def _kind(file, name, town, village):
    if file == "administrative":
        if name == town and town.endswith(("鄉", "鎮", "市", "區")):
            return "town"
        if name == village and len(name) >= 3 and name.endswith(("村", "里")):
            return "place"
    if file == "landmarks" and len(name) >= 3 and LANDMARK.search(name):
        return "linear" if LINEAR.search(name) else "place"
    if file == "natural" and len(name) >= 3 and NATURAL.search(name):
        return "linear" if LINEAR.search(name) else "place"
    if file == "settlements" and len(name) >= 4:
        return "settlement"
    return ""


def _rows(source, name):
    with (source / (name + ".csv")).open(encoding="utf-8-sig") as stream:
        yield from csv.DictReader(stream)


def _admin(source):
    areas = {}
    for row in _rows(source, "administrative"):
        county, town = _name(row["County"]), _name(row["Town"])
        if not town or _name(row["PlaceName"]) != town or row["Village"]:
            continue
        codes = (row["CountyCode"], row["TownCode"])
        assert areas.setdefault((county, town), codes) == codes
    assert len(areas) == len({town_code for _, town_code in areas.values()})
    return areas


def _place_rows(source, areas):
    modes = defaultdict(set)
    parents = defaultdict(set)
    for file in FILES:
        for row in _rows(source, file):
            name = _name(row["PlaceName"])
            county, town = _name(row["County"]), _name(row["Town"])
            region = (county, town)
            aliases = re.split(r"[、/／;；,，]", row["AnotherName"])
            for surface in [name, *aliases]:
                surface = _name(surface)
                if HAN.fullmatch(surface):
                    parents[surface].add(region)
            kind = _kind(file, name, town, _name(row["Village"]))
            if kind and HAN.fullmatch(name) and region in areas:
                modes[name].add(kind)
    for name, kinds in sorted(modes.items()):
        if not parents[name] <= areas.keys():
            continue
        kind = next(
            k for k in ("town", "linear", "place", "settlement") if k in kinds
        )
        codes = sorted(areas[region][1] for region in parents[name])
        yield name, kind, ",".join(codes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    areas = _admin(args.source)
    with args.output.open("w", encoding="utf-8", newline="\n") as stream:
        for (county, town), (county_code, town_code) in sorted(areas.items()):
            stream.write(f"{county_code}\t{county}\t{town_code}\t{town}\n")
        stream.write("\n")
        for entry in _place_rows(args.source, areas):
            stream.write("\t".join(entry) + "\n")


if __name__ == "__main__":
    main()
