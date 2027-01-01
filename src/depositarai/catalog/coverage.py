"""Time evidence from dataset titles and file names."""

import calendar
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date
from types import MappingProxyType
from typing import Any, Optional

from depositarai.site import BUILT_IN, SITE

from . import resources as resource_contract
from .errors import BundleError

_VERSION_DATE = re.compile(
    r"(?:^|[-_ ])(?:v(?:ersion[-_ ])?|snapshot[-_ ]|release[-_ ])"
    r"(?P<year>[12][0-9]{3})(?P<sep>[-_]?)(?P<month>[0-9]{2})"
    r"(?P=sep)(?P<day>[0-9]{2})"
    r"(?:\.[a-z0-9]{1,8})?$",
    re.I,
)


def dated_versions(dataset_url: str, resources: Iterable[Mapping[str, Any]]):
    """Project date-labelled versions from the sealed resource list."""
    versions = []
    for resource in resources:
        name = resource["name"]
        if not (match := _VERSION_DATE.search(name)):
            continue
        try:
            day = date(
                int(match["year"]), int(match["month"]), int(match["day"])
            )
            resource_contract.resource_text(
                name, resource_contract.MAX_RESOURCE_NAME_CHARS, required=True
            )
            url = resource_contract.resource_url(
                dataset_url, resource["id"].lower()
            )
        except ValueError:
            continue
        versions.append((day, resource["format"].strip().upper(), name, url))
    return tuple(versions)


FIRST_FILE_YEAR = 1950
# A year touching an ASCII letter or digit is more often a version
# (v2023a), a product (JPEG2000) or part of a longer number (20240320).
_FILE_YEAR = re.compile(r"(?<![0-9A-Za-z])[0-9]{4}(?![0-9A-Za-z])")
_YEAR_PREFIX = re.compile(r"[0-9]{4}(?![0-9])")


def _last_year(modified: Any):
    """Return the year after the last change, or 0 if that isn't known."""
    if isinstance(modified, str) and _YEAR_PREFIX.match(modified):
        return int(modified[:4]) + 1
    return 0


def file_years(names: list[Any], modified: Any) -> tuple[int, ...]:
    """Return the distinct years that resource names show, ascending.

    A year counts from 1950 to the year after the dataset's last metadata
    change, so plans (2050) and lot numbers (2187) stay out. The years are
    separate time evidence and never replace the declared coverage: a file
    year may be a publication or report year.

    :param names: resource names from the sealed corpus.
    :param modified: the dataset's ``metadata_modified`` text; without a
        leading four-digit year no name year counts.
    :raises BundleError: when a name is not text.
    """
    if any(not isinstance(name, str) for name in names):
        raise BundleError("condition metadata shape is invalid")
    last = _last_year(modified)
    found = {int(year) for name in names for year in _FILE_YEAR.findall(name)}
    return tuple(sorted(y for y in found if FIRST_FILE_YEAR <= y <= last))


# Republic of China (民國) year N is Western year N + 1911.
ROC_OFFSET = 1911
_ROC_TO = r"[~\-〜–—至到]"
# Leftmost first: a range (108~109年度, 104-111年), a year with its month
# or day (114年5月, 110年1月14日), a fiscal year (111年度) or a bare year
# (113年-...). A number after a digit, letter, ".", "+" or "第" is a
# chainage (1K+450), a code or an ordinal, not a year.
_ROC_PERIOD = re.compile(
    r"(?<![0-9A-Za-z.+第])(?P<roc>民國\s*)?(?P<year>[0-9]{2,3})\s*(?:"
    r"(?:年度?\s*)?" + _ROC_TO + r"\s*(?:民國\s*)?(?P<until>[0-9]{2,3})\s*年"
    r"(?P<fiscal_until>度)?"
    r"|年\s*(?P<month>[0-9]{1,2})\s*月(?:\s*(?P<day>[0-9]{1,2})\s*日)?"
    r"(?P<months>\s*(?:[及和與、,]|" + _ROC_TO + r")\s*[0-9]{1,2}\s*月)?"
    r"|年(?P<fiscal>度)"
    r"|年(?P<bare>)"
    r")"
)
# A plain "年" followed by these counts years or names a decade or a
# semester: 100年來, 100年前, 120年歷史, 民國70年代, 108年下學期.
_NOT_A_YEAR = re.compile(
    r"\s*(?:[來来間间內内以多餘余之老]|代(?!表)|前(?!瞻)|後(?!續)|左右"
    r"|歷史|历史|紀念|纪念|[週周]年|[上下]?[學学]期)"
)


