"""Read the civil dates of a text. Lunar dates are never converted."""

import re

from depositarai.api.conversation.wire.notice_codes import NoticeText, coded
from depositarai.query_text import checked_query

from .calendar_masking import without_quoted_titles, without_titles
from .calendar_ranges import english_month_text, range_text
from .civil_dates import (
    _LUNAR,
    _LUNAR_DATE,
    _LUNAR_RANGE,
    _MALFORMED_CIVIL_YEAR,
    _MALFORMED_ERA_YEAR,
    CalendarText,
    _civil_calendar,
    _civil_dates,
    _civil_matches,
    _resolve_short_years,
    _reversed_range,
)


def calendar_text(
    query: str, *, coverage_years: tuple[int, int] | None = None
) -> CalendarText:
    """Read one date, or say why the text does not settle one."""
    return checked_calendar(checked_query(query), coverage_years)


def checked_calendar(
    query: str, coverage_years: tuple[int, int] | None = None
) -> CalendarText:
    """Read a checked message, also when its written-out dates are longer."""
    query = english_month_text(query)
    unquoted = without_titles(query)
    # A calendar name may be the subject, so only a written lunar date counts.
    lunar_mentioned = bool(re.search(_LUNAR, unquoted, re.IGNORECASE))
    if lunar_mentioned and (
        _LUNAR_DATE.search(unquoted) or _LUNAR_RANGE.search(unquoted)
    ):
        return CalendarText()
    if _MALFORMED_ERA_YEAR.search(unquoted) or _MALFORMED_CIVIL_YEAR.search(
        unquoted
    ):
        return CalendarText("invalid_date")
    # Before era checks, so 民國114年至109年 is one ROC range, not a
    # question about 109年.
    reversed_range = _reversed_range(without_quoted_titles(unquoted))
    if reversed_range is not None:
        return CalendarText("reversed_time", reversed_range=reversed_range)
    inferred, reason = _resolve_short_years(unquoted, coverage_years)
    if reason:
        return CalendarText(reason)
    matches = _civil_matches(unquoted, inferred)
    try:
        dates, notices = _civil_dates(matches, inferred)
    except ValueError:
        return CalendarText("invalid_date")
    return _civil_calendar(query, unquoted, dates, matches, notices)


def corrected_range_notice(start: str, end: str):
    return coded(
        "range_corrected",
        f"期間已改為 {range_text(start, end)}。",
        start=start,
        end=end,
    )


def _inferred_calendar_notice(notice: str) -> str:
    text = notice.split("；", 1)[0] + "。"
    if isinstance(notice, NoticeText) and notice.items:
        params = notice.items[0].get("params", {})
        return coded(
            "calendar_converted", text, **{**params, "inferred": True}
        )
    return text


def reading_notices(
    period: str, coverage_years: tuple[int, int]
) -> tuple[str, ...]:
    """Say how one written period was converted or put in order."""
    calendar = calendar_text(period)
    if calendar.reversed_range:
        return (corrected_range_notice(*calendar.reversed_range),)
    if calendar.reason != "ambiguous_era":
        return calendar.notices
    inferred = calendar_text(period, coverage_years=coverage_years)
    return tuple(map(_inferred_calendar_notice, inferred.notices))
