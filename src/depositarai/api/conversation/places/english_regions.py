"""Recognize English names for Taiwan's catalog regions."""

import re

from depositarai.catalog import spatial
from depositarai.conditions.query import REGION_ALIASES

from . import names as place_names

_WEST = "西部"
_UNSUPPORTED_DIRECTIONS = {
    _WEST: "west(?:ern)?",
    "東北部": "north[- ]?east(?:ern)?",
    "西北部": "north[- ]?west(?:ern)?",
    "東南部": "south[- ]?east(?:ern)?",
    "西南部": "south[- ]?west(?:ern)?",
}
# 中南部 spans two catalog regions and has no English form here.
UNSUPPORTED_REGIONS = frozenset((*_UNSUPPORTED_DIRECTIONS, "中南部"))

_DIRECTIONS = {
    "北部": "north(?:ern)?",
    "中部": "central|center|centre",
    "南部": "south(?:ern)?",
    "東部": "east(?:ern)?",
    # Recognize unsupported directions so the reply can name them.
    **_UNSUPPORTED_DIRECTIONS,
}


def _forms(direction: str):
    direction = f"(?:{direction})"
    division = r"(?:region|part|coast|area|side|counties)"
    return (
        rf"{direction}\s+(?:taiwan(?:\s+{division})?|taiwanese\s+{division})|"
        rf"taiwan(?:['’]s)?\s+{direction}(?:\s+{division})?|"
        rf"(?:the\s+)?{direction}(?:\s+{division})?\s+of\s+taiwan"
    )


_ISLANDS = r"(?:offshore|outlying|outer)\s+islands"
_ALIASES = {
    region: _forms(direction) for region, direction in _DIRECTIONS.items()
}
_ALIASES["離島"] = (
    rf"taiwan(?:['’]s|ese)?\s+{_ISLANDS}|"
    rf"(?:the\s+)?{_ISLANDS}\s+(?:of|off)\s+taiwan|"
    rf"(?:the\s+)?islands\s+off\s+taiwan|"
    rf"(?:the\s+)?{_ISLANDS}(?!\s+(?:of|off)\s)"
)
TAIWAN_REGION = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<{region}>{shape})" for region, shape in _ALIASES.items())
    + r")\b",
    re.I,
)

_DIRECTIONAL_PLACE = re.compile(
    r"\b(?:northern|central|southern|eastern)\s+([\w-]+)", re.I
)
_LOCATION_PREFIX = re.compile(
    r"\b(?:in|across|throughout|around|near|within)\s+(?:the\s+)?$", re.I
)


def stated_region_name(text: str):
    if match := TAIWAN_REGION.fullmatch(text):
        return match.lastgroup
    name = text.removesuffix("地區").removesuffix("地区")
    return name if name in UNSUPPORTED_REGIONS else REGION_ALIASES.get(name)


def stated_region_key(text: str):
    name = stated_region_name(text)
    return f"region:{name}" if name in spatial.regions() else ""


def unsupported_name(text: str, region: str):
    if region == _WEST:
        return region
    match = TAIWAN_REGION.search(text)
    return match[0] if match and match.lastgroup == region else region


def foreign_direction(text: str):
    return any(
        place_names.foreign_starts_at(text, match.start(1))
        or _LOCATION_PREFIX.search(text[: match.start()])
        for match in _DIRECTIONAL_PLACE.finditer(text)
    )