def _reading(match: re.Match, title: str) -> str:
    """Read one match as a "year", a "count" or "unclear".

    Two-digit numbers are years only with 民國, 年度 or a month. A bare
    three-digit number right after a CJK character may be a count
    (創校110年) or a year (107年與110年), so it is unclear.
    """
    plain = match["bare"] is not None or (
        match["until"] is not None and match["fiscal_until"] is None
    )
    if plain and _NOT_A_YEAR.match(title, match.end()):
        return "count"
    if match["roc"] or match["fiscal"] or match["fiscal_until"]:
        return "year"
    if match["month"] is not None:
        return "year"
    if len(match["year"]) != 3 or len(match["until"] or "000") != 3:
        return "count"
    if match["until"] is not None or match.start() == 0:
        return "year"
    before = title[match.start() - 1]
    if unicodedata.name(before, "").startswith("CJK "):
        return "unclear"
    return "year"


def _roc_period(match: re.Match, last: int) -> tuple[date, date, str, str]:
    """Return one match's first and last days and endpoint texts.

    :raises ValueError: when a year lies outside 1950 to *last*, a range
        does not ascend, or a month or day does not exist.
    """
    first = int(match["year"]) + ROC_OFFSET
    until = int(match["until"] or match["year"]) + ROC_OFFSET
    if not FIRST_FILE_YEAR <= first <= until <= last or (
        match["until"] is not None and first == until
    ):
        raise ValueError("implausible ROC year")
    if match["month"] is None or match["months"]:
        return date(first, 1, 1), date(until, 12, 31), str(first), str(until)
    month = int(match["month"])
    if match["day"] is None:
        low = date(first, month, 1)
        high = date(first, month, calendar.monthrange(first, month)[1])
        return low, high, low.isoformat()[:7], low.isoformat()[:7]
    day = date(first, month, int(match["day"]))
    return day, day, day.isoformat(), day.isoformat()


# Identifiers, decimals, short ranges, scales and index bases are ambiguous.
# Keep the precision of an explicit date and reject conflicting readings.
_CIVIL_PERIOD = re.compile(
    r"(?<![a-zA-Z0-9./-])(?<![0-9]:)(?P<year>[0-9]{4})"
    r"(?:\s*[-–—‒~至]\s*(?P<until>[0-9]{4})"
    r"|-(?P<month>[0-9]{2})(?:-(?P<day>[0-9]{2}))?"
    r"|年(?:(?P<local_month>[0-9]{1,2})月"
    r"(?:(?P<local_day>[0-9]{1,2})日)?)?)?"
    r"(?![a-zA-Z0-9]|[./-][0-9]|-[a-zA-Z]|\s*=\s*[0-9])"
)


def _civil_period(match: re.Match[str], last: int):
    year = int(match["year"])
    end = int(match["until"] or year)
    if not FIRST_FILE_YEAR <= year <= end <= last:
        return None
    month = match["month"] or match["local_month"]
    day = match["day"] or match["local_day"]
    if not month:
        return str(year), str(end)
    try:
        point = date(year, int(month), int(day or 1))
    except ValueError:
        return None
    text = point.isoformat() if day else point.isoformat()[:7]
    return text, text


def _civil_coverage(title: str, last: int):
    title = re.sub(r"\b[0-9]+\s*:\s*[0-9]+\b", " ", title)
    matches = list(_CIVIL_PERIOD.finditer(title))
    if len(matches) != 1:
        return None
    match = matches[0]
    if _FILE_YEAR.search(title[: match.start()]) or _FILE_YEAR.search(
        title[match.end() :]
    ):
        return None
    if period := _civil_period(match, last):
        return MappingProxyType({"start": period[0], "end": period[1]})
    return None


