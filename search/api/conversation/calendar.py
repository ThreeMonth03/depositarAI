"""Bounded calendar normalization, not a general natural-language date parser.

Era conversion is arithmetic; lunar conversion is deliberately unsupported.
Never edits the original text used by the scope classifier. A single, ordinary
date can supply an exact interval; ranges/relative/excluded dates stay with the
planner. Ambiguity is a normal clarification, never a backend exception.
"""

import re
from dataclasses import replace
from datetime import date

from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from .calendar_eras import (
    _INVALID_CIVIL_DATE,
    _INVALID_ERA_DATE,
    _JAPANESE_ERAS,
    _NUMBER,
    InvalidEraDate,
    _civil_value,
    number,
)
from .calendar_masking import BOOK_TITLE, without_quoted_titles, without_titles
from .calendar_ranges import (
    _ENGLISH_MONTH_RANGE,
    _ENGLISH_MONTHS,
    _MONTH_EDIT_RANGE,
    _excluded_range,
    _month_edit_bounds,
    _period_edit_text,
    _season_edit,
    english_month_text,
    range_text,
    reversed_range_message,
    stated_range_parts,
)
from .civil_dates import (
    _COMPACT_MONTH_RANGE,
    _COMPLEX_TIME,
    _DATE,
    _LUNAR,
    _LUNAR_DATE,
    _LUNAR_RANGE,
    _LUNAR_SPAN,
    _MALFORMED_CIVIL_YEAR,
    _MALFORMED_ERA_YEAR,
    _RANGE_LINK,
    _SHARED_YEAR_MONTH,
    _TIME_ONLY_OTHER,
    _TIME_ONLY_PART,
    CalendarText,
    RangeCorrection,
    _civil_calendar,
    _civil_matches,
    _civil_year,
    _date_matches,
    _era,
    _normalize_civil_matches,
    _range_endpoint,
    _resolve_short_years,
    _reversed_range,
    _year_part_bounds,
    date_edit_text,
    modified_date_scope,
    stated_coverage_dates,
    stated_month_ranges,
    time_qualifier,
)
from .notice_codes import NoticeText, coded


def civil_day_edit(query):
    """Parse a whole calendar day reply, including a nonexistent day."""
    text = date_edit_text(query)
    match = _DATE.fullmatch(text)
    if match and (
        match["day"] or (match["iso"] or "").replace("/", "-").count("-") == 2
    ):
        return calendar_text(text)
    return None


def invalid_era_literal(query):
    """Explain an invalid Japanese date given on its own."""
    match = _DATE.fullmatch(query)
    if (match and _era(match) in _JAPANESE_ERAS) or (
        _MALFORMED_ERA_YEAR.fullmatch(query)
    ):
        parsed = calendar_text(query)
        if parsed.reason == "invalid_date":
            return parsed.message
    return None


def civil_time_only(text):
    """Whether the entire text names a civil period, without a subject."""
    if (
        literal_interval(text)
        or time_qualifier(text)
        or _LUNAR_SPAN.fullmatch(text)
    ):
        return True
    match = _DATE.match(text)
    if match and time_qualifier(text[match.end() :]):
        return True
    return bool(
        (match and match.end() == len(text))
        or _TIME_ONLY_OTHER.fullmatch(text)
    )


def half_year_reply(pending: str, reply: str) -> tuple[str, str] | None:
    """Resolve a pending half-year with an explicit civil year."""
    part = _TIME_ONLY_PART.fullmatch(date_edit_text(pending))
    text = date_edit_text(reply)
    if part is None or not part["half"] or not _DATE.fullmatch(text):
        return None
    year = calendar_text(text)
    if not year.literal or not year.exact or len(year.exact) != 4:
        return None
    start, end = _year_part_bounds(int(year.exact), part)
    return date.fromordinal(start).isoformat(), date.fromordinal(
        end
    ).isoformat()


def literal_interval(text: str) -> tuple[str, str] | None:
    """(start, end) when text is entirely one date or one ordered range.

    Dates are Gregorian, as the calendar rules read them; anything else,
    including a reversed range, returns None.
    """
    try:
        text = checked_query(text)
        calendar = calendar_text(text)
    except ValueError:
        return None
    if calendar.reason:
        return None
    if calendar.literal and calendar.exact:
        return calendar.exact, calendar.exact
    text = english_month_text(text)[0]
    matches = _date_matches(text)
    if (
        len(matches) != 2
        or matches[0].start() != 0
        or matches[1].end() != len(text)
        or not _RANGE_LINK.fullmatch(
            text, matches[0].end(), matches[1].start()
        )
    ):
        return None
    first, second = matches
    try:
        start = _range_endpoint(text, first, second)
        end = _range_endpoint(text, second, first)
    except ValueError:
        return None
    return (start, end) if start and end else None


