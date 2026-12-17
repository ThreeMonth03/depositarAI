"""Read literal evidence for one conversation turn."""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property
from typing import Callable, TypeVar

from search.catalog.errors import UnsafeQuery
from search.catalog.query import MAX_QUERY_CHARS
from search.planning.contract import read_query
from search.planning.predicates import TEXT_FORMATS, date_bounds

from ..shared.stages import current_trace, record_planning
from . import cues, places
from .calendar import (
    CalendarText,
    calendar_text,
    civil_day_edit,
    closed_range_edit,
    date_edit_text,
    date_operand,
    english_month_text,
    exclusion_lower_bound,
    explicit_quantity_years,
    literal_interval,
    lunar_date_text,
    operation_date_spans,
    operation_period,
    search_calendar,
    stated_civil_periods,
    stated_coverage_dates,
    stated_month_ranges,
    stated_range_parts,
    stated_years,
    time_wording,
    without_quantities,
    without_quoted_titles,
    without_titles,
)
from .check import evidence as decision_evidence
from .check import language_cues
from .commit import (
    closed_replacement_period,
    initial_topic,
    pending_half_year,
)
from .contract import (
    _EXTENSION_WORD,
    _FORMAT_PLURAL,
    _FORMAT_WORD,
    _STANDALONE_SUFFIX,
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
    ConditionEdit,
    ConditionEditRequest,
    ConditionFormatEdit,
    Interval,
    MapArea,
    RelativeTime,
    TurnRequest,
    _civil_bounds,
    _split_clauses,
    carries_formats,
    carries_time,
    clears_files,
    dated_format_replacement,
    extension_filter_operand,
    file_format_filter,
    file_request_residual,
    file_request_words,
    format_replacement,
    names_extension,
    names_recoverable_file_format,
    request_extension_operand,
    stated_format_edit,
    unresolved_reference,
    without_file_description,
)
from .time import (
    durations,
    literal_spec,
    open_time_operand,
    relative_literals,
    resolve_relative,
    stated_calendar_offsets,
    time_only,
)

_NARRATIVE_RECENT = re.compile(
    r"(?:^|(?<=[,.;!?。、\s])|(?<=我|們|们|師|师|授))最近"
    r"(?:都|也|一直)?(?:正在|在|忙著|忙着|忙|開始|开始|打算|準備|准备)"
    r"(?=寫|写|做|讀|读|研究|整理|撰寫|撰写|規劃|规划|進行|进行|修|學|学"
    r"|上課|上课|趕|赶|處理|处理|分析|找|查|蒐集|收集|搜集|看)"
)


_ENGLISH_NARRATIVE_RECENT = re.compile(
    r"^(I|we)\s+recently\s+"
    r"(?=(?:[a-z]+ed|began|left|went|took|wrote)\b"
    r"[^,.;!?。]*[,.;!?。]\s*(?:please\s+)?"
    r"(?:(?:find|search for|look for|show me)\b|請?找))",
    re.IGNORECASE,
)


def has_bare_recent(query):
    """Conservative lexical guard, not a general natural-language date parser.

    A quantified duration still goes to the planner. Unqualified recency must
    be clarified even if the model would silently drop it or invent a range.
    A rolling duration in the same text (近十年) is the time the user
    means: it ends today, so it keeps the recent data bare recency asks
    for. A named period or a date could leave that out and is still asked
    about. 最近 telling the user's own activity is no time condition.
    Inspect only this turn, so an explicit answer can resolve pending recency.


    T09.
    """
    if durations(query):
        return False
    text = _ENGLISH_NARRATIVE_RECENT.sub(r"\1 ", query)
    return cues.bare_recency(_NARRATIVE_RECENT.sub("", text))


_ADD_BEFORE = (
    r"(?:再|也|還|还|另外)\s*(?:加上|加入|納入|纳入|加|要|包含|包括)"
    r"|加上|加入|納入|纳入|(?:also|add|plus)\b"
)


_ADD_AFTER = (
    r"也(?:要|可以|加上|加入|(?:請|请)?(?:算進去|算进去|納入|纳入))"
    r"|(?<![a-z])too|as\s+well"
)


_ADD_FILLER = r"\s*的?\s*(?:資料|资料|數據|数据|場次|场次|紀錄|记录|data)?\s*"


_KEEP_PERIOD = (
    r"\s*[,、;]\s*(?:前面|先前|之前|原本|原先)(?:限定的|指定的)?"
    r"(?:那一段|那段|的?時間|的?期间|的?期間)(?:也要|也請|也请|仍要)?\s*保[留持]"
)


_ADDED_TIME = re.compile(
    rf"(?:(?:{_ADD_BEFORE})\s*(?P<before>[^,.;!?。]+?){_ADD_FILLER}"
    rf"|(?P<after>[^,.;!?。]+?){_ADD_FILLER}(?:{_ADD_AFTER}))"
    rf"(?:{_KEEP_PERIOD})?",
    re.IGNORECASE,
)


