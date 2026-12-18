"""Check explicitly written conditions against the committed search."""

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Literal

from search.catalog import spatial
from search.catalog.formats import EXTENSION_FORMATS
from search.planning.conditions import FORMATS
from search.planning.predicates import MAX_DAY, MIN_DAY, date_bounds

from .. import calendar, cues, extract, places
from ..calendar import _excluded_range
from ..commit import CommittedSearch
from ..contract import (
    _EXTENSION_LIST,
    _FORMAT_PLURAL,
    _FORMAT_PREFERENCE,
    _FORMAT_WORD,
    _LIST_SEPARATOR,
    _REMOVE_INCLUDED_FORMAT,
    _REPLACE_NAMED_FORMAT,
    _STANDALONE_SUFFIX,
    TurnRequest,
    _apply_exclusion_clauses,
    _exclusion_clauses,
    _file_exclusion_evidence,
    _file_format_text,
    _mask_file_edits,
    _required_format_replacement,
    format_parse_within_budget,
    required_format_edit,
    stated_formats,
)
from ..notice_codes import _items, coded
from ..time import open_time_operand
from .files import _suffix_operation

FileField = Literal["formats", "extensions"]


@dataclass(frozen=True)
class FileCondition:
    field: FileField
    values: tuple[str, ...]
    excluded: bool


@dataclass(frozen=True)
class Coverage:
    start: str | None
    end: str | None
    excluded: bool = False
    reversed: bool = False
    additive: bool = False
    cutoff: bool = False

    @property
    def days(self):
        return (
            date_bounds(self.start)[0] if self.start else MIN_DAY,
            date_bounds(self.end)[1] if self.end else MAX_DAY,
        )


@dataclass(frozen=True)
class Area:
    name: str
    keys: tuple[str, ...]
    excluded: bool


def _ranges(text, correction):
    for before, after, bounds in calendar.stated_range_parts(text):
        if not bounds or calendar._CATALOG_DATE_ROLE.search(before + after):
            continue
        start, end = bounds
        excluded = _excluded_range(before, after)
        reversed_order = date_bounds(start)[0] > date_bounds(end)[1]
        if reversed_order and (excluded or correction == (end, start)):
            start, end = end, start
            reversed_order = False
        yield Coverage(
            start,
            end,
            excluded,
            reversed_order,
            bool(re.fullmatch(extract._ADD_BEFORE, before.strip(), re.I)),
        )


def _coverage_clause(text):
    # A place or file exclusion in the same clause cannot negate a date.
    for pattern, place in cues._PLACE_EXCLUSIONS:
        text = pattern.sub(
            lambda match: (
                " " * len(match[0])
                if match["x"] and re.search(place, match["x"])
                else match[0]
            ),
            text,
        )
    for field in ("formats", "extensions"):
        edits = tuple(_file_exclusion_evidence(text, field))
        text = _mask_file_edits(text, edits)
    return text.strip()


def _coverage(text, correction):
    text = _coverage_clause(text)
    if not text:
        return ()
    parsed = calendar.calendar_text(text)
    if parsed.lunar_date:
        return ()
    if start := calendar.exclusion_lower_bound(parsed):
        return (Coverage(start, None, excluded=True, cutoff=True),)
    ranges = tuple(_ranges(text, correction))
    if ranges:
        return ranges
    normalized = calendar.without_quantities(
        calendar.english_month_text(text)[0]
    )
    dates = list(calendar.stated_coverage_dates(normalized))
    if len(dates) != 1:
        return ()
    match, _ = dates[0]
    interval = calendar.literal_interval(match[0])
    if not interval:
        return ()
    start, end = interval
    before, after = normalized[: match.start()], normalized[match.end() :]
    if _excluded_range(before, after):
        return (Coverage(start, end, excluded=True),)
    if opened := open_time_operand(normalized):
        return (Coverage(start, None) if opened[1] else Coverage(None, end),)
    if calendar.modified_date_scope(normalized, [match]):
        return ()
    return (Coverage(start, end, additive=bool(extract.added_period(text))),)


