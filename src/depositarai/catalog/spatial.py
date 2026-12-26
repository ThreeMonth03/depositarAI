"""Dataset extents in WGS84 longitude/latitude order."""

import gzip
import json
import math
from base64 import b85decode
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cached_property, lru_cache
from itertools import chain, pairwise
from operator import itemgetter
from pathlib import Path
from types import MappingProxyType
from typing import Any, Generic, TypeVar

from .geometry import (
    MEMBERSHIP_PROBE_WEIGHT,
    MEMBERSHIP_TEST_WEIGHT,
    Work,
    bounds_of,
    boxes_overlap,
    checked_shape,
    edges_contain,
    edges_straddle,
    point_segment_distance,
    segment_bounds,
    segments_near,
)
from .geometry_limits import GeometryLimitError

FIELD = "depositar_extent"
TOWNSHIPS = "depositar_township_codes"
INFERRED_COUNTY = "depositar_inferred_county"
PROVENANCE = "depositar_extent_provenance"
# Boundary builder tolerance plus rounding on the seven-decimal grid.
MEMBERSHIP_TOLERANCE = 0.0002 + 1e-7
MAX_RADIUS_KM = 50
DATA = Path(__file__).with_name("geo_data")
BOUNDARY_FILE = "boundaries-0.json.gz.b85"
TABLE_FILES = tuple(
    f"src/depositarai/catalog/geo_data/{name}"
    for name in (BOUNDARY_FILE, "areas.json", "regions.json")
)
UNKNOWN = {"provenance": "unknown"}


@lru_cache(maxsize=1)
def boundaries():
    archive = b85decode((DATA / BOUNDARY_FILE).read_bytes())
    result = json.loads(gzip.decompress(archive))
    if len(result) != 368:
        raise ValueError("incomplete administrative boundaries")
    return result


@lru_cache(maxsize=1)
def areas():
    return json.loads((DATA / "areas.json").read_text(encoding="utf-8"))


def county_selection(key: str):
    kind, _, code = key.partition(":")
    if kind in ("county", "prefer") and len(code) == 5:
        return code
    return None


def checked_codes(value: Any):
    if (
        type(value) is not list
        or any(
            type(code) is not str or len(code) != 8 or code not in areas()
            for code in value
        )
        or value != sorted(set(value))
    ):
        raise ValueError("invalid township memberships")
    return value


def freeze_extent(value: Any):
    if isinstance(value, dict):
        return MappingProxyType(
            {key: freeze_extent(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(freeze_extent(item) for item in value)
    return value


def publisher_work(raw: Any, *, uncapped: bool = False):
    """Return weighted units charged and whether a limit stopped work."""
    work = Work(uncapped=uncapped)
    _publisher_extent(raw, None, work)
    return work.units, work.exhausted


def townships(codes: Iterable[str]):
    counties = _county_towns()
    return sorted(
        {town for code in codes for town in counties.get(code, (code,))}
    )


@lru_cache(maxsize=1)
def _county_towns():
    table = {code: [] for code in areas() if len(code) == 5}
    for code in areas():
        if len(code) == 8:
            table[code[:5]].append(code)
    return table


def region_codes(regions: Iterable[Mapping[str, str]]):
    from .regions import current_place_code

    return townships(
        current_place_code(row["town_code"] or row["county_code"])
        for row in regions
    )


def _shaped_extent(
    provenance: str, shape: Mapping[str, Any], codes: Sequence[str] | None
):
    return {
        "provenance": provenance,
        "shape": shape,
        "codes": intersecting_townships(shape) if codes is None else codes,
    }


def _publisher_extent(raw: Any, codes: Sequence[str] | None, work: Work):
    shape = checked_shape(raw, work)
    if shape is None:
        return None
    try:
        if codes is None:
            codes = _intersecting_townships(shape, MEMBERSHIP_TOLERANCE, work)
        return _shaped_extent("geometry", shape, codes)
    except GeometryLimitError:
        return None


def dataset_extent(
    raw_spatial: Any,
    regions: Iterable[Mapping[str, str]],
    *,
    publisher_codes: Sequence[str] | None = None,
):
    """Return the legacy extent and flag invalid publisher geometry."""
    if raw_spatial is not None and raw_spatial != "":
        if extent := _publisher_extent(raw_spatial, publisher_codes, Work()):
            return extent, False
        return UNKNOWN, True
    if codes := region_codes(regions):
        return {"provenance": "inferred_region", "codes": codes}, False
    return UNKNOWN, False


def _bbox_coordinates(raw: Mapping[str, Any]):
    values: list[Any] = [
        raw.get(key) for key in ("x_min", "y_min", "x_max", "y_max")
    ]
    if any(value is None or value == "" for value in values):
        return None
    if any(isinstance(value, bool) for value in values):
        raise ValueError("invalid publisher bbox")
    west, south, east, north = map(float, values)
    if (
        not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90)
        or (west, south, east, north) in ((0, 0, 0, 0), (-180, -90, 180, 90))
        or east - west > 180
    ):
        raise ValueError("invalid publisher bbox")
    return west or 0.0, south or 0.0, east or 0.0, north or 0.0


def bbox_shape(box: tuple[float, ...]):
    west, south, east, north = box
    if west == east and south == north:
        return {"type": "Point", "coordinates": [west, south]}
    if west == east or south == north:
        return {
            "type": "LineString",
            "coordinates": [[west, south], [east, north]],
        }
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [west, south],
                [east, south],
                [east, north],
                [west, north],
                [west, south],
            ]
        ],
    }


