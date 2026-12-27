"""Recognize English names for Taiwan's catalog regions."""

import re

from depositarai.catalog import spatial
from depositarai.conditions.query import REGION_ALIASES, REGION_NAMES

from . import names as place_names

_WEST = "西部"
_DIRECTIONS: dict[str, list[str]] = {}
for word, (region,) in REGION_NAMES["direction"].items():
    _DIRECTIONS.setdefault(region, []).append(
        re.escape(word).replace(r"\ ", "[- ]?")
    )


def _forms(direction: str):
    direction = f"(?:{direction})"
    division = r"(?:region|part|coast|area|side|counties)"
    return (
        rf"{direction}\s+(?:taiwan(?:\s+{division})?|taiwanese\s+{division})|"
        rf"taiwan(?:['’]s)?\s+{direction}(?:\s+{division})?|"
        rf"(?:the\s+)?{direction}(?:\s+{division})?\s+of\s+taiwan"
    )


_ISLANDS = r"(?:%s)\s+islands" % (
    "|".join(map(re.escape, REGION_NAMES["island"])) or "(?!)"
)
_ALIASES = {
    region: _forms("|".join(names)) for region, names in _DIRECTIONS.items()
}
if REGION_NAMES["island"]:
    _ALIASES["離島"] = (
        rf"taiwan(?:['’]s|ese)?\s+{_ISLANDS}|"
        rf"(?:the\s+)?{_ISLANDS}\s+(?:of|off)\s+taiwan|"
        rf"(?:the\s+)?islands\s+off\s+taiwan|"
        rf"(?:the\s+)?{_ISLANDS}(?!\s+(?:of|off)\s)"
    )
TAIWAN_REGION = re.compile(
    r"\b(?:"
    + (
        "|".join(
            f"(?P<{region}>{shape})" for region, shape in _ALIASES.items()
        )
        or "(?!)"
    )
    + r")\b",
    re.I,
)

_DIRECTIONAL = (
    "|".join(
        re.escape(word)
        for word, (region,) in REGION_NAMES["direction"].items()
        if region in {"北部", "中部", "南部", "東部"}
        and (word.endswith("ern") or word == "central")
    )
    or "(?!)"
)
_DIRECTIONAL_PLACE = re.compile(rf"\b(?:{_DIRECTIONAL})\s+([\w-]+)", re.I)
_LOCATION_PREFIX = re.compile(
    r"\b(?:in|across|throughout|around|near|within)\s+(?:the\s+)?$", re.I
)


def stated_region_name(text: str):
    if match := TAIWAN_REGION.fullmatch(text):
        return match.lastgroup
    name = text.removesuffix("地區").removesuffix("地区")
    return REGION_ALIASES.get(name)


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
