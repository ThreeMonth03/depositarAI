"""Recognize English names for Taiwan's catalog regions."""

import re

from search.catalog import spatial
from search.planning.conditions import REGION_ALIASES

from . import cues

WEST_REGION = "西部"

_DIRECTIONS = {
    "北部": "north(?:ern)?",
    "中部": "central|center|centre",
    "南部": "south(?:ern)?",
    "東部": "east(?:ern)?",
    # Recognize unsupported directions so the reply can name them.
    WEST_REGION: "west(?:ern)?",
    "東北部": "north[- ]?east(?:ern)?",
    "西北部": "north[- ]?west(?:ern)?",
    "東南部": "south[- ]?east(?:ern)?",
    "西南部": "south[- ]?west(?:ern)?",
}


def _forms(direction):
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


def region_key(match):
    region = match.lastgroup
    return f"region:{region}" if region in spatial.regions() else ""


def stated_region_name(text):
    if match := TAIWAN_REGION.fullmatch(text):
        return match.lastgroup
    return REGION_ALIASES.get(text.removesuffix("地區").removesuffix("地区"))


def stated_region_key(text):
    name = stated_region_name(text)
    return f"region:{name}" if name in spatial.regions() else ""


def unsupported_name(text, region):
    if region == WEST_REGION:
        return region
    match = TAIWAN_REGION.search(cues._without_quoted_text(text))
    return match[0] if match and not region_key(match) else None


def foreign_direction(text):
    return any(
        cues._FOREIGN_QUALIFIER.match(text, match.start(1))
        or _LOCATION_PREFIX.search(text[: match.start()])
        for match in _DIRECTIONAL_PLACE.finditer(text)
    )
