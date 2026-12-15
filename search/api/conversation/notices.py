"""Format notices for applied and omitted search conditions."""

import re

from search.catalog.query import MAX_QUERY_CHARS
from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from . import cues, places
from .calendar import (
    compares_quantities,
    exclusion_lower_bound,
    quantity_only_evidence,
    stated_date_literals,
    stated_record_counts,
    stated_years,
    without_quantities,
    without_titles,
)
from .contract import (
    MESSAGES,
    _split_clauses,
    omitted_file_formats,
    stated_format_conditions,
    stated_formats,
)


DISTANCE_CONDITION = "附近或距離篩選"
UNRESOLVED_PERIOD = "未能確定的搜尋期間"
UNAPPLIED_FORMAT = "無法套用的檔案格式"
UNCONFIRMED_EXTENSION = "無法確認的副檔名"


def _year_span(interval):
    return (
        int(interval.start[:4]) if interval.start else 1,
        int(interval.end[:4]) if interval.end else 9999,
    )


def stated_condition_notice(
    query,
    state,
    satisfied_lower_bound=None,
    named_clauses=(),
    *,
    span_years=(),
    decisions=None,
):
    """List stated conditions omitted from retrieval."""
    unquoted = without_titles(query)
    requested_years = _years_outside_title(unquoted, state.topic).difference(
        span_years
    )
    if satisfied_lower_bound:
        requested_years.discard(int(satisfied_lower_bound))
    if state.time is not None:
        first, last = _year_span(state.time)
        requested_years = {
            year for year in requested_years if not first <= year <= last
        }
    formats = stated_format_conditions(query)
    if state.formats:
        formats.difference_update(state.formats.include, state.formats.exclude)
    values = []
    if not (decisions and decisions.time):
        values.extend(f"{year} 年" for year in sorted(requested_years))
    if not (decisions and decisions.format):
        values.extend(sorted(formats))
    values.extend(
        count
        for count in stated_record_counts(unquoted)
        if not any(count in clause for clause in named_clauses)
    )
    return omitted_notice(values) if values else None


def _years_outside_title(text, topic):
    years = stated_years(text)
    if not re.fullmatch(r"[0-9]{4}(?=\s*[\u3400-\u9fff]{2}).+", topic):
        return {year for _, year in years}
    explicit = {match.span() for match, _ in stated_date_literals(text)}
    return {
        year
        for match, year in years
        if match.span() in explicit
        or not text.startswith(topic, match.start())
    }


def omitted_notice(values):
    return f"未套用的條件：{'、'.join(values)}。"


def merge(notices):
    """Combine a model-absent turn's distinct notice text in display order."""
    return "".join(dict.fromkeys(notice for notice in notices if notice))


def satisfied_lower_bound(state, calendar, query):
    lower = exclusion_lower_bound(calendar)
    if lower and (
        cues.before_final_time_clear(query) is not None
        or (state.time and state.time.start and state.time.start[:4] >= lower)
    ):
        return lower
    return None


def for_turn(
    cue_notices,
    state,
    calendar,
    request,
    area_omission,
    *,
    plan,
    committed_notices,
    distance_omitted,
):
    """Report the omissions from the decisions that ran."""
    decisions = plan.decisions if plan else None
    range_notices = _range_notices(calendar, state.time)
    if decisions:
        notices = _decision_notices(
            plan,
            state,
            request,
            area_omission,
            lunar_fallback=bool(calendar and calendar.lunar_fallback_query),
        )
        if decisions.time and decisions.format and decisions.place:
            date_notices = cue_notices if calendar and calendar.reason else ()
            return list(
                dict.fromkeys(
                    (
                        *date_notices,
                        *committed_notices,
                        *notices,
                        *range_notices,
                    )
                )
            )
        cue_notices = (*cue_notices, *notices)
    notices = [*cue_notices, *committed_notices]
    query = places.without_distance(request.query)
    if not (decisions and decisions.place):
        _legacy_place_notices(notices, state, area_omission, distance_omitted)
    if not (decisions and decisions.time):
        notices.extend(_legacy_time_notices(state, calendar))
    if calendar is None:
        return notices
    notices.extend(range_notices)
    query = calendar.condition_text or query
    notices = list(dict.fromkeys(notices))
    if not (decisions and decisions.format):
        notices = _named_format_notices(notices, query)
    if len(notices) > 4:
        notices[3:] = ["".join(notices[3:])]
    return _add_stated_notices(
        notices, state, calendar, query, decisions=decisions
    )


def _legacy_place_notices(notices, state, omission, distance_omitted):
    if omission:
        notices.append(omitted_notice([omission]))
    elif not state.place and distance_omitted():
        notices.append(omitted_notice([DISTANCE_CONDITION]))
    if state.place and not state.browse:
        label = places.area_label(state.place)
        notices.insert(0, f"已套用地區：{label}。")


def _legacy_time_notices(state, calendar):
    if state.unapplied_time or (calendar and calendar.lunar_fallback_query):
        return [MESSAGES["lunar_time_unapplied"]]
    return calendar.notices if calendar and not calendar.assumed_range else ()