def added_period(query):
    """The period in a standalone addition or its retain-period phrase.

    T05.
    """
    match = _ADDED_TIME.fullmatch(query.rstrip("。.!~ "))
    if match is None:
        return None
    return literal_interval((match["before"] or match["after"]).strip())


def period_addition(query):
    standalone = added_period(query)
    if standalone is not None:
        return standalone, True
    for clause in re.split(r"[,;、。!?]", query):
        if (period := added_period(clause.strip())) is not None:
            return period, False
    return None, False


def literal_refinement(request):
    """Already-scoped session + an entire date/format literal, never free text.

    Scope classification can misclassify bare clarification replies. Such
    literals cannot contain instructions; all other text still goes through it.
    The planner and condition validator still run, even for a literal reply.


    A01, T06, T07.
    """
    if not request.query or not (request.state.has_search or request.pending):
        return False
    if request.query.upper() in TEXT_FORMATS:
        return True
    if explicit_day(request) or pending_half_year(request):
        return True
    calendar = _read_calendar(request.query)
    if not calendar.reason and calendar.literal:
        return True
    if not re.fullmatch(r"[0-9]{4}(?:年|(?:-[0-9]{1,2}){0,2})", request.query):
        return False
    try:
        date_bounds(request.query.removesuffix("年"))
    except ValueError:
        return False
    return True


def explicit_day(request):
    """Read literal evidence for T07."""
    # A separate pending request may name its own topic or file conditions.
    if not request.state.topic or (
        request.pending and civil_day_edit(request.pending) is None
    ):
        return None
    calendar = civil_day_edit(request.query)
    return calendar.exact if calendar else None


def filter_clauses(query):
    named_file = file_request_residual(query) is not None
    for clause in query_clauses(query):
        if named_file and not file_request_words(clause):
            continue
        if (
            request_extension_operand(clause)
            or file_format_filter(clause)
            or places.area_list_operand(clause)
        ):
            yield clause
        else:
            yield from (
                part.strip() for part in clause.split("、") if part.strip()
            )


def calendar_for_search(query):
    """Read literal evidence for T01, T02, T03, T04, T14."""
    return search_calendar(query, (MIN_CONDITION_YEAR, MAX_CONDITION_YEAR))


def _read_calendar(query, *, for_search=False):
    _, error = read_query(query)
    if error is not None:
        return CalendarText(query, reason="unreadable")
    return calendar_for_search(query) if for_search else calendar_text(query)


def literal_search_time(text, request, calendar):
    if calendar.reason or calendar.lunar_date:
        return None
    if opened := open_time_operand(text):
        phrase, lower = opened
        endpoint = literal_search_time(
            phrase, request, _read_calendar(phrase, for_search=True)
        )
        if endpoint:
            return (
                Interval(start=endpoint.start, end=None)
                if lower
                else Interval(start=None, end=endpoint.end)
            )
        return None
    year = committed_year(request.state.time)
    bounds = (
        calendar.assumed_range
        or closed_range_edit(calendar.query, year)
        or literal_interval(calendar.query)
    )
    if bounds:
        return Interval(start=bounds[0], end=bounds[1])
    if interval := date_operand(calendar.query, calendar.query):
        return interval
    try:
        mode, unit, value = literal_spec(text)
        bounds = resolve_relative(
            RelativeTime(
                kind="relative", text=text, mode=mode, unit=unit, value=value
            ),
            request.context.model_dump() if request.context else None,
            text,
        )
        return Interval.model_validate(bounds)
    except (ValueError, OverflowError):
        return None


def cue_text(request, waived):
    """A bare answer to a pending question carries that question's cues.

    A26, P12.
    """
    if request.pending and (waived or literal_refinement(request)):
        return request.pending
    return request.query


_COVERAGE_RANGE_PREFIX = re.compile(
    r"^(?:for\s+(?:this search|these results)\s*[:,]?\s*)?"
    r"(?:use|set|change|switch|replace)\s+"
    r"(?:(?:the\s+)?(?:coverage|time range|date range|period|dates?|it)\s+)?"
    r"(?:(?:to|from|with)\s+)?",
    re.I,
)


_COVERAGE_TAIL_JOIN = re.compile(
    r"^(?:instead\b\s*)?[,，、;；]?\s*"
    r"(?:(?:\b(?:and|but|plus|also)\b|[並并]且|[且並并和與与]|以及)\s*)?",
    re.I,
)


