"""One classification, one bounded state
patch, then existing retrieval/reranking.
"""

import asyncio
import logging
import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from functools import cached_property

from pydantic import ValidationError

from search.catalog.errors import BundleError, UnsafeQuery
from search.catalog.policy import CATALOG_FIELDS
from search.catalog.query import MAX_QUERY_CHARS, normalize_query
from search.eligibility import EligibilityError
from search.planning.clock import normalize_context
from search.planning.conditions import FORMATS, is_area_preference
from search.planning.predicates import (
    date_bounds,
)

from ..retrieval.engine import RetrievalEngine
from ..retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from ..shared.admission import Busy, FairQueue, ScoreSession
from ..shared.backend import BackendFailure, observe_stage
from ..shared.catalog import sealed_bundle, withdrawals
from ..shared.stages import Action, ConditionOutcome
from . import (
    catalog_answers,
    cues,
    extract,
    periods,
    places,
    propose,
)
from . import notices as condition_notices
from .calendar import (
    CalendarText,
    calendar_text,
    calendar_turn_cache,
    closed_date_range,
    closed_range_edit,
    compares_quantities,
    corrected_pending,
    corrected_range_notice,
    covering_range,
    date_edit_text,
    period_touches,
    range_text,
    reversed_range_message,
    series_followup,
    series_title_period,
    stated_civil_periods,
    time_wording,
    uncertain_date_text,
    without_titles,
)
from .check import ConditionResult
from .check import action as action_check
from .check import evidence as decision_evidence
from .check import files as files_check
from .check import language as language_check
from .check import place as place_check
from .check import time as time_check
from .commit import (
    ChoiceTurn,
    CommittedSearch,
    PreparedTurn,
    carried_time,
    clear_all_notice,
    closed_replacement_period,
    commit_search,
    finish_search,
    initial_topic,
    plain_search,
    record_commit,
    record_search_commit,
    replace_plan_topic,
    with_confirmed_time,
    without_time,
)
from .contract import (
    MESSAGES,
    UNAVAILABLE,
    CatalogTurnPlan,
    ClarificationOptions,
    ConditionChoice,
    ConditionEditRequest,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    Interval,
    InvalidCatalogCondition,
    PlannerTurnPlan,
    PlanRequest,
    SearchState,
    SetCatalogCondition,
    TurnPlan,
    TurnRequest,
    TurnResponse,
    _civil_bounds,
    _group_commands,
    _split_clauses,
    apply_format_edit,
    choose_formats,
    clears_files,
    cross_field_alternatives,
    file_format_filter,
    format_parse_within_budget,
    literal_format_patch,
    names_extension,
    omitted_file_formats,
    only_file_format,
    paired_conditions,
    request_extension_operand,
    resume_choice,
    stated_format_edit,
    stated_formats,
    unresolved_reference,
    without_file_description,
)
from .execute import shown_record
from .execute.search import execute_search
from .execute.search import state_query as _state_query
from .extract import read_planning_value as _read_value
from .notice_codes import NoticeText, coded
from .time import (
    relative_literals,
    time_only,
)
from .translation import checked_forms, needs_translation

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
TOPIC_RETRY = "planner_incomplete_topic"
INITIAL_CONDITION_RETRY = "planner_initial_condition"
DECISION_RETRY = "planner_condition_evidence"
OPTIONAL_CONDITIONS = {
    "ambiguous_time",
    "unsupported_condition",
    "location_not_supported",
}
# Kept back from a retry, so the plain search after it fits the deadline.
PLAIN_RESERVE_S = 10
# A retry with less time than this cannot finish; search plainly instead.
MIN_RETRY_S = 5


@dataclass(frozen=True)
class PlanningInputs:
    request: PlanRequest
    calendar: CalendarText
    evidence: extract.TextEvidence

    @cached_property
    def planner_text(self) -> extract.TextEvidence:
        return extract.read_text(self.request)


class UnreadablePlan(Exception):
    """The planner gave no readable plan, also when asked again."""

    def __init__(self, reason, *, typed=False):
        super().__init__(reason)
        self.typed = typed


