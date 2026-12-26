"""Normalize TWD97 boundaries and compute shared edges.

The shapefiles come from Taiwan's National Land Surveying and Mapping
Center (NLSC). The archive names use dates in the Republic of China
calendar. For example, 1090820 means August 20, 2020.
"""

import argparse
import gzip
import hashlib
import json
from base64 import b85encode
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import shapefile
from pyproj import Transformer
from shapely import STRtree, make_valid, normalize, set_precision
from shapely.geometry import (
    GeometryCollection,
    MultiPolygon,
    Polygon,
    mapping,
    shape,
)
from shapely.geometry.polygon import orient
from shapely.ops import transform

SOURCES = {
    "COUNTY_MOI_1090820": (
        "COUNTYID",
        "COUNTYNAME",
        22,
        "0c6fca34a92b92ef3e9a41957e403cb89e814bb64942ca7c7e51c746f913d49d",
    ),
    "TOWN_MOI_1120317": (
        "TOWNCODE",
        "TOWNNAME",
        368,
        "e028e5a750eee48cf7913330655e5e5c5bb1f176868fbd0afdfc661fca60557c",
    ),
}
# A shard must fit the authenticated image-source file limit.
MAX_SOURCE_BYTES = 1536 * 1024
TOLERANCE = 0.0002


def polygons(geometry) -> Iterator[Polygon]:
    if isinstance(geometry, Polygon) and not geometry.is_empty:
        yield geometry
    elif isinstance(geometry, (MultiPolygon, GeometryCollection)):
        for child in geometry.geoms:
            yield from polygons(child)


def boundary_rows(path, prefix):
    code_key, name_key, count, digest = SOURCES[prefix]
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("unexpected boundary archive digest")
    projection = Transformer.from_crs(3824, 4326, always_xy=True)
    with ZipFile(path) as archive:
        reader = shapefile.Reader(
            shp=BytesIO(archive.read(prefix + ".shp")),
            dbf=BytesIO(archive.read(prefix + ".dbf")),
        )
        records = {}
        for entry in reader.iterShapeRecords():
            attrs, geometry_shape = entry.record, entry.shape
            if attrs is None or geometry_shape is None:
                raise ValueError("boundary shapefile record is incomplete")
            code = attrs[code_key]
            # COUNTYID is a letter. COUNTYCODE is the numeric gazetteer ID.
            if code_key == "COUNTYID":
                code = attrs["COUNTYCODE"]
            raw = transform(
                projection.transform,
                shape(dict(geometry_shape.__geo_interface__)),
            )
            geometry = MultiPolygon(list(polygons(make_valid(raw))))
            if code in records or geometry.is_empty or not geometry.is_valid:
                raise ValueError(
                    "invalid or duplicate administrative boundary"
                )
            records[code] = (attrs[name_key], geometry)
    if len(records) != count:
        raise ValueError("unexpected boundary count")
    return sorted(records.items())


def coordinate_numbers(value):
    if isinstance(value, (tuple, list)):
        return [coordinate_numbers(item) for item in value]
    return round(value, 7)


def encoded_rows(rows):
    shapes = [geometry for _, (_, geometry) in rows]
    tree = STRtree(shapes)
    for index, (code, (name, geometry)) in enumerate(rows):
        edge = geometry.boundary
        neighbors = sorted(
            rows[other][0]
            for other in tree.query(geometry, predicate="intersects")
            if other != index
            and edge.intersection(shapes[other].boundary).length > 0
        )
        if len(code) == 5:
            yield code, [name, neighbors, None]
            continue
        geometry = geometry.simplify(TOLERANCE, preserve_topology=True)
        geometry = normalize(set_precision(geometry, 1e-7))
        parts = [orient(part) for part in polygons(geometry)]
        oriented = parts[0] if len(parts) == 1 else MultiPolygon(parts)
        geojson = mapping(oriented)
        geojson["coordinates"] = coordinate_numbers(geojson["coordinates"])
        yield code, [name, neighbors, geojson]


def write_boundaries(rows, output):
    path = output / "boundaries-0.json.gz.b85"
    table = {code: row[:2] for code, row in rows}
    shapes = {code: row[2] for code, row in rows if row[2]}

    def encode(value):
        return json.dumps(
            value, ensure_ascii=False, separators=(",", ":")
        ).encode()

    payload = b85encode(gzip.compress(encode(shapes), mtime=0))
    if len(payload) > MAX_SOURCE_BYTES:
        raise ValueError("boundary table exceeds the source limit")
    path.write_bytes(payload)
    (output / "areas.json").write_bytes(encode(table) + b"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("county", type=Path)
    parser.add_argument("town", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    counties = boundary_rows(args.county, "COUNTY_MOI_1090820")
    towns = boundary_rows(args.town, "TOWN_MOI_1120317")
    write_boundaries(
        (*encoded_rows(counties), *encoded_rows(towns)), args.output
    )


if __name__ == "__main__":
    main()
