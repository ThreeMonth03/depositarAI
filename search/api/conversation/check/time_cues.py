"""Validate endpoint, open-bound and exclusion cues in coverage clauses."""

import re

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from ...shared.dates import Interval
from .. import extract, notices
from ..calendar import literal_interval
from ..calendar_ranges import (
    excluded_range_label,
    excludes_period,
    range_text,
    stated_range_parts,
)
from ..civil_dates import stated_coverage_dates
from ..commit import carried_time, with_confirmed_time
from ..time import time_only
from .file_polarity import file_polarities

BOUND_EDIT = re.compile(
    r"^(?:please\s+)?(?:change|move|set|shift|update|extend|push|advance)\s+(?:only\s+)?(?:the\s+)?"
    r"(?:(?:coverage|date|time)\s+)?(?:(?P<start>start|lower)|end|upper)"
    r"(?:\s+(?:date|bound|boundary))?\s+to\s+(?P<value>.+)"
    r"|^(?:請\s*)?(?:只\s*)?(?:把|將|将)?\s*(?:涵蓋|覆蓋|期間|時間)?"
    r"(?:(?P<first>起始|[開开]始|起[點点]|下限)|[結结]束|[終终][止點点]|上限)(?:日期|日|[時时][間间])?"
    r"\s*(?:改[到成為为]|[挪移]到|[調调]整[到成為为]|[設设][為为]|延[到至])\s*(?P<literal>.+)"
    r"|^(?:let|have)\s+(?:the\s+)?(?:coverage|range|period)\s+"
    r"(?:(?P<begin>begin|start)|end)\s+(?:in|at)\s+(?P<year>.+)",
    re.I,
)


def endpoint_interval(match, previous):
    value = match["value"] or match["literal"] or match["year"]
    bounds = literal_interval(value)
    if not bounds or not previous or not time_only(value):
        return None
    try:
        if match["start"] or match["first"] or match["begin"]:
            return Interval(start=bounds[0], end=previous.end)
        return Interval(start=previous.start, end=bounds[1])
    except ValidationError:
        return None


_OPEN_YEAR = re.compile(
    r"\b(?P<upper>on\s+or\s+before|no\s+later\s+than|until|up\s+to|before|"
    r"through)\s+(?P<end>[12]\d{3})\b(?![-/])|\b(?:since|after)\s+"
    r"(?P<since>[12]\d{3})\b(?![-/])"
    r"|(?:截至|截止至|不晚[於于])\s*(?P<cutoff>[12]\d{3})(?![-/\d])\s*"
    r"(?:年[底末]?)?\s*(?:[為为]止)?"
    r"|(?P<year>(?<!\d)[12]\d{3}(?!\d|[-/]))\s*年?\s*"
    r"(?:(?P<early>以前|之前|(?<=年)前(?![一二三四五六七八九十兩两\d半])|[為为]止|"
    r"(?:or|and)\s+(?:earlier|before)\b)|以[後后]|之[後后]|起|"
    r"(?:(?:and|or)\s+(?:later|after)|onwards?)\b)",
    re.I,
)
# A one-year cue that bounds one side leaves the other side to the state.
_UPPER_CUE = re.compile(
    r"截至|截止|不晚[於于]|以前|之前|[為为]止|(?<=年)前|\b(?:until|before|"
    r"through|up\s+to|no\s+later\s+than|earlier|end(?:s|ing)?)\b|終點|终点",
    re.I,
)
_LOWER_CUE = re.compile(
    r"以[後后]|之[後后]|起|開始|开始|\b(?:since|after|onwards?|later|"
    r"begin(?:s|ning)?|start(?:s|ing)?)\b",
    re.I,
)


def time_shape(query, previous):
    one_date = len(tuple(stated_coverage_dates(query))) == 1
    for clause in extract.query_clauses(query):
        if endpoint := BOUND_EDIT.fullmatch(clause):
            return endpoint_interval(endpoint, previous), clause
        if re.search(r"每月|年初", clause) or extract.added_period(clause):
            continue
        if one_date and (bound := _OPEN_YEAR.search(clause)):
            return _year_bound(bound), clause
    return None


def _year_bound(bound):
    end = bound["end"] or bound["cutoff"]
    if not end and bound["early"]:
        end = bound["year"]
    if end and re.search(r"年[底末]", bound[0]):
        end += "-12-31"
    start = None if end else bound["year"] or bound["since"]
    return Interval(start=start, end=end)


