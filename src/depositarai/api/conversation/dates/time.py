"""Bounded relative-time DSL: model selects intent, Python computes dates.

The literal-span check validates a model selection; it never chooses a topic,
executes a query, or substitutes a date into arbitrary user text. Unsupported
wording must be clarified rather than treated as a model-computed interval.
"""

import calendar
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import Field, field_validator, model_validator

from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.conditions.clock import normalize_context
from depositarai.query_text import checked_query

from .calendar_cache import _memoize_for_turn
from .calendar_eras import FISCAL_YEAR, fiscal_year_offset, number
from .calendar_masking import (
    without_quoted_titles,
    without_titled_fiscal_years,
    without_titles,
)
from .civil_dates import _YEAR_PART, stated_civil_periods, stated_years


class RelativeTime(StrictModel):
    kind: Literal["relative"]
    mode: Literal["rolling", "calendar", "to_date"]
    unit: Literal["year", "month", "week", "day"]
    value: int = Field(ge=-1000, le=1000)
    text: str = Field(min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def literal(cls, value: date):
        return checked_query(value)

    @model_validator(mode="after")
    def limits(self):
        if self.mode == "rolling" and self.value < 1:
            raise ValueError("rolling duration must be positive")
        if self.mode == "calendar" and self.value > 0:
            offset = fiscal_year_offset(self.text)
            if (self.unit, self.value) != ("year", offset):
                raise ValueError("unsupported future period")
        if self.mode == "to_date" and self.value != 0:
            raise ValueError("to-date starts in the current period")
        return self


_N = r"(?:[0-9]{1,4}|[零〇一二三四五六七八九十百千兩两]{1,7})"
_EN_NUMBERS = {
    word_key(word): int(value)
    for word, (value,) in read_names(
        "number",
        {str(n) for n in range(1, 21)},
    )["names"].items()
    if int(value) <= 10
}
_E = rf"(?:[0-9]{{1,4}}|{one_of(_EN_NUMBERS)})"
_ROLLING = re.compile(
    rf"(?:最近|近期|過去|过去|(?<!附)近)\s*(?P<zh>{_N})\s*(?:個|个)?\s*(?P<zu>年|月|週|周|天|日)"
    rf"|(?<![A-Za-z0-9_])(?:past|last|recent)\s+(?P<en>{_E})\s+(?P<eu>years?|months?|weeks?|days?)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_OFFSETS = {
    f"{unit}_{offset}": (unit, offset)
    for unit in ("year", "month", "week", "day")
    for offset in (0, -1)
}
_OFFSETS.update({"year_-2": ("year", -2), "day_-2": ("day", -2)})
_PERIODS = {
    kind: {word_key(word): values for word, values in names.items()}
    for kind, names in read_names(
        "period",
        _OFFSETS,
        "names",
        "anchored",
        "to_date",
        "year_part",
    ).items()
}
_CALENDAR = {
    word: _OFFSETS[value]
    for names in _PERIODS.values()
    for word, (value,) in names.items()
}
_TO_DATE = re.compile(
    rf"(?P<zh>{one_of(_PERIODS['to_date'])})(?:截至今天|至今)"
    r"|(?<![A-Za-z0-9_])(?P<en>year|month|week)[ -]to[ -]date(?![A-Za-z0-9_])",
    re.I,
)
_NAMED_RE = re.compile(
    "|".join(
        r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])"
        if k[0].isascii()
        else re.escape(k)
        for k in sorted(_CALENDAR, key=len, reverse=True)
    )
    or "(?!)",
    re.IGNORECASE,
)
_YEARS_AGO = re.compile(
    rf"(?<![a-z0-9])(?P<en>{_E})\s+years?\s+ago\b"
    r"|(?P<zh>(?<![0-9])[0-9]{1,3}|[零〇一二三四五六七八九十百千兩两]{1,7})"
    r"\s*年前",
    re.I,
)
_FISCAL_YEAR_QUALIFIER = re.compile(
    # Other periods in the message are spaces here, so each run is read once.
    rf"\s*+(?:的\s*+)?(?:[（(]\s*+)?(?:{_YEAR_PART.pattern}|"
    rf"{_N}\s*月|截至|迄今)",
    re.IGNORECASE,
)
_CURRENT_FISCAL_YEAR = re.compile(r"本\s*年\s*度")
_UNITS = {
    "年": "year",
    "月": "month",
    "週": "week",
    "周": "week",
    "天": "day",
    "日": "day",
}


