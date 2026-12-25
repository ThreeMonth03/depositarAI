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

from . import geometry_limits
from .geometry_limits import GeometryLimitError as _WorkLimitError
from .geometry_limits import geometry_type as _geometry_type
from .geometry_limits import sequence as _sequence

FIELD = "depositar_extent"
TOWNSHIPS = "depositar_township_codes"
INFERRED_COUNTY = "depositar_inferred_county"
PROVENANCE = "depositar_extent_provenance"
# Boundary builder tolerance plus rounding on the seven-decimal grid.
MEMBERSHIP_TOLERANCE = 0.0002 + 1e-7
MAX_RADIUS_KM = 50
# Round up peak nanoseconds per unit from repeated single-core runs of
# polygon validity, exact segment tests and segment-index traversal.
VALIDITY_WORK_WEIGHT = 2_700
MEMBERSHIP_TEST_WEIGHT = 5_600
MEMBERSHIP_PROBE_WEIGHT = 700
GEOMETRY_WORK_BUDGET = 1_000_000_000
DATA = Path(__file__).with_name("geo_data")
BOUNDARY_FILE = "boundaries-0.json.gz.b85"
TABLE_FILES = tuple(
    f"src/depositarai/catalog/geo_data/{name}"
    for name in (BOUNDARY_FILE, "areas.json", "regions.json")
)
UNKNOWN = {"provenance": "unknown"}


class _Work:
    def __init__(self, *, uncapped: bool = False):
        self.limit = None if uncapped else GEOMETRY_WORK_BUDGET
        self.units = 0
        self.exhausted = False

    def charge(self, units: int):
        # Reserve batches before scanning candidates, including rejected pairs.
        self.units += units
        if self.limit is not None and self.units > self.limit:
            self.exhausted = True
            raise _WorkLimitError("publisher geometry exceeds its work limit")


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


def _position(value: Any):
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        raise ValueError("invalid longitude or latitude")
    x, y = value[0], value[1]
    if (
        type(x) not in (int, float)
        or type(y) not in (int, float)
        or not -180 <= x <= 180
        or not -90 <= y <= 90
        or len(value) > 2
        and any(
            type(n) not in (int, float) or not math.isfinite(n)
            for n in value[2:]
        )
    ):
        raise ValueError("invalid longitude or latitude")
    return [x, y]


def _items(value: Any, parse: Callable[[Any], Any], minimum: int = 1):
    return [parse(item) for item in _sequence(value, minimum)]


def _line(value: Any):
    points = _items(value, _position, 2)
    if all(point == points[0] for point in points):
        raise ValueError("zero-length geometry")
    return points


def _cross(a: Sequence[float], b: Sequence[float], c: Sequence[float]):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _overlap_1d(a: float, b: float, c: float, d: float):
    if a > b:
        a, b = b, a
    if c > d:
        c, d = d, c
    return a <= d and c <= b


def _edges_intersect(
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
):
    return (
        _overlap_1d(a[0], b[0], c[0], d[0])
        and _overlap_1d(a[1], b[1], c[1], d[1])
        and _edges_straddle(a, b, c, d)
    )


def _edges_straddle(
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
):
    return (
        _cross(a, b, c) * _cross(a, b, d) <= 0
        and _cross(c, d, a) * _cross(c, d, b) <= 0
    )


def _sweep_positions(ring: Sequence[Sequence[float]]):
    # Prefer the projection with the shortest edges relative to its span.
    # Diagonal projections help with rings made up of long, slanted edges.
    xs, ys = zip(*ring, strict=True)
    if _relative_edge_span(xs) <= 3:
        return xs
    axes = (xs, ys, *zip(*_diagonal(ring), strict=True))
    return min(axes, key=_relative_edge_span)


def _relative_edge_span(values: Sequence[float]):
    span = max(values) - min(values)
    if not span:
        return math.inf
    return sum(abs(a - b) for a, b in pairwise(values)) / span


def _self_intersects(ring: Sequence[Sequence[float]], work: _Work):
    values = _sweep_positions(ring)
    ordered = sorted(
        (x, y, index, a, b) if x <= y else (y, x, index, a, b)
        for index, (x, y, a, b) in enumerate(
            zip(values, values[1:], ring, ring[1:])
        )
    )
    active = []
    for entry in ordered:
        west, _, index, a, b = entry
        work.charge(len(active) * VALIDITY_WORK_WEIGHT)
        active = [other for other in active if other[1] >= west]
        for _, _, other, c, d in active:
            if abs(index - other) in (1, len(ordered) - 1):
                continue
            if _edges_intersect(a, b, c, d):
                return True
        active.append(entry)
    return False