def _native_formats(text):
    for match in _FORMAT_WORD.finditer(text):
        names = stated_formats(match[0])
        values = tuple(sorted(value for value in FORMATS if value in names))
        if values:
            yield match.start(), match.end(), "formats", values
    for match in _FORMAT_PLURAL.finditer(text):
        yield match.start(), match.end(), "formats", (match[1].upper(),)


def _suffixes(text):
    spans = []
    for match in _EXTENSION_LIST.finditer(text.casefold()):
        values = tuple(
            value
            for item in re.split(_LIST_SEPARATOR, match["values"])
            if (value := item.removeprefix(".")) in EXTENSION_FORMATS
        )
        spans.append(match.span())
        if values:
            start, end = match.span("values")
            yield start, end, "extensions", values
    for match in _STANDALONE_SUFFIX.finditer(text.casefold()):
        if not any(start <= match.start() < end for start, end in spans):
            value = match[0][1:]
            if value in EXTENSION_FORMATS:
                yield match.start(), match.end(), "extensions", (value,)


def _files(text):
    if not format_parse_within_budget(text) or _FORMAT_PREFERENCE.search(text):
        return
    if _REMOVE_INCLUDED_FORMAT.fullmatch(text.rstrip(" .!?")):
        return
    if match := _REPLACE_NAMED_FORMAT.fullmatch(text.rstrip(" .!?")):
        text = match["value"]
    edits = tuple(_exclusion_clauses(text))
    if cues._FILE_QUESTION.search(text) and not (
        edits or required_format_edit(text)
    ):
        return
    replacement = _required_format_replacement(text)
    operation, _, _ = _suffix_operation(text)
    suffixes = (
        () if operation in {"remove", "withdraw"} else tuple(_suffixes(text))
    )
    operands = sorted(
        (
            *suffixes,
            *(
                item
                for item in _native_formats(text)
                if not any(
                    start <= item[0] < end for start, end, _, _ in suffixes
                )
            ),
        )
    )
    previous_end, previous_field, excluded = 0, None, False
    for index, (start, end, field, values) in enumerate(operands):
        before = text[previous_end:start]
        after = text[end:] if index == len(operands) - 1 else ""
        edit = next(
            (edit for edit in edits if edit.start() <= start < edit.end()),
            None,
        )
        carried = previous_field == field and bool(
            re.fullmatch(_LIST_SEPARATOR, before)
        )
        excluded = _excluded_range(before, after) or (carried and excluded)
        previous_end, previous_field = end, field
        if edit is not None:
            if edit.lastgroup not in {"add", "replace"}:
                continue
            excluded = True
        if replacement and field == "formats" and excluded and edit is None:
            if not set(values).intersection(replacement["values"]):
                continue
        yield FileCondition(field, values, excluded)


@lru_cache(maxsize=1)
def _area_words():
    names = {name for name, _ in spatial.areas().values()}
    names.update(map(spatial.area_name, spatial.areas()))
    names.update(spatial.regions())
    aliases = "|".join(
        map(re.escape, sorted(names, key=lambda n: (-len(n), n)))
    )
    aliases = aliases.replace("臺", "[臺台]").replace("縣", "[縣县]")
    return re.compile(
        f"{cues._ENGLISH_PLACE.pattern}|{aliases}|{cues._KNOWN_PLACE}",
        re.I,
    )


def _areas(text):
    distance = places.distance_evidence(text)
    standalone = places.filter_operand(text)
    for match in _area_words().finditer(text):
        name = match[0]
        before, after = text[: match.start()], text[match.end() :]
        if places._foreign_qualifies_place(after):
            continue
        scopes = places._list_name(name.translate(places._TRADITIONAL_SUFFIX))
        if not scopes:
            continue
        excluded = _excluded_range(before, after)
        located = places._EN_REGION_CUE.search(before)
        named = places._ADMIN_SUFFIX.search(
            name
        ) and places._AREA_ITEM_END.match(after)
        if excluded or not distance and (standalone or located or named):
            yield Area(name, scopes, excluded)