_COVERAGE_EDIT_INTRO = re.compile(
    r"^(?:please\s+)?(?:(?:change|switch|set|use|limit)\s+(?:the\s+)?)?"
    r"(?:(?:date range|time range|coverage(?: period)?|period|dates?|it)\s+)?"
    r"(?:(?:to|from|between)\s*)?$"
    r"|^(?:請\s*)?(?:把|將|将)?\s*"
    r"(?:[時时]間|日期|[資资]料)?(?:涵[蓋盖]|覆[蓋盖]|期間|期间|範圍|范围)*"
    r"\s*(?:[改換换][為为成]|[調调]整[成為为到]|[縮缩]到|[從从])?\s*$",
    re.I,
)


_COVERAGE_EDIT_SPLIT = re.compile(
    r"\s*(?:[;；]|[,，、](?!\s*\.)|"
    r"(?:(?:\band\b|\bbut\b|\bplus\b|\balso\b|[並并]且?|且|以及)\s*)"
    r"(?=(?:keep|retain|only|exclude|excluding|without|except|drop|omit|"
    r"do not|don['’]t|add|include|change|switch|set|withdraw|undo|lift)\b"
    r"|只要|保留|排除|剔除|不要|不含|加上|加入|增列|(?:取消|解除)排除"
    r"|[改換换]|[將将]時間|把時間))\s*",
    re.I,
)


@dataclass(frozen=True)
class Unreadable:
    """A parser rejected the evidence at a lazy read boundary."""

    error: ValueError | OverflowError | UnsafeQuery

    def __bool__(self) -> bool:
        raise TypeError("read unreadable evidence with read_value()")

    def __iter__(self):
        raise TypeError("read unreadable evidence with read_value()")


_ReadOwner = TypeVar("_ReadOwner")
_ReadValue = TypeVar("_ReadValue")


def read_value(value: _ReadValue | Unreadable) -> _ReadValue:
    """Return the evidence or raise its original exception."""
    if isinstance(value, Unreadable):
        raise value.error
    return value


def read_planning_value(value: _ReadValue | Unreadable) -> _ReadValue:
    """Apply the existing planning error contract at S2 read sites."""
    if isinstance(value, Unreadable) and not isinstance(
        value.error, ValueError
    ):
        raise ValueError("unreadable evidence") from value.error
    return read_value(value)


def _read_field(
    reader: Callable[[_ReadOwner], _ReadValue],
) -> cached_property[_ReadValue | Unreadable]:
    @cached_property
    def value(owner):
        try:
            return reader(owner)
        except (ValueError, OverflowError, UnsafeQuery) as error:
            return Unreadable(error)

    return value


@dataclass(frozen=True)
class UnreadableClause:
    """Record a clause the calendar reader cannot accept."""

    text: str


def _single_coverage_edit(request):
    clauses = _COVERAGE_EDIT_SPLIT.split(request.query)
    reads = []
    for index, clause in enumerate(clauses):
        if not clause and index == 0:
            continue
        text = _COVERAGE_RANGE_PREFIX.sub("", date_edit_text(clause))
        calendar = _read_calendar(text, for_search=True)
        if calendar.reason == "unreadable":
            return UnreadableClause(clause)
        if time_only(calendar.query):
            reads.append((index, text, calendar))
    if len(reads) != 1:
        return None
    index, text, calendar = reads[0]
    if any(
        not (names_extension(c) or file_format_filter(c))
        for c in clauses[:index]
    ):
        return None
    clauses.pop(index)
    if not any(map(names_extension, clauses)):
        return None
    period = literal_search_time(text, request, calendar)
    bounds = (
        (period.start, period.end)
        if period and period.start and period.end
        else None
    )
    return bounds, tuple(clauses), False


def coverage_edit_clauses(request, calendar):
    if request.pending or calendar.lunar_date or not request.state.has_search:
        return None
    if not names_extension(request.query):
        return None
    query = _COVERAGE_RANGE_PREFIX.sub("", request.query, count=1)
    ranges = tuple(stated_range_parts(query))
    if not ranges:
        return _single_coverage_edit(request)
    if len(ranges) != 1:
        return None
    before, after, bounds = ranges[0]
    *leading, intro = _COVERAGE_EDIT_SPLIT.split(before.strip())
    if any(not (names_extension(c) or file_format_filter(c)) for c in leading):
        return None
    intro = date_edit_text(intro.strip().rstrip(":："))
    addition = bool(re.fullmatch(_ADD_BEFORE, intro, re.I))
    if not addition and not _COVERAGE_EDIT_INTRO.fullmatch(intro):
        return None
    after = _COVERAGE_TAIL_JOIN.sub("", after.strip(), count=1)
    clauses = [c for c in (*leading, *_COVERAGE_EDIT_SPLIT.split(after)) if c]
    if any(map(names_extension, clauses)):
        return bounds, tuple(clauses), addition
    return None


