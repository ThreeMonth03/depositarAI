"""Convert numerals and era-qualified dates to Gregorian dates."""

import re
from collections.abc import Mapping
from datetime import date
from typing import Any

from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.conditions.predicates import date_bounds

_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"〇": 0, "○": 0, "兩": 2, "两": 2})
_NUMBER = r"(?:[0-9]{1,4}|[零〇○一二三四五六七八九十百千兩两元]{1,7})"
NUMBER_WORD = r"[0-9一二兩两三四五六七八九十]+"
# Inclusive civil bounds. Year precision intentionally accepts both era
# names in a transition year.
_JAPANESE_ERAS = {
    "明治": (date(1868, 10, 23), date(1912, 7, 29)),
    "大正": (date(1912, 7, 30), date(1926, 12, 24)),
    "昭和": (date(1926, 12, 25), date(1989, 1, 7)),
    "平成": (date(1989, 1, 8), date(2019, 4, 30)),
    "令和": (date(2019, 5, 1), date.max),
}


def era_key(word: str):
    return word_key(word).replace(".", "")


_ERA_WORDS = read_names(
    "era",
    {"roc", "ce", *_JAPANESE_ERAS},
    key=era_key,
)["names"]
_ERA_NAMES = {era_key(word): value for word, (value,) in _ERA_WORDS.items()}


def _era_names(values: set[str]):
    names = (word for word, (era,) in _ERA_WORDS.items() if era in values)
    return one_of(names).replace(r"\.", r"\.?")


_ROC = rf"(?:{_era_names({'roc'})})"
_CE = rf"(?:{_era_names({'ce'})})"
_JAPANESE = _era_names(set(_JAPANESE_ERAS))
_ERA = rf"(?:{_ROC}|{_CE}|{_JAPANESE})"
_SERIES_TITLE = re.compile(
    r"(?P<series>.+?)(?:[\s:：–—-]+|(?<=[\u3400-\u9fff]))"
    rf"(?:(?P<era>{_ROC}|{_CE})\s*)?"
    r"(?P<year>[0-9]{2,4})\s*年(?:\s*(?P<month>[0-9]{1,2})\s*月)?",
    re.I,
)


def _fiscal_key(word: str):
    return word_key(word).replace(" ", "")


_FISCAL_YEAR_OFFSETS = {
    _fiscal_key(name): int(value)
    for name, (value,) in read_names(
        "fiscal",
        {"-1", "0", "1"},
        key=_fiscal_key,
    )["names"].items()
}
FISCAL_YEAR = re.compile(
    "|".join(
        r"\s*".join(map(re.escape, text)) for text in _FISCAL_YEAR_OFFSETS
    )
    or "(?!)",
    re.I,
)


def number(value: str):
    """Arabic, digit-by-digit Chinese, and
    ordinary Chinese numbers up to 9999.
    """
    if value == "元":
        return 1
    if value.isascii() and value.isdecimal():
        return int(value)
    if all(c in _DIGITS for c in value):
        return int("".join(str(_DIGITS[c]) for c in value))
    return _unit_number(value)


def _unit_number(value: str):
    """Read a Chinese numeral with units in descending order."""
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


def fiscal_year_offset(text: str):
    """Return the calendar-year offset of a whole fiscal-year phrase."""
    return _FISCAL_YEAR_OFFSETS.get(_fiscal_key(text))


def _gregorian_year(year: int, era: str | None):
    if era in _JAPANESE_ERAS:
        first, last = _JAPANESE_ERAS[era]
        result = first.year + year - 1
        if not first.year <= result <= last.year:
            raise ValueError("year outside the era")
        return result
    if year < 1:
        raise ValueError("nonpositive year")
    return year + 1911 if era == "roc" else year


def series_title_period(title: str, roc_coverage: Mapping[str, Any] | None):
    """Identify a dated series title and verify any short year separately."""
    match = _SERIES_TITLE.fullmatch(title)
    if not match:
        return None
    year = int(match["year"])
    era = "roc" if len(match["year"]) < 4 else "ce"
    if match["era"] and _ERA_NAMES.get(era_key(match["era"])) != era:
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


def _civil_value(match: re.Match[str], year: int | None):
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


def _checked_civil_value(match: re.Match[str], era: str | None):
    value = _civil_value(match, _gregorian_year(number(match["year"]), era))
    low, high, precision = date_bounds(value)
    if era in _JAPANESE_ERAS and precision != "year":
        first, last = _JAPANESE_ERAS[era]
        if high < first.toordinal() or low > last.toordinal():
            raise ValueError("date outside the era")
    return value
