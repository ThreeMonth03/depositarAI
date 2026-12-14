"""One classification, one bounded state
patch, then existing retrieval/reranking.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
import logging
import re
import time
import unicodedata

from pydantic import ValidationError

from search.catalog.errors import BundleError, UnsafeQuery
from search.catalog.policy import CATALOG_FIELDS
from search.catalog.query import MAX_QUERY_CHARS, normalize_query
from search.eligibility import EligibilityError
from search.planning.clock import normalize_context
from search.planning.conditions import FORMATS, is_area_preference
from search.planning.predicates import (
    TEXT_FORMATS,
    date_bounds,
)

from ..shared.admission import Busy, FairQueue, ScoreSession
from ..shared.backend import BackendFailure, observe_stage
from ..shared.catalog import sealed_bundle, withdrawals
from . import catalog_answers, cues, decision_evidence, periods, places
from . import notices as condition_notices
from .condition_state import (
    ChoiceTurn,
    carried_time,
    closed_replacement_period,
    commit_search,
    effective_date_bounds,
    initial_topic,
    keeps_condition,
    pending_half_year,
    replace_plan_topic,
    single_closed_year,
    with_confirmed_time,
    without_time,
)
from .decisions import (
    PeriodSelection,
    PeriodSide,
)
from .calendar import (
    CalendarText,
    calendar_text,
    civil_day_edit,
    closed_date_range,
    closed_range_edit,
    compares_quantities,
    corrected_pending,
    coverage_cutoff,
    coverage_start,
    date_edit_text,
    date_operand,
    exclusion_lower_bound,
    english_month_text,
    explicit_quantity_years,
    literal_interval,
    lunar_date_text,
    ordered_range,
    quantity_only_evidence,
    range_text,
    reversed_range_message,
    search_calendar,
    uncertain_date_text,
    series_followup,
    series_title_period,
    stated_civil_periods,
    stated_coverage_dates,
    stated_month_ranges,
    stated_range_parts,
    stated_years,
    time_qualifier,
    time_wording,
    without_titles,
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
from .translation import checked_forms, needs_translation
from .contract import (
    MESSAGES,
    MIN_CONDITION_YEAR,
    MAX_CONDITION_YEAR,
    CatalogConditionPlan,
    CatalogTurnPlan,
    CatalogEdit,
    CatalogInclude,
    ClarificationOptions,
    ConditionChoice,
    ConditionEditRequest,
    FormatConflict,
    FormatCondition,
    FormatEdit,
    ExtensionCondition,
    ExtensionEdit,
    ExtensionInclude,
    IncludeEdit,
    InvalidCatalogCondition,
    LunarTime,
    SetCatalogCondition,
    Interval,
    RelativeTime,
    PlanRequest,
    ResourceTarget,
    PlannerTurnPlan,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
    unresolved_reference,
    _civil_bounds,
    _group_commands,
    _split_clauses,
    apply_format_edit,
    carries_time,
    checked_file_groups,
    checked_format_edit,
    choose_formats,
    clears_files,
    cross_field_alternatives,
    dated_format_replacement,
    discard_mistaken_format_extensions,
    extension_filter_operand,
    file_format_filter,
    file_request_residual,
    file_request_words,
    format_parse_within_budget,
    format_replacement,
    grounded_file_groups,
    literal_format_patch,
    names_extension,
    names_recoverable_file_format,
    omitted_file_formats,
    only_file_format,
    paired_conditions,
    required_together,
    request_extension_operand,
    resume_choice,
    stated_format_conditions,
    stated_format_edit,
    stated_format_mode,
    stated_formats,
    ungrounded_extensions,
    ungrounded_formats,
    unsupported_format_only,
    without_file_description,
    without_format_phrase_words,
)
from ..retrieval.engine import RetrievalEngine, public_conditions
from ..retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)

LOGGER = logging.getLogger(__name__)
# From arrival, including any wait for a slot; below the website's deadline.
TURN_DEADLINE_S = 120
# One short generation, usually 2-5 s; a slower one searches without it.
TRANSLATION_DEADLINE_S = 15
# Bound the number of session-owned translations in this process.
TRANSLATION_CACHE_SIZE = 256
# Tells the scope classifier how a question about data is handled: it is
# searched for datasets that may hold the answer, never answered.
VALUE_FRAME = "找可能含有所需數據的公開資料集，不直接回答："
LOOKUP_FRAME = "查找公開資料目錄中的資料："
# The planner reads a reply waiving a pending time question as this phrase.
ANY_TIME = "不限時間"
UNAVAILABLE = "搜尋暫時無法完成。請稍後重試，本輪條件未變更。"
# Unreadable worker output allows a retry before plain search.
UNREADABLE_PLANS = ("planner_incomplete", "planner_invalid_output")
TOPIC_RETRY = "planner_incomplete_topic"
INITIAL_CONDITION_RETRY = "planner_initial_condition"
DECISION_RETRY = "planner_condition_evidence"
OPTIONAL_CONDITIONS = {
    "ambiguous_time",
    "unsupported_condition",
    "location_not_supported",
}
# One planner generation; well under the turn deadline.
PLAN_TIMEOUT_S = 60
# Kept back from a retry, so the plain search after it fits the deadline.
PLAIN_RESERVE_S = 10
# A retry with less time than this cannot finish; search plainly instead.
MIN_RETRY_S = 5


@dataclass(frozen=True)
class PreparedTurn:
    """A search plan and the context needed to apply and execute it."""

    plan: TurnPlan
    english: Sequence[str] = ()
    calendar: CalendarText | None = None
    notices: Sequence[str] = ()
    followup_notice: str | None = None


class UnreadablePlan(Exception):
    """The planner gave no readable plan, also when asked again."""


# 最近 telling what the user is doing (我最近在寫論文), not how recent the
# data is: a clause start or a person, then an ongoing activity.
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
    """
    if durations(query):
        return False
    text = _ENGLISH_NARRATIVE_RECENT.sub(r"\1 ", query)
    return cues.bare_recency(_NARRATIVE_RECENT.sub("", text))


# A clause adding a date or range to the current time.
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
    """The period in a standalone addition or its retain-period phrase."""
    match = _ADDED_TIME.fullmatch(query.rstrip("。.!~ "))
    if match is None:
        return None
    return literal_interval((match["before"] or match["after"]).strip())


def covering_range(time, added):
    """The one range covering the current interval and an added period.

    An open end of the current interval stays open.
    """
    start, end = time.start, time.end
    if start is not None and date_bounds(added[0])[0] < date_bounds(start)[0]:
        start = added[0]
    if end is not None and date_bounds(added[1])[1] > date_bounds(end)[1]:
        end = added[1]
    return start, end


def _period_addition(query):
    standalone = added_period(query)
    if standalone is not None:
        return standalone, True
    for clause in re.split(r"[,;、。!?]", query):
        if (period := added_period(clause.strip())) is not None:
            return period, False
    return None, False


def _period_touches(time, added):
    """Include overlap and adjacency at the dates' stated precision."""
    low, high = date_bounds(added[0])[0], date_bounds(added[1])[1]
    return (time.end is None or low <= date_bounds(time.end)[1] + 1) and (
        time.start is None or high >= date_bounds(time.start)[0] - 1
    )


def _group_text(group):
    parts = []
    if group.include:
        mode = "全部" if group.mode == "all" else "任一"
        parts.append(f"{mode} {', '.join(group.include)}")
    if group.exclude:
        parts.append(f"排除 {', '.join(group.exclude)}")
    return "、".join(parts)


def _compound_addition_message(state):
    start, end = state.time.start, state.time.end
    if start is None:
        period = f"截至 {range_text(end, end)}"
    elif end is None:
        period = f"從 {range_text(start, start)} 起"
    else:
        period = range_text(start, end)
    formats = _group_text(state.formats) if state.formats else "不限"
    extensions = (
        f"；副檔名 {_group_text(state.extensions)}" if state.extensions else ""
    )
    return (
        "想改成哪一段連續期間和哪些格式？"
        f"目前條件：{period}、格式 {formats}{extensions}。"
    )


def added_time_question(query, state, *, compound_only=False):
    """Ask before an added period would leave a gap in the current time."""
    if state.time is None:
        return None
    added, standalone = _period_addition(query)
    if (
        added is None
        or (compound_only and standalone)
        or _period_touches(state.time, added)
    ):
        return None
    if not standalone:
        return _compound_addition_message(state)
    alone = range_text(*added)
    covering = covering_range(state.time, added)
    if None in covering:
        return (
            f"要只查 {alone}，還是涵蓋兩段時間？"
            f"請回覆「只要 {alone}」或輸入完整期間。"
        )
    return (
        f"要只查 {alone}，還是查 {range_text(*covering)}（含中間期間）？"
        f"請回覆「只要 {alone}」，或回覆「是」確認完整期間。"
    )


def covering_offer(request):
    """The offered coverage query and bounds, or None."""
    added = added_period(request.pending) if request.state.time else None
    if added is not None and _period_touches(request.state.time, added):
        return None
    covering = added and covering_range(request.state.time, added)
    if not covering or None in covering:
        return None
    start, end = (v + ("年" if len(v) == 4 else "") for v in covering)
    return f"時間改為{start}到{end}", covering


_AFFIRMATIVE = re.compile(
    r"(?:是|對|对|好|沒錯|没错)(?:的|啊|喔)?[。!]?|yes|ok", re.IGNORECASE
)


def confirmed_range(request):
    """Return the scoped request, accepted bounds and coverage-only flag.

    The offer is either a reversed range in order or the range covering
    the current time and an added period. The pending query with its
    reversed range in order, or that covering range as a time refinement,
    becomes this turn's query, so the scope gate reads all of it. Any
    other reply keeps the usual pending handling. Only the offered bounds
    are authorized by a bare confirmation.
    """
    if not (request.pending and _AFFIRMATIVE.fullmatch(request.query)):
        return request, None, False
    pending = _calendar_for_search(request.pending)
    if pending.excluded_range:
        # Older sessions may still hold an exclusion as a pending range.
        return (
            request.model_copy(
                update={"query": request.pending, "pending": None}
            ),
            None,
            False,
        )
    correction = pending.range_correction
    if correction:
        query, bounds = correction.query, correction.bounds
    elif offer := covering_offer(request):
        query, bounds = offer
    else:
        return request, None, False
    return (
        request.model_copy(update={"query": query, "pending": None}),
        bounds,
        bool(request.state.topic and correction and correction.coverage_only),
    )


def waived_time(request):
    """Whether the latest reply waives a pending time question.

    The pending text, which passed the scope gate when it was asked, must
    itself ask for time. A waiver of any other question, or a reply with
    more than a waiver, still goes through the gate. So does a waiver of
    a range order question, which is asked before the gate.
    """
    pending = places.without_distance(request.pending or "")
    if not (pending and cues.waives_time(request.query)):
        return False
    reason = calendar_text(pending).reason
    return bool(
        reason != "reversed_time"
        and not cross_field_alternatives(pending)
        and (has_bare_recent(pending) or relative_literals(pending) or reason)
    )


def _unbounded_time_waiver(request):
    """Resume a committed, unrestricted search after a closed time reply."""
    state = request.state
    return bool(
        state.topic
        and state.time is None
        and state.unapplied_time is None
        and not request.pending
        and not isinstance(request, ChoiceTurn)
        and (
            cues.latest_reply(request.query)
            or (
                cues.waives_time(request.query)
                and re.search(
                    r"不知道|不清楚|不確定|不确定|\bdon['’]t\s+know\b",
                    request.query,
                    re.IGNORECASE,
                )
            )
        )
    )


def plain_text(request):
    """The text a plain search reads in place of a bare answer.

    Range confirmations and time waivers read the pending text or the
    committed topic. Legacy range exclusions use the original wording.
    Other replies are read as written.
    """
    confirmed, bounds, _ = confirmed_range(request)
    if bounds is not None:
        if ordered_range(request.pending) is None:
            return request.state.topic or request.query
        return confirmed.query
    if confirmed is not request:
        return confirmed.query
    if request.pending and cues.waives_time(request.query):
        return request.pending
    return request.query


def literal_refinement(request):
    """Already-scoped session + an entire date/format literal, never free text.

    Scope classification can misclassify bare clarification replies. Such
    literals cannot contain instructions; all other text still goes through it.
    The planner and condition validator still run, even for a literal reply.
    """
    if not (request.state.has_search or request.pending):
        return False
    if request.query.upper() in TEXT_FORMATS:
        return True
    if _explicit_day(request) or pending_half_year(request):
        return True
    calendar = calendar_text(request.query)
    if not calendar.reason and calendar.literal:
        return True
    if not re.fullmatch(r"[0-9]{4}(?:年|(?:-[0-9]{1,2}){0,2})", request.query):
        return False
    try:
        date_bounds(request.query.removesuffix("年"))
    except ValueError:
        return False
    return True


def _explicit_day(request):
    # A separate pending request may name its own topic or file conditions.
    if not request.state.topic or (
        request.pending and civil_day_edit(request.pending) is None
    ):
        return None
    calendar = civil_day_edit(request.query)
    return calendar.exact if calendar else None


def _closed_question(request):
    """Identify commands that cannot be interpreted by the planner."""
    if not format_parse_within_budget(request.query):
        return MESSAGES["format_parse_limit"], "unsupported_condition"
    if reference := unresolved_reference(request.query):
        return MESSAGES[reference], "unsupported_condition"
    return None


def _resume_choice_turn(request):
    if isinstance(request, ConditionEditRequest):
        return request
    if choice := resume_choice(request):
        return ChoiceTurn(
            **{**request.model_dump(), "query": choice.query, "pending": None},
            choice=choice,
        )
    return request


def _scope_text(text, context=""):
    """Frame one text for the classifier without shortening it.

    A question about data is framed as the dataset search it becomes;
    context names the subject a follow-up refines.
    """
    prefix = VALUE_FRAME if cues.read(text).value_question else ""
    if cues.titled_lookup(text):
        prefix += LOOKUP_FRAME
    if context:
        prefix += f"找資料集：{context}；本輪搜尋條件："
    return prefix[: max(0, 512 - len(text))] + text


def _scope_queries(request):
    """Texts the scope gate reads this turn, in order."""
    queries = []
    if request.pending and calendar_text(request.pending).reason == (
        "reversed_time"
    ):
        # The order question came before the gate, so the gate reads that
        # pending text whole, even before a literal reply.
        queries.append((_scope_text(request.pending), request.pending, False))
    if not literal_refinement(request):
        context = request.state.topic or request.pending or ""
        queries.append(
            (
                _scope_text(request.query, context),
                request.query,
                bool(cues.titled_lookup(request.query)),
            )
        )
    return queries


def _scope_exact_ids(operation, payload, reply, query, previous):
    if operation != "scope" or payload["literal_query"] != query:
        return previous
    return reply.get("exact_ids", ()) if isinstance(reply, dict) else ()


def _filter_only(request):
    if request.pending or not request.query:
        return False
    clauses = tuple(_filter_clauses(request.query))
    return bool(clauses) and all(
        time_only(date_edit_text(clause))
        or file_format_filter(clause)
        or request_extension_operand(clause)
        or places.filter_operand(clause)
        or places.ambiguous_area_operand(clause)
        or places.area_list_operand(clause)
        for clause in clauses
    )


def _filter_clauses(query):
    named_file = file_request_residual(query) is not None
    for clause in _query_clauses(query):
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


def _calendar_for_search(query):
    return search_calendar(query, (MIN_CONDITION_YEAR, MAX_CONDITION_YEAR))


def _literal_search_time(text, request, calendar):
    if calendar.reason or calendar.lunar_date:
        return None
    if opened := open_time_operand(text):
        phrase, lower = opened
        endpoint = _literal_search_time(
            phrase, request, _calendar_for_search(phrase)
        )
        if endpoint:
            return (
                Interval(start=endpoint.start, end=None)
                if lower
                else Interval(start=None, end=endpoint.end)
            )
        return None
    year = _committed_year(request.state.time)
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


def _browse_plan(request):
    previous = request.state
    base = previous if previous.has_search else SearchState()
    file_clauses, extensions, intervals, notices = [], ([], []), [], []
    place_words = []
    for clause in _filter_clauses(request.query):
        if places.filter_operand(clause) or places.area_list_operand(clause):
            continue
        if places.ambiguous_area_operand(clause):
            place_words.append(clause)
        elif time_only(text := date_edit_text(clause)):
            calendar = _calendar_for_search(text)
            period = _literal_search_time(text, request, calendar)
            if period is not None:
                intervals.append((text, period, calendar.notices))
            else:
                notices.append(_date_omission(calendar, text))
        elif operand := request_extension_operand(clause, with_topic=True):
            values, negated = operand
            extensions[int(negated)].extend(values)
        else:
            file_clauses.append(clause)
    interval = intervals[0][1] if len(intervals) == 1 else None
    if interval:
        notices.extend(intervals[0][2])
    elif intervals:
        notices.append(
            condition_notices.omitted_notice(
                [text for text, _, _ in intervals]
            )
        )
    topic = None if previous.topic else " ".join(place_words) or None
    plan = TurnPlan(
        action="refine" if previous.has_search else "new_search",
        topic=topic,
        browse=not (previous.has_search or topic),
        time_op="set" if interval else "keep",
        time=interval,
        formats="keep",
        reason="none",
    )
    if file_clauses:
        plan, omitted = _browse_formats(", ".join(file_clauses), base, plan)
        notices.extend(omitted)
    plan, omitted = _browse_extensions(plan, *extensions)
    notices.extend(omitted)
    return PreparedTurn(plan=plan, notices=notices)


def _browse_formats(clause, state, plan):
    try:
        if edit := literal_format_patch(clause, state):
            return plan.model_copy(update={"formats": edit}), []
        if written := stated_format_edit(clause, include_standard=True):
            edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
            candidate = plan.model_copy(update={"formats": edit})
            if checked := checked_format_edit(candidate, state, (clause,)):
                omitted = omitted_file_formats(clause)
                return checked, [
                    condition_notices.omitted_notice(omitted)
                ] if omitted else []
    except (ValidationError, FormatConflict):
        pass
    return plan, [condition_notices.omitted_notice([clause])]


def _browse_extensions(plan, includes, excludes):
    if not (includes or excludes):
        return plan, []
    try:
        edit = ExtensionEdit(
            include=ExtensionInclude(
                mode="any", values=list(dict.fromkeys(includes))
            )
            if includes
            else "keep",
            exclude=list(dict.fromkeys(excludes)) if excludes else "keep",
        )
    except ValidationError:
        values = "、".join(
            f".{value.lstrip('.')}" for value in [*includes, *excludes]
        )
        return plan, [condition_notices.omitted_notice([f"副檔名 {values}"])]
    return plan.model_copy(update={"extensions": edit}), []