def coverage_file_clauses(calendar):
    """Read a coverage edit and its independently grounded file clauses.

    F04, F07.
    """
    correction = calendar.range_correction
    if not correction or calendar.reason:
        return None
    if correction.coverage_only:
        return ()
    prefix = _COVERAGE_RANGE_PREFIX.sub("", correction.before, count=1)
    if date_edit_text(prefix):
        return None
    suffix = correction.after.strip().rstrip(".!?。")
    if not suffix or suffix.casefold() == "instead":
        return ()
    join = _COVERAGE_TAIL_JOIN.match(suffix)
    clauses = tuple(filter_clauses(suffix[join.end() :]))
    if clauses and all(
        file_format_filter(c) or extension_filter_operand(c) for c in clauses
    ):
        return clauses
    return None


_CONDITION_CLAUSE = re.compile(
    r"^(?:只(?:要|看|挑|留|保留)|至少|最多|優先|限定|按.+排序|"
    r"only\b|at least\b|within\b)",
    re.IGNORECASE,
)


def file_edit_clauses(query):
    for clause in filter_clauses(query):
        yield from _COVERAGE_EDIT_SPLIT.split(clause)


def query_clauses(query):
    return (
        part.strip()
        for part in list(_split_clauses(query))[::2]
        if part.strip()
    )


def committed_year(time):
    if time and time.start and time.end and time.start[:4] == time.end[:4]:
        return time.start[:4]
    return None


_COVERAGE_WORDS = re.compile(
    r"涵[蓋盖]|覆[蓋盖]|[調调]出|[瀏浏][覽览]|副[檔档]名|"
    r"(?:日期|年份|年度|期間|期间|範圍|范围|時間|时间|"
    r"[紀记記]錄|[清列][單单]|[資资]料(?:集)?|[檔档]案)"
    r"(?:範圍|范围)?(?:[為为]|是)?(?=\W|$)"
    r"|(?<![\u3400-\u9fff])(?:查|為|为|由|自|至|到)(?![\u3400-\u9fff])"
    r"|\b(?:browse|fetch|pull up|covers?|covering|coverage|"
    r"from|back to|through|between|until|during|years?|dates?|"
    r"period|range|spanning|spans?)\b",
    re.I,
)


_BROWSE_WORDS = re.compile(
    r"所涵[蓋盖]|可(?:以|供)?下[載载]|可用|下[載载]|提供|只列|只收|只接受"
    r"|目錄(?:中|裡|內)?|清單|資料集|數據集|紀錄|檔案|格式(?:[為为]|是)?"
    r"|所|的|限|從|从|倒推到|涵蓋|期間|年份"
    r"|\b(?:all|whatever|available|anything|downloadable|downloads?|list|"
    r"catalog(?:ue)?|datasets?|data sets?|records?|files?|entries|format|"
    r"inclusive|required|require|only|provided|its|will|do|please|fine|"
    r"as|is|are|use|span|down\s+to|which|what|that|me|there|for|with|in|and)\b",
    re.I,
)


def coverage_subject(query, *, browse=False):
    """Find subject text after removing civil dates and file operands."""
    if browse and cues.titled_lookup(query, title_only=True):
        return query
    for match, _ in reversed(tuple(stated_coverage_dates(query))):
        query = query[: match.start()] + " " + query[match.end() :]
    residual = file_request_residual(query)
    text = _COVERAGE_WORDS.sub(" ", query if residual is None else residual)
    if browse:
        text = _BROWSE_WORDS.sub(" ", without_file_description(text))
    parts = map(file_request_words, query_clauses(text))
    return " ".join(
        part for part in parts if any(char.isalpha() for char in part)
    )


def topic_residual(text):
    """Remove recognized condition clauses before checking proposed words."""
    return " ".join(
        coverage_subject(clause.text)
        for clause in read_planning_value(text.filters)
        if not (
            clause.is_filter
            or carries_time(clause.text)
            or carries_formats(clause.text)
            or clears_files(clause.text)
        )
    )


def join_fallback_topic(clauses, *, separator=", "):
    """Keep the leading whole clauses within the plan's topic limit."""
    parts = []
    length = 0
    for clause in clauses:
        clause = " ".join(unicodedata.normalize("NFKC", clause).split())
        if not clause:
            continue
        length += len(clause) + (len(separator) if parts else 0)
        if length > MAX_QUERY_CHARS:
            if parts:
                break
            # A lone long clause should still leave a searchable subject.
            prefix = clause[:MAX_QUERY_CHARS]
            if clause[MAX_QUERY_CHARS] != " " and not prefix.endswith(" "):
                prefix = prefix.rpartition(" ")[0] or prefix
            return prefix.rstrip()
        parts.append(clause)
    return separator.join(parts)


def fallback_clauses(request):
    subjects, operands = [], []
    named_file = file_request_residual(request.query) is not None
    for clause in query_clauses(request.query):
        if named_file and not file_request_words(clause):
            continue
        if (
            time_only(date_edit_text(clause))
            or file_format_filter(clause)
            or request_extension_operand(clause)
        ):
            operands.append(clause)
        elif (
            not _CONDITION_CLAUSE.match(clause)
            and not unresolved_reference(clause)
            and cues.searchable_clue(clause)
        ):
            residual = file_request_residual(clause)
            if residual:
                operands.append(clause)
            subjects.append(residual if residual is not None else clause)
    return subjects, operands