def _edges_contain(
    edges: Iterable[tuple[Sequence[float], Sequence[float]]],
    point: Sequence[float],
    boundary: bool,
    work: _Work,
    weight: int,
):
    x, y = point
    inside = False
    for a, b in edges:
        work.charge(weight)
        if (
            (a[1] <= y <= b[1] or b[1] <= y <= a[1])
            and (a[0] <= x <= b[0] or b[0] <= x <= a[0])
            and _cross(a, b, point) == 0
        ):
            return boundary
        if (a[1] > y) != (b[1] > y) and (
            x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]
        ):
            inside = not inside
    return inside


def _ring(value: Any, work: _Work):
    positions = _items(value, _position, 4)
    if positions[0] != positions[-1]:
        raise ValueError("unclosed ring")
    # Redundant consecutive vertices do not change the shape.
    points = [
        p for i, p in enumerate(positions) if not i or p != positions[i - 1]
    ]
    area = sum(_cross(points[0], a, b) for a, b in pairwise(points))
    if len(points) < 4 or area == 0 or _self_intersects(points, work):
        raise ValueError("invalid polygon ring")
    if max(p[0] for p in points) - min(p[0] for p in points) > 180:
        raise ValueError("ambiguous antimeridian ring")
    return points


def _bounds(points: Sequence[Sequence[float]]):
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _diagonal(points: Sequence[Sequence[float]]):
    return [(x + y, x - y) for x, y in points]


def _boxes_overlap(
    a: tuple[float, ...], b: tuple[float, ...], tolerance: float = 0
):
    return (
        a[0] <= b[2] + tolerance
        and b[0] <= a[2] + tolerance
        and a[1] <= b[3] + tolerance
        and b[1] <= a[3] + tolerance
    )


def _point_segment_distance(
    point: Sequence[float], a: Sequence[float], b: Sequence[float]
):
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    t = (x * dx + y * dy) / (dx * dx + dy * dy) if a != b else 0
    t = 0 if t < 0 else (1 if t > 1 else t)
    return math.hypot(x - t * dx, y - t * dy)


def _segments_near(
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
    tolerance: float,
):
    return (
        _point_segment_distance(a, c, d) <= tolerance
        or _point_segment_distance(b, c, d) <= tolerance
        or _point_segment_distance(c, a, b) <= tolerance
        or _point_segment_distance(d, a, b) <= tolerance
    )


def _overlapping_edges(
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
):
    ab = (_cross(a, b, c), _cross(a, b, d))
    cd = (_cross(c, d, a), _cross(c, d, b))
    if ab == cd == (0, 0):
        axis = int(a[0] == b[0])
        p, q = sorted((a[axis], b[axis]))
        r, s = sorted((c[axis], d[axis]))
        return max(p, r) < min(q, s)
    return ab[0] * ab[1] < 0 and cd[0] * cd[1] < 0


def _remember_contacts(
    contacts: dict[int, set[tuple[float, ...]]],
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
):
    west, south, east, north = _segment_bounds(a, b)
    contacts.setdefault(id(a), set()).update(
        tuple(p)
        for p in (c, d)
        if west <= p[0] <= east
        and south <= p[1] <= north
        and _cross(a, b, p) == 0
    )


def _midpoint(a: Sequence[float], b: Sequence[float]):
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def _ring_samples(
    ring: Sequence[Sequence[float]],
    contacts: dict[int, set[tuple[float, ...]]],
    work: _Work,
):
    for a, b in pairwise(ring):
        work.charge(VALIDITY_WORK_WEIGHT)
        if vertices := contacts.get(id(a)):
            points = sorted({tuple(a), tuple(b)} | vertices)
            for c, d in zip(points, points[1:]):
                yield _midpoint(c, d)
        else:
            yield _midpoint(a, b)


def _interior_edge(
    first: Sequence["_ValidationRing"],
    second: Sequence["_ValidationRing"],
    contacts: dict[int, set[tuple[float, ...]]],
    work: _Work,
):
    return any(
        _validated_inside(second, point, work, boundary=False)
        for ring in first
        for point in _ring_samples(ring.points, contacts, work)
    )