def _catalog_subject(settings, phrases, *, partial=False):
    """Check for literal subject evidence in eligible titles, slugs or tags."""
    try:
        bundle = sealed_bundle(settings)
        withdrawn = withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        # Without evidence, preserve the ordinary relevance path.
        return None
    # One whole Latin word of at least four characters, or two adjacent Han
    # characters, is enough to keep relevance. Check short phrases whole.
    terms = set(phrases)
    if partial:
        for phrase in phrases:
            terms.update(re.findall(r"[a-z0-9]{4,}", phrase))
            for run in re.findall(r"[\u3400-\u9fff]+", phrase):
                terms.update(run[i : i + 2] for i in range(len(run) - 1))
    pattern = re.compile(
        r"(?<![a-z0-9])(?:"
        + "|".join(map(re.escape, sorted(terms)))
        + r")(?![a-z0-9])"
    )
    return any(
        pattern.search(unicodedata.normalize("NFKC", name).casefold())
        for row in bundle.documents
        if row["dataset_id"] not in withdrawn
        for name in (row["title"], row["name"], *row["tags"])
    )


def _file_browse_candidate(request, topic, found):
    if (
        request.pending
        or request.state.topic
        or found.value_question
        or found.places
        or cues.titled_lookup(request.query)
        or cues.defers_search(request.query)
        or time_wording(request.query)
        or relative_literals(request.query)
        or not format_parse_within_budget(request.query)
        or file_request_residual(request.query) is None
    ):
        return None
    # A separate subject clause remains a search even if absent from the
    # catalog. For a file request, consider the residual and any topic the
    # planner could extract literally from it.
    subjects, _ = _fallback_clauses(request)
    first = next(_filter_clauses(request.query), "")
    if not subjects or (
        first in subjects and file_request_residual(first) is None
    ):
        return None
    candidate = _browse_plan(request)
    if candidate.plan.formats == candidate.plan.extensions == "keep":
        return None
    residual = " ".join(subjects).casefold()
    topic = (
        file_request_residual(topic) or file_request_words(topic)
    ).casefold()
    if topic and topic != residual and topic in residual:
        # The planner separated a subject from the request wrapper.
        return None
    return candidate, (residual, *map(str.casefold, subjects))


async def _planner_file_browse(request, output, settings, found):
    if (
        output.get("error") in UNREADABLE_PLANS
        and file_request_residual(request.query) is not None
        and not _has_topic_residual(_invariant_clauses(request.query))
    ):
        return _browse_plan(request)
    if output.get("reason") != "missing_topic" and not (
        output.get("action") == "refine" and not output.get("topic")
    ):
        return None
    if match := _file_browse_candidate(request, "", found):
        candidate, subjects = match
        if not await asyncio.to_thread(_catalog_subject, settings, subjects):
            PlannerTurnPlan.model_validate(output)
            return candidate
    return None


def _closed_filter_scope(raw, request):
    if not request.query and places.distance_evidence(raw.query):
        return True
    query = date_edit_text(request.query)
    return (
        not request.state.topic
        and _filter_only(request)
        or request.state.has_search
        and _coverage_file_clauses(_calendar_for_search(request.query))
        is not None
        or (
            time_only(query)
            and (
                request.state.has_search or _calendar_for_search(query).reason
            )
        )
    )


async def _scope_response(
    raw, request, call, response, *, confirmed_edit=False
):
    """Return an admission reply and whether scope approved this query."""
    decision = None
    initial_turn = not (raw.state.has_search or raw.pending)
    for query, literal, catalogue_lookup in _scope_queries(raw):
        payload = {
            "query": query,
            "literal_query": literal,
            "initial_turn": initial_turn,
        }
        verdict = await call("scope", payload, 20)
        if (
            type(verdict) is not dict
            or set(verdict) - {"exact_ids"} != {"decision"}
            or verdict["decision"] not in {"search", "unsafe", "out_of_scope"}
            or ("exact_ids" in verdict and verdict["decision"] != "search")
        ):
            raise ValueError("invalid scope verdict")
        decision = verdict["decision"]
        if decision == "out_of_scope":
            if (
                raw.scope_override
                or _closed_filter_scope(raw, request)
                or (initial_turn and cues.catalog_use_subject(raw.query))
                or (
                    raw.state.topic
                    and literal == raw.query
                    and (confirmed_edit or closed_date_range(literal))
                )
            ):
                decision = "search"
            elif catalogue_lookup:
                continue
        if decision != "search":
            reason = "unsafe" if decision == "unsafe" else "off_topic"
            return response("rejected", MESSAGES[reason], reason=reason), False
    if raw.state.topic and cues.requests_code(raw.query):
        return response(
            "rejected", MESSAGES["off_topic"], reason="off_topic"
        ), False
    return None, decision == "search" and not literal_refinement(raw)


def _time_omission(request):
    text = without_titles(request.query)
    if has_bare_recent(text):
        return _time_omission_text(text)
    phrases = relative_literals(text)
    if phrases and not has_bare_recent(text):
        return condition_notices.omitted_notice(phrases)
    if half := re.search(r"[上下]半年", text):
        return condition_notices.omitted_notice([half[0]])
    return condition_notices.omitted_notice(
        [condition_notices.UNRESOLVED_PERIOD]
    )


def _initial_condition_notices(request, reason, plan=None):
    if reason == "ambiguous_time":
        if (
            plan is not None
            and plan.time_op in {"set", "relative", "lunar"}
            and _initial_explicit_range(request, calendar_text(request.query))
            is None
        ):
            return ["已依顯示的條件搜尋，未套用無法確定的時間限制。"]
        return [_time_omission(request)]
    if reason == "location_not_supported":
        return (
            [
                condition_notices.omitted_notice(
                    [condition_notices.DISTANCE_CONDITION]
                )
            ]
            if _distance_omitted(request)
            else []
        )
    if _UPDATE_DATE.search(request.query):
        return [condition_notices.omitted_notice(["資料最後更新日期"])]
    if "上架" in request.query or "發布" in request.query:
        return [condition_notices.omitted_notice(["資料上架或發布日期"])]
    clauses = [
        text
        for text in _query_clauses(request.query)
        if (_CONDITION_CLAUSE.match(text) or compares_quantities(text))
        and not _applied_format_clause(text, plan)
        and not only_file_format(text)
    ]
    if clauses:
        return [condition_notices.other_clause_notice(clauses)]
    if omitted_file_formats(request.query):
        return []
    if "格式" in request.query:
        return [condition_notices.omitted_notice(["無法確認的檔案格式"])]
    if condition_notices.cross_period_words(request.query):
        return [
            condition_notices.omitted_notice(
                [condition_notices.UNRESOLVED_PERIOD]
            )
        ]
    return [f"未能完整套用「{request.query}」中的篩選條件。"]


def _applied_format_clause(clause, plan):
    if plan is None or plan.formats == "keep":
        return False
    try:
        edit = literal_format_patch(clause, SearchState())
        if edit is None:
            return False
        return apply_format_edit(None, edit) == apply_format_edit(
            None, plan.formats
        )
    except (FormatConflict, ValidationError):
        return False


def _switches_topic(request):
    return (
        not isinstance(request, ChoiceTurn)
        and bool(request.state.topic or request.pending)
        and closed_range_edit(request.query, None) is None
        and cues.switches_topic(request.query, request.state.topic or "")
    )


def _planner_context(request, calendar):
    if _switches_topic(request):
        return {"pending": None}
    return {"pending": corrected_pending(request.pending, calendar)}


def _planning_inputs(request, calendar, found, *, limits, shown):
    """Keep the guards before planning and the planner input together."""
    temporal_text = without_titles(request.query)
    relative_cues = (
        relative_literals(temporal_text) if not calendar.lunar_date else []
    )
    added = _period_addition(request.query)[0]
    if (
        not limits.active
        and added
        and request.state.time
        and not _period_touches(request.state.time, added)
    ):
        calendar = replace(calendar, reason="ambiguous_time")
    if (
        has_bare_recent(temporal_text)
        and not limits.active
        and not cues.prefers_latest(temporal_text)
        and not re.search(r"\brecent updates?\b", temporal_text, re.I)
    ):
        calendar = replace(
            calendar,
            reason=calendar.reason or "ambiguous_time",
        )
    return _make_planning_inputs(
        request, calendar, found, relative_cues, shown
    )


def _make_planning_inputs(request, calendar, found, relative_cues, shown):
    planning_request = PlanRequest.model_validate(
        {
            **request.model_dump(
                exclude={
                    "state": set(CATALOG_FIELDS),
                    "previous_search": True,
                    "previous_dataset_ids": True,
                    "relevant_dataset_ids": True,
                    "focused_dataset_id": True,
                    "record_question": True,
                    "scope_override": True,
                    "map_area": True,
                }
            ),
            "query": calendar.query,
            **shown,
            **_planner_context(request, calendar),
            # The scope gate read this question framed as a search; the
            # planner is told the same, outside the untrusted turn.
            "value_question": found.value_question,
        }
    )
    return planning_request, calendar, relative_cues


_EXCLUDED_YEAR = re.compile(
    r"\s*[,，]?\s*(?:但是?\s*)?(?:不要|排除|不含|\bexcluding|\bexcept)"
    r"\s*(?<!\d)([12]\d{3})(?!\d)(?:\s*年)?(?=\s*(?:的|[,，。]|$))",
    re.IGNORECASE,
)
_UPDATE_DATE = re.compile(
    r"最後更新|更新日[期]?|\blast\s+(?:update[ds]?|modified)\b", re.I
)


def _range_with_year_exclusion(query):
    """Keep a stated civil interval when the user asks to leave a year out."""
    text = without_titles(query).rstrip(" .!?。")
    excluded = _EXCLUDED_YEAR.search(text)
    if not excluded:
        return None
    periods = stated_civil_periods(text[: excluded.start()])
    if len(periods) != 1:
        return None
    ((start, end),) = periods
    low, high = date_bounds(excluded.group(1))[:2]
    if start <= low <= high <= end and (start, end) != (low, high):
        return _civil_bounds(start, end), excluded.group(1)
    return None


@dataclass(frozen=True)
class ConditionLimits:
    time: Interval | None = None
    formats: list[str] = field(default_factory=list)
    choices: list[ConditionChoice] = field(default_factory=list)
    warning: str = ""

    @property
    def active(self):
        return bool(self.warning)

    def apply(self, plan, state):
        if self.time:
            plan = with_confirmed_time(plan, (self.time.start, self.time.end))
        if self.formats:
            previous = state if plan.action == "refine" else SearchState()
            plan = plan.model_copy(
                update={"formats": choose_formats(previous, self.formats)}
            )
        return plan


def _condition_limits(query):
    limits = _literal_condition_limits(query)
    if limits.active and _calendar_for_search(query).reason == "reversed_time":
        return ConditionLimits()
    return limits


def _literal_condition_limits(query):
    text = without_titles(query)
    if _UPDATE_DATE.search(text):
        return ConditionLimits()
    choices = paired_conditions(text)
    if choices:
        start = min(date_bounds(choice.time.start)[0] for choice in choices)
        end = max(date_bounds(choice.time.end)[1] for choice in choices)
        return ConditionLimits(
            time=_civil_bounds(start, end),
            formats=list(dict.fromkeys(choice.format for choice in choices)),
            choices=choices,
            warning=MESSAGES["paired_conditions"],
        )
    if excluded := _range_with_year_exclusion(query):
        bounds, year = excluded
        return ConditionLimits(
            time=bounds, warning=MESSAGES["year_exclusion"].format(year=year)
        )
    if cross_field_alternatives(text):
        return _partial_condition_limits(text)
    return ConditionLimits()


def _partial_condition_limits(text):
    """Use the bounded civil envelope even if branches cannot be offered."""
    periods = stated_civil_periods(text)
    time = None
    if periods and all(low <= high for low, high in periods):
        time = _civil_bounds(
            min(low for low, _ in periods), max(high for _, high in periods)
        )
    return ConditionLimits(
        time=time,
        warning=MESSAGES["paired_conditions"]
        + "這次先用能套用的條件搜尋，可將原本的條件分開查詢。",
    )


def _condition_warning(limits):
    if not limits.choices:
        return limits.warning or None
    time = limits.time
    period = range_text(time.start, time.end)
    formats = " 或 ".join(limits.formats)
    return (
        f"{limits.warning}這次先用 {period}、{formats} 搜尋，"
        f"結果可能包含{_extra_pairings(limits.choices)}。"
    )


def _extra_pairings(choices):
    if len(choices) == 2:
        first, second = choices
        if first.time.start == first.time.end and (
            second.time.start == second.time.end
        ):
            a = range_text(first.time.start, first.time.end)
            b = range_text(second.time.start, second.time.end)
            return f" {a}的 {second.format} 或 {b}的 {first.format}"
    return "其他年份與格式的組合"


def _relative_plan(request, plan, calendar, relative_cues, response):
    """Resolve grounded relative intent before calendar adaptation."""
    if plan.relative_time is not None:
        try:
            if calendar.lunar_date or calendar.exact:
                raise ValueError(
                    ("relative and explicit calendar conditions conflict")
                )
            interval = resolve_relative(
                plan.relative_time,
                request.context.model_dump() if request.context else None,
                without_titles(request.query),
            )
        except (ValueError, OverflowError):
            return response(
                "clarification_required",
                MESSAGES["ambiguous_time"],
                reason="ambiguous_time",
            )
        plan = TurnPlan.model_validate(
            {
                **plan.model_dump(),
                "time_op": "set",
                "time": interval,
                "relative_time": None,
            }
        )
    elif relative_cues:
        explicit_clear = plan.time_op == "clear" and re.search(
            r"取消|不限|移除|清除|\b(?:remove|clear)\b",
            request.query,
            re.IGNORECASE,
        )
        if not explicit_clear:
            # No fallback to dates invented by the model, or a
            # silent keep that drops a relative restriction.
            return response(
                "clarification_required",
                MESSAGES["ambiguous_time"],
                reason="ambiguous_time",
            )
    return plan


def _intersect_lower_bound(start, previous):
    if previous is None:
        return Interval(start=start, end=None)
    if (
        previous.start
        and date_bounds(previous.start)[0] >= date_bounds(start)[0]
    ):
        return previous
    return Interval(start=start, end=previous.end)


def _civil_interval(request, plan, calendar, relative_cues):
    if plan.lunar_time or relative_cues:
        return None
    if calendar.edit_range:
        start, end = calendar.edit_range
        return Interval(start=start, end=end)
    previous = request.state.time if plan.action == "refine" else None
    if previous is not None:
        if refined := _refined_civil_interval(request, plan, previous):
            return refined
    if calendar.english_range and plan.time_op != "clear":
        start, end = calendar.english_range
        return Interval(start=start, end=end)
    if calendar.exact:
        return Interval(start=calendar.exact, end=calendar.exact)
    if start := exclusion_lower_bound(calendar):
        return _intersect_lower_bound(start, previous)
    end = coverage_cutoff(calendar)
    if end is None:
        return None
    start = coverage_start(
        calendar,
        plan.time.start if plan.time else None,
        previous.start if previous else None,
        end,
    )
    return Interval(start=start, end=end)


def _refined_civil_interval(request, plan, previous):
    added, _ = _period_addition(request.query)
    if added is not None and _period_touches(previous, added):
        start, end = covering_range(previous, added)
        return Interval(start=start, end=end)
    if request.pending or plan.time_op == "clear":
        return None
    year = _committed_year(previous)
    query = without_titles(request.query)
    if not year or stated_years(query):
        return None
    ranges = {
        bounds
        for clause in list(_split_clauses(query))[::2]
        if (bounds := closed_range_edit(clause.strip(), year)) is not None
    }
    if len(ranges) == 1 and (bounds := ranges.pop()):
        return Interval(start=bounds[0], end=bounds[1])
    return None


def _literal_lunar_time(query):
    text = lunar_date_text(query)
    if text is None:
        return None
    try:
        lunar = LunarTime(calendar="lunar", text=text)
    except ValidationError:
        return None
    return lunar if lunar.text == text else None


def _calendar_plan(
    request, planning_request, plan, calendar, relative_cues, response
):
    """Keep lunar grounding and exact civil correction in order."""
    if calendar.lunar_date and plan.time_op == "set":
        if (lunar := _literal_lunar_time(request.query)) is None:
            return (
                without_time(plan),
                False,
                [MESSAGES["lunar_time_unapplied"]],
            )
        plan = plan.model_copy(
            update={
                "time_op": "lunar",
                "time": None,
                "lunar_time": lunar,
            }
        )
    if plan.lunar_time:
        # The model may select words, not invent a lunar date.
        sources = (
            request.query,
            planning_request.pending or "",
        )
        if not any(plan.lunar_time.text in text for text in sources):
            raise ValueError("lunar text was not supplied by user")
        # Store selected time words only in their own field, so
        # a later civil correction cannot leave them in topic.
        if plan.topic and plan.lunar_time.text in plan.topic:
            topic = plan.topic.replace(plan.lunar_time.text, "").strip()
            if not topic:
                return response(
                    "clarification_required",
                    MESSAGES["missing_topic"],
                    reason="missing_topic",
                )
            plan = TurnPlan.model_validate(
                {**plan.model_dump(), "topic": topic}
            )
    try:
        interval = _civil_interval(request, plan, calendar, relative_cues)
    except ValueError:
        return response(
            "clarification_required",
            MESSAGES["ambiguous_time"],
            reason="ambiguous_time",
        )
    if interval is not None:
        # Apply the checked literal, including an open start for a cutoff.
        plan = TurnPlan.model_validate(
            {
                **plan.model_dump(),
                "time_op": "set",
                "time": interval,
            }
        )
    return plan, interval is not None, []


# Malformed extension edits ask the user instead of failing the turn.
_EXTENSION_ERRORS = {
    "planner_invalid_extensions": "extension_not_stated",
    "planner_extension_limit": "unsupported_condition",
}


