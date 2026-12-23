"""Build the website basemap from pinned Natural Earth and Taiwan data."""

import argparse
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from shapely import normalize, set_precision, union_all
from shapely.geometry import mapping, shape

from depositarai.catalog.spatial import areas, boundaries, regions

WORLD_SHA256 = (
    "6866c877d39cba9c357620878839b336d569f8c662d3cfab4cb1dbe2d39c977f"
)
ASSETS = Path(__file__).resolve().parents[2] / "web/src/assets"


def compact_geometry(geometry):
    if isinstance(geometry, (list, tuple)):
        return [compact_geometry(item) for item in geometry]
    return round(geometry, 4)


def feature(code, geometry, name):
    return {
        "type": "Feature",
        "id": code,
        "properties": {"name": name},
        "geometry": {
            "type": geometry["type"],
            "coordinates": compact_geometry(geometry["coordinates"]),
        },
    }


def world_features(path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != WORLD_SHA256:
        raise ValueError("unexpected Natural Earth source digest")
    for row in json.loads(raw)["features"]:
        props = row["properties"]
        if props["ADM0_A3"] != "TWN":
            yield feature(props["ADM0_A3"], row["geometry"], props["NAME_ZHT"])


def taiwan_features():
    counties = defaultdict(list)
    for code, geometry in boundaries().items():
        # Snap the display layer to about 10 m before dissolving county lines.
        projected = set_precision(shape(geometry), 0.0001)
        counties[code[:5]].append(projected)
        display = projected.simplify(0.0006, preserve_topology=True)
        yield feature(code, mapping(display), areas()[code][0])
    for code, parts in counties.items():
        yield feature(
            code,
            mapping(normalize(union_all(parts)).simplify(0.0006)),
            areas()[code][0],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world_geojson", type=Path)
    args = parser.parse_args()
    features = [*world_features(args.world_geojson), *taiwan_features()]
    basemap = {"type": "FeatureCollection", "features": features}
    raw = json.dumps(basemap, ensure_ascii=False, separators=(",", ":"))
    (ASSETS / "basemap.json.gz").write_bytes(
        gzip.compress(raw.encode(), mtime=0)
    )
    known = {
        "areas": {
            code: {"name": name, "neighbors": neighbors}
            for code, (name, neighbors) in areas().items()
        },
        "regions": regions(),
    }
    (ASSETS / "map-areas.json").write_text(
        json.dumps(known, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
