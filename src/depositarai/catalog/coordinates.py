"""Find coordinates in the text of a file.

Reports about public works in Taiwan name a site in TWD97, as two numbers in
metres, or in degrees. Both mean the same point to about a metre.
"""

import math
import re
from collections.abc import Iterator

# Longitude and latitude, to about one metre.
Point = tuple[float, float]

_DECIMALS = r"(?:\.\d{1,9})?"
# A minus after a word only joins it to the number, as in 上游-233775.
_START = r"(?<![\d.])(?<!(?u:\W)[-−])(?<!^[-−])"
_EAST_NORTH = re.compile(
    rf"{_START}([1-3]\d{{5}}{_DECIMALS})(?!\d)\D{{0,12}}"
    rf"{_START}(2[4-9]\d{{5}}{_DECIMALS})(?!\d)",
    re.ASCII,
)
# 120.5123, 120°30'44.3" or 120°30.738'. The degrees are those of Taiwan.
_ANGLE = re.compile(
    rf"{_START}(1(?:1[89]|2[0-2])|2[1-6])(?:(\.\d{{3,9}})(?!\d)|\s?[°度]\s?"
    rf"([0-5]?\d{_DECIMALS})\s?['′’分]"
    rf"(?:\s?([0-5]?\d{_DECIMALS})\s?(?:[\"”秒]|['′’]{{2}}))?)",
    re.ASCII,
)
_GAP = re.compile(r"[^\d-]{0,14}", re.ASCII)
# Two long numbers can also be amounts of money.
_MARK = re.compile(
    r"[座坐]\s?標|TWD|TM2|GPS|WGS|[經緯]\s?度|東經|北緯|[XYEN]\s?[:=]", re.I
)
_OLD_SYSTEM = re.compile(r"(?:TWD|TM2?)[\s_-]?67|67\s?[座坐]標", re.I)


def in_old_system(text: str) -> bool:
    """Tell if a file names TWD67, which is about 800 metres off."""
    return bool(_OLD_SYSTEM.search(text))


def points(text: str) -> Iterator[tuple[Point, ...]]:
    """Give each place in the text, as the points that it can mean.

    TWD97 has a zone for Taiwan and one for Penghu, Kinmen and Matsu. The
    same two numbers name a point in each of them.
    """
    if _MARK.search(text):
        for east, north in _EAST_NORTH.findall(text):
            metres = float(east), float(north)
            yield _from_twd97(*metres, 121), _from_twd97(*metres, 119)
    last, end = 0, 0
    for found in _ANGLE.finditer(text):
        degrees, decimals, minutes, seconds = found.groups()
        value = float(degrees + (decimals or ""))
        value += float(minutes or 0) / 60 + float(seconds or 0) / 3600
        # One of the two is above 100, and the other isn't.
        if 0 < min(last, value) < 100 < max(last, value) and _GAP.fullmatch(
            text, end, found.start()
        ):
            yield ((round(max(last, value), 5), round(min(last, value), 5)),)
            value = 0
        last, end = value, found.end()


def _from_twd97(east: float, north: float, meridian: int):
    """Convert metres to degrees with the series of Krüger for GRS80."""
    n = 0.001679220395
    radius = 6378137 / (1 + n) * (1 + n**2 / 4 + n**4 / 64) * 0.9999
    y, x = north / radius, (east - 250000) / radius
    along, across = y, x
    for order, factor in enumerate(
        (n / 2 - 2 * n**2 / 3 + 37 * n**3 / 96, n**2 / 48 + n**3 / 15), 1
    ):
        along -= factor * math.sin(2 * order * y) * math.cosh(2 * order * x)
        across -= factor * math.cos(2 * order * y) * math.sinh(2 * order * x)
    conformal = math.asin(math.sin(along) / math.cosh(across))
    latitude = conformal + sum(
        factor * math.sin(2 * order * conformal)
        for order, factor in enumerate(
            (2 * n - 2 * n**2 / 3 - 2 * n**3, 7 * n**2 / 3 - 8 * n**3 / 5), 1
        )
    )
    longitude = math.atan2(math.sinh(across), math.cos(along))
    return (
        round(meridian + math.degrees(longitude), 5),
        round(math.degrees(latitude), 5),
    )