def _planner_error(output, request_id, response):
    """Return a clarification for a recoverable planner error, or None for
    a plan; raise for other errors. Nothing of a failed plan applies."""
    code = output.get("error") if type(output) is dict else None
    if code not in {
        *UNREADABLE_PLANS,
        "planner_reversed_time",
        *_EXTENSION_ERRORS,
    }:
        return None
    LOGGER.warning(
        "conversation_plan_failed request_id=%s code=%s", request_id, code
    )
    if code in _EXTENSION_ERRORS:
        # Ask, as for an unstated value, instead of failing the turn.
        return response(
            "clarification_required",
            MESSAGES[_EXTENSION_ERRORS[code]],
            reason="unsupported_condition",
        )
    if code == "planner_reversed_time":
        # The worker reports the interval in order; check it again.
        time = Interval.model_validate(output.get("time"))
        return response(
            "clarification_required",
            reversed_range_message(time.start, time.end),
            reason="reversed_time",
        )
    raise UnreadablePlan(code)


def _retry_payload(output, planning_request, found, subjects):
    if not isinstance(output, dict):
        return None
    payload = planning_request.model_dump()
    if output.get("error") in UNREADABLE_PLANS:
        return {**payload, "retry_after": output["error"]}
    if _missing_plan_subjects(output, subjects):
        return {**payload, "retry_after": TOPIC_RETRY}
    if output.get("action") != "clarify":
        return None
    reason = output.get("reason")
    if reason not in OPTIONAL_CONDITIONS:
        return None
    PlannerTurnPlan.model_validate(output)
    if reason == "unsupported_condition" and not planning_request.pending:
        revised = cues.without_independent_place_exclusion(
            planning_request.query, found.places
        )
        if revised is not None:
            return PlanRequest.model_validate(
                {**payload, "query": revised}
            ).model_dump()
    if initial_topic(planning_request):
        return {**payload, "retry_after": INITIAL_CONDITION_RETRY}
    return None


def _missing_plan_subjects(output, subjects):
    if subjects and output.get("action") == "new_search":
        plan = PlannerTurnPlan.model_validate(output)
        return cues.missing_research_subjects(subjects, plan.topic)
    return ()


def _use_retried_topic(first, retried, subjects):
    # The retry can supply a better topic. Keep all first-plan conditions.
    try:
        plan = PlannerTurnPlan.model_validate(retried)
    except ValidationError:
        return first
    if plan.action != "new_search" or cues.missing_research_subjects(
        subjects, plan.topic
    ):
        return first
    return {**first, "topic": plan.topic, "topic_zh": None}


async def _planner_output(
    planning_request,
    found,
    request_id,
    call,
    deadline,
    subjects,
    sources,
    *,
    initial=None,
    elapsed=0,
):
    """Ask the planner, with at most one retry within the turn's budget.

    Retry unreadable output or a missing research subject with its error code.
    Also retry a condition clarification or missing field evidence. An
    evidence retry can repair individual fields of the first plan.
    """
    clock = asyncio.get_running_loop().time
    started = clock()
    output = (
        initial
        if initial is not None
        else await call(
            "conversation_plan", planning_request.model_dump(), PLAN_TIMEOUT_S
        )
    )
    elapsed += clock() - started
    output, missing = decision_evidence.ground_decisions(
        output, planning_request, sources
    )
    budget = deadline - clock() - PLAIN_RESERVE_S
    if budget < MIN_RETRY_S:
        return output, []
    payload = _retry_payload(output, planning_request, found, subjects)
    if payload is None:
        if not missing or budget < elapsed:
            return output, []
        payload = {
            **planning_request.model_dump(),
            "retry_after": DECISION_RETRY,
        }
    LOGGER.warning(
        "conversation_plan_retry request_id=%s code=%s",
        request_id,
        payload["retry_after"] or "independent_place_exclusion",
    )
    try:
        retried = await call(
            "conversation_plan",
            payload,
            min(PLAN_TIMEOUT_S, budget),
            timed="conversation_plan_retry",
        )
    except BackendFailure:
        return output, []
    retried, _ = decision_evidence.ground_decisions(
        retried, planning_request, sources
    )
    if payload["retry_after"] == DECISION_RETRY:
        repaired = decision_evidence.repair_decisions(output, retried, missing)
        return decision_evidence.ground_decisions(
            repaired, planning_request, sources
        )[0], []
    if payload["retry_after"] == TOPIC_RETRY:
        return _use_retried_topic(output, retried, subjects), []
    if (
        not payload["retry_after"]
        and isinstance(retried, dict)
        and "error" in retried
    ):
        return output, []
    if payload["retry_after"] == INITIAL_CONDITION_RETRY:
        return _initial_retry_result(output, retried, planning_request)
    return retried, []


def _initial_retry_result(first, retried, request):
    if not isinstance(retried, dict) or retried.get("error"):
        return first, []
    if retried.get("action") != "new_search":
        if retried.get("reason") in {"unsafe", "missing_topic"}:
            return retried, []
        return first, []
    plan = PlannerTurnPlan.model_validate(retried)
    if not cues.searchable_clue(plan.topic):
        return first, []
    return retried, _initial_condition_notices(request, first["reason"], plan)


def _cue_text(request, waived):
    """A bare answer to a pending question carries that question's cues."""
    if request.pending and (waived or literal_refinement(request)):
        return request.pending
    return request.query


def _cue_notices(found, waived):
    """Name unapplied cues and explain what the search can provide."""
    notices = [
        MESSAGES[key]
        for key, present in (
            ("value_not_answered", found.value_question),
            ("time_unapplied", waived),
        )
        if present
    ]
    for key, values in (
        ("language_unapplied", found.language),
        ("place_exclusion_unapplied", tuple(f"排除{p}" for p in found.places)),
        (
            "preference_unapplied",
            tuple(
                f"偏好{clue}"
                for value in found.preference
                if (
                    clue := without_file_description(
                        value.removeprefix("偏好")
                    )
                )
            ),
        ),
    ):
        if values:
            notices.append(
                condition_notices.omitted_notice(values) + MESSAGES[key]
            )
    return notices


def _retained_time(request, plan, calendar, relative_cues):
    """Keep committed time on refinements with no time wording."""
    if (
        plan.action != "refine"
        or plan.time_op in {"keep", "clear"}
        or relative_cues
        or calendar.lunar_date
        or time_wording(without_titles(request.query))
    ):
        return plan
    return TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "time_op": "keep",
            "time": None,
            "relative_time": None,
            "lunar_time": None,
        }
    )


def _ungrounded_time(interval, request):
    """Check each effective bound at the same precision used in retrieval."""
    query = without_titles(english_month_text(request.query)[0])
    committed = request.state.time
    stated = stated_civil_periods(query)
    stated.update(stated_month_ranges(query))
    stated.update(stated_calendar_offsets(query, request.context))
    previous = (committed.start, committed.end) if committed else (None, None)
    for index, (value, prior) in enumerate(
        zip((interval.start, interval.end), previous)
    ):
        if value is None or value == prior:
            continue
        bound = date_bounds(value)[index]
        if prior and bound == date_bounds(prior)[index]:
            continue
        if not any(bound == period[index] for period in stated):
            return True
    return False


def _complete_plan_topic(request, plan, found):
    # A refinement may keep the committed topic. Pending answers also have
    # their own context, so the latest words alone cannot expand their topic.
    if plan.topic is None or request.pending or found.places or found.language:
        return plan
    topic = cues.complete_topic(request.query, plan.topic)
    entities = cues.comparison_entities(request.query)
    if entities:
        matched = cues.matched_comparison_entities(entities, topic)
        topic = " ".join(
            (topic, *(name for name in entities if name not in matched))
        )
    if topic == plan.topic:
        return plan
    try:
        return replace_plan_topic(plan, topic)
    except ValidationError:
        return plan


def _complete_research_plan(plan, subjects):
    if not subjects or plan.action != "new_search":
        return plan, []
    missing = cues.missing_research_subjects(subjects, plan.topic)
    if not missing:
        return plan, []
    # The usable topic must already cover part of the current subject.
    topic = (
        cues.complete_research_topic(plan.topic, missing)
        if len(missing) < len(subjects)
        else plan.topic
    )
    if topic != plan.topic:
        try:
            plan = replace_plan_topic(plan, topic)
        except ValidationError:
            pass
    missing = cues.missing_research_subjects(subjects, plan.topic)
    return plan, [condition_notices.omitted_notice(missing)] if missing else []


def _cue_plan(request, plan, found, response):
    """Check the topic against explicit terms, place and language cues.

    Record the edited topic in the plan so it replays to the reply's state.
    """
    current = plan.topic if plan.topic is not None else request.state.topic
    topic = cues.without_places(current, found.places)
    if found.language:
        topic = cues.without_language(topic)
    topic_zh = plan.topic_zh if topic == current else None
    if plan.topic is not None:
        topic = cues.without_recency(topic, query=request.query)
        topic_zh = cues.without_recency(topic_zh or "") or None
    if topic == current and topic_zh == plan.topic_zh:
        return _complete_plan_topic(request, plan, found)
    if not topic:
        return response(
            "clarification_required",
            MESSAGES["missing_topic"],
            reason="missing_topic",
        )
    return _complete_plan_topic(
        request, replace_plan_topic(plan, topic, topic_zh=topic_zh), found
    )


def _catalogue_plan(request, plan):
    """Recover a closed lookup only after successful scope classification."""
    if plan.reason == "off_topic":
        if topic := (
            cues.titled_lookup(request.query)
            or cues.catalog_use_subject(request.query)
        ):
            return TurnPlan(
                action="new_search",
                topic=topic,
                time_op="keep",
                time=None,
                formats="keep",
                reason="none",
            )
    return plan


def _clarification_message(plan):
    detail = plan.clarification
    if detail == "month":
        return "要查哪個月份？請提供年份和月份，或回覆「不限時間」。"
    if detail == "identifying_detail":
        return "要找哪一筆資料？請提供名稱、來源，或其他能辨識的線索。"
    if isinstance(detail, ClarificationOptions):
        options = "、".join(f"「{option}」" for option in detail.options)
        return f"要先查哪一項？請選擇{options}。"
    return None


def _topic_switch_plan(plan, request):
    if plan.action == "refine" and plan.topic and _switches_topic(request):
        return plan.model_copy(update={"action": "new_search"})
    if (
        plan.action in {"new_search", "refine"}
        and request.state.topic
        and not request.pending
        and not isinstance(request, ChoiceTurn)
        and (target := cues.condition_switch_target(request.query))
    ):
        # Literal format edits were handled before planning. Version labels
        # have no filter, and relative dates still use the grounded time plan.
        plan = plan.model_copy(
            update={
                "action": "refine",
                "topic": None,
                "topic_zh": None,
                "formats": "keep",
                "extensions": "keep",
            }
        )
        if not time_only(target):
            return carried_time(plan, request.state)
    return plan


def _keep_decided_operands(original, legacy):
    """Let a legacy subject repair change only undecided operands."""
    if not original.decisions:
        return legacy
    fields = (
        name
        for field in ("time", "format")
        if getattr(original.decisions, field)
        for name in decision_evidence.DECISION_OPERANDS[field]
    )
    return legacy.model_copy(
        update={name: getattr(original, name) for name in fields}
    )


def _model_plan(output, request, request_id, waived, response, calendar):
    """Validate the planner output, or return the reply it decides."""
    failed = _planner_error(output, request_id, response)
    if failed is not None:
        return failed
    PlannerTurnPlan.model_validate(output)
    # The planner and turn schemas check lengths before normalizing text.
    plan = TurnPlan.model_validate(output)
    if plan.action != "reject":
        if repaired := _date_and_format_search(request, plan, calendar):
            return repaired
    plan = _catalogue_plan(request, plan)
    plan = _recover_named_condition(plan, request, calendar)
    if not (plan.decisions and plan.decisions.subject):
        legacy = _historical_plan(_topic_switch_plan(plan, request), request)
        plan = _keep_decided_operands(plan, legacy)
    if plan.action in {"reject", "clarify"}:
        message_key = plan.reason
        if plan.reason == "unsupported_condition" and _UPDATE_DATE.search(
            request.query
        ):
            message_key = "update_date_unsupported"
        return response(
            "rejected"
            if plan.action == "reject"
            else "clarification_required",
            _clarification_message(plan) or MESSAGES[message_key],
            reason=plan.reason,
            plan=plan,
        )
    if plan.action == "refine" and not request.state.has_search:
        # A model cannot refine a subject that was never
        # committed.
        # The generation schema also excludes this action. Keep
        # a
        # safe clarification if an adapter violates that
        # contract.
        return response(
            "clarification_required",
            MESSAGES["missing_topic"],
            reason="missing_topic",
        )
    # A waived time question searches without time, whatever the model
    # kept, set or chose from the pending text.
    plan = without_time(plan) if waived else plan
    return plan


_COVERAGE_DATE_INTRO = re.compile(
    r"(?:涵[蓋盖]|覆[蓋盖]|\b(?:covers?|covering|coverage(?:\s+on)?))"
    r"\s*[:：]?\s*$",
    re.I,
)


def _date_and_format_search(request, plan, calendar):
    if request.state.topic or request.pending or not calendar.exact_context:
        return None
    head, tail = calendar.exact_context
    if any(
        cues.searchable_clue(without_format_phrase_words(text))
        for text in (
            _COVERAGE_DATE_INTRO.sub("", head),
            tail,
            plan.topic or "",
        )
    ):
        return None
    if not date_operand(request.query, request.query):
        return None
    if not (
        stated := stated_format_edit(request.query, include_standard=True)
    ):
        return None
    # Retrieval takes a nonempty query. Use the generic dataset noun when
    # the request supplies filters and leaves the subject open.
    interval = closed_replacement_period(request.query, calendar)
    exclude = (
        plan.formats.exclude
        if isinstance(plan.formats, FormatEdit)
        else "keep"
    )
    decisions = plan.decisions
    if decisions:
        # The literals supersede these decisions. Preserve the independently
        # grounded extension edit for the normal grounding check.
        decisions = decisions.model_copy(
            update={"subject": None, "time": None, "format": None}
        )
    return TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "action": "new_search",
            "topic": "資料",
            "topic_zh": None,
            "time_op": "set" if interval else "keep",
            "time": interval,
            "lunar_time": None,
            "relative_time": None,
            "period_selection": None,
            "time_clear_text": None,
            "formats": FormatEdit(
                include=IncludeEdit(**stated), exclude=exclude
            ),
            "decisions": decisions,
            "reason": "none",
            "clarification": None,
        }
    )


def _recover_named_condition(plan, request, calendar):
    if plan.action != "clarify" or isinstance(request, ChoiceTurn):
        return plan
    if (
        plan.reason == "unsupported_condition"
        and not plan.clarification
        and names_recoverable_file_format(request.query)
        and not request.pending
    ):
        if topic := _file_fallback_topic(request.query):
            return _literal_clue_plan(request, calendar, topic)
    has_date = plan.clarification != "month" and (
        bool(calendar.english_range)
        or bool(
            not request.pending
            and date_operand(request.query, request.query)
            and not _UPDATE_DATE.search(request.query)
        )
    )
    named_file = stated_format_edit(request.query) or omitted_file_formats(
        request.query
    )
    recover = {
        "ambiguous_time": has_date,
        "unsupported_condition": bool(has_date or named_file),
    }
    if (
        not recover.get(plan.reason)
        or plan.clarification
        and not has_date
        or unsupported_format_only(request.query)
    ):
        return plan
    topic = None if request.state.topic else request.query
    interval = date_operand(
        request.query, request.query
    ) or closed_replacement_period(request.query, calendar)
    written = stated_format_edit(request.query, include_standard=True)
    formats = (
        FormatEdit(include=IncludeEdit(**written), exclude="keep")
        if written
        else "keep"
    )
    return TurnPlan(
        action="new_search" if topic else "refine",
        topic=topic,
        time_op="set" if interval else "keep",
        time=interval,
        formats=formats,
        reason="none",
    )


def _file_fallback_topic(query):
    """Keep the current search subject when a file question blocks planning."""
    if file_request_residual(query) is None:
        return ""
    return ", ".join(
        file_request_residual(clause) or clause
        for clause in _query_clauses(query)
        if not (
            only_file_format(clause)
            or unsupported_format_only(clause)
            or _CONDITION_CLAUSE.match(clause)
            or re.match(r"^(?:[時时]間|期間|time\b|coverage\b)", clause, re.I)
            and stated_civil_periods(clause)
        )
        and file_request_words(clause)
        and cues.searchable_clue(clause)
        and not cues.asks_file_contents(clause)
    )


def _checked_model_clear(plan, request, waived):
    if (
        plan.time_op == "clear"
        and not waived
        and not cues.grounds_time_clear(request.query, plan.time_clear_text)
    ):
        return carried_time(plan, request.state).model_copy(
            update={"time_clear_text": None}
        )
    return plan.model_copy(update={"time_clear_text": None})


async def _translated_plan(request, plan, found, translate):
    """Return the plan with the Chinese form of its searched topic, and the
    topic's English forms.

    A topic not written in Chinese gets its Chinese form as topic_zh; a
    Chinese topic gets up to three English forms, its translation first.
    Retrieval also searches with them and ranks metadata in the other
    language with the translation (see alternate_queries and
    ranking_queries); the topic, the state and every condition stay as
    planned. The searched topic is the plan's, or the current one for a
    refinement that keeps it. A turn with a place exclusion or
    dataset-language wording uses neither: the translated text cannot be
    checked for the excluded words.
    """
    if isinstance(request, ChoiceTurn) or found.places or found.language:
        return _with_topic_zh(plan, None), ()
    topic = plan.topic if plan.topic is not None else request.state.topic
    if not needs_translation(topic):
        return plan, await translate(topic)
    if plan.topic_zh and not needs_translation(plan.topic_zh):
        return plan, ()
    forms = await translate(topic)
    return _with_topic_zh(plan, forms[0] if forms else None), ()


def _with_topic_zh(plan, topic_zh):
    return TurnPlan.model_validate({**plan.model_dump(), "topic_zh": topic_zh})


def _distance_omitted(request):
    if places.distance_evidence(request.query):
        return True
    if not isinstance(request, TurnRequest) or not request.pending:
        return False
    resumed, _, _ = confirmed_range(_resumable(request))
    return places.distance_evidence(_cue_text(resumed, waived_time(resumed)))


def _resumable(request):
    """Drop a pending reference that supplies no reusable search context.

    Read the reply on its own against the current state. A pending date
    question still supplies the original context for an explicit correction.
    """
    pending = request.pending
    if pending and (
        _switches_topic(request)
        or unresolved_reference(pending)
        or cues.read(pending).result_contents
    ):
        return request.model_copy(update={"pending": None})
    return request