def _shape_bounds(shape: Mapping[str, Any]):
    return bounds_of(
        [
            point
            for line, polygon in _parts(shape)
            for point in (polygon[0] if polygon else line)
        ]
    )


def catalog_extent(
    source: Mapping[str, Any],
    *,
    shape_codes: Sequence[str] | None = None,
    on_budget_fallback: Callable[[], None] | None = None,
):
    """Return the shape of the publisher, or the box if there is no shape."""
    raw = source.get("spatial")
    work = Work()
    extent = (
        _publisher_extent(raw, shape_codes, work)
        if raw is not None and raw != ""
        else None
    )
    if work.exhausted and on_budget_fallback is not None:
        on_budget_fallback()
    issues = []
    if extent is None and raw is not None and raw != "":
        issues.append("invalid_geometry")
    try:
        box = _bbox_coordinates(source)
    except (ValueError, TypeError, OverflowError):
        issues.append("invalid_bbox")
        box = None

    if extent is not None:
        if box is not None and not boxes_overlap(
            box, _shape_bounds(extent["shape"]), tolerance=0.001
        ):
            issues.append("disjoint_bbox")
        return extent, issues
    if box is not None:
        extent = _shaped_extent("bbox_derived", bbox_shape(box), shape_codes)
        return extent, issues
    return UNKNOWN, issues


def places_extent(issues: Sequence[str], regions: Iterable[Mapping[str, str]]):
    """Use the towns in the text if the publisher gave no shape and no box."""
    if "invalid_geometry" not in issues and (codes := region_codes(regions)):
        return {"provenance": "inferred_region", "codes": codes}
    return UNKNOWN


def point_townships(point: Sequence[float], counties: set[str]):
    """Return the towns at a point, if they are in one of the counties."""
    shape = {"type": "Point", "coordinates": [*point]}
    return [
        code
        for code in intersecting_townships(shape)
        if not counties or code[:5] in counties
    ]


def points_extent(
    points: Mapping[tuple[float, float], list[str]], named: Sequence[str]
):
    """Use points from the files, and keep the towns that the text names.

    :param points: The towns at each point.
    """
    places = [[*point] for point in sorted(points)]
    shape = (
        {"type": "MultiPoint", "coordinates": places}
        if len(places) > 1
        else {"type": "Point", "coordinates": places[0]}
    )
    codes = sorted({*named, *chain.from_iterable(points.values())})
    return _shaped_extent("file_coordinates", shape, codes)


@lru_cache(maxsize=1)
def regions():
    return json.loads((DATA / "regions.json").read_text(encoding="utf-8"))


_Item = TypeVar("_Item")
_BoxEntry = tuple[tuple[float, ...], _Item]
Town = tuple[str, Sequence["_MembershipRing"]]
TownEntry = _BoxEntry[Town]


@lru_cache(maxsize=1)
def _town_polygons():
    entries: list[TownEntry] = [
        (rings[0].bounds, (code, rings))
        for code, shape in boundaries().items()
        for _, part in _parts(shape)
        for rings in (_membership_rings(part),)
    ]
    return _box_index(entries)


def _cover_boxes(boxes: Iterable[tuple[float, ...]]):
    west, south, east, north = zip(*boxes, strict=True)
    return min(west), min(south), max(east), max(north)


def _box_index(entries: list[_BoxEntry[_Item]]):
    # Sort once by west edge, then group adjacent boxes into enclosing nodes.
    entries.sort(key=itemgetter(0))
    return _BoxIndex(entries)


