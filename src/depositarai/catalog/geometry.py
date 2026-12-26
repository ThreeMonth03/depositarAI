"""Check the shape that a publisher gives for a dataset, within a work limit.

A shape is GeoJSON in WGS84. A polygon that crosses itself, or whose parts or
holes overlap, is refused.
"""

import json
import math
from collections.abc import Callable, Iterable, Sequence
from functools import cached_property
from itertools import chain, pairwise
from typing import Any

from . import geometry_limits
from .geometry_limits import GeometryLimitError as _WorkLimitError
from .geometry_limits import geometry_type as _geometry_type
from .geometry_limits import sequence as _sequence

# Round up peak nanoseconds per unit from repeated single-core runs of
# polygon validity, exact segment tests and segment-index traversal.
VALIDITY_WORK_WEIGHT = 2_700
MEMBERSHIP_TEST_WEIGHT = 5_600
MEMBERSHIP_PROBE_WEIGHT = 700
GEOMETRY_WORK_BUDGET = 1_000_000_000


class Work:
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
        and edges_straddle(a, b, c, d)
    )


def edges_straddle(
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


def _self_intersects(ring: Sequence[Sequence[float]], work: Work):
    values = _sweep_positions(ring)
    ordered = sorted(
        (x, y, index, a, b) if x <= y else (y, x, index, a, b)
        for index, ((x, y), (a, b)) in enumerate(
            zip(pairwise(values), pairwise(ring), strict=True)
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


def edges_contain(
    edges: Iterable[tuple[Sequence[float], Sequence[float]]],
    point: Sequence[float],
    boundary: bool,
    work: Work,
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


def _ring(value: Any, work: Work):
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


def bounds_of(points: Sequence[Sequence[float]]):
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _diagonal(points: Sequence[Sequence[float]]):
    return [(x + y, x - y) for x, y in points]


def boxes_overlap(
    a: tuple[float, ...], b: tuple[float, ...], tolerance: float = 0
):
    return (
        a[0] <= b[2] + tolerance
        and b[0] <= a[2] + tolerance
        and a[1] <= b[3] + tolerance
        and b[1] <= a[3] + tolerance
    )


def point_segment_distance(
    point: Sequence[float], a: Sequence[float], b: Sequence[float]
):
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    t = (x * dx + y * dy) / (dx * dx + dy * dy) if a != b else 0
    t = 0 if t < 0 else (1 if t > 1 else t)
    return math.hypot(x - t * dx, y - t * dy)


def segments_near(
    a: Sequence[float],
    b: Sequence[float],
    c: Sequence[float],
    d: Sequence[float],
    tolerance: float,
):
    return (
        point_segment_distance(a, c, d) <= tolerance
        or point_segment_distance(b, c, d) <= tolerance
        or point_segment_distance(c, a, b) <= tolerance
        or point_segment_distance(d, a, b) <= tolerance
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
    west, south, east, north = segment_bounds(a, b)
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
    work: Work,
):
    for a, b in pairwise(ring):
        work.charge(VALIDITY_WORK_WEIGHT)
        if vertices := contacts.get(id(a)):
            points = sorted({tuple(a), tuple(b)} | vertices)
            for c, d in pairwise(points):
                yield _midpoint(c, d)
        else:
            yield _midpoint(a, b)


def _interior_edge(
    first: Sequence["_ValidationRing"],
    second: Sequence["_ValidationRing"],
    contacts: dict[int, set[tuple[float, ...]]],
    work: Work,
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
        self.bounds = bounds_of(points)

    @cached_property
    def blocks(self):
        # Bound consecutive groups as well as individual segments so whole
        # runs can be skipped when checking a ring against multiple neighbors.
        return [
            _edge_block(self.points[start : start + _EDGE_BLOCK_SIZE + 1])
            for start in range(0, len(self.points) - 1, _EDGE_BLOCK_SIZE)
        ]

    def contains(
        self, point: Sequence[float], work: Work, *, boundary: bool = True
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
        return edges_contain(
            edges, point, boundary, work, VALIDITY_WORK_WEIGHT
        )


def segment_bounds(a: Sequence[float], b: Sequence[float]):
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
    return bounds_of(points), [
        (segment_bounds(a, b), a, b) for a, b in pairwise(points)
    ]


def _block_candidates(
    edges: Sequence[
        tuple[tuple[float, ...], Sequence[float], Sequence[float]]
    ],
    bounds: tuple[float, ...],
    work: Work,
):
    work.charge(len(edges) * VALIDITY_WORK_WEIGHT)
    return [edge for edge in edges if boxes_overlap(edge[0], bounds)]


def _block_crossings(first: _EdgeBlock, second: _EdgeBlock, work: Work):
    work.charge(VALIDITY_WORK_WEIGHT)
    first_bounds, edges = first
    second_bounds, others = second
    if not boxes_overlap(first_bounds, second_bounds):
        return
    candidates = _block_candidates(edges, second_bounds, work)
    if not candidates:
        return
    for other_box, c, d in _block_candidates(others, first_bounds, work):
        for box, a, b in candidates:
            work.charge(VALIDITY_WORK_WEIGHT)
            if boxes_overlap(box, other_box) and edges_straddle(a, b, c, d):
                yield a, b, c, d


def _validation_crossings(
    first: _ValidationRing, second: _ValidationRing, work: Work
):
    work.charge(VALIDITY_WORK_WEIGHT)
    if not boxes_overlap(first.bounds, second.bounds):
        return
    for block in first.blocks:
        work.charge(VALIDITY_WORK_WEIGHT)
        if boxes_overlap(block[0], second.bounds):
            for other in second.blocks:
                yield from _block_crossings(block, other, work)


def _hole_crossings(
    first: Sequence[_ValidationRing],
    second: Sequence[_ValidationRing],
    work: Work,
):
    for hole in second[1:]:
        yield from _validation_crossings(first[0], hole, work)
    for hole in first[1:]:
        for ring in second:
            yield from _validation_crossings(hole, ring, work)


def _polygons_overlap(
    first: Sequence[_ValidationRing],
    second: Sequence[_ValidationRing],
    work: Work,
):
    outer, other = first[0], second[0]
    if not boxes_overlap(outer.bounds, other.bounds):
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
    work: Work,
    *,
    boundary: bool = True,
):
    outer, *holes = polygon
    return outer.contains(point, work, boundary=boundary) and not any(
        hole.contains(point, work, boundary=not boundary) for hole in holes
    )


def _holes_conflict(hole: _ValidationRing, other: _ValidationRing, work: Work):
    work.charge(VALIDITY_WORK_WEIGHT)
    return boxes_overlap(hole.bounds, other.bounds) and (
        other.contains(hole.points[0], work)
        or hole.contains(other.points[0], work)
        or next(_validation_crossings(other, hole, work), None) is not None
    )


def _polygon_with_bounds(value: Any, work: Work):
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


def _polygon(value: Any, work: Work):
    return [ring.points for ring in _polygon_with_bounds(value, work)]


def _multipolygon(value: Any, work: Work):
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


def _geometry(value: Any, work: Work, depth: int = 0):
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
    return checked_shape(raw, Work())


def checked_shape(raw: Any, work: Work):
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