def _explicit_time_edit(query, calendar):
    if cues.clears_time(query):
        return "clear"
    before = cues.before_final_time_clear(query)
    if before and exclusion_lower_bound(
        calendar_text(before), standalone=True
    ):
        return "clear"
    if exclusion_lower_bound(calendar, standalone=True):
        return "keep"
    return None


def _initial_explicit_range(request, calendar):
    """Prefer one explicit range when a first turn also asks for recency."""
    if calendar.reason or not initial_topic(request):
        return None
    text = without_titles(request.query)
    rolling = durations(text)
    if (rolling or has_bare_recent(text)) and relative_literals(
        text
    ) == rolling:
        return closed_replacement_period(
            request.query, calendar, ignore_rolling=True
        )
    return None


def _stated_replacement(request, calendar):
    query = request.query
    if request.pending:
        return None, None
    if target := cues.condition_switch_target(query):
        return format_replacement(f"改成 {target}"), None
    if not stated_format_edit(query):
        return None, None
    if edit := format_replacement(query):
        return edit, None
    if edit := format_replacement(query, allow_other_clauses=True):
        if interval := closed_replacement_period(query, calendar):
            return edit, interval
    return None, None


def _explicit_refinement(request, calendar):
    """Use closed edit wording once a search topic has been committed."""
    if not request.state.has_search:
        return None
    day = _explicit_day(request)
    bounds = (
        (day, day)
        if day
        else pending_half_year(request)
        or calendar.edit_range
        or _closed_edit_bounds(request, calendar)
    )
    if bounds:
        return TurnPlan(
            action="refine",
            topic=None,
            time_op="set",
            time=Interval(start=bounds[0], end=bounds[1]),
            formats="keep",
            reason="none",
        )
    if calendar.reason == "invalid_date" and time_only(
        date_edit_text(request.query)
    ):
        return _literal_clue_plan(request, calendar, None)
    time_op = _explicit_time_edit(request.query, calendar)
    formats, interval = _stated_replacement(request, calendar)
    if (
        not request.pending
        and not formats
        and (context := calendar.exact_context)
    ):
        formats = dated_format_replacement(*context)
    if (
        time_op is None
        and request.pending
        and added_time_question(request.pending, request.state)
    ):
        formats = format_replacement(request.query)
    if time_op is None and formats is None and not clears_files(request.query):
        return None
    return TurnPlan(
        action="refine",
        topic=None,
        time_op=time_op or ("set" if interval else "keep"),
        time=interval,
        formats=formats or "keep",
        reason="none",
    )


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
    r"do not|don['’]t|add|include|change|switch|set)\b"
    r"|只要|保留|排除|剔除|不要|不含|加上|加入|增列|[改換换]|[將将]時間|把時間))\s*",
    re.I,
)
_ADD_SUFFIX = re.compile(r"^(?:add\b|加上|加入|增列)\s*", re.I)


def _single_coverage_edit(request):
    clauses = _COVERAGE_EDIT_SPLIT.split(request.query)
    reads = []
    for index, clause in enumerate(clauses):
        text = _COVERAGE_RANGE_PREFIX.sub("", date_edit_text(clause))
        calendar = _calendar_for_search(text)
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
    period = _literal_search_time(text, request, calendar)
    bounds = (
        (period.start, period.end)
        if period and period.start and period.end
        else None
    )
    return bounds, clauses


def _coverage_edit_clauses(request, calendar):
    if request.pending or calendar.lunar_date or not request.state.has_search:
        return None
    if not names_extension(request.query):
        return None
    ranges = tuple(stated_range_parts(request.query))
    if not ranges:
        return _single_coverage_edit(request)
    if len(ranges) != 1:
        return None
    before, after, bounds = ranges[0]
    *leading, intro = _COVERAGE_EDIT_SPLIT.split(before.strip())
    if any(not (names_extension(c) or file_format_filter(c)) for c in leading):
        return None
    intro = date_edit_text(intro.strip().rstrip(":："))
    if not _COVERAGE_EDIT_INTRO.fullmatch(intro):
        return None
    after = _COVERAGE_TAIL_JOIN.sub("", after.strip(), count=1)
    clauses = [c for c in (*leading, *_COVERAGE_EDIT_SPLIT.split(after)) if c]
    if any(map(names_extension, clauses)):
        return bounds, clauses
    return None


def _edit_coverage_files(plan, state, clauses):
    includes, excludes, formats, omitted = [], [], [], []
    additions = False
    for clause in clauses:
        add = _ADD_SUFFIX.match(clause)
        text = clause[add.end() :] if add else clause
        if operand := extension_filter_operand(text):
            values, negated = operand
            (excludes if negated else includes).extend(values)
            additions |= bool(add and not negated)
        elif file_format_filter(clause):
            formats.append(clause)
        else:
            omitted.append(
                f"副檔名 {clause}" if names_extension(clause) else clause
            )
    previous = state.extensions
    if previous and additions:
        includes = [*previous.include, *includes]
    if previous and excludes:
        excludes = [*previous.exclude, *excludes]
    plan, notices = _browse_extensions(plan, includes, excludes)
    if formats:
        plan, unread = _browse_formats(", ".join(formats), state, plan)
        notices.extend(unread)
    if omitted:
        notices.append(condition_notices.other_clause_notice(omitted))
    return plan, notices


def _mixed_coverage_edit(request, calendar):
    if not (edit := _coverage_edit_clauses(request, calendar)):
        return None
    written, clauses = edit
    bounds = tuple(sorted(written, key=date_bounds)) if written else None
    interval = None
    if bounds and not calendar.reason:
        interval = Interval(start=bounds[0], end=bounds[1])
    else:
        calendar = replace(
            calendar, reason=calendar.reason or "ambiguous_time"
        )
    previous = request.previous_search
    plan = TurnPlan(
        action="refine",
        topic=None,
        topic_zh=previous.query_zh if previous else None,
        time_op="set" if interval else "keep",
        time=interval,
        formats="keep",
        reason="none",
    )
    plan, notices = _edit_coverage_files(plan, request.state, clauses)
    if calendar.reason:
        notices.append(_date_omission(calendar, request.query))
    elif written != bounds and not calendar.assumed_range:
        notices.append(f"已改為 {range_text(*bounds)}。")
    return PreparedTurn(
        plan=plan,
        english=previous.query_en if previous else (),
        calendar=replace(calendar, edit_range=bounds if interval else None),
        notices=notices,
    )


def _coverage_file_clauses(calendar):
    """Read a coverage edit and its independently grounded file clauses."""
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
    clauses = tuple(_filter_clauses(suffix[join.end() :]))
    if clauses and all(
        file_format_filter(c) or extension_filter_operand(c) for c in clauses
    ):
        return clauses
    return None


def _coverage_extensions(plan, request, calendar):
    if request.pending:
        return plan, []
    if not request.state.has_search:
        correction = calendar.range_correction
        if (
            correction
            and (
                operand := request_extension_operand(
                    correction.after, with_topic=True
                )
            )
            and operand[1]
        ):
            return _browse_extensions(plan, [], operand[0])
        return plan, []
    includes, excludes = [], []
    for clause in _coverage_file_clauses(calendar) or ():
        if operand := extension_filter_operand(clause):
            values, negated = operand
            (excludes if negated else includes).extend(values)
    if excludes and request.state.extensions:
        excludes = [*request.state.extensions.exclude, *excludes]
    return _browse_extensions(plan, includes, excludes)


def _closed_edit_bounds(request, calendar):
    query = date_edit_text(request.query)
    if _coverage_file_clauses(calendar) is not None:
        return calendar.assumed_range
    if request.pending or calendar.reason:
        return None
    if calendar.assumed_range and time_only(query):
        return calendar.assumed_range
    if not time_only(query):
        return None
    if (
        calendar.exact
        or calendar.lunar_date
        or relative_literals(query)
        or not re.fullmatch(
            r".+年\s*(?:上半年|下半年|第?[一二三四1-4]季|Q[1-4])", query, re.I
        )
    ):
        return None
    periods = stated_civil_periods(calendar.query)
    if len(periods) == 1:
        period = _civil_bounds(*periods.pop())
        return period.start, period.end
    return None


def _followup_calendar(request, calendar, *, confirmed_edit=None):
    if confirmed_edit:
        return replace(calendar, edit_range=confirmed_edit)
    if calendar.reason or request.pending:
        return calendar
    target = cues.condition_switch_target(request.query)
    interval = (
        literal_interval(calendar_text(target).query)
        if target and time_only(target)
        else None
    )
    if interval is None:
        interval = closed_range_edit(
            target or request.query, _committed_year(request.state.time)
        )
    if interval is None:
        return calendar
    if not interval:
        return replace(
            calendar,
            reason="ambiguous_time",
            message=MESSAGES["time_not_stated"],
        )
    return (
        replace(calendar, edit_range=interval)
        if request.state.topic
        else calendar
    )


async def _catalog_evidence(settings, identifiers):
    """Use current verified catalog evidence, including current eligibility."""
    try:
        bundle = await asyncio.to_thread(sealed_bundle, settings)
        withdrawn = withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        return {}
    return {
        identifier: bundle.condition_metadata[identifier]
        for identifier in identifiers
        if identifier in bundle.condition_metadata
        and identifier not in withdrawn
    }


async def _shown_context(settings, request):
    if not request.previous_search or not request.previous_dataset_ids:
        return {}
    ids = request.previous_dataset_ids
    metadata = await _catalog_evidence(settings, ids)
    return {
        "shown_periods": periods.shown_periods(ids, metadata),
        "shown_places": places.shown_places(ids, metadata),
    }


def _series_era(records):
    periods = set()
    series = set()
    for row in records:
        issue = series_title_period(row["title"], row["title_coverage"])
        if issue is None:
            return None
        title, era, month = issue
        series.add((title, era, row["publisher"]))
        periods.add(month)
    if len(series) == 1 and len(periods) >= 2:
        return next(iter(series))[1]
    return None


async def _series_refinement(request, settings):
    if (
        not request.state.topic
        or request.pending
        or request.map_area
        or isinstance(request, ChoiceTurn)
    ):
        return None
    if not (followup := series_followup(request.query)):
        return None
    text, fmt = followup
    if fmt and fmt.upper() not in FORMATS:
        return None
    calendar = calendar_text(text)
    if calendar.reason != "ambiguous_era":
        return None
    ids = request.relevant_dataset_ids or request.previous_dataset_ids
    records = await _catalog_evidence(settings, ids) if len(ids) >= 2 else {}
    if request.previous_search and len(records) == len(ids):
        if era := _series_era(records.values()):
            calendar = calendar_text(text, series_era=era)
    if not calendar.exact:
        calendar = _calendar_for_search(text)
    if not calendar.exact:
        return None
    period = (calendar.exact, calendar.exact)
    formats = choose_formats(request.state, [fmt.upper()]) if fmt else "keep"
    return PreparedTurn(
        plan=TurnPlan(
            action="refine",
            topic=None,
            topic_zh=request.previous_search.query_zh
            if request.previous_search
            else None,
            time_op="set",
            time=Interval(start=period[0], end=period[1]),
            formats=formats,
            reason="none",
        ),
        english=request.previous_search.query_en
        if request.previous_search
        else (),
        calendar=replace(
            calendar, edit_range=period, condition_text=calendar.query
        ),
    )


def _bounds_from_quantities(interval, request):
    if request.pending:
        return False
    query = without_titles(request.query)
    if time_wording(query):
        return False
    years = {value[:4] for value in (interval.start, interval.end) if value}
    return bool(years) and years <= explicit_quantity_years(query)


def _check_time(plan, request, inputs, confirmed, response):
    if bounds := confirmed or pending_half_year(request):
        return with_confirmed_time(plan, bounds), []
    planning_request, calendar, relative_cues = inputs
    if interval := _initial_explicit_range(request, calendar):
        plan = with_confirmed_time(plan, (interval.start, interval.end))
        return plan, [_time_omission(request)]
    if carries_time(request.query):
        return carried_time(plan, request.state), []
    if cues.before_final_time_clear(request.query) is not None and (
        exclusion_lower_bound(calendar)
        or english_month_text(request.query)[0] != request.query
    ):
        return without_time(plan), []
    retained = _retained_time(request, plan, calendar, relative_cues)
    notices = []
    if (
        retained is not plan
        and plan.time
        and request.state.time
        and time_wording(request.query)
    ):
        notices.append(MESSAGES["time_edit_unapplied"])
    plan = _relative_plan(request, retained, calendar, relative_cues, response)
    if isinstance(plan, TurnResponse):
        return plan
    adapted = _calendar_plan(
        request, planning_request, plan, calendar, relative_cues, response
    )
    if isinstance(adapted, TurnResponse):
        return adapted
    plan, civil, calendar_notices = adapted
    if (
        plan.time
        and not (civil or relative_cues)
        and _ungrounded_time(plan.time, request)
    ):
        if _bounds_from_quantities(plan.time, request):
            plan = plan.model_copy(update={"time_op": "keep", "time": None})
            return plan, notices
        return response(
            "clarification_required",
            MESSAGES["time_not_stated"],
            reason="unsupported_condition",
        )
    return plan, notices + calendar_notices


def _format_sources(original, planning_request, answered, calendar):
    """Reuse the original wording when a server time question was answered."""
    query = original.query
    if clauses := _coverage_file_clauses(calendar):
        query = ", ".join(clauses)
    if original.pending and (
        answered or planning_request.pending != original.pending
    ):
        return query, original.pending
    if original.pending and only_file_format(original.pending):
        return query, original.pending
    return (query,)


def _required_format_operand(query, state):
    for clause in _query_clauses(query):
        if not (only_file_format(clause) or _CONDITION_CLAUSE.match(clause)):
            continue
        try:
            edit = literal_format_patch(clause, state)
        except FormatConflict:
            return None
        if isinstance(edit, FormatEdit) and isinstance(
            edit.include, IncludeEdit
        ):
            return edit.include.model_dump()
    return None


def _ground_named_formats(plan, request, sources):
    omitted = omitted_file_formats(sources[0])
    wrong = ungrounded_formats(plan, request.state, sources)
    written = stated_format_edit(
        sources[0],
        include_standard=bool(omitted)
        or (
            (plan.formats == "keep" or wrong)
            and file_request_residual(sources[0]) is not None
        ),
    )
    if not written:
        written = _required_format_operand(sources[0], request.state)
    if (
        not written
        and not stated_format_conditions(sources[0])
        and len(sources) > 1
        and only_file_format(sources[1])
    ):
        written = stated_format_edit(sources[1], include_standard=True)
    if (
        not written
        and not names_recoverable_file_format(sources[0])
        and not omitted
    ):
        return plan
    current = plan.formats
    if not written:
        return plan.model_copy(update={"formats": "keep"}) if wrong else plan
    include = current.include if isinstance(current, FormatEdit) else current
    if not wrong and isinstance(include, IncludeEdit):
        if set(include.values) == set(written["values"]):
            return plan
    exclude = (
        current.exclude
        if isinstance(current, FormatEdit) and not wrong
        else "keep"
    )
    edit = FormatEdit(include=IncludeEdit(**written), exclude=exclude)
    return plan.model_copy(update={"formats": edit})


def _apply_grounded_subject_and_place(plan, planning_request):
    if isinstance(plan, TurnResponse) or not plan.decisions:
        return plan
    patch = {}
    if plan.decisions.subject:
        if plan.decisions.subject.operation == "keep":
            patch.update(action="refine", topic=None, topic_zh=None)
        else:
            patch.update(action="new_search")
    place = plan.decisions.place
    if place and place.reference == "record":
        patch["place_evidence"] = decision_evidence.record_place_evidence(
            place, planning_request
        )
    return plan.model_copy(update=patch)


def _checked_decision_time(
    plan, request, inputs, confirmed, response, notices
):
    decision = plan.decisions.time
    if plan.period_selection is not None:
        return without_time(plan), notices
    if keeps_condition(plan, decision):
        return carried_time(plan, request.state), notices
    if decision.operation in {"keep", "clear"}:
        return without_time(plan), notices
    if plan.time and plan.time.role != "coverage":
        return without_time(plan), notices
    if inputs[1].lunar_date and plan.time_op == "set":
        return _apply_decision_time(
            plan, request, inputs, confirmed, response, notices
        )
    sources = (request.query, inputs[0].query)
    if operand := _decided_date(sources, decision.text or ""):
        candidate = with_confirmed_time(plan, (operand.start, operand.end))
        return _accepted_time_change(candidate, plan, request.state), notices
    if time_qualifier(date_edit_text(decision.text)) and not _committed_year(
        request.state.time
    ):
        return response(
            "clarification_required",
            MESSAGES["ambiguous_time"],
            reason="ambiguous_time",
        )
    if plan.time_op == "keep":
        return without_time(plan), notices
    if plan.time_op == "set" and not _stated_time_operand(
        sources, decision.text or ""
    ):
        return without_time(plan), notices
    return _apply_decision_time(
        plan, request, inputs, confirmed, response, notices
    )


def _apply_decision_time(plan, request, inputs, confirmed, response, notices):
    checked = _check_time(plan, request, inputs, confirmed, response)
    if isinstance(checked, TurnResponse):
        return checked
    candidate, time_notices = checked
    return (
        _accepted_time_change(candidate, plan, request.state),
        notices + time_notices,
    )


def _decided_date(sources, text):
    return next(
        (
            operand
            for query in sources
            if (operand := date_operand(query, text))
        ),
        None,
    )


def _stated_time_operand(sources, text):
    return any(
        match[0] in text
        for query in sources
        for match, _ in stated_coverage_dates(query)
    )


def _accepted_time_change(candidate, plan, previous):
    if plan.decisions.time.operation == "relax" and not _time_relaxes(
        candidate, previous
    ):
        return carried_time(plan, previous)
    return candidate


def _time_relaxes(plan, previous):
    if plan.time is None or previous.time is None:
        return True
    low, high = plan.time.compile()
    old_low, old_high = previous.time.compile()
    return low <= old_low <= old_high <= high


def _decision_format(plan, request):
    decision = plan.decisions.format
    if keeps_condition(plan, decision) and plan.action == "refine":
        patch = {"formats": "keep", "extensions": "keep"}
    elif keeps_condition(plan, decision):
        patch = {
            field: _format_replacement_patch(
                None, getattr(request.state, field)
            )
            for field in ("formats", "extensions")
        }
    else:
        patch = {"formats": "clear", "extensions": "clear"}
    return TurnPlan.model_validate({**plan.model_dump(), **patch})