_NEW_COVERAGE_CLAUSE = re.compile(
    r"(?:[，,;；]|\band\b|並且?|以及)\s*"
    r"(?=(?:(?:show|use|keep)\s+)?coverage\b|涵[蓋盖]|覆[蓋盖])",
    re.I,
)


def _without_file_prefix(before):
    prefix, *rest = _NEW_COVERAGE_CLAUSE.split(before)
    if rest and any(file_polarities(prefix, "formats")):
        return rest[-1]
    return before


def negated_range(query, plan):
    decision = getattr(plan.decisions, "time", None)
    flag = plan.negated_time and decision and decision.text
    for clause in extract.query_clauses(query):
        for before, after, bounds in stated_range_parts(clause):
            if bounds and (
                excludes_period(_without_file_prefix(before), after)
                or re.search(
                    r"\bminus\s+(?:the\s+)?(?:interval|span|period)?\s*$",
                    _without_file_prefix(before),
                    re.I,
                )
                or flag
                and flag in clause
                and re.search(
                    r"\b(?:leave|other than|minus)\b|除開|除开", clause, re.I
                )
            ):
                return excluded_range_label(
                    tuple(sorted(bounds, key=date_bounds))
                )
    return None


_ABBREVIATED_RANGE = re.compile(r"(?<![\w-])([12]\d{3})[-–](\d{2})(?![\w-])")


def abbreviated_period(interval, query):
    for first, last in _ABBREVIATED_RANGE.findall(query):
        end = first[:2] + last
        if (interval.start, interval.end) == (first, end) and first < end:
            return True
    return False


def stated_interval(quote):
    """Read an explicit range with both endpoints."""
    ranges = {
        bounds
        for _, _, bounds in stated_range_parts(quote)
        if bounds
        and all(re.fullmatch(r"[12]\d{3}", value) for value in bounds)
    }
    if len(ranges) == 1:
        (bounds,) = ranges
        return tuple(sorted(bounds, key=date_bounds))
    return None


def grounded_interval(interval, previous, quote):
    """Fill omitted endpoints and verify the complete coverage interval."""
    spans = {bounds for _, bounds in stated_coverage_dates(quote)}
    if len(spans) != 1:
        return None
    ((low, high),) = spans
    prior = (previous.start, previous.end) if previous else (None, None)
    start, end = interval.start, interval.end
    if _UPPER_CUE.search(quote):
        return _ground_bound(start, end, prior, high, upper=True)
    if _LOWER_CUE.search(quote):
        return _ground_bound(end, start, prior[::-1], low, upper=False)
    start, end = start or prior[0] or end, end or prior[1] or start
    if not (start and end):
        return None
    first, last = date_bounds(start)[0], date_bounds(end)[1]
    if (
        first <= last
        and (start == prior[0] or first == low)
        and (end == prior[1] or last == high)
    ):
        return start, end
    return None


def _ground_bound(other, bound, prior, expected, *, upper):
    if other and other != prior[0]:
        return None
    if not bound or date_bounds(bound)[int(upper)] != expected:
        return None
    other = other or prior[0]
    return (other, bound) if upper else (bound, other)


def time_shape_label(expected, previous, clause):
    if expected is None:
        return clause
    if expected.start and (
        expected.end is None
        or expected.start != getattr(previous, "start", None)
    ):
        return f"設定涵蓋期間起點為 {expected.start}"
    return f"設定涵蓋期間終點為 {expected.end}"


def unwritten_interval(plan, request, quote):
    previous = request.state.time
    carried = carried_time(plan, request.state)
    values = (plan.time.start, plan.time.end)
    fields = ("start", "end")
    if all(
        value is None or value == getattr(previous, field, None)
        for value, field in zip(values, fields)
    ):
        return carried, []
    label = time_shape_label(plan.time, previous, quote)
    return carried, [notices.omitted_notice([label])]


def checked_closed_interval(plan, request, bounds):
    expected = Interval(start=bounds[0], end=bounds[1])
    if not matches_filled_period(plan.time, expected):
        return carried_time(plan, request.state), [
            notices.omitted_notice([range_text(*bounds)])
        ]
    return with_confirmed_time(
        plan,
        (plan.time.start or expected.start, plan.time.end or expected.end),
    ), []


def matches_filled_period(proposed, expected):
    return all(
        value is None
        or target is not None
        and date_bounds(value)[index] == date_bounds(target)[index]
        for index, (value, target) in enumerate(
            zip((proposed.start, proposed.end), (expected.start, expected.end))
        )
    )