class _BoxIndex(Generic[_Item]):
    def __init__(self, entries: list[_BoxEntry[_Item]]):
        self.children = ()
        self.entries: Sequence[_BoxEntry[_Item]] = entries
        if len(entries) > 12:
            middle = len(entries) // 2
            self.children = (
                _BoxIndex(entries[:middle]),
                _BoxIndex(entries[middle:]),
            )
            self.entries = ()
            self.bounds = _cover_boxes(child.bounds for child in self.children)
        else:
            self.bounds = _cover_boxes(box for box, _ in entries)

    def nearby(self, box: tuple[float, ...], tolerance: float, work: Work):
        pending: list[_BoxIndex[_Item]] = [self]
        while pending:
            node = pending.pop()
            work.charge(MEMBERSHIP_PROBE_WEIGHT)
            if not boxes_overlap(box, node.bounds, tolerance):
                continue
            if node.children:
                left, right = node.children
                pending.extend((right, left))
                continue
            work.charge(len(node.entries) * MEMBERSHIP_PROBE_WEIGHT)
            for entry in node.entries:
                if boxes_overlap(box, entry[0], tolerance):
                    yield entry


def _parts(shape: Mapping[str, Any]):
    kind = shape["type"]
    if kind == "GeometryCollection":
        for child in shape["geometries"]:
            yield from _parts(child)
    elif kind.startswith("Multi"):
        for part in shape["coordinates"]:
            yield from _parts({"type": kind[5:], "coordinates": part})
    elif kind == "Polygon":
        yield (), shape["coordinates"]
    else:
        points = (
            [shape["coordinates"]] if kind == "Point" else shape["coordinates"]
        )
        yield points, ()


class _MembershipRing:
    def __init__(self, points: Sequence[Sequence[float]]):
        self.points = points
        self.bounds = bounds_of(points)

    @cached_property
    def segments(self):
        return _box_index(
            [(segment_bounds(a, b), (a, b)) for a, b in pairwise(self.points)]
        )

    def contains(self, point: Sequence[float], boundary: bool, work: Work):
        work.charge(MEMBERSHIP_PROBE_WEIGHT)
        west, south, east, north = self.bounds
        x, y = point
        if not (west <= x <= east and south <= y <= north):
            return False
        ray = (x, y, east, y)
        edges = (edge for _, edge in self.segments.nearby(ray, 0, work))
        return edges_contain(
            edges, point, boundary, work, MEMBERSHIP_TEST_WEIGHT
        )


def _membership_rings(polygon: Sequence[Sequence[Sequence[float]]]):
    return tuple(_MembershipRing(ring) for ring in polygon)


def _membership_contains(
    rings: Sequence[_MembershipRing], point: Sequence[float], work: Work
):
    outer, *holes = rings
    return outer.contains(point, True, work) and not any(
        hole.contains(point, False, work) for hole in holes
    )


def _point_near_town(
    point: Sequence[float],
    town: Sequence[_MembershipRing],
    tolerance: float,
    work: Work,
):
    box = (*point, *point)
    # Allow rounding in the distance predicate at the edge of the box.
    search_tolerance = tolerance + math.ulp(360)
    for ring in town:
        work.charge(MEMBERSHIP_PROBE_WEIGHT)
        if not boxes_overlap(box, ring.bounds, search_tolerance):
            continue
        for _, (a, b) in ring.segments.nearby(box, search_tolerance, work):
            work.charge(MEMBERSHIP_TEST_WEIGHT)
            if point_segment_distance(point, a, b) <= tolerance:
                return True
    return False


def _rings_intersect(
    first: _MembershipRing,
    second: _MembershipRing,
    tolerance: float,
    work: Work,
):
    work.charge(MEMBERSHIP_PROBE_WEIGHT)
    if not boxes_overlap(first.bounds, second.bounds, tolerance):
        return False
    for box, (a, b) in first.segments.nearby(second.bounds, tolerance, work):
        for other, (c, d) in second.segments.nearby(box, tolerance, work):
            work.charge(MEMBERSHIP_TEST_WEIGHT)
            if (boxes_overlap(box, other) and edges_straddle(a, b, c, d)) or (
                tolerance and segments_near(a, b, c, d, tolerance)
            ):
                return True
    return False


def _intersects(
    line: Sequence[Sequence[float]],
    rings: Sequence[_MembershipRing],
    town: Sequence[_MembershipRing],
    tolerance: float,
    work: Work,
):
    if not line and _membership_contains(rings, town[0].points[0], work):
        return True
    point = rings[0].points[0]
    if _membership_contains(town, point, work):
        return True
    if len(line) == 1:
        return bool(tolerance) and _point_near_town(
            point, town, tolerance, work
        )
    return any(
        _rings_intersect(ring, edge, tolerance, work)
        for ring in rings
        for edge in town
    )