def _file_filter_relaxes(before, after):
    if after is None:
        return True
    if before is None or not set(after.exclude) <= set(before.exclude):
        return False
    if not after.include:
        return True
    if not before.include:
        return False
    old, new = set(before.include), set(after.include)
    if before.mode == "all":
        return new <= old if after.mode == "all" else not old.isdisjoint(new)
    return old <= new if after.mode == "any" else len(old) == 1 and new <= old


def _relaxed_files(plan, previous):
    # Compare the proposed executable groups with the committed predicates.
    base = previous if plan.action == "refine" else SearchState()
    fields = {"formats": FormatCondition, "extensions": ExtensionCondition}
    try:
        relaxed = all(
            _file_filter_relaxes(
                getattr(previous, name),
                apply_format_edit(
                    getattr(base, name), getattr(plan, name), kind
                ),
            )
            for name, kind in fields.items()
        )
    except FormatConflict:
        return plan  # The normal atomic commit reports the conflict.
    if relaxed:
        return plan
    patch = {
        name: _format_replacement_patch(
            getattr(base, name), getattr(previous, name)
        )
        for name in fields
    }
    return TurnPlan.model_validate({**plan.model_dump(), **patch})


def _check_plan(
    plan, request, inputs, format_sources, confirmed, response, limits
):
    if isinstance(plan, TurnResponse):
        return plan
    if limits.formats:
        return limits.apply(plan, request.state), []
    if (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation in {"keep", "clear"}
    ):
        formats = _decision_format(plan, request), []
    else:
        formats = _checked_formats(plan, request, format_sources)
    if isinstance(formats, TurnResponse):
        return formats
    plan, notices = formats
    plan, suffix_notices = _coverage_extensions(plan, request, inputs[1])
    return _checked_time(
        plan,
        request,
        inputs,
        confirmed,
        response,
        limits,
        notices + suffix_notices,
    )


def _recover_coverage_year(plan, request, planning_request, calendar):
    if calendar.edit_range or plan.period_selection:
        return None
    year = decision_evidence.explicit_coverage_year(planning_request)
    if year is None or plan.time_op == "keep":
        return year
    decision = plan.decisions.time if plan.decisions else None
    if decision and decision.operation == "relax":
        return None
    if (
        plan.time
        and plan.time.role == "coverage"
        and (
            plan.time.compile() == year.compile()
            or _ungrounded_time(plan.time, request)
            or decision
            and quantity_only_evidence(request.query, decision.text)
        )
    ):
        return year
    return None


def _date_omission(calendar, query):
    if calendar.excluded_range:
        label = range_text(*calendar.excluded_range)
        return condition_notices.omitted_notice([f"排除 {label}"])
    text = uncertain_date_text(query)
    if calendar.reason == "invalid_date":
        return f"日期無效，未套用「{text}」。"
    if calendar.reason == "ambiguous_time" and has_bare_recent(query):
        return _time_omission_text(query)
    return (
        _time_omission_text(query)
        if not text
        else condition_notices.omitted_notice([text])
    )


def _time_omission_text(query):
    words = "、".join(cues.bare_recency_words(query))
    if words:
        return f"未套用的搜尋期間：{words}。"
    return condition_notices.omitted_notice(
        [condition_notices.UNRESOLVED_PERIOD]
    )


def _unstated_time_notice(request):
    if time_wording(request.query) or relative_literals(request.query):
        return [_time_omission(request)]
    return []


def _checked_time(plan, request, inputs, confirmed, response, limits, notices):
    planning, calendar, _ = inputs
    if limits.time:
        return limits.apply(plan, request.state), notices
    if calendar.reason:
        return carried_time(plan, request.state), [
            *notices,
            _date_omission(calendar, request.query),
        ]
    if bounds := confirmed or calendar.assumed_range:
        return with_confirmed_time(plan, bounds), notices
    if year := _recover_coverage_year(plan, request, planning, calendar):
        return with_confirmed_time(plan, (year.start, year.end)), notices
    checked = (
        _checked_decision_time(
            plan, request, inputs, confirmed, response, notices
        )
        if plan.decisions and plan.decisions.time
        else _checked_legacy_time(
            plan, request, inputs, confirmed, response, limits, notices
        )
    )
    if not isinstance(checked, TurnResponse):
        return checked
    notice = (
        _unstated_time_notice(request)
        if checked.message == MESSAGES["time_not_stated"]
        else [_time_omission(request)]
    )
    return carried_time(plan, request.state), [*notices, *notice]


def _checked_legacy_time(
    plan, request, inputs, confirmed, response, limits, notices
):
    checked = _check_time(plan, request, inputs, confirmed, response)
    if isinstance(checked, TurnResponse):
        if limits.active:
            return carried_time(plan, request.state), notices
        return checked
    plan, time_notices = checked
    return plan, notices + time_notices


def _checked_formats(plan, request, sources):
    plan = _ground_named_formats(plan, request, sources)
    if ungrounded_formats(plan, request.state, sources):
        plan = plan.model_copy(update={"formats": "keep"})
        plan = checked_file_groups(plan, request.state, sources, "formats")
    edited = checked_file_groups(plan, request.state, sources, "formats")
    if checked := checked_format_edit(edited, request.state, sources):
        return stated_format_mode(checked, sources), []
    return plan.model_copy(update={"formats": "keep"}), [
        condition_notices.omitted_notice([condition_notices.UNAPPLIED_FORMAT])
    ]


def _check_extensions(plan, request, sources):
    values = (*sources, request.pending or "")
    if ungrounded_extensions(plan, request.state, values):
        plan = discard_mistaken_format_extensions(plan, values)
        if ungrounded_extensions(plan, request.state, values):
            cleared = plan.model_copy(update={"extensions": "keep"})
            return cleared, _extension_omission(values)
    if (
        not (request.state.has_search or request.pending)
        and plan.extensions == "keep"
        and (operand := request_extension_operand(sources[0], with_topic=True))
    ):
        suffixes, excluded = operand
        return _browse_extensions(
            plan, [] if excluded else suffixes, suffixes if excluded else []
        )
    return checked_file_groups(plan, request.state, sources, "extensions"), []


def _extension_omission(sources):
    if not any(map(names_extension, sources)):
        return []
    return [
        condition_notices.omitted_notice(
            [condition_notices.UNCONFIRMED_EXTENSION]
        )
    ]


def _limit_plan(plan, request, limits):
    if (
        limits.active
        and isinstance(plan, TurnResponse)
        and plan.status == "clarification_required"
        and plan.reason
        in {"unsupported_condition", "ambiguous_time", "missing_topic"}
    ):
        topic = None if request.state.topic else "資料"
        return TurnPlan(
            action="new_search" if topic else "refine",
            topic=topic,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        )
    return plan


