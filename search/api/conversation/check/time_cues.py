"""Validate endpoint, open-bound and exclusion cues in coverage clauses."""

import re
from dataclasses import replace

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from ...shared.dates import Interval
from .. import cues, extract, notices
from ..calendar import literal_interval
from ..calendar_masking import (
    date_is_title,
    quantity_only_evidence,
    without_quoted_titles,
)
from ..calendar_ranges import (
    coverage_bound,
    excluded_range_label,
    excludes_period,
    range_text,
    stated_range_parts,
)
from ..civil_dates import stated_coverage_dates, stated_years
from ..commit import carried_time, with_confirmed_time
from ..file_grounding import stated_format_exclusions
from ..time import literal_spec, relative_literals, time_only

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
    if len(tuple(stated_coverage_dates(query))) != 1:
        return None
    for clause in extract.query_clauses(query):
        if endpoint := BOUND_EDIT.fullmatch(clause):
            return endpoint_interval(endpoint, previous), clause
        if re.search(
            r"每月|年初|年後(?=[^\s,。])", clause
        ) or extract.added_period(clause):
            continue
        if interval := _year_bound(clause):
            return interval, clause
    return None


def _year_bound(clause):
    years = stated_years(clause)
    if len(years) != 1:
        return None
    ((match, year),) = years
    if match["month"] or len(match["iso"] or "") > 4:
        return None
    before, after = clause[: match.start()], clause[match.end() :]
    if bound := coverage_bound(before, after):
        upper, year_end = bound
        value = f"{year:04d}"
        if upper:
            return Interval(
                start=None, end=value + ("-12-31" if year_end else "")
            )
        return Interval(start=value, end=None)
    return None


_NEW_COVERAGE_CLAUSE = re.compile(
    r"(?:[，,;；]|\band\b|並且?|以及)\s*"
    r"(?=(?:(?:show|use|keep)\s+)?coverage\b|涵[蓋盖]|覆[蓋盖])",
    re.I,
)


def _without_file_prefix(before):
    prefix, *rest = _NEW_COVERAGE_CLAUSE.split(before)
    if rest and stated_format_exclusions(prefix):
        return rest[-1]
    return before


_LOCAL_EXCLUSION = re.compile(
    r"\b(?:minus|other\s+than)\s+(?:the\s+)?"
    r"(?:(?:interval|span|period)\s+)?$|除[開开]\s*$",
    re.I,
)


def negated_range(query):
    for clause in extract.query_clauses(query):
        for before, after, bounds in stated_range_parts(clause):
            if bounds and excludes_range(before, after):
                return excluded_range_label(
                    tuple(sorted(bounds, key=date_bounds))
                )
    return None


def excludes_range(before, after):
    before = _without_file_prefix(before)
    return excludes_period(before, after) or bool(
        _LOCAL_EXCLUSION.search(before)
    )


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


def conflicting_periods(query):
    spans = tuple(stated_coverage_dates(query))
    ranges = {bounds for _, _, bounds in stated_range_parts(query) if bounds}
    if len(ranges) > 1:
        return [match[0] for match, _ in spans]
    if (
        ranges
        and len(spans) > 2
        and any(
            _extra_period_clause(clause)
            for clause in extract.query_clauses(query)
        )
    ):
        return [match[0] for match, _ in spans]
    return []


def _extra_period_clause(clause):
    return not tuple(stated_range_parts(clause)) and (
        _year_bound(clause) or re.search(r"排除|exclude", clause, re.I)
    )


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


def match_period_shape(plan, state, shape, accepted_time_change):
    expected, clause = shape
    if expected and plan.time_op == "keep":
        return with_confirmed_time(plan, (expected.start, expected.end)), []
    if cutoff := _restored_year_end(plan.time, expected, state.time):
        return with_confirmed_time(plan, cutoff), []
    if (
        expected
        and plan.time
        and (
            matches_filled_period(plan.time, expected)
            or matches_endpoint_edit(plan.time, expected, clause)
        )
    ):
        plan = with_confirmed_time(plan, (expected.start, expected.end))
        decision = getattr(plan.decisions, "time", None)
        if getattr(decision, "operation", None) == "relax":
            return accepted_time_change(plan, plan, state), []
        return plan, []
    label = time_shape_label(expected, state.time, clause)
    return carried_time(plan, state), [notices.omitted_notice([label])]