_EDGE_BLOCK_SIZE = 24


class _ValidationRing:
    def __init__(self, points: Sequence[Sequence[float]]):
        self.points = points
        self.bounds = _bounds(points)

    @cached_property
    def blocks(self):
        # Bound consecutive groups as well as individual segments so whole
        # runs can be skipped when checking a ring against multiple neighbors.
        return [
            _edge_block(self.points[start : start + _EDGE_BLOCK_SIZE + 1])
            for start in range(0, len(self.points) - 1, _EDGE_BLOCK_SIZE)
        ]

    def contains(
        self, point: Sequence[float], work: _Work, *, boundary: bool = True
    ):
        work.charge(VALIDITY_WORK_WEIGHT)
        west, south, east, north = self.bounds
        x, y = point
        if not (west <= x <= east and south <= y <= north):
            return False
        work.charge(len(self.blocks) * VALIDITY_WORK_WEIGHT)
        edges = (
            (a, b)
            for (_, bottom, right, top), block in self.blocks
            if bottom <= y <= top and x <= right
            for _, a, b in block
        )
        return _edges_contain(
            edges, point, boundary, work, VALIDITY_WORK_WEIGHT
        )


def _segment_bounds(a: Sequence[float], b: Sequence[float]):
    west, south = a
    east, north = b
    if west > east:
        west, east = east, west
    if south > north:
        south, north = north, south
    return west, south, east, north


_EdgeBlock = tuple[
    tuple[float, ...],
    list[tuple[tuple[float, ...], Sequence[float], Sequence[float]]],
]


def _edge_block(points: Sequence[Sequence[float]]) -> _EdgeBlock:
    return _bounds(points), [
        (_segment_bounds(a, b), a, b) for a, b in pairwise(points)
    ]


def _block_candidates(
    edges: Sequence[
        tuple[tuple[float, ...], Sequence[float], Sequence[float]]
    ],
    bounds: tuple[float, ...],
    work: _Work,
):
    work.charge(len(edges) * VALIDITY_WORK_WEIGHT)
    return [edge for edge in edges if _boxes_overlap(edge[0], bounds)]


def _block_crossings(first: _EdgeBlock, second: _EdgeBlock, work: _Work):
    work.charge(VALIDITY_WORK_WEIGHT)
    first_bounds, edges = first
    second_bounds, others = second
    if not _boxes_overlap(first_bounds, second_bounds):
        return
    candidates = _block_candidates(edges, second_bounds, work)
    if not candidates:
        return
    for other_box, c, d in _block_candidates(others, first_bounds, work):
        for box, a, b in candidates:
            work.charge(VALIDITY_WORK_WEIGHT)
            if _boxes_overlap(box, other_box) and _edges_straddle(a, b, c, d):
                yield a, b, c, d


def _validation_crossings(
    first: _ValidationRing, second: _ValidationRing, work: _Work
):
    work.charge(VALIDITY_WORK_WEIGHT)
    if not _boxes_overlap(first.bounds, second.bounds):
        return
    for block in first.blocks:
        work.charge(VALIDITY_WORK_WEIGHT)
        if _boxes_overlap(block[0], second.bounds):
            for other in second.blocks:
                yield from _block_crossings(block, other, work)


def _hole_crossings(
    first: Sequence[_ValidationRing],
    second: Sequence[_ValidationRing],
    work: _Work,
):
    for hole in second[1:]:
        yield from _validation_crossings(first[0], hole, work)
    for hole in first[1:]:
        for ring in second:
            yield from _validation_crossings(hole, ring, work)


def _polygons_overlap(
    first: Sequence[_ValidationRing],
    second: Sequence[_ValidationRing],
    work: _Work,
):
    outer, other = first[0], second[0]
    if not _boxes_overlap(outer.bounds, other.bounds):
        return False
    crossings = chain(
        _validation_crossings(outer, other, work),
        _hole_crossings(first, second, work),
    )
    first_contacts, second_contacts = {}, {}
    for a, b, c, d in crossings:
        if _overlapping_edges(a, b, c, d):
            return True
        _remember_contacts(first_contacts, a, b, c, d)
        _remember_contacts(second_contacts, c, d, a, b)
    if first_contacts:
        return _interior_edge(
            first, second, first_contacts, work
        ) or _interior_edge(second, first, second_contacts, work)
    return _validated_inside(
        first, second[0].points[0], work
    ) or _validated_inside(second, first[0].points[0], work)