async def _override_rejected_search(
    plan, request, scope_search, found, translate
):
    if not (
        scope_search
        and isinstance(plan, TurnResponse)
        and plan.status == "rejected"
        and plan.reason == "off_topic"
    ):
        return None
    if request.state.topic:
        if request.previous_dataset_ids:
            return None
        return _repeat_rejected_search(request)
    search = TurnPlan(
        action="new_search",
        topic=request.query,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    search, english = await _translated_plan(request, search, found, translate)
    return PreparedTurn(plan=search, english=english)


def _repeat_rejected_search(request):
    previous = request.previous_search
    if previous is None or previous.query != _state_query(request.state):
        return None
    repeat = TurnPlan(
        action="refine",
        topic=None,
        topic_zh=previous.query_zh,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    key = "followup_not_answered"
    if needs_translation(request.query):
        key += "_en"
    return PreparedTurn(plan=repeat, followup_notice=MESSAGES[key])


def _distance_free_request(request):
    return request.model_copy(
        update={
            "query": places.without_distance(request.query),
            "pending": places.without_distance(request.pending or "") or None,
        }
    )


def _keep_nearby_refinement(plan, request, raw):
    """A bare place change has no new time or file conditions."""
    if (
        isinstance(plan, TurnPlan)
        and request.state.topic
        and not request.pending
        and request.query != raw.query
        and cues.place_replacement(request.query)
    ):
        plan = plan.model_copy(
            update={
                "action": "refine",
                "formats": "keep",
                "extensions": "keep",
            }
        )
        return carried_time(plan, request.state)
    return plan


def _clue_fallback(reply, request, calendar, scope_search):
    if (
        not scope_search
        or not isinstance(reply, TurnResponse)
        or reply.plan is None
        or reply.plan.action != "clarify"
    ):
        return reply, []
    if reply.plan.reason in OPTIONAL_CONDITIONS and initial_topic(request):
        topic = _topic_before_condition(request.query)
        plan = _literal_clue_plan(request, calendar, topic)
        return plan, _initial_condition_notices(
            request, reply.plan.reason, plan
        )
    if reply.plan.reason != "missing_topic":
        return reply, []
    detail = reply.plan.clarification
    if isinstance(detail, ClarificationOptions):
        return _answered_direction(reply, request, calendar, detail.options)
    if detail not in (None, "identifying_detail"):
        return reply, []
    topic = cues.open_direction_subject(request.query)
    if topic is not None:
        if topic and cues.searchable_clue(topic):
            return _literal_clue_plan(request, calendar, topic), [
                MESSAGES["direction_narrow"]
            ]
        return reply.model_copy(
            update={"message": MESSAGES["direction_topic"]}
        ), []
    if detail == "identifying_detail":
        return _identifier_clarification(reply, request, calendar)
    query = _file_fallback_topic(request.query) or request.query
    if cues.searchable_clue(query) and not cues.condition_switch_target(query):
        return _literal_clue_plan(request, calendar, query), []
    return reply, []


def _identifier_clarification(reply, request, calendar):
    query = request.query
    if cues.refers_to_known_item(query) or cues.condition_switch_target(query):
        return reply, []
    topic = cues.without_recency(query)
    if not cues.searchable_clue(topic):
        return reply, []
    # A grounded subject supports a search without asking for an identifier.
    return _literal_clue_plan(request, calendar, topic), []


_CONDITION_CLAUSE = re.compile(
    r"^(?:只(?:要|看|挑|留|保留)|至少|最多|優先|限定|按.+排序|"
    r"only\b|at least\b|within\b)",
    re.IGNORECASE,
)


def _query_clauses(query):
    return (
        part.strip()
        for part in list(_split_clauses(query))[::2]
        if part.strip()
    )


def _topic_before_condition(query):
    """Keep separately stated filters out of the literal fallback topic."""
    subjects = [
        text
        for text in _query_clauses(query)
        if cues.searchable_clue(text) and not _CONDITION_CLAUSE.match(text)
    ]
    return _file_fallback_topic(query) or ", ".join(subjects) or query


def _answered_direction(reply, request, calendar, options):
    """Search an exact topic reply if the planner offers that choice again."""
    if (
        not request.pending
        or request.query not in options
        or not cues.searchable_clue(request.query)
    ):
        return reply, []
    plan = _literal_clue_plan(request, calendar, request.query)
    if request.state.topic:
        plan = plan.model_copy(update={"action": "refine"})
    return plan, []


def _literal_clue_plan(request, calendar, topic):
    interval = closed_replacement_period(request.query, calendar)
    stated = stated_format_edit(request.query, include_standard=True)
    formats = (
        FormatEdit(include=IncludeEdit(**stated), exclude="keep")
        if stated
        else "keep"
    )
    plan = TurnPlan(
        action="new_search"
        if topic and not request.state.browse
        else "refine",
        topic=topic,
        time_op="set" if interval else "keep",
        time=interval,
        formats=formats,
        reason="none",
    )
    if topic and (
        suffix := request_extension_operand(request.query, with_topic=True)
    ):
        values, negated = suffix
        plan, _ = _browse_extensions(
            plan, [] if negated else values, values if negated else []
        )
    return plan


_KEEP_WHOLE_YEAR = re.compile(
    r"(?:仍|繼續|继续)?\s*(?:保留|沿用|維持|维持)\s*"
    r"(?:原本的?)?\s*(?:全年|整年)(?:\s*(?:[範范][圍围]|期間|期间))?"
)


def _committed_year(time):
    if time and time.start and time.end and time.start[:4] == time.end[:4]:
        return time.start[:4]
    return None


def _literal_time_patch(clause, previous):
    if cues.clears_time(clause):
        return "clear", None
    if carries_time(clause):
        return "keep", None
    if previous and _KEEP_WHOLE_YEAR.fullmatch(clause):
        low, high = effective_date_bounds(previous)
        if single_closed_year(previous, low, high):
            return "keep", None
    bounds = closed_range_edit(clause, _committed_year(previous))
    if bounds is None:
        bounds = literal_interval(date_edit_text(clause))
    return (
        ("set", Interval(start=bounds[0], end=bounds[1])) if bounds else None
    )


def _literal_condition_edits(query, state):
    kept, other = [], []
    time_patch = ("keep", None)
    for part in list(_split_clauses(query))[::2]:
        clause = part.strip()
        if not clause:
            continue
        if edit := _literal_time_patch(clause, state.time):
            if time_patch[0] != "keep" and edit != time_patch:
                return None
            time_patch = edit
        elif (formats := literal_format_patch(clause, state)) is not None:
            state = state.model_copy(
                update={"formats": apply_format_edit(state.formats, formats)}
            )
        else:
            other.append(clause)
            continue
        kept.append(clause)
    return kept, other, time_patch, state.formats


def _format_replacement_patch(current, replacement):
    if replacement == current:
        return "keep"
    if replacement is None:
        return "clear"
    return {
        "include": {"mode": replacement.mode, "values": replacement.include}
        if replacement.include
        else "clear",
        "exclude": replacement.exclude or "clear",
    }


def _recover_retained_switch(output, request, scope_search):
    """Ground an explicit topic switch when only known conditions follow it."""
    if (
        not scope_search
        or request.pending
        or not request.state.time
        or isinstance(request, ChoiceTurn)
        or not isinstance(output, dict)
        or output.get("action") != "clarify"
        or output.get("reason") != "unsupported_condition"
        or output.get("clarification")
        or output.get("error")
    ):
        return output
    clauses = tuple(_query_clauses(request.query))
    if len(clauses) < 2:
        return output
    subject, *conditions = clauses
    keep = [carries_time(clause) for clause in conditions]
    if not any(keep) or not all(
        retained or clears_files(clause)
        for clause, retained in zip(conditions, keep)
    ):
        return output
    topic = cues.topic_switch_target(subject, request.state.topic)
    if not topic:
        return output
    PlannerTurnPlan.model_validate(output)
    return TurnPlan(
        action="new_search",
        topic=topic,
        time_op="set",
        time=request.state.time,
        formats="clear",
        extensions="clear",
        reason="none",
    ).model_dump()


def _partial_condition_fallback(output, request, scope_search):
    if (
        not scope_search
        or request.pending
        or isinstance(request, ChoiceTurn)
        or not isinstance(output, dict)
        or output.get("error")
        or output.get("action") != "clarify"
        or output.get("reason") != "unsupported_condition"
    ):
        return None
    PlannerTurnPlan.model_validate(output)
    if (
        not output.get("clarification")
        and names_recoverable_file_format(request.query)
        and _file_fallback_topic(request.query)
    ):
        return None
    previous = request.state
    if not previous.topic:
        return None
    try:
        edits = _literal_condition_edits(request.query, previous)
    except (FormatConflict, ValidationError):
        return None
    if edits is None:
        return None
    kept, other, (time_op, interval), formats = edits
    if not kept:
        return None
    plan = TurnPlan(
        action="refine",
        topic=None,
        time_op=time_op,
        time=interval,
        formats=_format_replacement_patch(previous.formats, formats),
        reason="none",
    )
    if request.previous_search is not None:
        plan = _with_topic_zh(plan, request.previous_search.query_zh)
    text = ", ".join(kept)
    calendar = replace(calendar_text(text), condition_text=text)
    if interval:
        calendar = replace(calendar, edit_range=(interval.start, interval.end))
    english = (
        request.previous_search.query_en if request.previous_search else ()
    )
    return PreparedTurn(
        plan=plan,
        english=english,
        calendar=calendar,
        notices=[condition_notices.other_clause_notice(other)]
        if other
        else [],
    )


def _era_only(request):
    return (
        not request.pending
        and bool(cues.historical_eras(request.query))
        and not time_wording(without_titles(request.query))
        and not relative_literals(request.query)
    )


def _historical_plan(plan, request):
    if not _era_only(request):
        return plan
    if plan.reason == "ambiguous_time":
        return TurnPlan(
            action="new_search",
            topic=request.query,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        )
    if plan.time:
        return plan.model_copy(update={"time_op": "keep", "time": None})
    return plan


def _preserve_search_subject(request, plan):
    if isinstance(request, ChoiceTurn) or request.pending:
        return plan
    query, previous = request.query, request.state.topic
    topic = plan.topic
    if previous and (update := places.area_update(query)):
        topic = places.area_update_topic(query, previous, topic, update)
        plan = plan.model_copy(update={"action": "refine"})
    elif previous and (plan.time_op == "set" or plan.formats != "keep"):
        if updated := cues.updated_object(query, previous):
            topic = updated
            plan = plan.model_copy(update={"action": "refine"})
    current = topic or previous
    if current:
        missing = [
            era
            for era in cues.historical_eras(query)
            if era.casefold() not in current.casefold()
        ]
        if missing:
            topic = " ".join((current, *missing))
    if topic != plan.topic and topic and len(topic) <= MAX_QUERY_CHARS:
        return replace_plan_topic(plan, topic)
    return plan


async def _grounded_search(
    checked,
    request,
    found,
    sources,
    subjects,
    fallback_notices,
    response,
    translate,
):
    if isinstance(checked, TurnResponse):
        return checked
    plan, notices = checked
    if not (plan.decisions and plan.decisions.subject):
        plan = _preserve_search_subject(request, plan)
    if plan.topic == request.query and (
        topic := _file_fallback_topic(request.query)
    ):
        plan = replace_plan_topic(plan, topic)
    plan = _cue_plan(request, plan, found, response)
    if isinstance(plan, TurnResponse):
        return plan
    extensions = (
        (plan, [])
        if plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation in {"keep", "clear"}
        else _check_extensions(plan, request, sources)
    )
    if isinstance(extensions, TurnResponse):
        return extensions
    plan, extension_notices = extensions
    if (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation == "relax"
    ):
        plan = _relaxed_files(plan, request.state)
    plan, omitted = _complete_research_plan(plan, subjects)
    plan, english = await _translated_plan(request, plan, found, translate)
    return (
        plan,
        english,
        notices + fallback_notices + extension_notices + omitted,
    )


def _with_dataset_language(plan, code):
    if code is None:
        return plan
    return CatalogConditionPlan.model_validate(
        {
            **plan.model_dump(),
            "language": CatalogEdit(
                include=CatalogInclude(mode="any", values=[code]),
                exclude="clear",
            ),
        }
    )


def _prepare_decided_plan(
    plan, request, raw, original, planning_request, waived
):
    if isinstance(plan, TurnResponse):
        return plan
    if not (plan.decisions and plan.decisions.subject):
        legacy = _keep_nearby_refinement(plan, request, raw)
        plan = _keep_decided_operands(plan, legacy)
    plan = _apply_grounded_subject_and_place(plan, planning_request)
    if request.state.browse:
        plan = _browse_followup(plan, request)
    if not (plan.decisions and plan.decisions.time):
        plan = _checked_model_clear(plan, original, waived)
    return plan


def _browse_followup(plan, request):
    if plan.topic and plan.action == "new_search":
        return plan.model_copy(update={"action": "refine"})
    if plan.action == "refine" and not plan.topic and not request.pending:
        subjects, _ = _fallback_clauses(request)
        if subjects:
            return replace_plan_topic(plan, ", ".join(subjects))
    return plan


async def _turn_planner_context(settings, request, plan, preplanned):
    if preplanned is not None:
        initial = preplanned[2]
        return {
            "shown_records": initial.shown_records,
            "focused_record_rank": initial.focused_record_rank,
            "shown_periods": initial.shown_periods,
            "shown_places": initial.shown_places,
        }
    return await _shown_context(settings, request) if plan is None else {}


def _lunar_fallback(calendar, notices, query):
    notice = MESSAGES["lunar_time_unapplied"]
    if notice not in notices:
        return calendar, notices
    query = query[:MAX_QUERY_CHARS].rstrip()
    try:
        normalize_query(query)
    except UnsafeQuery:
        query = normalize_query(query, truncate_terms=True)
    return (
        replace(calendar, lunar_fallback_query=query),
        [value for value in notices if value != notice],
    )


def _before_planning(request, calendar, waived, response):
    if not waived and (edit := _mixed_coverage_edit(request, calendar)):
        return edit
    if (not request.state.topic or request.state.browse) and _filter_only(
        request
    ):
        return _browse_plan(request)
    if not request.query:
        return _search_instead(
            request, calendar, "location_not_supported", response
        )
    found = cues.read(_cue_text(request, waived))
    if found.result_contents or (
        not found.value_question
        and not request.previous_dataset_ids
        and (
            cues.requests_file_rows(request.query)
            or cues.refers_to_known_item(request.query)
            and cues.asks_file_contents(request.query)
        )
    ):
        if request.state.has_search:
            return _search_instead(
                request,
                calendar,
                "unsupported_condition",
                response,
                notice=[],
            )
        return response(
            "clarification_required",
            MESSAGES["result_contents"],
            reason="unsupported_condition",
        )
    return None


async def _plan(
    request,
    request_id,
    call,
    response,
    translate,
    deadline,
    limits,
    settings,
    *,
    preplanned=None,
) -> PreparedTurn | TurnResponse:
    """Plan while borrowing the turn's timed call, reply factory, topic
    translator and deadline.

    :raises UnreadablePlan: when the planner gave no readable plan twice.
    """
    raw_original = _resumable(request)
    # A yes takes the offered order before any gate reads the turn.
    raw, confirmed, confirmed_edit = confirmed_range(raw_original)
    request = _distance_free_request(raw)
    topic_query, language = cues.dataset_language(request.query)
    request = request.model_copy(update={"query": topic_query})
    original = _distance_free_request(raw_original)
    calendar = _calendar_for_search(request.query or raw.query)
    unbounded_waiver = _unbounded_time_waiver(raw)
    waived = unbounded_waiver or waived_time(raw)
    scope_search = False
    if waived:
        # Skips the scope gate: the closed reply cannot carry an
        # instruction, and the planner sees only the fixed phrase.
        request = request.model_copy(update={"query": ANY_TIME})
        calendar = calendar_text(ANY_TIME)
    else:
        scoped, scope_search = (
            preplanned[1]
            if preplanned is not None
            else await _scope_response(
                raw, request, call, response, confirmed_edit=confirmed_edit
            )
        )
        if scoped is not None:
            return scoped
        calendar = _followup_calendar(
            request,
            calendar,
            confirmed_edit=confirmed if confirmed_edit else None,
        )
    if immediate := _before_planning(request, calendar, waived, response):
        return immediate
    found = cues.read(_cue_text(request, waived))
    plan = (
        _explicit_refinement(request, calendar)
        if unbounded_waiver or not waived
        else None
    )
    shown = await _turn_planner_context(settings, request, plan, preplanned)
    inputs = _planning_inputs(
        request,
        calendar,
        found,
        limits=limits,
        shown=shown,
    )
    calendar = inputs[1]
    subjects = cues.research_subjects(request.query, pending=request.pending)
    retry_notices, clue_notices = [], []
    if plan is None:
        evidence = (raw_original.query,)
        if confirmed is None and not waived:
            evidence += (inputs[0].query,)
        output, retry_notices = await _planner_output(
            inputs[0],
            found,
            request_id,
            call,
            deadline,
            subjects,
            evidence,
            initial=preplanned[0] if preplanned is not None else None,
            elapsed=preplanned[3] if preplanned is not None else 0,
        )
        output = _recover_retained_switch(output, request, scope_search)
        if partial := _partial_condition_fallback(
            output, request, scope_search
        ):
            return partial
        if browse := await _planner_file_browse(
            request, output, settings, found
        ):
            return replace(
                browse, plan=_with_dataset_language(browse.plan, language)
            )
        plan = _limit_plan(
            _model_plan(
                output, request, request_id, waived, response, calendar
            ),
            request,
            limits,
        )
        if override := await _override_rejected_search(
            plan, request, scope_search, found, translate
        ):
            return override
        plan, clue_notices = _clue_fallback(
            plan,
            request,
            calendar,
            scope_search,
        )
        plan = _prepare_decided_plan(
            plan, request, raw, original, inputs[0], waived
        )
    sources = _format_sources(
        original, inputs[0], confirmed is not None or waived, calendar
    )
    checked = _check_plan(
        plan,
        request,
        inputs,
        sources,
        confirmed,
        response,
        limits,
    )
    grounded = await _grounded_search(
        checked,
        request,
        found,
        sources,
        subjects,
        retry_notices + clue_notices,
        response,
        translate,
    )
    if isinstance(grounded, TurnResponse):
        return _recover_condition_question(grounded, request, response)
    plan, english, notices = grounded
    calendar, notices = _lunar_fallback(calendar, notices, raw_original.query)
    return PreparedTurn(
        plan=_with_dataset_language(plan, language),
        english=english,
        calendar=calendar,
        notices=notices + _cue_notices(found, waived),
    )


def _search_instead(request, calendar, reason, response, *, notice=None):
    within_budget = format_parse_within_budget(request.query)
    if within_budget and _filter_only(request):
        return _browse_plan(request)
    if notice is None:
        notice = _search_first_notice(request, calendar, reason)
    state = request.state
    subjects, operands = _fallback_clauses(request)
    if not within_budget:
        operands = []
    if not subjects and not state.has_search:
        subjects, operands = _legacy_pending_clauses(request, operands)
    topic = ", ".join(subjects)
    if state.has_search:
        if not (state.browse or _switches_topic(request)):
            topic = ""
        if reason == "reversed_time" and not calendar.assumed_range:
            calendar = replace(calendar, reason="ambiguous_time")
            operands = []
        plan = _fallback_plan(request, calendar, topic or None, operands)
        previous = request.previous_search if not topic else None
        if previous is not None:
            plan = _with_topic_zh(plan, previous.query_zh)
        return PreparedTurn(
            plan=plan,
            english=previous.query_en if previous else (),
            notices=notice,
        )
    if topic or operands or notice or calendar.reason:
        plan = _fallback_plan(request, calendar, topic or None, operands)
        return PreparedTurn(plan=plan, notices=notice)
    return response(
        "clarification_required",
        MESSAGES["missing_topic"],
        reason="missing_topic",
    )


def _legacy_pending_clauses(request, operands):
    if not request.pending:
        return [], operands
    prior = request.model_copy(update={"query": request.pending})
    subjects, previous_operands = _fallback_clauses(prior)
    return subjects, operands or previous_operands


def _fallback_clauses(request):
    subjects, operands = [], []
    named_file = file_request_residual(request.query) is not None
    for clause in _query_clauses(request.query):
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


def _invariant_clauses(query):
    text = unicodedata.normalize("NFKC", query).rstrip(" .!?。").lstrip()
    for clause in _COVERAGE_EDIT_SPLIT.split(text):
        if extension_filter_operand(clause) or file_format_filter(clause):
            yield clause
        else:
            yield from _query_clauses(clause)


def _coverage_operand(clause):
    text = date_edit_text(clause)
    text = _COVERAGE_RANGE_PREFIX.sub("", text, count=1)
    if time_only(text):
        return text
    for before, after, _ in stated_range_parts(text):
        intro = _COVERAGE_EDIT_INTRO.fullmatch
        cleaned = " ".join(file_request_words(before).split())
        if (intro(before.strip()) or intro(cleaned + " ")) and (
            not file_request_words(_COVERAGE_TAIL_JOIN.sub("", after.strip()))
        ):
            return text
    return None


def _file_clause_residual(clause):
    residue = file_request_residual(clause, strip_edits=True)
    return file_request_words(clause) if residue is None else residue


def _has_topic_residual(clauses):
    for clause in clauses:
        if (
            _coverage_operand(clause)
            or file_format_filter(clause)
            or extension_filter_operand(clause)
            or places.filter_operand(clause)
            or places.area_list_operand(clause)
        ):
            continue
        if _ADD_SUFFIX.sub("", _file_clause_residual(clause), count=1):
            return True
    return False


def _invariant_coverage(plan, request, text):
    calendar = _calendar_for_search(text)
    period = _literal_search_time(text, request, calendar)
    notices = []
    if period is None and not calendar.reason:
        parts = tuple(stated_range_parts(text))
        if len(parts) == 1 and (written := parts[0][2]):
            bounds = sorted(written, key=date_bounds)
            period = Interval(start=bounds[0], end=bounds[1])
            if list(written) != bounds:
                notices.append(f"已改為 {range_text(*bounds)}。")
    if period:
        plan = with_confirmed_time(plan, (period.start, period.end))
    return plan, notices


def _keep_condition_topic(prepared, request):
    plan, previous = prepared.plan, request.previous_search
    if plan.action == "refine" and plan.topic in (
        None,
        request.state.topic,
    ):
        return prepared
    plan = plan.model_copy(
        update={
            "action": "refine",
            "topic": None,
            "topic_zh": previous.query_zh if previous else None,
            "browse": False,
        }
    )
    if not time_wording(request.query):
        plan = carried_time(plan, request.state)
    for group in ("formats", "extensions"):
        plan = checked_file_groups(
            plan, request.state, (request.query,), group
        )
    return replace(
        prepared,
        plan=plan,
        english=previous.query_en if previous else (),
    )


def _missing_file_values(condition, values, group):
    return values.difference(getattr(condition, group) if condition else ())


def _restore_grounded_files(plan, request, field, required, excluded):
    if not (required or excluded):
        return plan
    condition, edit_type = {
        "formats": (FormatCondition, FormatEdit),
        "extensions": (ExtensionCondition, ExtensionEdit),
    }[field]
    base = getattr(request.state, field) if plan.action == "refine" else None
    edit = getattr(plan, field)
    try:
        applied = apply_format_edit(base, edit, condition)
    except FormatConflict:
        applied, edit = base, "keep"
    current_includes, current_excludes = (
        (applied.include, applied.exclude) if applied else ([], [])
    )
    missing = required.difference(current_includes)
    missing_excludes = excluded.difference(current_excludes)
    if not (missing or missing_excludes):
        return plan
    patch = (
        dict.fromkeys(("include", "exclude"), edit)
        if isinstance(edit, str)
        else edit.model_dump()
    )
    if missing:
        all_formats = (
            field == "formats" and required_together(request.query) == missing
        )
        mode = "all" if all_formats else "any"
        patch["include"] = {
            "mode": applied.mode if current_includes else mode,
            "values": [*current_includes, *sorted(missing)],
        }
    if missing_excludes:
        patch["exclude"] = [*current_excludes, *sorted(missing_excludes)]
    try:
        candidate = edit_type.model_validate(patch)
        apply_format_edit(base, candidate, condition)
    except (ValidationError, FormatConflict):
        return plan
    return plan.model_copy(update={field: candidate})


def _as_browse_plan(plan):
    return plan.model_copy(
        update=dict(
            action="new_search",
            browse=True,
            topic=None,
            topic_zh=None,
            period_selection=None,
        )
    )


def _additive_suffixes(previous, clauses, required, excluded):
    if required and any(
        _ADD_SUFFIX.fullmatch(_file_clause_residual(c)) for c in clauses
    ):
        required = required.union(previous.include)
    return required, excluded.union(previous.exclude) if excluded else excluded


def _enforce_turn_invariants(prepared, request):
    """Check the completed plan independently of its planning path."""
    if isinstance(
        request, (ChoiceTurn, ConditionEditRequest)
    ) or not format_parse_within_budget(request.query):
        return prepared, {}
    query = request.query
    groups = {
        field: grounded_file_groups(query, field)
        for field in ("formats", "extensions")
    }
    has_file = any(include or exclude for include, exclude in groups.values())
    clauses = tuple(_invariant_clauses(query))
    periods = [text for c in clauses if (text := _coverage_operand(c))]
    condition_only = (
        (has_file or periods)
        and without_titles(query) == query
        and not cues.titled_lookup(query)
        and not _has_topic_residual(clauses)
    )
    if condition_only and request.state.has_search:
        prepared = _keep_condition_topic(prepared, request)
    elif condition_only and has_file and not request.pending:
        prepared = replace(prepared, plan=_as_browse_plan(prepared.plan))
    plan = prepared.plan
    if condition_only and len(periods) == 1 and not request.pending:
        plan, notices = _invariant_coverage(plan, request, periods[0])
        prepared = replace(prepared, notices=[*prepared.notices, *notices])
    required_groups = {}
    alternatives = cross_field_alternatives(query)
    for group, (required, excluded) in groups.items():
        previous = getattr(request.state, group)
        commands = _group_commands((query,), group)
        if not condition_only or group == "formats":
            excluded = set()
        if previous and commands.get("exclude") == "keep":
            required = required.difference(previous.exclude)
        required_groups[group] = (required, excluded)
        if condition_only and previous and group == "extensions":
            required, excluded = _additive_suffixes(
                previous, clauses, required, excluded
            )
        if not alternatives and commands.get("include") not in {
            "keep",
            "clear",
        }:
            plan = _restore_grounded_files(
                plan, request, group, required, excluded
            )
    return replace(prepared, plan=plan), required_groups


def _grounded_file_omissions(state, groups):
    missing = []
    for group, (required, excluded) in groups.items():
        applied = getattr(state, group)
        values = _missing_file_values(applied, required, "include") | (
            _missing_file_values(applied, excluded, "exclude")
        )
        prefix = "." if group == "extensions" else ""
        missing.extend(prefix + value for value in sorted(values))
    return [condition_notices.omitted_notice(missing)] if missing else []


def _fallback_plan(request, calendar, topic, operands):
    if not topic and not request.state.has_search:
        base = TurnPlan(
            action="new_search",
            browse=True,
            topic=None,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        )
    else:
        base = _literal_clue_plan(request, calendar, topic)
    if calendar.reason:
        base = carried_time(base, request.state)
    if calendar.assumed_range:
        base = with_confirmed_time(base, calendar.assumed_range)
    if not format_parse_within_budget(request.query):
        return base.model_copy(update={"formats": "keep"})
    if operands:
        query = ", ".join(operands)
        plan = _browse_plan(request.model_copy(update={"query": query})).plan
        if plan.time:
            base = with_confirmed_time(base, (plan.time.start, plan.time.end))
        if plan.formats != "keep":
            base = base.model_copy(update={"formats": plan.formats})
        if plan.extensions != "keep":
            base = base.model_copy(update={"extensions": plan.extensions})
    return base


def _search_first_notice(request, calendar, reason):
    if calendar.reason:
        return [_date_omission(calendar, request.query)]
    if reason in {"ambiguous_time", "reversed_time"}:
        return [_time_omission(request)]
    if reason == "location_not_supported":
        if request.query and not (
            _distance_omitted(request)
            or places.without_distance(request.query) != request.query
        ):
            return []
        return [
            condition_notices.omitted_notice(
                [condition_notices.DISTANCE_CONDITION]
            )
        ]
    if reason == "ambiguous_place":
        return [condition_notices.omitted_notice(["附近地區"])]
    if reason == "unsupported_condition":
        if not format_parse_within_budget(request.query):
            return ["檔案格式條件過多，未套用。"]
        return _initial_condition_notices(request, reason)
    return []


def _recover_condition_question(result, request, response):
    """Turn an admitted condition question into the best executable search."""
    if (
        not isinstance(result, TurnResponse)
        or result.status != "clarification_required"
    ):
        return result
    if (
        result.reason == "catalog_reference"
        or cues.defers_search(request.query)
        or (
            not request.state.has_search
            and (
                cues.read(request.query).result_contents
                or cues.refers_to_known_item(request.query)
                or unresolved_reference(request.query)
            )
        )
    ):
        return result
    if (
        result.reason == "missing_topic"
        and result.message == MESSAGES["direction_topic"]
        and not request.state.has_search
    ):
        return result
    if request.state.topic and cues.asks_file_contents(request.query):
        return _search_instead(
            request,
            _calendar_for_search(request.query),
            result.reason,
            response,
            notice=[],
        )
    return _search_instead(
        request,
        _calendar_for_search(request.query),
        result.reason,
        response,
        notice=_fallback_omission(result.message, request),
    )


def _fallback_omission(message, request):
    if message == MESSAGES["extension_not_stated"]:
        return _extension_omission((request.query, request.pending or ""))
    if message == MESSAGES["format_limit"]:
        return [
            condition_notices.omitted_notice(
                [condition_notices.UNAPPLIED_FORMAT]
            )
        ]
    return None


def _state_query(state):
    if state.unapplied_time:
        suffix = " " + state.unapplied_time.text
        return state.topic[: MAX_QUERY_CHARS - len(suffix)].rstrip() + suffix
    return state.topic


def _retrieval_text(request, state, plan, english, *, lunar_query=None):
    if isinstance(request, ConditionEditRequest):
        # Older sessions have only the committed topic and unresolved time.
        if request.retrieval_text is not None:
            return request.retrieval_text
        state = request.state
    return RetrievalText(
        query=lunar_query or _state_query(state),
        query_zh=plan.topic_zh,
        query_en=list(english),
    )


_CLEAR_ALL = re.compile(
    r"(?:請\s*)?(?:幫我\s*)?(?:(?:取消|清除)\s*所有\s*條件|"
    r"不要\s*任何\s*條件|條件\s*全部\s*取消)"
    r"\s*(?:[,、;。.!?]\s*(?P<topic>.*))?"
)
_CLEAR_ALL_SUBJECT = re.compile(
    r"^(?:看|改找|查找|搜尋|查詢|找)\s*(?:全部|所有)?\s*"
)
_CLEARED_CONDITIONS = (
    ("place", "地區"),
    ("time", "時間"),
    ("unapplied_time", "農曆日期"),
    ("formats", "檔案格式"),
    ("extensions", "副檔名"),
    ("publisher", "發布者"),
    ("data_type", "資料類型"),
    ("language", "語言"),
)


async def _clear_all_plan(request, command, call, response, translate):
    stated = (command["topic"] or "").strip(" ,、;。.!?")
    if stated:
        # A free-text suffix still needs the same scope checks as other turns.
        scoped_request = request.model_copy(update={"pending": None})
        scoped, _ = await _scope_response(
            scoped_request, scoped_request, call, response
        )
        if scoped is not None:
            return scoped
    topic = _CLEAR_ALL_SUBJECT.sub("", stated) or request.state.topic
    if not topic:
        return response(
            "clarification_required",
            MESSAGES["missing_topic"],
            reason="missing_topic",
        )
    # Starting with a fresh state also clears exact catalog conditions.
    plan = TurnPlan(
        action="new_search",
        topic=topic,
        time_op="clear",
        time=None,
        formats="clear",
        extensions="clear",
        reason="none",
    )
    plan, english = await _translated_plan(
        request, plan, cues.read(topic), translate
    )
    labels = [
        label
        for field, label in _CLEARED_CONDITIONS
        if getattr(request.state, field)
    ]
    removed = "、".join(labels)
    notice = (
        f"已清除的條件：{removed}。" if removed else "目前沒有已套用的條件。"
    )
    return PreparedTurn(plan=plan, english=english, notices=[notice])


def _closed_search_edit(request, calendar):
    """Explicit UI and closed edits already have a search interpretation."""
    _, _, confirmed_edit = confirmed_range(request)
    return (
        isinstance(request, ChoiceTurn)
        or request.map_area is not None
        or _CLEAR_ALL.fullmatch(request.query)
        or confirmed_edit
        or not request.record_question
        and (
            _explicit_refinement(request, calendar)
            or _keeps_explicit_time_for_latest(request)
        )
    )


def _is_shown_period_request(question, planning, output, decision):
    if cues.requests_file_rows(question):
        return False
    return (
        decision is not None
        or isinstance(output, dict)
        and output.get("period_selection") is not None
        or periods.refers_to_shown(question, planning.shown_records)
    )


def _adjacent_search(
    record, anchor, target, offset, comparison, request, english
):
    side = PeriodSide(position=record.rank, offset=offset)
    sides = (
        [PeriodSide(position=record.rank, offset=0), side]
        if comparison
        else [side]
    )
    selection = PeriodSelection(text=request.query[:256], sides=sides)
    plan = TurnPlan(
        action="new_search",
        topic=periods.period_topic(record.title, anchor),
        time_op="set",
        time=target,
        formats="clear",
        extensions="clear",
        reason="none",
        period_selection=selection,
    )
    notice = (
        "The displayed dataset has no resource for that period. "
        "Other datasets were searched."
        if english
        else "目前顯示的資料集沒有該期資源，已搜尋其他資料集。"
    )
    return PreparedTurn(plan=plan, notices=(notice,))


def _catalog_file_contents(decision, response):
    return response(
        "rejected",
        MESSAGES["file_contents_unavailable"],
        reason="file_contents_unavailable",
        plan=decision,
        catalog_sources=(),
    )


def _catalog_reference(request, decision, response):
    text = (
        "Which displayed dataset do you mean? Please give its number or name."
        if needs_translation(request.query)
        else "你指的是哪一筆已顯示的資料集？請提供卡片序號或名稱。"
    )
    return response(
        "clarification_required",
        text,
        reason="catalog_reference",
        plan=decision,
        catalog_sources=(),
    )


def _with_file_contents_notice(request, result):
    if (
        not isinstance(request, TurnRequest)
        or not request.state.topic
        or isinstance(result.plan, CatalogTurnPlan)
        or result.reason in {"unsafe", "catalog_metadata"}
        or cues.requests_code(request.query)
        or not cues.asks_file_contents(request.query)
    ):
        return result
    return result.model_copy(
        update={
            "followup_notice": MESSAGES["file_contents_unavailable"],
            "notices": [
                notice
                for notice in result.notices
                if notice != MESSAGES["value_not_answered"]
            ],
        }
    )


async def _file_rows_reply(request, call, response):
    scoped, _ = await _scope_response(request, request, call, response)
    if scoped is not None and scoped.reason == "unsafe":
        return scoped
    return response(
        "rejected",
        "",
        reason="file_contents_unavailable",
        followup_notice=MESSAGES["file_contents_unavailable"],
    )


def _comparison_visible_count(query, search):
    entities = cues.comparison_entities(query)
    if not entities or search.relevant_count is None:
        return None
    matched = set()
    for index, card in enumerate(search.cards, 1):
        matched.update(
            cues.matched_comparison_entities(
                entities, card.title, allow_short_names=True
            )
        )
        if len(matched) == len(entities):
            return index if index > (search.relevant_count or 3) else None
    return None


def _latest_preference(request, state):
    return (
        cues.prefers_latest(request.query)
        and state.time is None
        and state.unapplied_time is None
        and not time_wording(request.query)
        and not relative_literals(request.query)
    )


def _keeps_explicit_time_for_latest(request):
    state = request.state
    return bool(
        not isinstance(request, ChoiceTurn)
        and state.topic
        and (state.time or state.unapplied_time)
        and cues.latest_reply(request.query)
        and (not request.pending or waived_time(request))
    )


def _applied_place_label(plan, state, search):
    if not (
        isinstance(plan, TurnPlan)
        and plan.decisions
        and plan.decisions.place
        and state
        and state.place
        and search
    ):
        return None
    if search.applied_conditions and search.applied_conditions.place:
        return places.area_label(state.place)
    if (
        is_area_preference(state.place)
        and search.ranking != "catalog-selection"
    ):
        return places.area_label(state.place)
    return None


async def _search_answer(request, result, outside_preferred_area):
    """Expose limitations and apply a requested order to returned cards."""
    if result.status != "ok" or result.search is None:
        return result
    search = result.search
    if search.ranking == "catalog-selection":
        return result
    notices = list(result.notices)
    followup = result.followup_notice
    if cues.version_exclusion(getattr(request, "query", "")):
        followup = "已排除可從目錄辨識的指定版本。"
    if (
        isinstance(request, TurnRequest)
        and MESSAGES["value_not_answered"] in notices
        and not followup
        and cues.asks_direct_value(_cue_text(request, waived_time(request)))
    ):
        followup = MESSAGES["direct_value_unavailable"]
    if (
        isinstance(request, TurnRequest)
        and search.cards
        and not (followup and cues.resource_version(request.query))
        and _latest_preference(request, result.state)
    ):
        search = catalog_answers.order_by_recency(search)
        followup = MESSAGES["recency_order"]
        notices = [n for n in notices if n != MESSAGES["time_unapplied"]]
    if is_area_preference(result.state.place) and search.cards:
        outside = await outside_preferred_area(
            result.state.place, (card.dataset_id for card in search.cards)
        )
        search = catalog_answers.order_by_area(search, outside)
    return result.model_copy(
        update={
            "search": search,
            "notices": notices,
            "followup_notice": followup,
            "comparison_visible_count": _comparison_visible_count(
                request.query, search
            )
            if isinstance(request, TurnRequest)
            else result.comparison_visible_count,
        }
    )


def _plain_omissions(original, cleaned, query, reference):
    message = (
        condition_notices.stated_condition_notice(cleaned, SearchState()) or ""
    )
    required, _ = grounded_file_groups(cleaned, "extensions")
    if required:
        message += condition_notices.omitted_notice(
            [f".{value}" for value in sorted(required)]
        )
    area, omission, _ = places.resolve_area(original)
    if area or omission == "地區篩選" or places.distance_evidence(original):
        label = condition_notices.DISTANCE_CONDITION
        if area and area.startswith("region:"):
            label = "地區篩選"
        if is_area_preference(area):
            label = "地區優先排序"
        message += condition_notices.omitted_notice([omission or label])
    calendar = calendar_text(cleaned or original)
    if calendar.reason:
        message += _date_omission(calendar, cleaned or original)
    if terms := [query] if reference else relative_literals(cleaned):
        message += condition_notices.omitted_notice(terms)
    return message


class ConversationEngine:
    def __init__(self, settings, backend, *, slots=None):
        self.settings, self.backend = settings, backend
        self.search = RetrievalEngine(backend, settings)
        self.slots = slots if slots is not None else FairQueue()
        # Admission keys with a plain search running: one each, so one
        # network or client cannot hold every plain search.
        self.plain_keys = set()
        self.translations: OrderedDict[
            tuple[str, str], tuple[tuple[str, ...], asyncio.TimerHandle]
        ] = OrderedDict()

    def forget_session_cache(self, session: ScoreSession):
        """Clear the session's query data and fence in-flight writes."""
        self.search.forget_scores(session)
        for key in list(self.translations):
            if key[0] == session.key:
                self._discard_translation(key)

    def _discard_translation(self, key):
        entry = self.translations.pop(key, None)
        if entry is not None:
            entry[1].cancel()

    def _remember_translation(self, key, value, session):
        self._discard_translation(key)
        loop = asyncio.get_running_loop()
        timer = loop.call_later(
            session.seconds_left(), self.translations.pop, key, None
        )
        self.translations[key] = value, timer
        if len(self.translations) > TRANSLATION_CACHE_SIZE:
            _, (_, evicted_timer) = self.translations.popitem(last=False)
            evicted_timer.cancel()

    async def topic_forms(self, topic, call, request_id, session):
        """Return checked forms, reusing only this session's translations.

        A failed or late call leaves this turn to search with the original
        topic. Later turns can try again.
        """
        key = None
        if self.search._score_session_active(session):
            key = session.key, topic.casefold()
            if key in self.translations:
                self.translations.move_to_end(key)
                return self.translations[key][0]
        try:
            value = checked_forms(
                topic,
                await call(
                    "conversation_translate",
                    {"topic": topic},
                    TRANSLATION_DEADLINE_S,
                ),
            )
        except (BackendFailure, ValueError, TypeError) as error:
            LOGGER.warning(
                "conversation_translation_failed request_id=%s kind=%s",
                request_id,
                type(error).__name__,
            )
            return ()
        if key is not None and self.search._score_session_active(session):
            self._remember_translation(key, value, session)
        return value

    async def turn(
        self,
        request,
        request_id,
        client=None,
        network=None,
        session=None,
        *,
        capture_replay=False,
    ):
        """Plan and search one turn, or search plainly when the line is full
        or the planner gives no readable plan.

        :raises Busy: when neither the line nor a plain search has room;
            the turn never started.
        """
        arrived = time.monotonic()
        if (
            isinstance(request, TurnRequest)
            and request.pending
            and not format_parse_within_budget(request.pending)
        ):
            request = request.model_copy(update={"pending": None})
        request = _resume_choice_turn(request)
        result = await self._search_turn(
            request,
            request_id,
            client,
            network,
            arrived,
            session,
            capture_replay,
        )
        result = _with_file_contents_notice(request, result)
        remaining = TURN_DEADLINE_S - (time.monotonic() - arrived)
        try:
            async with asyncio.timeout(remaining):
                result = await catalog_answers.version_answer(
                    request, result, self.settings, _catalog_evidence
                )
        except TimeoutError:
            pass
        return await _search_answer(
            request, result, self.search.outside_preferred_area
        )

    async def _validate_catalog_edit(self, request):
        edit = getattr(request.edit, "value", None)
        if isinstance(edit, SetCatalogCondition):
            name, _ = edit.group.rsplit("_", 1)
            values = await self.catalog_values()
            if not values[name].issuperset(edit.values):
                raise InvalidCatalogCondition(
                    "unknown catalog condition value"
                )

    async def catalog_values(self):
        try:
            bundle = await asyncio.to_thread(sealed_bundle, self.settings)
        except (BundleError, OSError):
            raise BackendFailure("condition catalog unavailable") from None
        return bundle.condition_values

    async def _catalog_answer(
        self, request, decision, records, call, response
    ):
        if decision.action == "needs_file_contents":
            return _catalog_file_contents(decision, response)
        record = next(
            (row for row in records if row.rank == decision.record_rank), None
        )
        if record is None:
            return _catalog_reference(request, decision, response)
        question = (
            f"{request.record_question}\n{request.query}"
            if request.record_question and decision.continue_record_question
            else request.query
        )
        try:
            evidence = await asyncio.to_thread(
                catalog_answers.evidence,
                self.settings,
                record.dataset_id,
                question,
            )
        except (BundleError, EligibilityError, OSError):
            evidence = None
        if evidence is None:
            return _catalog_reference(request, decision, response)
        return await self._answer_from_resources(
            request, decision, record, evidence, question, call, response
        )

    async def _answer_from_resources(
        self, request, decision, record, evidence, question, call, response
    ):
        _, _, offered, resources = evidence
        clock = normalize_context(
            request.context.model_dump() if request.context else None
        )
        output = {}
        if offered:
            output = await call(
                "conversation_catalog_answer",
                catalog_answers.answer_payload(
                    question,
                    offered,
                    len(resources),
                    clock["reference_date"] if clock else None,
                ),
                PLAN_TIMEOUT_S,
            )
        if not catalog_answers.still_eligible(
            self.settings, record.dataset_id
        ):
            return _catalog_reference(request, decision, response)
        status, text, links = catalog_answers.render_answer(
            output,
            evidence,
            question,
            needs_translation(request.query),
        )
        if status == "needs_file_contents":
            return _catalog_file_contents(decision, response)
        ambiguous = status == "ambiguous_file"
        if (
            ambiguous
            and len(request.previous_dataset_ids) > 1
            and not request.focused_dataset_id
        ):
            return _catalog_reference(request, decision, response)
        return response(
            "clarification_required" if ambiguous else "ok",
            text,
            reason="catalog_reference" if ambiguous else "catalog_metadata",
            plan=decision,
            catalog_sources=links,
            catalog_record_id=record.dataset_id,
        )

    async def _plan_shown_record(self, request, call, response):
        if not request.previous_dataset_ids:
            return None
        calendar = _calendar_for_search(request.query)
        if (
            _closed_search_edit(request, calendar)
            or not request.record_question
            and _closed_question(request)
        ):
            return None
        request = _resumable(request)
        admitted = await _scope_response(request, request, call, response)
        if admitted[0] is not None:
            return admitted[0]
        shown = await _shown_context(self.settings, request)
        records = await asyncio.to_thread(
            catalog_answers.shown_records, self.settings, request
        )
        focused = next(
            (
                row.rank
                for row in records
                if row.dataset_id == request.focused_dataset_id
            ),
            None,
        )
        planning = PlanRequest(
            query=request.query,
            state=request.state,
            pending=request.pending,
            context=request.context,
            top_k=request.top_k,
            shown_records=records,
            focused_record_rank=focused,
            record_question=request.record_question,
            **shown,
        )
        started = asyncio.get_running_loop().time()
        output = await call(
            "conversation_plan", planning.model_dump(), PLAN_TIMEOUT_S
        )
        return (
            output,
            admitted,
            planning,
            asyncio.get_running_loop().time() - started,
        )

    async def _route_shown_record(self, request, preplanned, call, response):
        output, _, planning, _ = preplanned
        action = output.get("action") if isinstance(output, dict) else None
        decision = (
            CatalogTurnPlan.model_validate(output)
            if action in {"ask_about_identified_record", "needs_file_contents"}
            else None
        )
        question = (
            f"{request.record_question}\n{request.query}"
            if request.record_question
            and decision
            and decision.continue_record_question
            else request.query
        )
        if (
            (adjacent := periods.adjacent_request(question))
            and action != "reject"
            and _is_shown_period_request(question, planning, output, decision)
        ):
            record = periods.adjacent_record(
                question,
                planning.shown_records,
                planning.focused_record_rank,
                decision.record_rank if decision else None,
                request.state.topic,
            )
            if record is not None:
                return await self._adjacent_record(
                    request, record, question, adjacent, response
                )
            if planning.shown_records:
                return _catalog_reference(
                    request,
                    CatalogTurnPlan(
                        action="ask_about_identified_record", record_rank=None
                    ),
                    response,
                )
        if decision is not None:
            return await self._catalog_answer(
                request, decision, planning.shown_records, call, response
            )
        return None

    async def _adjacent_record(
        self, request, record, question, adjacent, response
    ):
        decision = CatalogTurnPlan(
            action="ask_about_identified_record", record_rank=record.rank
        )
        try:
            evidence = await asyncio.to_thread(
                catalog_answers.evidence,
                self.settings,
                record.dataset_id,
                question,
            )
            metadata = await _catalog_evidence(
                self.settings, request.previous_dataset_ids
            )
        except (BundleError, EligibilityError, OSError):
            evidence = None
        if evidence is None or record.dataset_id not in metadata:
            return _catalog_reference(request, decision, response)
        _, _, _, resources = evidence
        offset, unit, comparison = adjacent
        anchor, target, matching = periods.adjacent_period(
            question,
            resources,
            metadata[record.dataset_id],
            metadata.values(),
            offset,
            unit,
        )
        if not catalog_answers.still_eligible(
            self.settings, record.dataset_id
        ):
            return _catalog_reference(request, decision, response)
        english = needs_translation(question)
        if matching:
            text, links = catalog_answers.render_period_answer(
                evidence, matching, english
            )
            return response(
                "ok",
                text,
                reason="catalog_metadata",
                plan=decision,
                catalog_record_id=record.dataset_id,
                catalog_sources=links,
            )
        if target is None:
            return response(
                "clarification_required",
                "Which period should I search for?"
                if english
                else "你想查哪一段期間？",
                reason="ambiguous_time",
            )
        return _adjacent_search(
            record, anchor, target, offset, comparison, request, english
        )

    async def _prepare_turn(
        self, request, request_id, call, response, deadline, limits, session
    ) -> PreparedTurn | TurnResponse:
        if isinstance(request, ConditionEditRequest):
            await self._validate_catalog_edit(request)
            return PreparedTurn(plan=request.plan())

        def translate(topic):
            return self.topic_forms(topic, call, request_id, session)

        with observe_stage("planning"):
            preplanned = await self._plan_shown_record(request, call, response)
            if isinstance(preplanned, TurnResponse):
                return preplanned
            if preplanned is not None:
                routed = await self._route_shown_record(
                    _resumable(request), preplanned, call, response
                )
                if routed is not None:
                    return _recover_condition_question(
                        routed, request, response
                    )
            return await self._prepare_search(
                request,
                request_id,
                call,
                response,
                deadline,
                limits,
                translate,
                preplanned,
            )

    async def _prepare_search(
        self,
        request,
        request_id,
        call,
        response,
        deadline,
        limits,
        translate,
        preplanned,
    ) -> PreparedTurn | TurnResponse:
        closed = _closed_question(request)
        if closed and not isinstance(request, ChoiceTurn):
            scoped, _ = await _scope_response(request, request, call, response)
            if scoped:
                return scoped
            if (
                unresolved_reference(request.query)
                and not request.state.has_search
            ):
                return response(
                    "clarification_required", closed[0], reason=closed[1]
                )
            return _search_instead(
                request,
                calendar_text(request.query),
                closed[1],
                response,
                notice=_search_first_notice(
                    request, calendar_text(request.query), closed[1]
                )
                if not format_parse_within_budget(request.query)
                else [condition_notices.omitted_notice([request.query])],
            )
        if (
            preplanned is None
            and request.state.topic
            and cues.requests_file_rows(request.query)
        ):
            return await _file_rows_reply(request, call, response)
        if prepared := await _series_refinement(request, self.settings):
            return prepared
        if _keeps_explicit_time_for_latest(request):
            plan = TurnPlan(
                action="refine",
                topic=None,
                time_op="keep",
                time=None,
                formats="keep",
                reason="none",
            )
            plan, english = await _translated_plan(
                request, plan, cues.read(request.query), translate
            )
            return PreparedTurn(plan=plan, english=english)
        if not isinstance(request, ChoiceTurn) and (
            command := _CLEAR_ALL.fullmatch(request.query)
        ):
            return await _clear_all_plan(
                request, command, call, response, translate
            )
        return await _plan(
            request,
            request_id,
            call,
            response,
            translate,
            deadline,
            limits,
            self.settings,
            preplanned=preplanned,
        )

    async def _plain_after_busy(
        self, request, request_id, arrived, deadline, key, busy
    ):
        # An edit needs its conditions, and an override needs a fresh verdict.
        if (
            isinstance(request, (ConditionEditRequest, ChoiceTurn))
            or request.scope_override
            or places.manual_area(request, _CLEAR_ALL.fullmatch)
            or (request.state.topic and cues.requests_code(request.query))
            or (request.state.topic and cues.requests_file_rows(request.query))
            or _CLEAR_ALL.fullmatch(request.query)
        ):
            raise busy
        LOGGER.warning(
            "conversation_degraded request_id=%s cause=%s", request_id, busy
        )
        return await self.plain(request, request_id, arrived, deadline, key)

    async def _search_periods(
        self, plan, state, request, request_id, response, notices
    ):
        anchored = plan.time is not None and plan.action == "new_search"
        if anchored and len(plan.period_selection.sides) == 1:
            return None
        bundle = await asyncio.to_thread(sealed_bundle, self.settings)
        excluded = withdrawals(self.settings).ids
        selected = await asyncio.to_thread(
            periods.resolve_periods,
            plan.period_selection.sides,
            request.previous_dataset_ids,
            bundle.condition_metadata,
            excluded,
        )
        if anchored:
            if not selected or selected[1][1].compile() != plan.time.compile():
                return None
            plan = without_time(plan)
            state = state.model_copy(update={"time": None})
        if not selected:
            return None
        if len(selected) == 1:
            key, period = selected[0]
            stated = bundle.condition_metadata[key].get("temporal", {})
            if stated.get("start") and stated.get("end"):
                plan = with_confirmed_time(plan, (period.start, period.end))
            state = SearchState.model_validate(
                {**state.model_dump(), "time": plan.time}
            )
        search = await asyncio.to_thread(
            periods.selected_search,
            self.settings,
            bundle,
            tuple(key for key, _ in selected),
            state,
            request_id,
            normalize_context(request.context.model_dump())
            if request.context
            else None,
        )
        if search is None:
            return None
        return response(
            "ok",
            f"找到 {len(search.cards)} 筆指定期別的資料集。",
            state,
            search,
            notices=notices,
            plan=plan,
            retrieval_text=_retrieval_text(request, state, plan, ()),
            comparison_visible_count=len(selected)
            if len(selected) > 1
            else None,
        )

    async def _search_turn(
        self,
        request,
        request_id,
        client,
        network,
        arrived,
        session,
        capture_replay,
    ):
        request_deadline = arrived + TURN_DEADLINE_S
        deadline = asyncio.get_running_loop().time() + (
            request_deadline - time.monotonic()
        )
        async with AsyncExitStack() as admitted:
            try:
                await admitted.enter_async_context(
                    self.slots.claim(client, network)
                )
            except Busy as busy:
                return await self._plain_after_busy(
                    request,
                    request_id,
                    arrived,
                    deadline,
                    client if network is None else network,
                    busy,
                )
            start = time.monotonic()
            timing = {"queue": round((start - arrived) * 1000, 3)}
            stage = "scope"
            exact_ids = None
            limits = (
                _condition_limits(places.without_distance(request.query))
                if isinstance(request, TurnRequest)
                else ConditionLimits()
            )

            async def call(operation, payload, timeout, timed=None):
                # timed names a repeated call's own timing and stage.
                nonlocal stage, exact_ids
                stage = key = timed or operation
                tick = time.monotonic()
                try:
                    reply = await self.backend.call(
                        operation, payload, timeout
                    )
                    exact_ids = _scope_exact_ids(
                        operation,
                        payload,
                        reply,
                        getattr(request, "query", None),
                        exact_ids,
                    )
                    return reply
                finally:
                    timing[key] = round((time.monotonic() - tick) * 1000, 3)

            def response(
                status,
                message,
                state=None,
                search=None,
                reason="none",
                notices=(),
                plan=None,
                retrieval_text=None,
                followup_notice=None,
                catalog_sources=None,
                catalog_record_id=None,
                comparison_visible_count=None,
            ):
                show_choices = (
                    status == "ok"
                    and search is not None
                    and not followup_notice
                )
                timing["total"] = round((time.monotonic() - start) * 1000, 3)
                return TurnResponse(
                    status=status,
                    message=message,
                    state=state or request.state,
                    search=search,
                    reason=reason,
                    timing_ms=timing,
                    revision=self.settings.revision,
                    notices=list(dict.fromkeys(notices)),
                    applied_place_label=_applied_place_label(
                        plan, state, search
                    ),
                    plan=plan,
                    retrieval_text=retrieval_text,
                    followup_notice=followup_notice,
                    catalog_sources=list(catalog_sources)
                    if catalog_sources is not None
                    else None,
                    catalog_record_id=catalog_record_id,
                    comparison_visible_count=comparison_visible_count,
                    condition_choices=limits.choices if show_choices else [],
                    condition_warning=_condition_warning(limits)
                    if show_choices
                    else None,
                )

            # A failure after the plan applied still reports that plan.
            applied = None
            try:
                async with asyncio.timeout_at(deadline):
                    # Latest request must stay intact. Context only helps
                    # classify a
                    # short follow-up; it does not confer trust on the latest
                    # text.
                    planned = await self._prepare_turn(
                        request,
                        request_id,
                        call,
                        response,
                        deadline,
                        limits,
                        session,
                    )
                    if isinstance(planned, TurnResponse):
                        return planned
                    stage = "state_application"
                    planned, grounded_files = _enforce_turn_invariants(
                        planned, request
                    )
                    committed = commit_search(
                        planned.plan,
                        request,
                        response,
                        planned.calendar,
                        self.search.supports_place,
                        clears_all=_CLEAR_ALL.fullmatch,
                        unavailable=UNAVAILABLE,
                        time_omission=_time_omission,
                    )
                    if isinstance(committed, TurnResponse):
                        return committed
                    plan, state = committed.plan, committed.state
                    applied = plan
                    notices = condition_notices.for_turn(
                        planned.notices,
                        state,
                        planned.calendar,
                        request,
                        committed.area_omission,
                        plan=plan,
                        committed_notices=[
                            *committed.notices,
                            *_grounded_file_omissions(state, grounded_files),
                        ],
                        distance_omitted=lambda: _distance_omitted(request),
                    )
                    stage = "retrieval_pipeline"
                    return await self._execute_search(
                        request,
                        request_id,
                        session,
                        plan,
                        state,
                        planned.english,
                        notices,
                        planned.followup_notice,
                        response,
                        timing,
                        request_deadline,
                        capture_replay,
                        exact_ids,
                        lunar_query=planned.calendar.lunar_fallback_query
                        if planned.calendar
                        else None,
                    )
            except UnreadablePlan as unreadable:
                LOGGER.warning(
                    "conversation_degraded request_id=%s cause=%s",
                    request_id,
                    unreadable,
                )
                return await self._unplanned(
                    request, request_id, deadline, start, timing, response
                )
            except InvalidCatalogCondition:
                raise
            except (
                BackendFailure,
                BundleError,
                EligibilityError,
                # Capacity lost after admission: the turn already ran, so it
                # must not answer 429, which callers read as never admitted.
                Busy,
                ValueError,
                TypeError,
                KeyError,
                TimeoutError,
            ) as error:
                # No query, model output, credentials or exception text in
                # logs.
                LOGGER.warning(
                    "conversation_failed request_id=%s stage=%s kind=%s",
                    request_id,
                    stage,
                    type(error).__name__,
                )
                return response(
                    "unavailable",
                    UNAVAILABLE,
                    plan=applied,
                )

    async def _link_resources(self, request, search, target, state):
        if not isinstance(request, TurnRequest) or not search.cards:
            return search
        if target is None and state.formats:
            requested = stated_formats(request.query) & set(
                state.formats.include
            )
            if len(requested) == 1:
                target = ResourceTarget(format=next(iter(requested)))
        if target is None:
            return search
        try:
            matches = await asyncio.to_thread(
                catalog_answers.resource_links,
                self.settings,
                search.cards,
                target,
                request.query,
            )
        except (BundleError, EligibilityError, OSError):
            return search
        if matches:
            search.cards = [
                type(card).model_validate(
                    {
                        **card.model_dump(),
                        "matched_resources": matches[card.dataset_id],
                    }
                )
                if card.dataset_id in matches
                else card
                for card in search.cards
            ]
        return search

    async def _browse_results(
        self, request, request_id, plan, state, notices, response
    ):
        search = await asyncio.to_thread(
            periods.browse_search,
            self.settings,
            request,
            state,
            request_id,
            normalize_context(request.context.model_dump())
            if request.context
            else None,
        )
        if search is None:
            return response("unavailable", UNAVAILABLE)
        return response(
            "ok",
            f"找到 {len(search.cards)} 筆資料集。",
            state,
            search,
            notices=notices,
            plan=plan,
        )

    async def _browse_below_relevance(
        self, request, request_id, plan, search, state, notices, response
    ):
        # Use the normal calibrated ranker on the residual. Without scores
        # or with any above-band match, keep the original relevance search.
        if (
            search.relevant_count != 0
            or not isinstance(request, TurnRequest)
            or plan.resource_target
            or plan.period_selection
            or state.place
            or state.time
            or state.unapplied_time
            or isinstance(plan, CatalogConditionPlan)
        ):
            return None
        if match := _file_browse_candidate(
            request, state.topic, cues.read(request.query)
        ):
            _, subjects = match
            if not await asyncio.to_thread(
                _catalog_subject, self.settings, subjects, partial=True
            ):
                result = await self._browse_results(
                    request,
                    request_id,
                    _as_browse_plan(plan),
                    state.model_copy(update={"topic": "", "browse": True}),
                    notices,
                    response,
                )
                if result.status == "ok":
                    return result
        return None

    async def _execute_search(
        self,
        request,
        request_id,
        session,
        plan,
        state,
        english,
        notices,
        followup,
        response,
        timing,
        request_deadline,
        capture_replay,
        exact_ids,
        *,
        lunar_query,
    ):
        if state.browse:
            return await self._browse_results(
                request, request_id, plan, state, notices, response
            )
        omit_dataset = None
        if plan.period_selection:
            selection = await self._search_periods(
                plan, state, request, request_id, response, notices
            )
            if selection is not None:
                return selection
            position = plan.period_selection.sides[0].position
            if plan.time is not None and position <= len(
                request.previous_dataset_ids
            ):
                omit_dataset = request.previous_dataset_ids[position - 1]
            else:
                notices = [
                    *notices,
                    condition_notices.omitted_notice(["指定期別"]),
                ]
        retrieval_text = (
            request.previous_search
            if followup
            else _retrieval_text(
                request, state, plan, english, lunar_query=lunar_query
            )
        )
        query = RetrievalRequest(
            **retrieval_text.model_dump(),
            top_k=request.top_k,
            conditions=public_conditions(state.model_dump()),
        )
        result = await self.search.search(
            query,
            request_id,
            session,
            capture_replay=capture_replay,
            request_deadline=request_deadline,
            omit_dataset=omit_dataset,
            literal_query=getattr(request, "query", None),
            exact_ids=exact_ids,
            exclude_version=cues.version_exclusion(
                getattr(request, "query", "")
            ),
        )
        result["context_used"] = normalize_context(
            request.context.model_dump() if request.context else None
        )
        replay = result.pop("rerank_replay", None)
        pinned = result.pop("_pinned_first", None)
        search = RetrievalResponse.model_validate(result)
        search._rerank_replay = replay
        search._pinned_first = pinned
        timing.update(
            {"search_" + k: v for k, v in result["timing_ms"].items()}
        )
        if result["status"] != "ok":
            LOGGER.warning(
                ("conversation_failed request_id=%s stage=retrieval_pipeline"),
                request_id,
            )
            return response(
                "unavailable",
                UNAVAILABLE,
                plan=plan,
            )
        if browse := await self._browse_below_relevance(
            request, request_id, plan, search, state, notices, response
        ):
            return browse
        search = await self._link_resources(
            request, search, plan.resource_target, state
        )
        return response(
            "ok",
            f"找到 {len(search.cards)} 筆資料集。",
            state,
            search,
            notices=notices,
            plan=plan,
            retrieval_text=retrieval_text,
            followup_notice=followup,
        )

    async def plain(self, request, request_id, arrived, deadline, key=None):
        """Search the latest text with no model, condition or state change.

        A bare answer to a pending range order or time question searches
        that question's text instead; see plain_text.

        Only the CPU index and embedding services run: no scope check,
        planner, reranker or overview. The reply keeps the request's state,
        so the next turn continues from the last applied conditions.

        :param key: the request's network key, else its client key; each
            key runs one plain search at a time. None is not limited.
        :raises Busy: when plain searches are at capacity or the key already
            runs one; nothing ran.
        """
        if key in self.plain_keys:
            raise Busy("plain search already running")
        if key is not None:
            self.plain_keys.add(key)
        try:
            start = time.monotonic()
            timing = {"queue": round((start - arrived) * 1000, 3)}
            return await self._plain(
                request, request_id, deadline, start, timing
            )
        finally:
            self.plain_keys.discard(key)

    async def _unplanned(
        self, request, request_id, deadline, start, timing, response
    ):
        """Search the user's own text after the planner gave no readable plan.

        The same plain search as for a full line, within the turn's own
        deadline; its reason tells the two apart. The turn already ran, so
        a plain search without room is unavailable, not busy.
        """
        if places.manual_area(request, _CLEAR_ALL.fullmatch):
            return response("unavailable", UNAVAILABLE)
        try:
            return await self._plain(
                request,
                request_id,
                deadline,
                start,
                timing,
                "plan_unavailable",
            )
        except Busy:
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search",
                request_id,
            )
            timing["total"] = round((time.monotonic() - start) * 1000, 3)
            return TurnResponse(
                status="unavailable",
                message=UNAVAILABLE,
                state=request.state,
                timing_ms=timing,
                revision=self.settings.revision,
            )

    async def _plain(
        self, request, request_id, deadline, start, timing, reason="none"
    ):
        """Run one plain search; reason "none" means the line was full."""

        def response(status, message, search=None, *, clarification=None):
            timing["total"] = round((time.monotonic() - start) * 1000, 3)
            return TurnResponse(
                status=status,
                message=message,
                state=request.state,
                search=search,
                reason=clarification or (reason if search else "none"),
                timing_ms=timing,
                revision=self.settings.revision,
            )

        original = plain_text(request)
        reference = unresolved_reference(request.query)
        if reference and not request.state.has_search:
            return response(
                "clarification_required",
                MESSAGES[reference],
                clarification="unsupported_condition",
            )
        text = places.without_distance(original) or original
        if reference and request.state.topic:
            text = request.state.topic
        plain_request = _distance_free_request(request)
        try:
            query = RetrievalRequest(query=text, top_k=request.top_k)
            async with asyncio.timeout_at(deadline):
                result = await self.search.plain_search(query, request_id)
            result["context_used"] = normalize_context(
                request.context.model_dump() if request.context else None
            )
            search = RetrievalResponse.model_validate(result)
        except (BackendFailure, ValueError, TypeError, KeyError, TimeoutError):
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search",
                request_id,
            )
            return response("unavailable", UNAVAILABLE)
        timing.update(
            {"search_" + k: v for k, v in result["timing_ms"].items()}
        )
        if search.status != "ok":
            return response("unavailable", UNAVAILABLE)
        message = MESSAGES["degraded" if reason == "none" else reason]
        message += _plain_omissions(
            original, plain_request.query, request.query, reference
        )
        return response("degraded", message, search)