def _range_notices(calendar, interval):
    if (
        not calendar
        or not calendar.assumed_range
        or not interval
        or not interval.start
        or not interval.end
    ):
        return ()
    first, last = calendar.assumed_range
    if (
        date_bounds(first)[0] == date_bounds(interval.start)[0]
        and date_bounds(last)[1] == date_bounds(interval.end)[1]
    ):
        return calendar.notices
    return ()


def _decision_notices(plan, state, request, area_omission, *, lunar_fallback):
    decisions = plan.decisions
    previous = request.state
    missing, notices = _decision_time_notices(
        plan, state, request, lunar_fallback=lunar_fallback
    )
    if decisions.format and decisions.format.operation in {"set", "relax"}:
        missing.extend(_unapplied_file_decision(plan, state, previous))
    if decisions.place and area_omission:
        missing.append(area_omission)
    labels = list(dict.fromkeys(value for value in missing if value))
    if labels:
        notices.append(omitted_notice(labels))
    return notices


def _decision_time_notices(plan, state, request, *, lunar_fallback):
    decision = plan.decisions.time
    missing = list(plan.decisions.unsupported)
    if decision is None:
        return missing, []
    lunar = state.unapplied_time if plan.time_op == "lunar" else None
    if lunar or lunar_fallback:
        labels = {lunar.text} if lunar else set()
        # An amount misread as a date can still be an explicit numeric limit.
        if not quantity_only_evidence(request.query, decision.text):
            labels.add(decision.text)
        missing = [label for label in missing if label not in labels]
        return missing, [MESSAGES["lunar_time_unapplied"]]
    if (
        not plan.period_selection
        and decision.operation in {"set", "relax"}
        and not quantity_only_evidence(
            request.query, decision.text, incidental_only=True
        )
        and (
            not state.time
            or decision.operation == "relax"
            and state.time == request.state.time
        )
    ):
        missing.append(decision.text)
    return missing, []


def _unapplied_file_decision(plan, state, previous):
    decision = plan.decisions.format
    text = decision.text or ""
    if omitted := omitted_file_formats(text):
        return omitted
    if decision.operation == "relax":
        before = previous.formats, previous.extensions
        after = state.formats, state.extensions
        return [text] if before == after else []
    present = set()
    if state.formats:
        present.update(state.formats.include + state.formats.exclude)
    if named := stated_formats(text):
        return [text] if named - present else []
    return [text] if plan.formats == plan.extensions == "keep" else []


def _named_format_notices(notices, query):
    omitted = omitted_file_formats(query)
    if not omitted:
        return notices
    vague = {
        omitted_notice([value])
        for value in (
            UNAPPLIED_FORMAT,
            UNCONFIRMED_EXTENSION,
            "無法確認的檔案格式",
        )
    }
    labels = {"GPKG": "GeoPackage (GPKG)", "GEOTIFF": "GeoTIFF"}
    return [
        omitted_notice([labels.get(name, name) for name in omitted])
        + "這些格式目前無法篩選。",
        *(notice for notice in notices if notice not in vague),
    ]


_SHORT_YEAR_END = re.compile(r"\s*[–—－~-]\s*\d{2}(?![\d-])")
_PERIOD_JOIN = re.compile(
    r"\s*(?:至|到|和|[與与及、]|[–—－~-]|and|to|through)\s*", re.I
)


def cross_period_words(query):
    text = without_quantities(without_titles(query))
    dates = []
    for match, year in stated_years(text):
        ending = _SHORT_YEAR_END.match(text, match.end())
        dates.append(
            (match.start(), ending.end() if ending else match.end(), year)
        )
    spans = []
    for (start, end, year), (next_start, next_end, next_year) in zip(
        dates, dates[1:]
    ):
        if year == next_year or not _PERIOD_JOIN.fullmatch(
            text, end, next_start
        ):
            continue
        if spans and spans[-1][1] == end:
            start, _, years = spans.pop()
        else:
            years = {year}
        spans.append((start, next_end, years | {next_year}))
    return [(query[start:end], years) for start, end, years in spans]


def _add_stated_notices(notices, state, calendar, query, *, decisions=None):
    clauses = [
        clause.strip()
        for clause in list(_split_clauses(query))[::2]
        if compares_quantities(clause)
    ]
    lower = satisfied_lower_bound(state, calendar, query)
    other = other_clause_notice(clauses) if clauses else ""
    periods = (
        cross_period_words(query)
        if state.time is None and not (decisions and decisions.time)
        else []
    )
    span_years = set()
    excluded = {int(value[:4]) for value in calendar.excluded_range or ()}
    if periods:
        generic = omitted_notice([UNRESOLVED_PERIOD])
        notices = [notice for notice in notices if notice != generic]
        for period, years in periods:
            if years != excluded:
                other += (
                    omitted_notice([period]) + "請在資料集頁面確認各期資料。"
                )
            span_years.update(years)
    omitted = (
        stated_condition_notice(
            query,
            state,
            lower,
            clauses,
            span_years=span_years | excluded,
            decisions=decisions,
        )
        or ""
    )
    if other or omitted:
        if len(notices) == 4:
            notices[-1] += other + omitted
        else:
            notices.insert(0, other + omitted)
    return notices


def other_clause_notice(clauses):
    text = ", ".join(clauses)
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return omitted_notice([f"「{excerpt}」"]) + "目前無法依此篩選，未套用。"