def _validated_inside(
    polygon: Sequence[_ValidationRing],
    point: Sequence[float],
    work: _Work,
    *,
    boundary: bool = True,
):
    outer, *holes = polygon
    return outer.contains(point, work, boundary=boundary) and not any(
        hole.contains(point, work, boundary=not boundary) for hole in holes
    )


def _holes_conflict(
    hole: _ValidationRing, other: _ValidationRing, work: _Work
):
    work.charge(VALIDITY_WORK_WEIGHT)
    return _boxes_overlap(hole.bounds, other.bounds) and (
        other.contains(hole.points[0], work)
        or hole.contains(other.points[0], work)
        or next(_validation_crossings(other, hole, work), None) is not None
    )


def _polygon_with_bounds(value: Any, work: _Work):
    outer, *items = _sequence(value)
    outer = _ValidationRing(_ring(outer, work))
    holes = []
    for item in items:
        hole = _ValidationRing(_ring(item, work))
        if (
            not outer.contains(hole.points[0], work, boundary=False)
            or next(_validation_crossings(outer, hole, work), None) is not None
            or any(_holes_conflict(hole, other, work) for other in holes)
        ):
            raise ValueError("invalid polygon hole")
        holes.append(hole)
    return [outer, *holes]


def _polygon(value: Any, work: _Work):
    return [ring.points for ring in _polygon_with_bounds(value, work)]


def _multipolygon(value: Any, work: _Work):
    parts = _items(value, lambda part: _polygon_with_bounds(part, work))
    ordered = sorted(parts, key=lambda part: part[0].bounds[0])
    active = []
    for part in ordered:
        west = part[0].bounds[0]
        work.charge(len(active) * VALIDITY_WORK_WEIGHT)
        active = [other for other in active if other[0].bounds[2] >= west]
        if any(_polygons_overlap(part, other, work) for other in active):
            raise ValueError("overlapping multipolygon parts")
        active.append(part)
    return [[ring.points for ring in part] for part in parts]


_COORDINATES = {
    "Point": _position,
    "MultiPoint": lambda value: _items(value, _position),
    "LineString": _line,
    "MultiLineString": lambda value: _items(value, _line),
}


def _geometry(value: Any, work: _Work, depth: int = 0):
    name = _geometry_type(value, depth)
    if name == "GeometryCollection":
        return {
            "type": name,
            "geometries": _items(
                value.get("geometries"),
                lambda item: _geometry(item, work, depth + 1),
            ),
        }
    coordinates = value.get("coordinates")
    if name == "Polygon":
        points = _polygon(coordinates, work)
    elif name == "MultiPolygon":
        points = _multipolygon(coordinates, work)
    else:
        points = _COORDINATES[name](coordinates)
    return {"type": name, "coordinates": points}


_GEOMETRY_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    OverflowError,
    RecursionError,
)


def publisher_complexity(raw: Any):
    """Count parts, peak holes per polygon and total positions."""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return geometry_limits.complexity(value)
    except _GEOMETRY_ERRORS:
        return None


def publisher_shape(raw: Any):
    return _publisher_shape(raw, _Work())


def _publisher_shape(raw: Any, work: _Work):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        _, _, positions = geometry_limits.complexity(
            value, enforce_budget=True
        )
        # Reserve coordinate validation before materializing the shape.
        work.charge(positions * VALIDITY_WORK_WEIGHT)
        return _geometry(value, work)
    except _WorkLimitError:
        work.exhausted = True
        return None
    except _GEOMETRY_ERRORS:
        return None


def publisher_work(raw: Any, *, uncapped: bool = False):
    """Return weighted units charged and whether a limit stopped work."""
    work = _Work(uncapped=uncapped)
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


def _publisher_extent(raw: Any, codes: Sequence[str] | None, work: _Work):
    shape = _publisher_shape(raw, work)
    if shape is None:
        return None
    try:
        if codes is None:
            codes = _intersecting_townships(shape, MEMBERSHIP_TOLERANCE, work)
        return _shaped_extent("geometry", shape, codes)
    except _WorkLimitError:
        return None