def condition_clause(text):
    """Read the shape of a detached condition clause (A24, C12)."""
    return bool(_CONDITION_CLAUSE.match(text))


_DATE_PART_EDIT = re.compile(
    r".+年\s*(?:上半年|下半年|第?[一二三四1-4]季|Q[1-4])", re.I
)


@dataclass(frozen=True)
class DateEvidence:
    """Read civil and calendar wording (T01–T04, T06–T12, T16, T23, C12)."""

    calendar: CalendarText
    time_only: bool
    relative: tuple[str, ...]
    bare_recent: bool
    recent_updates: bool
    prefers_latest: bool
    time_wording: bool
    quantity_years: frozenset[str]
    before_final_clear: str | None
    clears_time: bool
    english_month: bool
    _request: TurnRequest = field(repr=False)

    @_read_field
    def exact_day(self) -> str | None:
        return explicit_day(self._request)

    @_read_field
    def pending_half_year(self) -> tuple[str, str] | None:
        return pending_half_year(self._request)

    @_read_field
    def added_period(self) -> tuple[str, str] | None:
        return period_addition(self._request.query)[0]

    @_read_field
    def coverage_bounds(self) -> frozenset[tuple[int, int]]:
        english, _ = english_month_text(self._request.query)
        return _coverage_bounds(without_titles(english), self._request.context)

    @_read_field
    def lower_bound_before_clear(self) -> str | None:
        if self.before_final_clear:
            return exclusion_lower_bound(
                _read_calendar(self.before_final_clear), standalone=True
            )
        return None

    @_read_field
    def standalone_lower_bound(self) -> str | None:
        return exclusion_lower_bound(self.calendar, standalone=True)

    @_read_field
    def exclusion_lower_bound(self) -> str | None:
        return exclusion_lower_bound(self.calendar)

    @_read_field
    def part_year(self) -> tuple[str, str] | None:
        if (
            self._request.pending
            or self.calendar.reason
            or self.calendar.assumed_range
            or not self.time_only
        ):
            return None
        return _read_part_year(
            date_edit_text(self._request.query), self.calendar
        )


@dataclass(frozen=True)
class FileEvidence:
    """Read stated and replacement file operands (F01–F07, F11)."""

    _query: str

    @_read_field
    def residual(self) -> str | None:
        return file_request_residual(self._query)

    @_read_field
    def replacement(self) -> ConditionFormatEdit | Unreadable | None:
        if target := cues.condition_switch_target(self._query):
            return format_replacement(f"改成 {target}")
        if stated_format_edit(self._query):
            return self.standalone_replacement
        return None

    @_read_field
    def mixed_replacement(self) -> ConditionFormatEdit | None:
        if not cues.condition_switch_target(
            self._query
        ) and stated_format_edit(self._query):
            return format_replacement(self._query, allow_other_clauses=True)
        return None

    @_read_field
    def standalone_replacement(self) -> ConditionFormatEdit | None:
        return format_replacement(self._query)

    @_read_field
    def clears_files(self) -> bool:
        return clears_files(self._query)

    @_read_field
    def recoverable_format(self) -> bool:
        return names_recoverable_file_format(self._query)


@dataclass(frozen=True)
class ClauseEvidence:
    """Read routing and continuity wording.

    A07, A08, A19, A21, A23–A26, P12, P13, C07.
    """

    cues: cues.Cues
    query_cues: cues.Cues
    titled_lookup: str | None
    catalog_use_subject: str | None
    defers_search: bool
    known_item: bool
    file_contents: bool
    file_rows: bool
    condition_switch: str | None
    condition_switch_is_time: bool
    topic_switch: str | None
    retained_switch: str | None
    condition_retention: tuple[tuple[bool, bool], ...]
    carries_time: bool
    historic_eras: tuple[str, ...]
    comparison_entities: tuple[str, ...]
    research_subjects: tuple[str, ...]
    open_direction: str | None
    place_replacement: bool


@dataclass(frozen=True)
class FilterClause:
    """Read a standalone operand (T08, F06, F09, P03, P04)."""

    text: str
    date_text: str
    is_filter: bool
    area: str | None
    area_list: bool
    ambiguous_area: bool
    extension: tuple[tuple[str, ...], bool] | None
    _is_date: bool
    _request: TurnRequest = field(repr=False)

    @_read_field
    def date(self) -> CalendarText | None:
        if self._is_date:
            return _read_calendar(self.date_text, for_search=True)
        return None

    @_read_field
    def period(self) -> Interval | Unreadable | None:
        date = self.date
        if isinstance(date, Unreadable):
            return date
        if date:
            return literal_search_time(self.date_text, self._request, date)
        return None


