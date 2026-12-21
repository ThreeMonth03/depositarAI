"""Format notices for applied and omitted search conditions."""

import re
from dataclasses import dataclass
from datetime import date as civil_day

from search.catalog import spatial
from search.catalog.query import MAX_QUERY_CHARS
from search.planning.conditions import is_area_preference
from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from . import cues, english_regions
from .calendar_masking import (
    BOOK_TITLE,
    QUOTED_TITLE,
    catalog_date_clause,
    stated_record_counts,
    without_quantities,
    without_titles,
)
from .calendar_ranges import (
    coverage_bound,
    excluded_open_bound,
    excluded_range_label,
)
from .check.file_polarity import (
    file_polarities,
    format_subjects,
    optional_members,
    suffix_names,
)
from .civil_dates import (
    compares_quantities,
    date_edit_text,
    exclusion_lower_bound,
    stated_coverage_dates,
    stated_date_literals,
    stated_years,
)
from .file_edits import ConditionIncludeEdit
from .file_grounding import (
    format_evidence,
    format_replacement,
    omitted_file_formats,
    split_clauses,
    stated_format_conditions,
    stated_formats,
)
from .notice_codes import NoticeText, coded, join_notices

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


def stated_condition_notice(query, state, previous=None, *, satisfied=()):
    """Name literal file, year and place mentions absent from search."""
    values = stated_condition_labels(query, state, previous, satisfied)
    return omitted_notice(values) if values else None


def stated_condition_labels(
    query, state, previous, satisfied, *, original=None, format_original=None
):
    text = without_titles(query)
    original = without_titles(original) if original is not None else None
    if format_original is not None:
        format_original = without_titles(format_original)
    return [
        *_missing_years(query, state, previous, satisfied),
        *_missing_files(
            text, state, "formats", original=format_original or original
        ),
        *_missing_files(text, state, "extensions", original=original),
    ]


def _missing_files(text, state, field, *, original=None):
    formats = field == "formats"
    names = stated_formats if formats else suffix_names
    prefix = "" if formats else "."
    condition = getattr(state, field)
    include = set(getattr(condition, "include", ()))
    exclude = set(getattr(condition, "exclude", ()))
    negative, withdrawn = file_polarities(text, field)
    named = names(text) - names(state.topic) - optional_members(text, field)
    if original is not None:
        # Masking can expose a broader format or leave a list separator
        # that looks like an extension.
        named &= names(original)
    if formats:
        named -= format_subjects(text)
        primary, alternatives = format_evidence(text)
        if primary and primary <= include:
            named -= alternatives
        withdrawn.update(_replaced_formats(text))
    yield from (
        prefix + value
        for value in sorted(named - negative - withdrawn - include)
    )
    yield from (
        "排除 " + prefix + value
        for value in sorted(named & negative - withdrawn - exclude)
    )
    for group, values in (("納入", include), ("排除", exclude)):
        noun = "格式" if formats else "副檔名"
        for value in sorted(named & withdrawn & values):
            yield f"撤回{group}{noun} {prefix}{value}"


def _replaced_formats(text):
    for clause in list(split_clauses(text))[::2]:
        replacement = format_replacement(clause, allow_other_clauses=True)
        if replacement and isinstance(
            replacement.include, ConditionIncludeEdit
        ):
            yield from stated_formats(clause) - set(replacement.include.values)


_PERIOD_REPLACEMENT = re.compile(
    r"(?:日期|時[間间]|期[間间]|年份)\s*(?:改|[換换]|[設设]定)"
    r"|\b(?:set|change|switch)\s+(?:the\s+)?(?:period|dates?|years?|"
    r"coverage|time)\s+to\b",
    re.I,
)


def without_coverage_titles(query):
    """Mask titles while retaining a quoted civil date operand."""

    def mask(match):
        text = match[0][1:-1]
        operand = text.strip()
        if not BOOK_TITLE.fullmatch(match[0]) and any(
            date[0] == operand for date, _ in stated_date_literals(operand)
        ):
            return f" {text} "
        return " " * len(match[0])

    return QUOTED_TITLE.sub(mask, query)


def coverage_text(query, topic):
    text = without_quantities(without_coverage_titles(query))
    if topic:
        text = re.sub(
            re.escape(topic),
            lambda match: " " * len(match[0]),
            text,
            count=1,
            flags=re.I,
        )
    return text


def _missing_years(query, state, previous, satisfied):
    if cues.before_final_time_clear(query) is not None:
        return
    text = coverage_text(query, state.topic)
    bounds = tuple(_open_bounds(text))
    open_years = {int(value[:4]) for _, _, value in bounds}
    for clause in list(split_clauses(text))[::2]:
        yield from _missing_clause_years(
            clause, state.time, set(satisfied) | open_years, clause == text
        )
    for upper, day, value in bounds:
        if not has_open_bound(
            state.time, getattr(previous, "time", None), upper, day
        ):
            yield _open_bound_label(upper, value)