def _count(match: re.Match[str]):
    if match["zh"]:
        return number(match["zh"])
    value = word_key(match["en"])
    return _EN_NUMBERS[value] if value in _EN_NUMBERS else int(value)


@_memoize_for_turn
def literal_spec(text: str):
    """Closed supported phrases, used only to check the model's typed claim."""
    text = checked_query(text)
    if match := _ROLLING.fullmatch(text):
        unit = (
            _UNITS[match["zu"]]
            if match["zh"]
            else match["eu"].lower().rstrip("s")
        )
        return "rolling", unit, _count(match)
    if match := _TO_DATE.fullmatch(text):
        if match["zh"]:
            pair = _CALENDAR.get(word_key(match["zh"]))
            if pair is None:
                raise ValueError("unsupported relative phrase")
            unit = pair[0]
        else:
            unit = match["en"].lower()
        return "to_date", unit, 0
    if match := _YEARS_AGO.fullmatch(text):
        return "calendar", "year", -_count(match)
    offset = fiscal_year_offset(text)
    if offset is not None:
        return "calendar", "year", offset
    pair = _CALENDAR.get(word_key(text))
    if pair:
        return "calendar", *pair
    raise ValueError("unsupported relative phrase")


_COMPARED = re.compile(
    r"\b(?:compar(?:e|ed|ing)|versus|vs\.?|against)\b[^.,;!?]{0,24}$"
    r"|(?:比較|比较|相比|對比|对比)\s*$",
    re.I,
)


@_memoize_for_turn
def relative_spans(query: str):
    """Read each relative period outside titles, in written order."""
    # Longest spans own their substrings: 今年截至今天 is not independent
    # 今年 + 今天.
    cue_text = without_titled_fiscal_years(query)
    unquoted = without_quoted_titles(query)
    spans, read = [], set()
    for pattern, source in (
        (_TO_DATE, cue_text),
        (_ROLLING, cue_text),
        (_YEARS_AGO, unquoted),
        (FISCAL_YEAR, cue_text),
        (_NAMED_RE, unquoted),
    ):
        for match in _coverage_matches(pattern, source):
            if word_key(match[0]) in _PERIODS[
                "anchored"
            ] and _has_civil_anchor(query, match):
                continue
            characters = range(*match.span())
            if read.isdisjoint(characters):
                read.update(characters)
                spans.append(match)
    return tuple(sorted(spans, key=lambda match: match.start()))


def _relative_matches(query: str):
    spans = relative_spans(query)
    # A standalone 本年度 quarter uses the existing civil-interval planner.
    # Keep the cue when the query supplies another relative or civil period.
    if len(spans) == 1 and _CURRENT_FISCAL_YEAR.fullmatch(spans[0][0]):
        suffix = _FISCAL_YEAR_QUALIFIER.match(query, spans[0].end())
        if (
            suffix
            and (suffix["quarter"] or suffix["quarter_code"])
            and not stated_civil_periods(without_titles(query))
        ):
            return []
    return spans


def _coverage_matches(pattern: re.Pattern[str], source: str):
    return (
        match
        for match in pattern.finditer(source)
        if not _COMPARED.search(source, 0, match.start())
    )


def _has_civil_anchor(query: str, relative: re.Match[str]):
    """A month relative to a written civil date uses that date as anchor."""
    prefix = without_titles(query[: relative.start()])
    prefix = prefix.rstrip().removesuffix("的").rstrip()
    return any(match.end() == len(prefix) for match, _ in stated_years(prefix))