@dataclass(frozen=True)
class FilterBarEvidence:
    """Record structured client inputs (P09, C08)."""

    edit: ConditionEdit | None = None
    map_area: MapArea | None = None


@dataclass(frozen=True)
class TextEvidence:
    """Record the text variants and filters (A26, F09, P01, P11, P15, P17)."""

    original_query: str
    language: str | None
    _request: TurnRequest = field(repr=False)
    _waived: bool = False

    @property
    def query(self) -> str:
        return self._request.query

    @property
    def pending(self) -> str | None:
        return self._request.pending

    @property
    def empty_query(self) -> bool:
        return not self.query

    @_read_field
    def calendar(self) -> CalendarText:
        return _read_calendar(
            self.query or self.original_query, for_search=not self._waived
        )

    @_read_field
    def cue_query(self) -> str:
        return cue_text(self._request, self._waived)

    @_read_field
    def clauses(self) -> ClauseEvidence | Unreadable:
        cue_query = self.cue_query
        if isinstance(cue_query, Unreadable):
            return cue_query
        return _read_clauses(self._request, cue_query)

    @_read_field
    def dates(self) -> DateEvidence | Unreadable:
        calendar = self.calendar
        if isinstance(calendar, Unreadable):
            return calendar
        return _read_dates(self._request, calendar)

    @_read_field
    def closed_switch(self) -> tuple[str, str] | tuple[()] | None:
        query = self.query
        return _read_closed_switch(
            query,
            cues.condition_switch_target(query),
            self._request.state.time,
        )

    @_read_field
    def raw_time_wording(self) -> bool:
        return time_wording(self.query)

    @_read_field
    def raw_relative(self) -> tuple[str, ...]:
        return tuple(relative_literals(self.query))

    @_read_field
    def files(self) -> FileEvidence:
        return FileEvidence(self.query)

    @_read_field
    def dated_replacement(self) -> ConditionFormatEdit | Unreadable | None:
        calendar = self.calendar
        if isinstance(calendar, Unreadable):
            return calendar
        if context := calendar.exact_context:
            return dated_format_replacement(*context)
        return None

    @_read_field
    def mixed_file_edit(
        self,
    ) -> (
        tuple[tuple[str, str] | None, tuple[str, ...], bool]
        | UnreadableClause
        | Unreadable
        | None
    ):
        calendar = self.calendar
        if isinstance(calendar, Unreadable):
            return calendar
        return coverage_edit_clauses(self._request, calendar)

    @_read_field
    def filters(self) -> tuple[FilterClause, ...]:
        return tuple(
            _read_filter_clause(clause, self._request)
            for clause in filter_clauses(self.query)
        )

    @_read_field
    def filter_only(self) -> bool | Unreadable:
        if not self.query or self.pending:
            return False
        filters = self.filters
        if isinstance(filters, Unreadable):
            return filters
        return bool(filters) and all(clause.is_filter for clause in filters)

    @_read_field
    def distance(self) -> bool:
        return places.distance_evidence(self.original_query)

    @property
    def fallback(self):
        return fallback_clauses(self._request)

    @property
    def literal_switch_range(self):
        return closed_range_edit(self.query, None)

    @property
    def unresolved_reference(self):
        return unresolved_reference(self.query)

    @property
    def initial_topic(self):
        return initial_topic(self._request)

    @property
    def temporal_query(self):
        return without_titles(self.query)

    @property
    def rolling_only(self):
        text = self.temporal_query
        rolling = durations(text)
        return (rolling or has_bare_recent(text)) and relative_literals(
            text
        ) == rolling

    @property
    def explicit_time_clear(self):
        return bool(
            re.search(
                r"取消|不限|移除|清除|\b(?:remove|clear)\b",
                self.query,
                re.IGNORECASE,
            )
        )

    @property
    def time_wording(self):
        """Read the selected wording with the parser's own error contract."""
        return time_wording(self.query)

    @property
    def has_raw_time(self):
        return self.time_wording or bool(relative_literals(self.query))

    @property
    def added_period(self):
        return period_addition(self.query)[0]

    @property
    def explicit_coverage_year(self) -> Interval | None:
        return decision_evidence.explicit_coverage_year(self._request)

    @property
    def whole_date_operand(self) -> Interval | None:
        return self.date_operand(self.query)

    def coverage_date_literals(self):
        yield from (match[0] for match, _ in stated_coverage_dates(self.query))

    def date_operand(self, quote: str) -> Interval | None:
        return date_operand(self.query, quote)

    @property
    def literal_lunar(self):
        return lunar_date_text(self.query)

    @property
    def refinement_ranges(self):
        year = committed_year(self._request.state.time)
        query = self.temporal_query
        if not year or stated_years(query):
            return frozenset()
        return frozenset(
            bounds
            for clause in list(_split_clauses(query))[::2]
            if (bounds := closed_range_edit(clause.strip(), year)) is not None
        )

    def closed_period(self, calendar, *, ignore_rolling=False):
        return closed_replacement_period(
            self.query, calendar, ignore_rolling=ignore_rolling
        )

    def grounds_time_clear(self, quote):
        return cues.grounds_time_clear(self.query, quote)

    @_read_field
    def area_update(self) -> tuple[str, str] | None:
        return places.area_update(self.query)

    @_read_field
    def updated_object(self) -> str | None:
        return cues.updated_object(self.query, self._request.state.topic)


