"""Format notices for applied and omitted search conditions."""

import re
from dataclasses import dataclass

from search.catalog import spatial
from search.catalog.query import MAX_QUERY_CHARS
from search.planning.conditions import is_area_preference
from search.planning.contract import checked_query

from . import cues, english_regions
from .calendar_masking import (
    stated_record_counts,
    without_quantities,
    without_titles,
)
from .check.file_polarity import file_polarities, format_subjects
from .civil_dates import (
    compares_quantities,
    exclusion_lower_bound,
    stated_date_literals,
    stated_years,
)
from .file_grounding import (
    omitted_file_formats,
    split_clauses,
    stated_format_conditions,
)
from .notice_codes import coded

DIRECTION_CONDITION = "地區篩選"
DISTANCE_CONDITION = "附近或距離篩選"
UNRESOLVED_PERIOD = "未能確定的搜尋期間"
UNAPPLIED_FORMAT = "無法套用的檔案格式"
UNCONFIRMED_EXTENSION = "無法確認的副檔名"


@dataclass(frozen=True)
class PlaceNotice:
    text: str


def area_label(key):
    if key.startswith("county:"):
        return spatial.area_name(key.removeprefix("county:"))
    if key.startswith("bbox:"):
        return "地圖框選"
    if is_area_preference(key):
        code = key.removeprefix("prefer:")
        return f"{spatial.area_name(code)}（優先排序）"
    return spatial.area_definition(key)[0]


def is_direction_omission(value):
    if value == DIRECTION_CONDITION:
        return True
    return (
        value is not None
        and english_regions.stated_region_name(value)
        in english_regions.UNSUPPORTED_REGIONS
    )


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
    _, withdrawn = file_polarities(query, "formats")
    formats.difference_update(withdrawn | format_subjects(query))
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


_OMISSION_CATEGORIES = {
    DIRECTION_CONDITION: "area_filter",
    DISTANCE_CONDITION: "distance_filter",
    UNRESOLVED_PERIOD: "unresolved_period",
    UNAPPLIED_FORMAT: "unsupported_format",
    UNCONFIRMED_EXTENSION: "unconfirmed_extension",
    "地區": "place",
    "附近地區": "nearby_area",
    "指定期別": "specified_period",
    "資料最後更新日期": "last_updated_date",
    "資料上架或發布日期": "publication_date",
    "無法確認的檔案格式": "unconfirmed_format",
    "衝突的檔案格式": "conflicting_format",
    "衝突的副檔名": "conflicting_extension",
    "壓縮檔": "archive_format",
    "試算表": "spreadsheet_format",
    "可編輯文件": "editable_format",
}


_OMISSION_OPERANDS = {
    "副檔名": "extension",
    "納入格式": "include_format",
    "排除格式": "exclude_format",
    "撤回格式": "remove_included_format",
    "撤回納入格式": "remove_included_format",
    "撤回排除格式": "remove_excluded_format",
    "變更格式模式為": "format_mode",
    "納入副檔名": "include_extension",
    "排除副檔名": "exclude_extension",
    "撤回副檔名": "remove_included_extension",
    "撤回納入副檔名": "remove_included_extension",
    "撤回排除副檔名": "remove_excluded_extension",
    "變更副檔名模式為": "extension_mode",
    "設定涵蓋期間起點為": "set_coverage_start",
    "設定涵蓋期間終點為": "set_coverage_end",
    "清除涵蓋期間起點": "clear_coverage_start",
    "清除涵蓋期間終點": "clear_coverage_end",
}
_NOTICE_DATE = re.compile(
    r"(\d{4})(?: 年)?(?: (\d{1,2}) 月(?: (\d{1,2}) 日)?)?"
)


def _civil_values(value):
    parts = value.split("～")
    matches = [_NOTICE_DATE.fullmatch(part) for part in parts]
    if len(parts) > 2 or not all(matches) or "年" not in value:
        return ""
    return " ".join(
        "-".join(part.zfill(2) for part in match.groups() if part)
        for match in matches
        if match is not None
    )