def _missing_clause_years(clause, current, satisfied, whole_turn):
    years = stated_years(clause)
    for match, year in years:
        if year in satisfied or catalog_date_clause(
            clause[: match.start()], clause[match.end() :]
        ):
            continue
        explicit = len(years) == 1 and (
            _PERIOD_REPLACEMENT.search(clause)
            or whole_turn
            and date_edit_text(clause.strip()) == match[0]
        )
        if not _covers_year(current, year, exact=bool(explicit)):
            yield f"{year} 年"


def _covers_year(interval, year, *, exact=False):
    if interval is None:
        return False
    first, last = _year_span(interval)
    return first == last == year if exact else first <= year <= last


def _open_bounds(query):
    for clause in list(split_clauses(query))[::2]:
        if bound := _read_open_bound(clause):
            yield bound


def open_bound_labels(query):
    return [
        _open_bound_label(upper, value)
        for upper, _, value in _open_bounds(coverage_text(query, None))
    ]


def _open_bound_label(upper, value):
    return period_label(None, value) if upper else period_label(value, None)


def names_open_bound(query, value):
    return any(
        day == date_bounds(value)[upper]
        for upper, day, _ in _open_bounds(query)
    )


def _read_open_bound(clause):
    dates = tuple(stated_coverage_dates(clause))
    if len(dates) != 1 or excluded_open_bound(clause):
        return None
    ((match, (low, high)),) = dates
    before, after = clause[: match.start()], clause[match.end() :]
    bound = coverage_bound(before, after)
    if bound is None:
        return None
    upper, _ = bound
    day = high if upper else low
    value = civil_day.fromordinal(day).isoformat()
    if low != high and not match["month"] and len(match["iso"] or "") <= 4:
        value = value[:4]
    return upper, day, value


def has_open_bound(current, previous, upper, day):
    endpoint, other = ("end", "start") if upper else ("start", "end")
    other_value = getattr(current, other, None)
    prior = getattr(previous, other, None)
    return bool(
        current
        and (value := getattr(current, endpoint))
        and date_bounds(value)[upper] == day
        and (
            not other_value
            or prior
            and date_bounds(other_value)[not upper]
            == date_bounds(prior)[not upper]
        )
    )


def period_label(start, end):
    return excluded_range_label((start, end)).removeprefix("排除 ")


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


_OMISSION_PREFIX = "未套用的條件："


def omitted_notice(values, explanation=None):
    values = [
        label
        for label in dict.fromkeys(map(_omission_label, values))
        if any(char.isalnum() for char in label.removeprefix("排除"))
    ]
    if not values:
        return NoticeText("")
    return coded(
        "conditions_omitted",
        f"{_OMISSION_PREFIX}{'、'.join(values)}。"
        + _OMISSION_EXPLANATIONS.get(explanation or "", ""),
        labels=list(omission_labels(values)),
        **({"explanation": explanation} if explanation else {}),
    )


def merge_omitted_notice(notice, extra):
    """Extend an existing omission with the same explanation."""
    if not isinstance(notice, NoticeText) or len(notice.items) != 1:
        return None
    item = notice.items[0]
    params = item.get("params", {})
    if item.get("code") != "conditions_omitted" or params.get("explanation"):
        return None
    previous = params.get("labels")
    missing = extra.items[0].get("params", {}).get("labels")
    if not isinstance(previous, list) or not isinstance(missing, list):
        return None
    text = str(extra).removeprefix(_OMISSION_PREFIX)
    return coded(
        "conditions_omitted",
        f"{str(notice).removesuffix('。')}、{text}",
        labels=[*previous, *missing],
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
    other = other_clause_notice(clauses) if clauses else ""
    periods = (
        cross_period_words(query)
        if state.time is None and not (decisions and decisions.time)
        else []
    )
    if periods:
        generic = omitted_notice([UNRESOLVED_PERIOD])
        notices = [notice for notice in notices if notice != generic]
        other += _omitted_period_notices(periods, calendar.excluded_range)
    counts = [
        count
        for count in stated_record_counts(without_titles(query))
        if not any(count in clause for clause in clauses)
    ]
    if counts:
        other += omitted_notice(counts)
    if other:
        if len(notices) == 4:
            notices[-1] += other
        else:
            notices.insert(0, other)
    return notices


def _omitted_period_notices(periods, excluded_range):
    excluded = {int(value[:4]) for value in filter(None, excluded_range or ())}
    return join_notices(
        omitted_notice([period], "period")
        for period, years in periods
        if years != excluded
    )


def other_clause_notice(clauses):
    text = ", ".join(
        clause.rstrip(_TERMINAL_PUNCTUATION) for clause in clauses
    )
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return omitted_notice([f"「{excerpt}」"], "unsupported")