@dataclass(frozen=True)
class TurnEvidence:
    """Keep evidence from user wording and structured input distinct."""

    text: TextEvidence | None
    filter_bar: FilterBarEvidence


def read(
    request: TurnRequest | ConditionEditRequest,
    *,
    waiver: str | None = None,
) -> TurnEvidence:
    """Read literal text and structured filter inputs for this turn."""
    if isinstance(request, ConditionEditRequest):
        return TurnEvidence(None, FilterBarEvidence(edit=request.edit))
    query, language = language_cues.dataset_language(
        places.without_distance(request.query)
    )
    pending = places.without_distance(request.pending or "") or None
    effective = request.model_copy(
        update={"query": waiver or query, "pending": pending}
    )
    text = TextEvidence(request.query, language, effective, waiver is not None)
    return TurnEvidence(
        text,
        FilterBarEvidence(map_area=request.map_area),
    )


def record_read(evidence, calendar=None):
    """Describe the evidence used without materializing lazy reads."""
    if current_trace.get() is None:
        return
    if evidence.text is None:
        record_planning("Read", ["condition_row"])
        return
    text = evidence.text
    found = ["text"]
    if text.pending:
        found.append("pending")
    if text.language:
        found.append("language")
    if evidence.filter_bar.map_area:
        found.append("map_area")
    if calendar and any(
        (
            calendar.exact,
            calendar.assumed_range,
            calendar.english_range,
            calendar.edit_range,
            calendar.lunar_date,
        )
    ):
        found.append("date")
    record_planning("Read", found)


def _read_clauses(request, cue_query):
    query = request.query
    subject, *conditions = tuple(query_clauses(query)) or ("",)
    target = cues.condition_switch_target(query)
    found = cues.read(query)
    return ClauseEvidence(
        cues=found if cue_query == query else cues.read(cue_query),
        query_cues=found,
        titled_lookup=cues.titled_lookup(query),
        catalog_use_subject=cues.catalog_use_subject(query),
        defers_search=cues.defers_search(query),
        known_item=cues.refers_to_known_item(query),
        file_contents=cues.asks_file_contents(query),
        file_rows=cues.requests_file_rows(query),
        condition_switch=target,
        condition_switch_is_time=bool(target and time_only(target)),
        topic_switch=cues.topic_switch_target(query, request.state.topic),
        retained_switch=cues.topic_switch_target(subject, request.state.topic),
        condition_retention=tuple(
            (carries_time(c), clears_files(c)) for c in conditions
        ),
        carries_time=carries_time(query),
        historic_eras=tuple(cues.historical_eras(query)),
        comparison_entities=tuple(cues.comparison_entities(query)),
        research_subjects=tuple(
            cues.research_subjects(query, pending=request.pending)
        ),
        open_direction=cues.open_direction_subject(query),
        place_replacement=cues.place_replacement(query),
    )


def _read_dates(request, calendar):
    query = request.query
    temporal = without_titles(query)
    english, _ = english_month_text(query)
    date_text = date_edit_text(query)
    before_clear = cues.before_final_time_clear(query)
    return DateEvidence(
        calendar=calendar,
        time_only=time_only(date_text),
        relative=tuple(relative_literals(temporal))
        if not calendar.lunar_date
        else (),
        bare_recent=has_bare_recent(temporal),
        recent_updates=bool(re.search(r"\brecent updates?\b", temporal, re.I)),
        prefers_latest=cues.prefers_latest(temporal),
        time_wording=time_wording(temporal),
        quantity_years=frozenset(explicit_quantity_years(temporal)),
        before_final_clear=before_clear,
        clears_time=cues.clears_time(query),
        english_month=english != query,
        _request=request,
    )


def _read_closed_switch(query, target, previous_time):
    if target and time_only(target):
        if interval := literal_interval(_read_calendar(target).query):
            return interval
    return closed_range_edit(target or query, committed_year(previous_time))


def _read_part_year(date_text, calendar):
    if (
        calendar.exact
        or calendar.lunar_date
        or relative_literals(date_text)
        or not _DATE_PART_EDIT.fullmatch(date_text)
    ):
        return None
    periods = stated_civil_periods(calendar.query)
    if len(periods) == 1:
        period = _civil_bounds(*periods.pop())
        return period.start, period.end
    return None


