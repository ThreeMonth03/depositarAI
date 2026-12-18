"""Dataset extents in WGS84 longitude/latitude order."""

import gzip
import json
import math
from base64 import b85decode
from functools import cached_property, lru_cache
from itertools import chain, pairwise
from operator import itemgetter
from pathlib import Path
from types import MappingProxyType

FIELD = "depositar_extent"
TOWNSHIPS = "depositar_township_codes"
INFERRED_COUNTY = "depositar_inferred_county"
PROVENANCE = "depositar_extent_provenance"
# Boundary builder tolerance plus rounding on the seven-decimal grid.
MEMBERSHIP_TOLERANCE = 0.0002 + 1e-7
MAX_RADIUS_KM = 50
MAX_GEOMETRY_PARTS = 2_048
MAX_POLYGON_HOLES = 256
MAX_GEOMETRY_POSITIONS = 16_384
MAX_GEOMETRY_COMPONENTS = 128
MAX_GEOMETRY_ORDINATES = 4 * MAX_GEOMETRY_POSITIONS
MAX_GEOMETRY_CHARS = 512_000
# Round up peak nanoseconds per unit from repeated single-core runs of
# polygon validity, exact segment tests and segment-index traversal.
VALIDITY_WORK_WEIGHT = 2_700
MEMBERSHIP_TEST_WEIGHT = 5_600
MEMBERSHIP_PROBE_WEIGHT = 700
GEOMETRY_WORK_BUDGET = 1_000_000_000
DATA = Path(__file__).with_name("geo_data")
BOUNDARY_FILE = "boundaries-0.json.gz.b85"
TABLE_FILES = tuple(
    f"search/catalog/geo_data/{name}"
    for name in (BOUNDARY_FILE, "areas.json", "regions.json")
)
UNKNOWN = {"provenance": "unknown"}


class _WorkLimitError(ValueError):
    """The publisher geometry used its deterministic work budget."""


class _Work:
    def __init__(self, *, uncapped=False):
        self.limit = None if uncapped else GEOMETRY_WORK_BUDGET
        self.units = 0
        self.exhausted = False
        self.components = 0
        self.ordinates = 0

    def admit(self, *, components=0, ordinates=0):
        self.components += components
        self.ordinates += ordinates
        if (
            self.components > MAX_GEOMETRY_COMPONENTS
            or self.ordinates > MAX_GEOMETRY_ORDINATES
        ):
            raise _WorkLimitError("publisher geometry exceeds its size limit")

    def charge(self, units):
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


def county_selection(key):
    kind, _, code = key.partition(":")
    if kind in ("county", "prefer") and len(code) == 5:
        return code
    return None


def checked_codes(value):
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