def dataset_extent(
    raw_spatial: Any,
    regions: Iterable[Mapping[str, str]],
    *,
    publisher_codes: Sequence[str] | None = None,
):
    """Return the legacy extent and flag invalid publisher geometry."""
    if raw_spatial is not None and raw_spatial != "":
        if extent := _publisher_extent(raw_spatial, publisher_codes, _Work()):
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


def _bbox_shape(box: tuple[float, ...]):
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
    return _bounds(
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
    work = _Work()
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
        if box is not None and not _boxes_overlap(
            box, _shape_bounds(extent["shape"]), tolerance=0.001
        ):
            issues.append("disjoint_bbox")
        return extent, issues
    if box is not None:
        extent = _shaped_extent("bbox_derived", _bbox_shape(box), shape_codes)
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

    def nearby(self, box: tuple[float, ...], tolerance: float, work: _Work):
        pending: list[_BoxIndex[_Item]] = [self]
        while pending:
            node = pending.pop()
            work.charge(MEMBERSHIP_PROBE_WEIGHT)
            if not _boxes_overlap(box, node.bounds, tolerance):
                continue
            if node.children:
                left, right = node.children
                pending.extend((right, left))
                continue
            work.charge(len(node.entries) * MEMBERSHIP_PROBE_WEIGHT)
            for entry in node.entries:
                if _boxes_overlap(box, entry[0], tolerance):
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
        self.bounds = _bounds(points)

    @cached_property
    def segments(self):
        return _box_index(
            [(_segment_bounds(a, b), (a, b)) for a, b in pairwise(self.points)]
        )

    def contains(self, point: Sequence[float], boundary: bool, work: _Work):
        work.charge(MEMBERSHIP_PROBE_WEIGHT)
        west, south, east, north = self.bounds
        x, y = point
        if not (west <= x <= east and south <= y <= north):
            return False
        ray = (x, y, east, y)
        edges = (edge for _, edge in self.segments.nearby(ray, 0, work))
        return _edges_contain(
            edges, point, boundary, work, MEMBERSHIP_TEST_WEIGHT
        )


def _membership_rings(polygon: Sequence[Sequence[Sequence[float]]]):
    return tuple(_MembershipRing(ring) for ring in polygon)


def _membership_contains(
    rings: Sequence[_MembershipRing], point: Sequence[float], work: _Work
):
    outer, *holes = rings
    return outer.contains(point, True, work) and not any(
        hole.contains(point, False, work) for hole in holes
    )


def _point_near_town(
    point: Sequence[float],
    town: Sequence[_MembershipRing],
    tolerance: float,
    work: _Work,
):
    box = (*point, *point)
    # Allow rounding in the distance predicate at the edge of the box.
    search_tolerance = tolerance + math.ulp(360)
    for ring in town:
        work.charge(MEMBERSHIP_PROBE_WEIGHT)
        if not _boxes_overlap(box, ring.bounds, search_tolerance):
            continue
        for _, (a, b) in ring.segments.nearby(box, search_tolerance, work):
            work.charge(MEMBERSHIP_TEST_WEIGHT)
            if _point_segment_distance(point, a, b) <= tolerance:
                return True
    return False


def _rings_intersect(
    first: _MembershipRing,
    second: _MembershipRing,
    tolerance: float,
    work: _Work,
):
    work.charge(MEMBERSHIP_PROBE_WEIGHT)
    if not _boxes_overlap(first.bounds, second.bounds, tolerance):
        return False
    for box, (a, b) in first.segments.nearby(second.bounds, tolerance, work):
        for other, (c, d) in second.segments.nearby(box, tolerance, work):
            work.charge(MEMBERSHIP_TEST_WEIGHT)
            if (
                _boxes_overlap(box, other) and _edges_straddle(a, b, c, d)
            ) or (tolerance and _segments_near(a, b, c, d, tolerance)):
                return True
    return False


def _intersects(
    line: Sequence[Sequence[float]],
    rings: Sequence[_MembershipRing],
    town: Sequence[_MembershipRing],
    tolerance: float,
    work: _Work,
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
    return _intersecting_townships(shape, tolerance, _Work(uncapped=True))


def _intersecting_townships(
    shape: Mapping[str, Any], tolerance: float, work: _Work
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