def _file_matches(state, condition):
    group = getattr(state, condition.field)
    side = "exclude" if condition.excluded else "include"
    applied = getattr(group, side, ())
    if condition.field == "extensions":
        return set(condition.values) <= set(applied)
    return bool(set(condition.values).intersection(applied))


def _coverage_matches(state, condition):
    if state.time is None or condition.reversed:
        return False
    low, high = state.time.compile()
    start, end = condition.days
    if condition.cutoff:
        return low >= start
    if condition.excluded:
        return high < start or end < low
    if condition.additive:
        return low <= start and end <= high
    return (not condition.start or start == low) and (
        not condition.end or end == high
    )


def _area_matches(state, condition):
    key = state.place
    if key and key.startswith("prefer:") and not condition.excluded:
        key = "county:" + key.removeprefix("prefer:")
    if not key or not key.startswith(("county:", "near:", "region:")):
        return False
    current = places._area_codes(key)
    if condition.excluded:
        return all(
            current.isdisjoint(places._area_codes(area))
            for area in condition.keys
        )
    return any(current <= places._area_codes(area) for area in condition.keys)


def _time_conflict(state, condition):
    return state.time is not None and (
        condition.reversed
        or condition.excluded
        and not _coverage_matches(state, condition)
    )


def _area_conflict(state, condition):
    return bool(
        condition.excluded
        and state.place
        and state.place.startswith(("county:", "near:", "region:"))
        and not _area_matches(state, condition)
    )


def _restore(request, committed, blocked):
    if not blocked:
        return committed
    fields = set(blocked)
    plan_patch: dict[str, object] = {
        field: "keep"
        for field in ("formats", "extensions")
        if field in blocked
    }
    if "time" in blocked:
        fields.add("unapplied_time")
        plan_patch.update(
            time_op="keep",
            time=None,
            lunar_time=None,
            relative_time=None,
            period_selection=None,
            time_clear_text=None,
        )
    if "place" in blocked:
        fields.add("place_anchor")
        plan_patch["place_evidence"] = None
    retained = {field: getattr(request.state, field) for field in fields}
    return replace(
        committed,
        plan=committed.plan.model_copy(update=plan_patch),
        state=committed.state.model_copy(update=retained),
    )


def _blocked(state, previous, files, periods, areas):
    if state.time != previous.time and any(
        _time_conflict(state, period) for period in periods
    ):
        yield "time"
    if state.place != previous.place and any(
        _area_conflict(state, area) for area in areas
    ):
        yield "place"
    for condition in files:
        group = getattr(state, condition.field)
        if (
            condition.excluded
            and group != getattr(previous, condition.field)
            and (
                set(condition.values).intersection(
                    getattr(group, "include", ())
                )
            )
        ):
            yield condition.field


def _file_label(condition, chinese):
    if chinese:
        action = "排除" if condition.excluded else "納入"
        field = "格式" if condition.field == "formats" else "副檔名"
    else:
        action = "Exclude" if condition.excluded else "Include"
        field = "format" if condition.field == "formats" else "extension"
    value = " / ".join(condition.values)
    return (
        f"{action}{field} {value}" if chinese else f"{action} {field} {value}"
    )


