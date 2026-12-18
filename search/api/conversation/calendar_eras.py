"""Convert numerals and era-qualified dates to Gregorian dates."""

import re
from datetime import date

from search.planning.predicates import date_bounds

_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"〇": 0, "○": 0, "兩": 2, "两": 2})
_NUMBER = r"(?:[0-9]{1,4}|[零〇○一二三四五六七八九十百千兩两元]{1,7})"
_ROC = r"(?:中華民國|中华民国|民國|民国|R\.?O\.?C\.?)"
_CE = r"(?:西元|公元|西曆|西历|國曆|国历|公曆|公历)"
_SERIES_TITLE = re.compile(
    r"(?P<series>.+?)(?:[\s:：–—-]+|(?<=[\u3400-\u9fff]))"
    r"(?:(?P<era>民國|民国|西元|公元)\s*)?"
    r"(?P<year>[0-9]{2,4})\s*年(?:\s*(?P<month>[0-9]{1,2})\s*月)?"
)
_SERIES_FOLLOWUP = re.compile(
    rf"(?:我(?:手上|目前)(?:有|是)\s*(?P<anchor>{_NUMBER})\s*年"
    rf"\s*{_NUMBER}\s*月(?:份)?\s*的?\s*[,，]\s*)?"
    r"(?:那(?:麼|么)?\s*)?(?:請問\s*|有(?:沒[有]?)?\s*|想要\s*)?"
    rf"(?:(?P<year>{_NUMBER})\s*年|同年)"
    rf"(?:\s*(?P<month>{_NUMBER})\s*月(?:份)?)?"
    r"\s*(?:的\s*)?(?P<format>[A-Za-z]{2,8})?\s*"
    r"(?:呢|[嗎吗])?\s*[?？。]?",
    re.I,
)
# Inclusive civil bounds. Year precision intentionally accepts both era
# names in a transition year.
_JAPANESE_ERAS = {
    "明治": (date(1868, 10, 23), date(1912, 7, 29)),
    "大正": (date(1912, 7, 30), date(1926, 12, 24)),
    "昭和": (date(1926, 12, 25), date(1989, 1, 7)),
    "平成": (date(1989, 1, 8), date(2019, 4, 30)),
    "令和": (date(2019, 5, 1), date.max),
}
_ERA = rf"(?:{_ROC}|{_CE}|{'|'.join(_JAPANESE_ERAS)})"
_INVALID_ERA_DATE = (
    "日本年號或日期無效。請確認年號與年份，或直接輸入西元日期。"
)
_INVALID_CIVIL_DATE = "日期無效。請確認年月日，並註明民國或西元。"


_FISCAL_YEAR_OFFSETS = {
    "上一年度": -1,
    "上年度": -1,
    "去年度": -1,
    "前一年度": -1,
    "本年度": 0,
    "今年度": 0,
    "下一年度": 1,
    "下年度": 1,
}
FISCAL_YEAR = re.compile(
    "|".join(r"\s*".join(text) for text in _FISCAL_YEAR_OFFSETS)
)


def number(value):
    """Arabic, digit-by-digit Chinese, and
    ordinary Chinese numbers up to 9999.
    """
    if value == "元":
        return 1
    if value.isascii() and value.isdecimal():
        return int(value)
    if all(c in _DIGITS for c in value):
        return int("".join(str(_DIGITS[c]) for c in value))
    total, digit, previous_unit = 0, None, 10000
    for char in value:
        if char in _DIGITS:
            if digit not in (None, 0):
                raise ValueError("ambiguous numeral")
            digit = _DIGITS[char]
        elif char in "十百千":
            unit = {"十": 10, "百": 100, "千": 1000}[char]
            if unit >= previous_unit:
                raise ValueError("invalid numeral order")
            total += (1 if digit is None else digit) * unit
            digit, previous_unit = None, unit
        else:
            raise ValueError("unsupported numeral")
    return total + (digit or 0)


def fiscal_year_offset(text):
    """Return the calendar-year offset of a whole fiscal-year phrase."""
    return _FISCAL_YEAR_OFFSETS.get("".join(text.split()))


class InvalidEraDate(ValueError):
    """A year or civil date outside the named Japanese era's bounds."""


def _gregorian_year(year, era):
    if era in _JAPANESE_ERAS:
        first, last = _JAPANESE_ERAS[era]
        result = first.year + year - 1
        if not first.year <= result <= last.year:
            raise InvalidEraDate
        return result
    if year < 1:
        raise ValueError("nonpositive year")
    return year + 1911 if era == "roc" else year


def series_title_period(title, roc_coverage):
    """Identify a dated series title and verify any short year separately."""
    match = _SERIES_TITLE.fullmatch(title)
    if not match:
        return None
    year = int(match["year"])
    era = "roc" if len(match["year"]) < 4 else "ce"
    if match["era"] and (match["era"] in {"民國", "民国"}) != (era == "roc"):
        return None
    try:
        day = date(
            year + (1911 if era == "roc" else 0),
            int(match["month"] or 1),
            1,
        )
    except ValueError:
        return None
    period = day.isoformat()[: 7 if match["month"] else 4]
    if era == "roc" and (
        not roc_coverage
        or roc_coverage["start"] != period
        or roc_coverage["end"] != period
    ):
        return None
    return match["series"].casefold(), era, period


def series_followup(query):
    """Read only follow-ups consisting of an issue date and optional format."""
    match = _SERIES_FOLLOWUP.fullmatch(query)
    if not match or not (year := match["year"] or match["anchor"]):
        return None
    try:
        short = 0 < number(year) < 1000
    except ValueError:
        return None
    if not short:
        return None
    month = f"{match['month']}月" if match["month"] else ""
    return f"{year}年{month}", match["format"]


def _civil_value(match, year):
    if value := match.groupdict().get("iso"):
        if "/" in value:
            year_text, *rest = value.split("/")
            return "-".join([year_text, *(part.zfill(2) for part in rest)])
        return value
    parts = [f"{year:04d}"]
    month = match.groupdict().get("leading_month")
    if month:
        parts.append(f"{number(month):02d}")
    parts.extend(
        f"{number(match[part]):02d}"
        for part in ("month", "day")
        if match[part]
    )
    return "-".join(parts)


def _checked_civil_value(match, era):
    try:
        value = _civil_value(
            match, _gregorian_year(number(match["year"]), era)
        )
        low, high, precision = date_bounds(value)
    except ValueError as error:
        if era in _JAPANESE_ERAS:
            raise InvalidEraDate from error
        raise
    if era in _JAPANESE_ERAS and precision != "year":
        first, last = _JAPANESE_ERAS[era]
        if high < first.toordinal() or low > last.toordinal():
            raise InvalidEraDate
    return value
