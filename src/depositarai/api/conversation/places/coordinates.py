"""Read coordinates and distances in the words of a search."""

import re

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_eras import number
from depositarai.catalog import spatial

ADJACENT = r"附近|[鄰邻]近|周[邊边]|周遭"
NEAR = rf"{ADJACENT}|一[帶带]"
_PAIR = r"([+-]?\d{1,3}(?:\.\d+)?)"
_SEPARATE_AXES = re.compile(
    rf"北[緯纬]\s*{_PAIR}[^0-9]{{0,8}}[東东][經经]\s*{_PAIR}|"
    rf"[東东][經经]\s*{_PAIR}[^0-9]{{0,8}}北[緯纬]\s*{_PAIR}"
)
_COORDINATES = re.compile(
    r"(?:(?:座[標标]|[經经][緯纬]度|coordinates?)\s*+|(?<!\s)\s++|)"
    rf"(?:[([]\s*+)?{_PAIR}\s*+[,、]\s*+{_PAIR}(?!\.?\d)",
    re.I,
)
_RADIUS = re.compile(
    r"(?P<amount>(?:[+−-]\s*+|(?<!\s)\s++|)"
    r"(?:(?<!\d)\d++(?:\.\d++)?|\.\d++"
    rf"|(?<![{cues._DISTANCE_HAN}])[{cues._DISTANCE_HAN}]++))"
    r"\s*+(?P<unit>公里|公尺|km\b|meters?\b|kilomet(?:er|re)s?\b)",
    re.I,
)
NOT_NEAR = re.compile(r"\bnot\s+(?:near|around)\s+", re.I)
COORD_LEAD = re.compile(r"座[標标]|[經经][緯纬]|北[緯纬]|coordinates?", re.I)
NEAR_PREFIX = re.compile(r"\b(?:near|nearby|around)\s+$", re.I)


def _lon_lat(match: re.Match[str]):
    a, b = (float(value) for value in match.groups())
    if abs(a) <= 90 < abs(b):
        return b, a
    return a, b


def radius(text: str):
    if not (match := _RADIUS.search(text)):
        return None
    raw, unit = match.group("amount", "unit")
    raw = re.sub(r"\s+", "", raw).replace("−", "-")
    try:
        magnitude = raw.lstrip("+-")
        amount = (
            float(magnitude)
            if magnitude[0].isascii()
            else number(magnitude.replace("两", "兩"))
        )
    except ValueError:
        return 0
    sign = -1 if raw.startswith("-") else 1
    return (
        sign
        * (amount or 0)
        / (1000 if unit.lower() in {"公尺", "meter", "meters"} else 1)
    )


def coordinates(text: str):
    match = _SEPARATE_AXES.search(text)
    if match:
        values = match.groups()
        lat, lon = (
            (float(values[0]), float(values[1]))
            if values[0]
            else (float(values[3]), float(values[2]))
        )
    elif pair := _COORDINATES.search(text):
        if not (
            COORD_LEAD.search(text)
            or _RADIUS.search(text)
            or re.search(NEAR, text)
            or _near_point(pair)
        ):
            return None
        lon, lat = _lon_lat(pair)
    else:
        return None
    return spatial.coordinate_area(lon, lat, radius(text))


def two_points(text: str):
    """Whether a text names two points. The site can search near only one."""
    first = _COORDINATES.search(text)
    return bool(first and _COORDINATES.search(text, first.end()))


def _near_point(pair: re.Match[str]):
    """Whether "near" leads to one point. "24, 121" can be a list.

    "Not near" is no search around a point.
    """
    text = pair.string
    return (
        NEAR_PREFIX.search(text[: pair.start()] + " ")
        and "." in pair[1]
        and "." in pair[2]
        and not two_points(text)
        and not NOT_NEAR.search(text)
    )