def ordered_range(query: str) -> RangeCorrection | None:
    """Return the corrected query and offered bounds, or None.

    Only text that calendar_text asks about is rewritten, never a lunar
    date. Endpoints become Gregorian dates, so a confirmed ROC range needs
    no second era question.
    """
    calendar = calendar_text(query)
    if calendar.reversed_range is None:
        return None
    query = calendar.query
    (low, high), start, end = calendar.reversed_range
    if _excluded_range(query[:low], query[high:]):
        return None
    first, last = (v + ("年" if len(v) == 4 else "") for v in (start, end))
    try:
        revised = checked_query(f"{query[:low]}{first}到{last}{query[high:]}")
    except ValueError:
        # Rewriting may lengthen text already at the query limit.
        return None
    return RangeCorrection(
        revised,
        (start, end),
        query[:low],
        query[high:],
        coverage_only=_period_edit_text(query) == query[low:high],
    )


def closed_date_range(query):
    """Read an entire two-endpoint coverage edit, without a search topic."""
    interval = literal_interval(_period_edit_text(query))
    return interval if interval and interval[0] != interval[1] else None


def closed_range_edit(
    query: str, year: str | None
) -> tuple[str, str] | tuple[()] | None:
    """Resolve a complete month/season edit, or return () if it needs dates."""
    text = _period_edit_text(query)
    english, explicit = english_month_text(text)
    if explicit and literal_interval(english):
        return explicit
    if interval := literal_interval(text):
        if (
            all(len(value) == 7 for value in interval)
            and interval[0] != interval[1]
        ):
            return interval
    if ranges := stated_month_ranges(text):
        first = _DATE.match(text)
        if (
            len(ranges) == 1
            and first
            and (
                _SHARED_YEAR_MONTH.fullmatch(text, first.end())
                or _COMPACT_MONTH_RANGE.fullmatch(text, first.end())
            )
        ):
            start, end = ranges.pop()
            return (
                date.fromordinal(start).isoformat()[:7],
                date.fromordinal(end).isoformat()[:7],
            )
    if match := _MONTH_EDIT_RANGE.fullmatch(text):
        if not match["day"]:
            return _month_edit_bounds(
                year, number(match["first"]), number(match["month"])
            )
    if match := _ENGLISH_MONTH_RANGE.fullmatch(text):
        if not (match["first_year"] or match["last_year"]):
            return _month_edit_bounds(
                year,
                _ENGLISH_MONTHS[match["first"].lower()],
                _ENGLISH_MONTHS[match["last"].lower()],
            )
    return _season_edit(text, year)


def lunar_date_text(query):
    """Read literal lunar wording without converting it to a civil date."""
    spans = BOOK_TITLE.split(query)
    for pattern in (_LUNAR_RANGE, _LUNAR_SPAN, _LUNAR_DATE):
        for span in spans:
            if match := pattern.search(span):
                return match[0]
    return None


def calendar_text(query, *, series_era=None, coverage_years=None):
    query, english_range = english_month_text(checked_query(query))
    unquoted = without_titles(query)
    # A calendar name may be the subject. Never block it or apply Gregorian
    # arithmetic to its numbers; the planner separates topic from literal time.
    lunar_mentioned = bool(re.search(_LUNAR, unquoted, re.IGNORECASE))
    if lunar_mentioned and (
        _LUNAR_DATE.search(unquoted) or _LUNAR_RANGE.search(unquoted)
    ):
        return CalendarText(query, lunar_date=True)
    if _MALFORMED_ERA_YEAR.search(unquoted):
        return CalendarText(query, "invalid_date", _INVALID_ERA_DATE)
    if _MALFORMED_CIVIL_YEAR.search(unquoted):
        return CalendarText(query, "invalid_date", _INVALID_CIVIL_DATE)
    # Before era checks, so 民國114年至109年 is one ROC range, not a
    # question about 109年.
    reversed_range = _reversed_range(unquoted)
    if reversed_range is not None:
        message = reversed_range_message(
            reversed_range.start, reversed_range.end
        )
        return CalendarText(
            query, "reversed_time", message, reversed_range=reversed_range
        )
    inferred, clarification = _resolve_short_years(
        unquoted, series_era, coverage_years
    )
    if clarification is not None:
        return CalendarText(query, clarification.reason, clarification.message)
    matches = _civil_matches(unquoted, inferred)
    try:
        normalized, dates, notices = _normalize_civil_matches(
            query, matches, inferred
        )
    except InvalidEraDate:
        return CalendarText(query, "invalid_date", _INVALID_ERA_DATE)
    except ValueError:
        return CalendarText(query, "invalid_date", _INVALID_CIVIL_DATE)
    # Preserve the original offsets for separating the subject from the date.
    parsed = _civil_calendar(
        query,
        unquoted,
        query if lunar_mentioned else normalized,
        dates,
        matches,
        notices,
    )
    return replace(parsed, english_range=english_range)