_ROC_JOINT = re.compile(r"\s*(?:[及和與、,]|" + _ROC_TO + r")\s*")


def _joined_periods(name: str):
    joined: list[list[re.Match]] = []
    end = 0
    for match in _ROC_PERIOD.finditer(name):
        if not joined or not _ROC_JOINT.fullmatch(name, end, match.start()):
            joined.append([])
        joined[-1].append(match)
        end = match.end()
    return joined


def _roc_years(name: str):
    """Yield the years of a file label. A sure year settles the joined ones.

    In 民國111年及112年 the second number alone could also be a count.
    """
    for matches in _joined_periods(name):
        sure = any(_reading(match, name) == "year" for match in matches)
        for match in matches:
            if _reading(match, name) == "year" or (
                sure and not _NOT_A_YEAR.match(name, match.end())
            ):
                for number in filter(None, match.group("year", "until")):
                    yield int(number) + ROC_OFFSET


def filename_years(names: list[str], modified: Any) -> tuple[int, ...]:
    """Return each year that the names mention, in the calendar of the site.

    Unlike a title, a name can mention years that have nothing in common. A
    range gives only its first and last year.
    """
    years = set(file_years(names, modified))
    if SITE.address == BUILT_IN.address:
        last = _last_year(modified)
        found = {year for name in names for year in _roc_years(name)}
        years |= {y for y in found if FIRST_FILE_YEAR <= y <= last}
    return tuple(sorted(years))


def filename_periods(names: list[str], modified: Any):
    """Keep named years separate unless a title identifies a period."""
    periods = {(year, year) for year in file_years(names, modified)}
    for name in names:
        # URL basenames can contain whitespace runs absent from sealed titles.
        title = " ".join(name.split())
        period = title_coverage(title, modified)
        if not period and len(file_years([title], modified)) > 1:
            # A Gregorian range in a filename also counts on the ROC site.
            period = _civil_coverage(title, _last_year(modified))
        if period:
            periods.add((int(period["start"][:4]), int(period["end"][:4])))
    return periods


def title_coverage(title: Any, modified: Any) -> Optional[Mapping[str, str]]:
    """Return the period a title names, or None.

    Other catalogs can use a different calendar for a short year. Read only
    four-digit years there. The built-in catalog uses the ROC rules below.

    Every year must lie from 1950 to the year after the last metadata
    change, the named years must be consecutive, no number may be unclear
    and any four-digit year in the title must fall among them; otherwise
    the title is ambiguous and names no period. Counts (100年來) are
    skipped. The start keeps the precision of its earliest period, the end
    that of its latest: 114年5月 is 2025-05 to 2025-05.

    :param title: the sealed corpus title, NFKC-normalized.
    :param modified: the dataset's ``metadata_modified`` text.
    :return: ``{"start", "end"}`` date texts or None.
    :raises BundleError: when the title is not text.
    """
    if not isinstance(title, str):
        raise BundleError("condition metadata shape is invalid")
    if not (last := _last_year(modified)):
        return None
    if SITE.address != BUILT_IN.address:
        return _civil_coverage(title, last)
    readings = [(m, _reading(m, title)) for m in _ROC_PERIOD.finditer(title)]
    if any(reading == "unclear" for _, reading in readings):
        return None
    try:
        periods = [
            _roc_period(match, last)
            for match, reading in readings
            if reading == "year"
        ]
    except ValueError:
        return None
    years = {
        year
        for low, high, _, _ in periods
        for year in range(low.year, high.year + 1)
    }
    western = {int(year) for year in _FILE_YEAR.findall(title)}
    if not years or len(years) != max(years) - min(years) + 1:
        return None
    if any(
        FIRST_FILE_YEAR <= year <= last and year not in years
        for year in western
    ):
        return None
    # On equal days the coarser endpoint wins, so it never claims more.
    start = min(periods, key=lambda p: (p[0], -p[1].toordinal()))[2]
    end = max(periods, key=lambda p: (p[1], -p[0].toordinal()))[3]
    return MappingProxyType({"start": start, "end": end})