def relative_literals(query: str):
    """Return the temporal spans that use the relative-time planner."""
    return [match[0] for match in _relative_matches(query)]


_FROM_YEAR = re.compile(r"\bfrom\s*$|[從从]\s*$", re.I)
_PRESENT_YEAR_END = re.compile(
    r"\s*(?:(?:to|until|through)\s+(?:now|(?:the\s+)?present)\b"
    r"|on(?=\s*(?:[,.!?;]|$))|(?:到|至)\s*[現现]在|至今)",
    re.I,
)


def _year_to_present(query: str, match: re.Match[str]):
    if _FROM_YEAR.search(query, 0, match.start()):
        return _PRESENT_YEAR_END.match(query, match.end())
    return None


def _fiscal_year_conflict(query: str, match: re.Match[str]):
    query = without_titles(query)
    return FISCAL_YEAR.fullmatch(match[0]) is not None and bool(
        _FISCAL_YEAR_QUALIFIER.match(query, match.end())
        or stated_civil_periods(query)
    )


def durations(query: str):
    """Rolling durations ending today (近十年, past 3 years) in the text."""
    return [
        text for text in relative_literals(query) if _ROLLING.fullmatch(text)
    ]


def month_shift(value: date, offset: int):
    month_index = value.year * 12 + value.month - 1 + offset
    year, month = divmod(month_index, 12)
    month += 1
    return date(
        year, month, min(value.day, calendar.monthrange(year, month)[1])
    )


def period(value: date, unit: Literal["year", "month", "week", "day"]):
    if unit == "year":
        return date(value.year, 1, 1), date(value.year, 12, 31)
    if unit == "month":
        return value.replace(day=1), value.replace(
            day=calendar.monthrange(value.year, value.month)[1]
        )
    if unit == "week":
        start = value - timedelta(days=value.weekday())
        return start, start + timedelta(days=6)
    return value, value


def resolve_relative(
    spec: RelativeTime, context: dict[str, str] | None, query: str
):
    """Anchor exclusively to the validated
    caller clock; never wall-clock fallback.
    """
    if literal_spec(spec.text) != (
        spec.mode,
        spec.unit,
        spec.value,
    ):
        raise ValueError("relative expression differs from user's literal")
    matches = _relative_matches(query)
    if len(matches) != 1 or matches[0][0] != spec.text:
        # Do not select one date out of a comparison/range/compound request.
        raise ValueError("relative selection incomplete or ambiguous")
    match = matches[0]
    to_present = (
        spec.mode == "calendar"
        and spec.unit == "year"
        and _year_to_present(query, match)
    )
    if not to_present and re.match(
        r"\s*(?:半|多|左右|以前|以後|以后|之前|之後|之后|以上|以下|起|至|到)",
        query[match.end() :],
    ):
        raise ValueError("relative duration has an unsupported qualifier")
    if _fiscal_year_conflict(query, match):
        raise ValueError("fiscal-year subperiod or compound requires a range")
    clock = normalize_context(context)
    if clock is None:
        raise ValueError("relative date requires reference clock")
    today = date.fromisoformat(clock["reference_date"])
    start, end = _relative_bounds(spec, today)
    return {
        "start": start.isoformat(),
        "end": (today if to_present else end).isoformat(),
    }


def _relative_bounds(spec: RelativeTime, today: date):
    value, unit = spec.value, spec.unit
    if spec.mode == "rolling":
        if unit in {"year", "month"}:
            start = month_shift(today, -value * (12 if unit == "year" else 1))
        else:
            start = today - timedelta(
                days=value * (7 if unit == "week" else 1) - 1
            )
        end = today
    elif spec.mode == "calendar":
        anchor = (
            month_shift(today, value * (12 if unit == "year" else 1))
            if unit in {"year", "month"}
            else today + timedelta(days=value * (7 if unit == "week" else 1))
        )
        start, end = period(anchor, unit)
    else:
        start, _ = period(today, unit)
        end = today
    return start, end