def corrected_range_notice(start, end):
    return coded(
        "range_corrected",
        f"已改為 {range_text(start, end)}。",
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


def search_calendar(query, coverage_years):
    """Resolve the safe readings of a search period and describe any change."""
    calendar = calendar_text(query)
    if not calendar.lunar_date:
        for before, after, bounds in stated_range_parts(calendar.query):
            if bounds and _excluded_range(before, after):
                return replace(
                    calendar,
                    reason=calendar.reason or "ambiguous_time",
                    excluded_range=tuple(sorted(bounds, key=date_bounds)),
                )
    if calendar.reason == "reversed_time" and (
        ordered := ordered_range(query)
    ):
        return replace(
            calendar_text(ordered.query),
            condition_text=ordered.query,
            assumed_range=ordered.bounds,
            range_correction=ordered,
            notices=(corrected_range_notice(*ordered.bounds),),
        )
    if calendar.reason == "ambiguous_era":
        inferred = calendar_text(query, coverage_years=coverage_years)
        if not inferred.reason:
            interval = date_operand(inferred.query, inferred.query)
            return replace(
                inferred,
                assumed_range=(interval.start, interval.end)
                if interval
                else None,
                notices=tuple(
                    _inferred_calendar_notice(notice)
                    for notice in inferred.notices
                ),
            )
    return calendar


def uncertain_date_text(query):
    """Name the temporal operand, without including a separate search topic."""
    matches = _date_matches(without_titles(query))
    years = dict.fromkeys(
        f"{match[0]} 年" if re.fullmatch(r"[0-9]{4}", match[0]) else match[0]
        for match in matches
    )
    return "、".join(years) or date_edit_text(query)


def corrected_pending(pending, latest):
    """Replace one superseded date in a planner-only copy of pending text.

    Only an entire date reply can resolve this narrow adapter. Keep all
    subject, format and instruction text; do not erase other constraints or
    convert lunar dates ourselves. Complex/unrecognized corrections stay with
    the planner. The session's pending/state are not mutated before a
    successful search.
    """
    if not pending or not latest.literal or not latest.exact:
        return pending
    old = calendar_text(pending)
    if not old.reason and not old.lunar_date:
        return pending
    pattern = _LUNAR_SPAN if old.lunar_date else _DATE
    matches = list(pattern.finditer(old.query))
    if len(matches) != 1:
        return pending
    match = matches[0]
    remainder = old.query[: match.start()] + old.query[match.end() :]
    # Never collapse a range/exclusion or consume an incomplete lunar date.
    if (
        _COMPLEX_TIME.search(remainder)
        or _DATE.search(remainder)
        or re.match(rf"\s*(?:{_NUMBER}|初|廿|閏|闰)", old.query[match.end() :])
    ):
        return pending
    replacement = latest.exact + ("年" if len(latest.exact) == 4 else "")
    revised = (
        old.query[: match.start()] + replacement + old.query[match.end() :]
    )
    try:
        parsed = calendar_text(revised)
    except ValueError:
        return pending
    return (
        revised
        if not parsed.reason and parsed.exact == latest.exact
        else pending
    )


def date_operand(query, evidence):
    """Read a quoted civil operand in its original context."""
    # Keep calendar normalization importable by the standalone evaluator.
    from ..shared.dates import Interval

    query = without_quoted_titles(query)
    if not query.strip():
        return None
    calendar = calendar_text(query)
    if calendar.reason or calendar.lunar_date:
        return None
    # Parse the containing turn first. A quotation of the numeric part of an
    # identifier never creates a new match by introducing word boundaries.
    text = without_titles(english_month_text(query)[0])
    literal = english_month_text(evidence)[0]
    start = text.find(literal)
    if start < 0:
        return None
    matches = list(stated_coverage_dates(text))
    selected = [
        (match, bounds)
        for match, bounds in matches
        if start <= match.start() and match.end() <= start + len(literal)
    ]
    if len(matches) == len(selected) == 1:
        match, (low, high) = selected[0]
        if modified_date_scope(text, [match]):
            return None
        year = _civil_year(text, match)
        if year is None:
            return None
        value = _civil_value(match, year)
        operand = Interval(start=value, end=value)
        if operand.compile() == (low, high):
            return operand
    if selected and (bounds := calendar.english_range or calendar.edit_range):
        return Interval(start=bounds[0], end=bounds[1])
    return None