def intersecting_townships(
    shape: Mapping[str, Any], *, tolerance: float = MEMBERSHIP_TOLERANCE
):
    return _intersecting_townships(shape, tolerance, Work(uncapped=True))


def _intersecting_townships(
    shape: Mapping[str, Any], tolerance: float, work: Work
):
    matches = set()
    towns = _town_polygons()
    for line, polygon in _parts(shape):
        rings = _membership_rings(polygon or (line,))
        box = rings[0].bounds
        for _, (code, town) in towns.nearby(box, tolerance, work):
            if code not in matches and _intersects(
                line, rings, town, tolerance, work
            ):
                matches.add(code)
    return sorted(matches)


def township_coverage(shape: Mapping[str, Any]):
    """Split towns touching a convex search polygon into whole and partial.

    Every part of a multi-polygon must fit, including its outlying islands.
    The catalog's tolerance for assigning a point to a town does not apply
    to the boundary of the user's search.
    """
    work = Work(uncapped=True)
    touching = _intersecting_townships(shape, 0, work)
    if not touching:
        return frozenset(), frozenset()
    rings = _membership_rings(shape["coordinates"])
    incomplete = set()
    # Check all parts, including those outside the search's bounding box.
    for code in touching:
        for _, part in _parts(boundaries()[code]):
            if not part or not all(
                _membership_contains(rings, point, work) for point in part[0]
            ):
                incomplete.add(code)
                break
    # A place inferred from text can lie anywhere in the named town.
    # A whole town proves a match even if another town is only partial.
    # A partial town alone leaves the place unknown, so the dataset stays.
    # Publisher geometry only needs to intersect the search area.
    return frozenset(touching).difference(incomplete), frozenset(incomplete)


def valid_radius(radius: float):
    return math.isfinite(radius) and radius >= 0.001


def coordinate_area(lon: float, lat: float, radius: float | None):
    """Accept a coordinate only where the official township table covers it."""
    if radius is not None and not valid_radius(radius):
        return None
    lon, lat = round(lon, 7), round(lat, 7)
    matches = intersecting_townships(
        {"type": "Point", "coordinates": [lon, lat]}, tolerance=0
    )
    if radius is None:
        return "near:" + matches[0] if len(matches) == 1 else None
    if matches:
        return f"radius:{lon:.7f},{lat:.7f},{min(radius, MAX_RADIUS_KM):.6f}"
    return None


def _circle(lon: float, lat: float, radius: float):
    # A fixed geodesic approximation with a 2-degree bearing step.
    lon, lat = math.radians(lon), math.radians(lat)
    angle = radius / 6371.0088
    points = []
    for degree in range(0, 360, 2):
        bearing = math.radians(degree)
        y = math.asin(
            math.sin(lat) * math.cos(angle)
            + math.cos(lat) * math.sin(angle) * math.cos(bearing)
        )
        x = lon + math.atan2(
            math.sin(bearing) * math.sin(angle) * math.cos(lat),
            math.cos(angle) - math.sin(lat) * math.sin(y),
        )
        points.append([round(math.degrees(x), 7), round(math.degrees(y), 7)])
    points.reverse()
    return {"type": "Polygon", "coordinates": [[*points, points[0]]]}


def area_definition(key: str) -> tuple[str, Any]:
    """Return an area's label and either township codes or a WGS84 circle."""
    kind, _, value = key.partition(":")
    if kind == "radius":
        lon, lat, radius = map(float, value.split(","))
        if key != coordinate_area(lon, lat, radius):
            raise ValueError("invalid Taiwan radius")
        label = f"座標 {lon:g}, {lat:g} 周圍 {radius:g} 公里"
        if radius == MAX_RADIUS_KM:
            label += f"（搜尋上限為 {MAX_RADIUS_KM} 公里）"
        return label, _circle(lon, lat, radius)
    table = areas()
    if kind == "region":
        codes = regions()[value]
        label = value + "（" + "、".join(table[c][0] for c in codes) + "）"
    elif kind == "near":
        from .regions import current_place_code

        value = current_place_code(value)
        name, neighbors = table[value]
        codes = [value, *neighbors]
        label = "、".join(table[c][0] for c in codes) if neighbors else name
        label = f"{area_name(value)}附近（{label}）"
    else:
        raise ValueError("unknown area")
    return label, townships(codes)


def area_name(code: str):
    table = areas()
    return (table[code[:5]][0] if len(code) == 8 else "") + table[code][0]
