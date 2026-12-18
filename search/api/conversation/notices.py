"""Format notices for applied and omitted search conditions."""

import re

from search.catalog.query import MAX_QUERY_CHARS
from search.planning.contract import checked_query

from . import cues
from .calendar_masking import (
    stated_record_counts,
    without_quantities,
    without_titles,
)
from .civil_dates import (
    compares_quantities,
    exclusion_lower_bound,
    stated_date_literals,
    stated_years,
)
from .file_grounding import (
    _split_clauses,
    omitted_file_formats,
    stated_format_conditions,
)
from .notice_codes import coded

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


def omission_labels(values):
    for value in values:
        if value.startswith("排除"):
            yield {"kind": "excluded", "value": value[2:].strip()}
        else:
            yield {"kind": "literal", "value": value}


_OMISSION_EXPLANATIONS = {
    "unsupported": "目前無法依此篩選，未套用。",
    "format": "這些格式目前無法篩選。",
    "period": "請在資料集頁面確認各期資料。",
}


def omitted_notice(values, explanation=None):
    return coded(
        "conditions_omitted",
        f"未套用的條件：{'、'.join(values)}。"
        + _OMISSION_EXPLANATIONS.get(explanation or "", ""),
        labels=list(omission_labels(values)),
        **({"explanation": explanation} if explanation else {}),
    )


def satisfied_lower_bound(state, calendar, query):
    lower = exclusion_lower_bound(calendar)
    if lower and (
        cues.before_final_time_clear(query) is not None
        or (state.time and state.time.start and state.time.start[:4] >= lower)
    ):
        return lower
    return None


def named_format_notices(notices, query):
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
        omitted_notice([labels.get(name, name) for name in omitted], "format"),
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


def add_stated_notices(notices, state, calendar, query, *, decisions=None):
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
                other += omitted_notice([period], "period")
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
    return omitted_notice([f"「{excerpt}」"], "unsupported")
