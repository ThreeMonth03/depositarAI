"""One classification, one bounded state
patch, then existing retrieval/reranking.
"""

import asyncio
from collections import OrderedDict
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
import logging
import re
import time

from pydantic import Field, ValidationError

from search.catalog.errors import BundleError
from search.catalog.policy import CATALOG_FIELDS
from search.catalog.query import MAX_QUERY_CHARS
from search.eligibility import EligibilityError
from search.planning.clock import normalize_context
from search.planning.contract import checked_query
from search.planning.conditions import FORMATS, is_area_preference, is_map_area
from search.planning.predicates import (
    MAX_DAY,
    MIN_DAY,
    TEXT_FORMATS,
    date_bounds,
)

from ..shared.admission import Busy, FairQueue, ScoreSession, Slots
from ..shared.backend import BackendFailure, observe_stage
from ..shared.catalog import sealed_bundle, withdrawals
from . import catalog_answers, cues, periods, places
from .decisions import (
    ConditionDecisions,
    PeriodSelection,
    PeriodSide,
    PlaceAnchor,
    STATE_FIELD_IDS,
    check_decision,
)
from search.catalog import spatial
from .calendar import (
    calendar_text,
    civil_day_edit,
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
    half_year_qualifier,
    half_year_reply,
    invalid_era_literal,
    literal_interval,
    modified_date_scope,
    ordered_range,
    range_text,
    references_period,
    reversed_range_message,
    series_followup,
    series_title_period,
    stated_civil_periods,
    stated_coverage_dates,
    stated_date_literals,
    stated_month_ranges,
    stated_record_counts,
    stated_years,
    time_qualifier,
    time_wording,
    without_quantities,
    without_titles,
)
from .time import (
    RelativeTime,
    durations,
    fiscal_year_requires_range,
    literal_spec,
    relative_literals,
    resolve_relative,
    stated_calendar_offsets,
    stated_day_offset,
    time_only,
)
from .translation import checked_forms, needs_translation
from .contract import (
    MESSAGES,
    CatalogConditionPlan,
    CatalogTurnPlan,
    CatalogEdit,
    CatalogInclude,
    ChoiceReply,
    ClarificationOptions,
    ConditionChoice,
    ConditionEditRequest,
    FormatConflict,
    FormatCondition,
    FormatEdit,
    ExtensionCondition,
    IncludeEdit,
    InvalidCatalogCondition,
    SetCatalogCondition,
    Interval,
    OverviewResponse,
    PlanRequest,
    ResourceTarget,
    PlannerTurnPlan,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
    VersionResource,
    unresolved_reference,
    _civil_bounds,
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
    format_parse_within_budget,
    format_replacement,
    literal_format_patch,
    names_recoverable_file_format,
    omitted_file_formats,
    only_file_format,
    paired_conditions,
    resume_choice,
    restates_alternative,
    stated_format_conditions,
    stated_format_edit,
    stated_format_mode,
    stated_formats,
    ungrounded_extensions,
    ungrounded_formats,
    unsupported_format_only,
    without_file_description,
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
# One planner generation with a short prompt; well under the turn deadline.
OVERVIEW_DEADLINE_S = 30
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
DISTANCE_CONDITION = "附近或距離篩選"
UNRESOLVED_PERIOD = "未能確定的搜尋期間"
UNAPPLIED_FORMAT = "無法套用的檔案格式"
UNCONFIRMED_EXTENSION = "無法確認的副檔名"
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


def short_non_date_reply(query):
    """A format or acknowledgement cannot
    settle a pending calendar question.
    """
    return bool(
        re.fullmatch(
            r"(?:(?:只要|只看|改成|改為|改为|格式改成|格式改為)\s*)?(?:"
            + "|".join(FORMATS)
            + r")|是|對|对|好|好的|yes|ok|民國|民国|西元|公元",
            query,
            re.IGNORECASE,
        )
    )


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


def _compound_addition_question(request):
    text = request.query
    if request.pending and _AFFIRMATIVE.fullmatch(text):
        text = request.pending
    return added_time_question(text, request.state, compound_only=True)


def confirmed_range(request):
    """Return the scoped request and the accepted date bounds, if any.

    The offer is either a reversed range in order or the range covering
    the current time and an added period. The pending query with its
    reversed range in order, or that covering range as a time refinement,
    becomes this turn's query, so the scope gate reads all of it. Any
    other reply keeps the usual pending handling. Only the offered bounds
    are authorized by a bare confirmation.
    """
    if not (request.pending and _AFFIRMATIVE.fullmatch(request.query)):
        return request, None
    offer = ordered_range(request.pending) or covering_offer(request)
    if offer is None:
        return request, None
    query, bounds = offer
    return request.model_copy(update={"query": query, "pending": None}), bounds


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

    A yes to the offered range order reads the pending text with that
    order, a yes to a covering range reads the current subject, and a time
    waiver reads the pending text it answers, so none searches the
    answer's own words. Any other reply is read as written.
    """
    confirmed, bounds = confirmed_range(request)
    if bounds is not None:
        if ordered_range(request.pending) is None:
            return request.state.topic or request.query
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
    if not (request.state.topic or request.pending):
        return False
    if request.query.upper() in TEXT_FORMATS:
        return True
    if _explicit_day(request) or _pending_half_year(request):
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


def _pending_half_year(request):
    if request.state.topic and request.pending:
        return half_year_reply(request.pending, request.query)
    return None


def _ask_half_year(text):
    return f"「{text}」是指哪一年？請寫出年份。", "ambiguous_time"


def _half_year_question(request):
    text = date_edit_text(request.query)
    if not half_year_qualifier(text):
        return None
    if _unresolved_alternatives(request):
        return MESSAGES["condition_alternatives"], "unsupported_condition"
    # The website retains the first pending query until it is answered.
    if request.pending and date_edit_text(request.pending) != text:
        return _time_question(request.pending, request.state) or (
            "請先回答上一個澄清問題，或寫出完整的年份和半年度。",
            "unsupported_condition",
        )
    return _ask_half_year(text)


def _closed_question(request):
    """Clarify closed replies before admission can fall back to retrieval."""
    if not format_parse_within_budget(request.query):
        return MESSAGES["format_parse_limit"], "unsupported_condition"
    if reference := unresolved_reference(request.query):
        return MESSAGES[reference], "unsupported_condition"
    if grade := cues.school_grade(request.query):
        return f"想找{grade}的哪類資料？", "missing_topic"
    if message := invalid_era_literal(request.query):
        return message, "invalid_date"
    if not request.state.topic:
        return None
    if question := _half_year_question(request):
        return question
    calendar = civil_day_edit(request.query)
    if calendar and calendar.reason == "invalid_date":
        return "日期無效。請確認有效的年月日、月份天數與閏年。", "invalid_date"
    return None


class ChoiceTurn(TurnRequest):
    """A verified choice and its required outcome before retrieval."""

    choice: ChoiceReply = Field(exclude=True)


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


def _condition_without_subject(request):
    return not (request.state.topic or request.pending) and (
        time_only(request.query) or only_file_format(request.query)
    )


async def _scope_response(raw, request, call, response):
    """Return an admission reply and whether scope approved this query."""
    decision = None
    initial_turn = not (raw.state.topic or raw.pending)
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
        if (
            verdict["decision"] != "unsafe"
            and request.query
            and _condition_without_subject(request)
        ):
            return response(
                "clarification_required",
                MESSAGES["missing_topic"],
                reason="missing_topic",
            ), False
        decision = verdict["decision"]
        if decision == "out_of_scope":
            if raw.scope_override or (
                initial_turn and cues.catalog_use_subject(raw.query)
            ):
                decision = "search"
            elif catalogue_lookup:
                continue
        if decision != "search":
            reason = "unsafe" if decision == "unsafe" else "off_topic"
            return response("rejected", MESSAGES[reason], reason=reason), False
    if not request.query:
        return response(
            "clarification_required",
            MESSAGES["location_not_supported"],
            reason="location_not_supported",
        ), False
    if raw.state.topic and cues.requests_code(raw.query):
        return response(
            "rejected", MESSAGES["off_topic"], reason="off_topic"
        ), False
    return None, decision == "search" and not literal_refinement(raw)


def _time_question(text, state, calendar=None):
    """The time question a text leaves open, as (message, reason), or None.

    A calendar question comes from the date wording alone; a second period
    added to the current time cannot be applied, so it is asked about.
    """
    calendar = calendar or calendar_text(text)
    if calendar.reason:
        return calendar.message, calendar.reason
    if state.topic and half_year_qualifier(part := date_edit_text(text)):
        return _ask_half_year(part)
    added = added_time_question(text, state)
    return (added, "unsupported_condition") if added else None


def _condition_question(request, calendar, *, explicit_edit):
    asked = _time_question(request.query, request.state, calendar)
    if asked is not None:
        return asked
    pending = request.pending
    if _unresolved_alternatives(request):
        return MESSAGES["condition_alternatives"], "unsupported_condition"
    if (
        not explicit_edit
        and pending
        and (
            short_non_date_reply(request.query)
            or _AFFIRMATIVE.fullmatch(request.query)
        )
    ):
        # A format or acknowledgement cannot settle a pending time question.
        return _time_question(pending, request.state)
    return None


def _unresolved_alternatives(request):
    return (
        request.pending
        and cross_field_alternatives(request.pending)
        and not restates_alternative(request.query, request.pending)
    )


def _initial_topic(request):
    return (
        not (request.state.topic or request.pending)
        and not isinstance(request, ChoiceTurn)
        and not unsupported_format_only(request.query)
        and cues.searchable_clue(request.query)
    )


def _time_omission(request):
    text = without_titles(request.query)
    phrases = relative_literals(text)
    if phrases and not has_bare_recent(text):
        return _omitted_notice(phrases)
    return _omitted_notice([UNRESOLVED_PERIOD])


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
            [_omitted_notice([DISTANCE_CONDITION])]
            if _distance_omitted(request)
            else []
        )
    if _UPDATE_DATE.search(request.query):
        return [_omitted_notice(["資料最後更新日期"])]
    if "上架" in request.query or "發布" in request.query:
        return [_omitted_notice(["資料上架或發布日期"])]
    clauses = [
        text
        for text in _query_clauses(request.query)
        if (_CONDITION_CLAUSE.match(text) or compares_quantities(text))
        and not _applied_format_clause(text, plan)
        and not only_file_format(text)
    ]
    if clauses:
        return [_other_clause_notice(clauses)]
    if omitted_file_formats(request.query):
        return []
    if "格式" in request.query:
        return [_omitted_notice(["無法確認的檔案格式"])]
    if _cross_period_words(request.query):
        return [_omitted_notice([UNRESOLVED_PERIOD])]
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


def _planning_inputs(
    request, calendar, found, response, *, explicit_edit, limits, shown
):
    """Keep the guards before planning and the planner input together."""
    if found.result_contents:
        # No search can read one shown file; ask for the kind of data
        # instead of letting the planner reject the turn as a task.
        return response(
            "clarification_required",
            MESSAGES["result_contents"],
            reason="unsupported_condition",
        )
    asked = (
        None
        if limits.active
        else _condition_question(
            request, calendar, explicit_edit=explicit_edit
        )
    )
    initial = _initial_topic(request)
    if asked is not None and (
        not initial or asked[1] not in {"ambiguous_time", "ambiguous_era"}
    ):
        return response("clarification_required", asked[0], reason=asked[1])
    temporal_text = without_titles(request.query)
    relative_cues = (
        relative_literals(temporal_text) if not calendar.lunar_date else []
    )
    uncertain = has_bare_recent(temporal_text) or (
        relative_cues
        and (
            request.context is None
            or fiscal_year_requires_range(request.query)
        )
    )
    if uncertain and not initial:
        return response(
            "clarification_required",
            MESSAGES["ambiguous_time"],
            reason="ambiguous_time",
        )
    if asked or uncertain:
        notice = (
            _omitted_notice(["紀年未明的搜尋期間"])
            if asked and asked[1] == "ambiguous_era"
            else _time_omission(request)
        )
        calendar = replace(calendar, notices=(*calendar.notices, notice))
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
            plan = _with_confirmed_time(plan, (self.time.start, self.time.end))
        if self.formats:
            previous = state if plan.action == "refine" else SearchState()
            plan = plan.model_copy(
                update={"formats": choose_formats(previous, self.formats)}
            )
        return plan


def _condition_limits(query):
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


def _calendar_plan(
    request, planning_request, plan, calendar, relative_cues, response
):
    """Keep lunar grounding and exact civil correction in order."""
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
    if calendar.lunar_date and plan.time_op == "set":
        # A valid Gregorian-shaped value is still an invented
        # conversion when the source is an explicit lunar date.
        raise ValueError("cannot apply civil interval to lunar input")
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
    return plan, interval is not None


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
    if _initial_topic(planning_request):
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


def _ground_decisions(output, request, sources):
    """Strip ungrounded fields while retaining their legacy operands."""
    if (
        not isinstance(output, dict)
        or "decisions" not in output
        or output.get("action") not in ("new_search", "refine")
    ):
        return output, ()
    raw = ConditionDecisions.read(output["decisions"])
    independent = output["action"] == "new_search" or cues.switches_topic(
        sources[0], request.state.topic
    )
    subject = check_decision(
        raw.subject,
        "subject",
        sources,
        request.state,
        independent=independent,
    )
    checked = {**output}
    subject = _grounded_subject(checked, subject, request.state, independent)
    independent = independent or (
        subject is not None and subject.operation == "set"
    )
    fields = _ground_condition_fields(
        raw, request, sources, subject, independent
    )
    fields["subject"] = subject
    if not _valid_period(
        checked.get("period_selection"), fields["time"], request, sources
    ):
        checked.pop("period_selection", None)
        fields["time"] = None
    fields["place"] = _ground_place(fields["place"], request, sources[0])
    unsupported = [
        text
        for text in raw.unsupported
        if text.strip() and any(text in query for query in sources)
    ]
    missing = tuple(name for name in STATE_FIELD_IDS if fields[name] is None)
    if len(missing) == len(STATE_FIELD_IDS):
        checked.pop("decisions")
    else:
        checked["decisions"] = ConditionDecisions(
            **fields, unsupported=unsupported
        ).model_dump(exclude_none=True)
    return checked, missing


def _ground_place(place, request, query):
    if place is None:
        return None
    if place.reference == "record" and not _record_place_evidence(
        place, request
    ):
        return None
    if place.operation == "clear" and places.relative_location(query):
        return None
    return place


def _ground_condition_fields(raw, request, sources, subject, independent):
    year = _explicit_coverage_year(request)
    if year == request.state.time:
        year = None
    fields = {}
    for name in ("time", "format", "place"):
        decision = check_decision(
            getattr(raw, name),
            name,
            sources,
            request.state,
            independent=independent,
        )
        if _conflicting_keep(decision, name, subject, independent, year):
            decision = None
        fields[name] = decision
    return fields


def _conflicting_keep(decision, name, subject, independent, year):
    if decision is None or decision.operation != "keep":
        return False
    return (name == "time" and year is not None) or (
        independent and subject is not None and decision.text in subject.text
    )


def _explicit_coverage_year(request):
    query = request.query
    outside_titles = without_titles(query)
    years = stated_years(outside_titles)
    if (
        request.pending
        or len(years) != 1
        or relative_literals(outside_titles)
        or cues.before_final_time_clear(query)
    ):
        return None
    ((match, _),) = years
    if not match["year"] and date_edit_text(outside_titles) != match[0]:
        return None
    year = date_operand(query, query)
    return year if year and year.precision == ("year", "year") else None


def _grounded_subject(output, decision, previous, independent):
    if decision is None:
        return None
    if decision.operation == "keep":
        return decision if not independent and previous.topic else None
    if decision.operation != "set":
        return None
    if not output.get("topic"):
        if not cues.searchable_clue(decision.text):
            return None
        # A verified subject quotation can supply a missing legacy operand.
        output["topic"] = decision.text
    return decision


def _valid_period(selection, decision, request, sources):
    if selection is None:
        return True
    if decision is None or decision.operation != "set":
        return False
    positions = {row.position for row in request.shown_periods}
    return any(selection["text"] in query for query in sources) and all(
        side["position"] in positions for side in selection["sides"]
    )


_DECISION_OPERANDS = {
    "subject": ("topic", "topic_zh"),
    "time": (
        "time_op",
        "time",
        "lunar_time",
        "relative_time",
        "time_clear_text",
        "period_selection",
    ),
    "format": ("formats", "extensions"),
    "place": (),
}


def _repair_decisions(first, retried, missing):
    if not isinstance(retried, dict) or retried.get("action") != first.get(
        "action"
    ):
        return first
    decisions = {**first.get("decisions", {})}
    repaired = {**first}
    for name in missing:
        if decision := retried.get("decisions", {}).get(name):
            decisions[name] = decision
            for operand in _DECISION_OPERANDS[name]:
                repaired.pop(operand, None)
                if operand in retried:
                    repaired[operand] = retried[operand]
    if decisions:
        repaired["decisions"] = decisions
    return repaired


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
    output, missing = _ground_decisions(output, planning_request, sources)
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
    retried, _ = _ground_decisions(retried, planning_request, sources)
    if payload["retry_after"] == DECISION_RETRY:
        repaired = _repair_decisions(output, retried, missing)
        return _ground_decisions(repaired, planning_request, sources)[0], []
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
            notices.append(_omitted_notice(values) + MESSAGES[key])
    return notices


def without_time(plan):
    """The same search plan with every time condition removed."""
    return TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "time_op": "clear",
            "time": None,
            "lunar_time": None,
            "relative_time": None,
        }
    )


def _with_confirmed_time(plan, bounds):
    return TurnPlan.model_validate(
        {
            **without_time(plan).model_dump(),
            "time_op": "set",
            "time": dict(zip(("start", "end"), bounds)),
        }
    )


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
        return _replace_plan_topic(plan, topic)
    except ValidationError:
        return plan


def _replace_plan_topic(plan, topic, *, topic_zh=None):
    return TurnPlan.model_validate(
        {**plan.model_dump(), "topic": topic, "topic_zh": topic_zh}
    )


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
            plan = _replace_plan_topic(plan, topic)
        except ValidationError:
            pass
    missing = cues.missing_research_subjects(subjects, plan.topic)
    return plan, [_omitted_notice(missing)] if missing else []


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
        request, _replace_plan_topic(plan, topic, topic_zh=topic_zh), found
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
            return _carried_time(plan, request.state)
    return plan


def _keep_decided_operands(original, legacy):
    """Let a legacy subject repair change only undecided operands."""
    if not original.decisions:
        return legacy
    fields = (
        name
        for field in ("time", "format")
        if getattr(original.decisions, field)
        for name in _DECISION_OPERANDS[field]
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
    plan = _catalogue_plan(request, TurnPlan.model_validate(output))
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
    if plan.action == "refine" and not request.state.topic:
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
    ) or _closed_replacement_period(request.query, calendar)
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
    return ", ".join(
        clause
        for clause in _query_clauses(query)
        if not (
            only_file_format(clause)
            or unsupported_format_only(clause)
            or _CONDITION_CLAUSE.match(clause)
            or re.match(r"^(?:[時时]間|期間|time\b|coverage\b)", clause, re.I)
            and stated_civil_periods(clause)
        )
        and cues.searchable_clue(clause)
        and not cues.asks_file_contents(clause)
    )


def _restates_committed_conditions(request):
    query = without_titles(request.query)
    current = request.state
    if time_wording(query):
        if not current.time or not (current.time.start and current.time.end):
            return False
        bounds = (
            date_bounds(current.time.start)[0],
            date_bounds(current.time.end)[1],
        )
        return stated_civil_periods(query) == {bounds}
    named = stated_format_conditions(query)
    return bool(current.formats and named) and named <= {
        *current.formats.include,
        *current.formats.exclude,
    }


def _checked_model_clear(plan, request, waived, response):
    if isinstance(plan, TurnResponse):
        return plan
    if (
        plan.time_op == "clear"
        and not waived
        and not cues.grounds_time_clear(request.query, plan.time_clear_text)
    ):
        if (
            _initial_topic(request)
            or carries_time(request.query)
            or (
                plan.action == "refine"
                and _restates_committed_conditions(request)
            )
        ):
            return plan.model_copy(
                update={"time_op": "keep", "time_clear_text": None}
            )
        return response(
            "clarification_required",
            MESSAGES["time_clear_not_stated"],
            reason="unsupported_condition",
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


def _year_span(interval):
    return (
        int(interval.start[:4]) if interval.start else 1,
        int(interval.end[:4]) if interval.end else 9999,
    )


def _applied_state(plan, request, response, calendar=None):
    if isinstance(request, ChoiceTurn):
        if (plan.topic or request.state.topic) != request.choice.topic:
            return _choice_question(response)
    try:
        state = plan.apply(request.state)
    except FormatConflict:
        return response(
            "clarification_required",
            MESSAGES["format_conflict"],
            reason="unsupported_condition",
            plan=plan,
        )
    if isinstance(request, ChoiceTurn) and not _matches_choice(request, state):
        return _choice_question(response)
    if (
        calendar is not None
        and not (plan.decisions and plan.decisions.time)
        and (question := _date_commit_question(request, state, calendar))
    ):
        if _initial_topic(request):
            return _apply_first_turn_time(plan, request, calendar)
        return response(
            "clarification_required", question, reason="ambiguous_time"
        )
    return plan, state, []


def _apply_first_turn_time(plan, request, calendar):
    """Commit grounded coverage if there is one usable reading."""
    if interval := _closed_replacement_period(request.query, calendar):
        candidate = _with_confirmed_time(plan, (interval.start, interval.end))
        state = candidate.apply(request.state)
        if not _date_commit_question(request, state, calendar):
            return candidate, state, []
    plan = without_time(plan)
    return plan, plan.apply(request.state), [_time_omission(request)]


def _single_closed_year(time, low, high):
    if not (time and time.start and time.end):
        return False
    return (low, high) == date_bounds(time.start[:4])[:2]


def _effective_date_bounds(time):
    return (
        date_bounds(time.start)[0] if time and time.start else MIN_DAY,
        date_bounds(time.end)[1] if time and time.end else MAX_DAY,
    )


def _narrows_to_closed_period(previous, candidate, bounds):
    if previous is None or not (
        candidate and candidate.start and candidate.end
    ):
        return False
    first, last = _effective_date_bounds(previous)
    low, high = bounds
    return first <= low <= high <= last and bounds != (first, last)


_KEPT_CONDITION = re.compile(
    r"(?:年份|格式|[a-z]{2,8})\s*"
    r"(?:不(?:用|必)?(?:更)?[改變变動动]|[別别][改動动])",
    re.I,
)


def _negated_exclusivity(query):
    # A negated instruction about a file or note cannot broaden a date.
    return any(
        references_period(clause)
        and re.search(r"[不非別别勿沒没未無无]", clause)
        and re.search(r"[只僅仅限光]|唯一", clause)
        for clause in list(_split_clauses(without_quantities(query)))[::2]
        if not _KEPT_CONDITION.fullmatch(clause.strip())
    )


def _literal_dates_covered(dates, low, high, modified, request, text):
    if not dates:
        return True
    half = _pending_half_year(request)
    if half and (low, high) == (
        date_bounds(half[0])[0],
        date_bounds(half[1])[1],
    ):
        return True
    periods = {
        stated_day_offset(start, text[match.end() :]) or (start, end)
        if start == end
        else (start, end)
        for match, (start, end) in dates
    }
    if not modified and len(periods) == 1:
        ((start, end),) = periods
        if start != low and end != high:
            return False
    return all(low <= start <= end <= high for start, end in periods)


def _date_commit_question(request, state, calendar):
    """Check literal coverage against the actual candidate retrieval bounds."""
    query = calendar.condition_text or places.without_distance(request.query)
    if state.time is None and cues.before_final_time_clear(query) is not None:
        return None
    if calendar.lunar_date and state.unapplied_time:
        return None
    text = without_titles(english_month_text(query)[0])
    if calendar.edit_range:
        text = " 到 ".join(calendar.edit_range)
    dates = tuple(stated_date_literals(text))
    modified = not calendar.edit_range and modified_date_scope(
        text, [match for match, _ in dates]
    )
    time = state.time
    low, high = _effective_date_bounds(time)
    named = "、".join(dict.fromkeys(match[0] for match, _ in dates))
    if (
        dates
        and not _satisfied_lower_bound(state, calendar, query)
        and (
            not time
            or not _literal_dates_covered(
                dates,
                low,
                high,
                modified or relative_literals(text),
                request,
                text,
            )
        )
    ):
        return f"「{named}」應如何納入搜尋期間？請確認日期或提供起訖。"
    if modified and _single_closed_year(time, low, high):
        named = named or f"{time.start[:4]} 年"
        return f"「{named}」應涵蓋哪一段期間？請提供起訖年份。"
    if _narrows_to_closed_period(
        request.state.time, time, (low, high)
    ) and _negated_exclusivity(query):
        named = named or range_text(time.start, time.end)
        return f"「{named}」應涵蓋哪一段期間？請提供起訖日期。"
    return None


def _choice_question(response):
    return response(
        "clarification_required",
        MESSAGES["option_reference"],
        reason="unsupported_condition",
    )


def _matches_choice(request, state):
    choice = request.choice
    expected = request.state if choice.refine else SearchState()
    included = state.formats.include if state.formats else []
    excluded = state.formats.exclude if state.formats else []
    return (
        state.topic == choice.topic
        and included == ([choice.format] if choice.format else [])
        and excluded == (expected.formats.exclude if expected.formats else [])
        and state.time == expected.time
        and state.unapplied_time == expected.unapplied_time
        and state.extensions == expected.extensions
    )


def _stated_condition_notice(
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
    return _omitted_notice(values) if values else None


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


def _omitted_notice(values):
    return f"未套用的條件：{'、'.join(values)}。"


def _satisfied_lower_bound(state, calendar, query):
    lower = exclusion_lower_bound(calendar)
    if lower and (
        cues.before_final_time_clear(query) is not None
        or (state.time and state.time.start and state.time.start[:4] >= lower)
    ):
        return lower
    return None


def _distance_omitted(request):
    if places.distance_evidence(request.query):
        return True
    if not isinstance(request, TurnRequest) or not request.pending:
        return False
    resumed, _ = confirmed_range(_resumable(request))
    return places.distance_evidence(_cue_text(resumed, waived_time(resumed)))


def _manual_area(request):
    if request.map_area:
        return request.map_area
    if is_map_area(request.state.place) and not _CLEAR_ALL.fullmatch(
        request.query
    ):
        return request.state.place
    return None


_ASK_FOR_PLACE = "你想找哪個地點附近的資料？請提供地名。"


def _turn_area(request):
    if request.state.topic and (update := places.area_update(request.query)):
        return update[1], None, ()
    return places.resolve_area(
        request.query,
        request.pending,
        anchor=_prior_anchor(request.state),
        topic=request.state.topic,
    )


def _missing_place_anchor(request):
    if _manual_area(request) or not places.relative_location(request.query):
        return False
    area, _, choices = _turn_area(request)
    return not (area or choices)


def _area_state(request, state, response, supported):
    if isinstance(request, ConditionEditRequest):
        return request.apply_area(state), None
    if area := _manual_area(request):
        if not supported:
            return response("unavailable", UNAVAILABLE)
        return _place_result(state, area, None), None
    if not supported:
        return state, None
    if is_map_area(state.place):
        return _place_result(state, None, None), None
    area, omitted, choices = _turn_area(request)
    if choices:
        names = "、".join(spatial.area_name(code) for code in choices)
        return response(
            "clarification_required",
            f"請問你指的是哪個地區？{names}。",
            reason="ambiguous_place",
        )
    if area or omitted or cues.place_replacement(request.query):
        state = _place_result(state, area, None)
    return state, omitted


def _prior_anchor(state):
    stored = state.place_anchor
    return places.supported_anchor(stored.key if stored else state.place)


def _place_result(state, area, anchor):
    return SearchState.model_validate(
        {**state.model_dump(), "place": area, "place_anchor": anchor}
    )


def _decided_place(plan, request, state, response, supported):
    decision = plan.decisions.place
    previous = request.state
    prior = _prior_anchor(previous)
    saved = previous.place_anchor
    if saved is None and prior:
        saved = PlaceAnchor(key=prior, source="committed_area")
    if _keeps_condition(plan, decision):
        if not supported and previous.place:
            return _place_result(state, None, saved), decision.text
        return _place_result(state, previous.place, saved), None
    if decision.operation in {"clear", "keep"}:
        return _place_result(state, None, None), None
    outcome = _set_decided_place(
        decision, state, saved, plan.place_evidence, response, supported
    )
    if isinstance(outcome, TurnResponse) or decision.operation != "relax":
        return outcome
    candidate, omission = outcome
    if places.area_includes(candidate.place, previous.place) and not omission:
        return outcome
    return _place_result(state, previous.place, saved), decision.text


def _set_decided_place(decision, state, saved, record, response, supported):
    area, choices = None, ()
    if decision.reference == "previous" and saved:
        area = saved.key
        if area.startswith(("prefer:", "county:")) and decision.role == "area":
            area = "near:" + area.split(":", 1)[1]
    elif decision.reference == "record" and record:
        area = record.key
    elif decision.reference == "named":
        area, choices = places.named_area(decision.text or "", decision.role)
    if (
        choices
        or decision.reference == "unresolved"
        or (not area and decision.reference in {"previous", "record"})
    ):
        names = "、".join(spatial.area_name(code) for code in choices)
        return response(
            "clarification_required",
            f"請問你指的是哪個地區？{names}。" if names else _ASK_FOR_PLACE,
            reason="ambiguous_place",
        )
    anchor = (saved if decision.reference == "previous" else record) or (
        PlaceAnchor(key=area, source="turn") if area else None
    )
    applied = (
        _applied_area(area, decision.role) if supported and area else None
    )
    omitted = (
        decision.text if not applied and decision.role == "area" else None
    )
    return _place_result(state, applied, anchor), omitted


def _applied_area(area, role):
    if role == "anchor":
        return None
    if role == "preference":
        kind, value = area.split(":", 1)
        return (
            f"prefer:{value}" if kind in {"county", "near", "prefer"} else None
        )
    return area


def _committed_search(plan, request, response, calendar, supports_place):
    committed = _applied_state(plan, request, response, calendar)
    if isinstance(committed, TurnResponse):
        return committed
    plan, state, notices = committed
    if plan.decisions and plan.decisions.place and not request.map_area:
        area_state = _decided_place(
            plan, request, state, response, supports_place
        )
    else:
        area_state = _area_state(request, state, response, supports_place)
    if isinstance(area_state, TurnResponse):
        return area_state
    state, area_omission = area_state
    return plan, state, notices, area_omission


def _turn_notices(
    cue_notices, state, calendar, request, area_omission=None, *, plan=None
):
    """Report the omissions from the decisions that ran."""
    decisions = plan.decisions if plan else None
    if decisions:
        notices = _decision_notices(plan, state, request.state, area_omission)
        if decisions.time and decisions.format and decisions.place:
            return notices
        cue_notices = (*cue_notices, *notices)
    notices = list(cue_notices)
    query = places.without_distance(request.query)
    if not (decisions and decisions.place):
        _legacy_place_notices(notices, state, request, area_omission)
    if not (decisions and decisions.time):
        notices.extend(_legacy_time_notices(state, calendar))
    if calendar is None:
        return notices
    query = calendar.condition_text or query
    notices = list(dict.fromkeys(notices))
    if not (decisions and decisions.format):
        notices = _named_format_notices(notices, query)
    if len(notices) > 4:
        notices[3:] = ["".join(notices[3:])]
    return _add_stated_notices(
        notices, state, calendar, query, decisions=decisions
    )


def _legacy_place_notices(notices, state, request, omission):
    if omission and omission != DISTANCE_CONDITION:
        notices.append(_omitted_notice([omission]))
    elif not state.place and _distance_omitted(request):
        notices.append(_omitted_notice([DISTANCE_CONDITION]))
    if state.place:
        label = places.area_label(state.place)
        notices.insert(0, f"已套用地區：{label}。")


def _legacy_time_notices(state, calendar):
    if state.unapplied_time:
        return [MESSAGES["lunar_time_unapplied"]]
    return calendar.notices if calendar else ()


def _decision_notices(plan, state, previous, area_omission):
    decisions = plan.decisions
    missing = list(decisions.unsupported)
    if (
        decisions.time
        and not plan.period_selection
        and decisions.time.operation in {"set", "relax"}
        and (
            not state.time
            or decisions.time.operation == "relax"
            and state.time == previous.time
        )
    ):
        missing.append(decisions.time.text)
    if decisions.format and decisions.format.operation in {"set", "relax"}:
        missing.extend(_unapplied_file_decision(plan, state, previous))
    if decisions.place and area_omission:
        missing.append(area_omission)
    notices = []
    if (
        state.unapplied_time
        and decisions.time
        and decisions.time.text in missing
    ):
        missing.remove(decisions.time.text)
        notices.append(MESSAGES["lunar_time_unapplied"])
    labels = list(dict.fromkeys(value for value in missing if value))
    if labels:
        notices.append(_omitted_notice(labels))
    return notices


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
        _omitted_notice([value])
        for value in (
            UNAPPLIED_FORMAT,
            UNCONFIRMED_EXTENSION,
            "無法確認的檔案格式",
        )
    }
    labels = {"GPKG": "GeoPackage (GPKG)", "GEOTIFF": "GeoTIFF"}
    return [
        _omitted_notice([labels.get(name, name) for name in omitted])
        + "這些格式目前無法篩選。",
        *(notice for notice in notices if notice not in vague),
    ]


_SHORT_YEAR_END = re.compile(r"\s*[–—－~-]\s*\d{2}(?![\d-])")
_PERIOD_JOIN = re.compile(
    r"\s*(?:至|到|和|[與与及、]|[–—－~-]|and|to|through)\s*", re.I
)


def _cross_period_words(query):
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
    lower = _satisfied_lower_bound(state, calendar, query)
    other = _other_clause_notice(clauses) if clauses else ""
    periods = (
        _cross_period_words(query)
        if state.time is None and not (decisions and decisions.time)
        else []
    )
    span_years = set()
    if periods:
        generic = _omitted_notice([UNRESOLVED_PERIOD])
        notices = [notice for notice in notices if notice != generic]
        for period, years in periods:
            other += _omitted_notice([period]) + "請在資料集頁面確認各期資料。"
            span_years.update(years)
    omitted = (
        _stated_condition_notice(
            query,
            state,
            lower,
            clauses,
            span_years=span_years,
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


_COMPLEX_REPLACEMENT_TIME = re.compile(
    r"不|取消|清除|排除|以前|之[前後后]|以[後后]|"
    r"\b(?:not|before|after|except|excluding|remove|clear)\b",
    re.I,
)


def _closed_replacement_period(query, calendar, *, ignore_rolling=False):
    if calendar.exact:
        return Interval(start=calendar.exact, end=calendar.exact)
    if calendar.english_range:
        return Interval(
            start=calendar.english_range[0], end=calendar.english_range[1]
        )
    text = without_titles(query)
    if (
        calendar.lunar_date
        or _COMPLEX_REPLACEMENT_TIME.search(text)
        or (not ignore_rolling and relative_literals(text))
    ):
        return None
    periods = stated_civil_periods(text)
    if len(periods) == 1 and (
        len(stated_years(text)) == 2 or stated_month_ranges(text)
    ):
        return _civil_bounds(*periods.pop())
    return None


def _initial_explicit_range(request, calendar):
    """Prefer one explicit range when a first turn also asks for recency."""
    if calendar.reason or not _initial_topic(request):
        return None
    text = without_titles(request.query)
    rolling = durations(text)
    if (rolling or has_bare_recent(text)) and relative_literals(
        text
    ) == rolling:
        return _closed_replacement_period(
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
        if interval := _closed_replacement_period(query, calendar):
            return edit, interval
    return None, None


def _explicit_refinement(request, calendar):
    """Use closed edit wording once a search topic has been committed."""
    if not request.state.topic:
        return None
    day = _explicit_day(request)
    bounds = (
        (day, day)
        if day
        else _pending_half_year(request) or calendar.edit_range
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


def _followup_calendar(request, calendar):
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


async def _series_refinement(request, settings, response):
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
        return response(
            "clarification_required", calendar.message, reason=calendar.reason
        )
    period = (calendar.exact, calendar.exact)
    formats = choose_formats(request.state, [fmt.upper()]) if fmt else "keep"
    return (
        TurnPlan(
            action="refine",
            topic=None,
            topic_zh=request.previous_search.query_zh,
            time_op="set",
            time=Interval(start=period[0], end=period[1]),
            formats=formats,
            reason="none",
        ),
        request.previous_search.query_en,
        replace(calendar, edit_range=period, condition_text=calendar.query),
        (),
        None,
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
    if bounds := confirmed or _pending_half_year(request):
        return _with_confirmed_time(plan, bounds), []
    planning_request, calendar, relative_cues = inputs
    if interval := _initial_explicit_range(request, calendar):
        plan = _with_confirmed_time(plan, (interval.start, interval.end))
        return plan, [_time_omission(request)]
    if carries_time(request.query):
        return _carried_time(plan, request.state), []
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
        and _ungrounded_time(plan.time, request)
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
    plan, civil = adapted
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
    return plan, notices


def _carried_time(plan, previous):
    patch = {
        "time_op": "keep",
        "time": None,
        "relative_time": None,
        "lunar_time": None,
    }
    if plan.action == "new_search":
        if previous.time:
            patch.update(time_op="set", time=previous.time)
        elif previous.unapplied_time:
            patch.update(time_op="lunar", lunar_time=previous.unapplied_time)
    return plan.model_copy(update=patch)


def _format_sources(original, planning_request, answered):
    """Reuse the original wording when a server time question was answered."""
    if original.pending and (
        answered or planning_request.pending != original.pending
    ):
        return original.query, original.pending
    return (original.query,)


def _ground_named_formats(plan, request, sources):
    omitted = omitted_file_formats(sources[0])
    written = stated_format_edit(sources[0], include_standard=bool(omitted))
    if (
        not written
        and not names_recoverable_file_format(sources[0])
        and not omitted
    ):
        return plan
    current = plan.formats
    wrong = ungrounded_formats(plan, request.state, sources)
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
        patch["place_evidence"] = _record_place_evidence(
            place, planning_request
        )
    return plan.model_copy(update=patch)


def _record_place_evidence(decision, request):
    for place in request.shown_places:
        if place.position == decision.position:
            return PlaceAnchor(key=place.key, source="record")
    return None


def _keeps_condition(plan, decision):
    return decision.operation == "keep" and (
        plan.action == "refine" or decision.source == "turn"
    )


def _checked_decision_time(
    plan, request, inputs, confirmed, response, notices
):
    decision = plan.decisions.time
    if plan.period_selection is not None:
        return without_time(plan), notices
    if _keeps_condition(plan, decision):
        return _carried_time(plan, request.state), notices
    if decision.operation in {"keep", "clear"}:
        return without_time(plan), notices
    if plan.time and plan.time.role != "coverage":
        return without_time(plan), notices
    sources = (request.query, inputs[0].query)
    if operand := _decided_date(sources, decision.text or ""):
        candidate = _with_confirmed_time(plan, (operand.start, operand.end))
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
        return _carried_time(plan, previous)
    return candidate


def _time_relaxes(plan, previous):
    if plan.time is None or previous.time is None:
        return True
    low, high = plan.time.compile()
    old_low, old_high = previous.time.compile()
    return low <= old_low <= old_high <= high


def _decision_format(plan, request):
    decision = plan.decisions.format
    if _keeps_condition(plan, decision) and plan.action == "refine":
        patch = {"formats": "keep", "extensions": "keep"}
    elif _keeps_condition(plan, decision):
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
        formats = _checked_formats(plan, request, format_sources, response)
    if isinstance(formats, TurnResponse):
        return formats
    plan, notices = formats
    if limits.time:
        return limits.apply(plan, request.state), notices
    if confirmed is None and plan.time_op == "keep":
        if year := _explicit_coverage_year(inputs[0]):
            return _with_confirmed_time(plan, (year.start, year.end)), notices
    if plan.decisions and plan.decisions.time:
        return _checked_decision_time(
            plan, request, inputs, confirmed, response, notices
        )
    return _checked_legacy_time(
        plan, request, inputs, confirmed, response, limits, notices
    )


def _checked_legacy_time(
    plan, request, inputs, confirmed, response, limits, notices
):
    if inputs[1].reason == "ambiguous_era" and _initial_topic(request):
        return without_time(plan), notices
    checked = _check_time(plan, request, inputs, confirmed, response)
    if isinstance(checked, TurnResponse):
        if limits.active:
            return without_time(plan), notices
        if _initial_topic(request) and checked.reason in OPTIONAL_CONDITIONS:
            return without_time(plan), [*notices, _time_omission(request)]
        return checked
    plan, time_notices = checked
    return plan, notices + time_notices


def _checked_formats(plan, request, sources, response):
    plan = _ground_named_formats(plan, request, sources)
    if ungrounded_formats(plan, request.state, sources):
        key = "format_not_stated"
    else:
        edited = checked_file_groups(plan, request.state, sources, "formats")
        if checked := checked_format_edit(edited, request.state, sources):
            return stated_format_mode(checked, sources), []
        key = "format_limit"
    if _initial_topic(request):
        return plan.model_copy(update={"formats": "keep"}), [
            _omitted_notice([UNAPPLIED_FORMAT])
        ]
    return response(
        "clarification_required", MESSAGES[key], reason="unsupported_condition"
    )


def _check_extensions(plan, request, sources, response):
    values = (*sources, request.pending or "")
    if ungrounded_extensions(plan, request.state, values):
        plan = discard_mistaken_format_extensions(plan, values)
        if ungrounded_extensions(plan, request.state, values):
            if _initial_topic(request):
                cleared = plan.model_copy(update={"extensions": "keep"})
                return cleared, [_omitted_notice([UNCONFIRMED_EXTENSION])]
            return response(
                "clarification_required",
                MESSAGES["extension_not_stated"],
                reason="unsupported_condition",
                plan=plan,
            )
    return checked_file_groups(plan, request.state, sources, "extensions"), []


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
    return search, english, None, (), None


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
    return repeat, (), None, (), MESSAGES[key]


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
        return _carried_time(plan, request.state)
    return plan


def _clue_fallback(reply, request, calendar, scope_search):
    if (
        not scope_search
        or not isinstance(reply, TurnResponse)
        or reply.plan is None
        or reply.plan.action != "clarify"
    ):
        return reply, []
    if reply.plan.reason in OPTIONAL_CONDITIONS and _initial_topic(request):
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
    query = request.query
    if cues.searchable_clue(query) and not cues.condition_switch_target(query):
        return _literal_clue_plan(request, calendar, query), [reply.message]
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
    return ", ".join(subjects) or query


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
    interval = _closed_replacement_period(request.query, calendar)
    stated = stated_format_edit(request.query, include_standard=True)
    formats = (
        FormatEdit(include=IncludeEdit(**stated), exclude="keep")
        if stated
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
        low, high = _effective_date_bounds(previous)
        if _single_closed_year(previous, low, high):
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


def _other_clause_notice(clauses):
    text = ", ".join(clauses)
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return _omitted_notice([f"「{excerpt}」"]) + "目前無法依此篩選，未套用。"


def _unsupported_reply(output, request, response):
    key = (
        "update_date_unsupported"
        if _UPDATE_DATE.search(request.query)
        else "unsupported_condition"
    )
    return response(
        "clarification_required",
        MESSAGES[key],
        reason="unsupported_condition",
        plan=TurnPlan.model_validate(output),
    )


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


def _partial_condition_fallback(output, request, scope_search, response):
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
    if not other:
        return _unsupported_reply(output, request, response)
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
    return plan, english, calendar, [_other_clause_notice(other)], None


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
        return _replace_plan_topic(plan, topic)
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
    plan = _cue_plan(request, plan, found, response)
    if isinstance(plan, TurnResponse):
        return plan
    extensions = (
        (plan, [])
        if plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation in {"keep", "clear"}
        else _check_extensions(plan, request, sources, response)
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
    plan, request, raw, original, planning_request, waived, response
):
    if isinstance(plan, TurnResponse):
        return plan
    if not (plan.decisions and plan.decisions.subject):
        legacy = _keep_nearby_refinement(plan, request, raw)
        plan = _keep_decided_operands(plan, legacy)
    plan = _apply_grounded_subject_and_place(plan, planning_request)
    if not (plan.decisions and plan.decisions.time):
        plan = _checked_model_clear(plan, original, waived, response)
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
):
    """Plan while borrowing the turn's timed call, reply factory, topic
    translator and deadline.

    :raises UnreadablePlan: when the planner gave no readable plan twice.
    """
    raw_original = _resumable(request)
    # A yes takes the offered order before any gate reads the turn.
    raw, confirmed = confirmed_range(raw_original)
    request = _distance_free_request(raw)
    topic_query, language = cues.dataset_language(request.query)
    request = request.model_copy(update={"query": topic_query})
    original = _distance_free_request(raw_original)
    calendar = calendar_text(request.query or raw.query)
    if calendar.reason == "reversed_time":
        # Only digits from the user's own dates; no model reads the turn.
        return response(
            "clarification_required", calendar.message, reason=calendar.reason
        )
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
            else await _scope_response(raw, request, call, response)
        )
        if scoped is not None:
            return scoped
        calendar = _followup_calendar(request, calendar)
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
        response,
        explicit_edit=plan is not None,
        limits=limits,
        shown=shown,
    )
    if isinstance(inputs, TurnResponse):
        return inputs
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
            output, request, scope_search, response
        ):
            return partial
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
            plan, request, raw, original, inputs[0], waived, response
        )
    sources = _format_sources(
        original, inputs[0], answered=confirmed is not None or waived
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
        return grounded
    plan, english, notices = grounded
    return (
        _with_dataset_language(plan, language),
        english,
        calendar,
        notices + _cue_notices(found, waived),
        None,
    )


def _state_query(state):
    if state.unapplied_time:
        suffix = " " + state.unapplied_time.text
        return state.topic[: MAX_QUERY_CHARS - len(suffix)].rstrip() + suffix
    return state.topic


def _retrieval_text(request, state, plan, english):
    if isinstance(request, ConditionEditRequest):
        # Older sessions have only the committed topic and unresolved time.
        if request.retrieval_text is not None:
            return request.retrieval_text
        state = request.state
    return RetrievalText(
        query=_state_query(state),
        query_zh=plan.topic_zh,
        query_en=list(english),
    )


def _plain_question(request):
    if _condition_without_subject(request):
        return MESSAGES["missing_topic"], "missing_topic"
    if _unresolved_alternatives(request):
        return MESSAGES["condition_alternatives"], "unsupported_condition"
    if message := _compound_addition_question(request):
        return message, "unsupported_condition"
    calendar = calendar_text(request.query)
    if calendar.reason:
        return calendar.message, calendar.reason
    if message := _date_commit_question(request, SearchState(), calendar):
        return message, "ambiguous_time"
    if fiscal_year_requires_range(request.query):
        if not calendar.lunar_date:
            return MESSAGES["ambiguous_time"], "ambiguous_time"
    return None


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
    return plan, english, None, [notice], None


def _closed_search_edit(request):
    """Explicit UI and closed edits already have a search interpretation."""
    return (
        isinstance(request, ChoiceTurn)
        or request.map_area is not None
        or _CLEAR_ALL.fullmatch(request.query)
        or not request.record_question
        and (
            _explicit_refinement(request, calendar_text(request.query))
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
    return plan, (), None, (notice,), None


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


def _date_rank(card):
    coverage = card.temporal_coverage
    updated = card.metadata_modified[:10]
    for text in (coverage.end, coverage.start, updated):
        if text:
            try:
                return date_bounds(text)[1]
            except ValueError:
                continue
    return 0


def _order_by_recency(search):
    """Keep the relevance prefix and sort both bands stably by date."""
    count = search.relevant_count
    split = len(search.cards) if count is None else count
    first = range(split)
    rest = range(split, len(search.cards))

    def date_rank(index):
        card = search.cards[index]
        return (
            card.dataset_id == search._pinned_first,
            card.condition_parts.get("place") != "unknown",
            _date_rank(card),
        )

    order = sorted(first, key=date_rank, reverse=True) + sorted(
        rest, key=date_rank, reverse=True
    )
    return _reorder_cards(search, order)


def _reorder_cards(search, order):
    cards = [
        search.cards[index].model_copy(update={"rank": rank})
        for rank, index in enumerate(order, 1)
    ]
    scores = search.rerank_scores
    count = search.relevant_count
    # The response can describe relevance only as a prefix of the cards.
    if count is not None and any(source >= count for source in order[:count]):
        count = scores = None
    return search.model_copy(
        update={
            "cards": cards,
            "relevant_count": count,
            "rerank_scores": None
            if scores is None
            else [scores[i] for i in order],
        }
    )


def _order_by_area(search, outside):
    pinned = getattr(search, "_pinned_first", None)
    count = search.relevant_count
    order = sorted(
        range(len(search.cards)),
        key=lambda index: (
            pinned is not None and search.cards[index].dataset_id != pinned,
            pinned is not None and count is not None and index >= count,
            search.cards[index].dataset_id in outside,
        ),
    )
    return _reorder_cards(search, order)


def _latest_preference(request, state):
    return (
        cues.prefers_latest(request.query)
        and state.time is None
        and state.unapplied_time is None
        and not time_wording(request.query)
        and not relative_literals(request.query)
    )


def _resource_month(text, request):
    try:
        if text in relative_literals(text):
            mode, unit, value = literal_spec(text)
            spec = RelativeTime(
                kind="relative", mode=mode, unit=unit, value=value, text=text
            )
            context = request.context.model_dump() if request.context else None
            return resolve_relative(spec, context, text)["start"][:7]
        return calendar_text(text).exact
    except ValueError:
        return None


def _known_version_dataset(request, result, operand):
    search = result.search
    if request.previous_search and cues.resource_version_followup(
        request.query
    ):
        if len(request.previous_dataset_ids) != 1:
            return None
        identifier = request.previous_dataset_ids[0]
        if any(card.dataset_id == identifier for card in search.cards):
            return identifier
        return None
    if operand == "latest" and search.relevant_count == 1:
        return search.cards[0].dataset_id
    return None


def _pick_version(versions, request, state, month):
    explicit = stated_formats(request.query)
    group = state.formats
    allowed = explicit or (set(group.include) if group else set())
    excluded = set(group.exclude) if group else set()
    matches = {
        (day, fmt, name, url)
        for day, fmt, name, url in versions
        if fmt
        and (not allowed or fmt in allowed)
        and fmt not in excluded
        and (month is None or day.isoformat()[:7] == month)
    }
    if len({entry[1] for entry in matches}) != 1:
        return None
    newest = max(entry[0] for entry in matches)
    newest_matches = [entry for entry in matches if entry[0] == newest]
    if len(newest_matches) != 1:
        return None
    day, _, name, url = newest_matches[0]
    return VersionResource(name=name, date=day.isoformat(), url=url)


async def _version_answer(request, result, settings):
    if not isinstance(request, TurnRequest) or result.status != "ok":
        return result
    operand = cues.resource_version(request.query)
    if not operand or not (
        identifier := _known_version_dataset(request, result, operand)
    ):
        return result
    month = None if operand == "latest" else _resource_month(operand, request)
    if operand != "latest" and not month:
        return result
    metadata = await _catalog_evidence(settings, [identifier])
    versions = metadata.get(identifier, {}).get("dated_versions", ())
    version = _pick_version(versions, request, result.state, month)
    notice = "目錄未能確認符合條件的檔案版本。"
    if version:
        available = await asyncio.to_thread(
            catalog_answers.version_file_available,
            settings,
            identifier,
            version.url,
        )
        if available:
            notice = "已找到符合條件的檔案版本。"
        else:
            if available is False:
                notice = catalog_answers.unlinked_version_notice(version)
            version = None
    return result.model_copy(
        update={"version_resource": version, "followup_notice": notice}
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
        search = _order_by_recency(search)
        followup = MESSAGES["recency_order"]
        notices = [n for n in notices if n != MESSAGES["time_unapplied"]]
    if is_area_preference(result.state.place) and search.cards:
        outside = await outside_preferred_area(
            result.state.place, (card.dataset_id for card in search.cards)
        )
        search = _order_by_area(search, outside)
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
        question = (
            None
            if isinstance(request, ConditionEditRequest)
            or request.record_question
            and unresolved_reference(request.query) == "option_reference"
            else _closed_question(request)
        )
        if question:
            message, reason = question
            result = TurnResponse(
                status="clarification_required",
                message=message,
                state=request.state,
                reason=reason,
                timing_ms={
                    "total": round((time.monotonic() - arrived) * 1000, 3)
                },
                revision=self.settings.revision,
            )
        else:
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
                result = await _version_answer(request, result, self.settings)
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
        if not request.previous_dataset_ids or _closed_search_edit(request):
            return None
        request = _resumable(request)
        admitted = await _scope_response(request, request, call, response)
        if admitted[0] is not None:
            return admitted[0]
        shown = await _shown_context(self.settings, request)
        if (
            self.search.supports_place
            and not shown.get("shown_places")
            and _missing_place_anchor(request)
        ):
            return response(
                "clarification_required",
                _ASK_FOR_PLACE,
                reason="ambiguous_place",
            )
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
    ):
        if isinstance(request, ConditionEditRequest):
            await self._validate_catalog_edit(request)
            return request.plan(), (), None, (), None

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
                    return routed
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
    ):
        if (
            preplanned is None
            and self.search.supports_place
            and _missing_place_anchor(request)
        ):
            scoped, _ = await _scope_response(request, request, call, response)
            return scoped or response(
                "clarification_required",
                _ASK_FOR_PLACE,
                reason="ambiguous_place",
            )
        if self.search.supports_place and places.invalid_coordinate_radius(
            request.query
        ):
            return response(
                "clarification_required",
                f"請指定至少 1 公尺的半徑，搜尋上限為 "
                f"{spatial.MAX_RADIUS_KM} 公里。",
                reason="invalid_radius",
            )
        if (
            preplanned is None
            and request.state.topic
            and cues.requests_file_rows(request.query)
        ):
            return await _file_rows_reply(request, call, response)
        if prepared := await _series_refinement(
            request, self.settings, response
        ):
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
            return plan, english, None, (), None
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
            or _manual_area(request)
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
            return response(
                "clarification_required",
                "要查哪一筆的哪一期？請提供資料集或期間。",
                reason="ambiguous_time",
            )
        if len(selected) == 1:
            key, period = selected[0]
            stated = bundle.condition_metadata[key].get("temporal", {})
            if stated.get("start") and stated.get("end"):
                plan = _with_confirmed_time(plan, (period.start, period.end))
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
            if anchored:
                return None
            return response(
                "clarification_required",
                "指定的期別無法與目前的篩選同時套用。要調整哪一項？",
                reason="unsupported_condition",
            )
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
                    notices=list(notices),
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
                    plan, english, calendar, cue_notices, followup = planned
                    stage = "state_application"
                    committed = _committed_search(
                        plan,
                        request,
                        response,
                        calendar,
                        self.search.supports_place,
                    )
                    if isinstance(committed, TurnResponse):
                        return committed
                    plan, state, state_notices, area_omission = committed
                    applied = plan
                    notices = _turn_notices(
                        [*cue_notices, *state_notices],
                        state,
                        calendar,
                        request,
                        area_omission,
                        plan=plan,
                    )
                    stage = "retrieval_pipeline"
                    return await self._execute_search(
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
    ):
        omit_dataset = None
        if plan.period_selection:
            selection = await self._search_periods(
                plan, state, request, request_id, response, notices
            )
            if selection is not None:
                return selection
            position = plan.period_selection.sides[0].position
            omit_dataset = request.previous_dataset_ids[position - 1]
        retrieval_text = (
            request.previous_search
            if followup
            else _retrieval_text(request, state, plan, english)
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
        if isinstance(request, ChoiceTurn):
            return _choice_question(response)
        if _manual_area(request):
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
        text = places.without_distance(original)
        plain_request = _distance_free_request(request)
        if question := plain_request.query and _plain_question(plain_request):
            return response(
                "clarification_required",
                question[0],
                clarification=question[1],
            )
        if not text:
            return response(
                "clarification_required",
                MESSAGES["location_not_supported"],
                clarification="location_not_supported",
            )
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
        if omitted := _stated_condition_notice(
            plain_request.query, SearchState()
        ):
            message += omitted
        area, omission, _ = places.resolve_area(original)
        if (
            area
            or omission == "地區篩選"
            or places.distance_evidence(original)
        ):
            label = DISTANCE_CONDITION
            if area and area.startswith("region:"):
                label = "地區篩選"
            if is_area_preference(area):
                label = "地區優先排序"
            message += _omitted_notice([omission or label])
        return response("degraded", message, search)


class OverviewEngine:
    """Run one bounded overview without holding a turn's admission slot."""

    def __init__(self, settings, backend, *, slots=None):
        self.settings, self.backend = settings, backend
        self.slots = slots if slots is not None else Slots(1)

    async def overview(self, request, request_id):
        async with self.slots.claim():
            start = time.monotonic()
            try:
                value = await self.backend.call(
                    "conversation_overview",
                    request.model_dump(),
                    OVERVIEW_DEADLINE_S,
                )
                return OverviewResponse(
                    status=value["status"],
                    sentences=value["sentences"],
                    revision=self.settings.revision,
                    timing_ms={
                        **value.get("timing_ms", {}),
                        "overview_model": value["model_ms"],
                        "total": round((time.monotonic() - start) * 1000, 3),
                    },
                )
            except (BackendFailure, KeyError, TypeError, ValueError) as error:
                # Model output and adapter diagnostics stay private.
                LOGGER.warning(
                    "overview_failed request_id=%s kind=%s",
                    request_id,
                    type(error).__name__,
                )
                return OverviewResponse(
                    status="unavailable",
                    sentences=[],
                    revision=self.settings.revision,
                    timing_ms={
                        "total": round((time.monotonic() - start) * 1000, 3)
                    },
                )