def _coverage_bounds(text, context):
    return frozenset(
        stated_civil_periods(text)
        | stated_month_ranges(text)
        | stated_calendar_offsets(text, context)
    )


def _extension_evidence(operand):
    if operand is None:
        return None
    values, negated = operand
    return tuple(values), negated


def _read_filter_clause(clause, request):
    text = date_edit_text(clause)
    area = places.filter_operand(clause)
    area_list = places.area_list_operand(clause)
    ambiguous = bool(places.ambiguous_area_operand(clause))
    is_time = time_only(text)
    extension = request_extension_operand(clause, with_topic=True)
    return FilterClause(
        text=clause,
        date_text=text,
        is_filter=bool(
            area
            or area_list
            or ambiguous
            or is_time
            or file_format_filter(clause)
            or request_extension_operand(clause)
        ),
        area=area,
        area_list=area_list,
        ambiguous_area=ambiguous,
        extension=_extension_evidence(extension),
        _is_date=is_time and not (area or area_list or ambiguous),
        _request=request,
    )


def read_text(request: TurnRequest):
    """Read an already selected query without preparing another variant."""
    return TextEvidence(request.query, None, request)


# Closed names of selectable fields and list sides.
OPERATION_FIELDS = {
    "time": re.compile(
        r"涵蓋|覆蓋|期間|範圍|日期|時間|\b(?:coverage|date|period|time)\b",
        re.I,
    ),
    "time_start": re.compile(r"起始|下限|起點|開始|\b(?:start|lower)\b", re.I),
    "time_end": re.compile(r"結束|上限|終點|截止|\b(?:end|upper)\b", re.I),
    "formats": re.compile(r"格式|\bformats?\b", re.I),
    "extensions": re.compile(_EXTENSION_WORD, re.I),
    "place": re.compile(
        r"地區|區域|地理|位置|縣市|\b(?:area|region|place|location|geograph\w*)\b",
        re.I,
    ),
}
FILE_SIDES = {
    "include": re.compile(
        r"納入|包含|允許|要求|必須|\b(?:includ\w*|allow\w*|requir\w*|accept\w*)\b",
        re.I,
    ),
    "exclude": re.compile(
        r"排除|封鎖|拒絕|不含|\b(?:exclu\w*|block\w*|den\w*|ban\w*)\b", re.I
    ),
}
MODE_VALUES = {
    "any": re.compile(r"任一|任意|至少一|\b(?:any|either|one of)\b", re.I),
    "all": re.compile(
        r"全部|所有|同時|兩者|皆|都|\b(?:all|both|every|each)\b", re.I
    ),
}
_OPERATION_PUNCTUATION = re.compile(r"[,，;；。!?！？]|\.(?=\s|$)")


@dataclass(frozen=True)
class OperationSpan:
    target: str
    start: int
    end: int
    literal: bool = True

    def inside(self, start, end):
        return start <= self.start and self.end <= end


def operation_clause(query, span):
    """Return the punctuation-delimited source around a missed literal."""
    text = without_quoted_titles(query)
    left = 0
    for boundary in _OPERATION_PUNCTUATION.finditer(text):
        if boundary.start() >= span.end:
            return query[left : boundary.start()].strip()
        if boundary.end() <= span.start:
            left = boundary.end()
    return query[left:].strip()


def operation_spans(query):
    """Index condition-bearing literals independently of the proposal."""
    text = without_quoted_titles(query)
    for target, patterns in (
        ("formats", (_FORMAT_WORD, _FORMAT_PLURAL)),
        ("extensions", (re.compile(_STANDALONE_SUFFIX.pattern, re.I),)),
    ):
        for pattern in patterns:
            for match in pattern.finditer(text):
                yield OperationSpan(target, *match.span())
    for start, end in operation_date_spans(without_quantities(text)):
        yield OperationSpan("time", start, end)
    for match in places._NAMED_PLACE.finditer(text):
        yield OperationSpan("place", *match.span())
    for target, pattern in OPERATION_FIELDS.items():
        for match in pattern.finditer(text):
            yield OperationSpan(target, *match.span(), literal=False)


def standalone_operation(request):
    """Use the existing typed grammar for an entire standalone operand."""
    literal = request.query
    if _FORMAT_WORD.fullmatch(literal):
        target, verb = "formats_include", "replace"
    elif re.fullmatch(_STANDALONE_SUFFIX.pattern, literal, re.I):
        target, verb = "extensions_include", "replace"
    elif not literal.isdigit() and (
        operation_period(literal)
        or time_only(literal)
        and not request.state.has_search
    ):
        target, verb = "time", "set"
    else:
        return None
    return dict(
        target=target,
        verb=verb,
        quote=literal,
        occurrence=1,
        operand=literal,
    )