_NOTICE_OPEN_PERIOD = re.compile(r"(.+?)(以前|起)")


def _omission_period(value, excluded):
    prefix = "excluded_" if excluded else ""
    if match := _NOTICE_OPEN_PERIOD.fullmatch(value):
        period = _civil_values(match[1])
        bound = "before" if match[2] == "以前" else "after"
        return f"{prefix}period_{bound} {period}" if period else None
    if period := _civil_values(value):
        return f"{prefix}period {period}"
    return None


def _omission_category(value):
    if category := _OMISSION_CATEGORIES.get(value):
        return category
    if region := english_regions.stated_region_name(value):
        return f"region {region}"
    prefix, _, operand = value.partition(" ")
    if operand and (category := _OMISSION_OPERANDS.get(prefix)):
        return f"{category} {operand}"
    if prefix == "排除" and operand.startswith("."):
        return f"exclude_extension {operand}"
    if prefix == "排除" and (named := stated_format_conditions(operand)):
        return (
            f"exclude_format {' / '.join(map(_format_label, sorted(named)))}"
        )
    if value.startswith("地區（") and value.endswith("）"):
        return "area_list " + value.removeprefix("地區（").removesuffix("）")
    return _omission_period(value.removeprefix("排除 "), prefix == "排除")


def omission_labels(values):
    for value in values:
        if category := _omission_category(value):
            yield {"kind": "category", "value": category}
        elif value.startswith("排除"):
            yield {"kind": "excluded", "value": value[2:].strip()}
        else:
            yield {"kind": "literal", "value": value}


_OMISSION_EXPLANATIONS = {
    "unsupported": "目前無法依此篩選，未套用。",
    "format": "這些格式目前無法篩選。",
    "period": "請在資料集頁面確認各期資料。",
}


_FORMAT_LABELS = {
    "GEOJSON": "GeoJSON",
    "GPKG": "GeoPackage (GPKG)",
    "GEOTIFF": "GeoTIFF",
    "PARQUET": "Parquet",
    "R SCRIPT": "R script",
}
_TERMINAL_PUNCTUATION = " .。．!！?？;；,，"


def _format_label(value: str) -> str:
    return _FORMAT_LABELS.get(value, value)


def _omission_label(value: str) -> str:
    value = value.rstrip(_TERMINAL_PUNCTUATION)
    prefix, _, operand = value.rpartition(" ")
    if prefix in _OMISSION_OPERANDS or prefix == "排除":
        return f"{prefix} {_format_label(operand)}"
    return _format_label(value)


def omitted_notice(values, explanation=None):
    values = [_omission_label(value) for value in values]
    return coded(
        "conditions_omitted",
        f"未套用的條件：{'、'.join(values)}。"
        + _OMISSION_EXPLANATIONS.get(explanation or "", ""),
        labels=list(omission_labels(values)),
        **({"explanation": explanation} if explanation else {}),
    )


def shared_town_notice(codes, labels):
    if not all(len(code) == 8 for code in codes):
        return None
    names = {label[3:] for label in labels}
    if len(names) != 1:
        return None
    name = names.pop()
    counties = sorted({code[:5] for code in codes}, reverse=True)
    labels = [spatial.area_name(code) for code in counties]
    display_options = ("和" if len(labels) == 2 else "、").join(labels)
    count = "兩" if len(labels) == 2 else f" {len(labels)} "
    return name, coded(
        "ambiguous_place",
        f"{name}有{display_options}{count}處，可在地區選單指定",
        value=name,
        options=labels,
        count=len(labels),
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
    return [
        omitted_notice(omitted, "format"),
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
        for clause in list(split_clauses(query))[::2]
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
    years = filter(None, calendar.excluded_range or ())
    excluded = {int(value[:4]) for value in years}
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
    text = ", ".join(
        clause.rstrip(_TERMINAL_PUNCTUATION) for clause in clauses
    )
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return omitted_notice([f"「{excerpt}」"], "unsupported")
