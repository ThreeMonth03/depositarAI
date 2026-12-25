"""Measure and bound publisher-supplied geometry before topology checks."""

from typing import Any

MAX_GEOMETRY_PARTS = 2_048
MAX_POLYGON_HOLES = 256
MAX_GEOMETRY_POSITIONS = 65_536


class GeometryLimitError(ValueError):
    """The publisher geometry exceeds a structural or work limit."""


def sequence(value: Any, minimum: int = 1):
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise ValueError("empty or incomplete geometry")
    return value


def geometry_type(value: Any, depth: int) -> str:
    if not isinstance(value, dict) or "crs" in value or depth > 4:
        raise ValueError("expected a WGS84 geometry")
    if isinstance(name := value.get("type"), str):
        return name
    raise TypeError("expected a string geometry type")


def _publisher_parts(value: Any, depth: int = 0):
    name = geometry_type(value, depth)
    if name == "GeometryCollection":
        for item in sequence(value.get("geometries")):
            yield from _publisher_parts(item, depth + 1)
        return
    coordinates = value.get("coordinates")
    if name.startswith("Multi"):
        for part in sequence(coordinates):
            yield name[5:], part
    else:
        yield name, coordinates


def _part_complexity(name: str, coordinates: Any, enforce_budget: bool):
    if name == "Point":
        sequence(coordinates, 2)
        return 0, 1
    if name == "LineString":
        return 0, len(sequence(coordinates, 2))
    if name != "Polygon":
        raise ValueError("unsupported geometry type")
    rings = sequence(coordinates)
    holes = len(rings) - 1
    if enforce_budget and holes > MAX_POLYGON_HOLES:
        raise GeometryLimitError("publisher polygon exceeds its hole limit")
    return holes, sum(len(sequence(ring, 4)) for ring in rings)


def complexity(value: Any, *, enforce_budget: bool = False):
    parts = holes = positions = 0
    for parts, (name, coordinates) in enumerate(_publisher_parts(value), 1):
        if enforce_budget and parts > MAX_GEOMETRY_PARTS:
            raise GeometryLimitError(
                "publisher geometry exceeds its part limit"
            )
        part_holes, part_positions = _part_complexity(
            name, coordinates, enforce_budget
        )
        holes = max(holes, part_holes)
        positions += part_positions
        if enforce_budget and positions > MAX_GEOMETRY_POSITIONS:
            raise GeometryLimitError(
                "publisher geometry exceeds its position limit"
            )
    return parts, holes, positions