def freeze_extent(value):
    if isinstance(value, dict):
        return MappingProxyType(
            {key: freeze_extent(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(freeze_extent(item) for item in value)
    return value


def _position(value):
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


def _sequence(value, minimum=1):
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise ValueError("empty or incomplete geometry")
    return value


def _items(value, parse, minimum=1):
    return [parse(item) for item in _sequence(value, minimum)]


def _line(value):
    points = _items(value, _position, 2)
    if all(point == points[0] for point in points):
        raise ValueError("zero-length geometry")
    return points


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _overlap_1d(a, b, c, d):
    if a > b:
        a, b = b, a
    if c > d:
        c, d = d, c
    return a <= d and c <= b


def _edges_intersect(a, b, c, d):
    return (
        _overlap_1d(a[0], b[0], c[0], d[0])
        and _overlap_1d(a[1], b[1], c[1], d[1])
        and _edges_straddle(a, b, c, d)
    )


def _edges_straddle(a, b, c, d):
    return (
        _cross(a, b, c) * _cross(a, b, d) <= 0
        and _cross(c, d, a) * _cross(c, d, b) <= 0
    )


def _sweep_positions(ring):
    # Prefer the projection with the shortest edges relative to its span.
    # Diagonal projections help with rings made up of long, slanted edges.
    xs, ys = zip(*ring, strict=True)
    if _relative_edge_span(xs) <= 3:
        return xs
    axes = (xs, ys, *zip(*_diagonal(ring), strict=True))
    return min(axes, key=_relative_edge_span)


def _relative_edge_span(values):
    span = max(values) - min(values)
    if not span:
        return math.inf
    return sum(abs(a - b) for a, b in pairwise(values)) / span


def _self_intersects(ring, work):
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


def ring_contains(ring, point, *, boundary=True):
    return _edges_contain(
        pairwise(ring),
        point,
        boundary,
        _Work(uncapped=True),
        VALIDITY_WORK_WEIGHT,
    )


def _edges_contain(edges, point, boundary, work, weight):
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
        if (a[1] > y) != (b[1] > y):
            if x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
                inside = not inside
    return inside


def _ring(value, work):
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


def _bounds(points):
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _diagonal(points):
    return [(x + y, x - y) for x, y in points]


def _boxes_overlap(a, b, tolerance: float = 0):
    return (
        a[0] <= b[2] + tolerance
        and b[0] <= a[2] + tolerance
        and a[1] <= b[3] + tolerance
        and b[1] <= a[3] + tolerance
    )


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    t = (x * dx + y * dy) / (dx * dx + dy * dy) if a != b else 0
    t = 0 if t < 0 else (1 if t > 1 else t)
    return math.hypot(x - t * dx, y - t * dy)


def _segments_near(a, b, c, d, tolerance):
    return (
        _point_segment_distance(a, c, d) <= tolerance
        or _point_segment_distance(b, c, d) <= tolerance
        or _point_segment_distance(c, a, b) <= tolerance
        or _point_segment_distance(d, a, b) <= tolerance
    )


def _overlapping_edges(a, b, c, d):
    ab = (_cross(a, b, c), _cross(a, b, d))
    cd = (_cross(c, d, a), _cross(c, d, b))
    if ab == cd == (0, 0):
        axis = int(a[0] == b[0])
        p, q = sorted((a[axis], b[axis]))
        r, s = sorted((c[axis], d[axis]))
        return max(p, r) < min(q, s)
    return ab[0] * ab[1] < 0 and cd[0] * cd[1] < 0


def _remember_contacts(contacts, a, b, c, d):
    west, south, east, north = _segment_bounds(a, b)
    contacts.setdefault(id(a), set()).update(
        tuple(p)
        for p in (c, d)
        if west <= p[0] <= east
        and south <= p[1] <= north
        and _cross(a, b, p) == 0
    )


def _midpoint(a, b):
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def _ring_samples(ring, contacts, work):
    for a, b in pairwise(ring):
        work.charge(VALIDITY_WORK_WEIGHT)
        if vertices := contacts.get(id(a)):
            points = sorted({tuple(a), tuple(b)} | vertices)
            for c, d in zip(points, points[1:]):
                yield _midpoint(c, d)
        else:
            yield _midpoint(a, b)


def _interior_edge(first, second, contacts, work):
    return any(
        _validated_inside(second, point, work, boundary=False)
        for ring in first
        for point in _ring_samples(ring.points, contacts, work)
    )


_EDGE_BLOCK_SIZE = 24


class _ValidationRing:
    def __init__(self, points):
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

    def contains(self, point, work, *, boundary=True):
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


def _segment_bounds(a, b):
    west, south = a
    east, north = b
    if west > east:
        west, east = east, west
    if south > north:
        south, north = north, south
    return west, south, east, north


def _edge_block(points):
    return _bounds(points), [
        (_segment_bounds(a, b), a, b) for a, b in pairwise(points)
    ]


def _block_candidates(edges, bounds, work):
    work.charge(len(edges) * VALIDITY_WORK_WEIGHT)
    return [edge for edge in edges if _boxes_overlap(edge[0], bounds)]


def _block_crossings(first, second, work):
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


def _validation_crossings(first, second, work):
    work.charge(VALIDITY_WORK_WEIGHT)
    if not _boxes_overlap(first.bounds, second.bounds):
        return
    for block in first.blocks:
        work.charge(VALIDITY_WORK_WEIGHT)
        if _boxes_overlap(block[0], second.bounds):
            for other in second.blocks:
                yield from _block_crossings(block, other, work)


def _hole_crossings(first, second, work):
    for hole in second[1:]:
        yield from _validation_crossings(first[0], hole, work)
    for hole in first[1:]:
        for ring in second:
            yield from _validation_crossings(hole, ring, work)


def _polygons_overlap(first, second, work):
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


def _validated_inside(polygon, point, work, *, boundary=True):
    outer, *holes = polygon
    return outer.contains(point, work, boundary=boundary) and not any(
        hole.contains(point, work, boundary=not boundary) for hole in holes
    )


def _holes_conflict(hole, other, work):
    work.charge(VALIDITY_WORK_WEIGHT)
    return _boxes_overlap(hole.bounds, other.bounds) and (
        other.contains(hole.points[0], work)
        or hole.contains(other.points[0], work)
        or next(_validation_crossings(other, hole, work), None) is not None
    )


def _polygon_with_bounds(value, work):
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


def _polygon(value, work):
    return [ring.points for ring in _polygon_with_bounds(value, work)]


def _multipolygon(value, work):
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


def _geometry_type(value, depth) -> str:
    if not isinstance(value, dict) or "crs" in value or depth > 4:
        raise ValueError("expected a WGS84 geometry")
    if isinstance(name := value.get("type"), str):
        return name
    raise TypeError("expected a string geometry type")


def _publisher_parts(value, depth=0, *, work=None):
    name = _geometry_type(value, depth)
    if work is not None:
        work.admit(components=1)
    if name == "GeometryCollection":
        for item in _sequence(value.get("geometries")):
            yield from _publisher_parts(item, depth + 1, work=work)
        return
    if name not in _COORDINATES and name not in ("Polygon", "MultiPolygon"):
        raise ValueError("unsupported geometry type")
    coordinates = value.get("coordinates")
    if name.startswith("Multi"):
        if work is not None:
            work.admit(components=1)
        for part in _sequence(coordinates):
            yield name[5:], part
    else:
        yield name, coordinates


def _part_complexity(name, coordinates, enforce_budget):
    if name == "Point":
        _sequence(coordinates, 2)
        return 0, 1
    if name == "LineString":
        return 0, len(_sequence(coordinates, 2))
    rings = _sequence(coordinates)
    holes = len(rings) - 1
    if enforce_budget and holes > MAX_POLYGON_HOLES:
        raise _WorkLimitError("publisher polygon exceeds its hole limit")
    return holes, sum(len(_sequence(ring, 4)) for ring in rings)


def _ordinate_count(positions):
    return sum(len(_sequence(position, 2)) for position in positions)


def _admit_part(work, name, coordinates, holes):
    # Count coordinate containers and rings in addition to the geometry nodes.
    if name == "Point":
        work.admit(ordinates=len(coordinates))
    elif name == "LineString":
        work.admit(components=1, ordinates=_ordinate_count(coordinates))
    else:
        work.admit(
            components=holes + 2,
            ordinates=sum(map(_ordinate_count, coordinates)),
        )


def _geometry_complexity(value, *, work=None):
    parts = holes = positions = 0
    for parts, (name, coordinates) in enumerate(
        _publisher_parts(value, work=work), 1
    ):
        if work is not None and parts > MAX_GEOMETRY_PARTS:
            raise _WorkLimitError("publisher geometry exceeds its part limit")
        part_holes, part_positions = _part_complexity(
            name, coordinates, work is not None
        )
        holes = max(holes, part_holes)
        positions += part_positions
        if work is not None and positions > MAX_GEOMETRY_POSITIONS:
            raise _WorkLimitError(
                "publisher geometry exceeds its position limit"
            )
        if work is not None:
            _admit_part(work, name, coordinates, part_holes)
    return parts, holes, positions


def _geometry(value, work, depth=0):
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


def publisher_complexity(raw):
    """Count parts, peak holes per polygon and total positions."""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return _geometry_complexity(value)
    except _GEOMETRY_ERRORS:
        return None


def publisher_shape(raw):
    return _publisher_shape(raw, _Work())


def _publisher_shape(raw, work):
    try:
        if isinstance(raw, str) and len(raw) > MAX_GEOMETRY_CHARS:
            raise _WorkLimitError("publisher geometry exceeds its text limit")
        value = json.loads(raw) if isinstance(raw, str) else raw
        _, _, positions = _geometry_complexity(value, work=work)
        # Reserve coordinate validation before materializing the shape.
        work.charge(positions * VALIDITY_WORK_WEIGHT)
        return _geometry(value, work)
    except _WorkLimitError:
        work.exhausted = True
        return None
    except _GEOMETRY_ERRORS:
        return None


def publisher_work(raw, *, uncapped=False):
    """Return weighted units charged and whether a limit stopped work."""
    work = _Work(uncapped=uncapped)
    _publisher_extent(raw, None, work)
    return work.units, work.exhausted


def townships(codes):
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


def region_codes(regions):
    from .regions import current_place_code

    return townships(
        current_place_code(row["town_code"] or row["county_code"])
        for row in regions
    )


def _shaped_extent(provenance, shape, codes):
    return {
        "provenance": provenance,
        "shape": shape,
        "codes": intersecting_townships(shape) if codes is None else codes,
    }


def _publisher_extent(raw, codes, work):
    shape = _publisher_shape(raw, work)
    if shape is None:
        return None
    try:
        if codes is None:
            codes = _intersecting_townships(shape, MEMBERSHIP_TOLERANCE, work)
        return _shaped_extent("geometry", shape, codes)
    except _WorkLimitError:
        return None


def dataset_extent(raw_spatial, regions, *, publisher_codes=None):
    """Return the legacy extent and flag invalid publisher geometry."""
    if raw_spatial is not None and raw_spatial != "":
        if extent := _publisher_extent(raw_spatial, publisher_codes, _Work()):
            return extent, False
        return UNKNOWN, True
    if codes := region_codes(regions):
        return {"provenance": "inferred_region", "codes": codes}, False
    return UNKNOWN, False


def _bbox_coordinates(raw):
    values = [raw.get(key) for key in ("x_min", "y_min", "x_max", "y_max")]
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


def _bbox_shape(box):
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


def _shape_bounds(shape):
    return _bounds(
        [
            point
            for line, polygon in _parts(shape)
            for point in (line or polygon[0])
        ]
    )


def catalog_extent(
    source, regions, *, shape_codes=None, on_budget_fallback=None
):
    """Use valid publisher geometry first, with a derived bbox fallback."""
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
    if "invalid_geometry" not in issues and (codes := region_codes(regions)):
        return {"provenance": "inferred_region", "codes": codes}, issues
    return UNKNOWN, issues


@lru_cache(maxsize=1)
def regions():
    return json.loads((DATA / "regions.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _town_polygons():
    return _box_index(
        [
            (rings[0].bounds, (code, rings))
            for code, shape in boundaries().items()
            for _, part in _parts(shape)
            for rings in (_membership_rings(part),)
        ]
    )


def _cover_boxes(boxes):
    west, south, east, north = zip(*boxes, strict=True)
    return min(west), min(south), max(east), max(north)


def _box_index(entries):
    # Sort once by west edge, then group adjacent boxes into enclosing nodes.
    entries.sort(key=itemgetter(0))
    return _BoxIndex(entries)


class _BoxIndex:
    def __init__(self, entries):
        self.children = ()
        self.entries = entries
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

    def nearby(self, box, tolerance, work):
        pending: list[_BoxIndex] = [self]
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


def _parts(shape):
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
    def __init__(self, points):
        self.points = points
        self.bounds = _bounds(points)

    @cached_property
    def segments(self):
        return _box_index(
            [(_segment_bounds(a, b), (a, b)) for a, b in pairwise(self.points)]
        )

    def contains(self, point, boundary, work):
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


def _membership_rings(polygon):
    return tuple(_MembershipRing(ring) for ring in polygon)


def _membership_contains(rings, point, work):
    outer, *holes = rings
    return outer.contains(point, True, work) and not any(
        hole.contains(point, False, work) for hole in holes
    )


def _point_near_town(point, town, tolerance, work):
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


def _rings_intersect(first, second, tolerance, work):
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


def _intersects(line, rings, town, tolerance, work):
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


def intersecting_townships(shape, *, tolerance=MEMBERSHIP_TOLERANCE):
    return _intersecting_townships(shape, tolerance, _Work(uncapped=True))


def _intersecting_townships(shape, tolerance, work):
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


def valid_radius(radius):
    return math.isfinite(radius) and radius >= 0.001


def coordinate_area(lon, lat, radius):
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


def _circle(lon, lat, radius):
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


def area_definition(key):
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


def area_name(code):
    table = areas()
    return (table[code[:5]][0] if len(code) == 8 else "") + table[code][0]