# A clause adding a date or range to the current time.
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
    added, standalone = extract.period_addition(query)
    if (
        added is None
        or (compound_only and standalone)
        or period_touches(state.time, added)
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
    added = (
        extract.added_period(request.pending) if request.state.time else None
    )
    if added is not None and period_touches(request.state.time, added):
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
    pending = extract.calendar_for_search(request.pending)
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
        and (
            extract.has_bare_recent(pending)
            or relative_literals(pending)
            or reason
        )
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
    if not extract.literal_refinement(request):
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


def _browse_plan(request, filters):
    previous = request.state
    base = previous if previous.has_search else SearchState()
    file_clauses, extensions, intervals, notices = [], ([], []), [], []
    place_words = []
    for clause in filters:
        if clause.area or clause.area_list:
            continue
        if clause.ambiguous_area:
            place_words.append(clause.text)
        elif calendar := _read_value(clause.date):
            period = _read_value(clause.period)
            if period is not None:
                intervals.append((clause.date_text, period, calendar.notices))
            else:
                notices.append(_date_omission(calendar, clause.date_text))
        elif clause.extension:
            values, negated = clause.extension
            extensions[int(negated)].extend(values)
        else:
            file_clauses.append(clause.text)
    interval = intervals[0][1] if len(intervals) == 1 else None
    if interval:
        notices.extend(intervals[0][2])
    elif intervals:
        notices.append(
            condition_notices.omitted_notice(
                [text for text, _, _ in intervals]
            )
        )
    topic = (
        extract.join_fallback_topic(place_words, separator=" ") or None
        if not previous.topic
        else None
    )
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
        plan, omitted = files_check.browse_formats(
            ",".join(file_clauses), base, plan
        )
        notices.extend(omitted)
    checked = files_check.literal_extension_edits(
        plan, base, (clause.text for clause in filters if clause.extension)
    ) or files_check.browse_extensions(plan, *extensions)
    notices.extend(_extension_notices(checked))
    return PreparedTurn(plan=checked.plan, notices=notices)


def _browse_extensions(plan, includes, excludes):
    checked = files_check.browse_extensions(plan, includes, excludes)
    return checked.plan, _extension_notices(checked)


def _extension_notices(checked):
    if checked.omitted_clauses:
        return [condition_notices.other_clause_notice(checked.omitted_clauses)]
    if checked.unconfirmed:
        return _unconfirmed_extension_notices()
    if checked.invalid_values:
        values = "、".join(
            f".{value.lstrip('.')}" for value in checked.invalid_values
        )
        return [condition_notices.omitted_notice([f"副檔名 {values}"])]
    return []


def _unconfirmed_extension_notices():
    return [
        condition_notices.omitted_notice(
            [condition_notices.UNCONFIRMED_EXTENSION]
        )
    ]


def _catalog_subject(settings, phrases, *, partial=False):
    """Check eligible titles, slugs and tags, or return None if unavailable."""
    try:
        bundle = sealed_bundle(settings)
        withdrawn = withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        # Without evidence, preserve the ordinary relevance path.
        return None
    return files_check.matches_catalog_subject(
        phrases, bundle, withdrawn, partial=partial
    )


async def _planner_file_browse(request, output, settings, text):
    """Return a browse candidate and whether subject verification failed."""
    if output.get("reason") != "missing_topic" and not (
        output.get("action") == "refine" and not output.get("topic")
    ):
        return None, False
    if match := files_check.browse_candidate(request, "", text, _browse_plan):
        candidate, subjects = match
        verified = await asyncio.to_thread(
            _catalog_subject, settings, subjects
        )
        if verified is False:
            PlannerTurnPlan.model_validate(output)
            return candidate, False
        return None, verified is None
    return None, False


def _closed_file_edit(query):
    return clears_files(query) or files_check.closed_suffix_edit(query)


def _closed_filter_scope(raw, request):
    if not request.query and places.distance_evidence(raw.query):
        return True
    query = date_edit_text(request.query)
    return (
        not request.state.topic
        and _read_value(extract.read_text(request).filter_only)
        or request.state.has_search
        and _closed_file_edit(query)
        or request.state.has_search
        and extract.coverage_file_clauses(
            extract.calendar_for_search(request.query)
        )
        is not None
        or (
            time_only(query)
            and (
                request.state.has_search
                or extract.calendar_for_search(query).reason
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
        with observe_stage("Check"):
            verdict = await call("scope", payload, 20)
            if (
                type(verdict) is not dict
                or set(verdict) - {"exact_ids"} != {"decision"}
                or verdict["decision"]
                not in {"search", "unsafe", "out_of_scope"}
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
    return None, decision == "search" and not extract.literal_refinement(raw)


def _time_omission(request):
    text = without_titles(request.query)
    if extract.has_bare_recent(text):
        return _time_omission_text(text)
    phrases = relative_literals(text)
    if phrases:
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
            and time_check.initial_explicit_range(
                calendar_text(request.query), extract.read_text(request)
            )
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
            if place_check.distance_omitted(
                request, None, _pending_distance_query
            )
            else []
        )
    if _UPDATE_DATE.search(request.query):
        return [condition_notices.omitted_notice(["資料最後更新日期"])]
    if "上架" in request.query or "發布" in request.query:
        return [condition_notices.omitted_notice(["資料上架或發布日期"])]
    clauses = [
        text
        for text in extract.query_clauses(request.query)
        if (extract.condition_clause(text) or compares_quantities(text))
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
    return [
        coded(
            "conditions_partially_applied",
            f"未能完整套用「{request.query}」中的篩選條件。",
            value=request.query,
        )
    ]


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


def _switches_topic(request, clauses=None):
    return (
        not isinstance(request, ChoiceTurn)
        and bool(request.state.topic or request.pending)
        and closed_range_edit(request.query, None) is None
        and (
            clauses.topic_switch is not None
            if clauses is not None
            else cues.switches_topic(request.query, request.state.topic or "")
        )
    )


def _planner_context(request, calendar, clauses):
    if _switches_topic(request, clauses):
        return {"pending": None}
    return {"pending": corrected_pending(request.pending, calendar)}


def _planning_inputs(request, calendar, text, *, limits, shown):
    """Keep the guards before planning and the planner input together."""
    dates = _read_value(text.dates)
    added = _read_value(dates.added_period)
    if (
        not limits.active
        and added
        and request.state.time
        and not period_touches(request.state.time, added)
    ):
        calendar = replace(calendar, reason="ambiguous_time")
    if (
        dates.bare_recent
        and not limits.active
        and not dates.prefers_latest
        and not dates.recent_updates
    ):
        calendar = replace(
            calendar,
            reason=calendar.reason or "ambiguous_time",
        )
    return _make_planning_inputs(request, calendar, text, shown)


def _make_planning_inputs(request, calendar, text, shown):
    clauses = _read_value(text.clauses)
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
            **_planner_context(request, calendar, clauses),
            # The scope gate read this question framed as a search; the
            # planner is told the same, outside the untrusted turn.
            "value_question": clauses.cues.value_question,
        }
    )
    return PlanningInputs(planning_request, calendar, text)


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
    if (
        limits.active
        and extract.calendar_for_search(query).reason == "reversed_time"
    ):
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
            time=bounds,
            warning=coded(
                "condition_warning",
                MESSAGES["year_exclusion"].format(year=year),
                kind="exclude_year",
                year=int(year),
            ),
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
        warning=coded(
            "condition_warning",
            MESSAGES["paired_conditions"]
            + "這次先用能套用的條件搜尋，可將原本的條件分開查詢。",
            kind="partial",
        ),
    )


def _condition_warning(limits):
    if not limits.choices:
        return limits.warning or None
    time = limits.time
    period = range_text(time.start, time.end)
    formats = " 或 ".join(limits.formats)
    alternatives = _extra_pairings(limits.choices)
    extra = (
        " 或".join(
            f" {range_text(date, date)}的 {format}"
            for date, format in alternatives
        )
        or "其他年份與格式的組合"
    )
    return coded(
        "condition_warning",
        f"{limits.warning}這次先用 {period}、{formats} 搜尋，"
        f"結果可能包含{extra}。",
        kind="paired",
        period={"start": time.start, "end": time.end},
        formats=limits.formats,
        alternatives=[
            {"date": date, "format": format} for date, format in alternatives
        ],
    )


def _extra_pairings(choices):
    if len(choices) == 2:
        first, second = choices
        if first.time.start == first.time.end and (
            second.time.start == second.time.end
        ):
            return [
                (first.time.start, second.format),
                (second.time.start, first.format),
            ]
    return []


def _planner_error(output, request_id, response):
    """Return a clarification for a recoverable planner error, or None for
    a plan; raise for other errors. Nothing of a failed plan applies."""
    code = output.get("error") if type(output) is dict else None
    if code not in {
        *propose.UNREADABLE_PLANS,
        "planner_reversed_time",
        *propose.EXTENSION_ERRORS,
    }:
        return None
    LOGGER.warning(
        "conversation_plan_failed request_id=%s code=%s", request_id, code
    )
    if code in propose.EXTENSION_ERRORS:
        # Ask, as for an unstated value, instead of failing the turn.
        return response(
            "clarification_required",
            MESSAGES[propose.EXTENSION_ERRORS[code]],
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
    if output.get("error") in propose.UNREADABLE_PLANS:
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


async def _initial_search_proposal(call, request, deadline, scope_search):
    output = await propose.first(call, request.model_dump())
    budget = deadline - asyncio.get_running_loop().time() - PLAIN_RESERVE_S
    if (
        budget < MIN_RETRY_S
        or not isinstance(output, dict)
        or output.get("clarification") != "identifying_detail"
    ):
        return output, False
    retry = await shown_record.repair_search(
        (output, (None, scope_search), request, 0, False),
        call,
        min(budget, propose.PLAN_TIMEOUT_S),
    )
    return retry[0], retry[4]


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
    repaired=False,
    scope_search=False,
):
    """Ask the planner, with at most one retry within the turn's budget.

    Retry unreadable output or a missing research subject with its error code.
    Also retry a condition clarification or missing field evidence. An
    evidence retry can repair individual fields of the first plan.
    """
    clock = asyncio.get_running_loop().time
    started = clock()
    output, repaired = (
        (initial, repaired)
        if initial is not None
        else await _initial_search_proposal(
            call, planning_request, deadline, scope_search
        )
    )
    elapsed += clock() - started
    output, missing = decision_evidence.ground_decisions(
        output, planning_request, sources
    )
    output = propose.read(output)
    budget = deadline - clock() - PLAIN_RESERVE_S
    if repaired or budget < MIN_RETRY_S:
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
    retried = await propose.retry(
        call, payload, min(propose.PLAN_TIMEOUT_S, budget), output
    )
    if retried is output:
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
    return propose.read(retried), []


def _initial_retry_result(first, retried, request):
    if not isinstance(retried, dict) or retried.get("error"):
        return first, []
    if retried.get("action") != "new_search":
        if retried.get("reason") in {"unsafe", "missing_topic"}:
            return retried, []
        return first, []
    plan = PlannerTurnPlan.model_validate(retried)
    if not (plan.browse or cues.searchable_clue(plan.topic)):
        return first, []
    return retried, _initial_condition_notices(request, first["reason"], plan)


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
        if not values:
            continue
        omitted = condition_notices.omitted_notice(values)
        text = omitted + MESSAGES[key]
        if key == "place_exclusion_unapplied":
            text = coded(
                key,
                text,
                labels=list(condition_notices.omission_labels(values)),
            )
        notices.append(text)
    return notices


def _complete_plan_topic(request, plan, clauses):
    found = clauses.cues
    # A refinement may keep the committed topic. Pending answers also have
    # their own context, so the latest words alone cannot expand their topic.
    if plan.topic is None or request.pending or found.places or found.language:
        return plan
    topic = cues.complete_topic(request.query, plan.topic)
    entities = clauses.comparison_entities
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


def _cue_plan(request, plan, clauses, response):
    """Check the topic against explicit terms, place and language cues.

    Record the edited topic in the plan so it replays to the reply's state.
    """
    if plan.browse:
        return plan
    found = clauses.cues
    current = plan.topic if plan.topic is not None else request.state.topic
    topic = place_check.without_exclusions(current, found)
    topic = language_check.without_unapplied_language(topic, found)
    topic_zh = plan.topic_zh if topic == current else None
    if plan.topic is not None:
        topic = cues.without_recency(topic, query=request.query)
        topic_zh = cues.without_recency(topic_zh or "") or None
    if topic == current and topic_zh == plan.topic_zh:
        return _complete_plan_topic(request, plan, clauses)
    if not topic:
        return response(
            "clarification_required",
            MESSAGES["missing_topic"],
            reason="missing_topic",
        )
    return _complete_plan_topic(
        request, replace_plan_topic(plan, topic, topic_zh=topic_zh), clauses
    )


def _clarification_message(plan):
    detail = plan.clarification
    if detail == "month":
        return coded(
            "clarification",
            "要查哪個月份？請提供年份和月份，或回覆「不限時間」。",
            kind="month",
        )
    if detail == "identifying_detail":
        return coded(
            "identifying_detail",
            "要找哪一筆資料？請提供名稱、來源，或其他能辨識的線索。",
        )
    if isinstance(detail, ClarificationOptions):
        options = "、".join(f"「{option}」" for option in detail.options)
        return coded(
            "clarification",
            f"要先查哪一項？請選擇{options}。",
            kind="options",
            options=detail.options,
        )
    return None


def _keep_decided_operands(original, legacy):
    """Let a legacy subject repair change only undecided operands."""
    legacy = time_check.keep_decided_time(original, legacy)
    return files_check.keep_decided_files(original, legacy)


def _model_plan(output, request, request_id, waived, response, calendar, text):
    """Validate the planner output, or return the reply it decides."""
    failed = _planner_error(output, request_id, response)
    if failed is not None:
        if failed.reason == "reversed_time" and calendar.assumed_range:
            corrected = files_check.date_and_format_search(
                request,
                _literal_clue_plan(request, calendar, None),
                calendar,
                text,
            )
            return corrected or failed
        return failed
    plan = action_check.validate_proposal(output)
    if plan.action != "reject":
        if repaired := files_check.date_and_format_search(
            request, plan, calendar, text
        ):
            return repaired
    clauses = _read_value(text.clauses)
    plan = action_check.catalogue_plan(plan, clauses)
    plan = files_check.recover_named_condition(
        plan,
        request,
        calendar,
        _read_value(text.files),
        _literal_clue_plan,
        _UPDATE_DATE.search,
    )
    if not (plan.decisions and plan.decisions.subject):
        legacy = time_check.historical_plan(
            action_check.topic_switch_plan(plan, request, text),
            request,
            text,
        )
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
    if action_check.missing_refine_topic(plan, request.state):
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


def _pending_distance_query(request):
    resumed, _, _ = confirmed_range(_resumable(request))
    return extract.cue_text(resumed, waived_time(resumed))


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


def _explicit_time_edit(dates, calendar):
    if dates.clears_time or _read_value(dates.lower_bound_before_clear):
        return "clear"
    if not calendar.reason and _read_value(dates.standalone_lower_bound):
        return "keep"
    return None


def _stated_replacement(request, calendar, files):
    if request.pending:
        return None, None
    if replacement := _read_value(files.replacement):
        return replacement, None
    if replacement := _read_value(files.mixed_replacement):
        if interval := closed_replacement_period(request.query, calendar):
            return replacement, interval
    return None, None


def _explicit_refinement(request, calendar, text):
    """Use closed edit wording once a search topic has been committed."""
    if not request.state.has_search:
        return None
    dates = _read_value(text.dates)
    day = _read_value(dates.exact_day)
    bounds = (
        (day, day)
        if day
        else _read_value(dates.pending_half_year)
        or calendar.edit_range
        or _closed_edit_bounds(request, calendar, dates)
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
    if calendar.reason == "invalid_date" and dates.time_only:
        return _literal_clue_plan(request, calendar, None)
    time_op = _explicit_time_edit(dates, calendar)
    files = _read_value(text.files)
    formats, interval = _stated_replacement(request, calendar, files)
    if not request.pending and not formats:
        formats = _read_value(text.dated_replacement)
    if (
        time_op is None
        and request.pending
        and added_time_question(request.pending, request.state)
    ):
        formats = _read_value(files.standalone_replacement)
    if (
        time_op is None
        and formats is None
        and not _closed_file_edit(request.query)
    ):
        return None
    return TurnPlan(
        action="refine",
        topic=None,
        time_op=time_op or ("set" if interval else "keep"),
        time=interval,
        formats=formats or "keep",
        reason="none",
    )


def _edit_coverage_files(plan, state, clauses):
    suffixes, formats, omitted = [], [], []
    for clause in clauses:
        if names_extension(clause) or _group_commands((clause,), "extensions"):
            suffixes.append(clause)
        elif file_format_filter(clause) or literal_format_patch(clause, state):
            formats.append(clause)
        else:
            omitted.append(clause)
    if suffixes:
        request = TurnRequest(query=", ".join(suffixes), state=state)
        checked = files_check.check_extensions(plan, request, (request.query,))
        plan = checked.plan
        omitted.extend(checked.omitted_clauses)
        if plan.extensions == "keep" and not checked.omitted_clauses:
            omitted.extend(f"副檔名 {clause}" for clause in suffixes)
    notices = []
    if formats:
        plan, notices = files_check.browse_formats(
            ", ".join(formats), state, plan
        )
    if omitted:
        notices.append(condition_notices.other_clause_notice(omitted))
    return plan, notices


def _coverage_edit_interval(bounds, previous, addition):
    if not bounds:
        return None
    if addition and previous:
        if not period_touches(previous, bounds):
            return None
        bounds = covering_range(previous, bounds)
    return Interval(start=bounds[0], end=bounds[1])


def _mixed_coverage_edit(request, calendar, edit):
    written, clauses, addition = edit
    bounds = tuple(sorted(written, key=date_bounds)) if written else None
    interval = (
        _coverage_edit_interval(bounds, request.state.time, addition)
        if not calendar.reason
        else None
    )
    if interval is None:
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
    elif (
        bounds is not None and written != bounds and not calendar.assumed_range
    ):
        notices.append(corrected_range_notice(*bounds))
    return PreparedTurn(
        plan=plan,
        english=previous.query_en if previous else (),
        calendar=replace(calendar, edit_range=bounds if interval else None),
        notices=notices,
    )


def _closed_edit_bounds(request, calendar, dates):
    if extract.coverage_file_clauses(calendar) is not None:
        return calendar.assumed_range
    if request.pending or calendar.reason or not dates.time_only:
        return None
    return calendar.assumed_range or _read_value(dates.part_year)


def _followup_calendar(request, calendar, text, *, confirmed_edit=None):
    if confirmed_edit:
        return replace(calendar, edit_range=confirmed_edit)
    if calendar.reason or request.pending:
        return calendar
    interval = _read_value(text.closed_switch)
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
        calendar = extract.calendar_for_search(text)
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


def _apply_grounded_subject_and_place(plan, planning_request):
    if isinstance(plan, TurnResponse) or not plan.decisions:
        return plan
    patch = action_check.subject_action(plan, planning_request)
    patch.update(place_check.record_anchor_patch(plan, planning_request))
    return plan.model_copy(update=patch)


def _check_plan(
    plan, request, inputs, format_sources, confirmed, response, limits
):
    if isinstance(plan, TurnResponse):
        return plan
    if limits.formats:
        return limits.apply(plan, request.state), []
    plan, unapplied = files_check.checked_formats(
        plan, request, format_sources
    )
    notices = (
        [
            condition_notices.omitted_notice(
                [condition_notices.UNAPPLIED_FORMAT]
            )
        ]
        if unapplied
        else []
    )
    extensions = files_check.coverage_extensions(
        plan, request, inputs.calendar
    )
    plan, suffix_notices = extensions.plan, _extension_notices(extensions)
    plan, time_notices = time_check.check_time(
        plan,
        request,
        inputs,
        confirmed,
        response,
        limits,
        _time_omission,
        _date_omission,
    )
    return plan, notices + suffix_notices + time_notices


def _date_omission(calendar, query):
    if calendar.excluded_range:
        label = range_text(*calendar.excluded_range)
        return condition_notices.omitted_notice([f"排除 {label}"])
    text = uncertain_date_text(query)
    if calendar.reason == "invalid_date":
        return coded(
            "invalid_date", f"日期無效，未套用「{text}」。", value=text
        )
    if calendar.reason == "ambiguous_time" and extract.has_bare_recent(query):
        return _time_omission_text(query)
    return (
        _time_omission_text(query)
        if not text
        else condition_notices.omitted_notice([text])
    )


def _time_omission_text(query):
    words = "、".join(cues.bare_recency_words(query))
    if words:
        return coded(
            "period_unapplied", f"未套用的搜尋期間：{words}。", value=words
        )
    return condition_notices.omitted_notice(
        [condition_notices.UNRESOLVED_PERIOD]
    )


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


async def _prepare_rejected_search(request, plan, found, translate, evidence):
    if plan.action == "refine":
        key = "followup_not_answered"
        if needs_translation(request.query):
            key += "_en"
        return PreparedTurn(
            plan=plan, followup_notice=MESSAGES[key], evidence=evidence
        )
    plan, english = await language_check.translated_plan(
        request, plan, found, translate
    )
    return PreparedTurn(plan=plan, english=english, evidence=evidence)


def _distance_free_request(request):
    return request.model_copy(
        update={
            "query": places.without_distance(request.query),
            "pending": places.without_distance(request.pending or "") or None,
        }
    )


def _clue_fallback(reply, request, calendar, scope_search, clauses):
    if (
        not scope_search
        or not isinstance(reply, TurnResponse)
        or reply.plan is None
        or reply.plan.action != "clarify"
        or request.state.topic
        and cues.refinement_subject(request.query)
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
    topic = clauses.open_direction
    if topic is not None:
        if topic and cues.searchable_clue(topic):
            return _literal_clue_plan(request, calendar, topic), [
                MESSAGES["direction_narrow"]
            ]
        return reply.model_copy(
            update={"message": MESSAGES["direction_topic"]}
        ), []
    if detail == "identifying_detail":
        return _identifier_clarification(reply, request, calendar, clauses)
    query = files_check.fallback_topic(request.query) or request.query
    if cues.searchable_clue(query) and not cues.condition_switch_target(query):
        return _literal_clue_plan(request, calendar, query), []
    return reply, []


def _identifier_clarification(reply, request, calendar, clauses):
    query = request.query
    if clauses.known_item or clauses.condition_switch:
        return reply, []
    topic = cues.without_recency(query)
    if not cues.searchable_clue(topic):
        return reply, []
    # A grounded subject supports a search without asking for an identifier.
    return _literal_clue_plan(request, calendar, topic), []


def _bounded_fallback_topic(topic):
    if not topic:
        return None
    topic = " ".join(unicodedata.normalize("NFKC", topic).split())
    if len(topic) > MAX_QUERY_CHARS:
        topic = extract.join_fallback_topic(extract.query_clauses(topic))
    return topic or None


def _topic_before_condition(query):
    """Keep separately stated filters out of the literal fallback topic."""
    subjects = [
        text
        for text in extract.query_clauses(query)
        if cues.searchable_clue(text) and not extract.condition_clause(text)
    ]
    return (
        files_check.fallback_topic(query)
        or extract.join_fallback_topic(subjects)
        or query
    )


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
    topic = _bounded_fallback_topic(topic)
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


def _literal_condition_edits(query, state):
    kept, other = [], []
    time_patch = ("keep", None)
    for part in list(_split_clauses(query))[::2]:
        clause = part.strip()
        if not clause:
            continue
        if edit := time_check.literal_time_patch(clause, state.time):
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


def _partial_condition_fallback(output, request, scope_search, files):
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
        and _read_value(files.recoverable_format)
        and files_check.fallback_topic(request.query)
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
        formats=files_check.replacement_patch(previous.formats, formats),
        reason="none",
    )
    if request.previous_search is not None:
        plan = language_check.with_topic_zh(
            plan, request.previous_search.query_zh
        )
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


async def _grounded_search(
    checked,
    request,
    text,
    sources,
    subjects,
    fallback_notices,
    response,
    translate,
):
    if isinstance(checked, TurnResponse):
        return checked
    plan, notices = checked
    clauses = _read_value(text.clauses)
    found = clauses.cues
    if plan.browse and (topic := clauses.titled_lookup or ", ".join(subjects)):
        plan = replace_plan_topic(plan, topic)
    if not (plan.browse or plan.decisions and plan.decisions.subject):
        plan = place_check.preserve_search_subject(request, plan, text)
    if (
        topic := files_check.topic_without_file_requirement(request, plan)
    ) and topic != plan.topic:
        plan = replace_plan_topic(plan, topic)
    plan = _cue_plan(request, plan, clauses, response)
    if isinstance(plan, TurnResponse):
        return plan
    extensions = files_check.check_extensions(plan, request, sources)
    plan, extension_notices = extensions.plan, _extension_notices(extensions)
    if (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation == "relax"
    ):
        plan = files_check.relaxed_files(plan, request.state)
    if plan.browse:
        if not plan.has_browse_filter:
            return response(
                "clarification_required",
                MESSAGES["missing_topic"],
                reason="missing_topic",
            )
        return plan, (), notices + fallback_notices + extension_notices
    plan, omitted = _complete_research_plan(plan, subjects)
    plan, english = await language_check.translated_plan(
        request, plan, found, translate
    )
    return (
        plan,
        english,
        notices + fallback_notices + extension_notices + omitted,
    )


async def _prepare_decided_plan(
    plan, request, raw, original, planning_request, waived, text, translate
):
    if isinstance(plan, TurnResponse):
        return plan
    if plan.browse and not request.state.topic:
        return _apply_grounded_subject_and_place(plan, planning_request)
    if not (plan.decisions and plan.decisions.subject):
        legacy = place_check.keep_nearby_refinement(
            plan, request, raw, _read_value(text.clauses)
        )
        plan = _keep_decided_operands(plan, legacy)
    plan = _apply_grounded_subject_and_place(plan, planning_request)
    plan = await _ground_action(plan, request, text, translate)
    if request.state.browse:
        plan = action_check.browse_followup(plan, request, text)
    if not (plan.decisions and plan.decisions.time):
        plan = time_check.checked_model_clear(
            plan, original, waived, extract.read_text(original)
        )
    return plan


async def _ground_action(plan, request, text, translate):
    clauses = _read_value(text.clauses)
    cue = _switches_topic(request, clauses)
    # The full switch cue deliberately stops at explicit continuity wording.
    if not cue and clauses.retained_switch and plan.action == "refine":
        if clauses.carries_time and plan.decisions and plan.decisions.subject:
            cue = True
        elif cues.retains_conditions(request.query):
            return plan
    grounded = action_check.ground_topic(plan, request, text, switch_cue=cue)
    if grounded.topic or not plan.topic or plan.topic == request.state.topic:
        return grounded
    residual = extract.topic_residual(text)
    english = needs_translation(plan.topic)
    if not residual or english == needs_translation(residual):
        return grounded
    forms = await translate(plan.topic)
    if english and forms:
        plan = language_check.with_topic_zh(plan, forms[0])
    return action_check.ground_topic(
        plan, request, text, switch_cue=cue, forms=forms
    )


def _switch_base(request, plan):
    """Expose only conditions explicitly carried into the new search."""
    decisions = plan.decisions
    remainder = request.query.replace(plan.topic or "", "", 1)
    kept = set()
    for decision_field, group in (
        ("time", "time"),
        ("format", "formats"),
        ("extensions", "extensions"),
    ):
        if "keep" in _switch_group_commands(
            request.query, remainder, decisions, decision_field, group
        ):
            kept.add(decision_field)
    if (
        decisions
        and decisions.place
        and decisions.place.reference == "previous"
    ):
        kept.add("place")
    if cues.retains_conditions(remainder):
        kept.update(_lexical_carries(remainder))
    if _carries_named_format(request, decisions):
        kept.add("format")
    if places.relative_location(request.query):
        kept.add("place")
    state = SearchState()
    for group in kept:
        for name in {
            **decision_evidence.STATE_FIELD_IDS,
            "format": ("formats",),
            "extensions": ("extensions",),
        }[group]:
            setattr(state, name, getattr(request.state, name))
    return request.model_copy(update={"state": state})


def _switch_group_commands(query, remainder, decisions, field, group):
    commands = _group_commands((query, remainder), group)
    decision = getattr(decisions, field, None)
    if (
        not commands
        and decision
        and decision.operation in {"keep", "set"}
        and decision.source == "turn"
        and any(
            clause.lstrip().startswith(decision.text)
            for clause in _split_clauses(extract.without_titles(query))
        )
    ):
        return _group_commands((decision.text,), group).values()
    return commands.values()


def _lexical_carries(query):
    for group, names in (
        ("time", r"日期|年[份代]|[時时]間|期[間间]"),
        ("format", r"格式"),
    ):
        if re.search(names, query):
            yield group


def _carries_named_format(request, decisions):
    decision = decisions.format if decisions else None
    current = request.state.formats
    if not current or not decision or decision.operation != "keep":
        return False
    quote = decision.text
    return (
        decision.source == "turn"
        and quote in extract.without_titles(request.query)
        and re.match(r"只(?:看|用|要)\s*原[來来本]的?\s*", quote)
        and set(current.include) == stated_formats(quote)
    )


def _check_search_request(request, plan):
    switch_topic = (
        isinstance(plan, TurnPlan)
        and isinstance(request, TurnRequest)
        and not isinstance(request, ChoiceTurn)
        and bool(request.state.topic or _switches_topic(request))
        and plan.action == "new_search"
    )
    if switch_topic:
        request = _switch_base(request, plan)
    return request, switch_topic


def _switch_commit_base(request, plan):
    base = _switch_base(request, plan)
    if places.relative_location(request.query):
        base.state.topic = request.state.topic
    return base


def _checked_commit(request, base, committed, calendar, supports_place):
    if isinstance(request, (ConditionEditRequest, ChoiceTurn)) or (
        _CLEAR_ALL.fullmatch(request.query)
    ):
        return committed, []
    request, _, _ = confirmed_range(_resumable(request))
    waived = waived_time(request)
    file_query = (
        request.query
        if only_file_format(request.query)
        else extract.cue_text(request, waived)
    )
    state = committed.state
    time, date_misses = (
        (None, [])
        if waived and committed.plan.time_op == "clear"
        else time_check.commit_coverage(
            request, committed.plan, base.time, state.time, calendar
        )
    )
    formats, format_misses = files_check.commit_file_group(
        file_query, base, committed.plan, state.formats, "formats"
    )
    extensions, suffix_misses = files_check.commit_file_group(
        file_query, base, committed.plan, state.extensions, "extensions"
    )
    (place, anchor), place_misses = place_check.commit_place(
        request, committed.plan, base, state, supports_place
    )
    state = SearchState.model_validate(
        {
            **state.model_dump(),
            "time": time,
            "unapplied_time": state.unapplied_time if time is None else None,
            "formats": formats,
            "extensions": extensions,
            "place": place,
            "place_anchor": anchor,
        }
    )
    omissions = tuple(
        ConditionResult(
            field, ConditionOutcome.DROPPED_WITH_NOTICE, tuple(labels)
        )
        for field, labels in (
            ("time", date_misses),
            ("formats", format_misses),
            ("extensions", suffix_misses),
            ("place", place_misses),
        )
        if labels
    )
    missed = list(
        dict.fromkeys(label for result in omissions for label in result.labels)
    )
    return replace(
        committed, state=state, omissions=(*committed.omissions, *omissions)
    ), missed


def _guard_coverage_edit(planned, request):
    if not isinstance(request, TurnRequest) or not request.state.has_search:
        return planned
    if planned.switch_topic or _switches_topic(request) or request.pending:
        return planned
    edit = time_check.coverage_edit_guard(request.query, request.state.time)
    if edit is None:
        return planned
    interval, clause = edit
    plan = without_time(planned.plan).model_copy(
        update={"time_op": "set" if interval else "keep", "time": interval}
    )
    notices = []
    if any(part != clause for part in extract.query_clauses(request.query)):
        date_notice = (
            _date_omission(planned.calendar, request.query)
            if planned.calendar
            else _time_omission(request)
        )
        notices = [
            notice
            for notice in planned.notices
            if notice not in {date_notice, _time_omission(request)}
        ]
    if plan.decisions and plan.decisions.time:
        plan = plan.model_copy(
            update={
                "decisions": plan.decisions.model_copy(update={"time": None})
            }
        )
    if not interval:
        notices.append(condition_notices.other_clause_notice([clause]))
    return replace(planned, plan=plan, calendar=None, notices=notices)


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


def _before_planning(request, calendar, waived, response, text):
    if not waived and (edit := _read_value(text.mixed_file_edit)) is not None:
        if isinstance(edit, extract.UnreadableClause):
            raise ValueError("unreadable mixed file clause")
        return _mixed_coverage_edit(request, calendar, edit)
    if (not request.state.topic or request.state.browse) and _read_value(
        text.filter_only
    ):
        return _browse_plan(request, _read_value(text.filters))
    if (
        not (waived or request.state.has_search or request.pending)
        and text.has_raw_time
        and stated_format_edit(request.query, include_standard=True)
    ):
        plan = _literal_clue_plan(request, calendar, None)
        if browse := files_check.date_and_format_search(
            request, plan, calendar, text
        ):
            return PreparedTurn(
                plan=language_check.with_dataset_language(
                    browse, text.language
                ),
                calendar=calendar,
            )
    if text.empty_query:
        return _search_instead(
            request, calendar, "location_not_supported", response
        )
    return None


def _result_contents(request, calendar, response, text):
    clauses = _read_value(text.clauses)
    if clauses.cues.result_contents or (
        not clauses.cues.value_question
        and not request.previous_dataset_ids
        and (clauses.file_rows or clauses.known_item and clauses.file_contents)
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
    unbounded_waiver = _unbounded_time_waiver(raw)
    waived = unbounded_waiver or waived_time(raw)
    with observe_stage("Read"):
        evidence = extract.read(raw, waiver=ANY_TIME if waived else None)
        text = evidence.text
        request = raw.model_copy(
            update={"query": text.query, "pending": text.pending}
        )
        original = _distance_free_request(raw_original)
        calendar = _read_value(text.calendar)
        extract.record_read(evidence, calendar)
        spans = (
            tuple(extract.operation_spans(raw_original.query))
            if _operation_turn(raw_original)
            else ()
        )
    scope_search = False
    if not waived:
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
            text,
            confirmed_edit=confirmed if confirmed_edit else None,
        )
    typed_output = _result_contents(
        request, calendar, response, text
    ) or await _operation_proposal(
        raw_original,
        request,
        calendar,
        text,
        preplanned,
        call,
        evidence,
        spans,
        enabled=not waived and _operation_turn(raw_original),
    )
    immediate = (
        typed_output
        if isinstance(typed_output, (PreparedTurn, TurnResponse))
        else _before_planning(request, calendar, waived, response, text)
    )
    if immediate:
        return (
            replace(immediate, evidence=evidence)
            if isinstance(immediate, PreparedTurn)
            else immediate
        )
    clauses = _read_value(text.clauses)
    found = clauses.cues
    plan = (
        _explicit_refinement(request, calendar, text)
        if unbounded_waiver or not waived
        else None
    )
    shown = await _turn_planner_context(settings, request, plan, preplanned)
    inputs = _planning_inputs(
        request,
        calendar,
        text,
        limits=limits,
        shown=shown,
    )
    calendar = inputs.calendar
    subjects = clauses.research_subjects
    retry_notices, clue_notices = [], []
    file_browse_unverified = False
    if plan is None:
        quotations = (raw_original.query,)
        if confirmed is None and not waived:
            quotations += (inputs.request.query,)
        output, retry_notices = await _planner_output(
            inputs.request,
            found,
            request_id,
            call,
            deadline,
            subjects,
            quotations,
            initial=preplanned[0] if preplanned is not None else typed_output,
            elapsed=preplanned[3] if preplanned is not None else 0,
            repaired=preplanned is not None and preplanned[4],
            scope_search=scope_search,
        )
        output = action_check.recover_retained_switch(
            output, request, scope_search, clauses
        )
        if partial := _partial_condition_fallback(
            output, request, scope_search, _read_value(text.files)
        ):
            return replace(partial, evidence=evidence)
        browse, file_browse_unverified = await _planner_file_browse(
            request, output, settings, text
        )
        if browse:
            return replace(
                browse,
                plan=language_check.with_dataset_language(
                    browse.plan, text.language
                ),
                evidence=evidence,
            )
        plan = _limit_plan(
            _model_plan(
                output, request, request_id, waived, response, calendar, text
            ),
            request,
            limits,
        )
        if override := action_check.override_rejected_search(
            plan, request, scope_search, _state_query
        ):
            return await _prepare_rejected_search(
                request, override, found, translate, evidence
            )
        plan, clue_notices = _clue_fallback(
            plan,
            request,
            calendar,
            scope_search,
            clauses,
        )
        plan = await _prepare_decided_plan(
            plan,
            request,
            raw,
            original,
            inputs.request,
            waived,
            text,
            translate,
        )
    sources = files_check.format_sources(
        original,
        inputs.request,
        confirmed is not None or waived,
        calendar,
    )
    request, switch_topic = _check_search_request(request, plan)
    with observe_stage("Check"):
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
            text,
            sources,
            subjects,
            retry_notices + clue_notices,
            response,
            translate,
        )
    if isinstance(grounded, TurnResponse):
        recovered = _recover_condition_question(
            grounded,
            request,
            response,
            text,
            file_browse_unverified=file_browse_unverified,
            language=text.language,
        )
        return (
            replace(recovered, evidence=evidence)
            if isinstance(recovered, PreparedTurn)
            else recovered
        )
    plan, english, notices = grounded
    calendar, notices = _lunar_fallback(calendar, notices, raw_original.query)
    return PreparedTurn(
        plan=language_check.with_dataset_language(plan, text.language),
        english=english,
        calendar=calendar,
        notices=notices + _cue_notices(found, waived),
        file_browse_unverified=file_browse_unverified,
        switch_topic=switch_topic,
        evidence=evidence,
    )


def _search_instead(request, calendar, reason, response, *, notice=None):
    within_budget = format_parse_within_budget(request.query)
    text = extract.read_text(request)
    if within_budget and _read_value(text.filter_only):
        return _browse_plan(request, _read_value(text.filters))
    if notice is None:
        notice = _search_first_notice(request, calendar, reason)
    state = request.state
    subjects, operands = extract.fallback_clauses(request)
    if not within_budget:
        operands = []
    if not subjects and not state.has_search:
        subjects, operands = _legacy_pending_clauses(request, operands)
    topic = extract.join_fallback_topic(subjects)
    if state.has_search:
        if not (state.browse or _switches_topic(request)):
            topic = ""
        if reason == "reversed_time" and not calendar.assumed_range:
            calendar = replace(calendar, reason="ambiguous_time")
            operands = []
        plan = _fallback_plan(request, calendar, topic or None, operands)
        previous = request.previous_search if not topic else None
        if previous is not None:
            plan = language_check.with_topic_zh(plan, previous.query_zh)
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
    subjects, previous_operands = extract.fallback_clauses(prior)
    return subjects, operands or previous_operands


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
        query = ",".join(operands)
        browse = request.model_copy(update={"query": query})
        plan = _browse_plan(
            browse, _read_value(extract.read_text(browse).filters)
        ).plan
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
            place_check.distance_omitted(
                request, None, _pending_distance_query
            )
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


def _recover_condition_question(
    result,
    request,
    response,
    text=None,
    *,
    file_browse_unverified=False,
    language=None,
):
    """Turn an admitted condition question into the best executable search."""
    text = text or extract.read_text(request)
    if not action_check.recover_condition_question(result, request, text):
        return result
    if request.state.topic and (
        topic := cues.refinement_subject(
            next(extract.query_clauses(request.query), "")
        )
    ):
        plan = _literal_clue_plan(request, _read_value(text.calendar), topic)
        return PreparedTurn(plan=plan.model_copy(update={"action": "refine"}))
    clauses = _read_value(text.clauses)
    notice = (
        []
        if request.state.topic and clauses.file_contents
        else _fallback_omission(result.message, request)
    )
    recovered = _search_instead(
        request,
        _read_value(text.calendar),
        result.reason,
        response,
        notice=notice,
    )
    if not file_browse_unverified:
        return recovered
    if isinstance(recovered, PreparedTurn):
        recovered = replace(recovered, file_browse_unverified=True)
        return language_check.with_recovered_language(recovered, language)
    if language:
        return recovered.model_copy(
            update={
                "notices": [
                    *recovered.notices,
                    language_check.language_omission(language),
                ]
            }
        )
    return recovered


def _fallback_omission(message, request):
    if message == MESSAGES["extension_not_stated"]:
        return (
            _unconfirmed_extension_notices()
            if any(
                map(names_extension, (request.query, request.pending or ""))
            )
            else []
        )
    if message == MESSAGES["format_limit"]:
        return [
            condition_notices.omitted_notice(
                [condition_notices.UNAPPLIED_FORMAT]
            )
        ]
    return None


_CLEAR_ALL = re.compile(
    r"(?:請\s*)?(?:幫我\s*)?(?:(?:取消|清除)\s*所有\s*條件|"
    r"不要\s*任何\s*條件|條件\s*全部\s*取消)"
    r"\s*(?:[,、;。.!?]\s*(?P<topic>.*))?"
)
_CLEAR_ALL_SUBJECT = re.compile(
    r"^(?:看|改找|查找|搜尋|查詢|找)\s*(?:全部|所有)?\s*"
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
    plan, english = await language_check.translated_plan(
        request, plan, cues.read(topic), translate
    )
    return PreparedTurn(
        plan=plan, english=english, notices=[clear_all_notice(request.state)]
    )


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
            _explicit_refinement(request, calendar, extract.read_text(request))
            or _keeps_explicit_time_for_latest(request)
        )
    )


async def _admit_shown_record(request, call, response):
    if not request.previous_dataset_ids:
        return None
    calendar = extract.calendar_for_search(request.query)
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
    return request, admitted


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
    if isinstance(request, TurnRequest) and cues.version_exclusion(
        request.query
    ):
        followup = coded("version_excluded", "已排除可從目錄辨識的指定版本。")
    if (
        isinstance(request, TurnRequest)
        and MESSAGES["value_not_answered"] in notices
        and not followup
        and cues.asks_direct_value(
            extract.cue_text(request, waived_time(request))
        )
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


@dataclass
class _TurnContext:
    """Per-turn backend timings, response defaults, and failure state."""

    engine: "ConversationEngine"
    request: TurnRequest | ConditionEditRequest
    request_id: str
    start: float
    timing: dict[str, float]
    limits: ConditionLimits
    stage: str
    exact_ids: Sequence[str] | None = None
    # A failure after the plan applied still reports that plan.
    applied: TurnPlan | None = None

    async def call(self, operation, payload, timeout, timed=None):
        # timed names a repeated call's own timing and stage.
        self.stage = key = timed or operation
        tick = time.monotonic()
        try:
            reply = await self.engine.backend.call(operation, payload, timeout)
            self.exact_ids = _scope_exact_ids(
                operation,
                payload,
                reply,
                getattr(self.request, "query", None),
                self.exact_ids,
            )
            return reply
        finally:
            self.timing[key] = round((time.monotonic() - tick) * 1000, 3)

    def response(
        self,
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
            status == "ok" and search is not None and not followup_notice
        )
        self.timing["total"] = round((time.monotonic() - self.start) * 1000, 3)
        if (
            status == "clarification_required"
            and message
            and not isinstance(message, NoticeText)
        ):
            message = coded("clarification", message, kind=reason)
        return TurnResponse(
            status=status,
            message=message,
            state=state or self.request.state,
            search=search,
            reason=reason,
            timing_ms=self.timing,
            revision=self.engine.settings.revision,
            notices=list(dict.fromkeys(notices)),
            applied_place_label=_applied_place_label(plan, state, search),
            plan=plan,
            retrieval_text=retrieval_text,
            followup_notice=followup_notice,
            catalog_sources=list(catalog_sources)
            if catalog_sources is not None
            else None,
            catalog_record_id=catalog_record_id,
            comparison_visible_count=comparison_visible_count,
            condition_choices=self.limits.choices if show_choices else [],
            condition_warning=_condition_warning(self.limits)
            if show_choices
            else None,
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

    @calendar_turn_cache()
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
        plain_query = (
            request.submitted_query or request.query
            if isinstance(request, TurnRequest)
            else request.query
        )
        request = _resume_choice_turn(request)
        result = await self._search_turn(
            request,
            request_id,
            client,
            network,
            arrived,
            session,
            capture_replay,
            plain_query,
        )
        if result.status == "degraded":
            return result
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

    async def _validate_catalog_edit(self, evidence):
        edit = getattr(evidence.edit, "value", None)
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

    async def _prepare_turn(
        self, request, request_id, call, response, deadline, limits, session
    ) -> PreparedTurn | TurnResponse:
        if isinstance(request, ConditionEditRequest):
            with observe_stage("Read"):
                evidence = extract.read(request)
                extract.record_read(evidence)
            with observe_stage("Check"):
                await self._validate_catalog_edit(evidence.filter_bar)
            return PreparedTurn(plan=request.plan(), evidence=evidence)

        def translate(topic):
            return self.topic_forms(topic, call, request_id, session)

        admitted = await _admit_shown_record(request, call, response)
        if isinstance(admitted, TurnResponse):
            return admitted
        preplanned = None
        if admitted is not None:
            resumed, scope = admitted
            shown = await _shown_context(self.settings, resumed)
            preplanned = await shown_record.plan_shown_record(
                self.settings, resumed, shown, scope, call
            )
            budget = (
                deadline - asyncio.get_running_loop().time() - PLAIN_RESERVE_S
            )
            if budget >= MIN_RETRY_S:
                preplanned = await shown_record.repair_search(
                    preplanned, call, min(budget, propose.PLAN_TIMEOUT_S)
                )
            with observe_stage("Check"):
                routed = await shown_record.route_shown_record(
                    self.settings,
                    _resumable(request),
                    preplanned,
                    call,
                    response,
                    catalog_evidence=_catalog_evidence,
                )
            if routed is not None:
                return _recover_condition_question(routed, request, response)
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
            plan, english = await language_check.translated_plan(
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

    async def _admit_turn(self, request, request_id, client, network, stack):
        """Keep the CPU fallback under the existing per-source bound."""
        try:
            await stack.enter_async_context(self.slots.claim(client, network))
        except Busy as busy:
            if (
                isinstance(request, ConditionEditRequest)
                or request.scope_override
            ):
                raise
            LOGGER.warning(
                "conversation_degraded request_id=%s cause=%s",
                request_id,
                busy,
            )
            key = client if network is None else network
            if key in self.plain_keys:
                raise Busy("plain search already running") from None
            if key is not None:
                self.plain_keys.add(key)
                stack.callback(self.plain_keys.discard, key)
            return True
        return False

    async def _search_turn(
        self,
        request,
        request_id,
        client,
        network,
        arrived,
        session,
        capture_replay,
        plain_query,
    ):
        request_deadline = arrived + TURN_DEADLINE_S
        deadline = asyncio.get_running_loop().time() + (
            request_deadline - time.monotonic()
        )
        async with AsyncExitStack() as admitted:
            queue_busy = await self._admit_turn(
                request, request_id, client, network, admitted
            )
            start = time.monotonic()
            timing = {"queue": round((start - arrived) * 1000, 3)}
            stage = "plain_search" if queue_busy else "scope"
            limits = (
                _condition_limits(places.without_distance(request.query))
                if isinstance(request, TurnRequest) and not queue_busy
                else ConditionLimits()
            )
            turn = _TurnContext(
                self, request, request_id, start, timing, limits, stage
            )
            return await self._run_admitted_turn(
                turn,
                queue_busy,
                plain_query,
                deadline,
                request_deadline,
                session,
                capture_replay,
            )

    async def _run_admitted_turn(
        self,
        turn,
        queue_busy,
        plain_query,
        deadline,
        request_deadline,
        session,
        capture_replay,
    ):
        try:
            async with asyncio.timeout_at(deadline):
                if queue_busy:
                    return await self._plain(
                        turn.request,
                        plain_query,
                        turn.request_id,
                        turn.timing,
                        turn.response,
                        operation_omissions=_operation_turn(turn.request),
                    )
                return await self._plan_and_execute(
                    turn, deadline, request_deadline, session, capture_replay
                )
        except (UnreadablePlan, propose.PlannerUnavailable) as error:
            return await self._unplanned(
                turn.request,
                plain_query,
                turn.request_id,
                deadline,
                turn.timing,
                turn.response,
                error,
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
            if queue_busy and isinstance(error, Busy):
                raise
            # No query, model output, credentials or exception text in
            # logs.
            LOGGER.warning(
                "conversation_failed request_id=%s stage=%s kind=%s",
                turn.request_id,
                turn.stage,
                type(error).__name__,
            )
            return turn.response(
                "unavailable",
                UNAVAILABLE,
                plan=turn.applied,
            )

    async def _plan_and_execute(
        self, turn, deadline, request_deadline, session, capture_replay
    ):
        # Context helps classify a follow-up without conferring trust on
        # the latest request text.
        planned = await self._prepare_turn(
            turn.request,
            turn.request_id,
            turn.call,
            turn.response,
            deadline,
            turn.limits,
            session,
        )
        if isinstance(planned, TurnResponse):
            action_check.record_check(planned.plan, status=planned.status)
            return planned
        action_check.record_check(planned.plan)

        commit = self._commit_turn(turn, planned)
        if isinstance(commit, TurnResponse):
            return commit
        committed, notices, outcomes = commit

        if committed.typed and not committed.state.browse:
            plan, english = await self._operation_query_forms(
                turn, committed, session
            )
            committed = replace(committed, plan=plan)
            planned = replace(planned, english=english)
        turn.stage = "retrieval_pipeline"
        result = await execute_search(
            self.settings,
            self.search,
            turn.request,
            turn.request_id,
            session,
            planned,
            committed,
            notices,
            turn.response,
            turn.timing,
            request_deadline=request_deadline,
            capture_replay=capture_replay,
            exact_ids=turn.exact_ids,
            load_bundle=sealed_bundle,
            load_withdrawals=withdrawals,
            browse_plan=_browse_plan,
            catalog_subject=_catalog_subject,
        )
        record_search_commit(result, committed, turn.request.state, outcomes)
        return result

    async def _operation_query_forms(self, turn, committed, session):
        request = turn.request
        found = cues.read(request.query)
        previous = request.previous_search
        if (
            previous
            and previous.query == _state_query(committed.state)
            and request.state.topic == committed.state.topic
            and not (found.places or found.language)
        ):
            return language_check.with_topic_zh(
                committed.plan, previous.query_zh
            ), previous.query_en

        async def translate(topic):
            return await self.topic_forms(
                topic, turn.call, turn.request_id, session
            )

        return await language_check.translated_plan(
            request, committed.plan, found, translate
        )

    def _commit_turn(self, turn, planned):
        turn.stage = "state_application"
        request = turn.request
        with observe_stage("Commit"):
            if planned.operations is not None:
                committed = _commit_operations(
                    request, planned, self.search.supports_place, turn.response
                )
                if isinstance(committed, TurnResponse):
                    return committed
                turn.applied = committed.plan
                notices, outcomes = finish_search(
                    committed, request, None, (), None
                )
                return committed, notices, outcomes
            planned = _guard_coverage_edit(planned, request)
            base = (
                _switch_commit_base(request, planned.plan)
                if planned.switch_topic
                else request
            )
            committed = commit_search(
                planned.plan,
                base,
                turn.response,
                planned.calendar,
                self.search.supports_place,
                check_area=place_check.checked_area,
                clears_all=_CLEAR_ALL.fullmatch,
                unavailable=UNAVAILABLE,
                time_omission=_time_omission,
            )
            if isinstance(committed, TurnResponse):
                return committed
            committed, missed = _checked_commit(
                request,
                base.state,
                committed,
                planned.calendar,
                self.search.supports_place,
            )
            turn.applied = committed.plan
            notices, outcomes = finish_search(
                committed,
                request,
                planned.calendar,
                planned.notices,
                lambda: place_check.distance_omitted(
                    request,
                    planned.evidence.text if planned.evidence else None,
                    _pending_distance_query,
                ),
            )
            if missed:
                duplicates = {
                    formatter([label])
                    for label in missed
                    for formatter in (
                        condition_notices.other_clause_notice,
                        condition_notices.omitted_notice,
                    )
                }
                notices = [
                    condition_notices.omitted_notice(missed),
                    *(
                        notice
                        for notice in notices
                        if notice not in duplicates
                    ),
                ]
        return committed, notices, outcomes

    async def _unplanned(
        self, request, query, request_id, deadline, timing, response, error
    ):
        if isinstance(error, UnreadablePlan):
            LOGGER.warning(
                "conversation_degraded request_id=%s cause=%s",
                request_id,
                error,
            )
        else:
            LOGGER.warning(
                "conversation_failed request_id=%s"
                " stage=conversation_plan kind=%s",
                request_id,
                type(error.__cause__).__name__,
            )
        try:
            async with asyncio.timeout_at(deadline):
                return await self._plain(
                    request,
                    query,
                    request_id,
                    timing,
                    response,
                    reason="plan_unavailable",
                    operation_omissions=isinstance(error, UnreadablePlan)
                    and error.typed,
                )
        except (
            Busy,
            BackendFailure,
            ValueError,
            TypeError,
            KeyError,
            TimeoutError,
        ) as error:
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search kind=%s",
                request_id,
                type(error).__name__,
            )
            return response("unavailable", UNAVAILABLE)

    async def _plain(
        self,
        request,
        text,
        request_id,
        timing,
        response,
        *,
        reason="none",
        operation_omissions=False,
    ):
        query = RetrievalRequest(query=text, top_k=request.top_k)
        result = await self.search.plain_search(query, request_id)
        result["context_used"] = normalize_context(
            request.context.model_dump() if request.context else None
        )
        search = RetrievalResponse.model_validate(result)
        timing.update({"search_" + k: v for k, v in search.timing_ms.items()})
        if search.status != "ok":
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search",
                request_id,
            )
            return response("unavailable", UNAVAILABLE)
        with observe_stage("Commit"):
            state, message, outcomes = plain_search(
                text, request.state, reason
            )
            forms = RetrievalText(query=text)
            if operation_omissions:
                checked = action_check.check_operations(
                    request.query,
                    None,
                    tuple(extract.operation_spans(request.query)),
                )
                missed = condition_notices.omission_labels(checked.misses)
                message = coded(
                    "degraded" if reason == "none" else "plan_unavailable",
                    message,
                    labels=list(missed),
                )
                if request.state.has_search:
                    state, forms = request.state, request.previous_search
            record_commit(Action.NEW_SEARCH, state, outcomes)
        return response(
            "degraded",
            message,
            state,
            search,
            reason=reason,
            retrieval_text=forms,
        )


def _operation_turn(request):
    return (
        isinstance(request, TurnRequest)
        and not isinstance(request, ChoiceTurn)
        and not (request.pending or request.submitted_query)
        and request.map_area is None
    )


async def _propose_operations(raw, request, calendar, text, preplanned, call):
    if operation := extract.standalone_operation(raw):
        return {"operations": [operation]}
    if preplanned is not None:
        return preplanned[0]
    planning = _make_planning_inputs(request, calendar, text, {}).request
    planning.operation_query = raw.query
    try:
        return await propose.first(call, planning.model_dump())
    except propose.PlannerUnavailable as error:
        raise UnreadablePlan("planner unavailable", typed=True) from error


async def _operation_proposal(
    raw, request, calendar, text, preplanned, call, evidence, spans, *, enabled
):
    if not enabled:
        return None
    output = await _propose_operations(
        raw, request, calendar, text, preplanned, call
    )
    if isinstance(output, dict) and "operations" in output:
        return _check_operation_plan(raw, output, evidence, spans, preplanned)
    if isinstance(output, dict) and output.get("typed_error"):
        raise UnreadablePlan(output["error"], typed=True)
    return output


def _check_operation_plan(raw, output, evidence, spans, preplanned):
    with observe_stage("Check"):
        checked = action_check.check_operations(
            raw.query, output.get("operations"), spans
        )
    return PreparedTurn(
        plan=TurnPlan(
            action="refine",
            topic=None,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        ),
        evidence=evidence,
        operations=checked,
        shown_places=tuple(preplanned[2].shown_places) if preplanned else (),
    )


def _operation_base(previous, operations):
    topics = [op for op in operations if op.target == "topic"]
    topic, switch, failed = previous.topic, False, []
    if len(topics) > 1:
        failed = [op for op in topics if op.verb != "keep"]
    elif topics:
        op = topics[0]
        value = op.operand.strip()
        if op.verb == "new" and value.casefold() != topic.casefold():
            topic, switch = value, True
        elif op.verb == "refine":
            if previous.browse:
                topic = value
            elif not topic:
                failed.append(op)
            elif value.casefold() not in topic.casefold():
                combined = f"{topic} {value}"
                try:
                    topic = SearchState(topic=combined).topic
                except ValueError:
                    failed.append(op)
    return SearchState() if switch else previous, topic, switch, failed


def _operation_conditions(base, request, operations, supports_place, shown):
    previous = request.state
    groups = {}
    for op in operations:
        if op.target != "topic":
            groups.setdefault(op.target.split("_", 1)[0], []).append(op)
    patch, notices, misses = {}, [], []
    if dates := groups.get("time"):
        patch["time"], time_notices, failed = time_check.apply_time_operations(
            base.time, previous.time, dates, request
        )
        if len(failed) < len(dates):
            patch["unapplied_time"] = None
        notices.extend(time_notices)
        misses.extend(failed)
    for group in ("formats", "extensions"):
        if edits := groups.get(group):
            patch[group], failed = files_check.apply_file_operations(
                group, getattr(base, group), getattr(previous, group), edits
            )
            misses.extend(failed)
    fallback = []
    if areas := groups.get("place"):
        place, anchor, fallback, area_notices, failed = (
            place_check.apply_place_operations(
                base, previous, areas, supports_place, shown
            )
        )
        patch.update(place=place, place_anchor=anchor)
        notices.extend(area_notices)
        misses.extend(failed)
    return patch, fallback, notices, misses


def _commit_operations(request, prepared, supports_place, response):
    checked = prepared.operations
    base, topic, switch, failed = _operation_base(request.state, checked.items)
    edits = tuple(op for op in checked.items if op.verb != "keep")
    carries = (
        tuple(op for op in checked.items if op.verb == "keep")
        if switch
        else ()
    )
    patch, fallback, notices, misses = _operation_conditions(
        base,
        request,
        (*carries, *edits),
        supports_place,
        prepared.shown_places,
    )
    for subject in dict.fromkeys(fallback):
        if (
            subject not in topic
            and len(topic) + len(subject) < MAX_QUERY_CHARS
        ):
            topic = f"{topic} {subject}".strip()
    values = {**base.model_dump(), **patch, "topic": topic, "browse": False}
    usable = any(
        values.get(name) for name in ("time", "formats", "extensions", "place")
    )
    values["browse"] = not topic and (base.browse or usable)
    state = SearchState.model_validate(values)
    labels = tuple(
        dict.fromkeys(
            [
                *checked.misses,
                *map(action_check.operation_label, (*failed, *misses)),
            ]
        )
    )
    if not state.has_search:
        return response(
            "clarification_required",
            MESSAGES["missing_topic"],
            reason="missing_topic",
            notices=[condition_notices.omitted_notice(labels)]
            if labels
            else [],
        )
    plan = TurnPlan(
        action="new_search"
        if switch or state.browse or not request.state.has_search
        else "refine",
        topic=state.topic or None,
        browse=state.browse,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    # The plan's legacy replacement fields are empty. Only this validated
    # state can supply predicates or change the topic during execution.
    omissions = (_operation_omissions(labels),) if labels else ()
    return CommittedSearch(
        plan, state, notices, omissions=omissions, typed=True
    )


def _operation_omissions(labels):
    return ConditionResult(
        "operations", ConditionOutcome.DROPPED_WITH_NOTICE, labels
    )