def _restored_year_end(proposed, expected, previous):
    if not (expected and proposed and proposed.end):
        return None
    year, start = proposed.end, getattr(previous, "start", None)
    cutoff = f"{year}-12-31"
    if (expected.start, expected.end, proposed.start) != (None, cutoff, year):
        return None
    if start and date_bounds(start)[0] > date_bounds(cutoff)[1]:
        return None
    return start, cutoff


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
    changed = [
        value
        for value, field in zip(values, fields)
        if value is not None and value != getattr(previous, field, None)
    ]
    label = (
        range_text(*changed)
        if len(changed) == 2
        else time_shape_label(plan.time, previous, quote)
    )
    return carried, [notices.omitted_notice([label])]


def checked_closed_interval(plan, request, bounds):
    expected = Interval(start=bounds[0], end=bounds[1])
    if plan.time is None:
        return with_confirmed_time(plan, bounds), []
    if not matches_filled_period(plan.time, expected):
        return carried_time(plan, request.state), [
            notices.omitted_notice([range_text(*bounds)])
        ]
    return with_confirmed_time(
        plan,
        (plan.time.start or expected.start, plan.time.end or expected.end),
    ), []


def matches_endpoint_edit(proposed, expected, clause):
    """Recognize a planner repeating one written endpoint as a whole period."""
    edit = BOUND_EDIT.fullmatch(clause)
    if not edit or proposed.start != proposed.end or not proposed.start:
        return False
    first = bool(edit["start"] or edit["first"] or edit["begin"])
    value = expected.start if first else expected.end
    return value is not None and date_bounds(proposed.start) == date_bounds(
        value
    )


def matches_filled_period(proposed, expected):
    return all(
        value is None
        or target is not None
        and date_bounds(value)[index] == date_bounds(target)[index]
        for index, (value, target) in enumerate(
            zip((proposed.start, proposed.end), (expected.start, expected.end))
        )
    )


_REFERENTIAL_YEAR = re.compile(
    r"(?:only\s+)?(?:the\s+)?ones\s+from\s+([12]\d{3})[\s.!?]*$", re.I
)


def referential_year(query):
    match = _REFERENTIAL_YEAR.fullmatch(cues.switch_operand(query) or "")
    return match[1] if match else None


def checked_absolute_plan(plan, original, temporal):
    if year := referential_year(original):
        return with_confirmed_time(plan, (year, year))
    return (
        plan if plan.time and abbreviated_period(plan.time, temporal) else None
    )


def confirmed_referential_calendar(calendar, plan, query):
    if date_is_title(query):
        return None
    year = referential_year(query)
    if year and plan.time and (plan.time.start, plan.time.end) == (year, year):
        return replace(calendar, edit_range=(year, year))
    return calendar


def calendar_year_phrases(query):
    phrases = []
    for phrase in relative_literals(query):
        try:
            if literal_spec(phrase)[:2] == ("calendar", "year"):
                phrases.append(phrase)
        except ValueError:
            continue
    return phrases


def grounded_endpoints(previous, proposed, periods):
    endpoints = []
    for index, field in enumerate(("start", "end")):
        candidate = getattr(proposed, field)
        if candidate and any(
            date_bounds(candidate)[index] == bounds[index]
            for bounds in periods
        ):
            endpoints.append(candidate)
        else:
            endpoints.append(getattr(previous, field, None))
    if not any(endpoints):
        return None
    try:
        return Interval(start=endpoints[0], end=endpoints[1])
    except ValidationError:
        return previous


def check_absolute_interval(plan, request, inputs, accepted_time_change):
    calendar = inputs.calendar
    if calendar.lunar_date:
        return None
    evidence = inputs.evidence
    decision = getattr(plan.decisions, "time", None)
    query = without_quoted_titles(evidence.temporal_query)
    if missed := conflicting_periods(query):
        return carried_time(plan, request.state), [
            notices.omitted_notice(missed)
        ]
    if guarded := _check_time_quote(plan, request, evidence, decision):
        return guarded
    if calendar.edit_range or not (plan.time or plan.time_op == "keep"):
        return None
    if not tuple(stated_coverage_dates(query)) and not getattr(
        plan.decisions, "time", None
    ):
        return None
    if bounds := stated_interval(query):
        candidate, missed = checked_closed_interval(plan, request, bounds)
        if decision:
            candidate = accepted_time_change(candidate, plan, request.state)
        return candidate, missed
    return None


def _check_time_quote(plan, request, evidence, decision):
    if decision and decision.text and plan.time:
        quote = decision.text
        if quantity_only_evidence(request.query, quote):
            return carried_time(plan, request.state), []
        if not evidence.has_raw_time or not (
            extract.time_wording(quote) or re.search(r"[12]\d{3}", quote)
        ):
            return unwritten_interval(plan, request, quote)
    return None
