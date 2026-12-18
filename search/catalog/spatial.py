"""Dataset extents in WGS84 longitude/latitude order."""

from base64 import b85decode
from functools import lru_cache
from itertools import combinations
import gzip
import json
import math
from pathlib import Path
from types import MappingProxyType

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
    f"search/catalog/geo_data/{name}"
    for name in (BOUNDARY_FILE, "areas.json", "regions.json")
)
UNKNOWN = {"provenance": "unknown"}
# Admission limits for publisher geometry before any segment comparisons.
MAX_PUBLISHER_SHAPE_CHARS = 512_000
MAX_PUBLISHER_VERTICES = 16_384
MAX_PUBLISHER_COMPONENTS = 128
MAX_PUBLISHER_ORDINATES = 4 * MAX_PUBLISHER_VERTICES
MAX_PUBLISHER_TOPOLOGY_WORK = 600_000


class _TopologyBudget:
    def __init__(self):
        self.remaining = MAX_PUBLISHER_TOPOLOGY_WORK

    def charge(self, count):
        self.remaining -= count
        if self.remaining < 0:
            raise ValueError("publisher geometry topology exceeds budget")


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
    if (
        not isinstance(value, (list, tuple))
        or len(value) < 2
        or any(
            type(n) not in (int, float) or not math.isfinite(n) for n in value
        )
        or not -180 <= value[0] <= 180
        or not -90 <= value[1] <= 90
    ):
        raise ValueError("invalid longitude or latitude")
    return list(value[:2])


def _items(value, parse, minimum=1):
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise ValueError("empty or incomplete geometry")
    return [parse(item) for item in value]


def _line(value):
    points = _items(value, _position, 2)
    if all(point == points[0] for point in points):
        raise ValueError("zero-length geometry")
    return points


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _overlap_1d(a, b, c, d):
    return max(min(a, b), min(c, d)) <= min(max(a, b), max(c, d))


def _edges_intersect(a, b, c, d):
    return (
        _overlap_1d(a[0], b[0], c[0], d[0])
        and _overlap_1d(a[1], b[1], c[1], d[1])
        and _cross(a, b, c) * _cross(a, b, d) <= 0
        and _cross(c, d, a) * _cross(c, d, b) <= 0
    )


def _edges(ring):
    return list(zip(ring, ring[1:]))


def _self_intersects(ring, work):
    # Sort by western endpoint so disjoint x ranges are never compared.
    edges = _edges(ring)
    ordered = sorted(
        (min(a[0], b[0]), max(a[0], b[0]), index, a, b)
        for index, (a, b) in enumerate(edges)
    )
    active = []
    for entry in ordered:
        west, _, index, a, b = entry
        work.charge(len(active))
        active = [other for other in active if other[1] >= west]
        for _, _, other, c, d in active:
            if abs(index - other) in (1, len(edges) - 1):
                continue
            if _edges_intersect(a, b, c, d):
                return True
        active.append(entry)
    return False