def _time_label(period, chinese):
    value = "–".join(dict.fromkeys(filter(None, (period.start, period.end))))
    if period.cutoff:
        return (
            f"排除 {value} 年以前的涵蓋期間"
            if chinese
            else f"Exclude coverage before {value}"
        )
    if chinese:
        edge = (
            ""
            if period.start and period.end
            else "起點"
            if period.start
            else "終點"
        )
        action = (
            "排除"
            if period.excluded
            else "納入"
            if period.additive
            else "設定"
        )
        return f"{action}涵蓋期間{edge} {value}"
    edge = (
        ""
        if period.start and period.end
        else " start"
        if period.start
        else " end"
    )
    action = (
        "Exclude" if period.excluded else "Add" if period.additive else "Set"
    )
    return f"{action} coverage{edge} {value}"


def _area_label(area, chinese):
    if chinese:
        action = "排除地區" if area.excluded else "指定地區"
    else:
        action = "Exclude area" if area.excluded else "Set area"
    return f"{action} {area.name}"


def _operand_pattern(value):
    if re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){0,2}", value):
        parts = (str(int(part)) for part in value.split("-"))
        return r"\s*[-./年月]\s*0?".join(parts)
    return re.escape(value)


def _already_reported(operands, notices):
    return any(
        item.get("code")
        in {
            "conditions_omitted",
            "place_exclusion_unapplied",
            "ambiguous_place",
        }
        and all(
            re.search(
                rf"(?<![A-Za-z0-9]){_operand_pattern(value)}(?![A-Za-z0-9])",
                item["text"],
                re.I,
            )
            for value in operands
        )
        for notice in notices
        for item in _items(notice)
    )


def guard_notice(query, omissions, notices):
    chinese = bool(re.search(r"[\u3400-\u9fff]", query))
    labels = list(
        dict.fromkeys(
            label
            for label, operands in omissions
            if not _already_reported(operands, notices)
        )
    )
    if not labels:
        return None
    if chinese:
        text = "未套用的條件：" + "、".join(labels) + "。可在條件列調整。"
    else:
        text = (
            "Filters not applied: "
            + ", ".join(labels)
            + ". You can edit them in the filter row."
        )
    return coded(
        "conditions_omitted",
        text,
        labels=[{"kind": "literal", "value": label} for label in labels],
        explanation="condition_row",
    )


def check_committed(
    request: TurnRequest, committed: CommittedSearch, prepared_calendar
):
    """Veto contradictions and name mismatches in the resulting state."""
    query = calendar._range_clause_text(
        calendar.without_quoted_titles(request.query)
    )
    clauses = tuple(extract.query_clauses(query))
    correction = None
    if prepared_calendar and prepared_calendar.range_correction:
        correction = prepared_calendar.range_correction.bounds
    periods = (
        tuple(
            period
            for text in clauses
            for period in _coverage(text, correction)
        )
        if cues.before_final_time_clear(query) is None
        else ()
    )
    edits = tuple(_exclusion_clauses(query))
    clear_exclusions = bool(edits and edits[-1].lastgroup == "clear")
    excluded_formats = set(_apply_exclusion_clauses([], edits))
    files = tuple(
        replace(condition, excluded=True)
        if condition.field == "formats"
        and excluded_formats.issuperset(condition.values)
        else condition
        for text in extract.file_edit_clauses(_file_format_text(request.query))
        for condition in _files(text)
        if not (
            clear_exclusions
            and condition.field == "formats"
            and condition.excluded
        )
    )
    areas = tuple(area for text in clauses for area in _areas(text))
    blocked = set(
        _blocked(committed.state, request.state, files, periods, areas)
    )
    committed = _restore(request, committed, blocked)
    state = committed.state
    chinese = bool(re.search(r"[\u3400-\u9fff]", request.query))
    labels = (
        tuple(
            (
                _time_label(period, chinese),
                tuple(filter(None, (period.start, period.end))),
            )
            for period in periods
            if not _coverage_matches(state, period)
        )
        + tuple(
            (_file_label(condition, chinese), condition.values)
            for condition in files
            if not _file_matches(state, condition)
        )
        + tuple(
            (_area_label(area, chinese), (area.name,))
            for area in areas
            if not _area_matches(state, area)
        )
    )
    return committed, labels