def ring_contains(ring, point, *, boundary=True):
    x, y = point
    inside = False
    for a, b in zip(ring, ring[1:]):
        if (
            min(a[0], b[0]) <= x <= max(a[0], b[0])
            and min(a[1], b[1]) <= y <= max(a[1], b[1])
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
    area = sum(_cross(points[0], a, b) for a, b in _edges(points))
    if len(points) < 4 or area == 0 or _self_intersects(points, work):
        raise ValueError("invalid polygon ring")
    if max(p[0] for p in points) - min(p[0] for p in points) > 180:
        raise ValueError("ambiguous antimeridian ring")
    return points


def _bounds(points):
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _boxes_overlap(a, b, tolerance=0):
    return (
        a[0] <= b[2] + tolerance
        and b[0] <= a[2] + tolerance
        and a[1] <= b[3] + tolerance
        and b[1] <= a[3] + tolerance
    )


def _crossing_edges(first, second, tolerance=0, *, work=None):
    ordered = sorted(
        (min(a[0], b[0]), max(a[0], b[0]), group, a, b)
        for group, ring in enumerate((first, second))
        for a, b in _edges(ring)
    )
    active = [[], []]
    for west, east, group, a, b in ordered:
        other = active[1 - group]
        if work is not None:
            work.charge(len(other))
        other[:] = [
            segment for segment in other if segment[0] + tolerance >= west
        ]
        for _, c, d in other:
            if _edges_intersect(a, b, c, d) or (
                tolerance and _segments_near(a, b, c, d, tolerance)
            ):
                yield a, b, c, d
        active[group].append((east, a, b))


def _rings_intersect(first, second, tolerance=0, *, work=None):
    return (
        next(_crossing_edges(first, second, tolerance, work=work), None)
        is not None
    )


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    t = (x * dx + y * dy) / (dx * dx + dy * dy) if a != b else 0
    t = max(0, min(1, t))
    return math.hypot(x - t * dx, y - t * dy)


def _segments_near(a, b, c, d, tolerance):
    return _boxes_overlap(_bounds((a, b)), _bounds((c, d)), tolerance) and any(
        _point_segment_distance(point, start, end) <= tolerance
        for point, start, end in ((a, c, d), (b, c, d), (c, a, b), (d, a, b))
    )


def _inside(polygon, point, *, boundary=True):
    outer, *holes = polygon
    return ring_contains(outer, point, boundary=boundary) and not any(
        ring_contains(hole, point, boundary=not boundary) for hole in holes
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


def _interior_edge(first, second, work):
    # Split edges at touching vertices and check each resulting segment.
    vertices = sum(map(len, second))
    for ring in first:
        for a, b in _edges(ring):
            work.charge(vertices)
            west, south, east, north = _bounds((a, b))
            contacts = sorted(
                {tuple(a), tuple(b)}
                | {
                    tuple(p)
                    for edge in second
                    for p in edge
                    if west <= p[0] <= east
                    and south <= p[1] <= north
                    and _cross(a, b, p) == 0
                }
            )
            work.charge((len(contacts) - 1) * vertices)
            if any(
                _inside(
                    second,
                    ((c[0] + d[0]) / 2, (c[1] + d[1]) / 2),
                    boundary=False,
                )
                for c, d in zip(contacts, contacts[1:])
            ):
                return True
    return False


def _polygons_overlap(first, second, work):
    crossing = False
    for ring in first:
        for other in second:
            work.charge(len(ring) + len(other))
            for edges in _crossing_edges(ring, other, work=work):
                if _overlapping_edges(*edges):
                    return True
                crossing = True
    if crossing:
        return _interior_edge(first, second, work) or _interior_edge(
            second, first, work
        )
    work.charge(sum(map(len, first)) + sum(map(len, second)))
    return _inside(first, second[0][0]) or _inside(second, first[0][0])


def _holes_overlap(first, second, work):
    work.charge(len(first) + len(second))
    return (
        ring_contains(first, second[0])
        or ring_contains(second, first[0])
        or _rings_intersect(first, second, work=work)
    )


def _polygon(value, work):
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("empty polygon")
    outer = _ring(value[0], work)
    holes = []
    for item in value[1:]:
        hole = _ring(item, work)
        work.charge(len(outer) + len(hole))
        if (
            not ring_contains(outer, hole[0], boundary=False)
            or _rings_intersect(outer, hole, work=work)
            or any(_holes_overlap(other, hole, work) for other in holes)
        ):
            raise ValueError("invalid polygon hole")
        holes.append(hole)
    return [outer, *holes]


def _multipolygon(value, work):
    parts = _items(value, lambda item: _polygon(item, work))
    bounded = [(_bounds(part[0]), part) for part in parts]
    if any(
        _boxes_overlap(first, second) and _polygons_overlap(a, b, work)
        for (first, a), (second, b) in combinations(bounded, 2)
    ):
        raise ValueError("overlapping multipolygon parts")
    return parts


_COORDINATES = {
    "Point": (0, _position),
    "MultiPoint": (1, lambda value: _items(value, _position)),
    "LineString": (1, _line),
    "MultiLineString": (2, lambda value: _items(value, _line)),
    "Polygon": (2, _polygon),
    "MultiPolygon": (3, _multipolygon),
}


def _coordinate_counts(value, depth):
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("empty or incomplete geometry")
    if depth == 0:
        yield 1, 0, len(value)
        return
    limit = MAX_PUBLISHER_VERTICES if depth == 1 else MAX_PUBLISHER_COMPONENTS
    if len(value) > limit:
        raise ValueError("publisher geometry exceeds budget")
    yield 0, 1, 0
    for item in value:
        yield from _coordinate_counts(item, depth - 1)


def _geometry_counts(value, depth=0):
    if not isinstance(value, dict) or "crs" in value or depth > 4:
        raise ValueError("expected a WGS84 geometry")
    yield 0, 1, 0
    name = value.get("type")
    if not isinstance(name, str):
        raise ValueError("publisher geometry type is invalid")
    if name == "GeometryCollection":
        children = value.get("geometries")
        if not isinstance(children, (list, tuple)) or not children:
            raise ValueError("empty geometry collection")
        for child in children:
            yield from _geometry_counts(child, depth + 1)
    else:
        levels, _ = _COORDINATES[name]
        yield from _coordinate_counts(value.get("coordinates"), levels)


def _check_geometry_budget(value):
    vertices = components = ordinates = 0
    for points, parts, axes in _geometry_counts(value):
        vertices += points
        components += parts
        ordinates += axes
        if (
            vertices > MAX_PUBLISHER_VERTICES
            or components > MAX_PUBLISHER_COMPONENTS
            or ordinates > MAX_PUBLISHER_ORDINATES
        ):
            raise ValueError("publisher geometry exceeds budget")


def _geometry(value, work):
    name = value.get("type")
    if name == "GeometryCollection":
        return {
            "type": name,
            "geometries": _items(
                value.get("geometries"), lambda item: _geometry(item, work)
            ),
        }
    _, parse = _COORDINATES[name]
    raw = value.get("coordinates")
    coordinates = (
        parse(raw, work) if name in ("Polygon", "MultiPolygon") else parse(raw)
    )
    return {"type": name, "coordinates": coordinates}


def publisher_shape(raw):
    try:
        if isinstance(raw, str):
            if len(raw) > MAX_PUBLISHER_SHAPE_CHARS:
                return None
            raw = json.loads(raw)
        _check_geometry_budget(raw)
        return _geometry(raw, _TopologyBudget())
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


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


def dataset_extent(raw_spatial, regions, *, publisher_codes=None):
    """Return the legacy extent and flag invalid publisher geometry."""
    if raw_spatial is not None and raw_spatial != "":
        shape = publisher_shape(raw_spatial)
        if shape is None:
            return UNKNOWN, True
        return _shaped_extent("geometry", shape, publisher_codes), False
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


def catalog_extent(source, regions, *, shape_codes=None):
    """Use valid publisher geometry first, with a derived bbox fallback."""
    raw = source.get("spatial")
    shape = publisher_shape(raw) if raw is not None and raw != "" else None
    issues = []
    if shape is None and raw is not None and raw != "":
        issues.append("invalid_geometry")
    try:
        box = _bbox_coordinates(source)
    except (ValueError, TypeError, OverflowError):
        issues.append("invalid_bbox")
        box = None

    if shape is not None:
        if box is not None and not _boxes_overlap(
            box, _shape_bounds(shape), tolerance=0.001
        ):
            issues.append("disjoint_bbox")
        return _shaped_extent("geometry", shape, shape_codes), issues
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
    return {
        code: [(_bounds(part[0]), part) for _, part in _parts(shape)]
        for code, shape in boundaries().items()
    }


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


def _intersects(town, line, polygon, tolerance):
    if polygon and _inside(polygon, town[0][0]):
        return True
    rings = polygon or (line,)
    if _inside(town, rings[0][0]):
        return True
    if len(line) == 1:
        return bool(tolerance) and any(
            _point_segment_distance(line[0], a, b) <= tolerance
            for ring in town
            for a, b in _edges(ring)
        )
    return any(
        _rings_intersect(ring, edge, tolerance)
        for ring in rings
        for edge in town
    )


def intersecting_townships(shape, *, tolerance=MEMBERSHIP_TOLERANCE):
    matches = set()
    towns = _town_polygons()
    for line, polygon in _parts(shape):
        box = _bounds(line or polygon[0])
        matches.update(
            code
            for code, parts in towns.items()
            if code not in matches
            and any(
                _boxes_overlap(box, bounds, tolerance)
                and _intersects(town, line, polygon, tolerance)
                for bounds, town in parts
            )
        )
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
