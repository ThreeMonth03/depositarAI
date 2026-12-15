"""One classification, one bounded state
patch, then existing retrieval/reranking.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from functools import cached_property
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
    date_bounds,
)

from ..shared.admission import Busy, FairQueue, ScoreSession
from ..shared.backend import BackendFailure, observe_stage
from ..shared.catalog import sealed_bundle, withdrawals
from . import (
    catalog_answers,
    cues,
    decision_evidence,
    extract,
    periods,
    places,
)
from . import notices as condition_notices
from .extract import read_planning_value as _read_value
from .check import action as action_check
from .check import files as files_check
from .check import language as language_check
from .check import place as place_check
from .check import time as time_check
from .condition_state import (
    ChoiceTurn,
    carried_time,
    closed_replacement_period,
    commit_search,
    effective_date_bounds,
    initial_topic,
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
    covering_range,
    period_touches,
    CalendarText,
    calendar_text,
    closed_date_range,
    closed_range_edit,
    compares_quantities,
    corrected_pending,
    date_edit_text,
    literal_interval,
    ordered_range,
    range_text,
    reversed_range_message,
    _RANGE_EXCLUSION_PREFIX,
    _RANGE_EXCLUSION_SUFFIX,
    uncertain_date_text,
    series_followup,
    series_title_period,
    stated_civil_periods,
    time_wording,
    without_titles,
)
from .time import (
    relative_literals,
    time_only,
)
from .translation import checked_forms, needs_translation
from .contract import (
    MESSAGES,
    CatalogConditionPlan,
    CatalogTurnPlan,
    ClarificationOptions,
    ConditionChoice,
    ConditionEditRequest,
    ExtensionCondition,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    InvalidCatalogCondition,
    SetCatalogCondition,
    Interval,
    PlanRequest,
    ResourceTarget,
    PlannerTurnPlan,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
    unresolved_reference,
    _civil_bounds,
    _split_clauses,
    absent_clauses,
    absent_format_edit,
    absent_format_labels,
    absent_group_commands,
    apply_format_edit,
    carries_time,
    checked_format_edit,
    choose_formats,
    cross_field_alternatives,
    extension_filter_operand,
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
    file_browse_unverified: bool = False
    evidence: extract.TurnEvidence | None = None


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


class PlannerUnavailable(Exception):
    """The initial planner call could not supply a proposal."""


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
        plan, omitted = _browse_formats(",".join(file_clauses), base, plan)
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
    checked = files_check.browse_extensions(plan, includes, excludes)
    return checked.plan, _extension_notices(checked)


def _extension_notices(checked):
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


def _closed_filter_scope(raw, request):
    if not request.query and places.distance_evidence(raw.query):
        return True
    query = date_edit_text(request.query)
    return (
        not request.state.topic
        and _read_value(extract.read_text(request).filter_only)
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


async def _first_proposal(call, payload):
    try:
        return await call("conversation_plan", payload, PLAN_TIMEOUT_S)
    except (BackendFailure, Busy, TimeoutError) as error:
        raise PlannerUnavailable from error


def _read_proposal(output, model=PlannerTurnPlan):
    """Give malformed adapter replies the worker's bounded retry policy."""
    code = output.get("error") if isinstance(output, dict) else None
    if code in (*UNREADABLE_PLANS, *_EXTENSION_ERRORS):
        return output
    try:
        if code == "planner_reversed_time":
            Interval.model_validate(output.get("time"))
        else:
            model.model_validate(output)
    except ValidationError:
        return {"error": "planner_invalid_output"}
    return output


async def _retry_proposal(call, payload, timeout, first):
    try:
        return await call(
            "conversation_plan",
            payload,
            timeout,
            timed="conversation_plan_retry",
        )
    except BackendFailure:
        return first
    except (Busy, TimeoutError):
        if first.get("error") in UNREADABLE_PLANS:
            return first
        raise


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
        else await _first_proposal(call, planning_request.model_dump())
    )
    elapsed += clock() - started
    output, missing = decision_evidence.ground_decisions(
        output, planning_request, sources
    )
    output = _read_proposal(output)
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
    retried = await _retry_proposal(
        call, payload, min(PLAN_TIMEOUT_S, budget), output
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
    return _read_proposal(retried), []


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
        return "要查哪個月份？請提供年份和月份，或回覆「不限時間」。"
    if detail == "identifying_detail":
        return "要找哪一筆資料？請提供名稱、來源，或其他能辨識的線索。"
    if isinstance(detail, ClarificationOptions):
        options = "、".join(f"「{option}」" for option in detail.options)
        return f"要先查哪一項？請選擇{options}。"
    return None


def _keep_decided_operands(original, legacy):
    """Let a legacy subject repair change only undecided operands."""
    legacy = time_check.keep_decided_time(original, legacy)
    return files_check.keep_decided_files(original, legacy)


def _model_plan(output, request, request_id, waived, response, calendar, text):
    """Validate the planner output, or return the reply it decides."""
    failed = _planner_error(output, request_id, response)
    if failed is not None:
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
        and not _read_value(files.clears_files)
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


_ADD_SUFFIX = re.compile(r"^(?:add\b|加上|加入|增列)\s*", re.I)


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


def _mixed_coverage_edit(request, calendar, edit):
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
    patch = action_check.subject_action(plan)
    patch.update(place_check.record_anchor_patch(plan, planning_request))
    return plan.model_copy(update=patch)


def _check_plan(
    plan,
    request,
    inputs,
    format_sources,
    confirmed,
    response,
    limits,
    *,
    closed_formats=False,
):
    if isinstance(plan, TurnResponse):
        return plan
    if limits.formats:
        return limits.apply(plan, request.state), []
    if closed_formats:
        unapplied = False
    elif (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation in {"keep", "clear"}
    ):
        plan, unapplied = files_check.decision_format(plan, request), False
    else:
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
        return f"日期無效，未套用「{text}」。"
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
        return f"未套用的搜尋期間：{words}。"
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


_KEEP_WHOLE_YEAR = re.compile(
    r"(?:仍|繼續|继续)?\s*(?:保留|沿用|維持|维持)\s*"
    r"(?:原本的?)?\s*(?:全年|整年)(?:\s*(?:[範范][圍围]|期間|期间))?"
)


def _literal_time_patch(clause, previous):
    if cues.clears_time(clause):
        return "clear", None
    if carries_time(clause):
        return "keep", None
    if previous and _KEEP_WHOLE_YEAR.fullmatch(clause):
        low, high = effective_date_bounds(previous)
        if single_closed_year(previous, low, high):
            return "keep", None
    bounds = closed_range_edit(clause, extract.committed_year(previous))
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


def _check_search_subject(
    plan,
    request,
    text,
    clauses,
    sources,
    subjects,
    response,
    *,
    topic_switch=False,
):
    if not topic_switch and not (plan.decisions and plan.decisions.subject):
        plan = place_check.preserve_search_subject(request, plan, text)
    if plan.topic == request.query and (
        topic := files_check.fallback_topic(request.query)
    ):
        plan = replace_plan_topic(plan, topic)
    plan = _cue_plan(request, plan, clauses, response)
    if isinstance(plan, TurnResponse):
        return plan
    extension_notices = []
    if not (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation in {"keep", "clear"}
    ):
        extensions = files_check.check_extensions(plan, request, sources)
        plan, extension_notices = (
            extensions.plan,
            _extension_notices(extensions),
        )
    if (
        plan.decisions
        and plan.decisions.format
        and plan.decisions.format.operation == "relax"
    ):
        plan = files_check.relaxed_files(plan, request.state)
    plan, omitted = _complete_research_plan(plan, subjects)
    return plan, extension_notices + omitted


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
    grounded = _check_search_subject(
        plan, request, text, clauses, sources, subjects, response
    )
    if isinstance(grounded, TurnResponse):
        return grounded
    plan, subject_notices = grounded
    plan, english = await language_check.translated_plan(
        request, plan, clauses.cues, translate
    )
    return plan, english, notices + fallback_notices + subject_notices


def _with_recovered_language(turn, code):
    if code is None:
        return turn
    try:
        return replace(
            turn, plan=language_check.with_dataset_language(turn.plan, code)
        )
    except ValidationError:
        return replace(turn, notices=[*turn.notices, _language_omission(code)])


def _language_omission(code):
    return condition_notices.omitted_notice(
        [{"eng": "英文", "zho": "中文"}[code]]
    )


def _prepare_decided_plan(
    plan, request, raw, original, planning_request, waived, text
):
    if isinstance(plan, TurnResponse):
        return plan
    if not (plan.decisions and plan.decisions.subject):
        legacy = place_check.keep_nearby_refinement(
            plan, request, raw, _read_value(text.clauses)
        )
        plan = _keep_decided_operands(plan, legacy)
    plan = _apply_grounded_subject_and_place(plan, planning_request)
    if request.state.browse:
        plan = action_check.browse_followup(plan, request, text)
    if not (plan.decisions and plan.decisions.time):
        plan = time_check.checked_model_clear(
            plan, original, waived, extract.read_text(original)
        )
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


def _before_planning(request, calendar, waived, response, text):
    if not waived and (edit := _read_value(text.mixed_file_edit)) is not None:
        if isinstance(edit, extract.UnreadableClause):
            raise ValueError("unreadable mixed file clause")
        return _mixed_coverage_edit(request, calendar, edit)
    if (not request.state.topic or request.state.browse) and _read_value(
        text.filter_only
    ):
        return _browse_plan(request, _read_value(text.filters))
    if text.empty_query:
        return _search_instead(
            request, calendar, "location_not_supported", response
        )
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
    evidence = extract.read(raw, waiver=ANY_TIME if waived else None)
    text = evidence.text
    request = raw.model_copy(
        update={"query": text.query, "pending": text.pending}
    )
    original = _distance_free_request(raw_original)
    calendar = _read_value(text.calendar)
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
    if immediate := _before_planning(
        request, calendar, waived, response, text
    ):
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
            initial=preplanned[0] if preplanned is not None else None,
            elapsed=preplanned[3] if preplanned is not None else 0,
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
        plan = _prepare_decided_plan(
            plan,
            request,
            raw,
            original,
            inputs.request,
            waived,
            text,
        )
    sources = files_check.format_sources(
        original,
        inputs.request,
        confirmed is not None or waived,
        calendar,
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
        evidence=evidence,
    )


def _absent_text_proposal(request, text, calendar, topic, formats, confirmed):
    _, operands = text.fallback
    operands = [part for part in operands if not absent_format_labels(part)]
    if request.state.has_search and not topic:
        explicit = _explicit_refinement(request, calendar, text)
        if (
            explicit is not None
            and explicit.time_op != "keep"
            and (not calendar.reason or explicit.time_op == "clear")
        ):
            return PreparedTurn(
                plan=explicit.model_copy(update={"formats": formats})
            )
        filters = _read_value(text.filters)
        if filters and all(clause.is_filter for clause in filters):
            browse = _browse_plan(request, filters)
            return replace(
                browse,
                plan=browse.plan.model_copy(update={"formats": formats}),
            )
    if not (topic or request.state.has_search or formats != "keep"):
        return None
    plan = _fallback_plan(request, calendar, topic, operands)
    if not plan.time and operands:
        interval = closed_replacement_period(", ".join(operands), calendar)
        if interval:
            plan = with_confirmed_time(plan, (interval.start, interval.end))
    area, _, choices = places.resolve_area(request.query)
    if not (
        confirmed
        or operands
        and plan.time_op == "set"
        and not calendar.reason
        or formats != "keep"
        or plan.extensions != "keep"
        or area
        or choices
        or _read_value(text.area_update)
        or text.language
        or request.state.time
        or request.state.formats
        or request.state.extensions
    ):
        return None
    return PreparedTurn(plan=plan.model_copy(update={"formats": formats}))


def _absent_operand_turn(request, text, limits):
    clauses = _read_value(text.clauses)
    return not (
        text.unresolved_reference
        or clauses.defers_search
        or clauses.file_rows
        or clauses.file_contents
        or clauses.cues.result_contents
        or limits.active
        or request.pending
        and _condition_limits(request.pending).active
    )


_ABSENT_RETAIN_TIME = re.compile(
    r"(?:keep|retain)\s+(?:the\s+)?"
    r"(?:date range|time range|coverage(?: period)?|period)",
    re.I,
)


def _absent_commands(clauses):
    retained, cleared = set(), set()
    for clause, withdrawn in clauses:
        commands = absent_group_commands(clause)
        if _ABSENT_RETAIN_TIME.fullmatch(clause):
            commands.add(("time", "keep"))
        if cues.clears_time(clause):
            commands.add(("time", "clear"))
        for slot, operation in commands:
            if operation == "keep":
                retained.add(slot)
            if operation == "clear" or withdrawn:
                cleared.add(slot)
    if any(
        _CLEAR_ALL.fullmatch(clause) or cues.restarts_search(clause)
        for clause, _ in clauses
    ):
        cleared.update(retained)
    return retained, cleared


def _absent_time_conflict(clauses, retained, cleared, previous):
    periods = set()
    for clause, withdrawn in clauses:
        text = without_titles(clause)
        values = stated_civil_periods(text)
        relative = relative_literals(text)
        if values or relative:
            negated = bool(
                _RANGE_EXCLUSION_PREFIX.search(text)
                or _RANGE_EXCLUSION_SUFFIX.search(text)
            )
            periods.add((frozenset(values), frozenset(relative), negated))
            if withdrawn or "time" in cleared:
                return True
    if len(periods) > 1:
        return True
    if "time" not in retained:
        return False
    if "time" in cleared:
        return True
    if periods and previous:
        return periods != {
            (frozenset({effective_date_bounds(previous)}), frozenset(), False)
        }
    return False


def _absent_topic(request, closed_formats):
    if topic := cues.absent_topic_switch_target(
        request.query, request.state.topic
    ):
        return topic
    subjects, _ = extract.fallback_clauses(
        request.model_copy(
            update={
                "query": ", ".join(
                    clause
                    for clause in extract.query_clauses(request.query)
                    if clause not in closed_formats
                    and not any(
                        op == "keep" for _, op in absent_group_commands(clause)
                    )
                    and not _ABSENT_RETAIN_TIME.fullmatch(clause)
                    and not places.filter_operand(clause)
                    and not places.area_list_operand(clause)
                )
            }
        )
    )
    if not subjects and not request.state.has_search:
        subjects, _ = _legacy_pending_clauses(request, [])
    return extract.join_fallback_topic(subjects) or None


def _absent_fresh_plan(plan, state):
    """Record all checked conditions in a plan that applies to empty state."""
    topic = plan.topic or (state.topic if plan.action == "refine" else None)
    formats = apply_format_edit(state.formats, plan.formats)
    extensions = apply_format_edit(
        state.extensions, plan.extensions, ExtensionCondition
    )
    patch = {
        "action": "new_search",
        "topic": topic,
        "browse": not topic,
        "formats": files_check.replacement_patch(None, formats),
        "extensions": files_check.replacement_patch(None, extensions),
    }
    plan = TurnPlan.model_validate({**plan.model_dump(), **patch})
    return carried_time(plan, state) if plan.time_op == "keep" else plan


def _absent_checked_plan(plan, state, omissions, time_conflict):
    if time_conflict:
        plan = without_time(plan)
        omissions = [*omissions, "年份或時間範圍"]
    try:
        return _absent_fresh_plan(plan, state), omissions
    except (FormatConflict, ValidationError):
        plan = plan.model_copy(
            update={"formats": "keep", "extensions": "keep"}
        )
        return _absent_fresh_plan(plan, state), [
            *omissions,
            condition_notices.UNAPPLIED_FORMAT,
            condition_notices.UNCONFIRMED_EXTENSION,
        ]


async def _prepare_absent_model(request, response, limits, validate_edit):
    """Prepare a checked search from Read evidence without calling a model."""
    if isinstance(request, ConditionEditRequest):
        evidence = extract.read(request)
        await validate_edit(evidence.filter_bar)
        return PreparedTurn(plan=request.plan(), evidence=evidence)
    if isinstance(request, ChoiceTurn) or places.manual_area(
        request, _CLEAR_ALL.fullmatch
    ):
        return response("unavailable", UNAVAILABLE)

    if not format_parse_within_budget(request.query):
        return None
    return _prepare_absent_text(request, response, limits)


def _prepare_absent_text(request, response, limits):
    clauses = absent_clauses(request.query)
    state, formats, format_omissions, closed_formats, time_conflict = (
        _absent_text_conditions(clauses, request.state)
    )
    topic = _absent_topic(request, closed_formats)
    resumed = _resumable(request.model_copy(update={"state": state}))
    raw, confirmed, confirmed_edit = confirmed_range(resumed)
    # Legacy answers can borrow the pending wording for recall. They only
    # edit committed time when Read identifies a coverage-only confirmation.
    if raw is not resumed and not confirmed_edit or waived_time(raw):
        return None
    raw = raw.model_copy(update={"pending": None})
    evidence = extract.read(raw)
    text = evidence.text
    if not _absent_operand_turn(request, text, limits):
        return None
    request = raw.model_copy(
        update={"query": text.query, "pending": text.pending}
    )
    calendar = _followup_calendar(
        request,
        _read_value(text.calendar),
        text,
        confirmed_edit=confirmed if confirmed_edit else None,
    )
    if state.has_search and _read_value(_read_value(text.dates).added_period):
        topic = None
        if state.time is None:
            calendar = replace(calendar, reason="ambiguous_time")
    proposal = _absent_text_proposal(
        request, text, calendar, topic, formats, confirmed
    )
    if proposal is None:
        return None

    inputs = _planning_inputs(request, calendar, text, limits=limits, shown={})
    # Closed format edits already have literal evidence from this turn.
    sources = (request.query,)
    checked = _check_plan(
        proposal.plan,
        request,
        inputs,
        sources,
        confirmed,
        response,
        limits,
        closed_formats=True,
    )
    if isinstance(checked, TurnResponse):
        return checked
    plan, notices = checked
    clauses = _read_value(text.clauses)
    clauses = replace(clauses, cues=clauses.query_cues)
    grounded = _check_search_subject(
        plan,
        request,
        text,
        clauses,
        sources,
        clauses.research_subjects,
        response,
        topic_switch=topic is not None,
    )
    if isinstance(grounded, TurnResponse):
        return grounded
    plan, subject_notices = grounded
    # Keep existing translations only for the same unrestricted topic.
    previous = (
        request.previous_search
        if plan.topic is None
        and not (clauses.cues.places or clauses.cues.language)
        else None
    )
    if previous:
        plan = language_check.with_topic_zh(plan, previous.query_zh)
    notices = [
        *proposal.notices,
        *notices,
        *subject_notices,
        *_cue_notices(clauses.cues, False),
    ]
    plan, format_omissions = _absent_checked_plan(
        plan, state, format_omissions, time_conflict
    )
    if format_omissions:
        notices.append(condition_notices.omitted_notice(format_omissions))
    calendar, notices = _lunar_fallback(inputs.calendar, notices, raw.query)
    return PreparedTurn(
        plan=language_check.with_dataset_language(plan, text.language),
        english=previous.query_en if previous else (),
        calendar=None if time_conflict else calendar,
        notices=notices,
        evidence=evidence,
    )


def _absent_text_conditions(clauses, previous):
    retained, cleared = _absent_commands(clauses)
    formats, omissions, closed = absent_format_edit(
        clauses, "formats" in cleared
    )
    if "formats" in retained and closed:
        if (
            formats == "keep"
            or apply_format_edit(None, formats) != previous.formats
        ):
            retained.remove("formats")
            formats = "keep"
            omissions = sorted(
                set(omissions).union(*map(absent_format_labels, closed))
            )
    time_conflict = _absent_time_conflict(
        clauses, retained, cleared, previous.time
    )
    if time_conflict:
        cleared.add("time")
    state = SearchState(
        topic=previous.topic,
        browse=previous.browse,
        **{field: getattr(previous, field) for field in retained - cleared},
    )
    return state, formats, omissions, closed, time_conflict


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
        return _with_recovered_language(recovered, language)
    if language:
        return recovered.model_copy(
            update={
                "notices": [*recovered.notices, _language_omission(language)]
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


def _prior_condition_notice(previous, current):
    missing = [
        "年份或時間範圍" if field == "time" else label
        for field, label in _CLEARED_CONDITIONS
        if getattr(previous, field)
        and getattr(previous, field) != getattr(current, field)
    ]
    return [f"上一輪的{'、'.join(missing)}沒有沿用。"] if missing else []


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
            _explicit_refinement(request, calendar, extract.read_text(request))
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
    if not result._model_absent and cues.version_exclusion(
        getattr(request, "query", "")
    ):
        followup = "已排除可從目錄辨識的指定版本。"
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


def _plain_omissions(original, cleaned, query, reference):
    message = (
        condition_notices.stated_condition_notice(cleaned, SearchState()) or ""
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


def _plain_condition_omissions(request, original, message):
    notices = _prior_condition_notice(request.state, SearchState())
    mentioned = set(absent_format_labels(request.query))
    mentioned.update(absent_format_labels(original))
    if labels := sorted(value for value in mentioned if value not in message):
        notices.append(condition_notices.omitted_notice(labels))
    if cues.absent_version_exclusion(request.query)[1] is not None:
        notices.append(_VERSION_OMISSION)
    return condition_notices.merge(notices)


_VERSION_OMISSION = condition_notices.omitted_notice(["指定版本排除"])


def _response_notices(notices, model_absent):
    unique = list(dict.fromkeys(notices))
    if model_absent and len(unique) > 4:
        unique[3:] = [condition_notices.merge(unique[3:])]
    return unique


def _version_notices(notices, versions, *, applied):
    if versions is None:
        return notices
    message = _VERSION_OMISSION
    if applied and versions:
        message = f"已排除可從目錄辨識的指定版本：{'、'.join(versions)}。"
    return [*notices, message]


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
        """Plan and search one turn, using local evidence without a planner.

        :raises Busy: when neither the line nor the CPU fallback has room.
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
        result = await _search_answer(
            request, result, self.search.outside_preferred_area
        )
        if result._model_absent:
            notice = condition_notices.merge(
                (*result.notices, result.followup_notice)
            )
            return result.model_copy(
                update={
                    "notices": [notice] if notice else [],
                    "followup_notice": None,
                }
            )
        return result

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
        output = await _first_proposal(call, planning.model_dump())
        if isinstance(output, dict) and output.get("action") in (
            "ask_about_identified_record",
            "needs_file_contents",
        ):
            output = _read_proposal(output, CatalogTurnPlan)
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
        self,
        request,
        request_id,
        call,
        response,
        deadline,
        limits,
        session,
        queue_busy,
        checking_without_model,
    ):
        if isinstance(request, ConditionEditRequest):
            return await _prepare_absent_model(
                request, response, limits, self._validate_catalog_edit
            ), False
        if not queue_busy:
            try:
                return await self._prepare_model_turn(
                    request,
                    request_id,
                    call,
                    response,
                    deadline,
                    limits,
                    session,
                ), False
            except UnreadablePlan as error:
                LOGGER.warning(
                    "conversation_degraded request_id=%s cause=%s",
                    request_id,
                    error,
                )
            except PlannerUnavailable as error:
                LOGGER.warning(
                    "conversation_failed request_id=%s"
                    " stage=conversation_plan kind=%s",
                    request_id,
                    type(error.__cause__).__name__,
                )
        checking_without_model()
        return await _prepare_absent_model(
            request, response, limits, self._validate_catalog_edit
        ), True

    async def _prepare_model_turn(
        self, request, request_id, call, response, deadline, limits, session
    ) -> PreparedTurn | TurnResponse:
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

    async def _admit_turn(self, request, request_id, client, network, stack):
        """Keep the CPU fallback under the existing per-source bound."""
        try:
            await stack.enter_async_context(self.slots.claim(client, network))
        except Busy as busy:
            if (
                isinstance(request, (ConditionEditRequest, ChoiceTurn))
                or request.scope_override
                or places.manual_area(request, _CLEAR_ALL.fullmatch)
                or request.state.topic
                and cues.requests_code(request.query)
                or request.state.topic
                and cues.requests_file_rows(request.query)
                or _CLEAR_ALL.fullmatch(request.query)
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

    def _commit_turn(self, planned, request, response, model_absent):
        if planned is None:
            return None
        committed = commit_search(
            planned.plan,
            request,
            response,
            planned.calendar,
            self.search.supports_place,
            check_area=place_check.checked_area,
            clears_all=_CLEAR_ALL.fullmatch,
            unavailable=UNAVAILABLE,
            time_omission=_time_omission,
        )
        if (
            model_absent
            and not isinstance(committed, TurnResponse)
            and not cues.clears_time(request.query)
            and committed.state.model_dump(exclude={"topic", "browse"})
            == SearchState().model_dump(exclude={"topic", "browse"})
        ):
            return None
        return committed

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
            queue_busy = await self._admit_turn(
                request, request_id, client, network, admitted
            )
            start = time.monotonic()
            timing = {"queue": round((start - arrived) * 1000, 3)}
            stage = "scope"
            exact_ids = None
            model_absent = False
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
                notices = _response_notices(notices, model_absent)
                result = TurnResponse(
                    status=status,
                    message=message,
                    state=state or request.state,
                    search=search,
                    reason=reason,
                    timing_ms=timing,
                    revision=self.settings.revision,
                    notices=notices,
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
                result._model_absent = model_absent
                return result

            def checking_without_model():
                nonlocal stage, model_absent
                stage = "absent_model_check"
                model_absent = True

            # A failure after the plan applied still reports that plan.
            applied = None
            try:
                async with asyncio.timeout_at(deadline):
                    # Latest request must stay intact. Context only helps
                    # classify a
                    # short follow-up; it does not confer trust on the latest
                    # text.
                    planned, model_absent = await self._prepare_turn(
                        request,
                        request_id,
                        call,
                        response,
                        deadline,
                        limits,
                        session,
                        queue_busy,
                        checking_without_model,
                    )
                    if isinstance(planned, TurnResponse):
                        return planned
                    stage = "state_application"
                    commit_request = (
                        request.model_copy(
                            update={
                                "pending": None,
                                "state": SearchState(
                                    topic=request.state.topic,
                                    browse=request.state.browse,
                                ),
                            }
                        )
                        if model_absent
                        else request
                    )
                    committed = self._commit_turn(
                        planned, commit_request, response, model_absent
                    )
                    if committed is None:
                        stage = "plain_search"
                        return await self._plain(
                            request,
                            request_id,
                            deadline,
                            start,
                            timing,
                            "none" if queue_busy else "plan_unavailable",
                            model_absent=model_absent,
                        )
                    if isinstance(committed, TurnResponse):
                        return committed
                    plan, state = committed.plan, committed.state
                    applied = plan
                    omissions = (
                        _prior_condition_notice(request.state, state)
                        if model_absent
                        else []
                    )
                    notices = condition_notices.for_turn(
                        [*planned.notices, *omissions],
                        state,
                        planned.calendar,
                        commit_request,
                        committed.area_omission,
                        plan=plan,
                        committed_notices=committed.notices,
                        distance_omitted=lambda: place_check.distance_omitted(
                            commit_request,
                            planned.evidence.text
                            if planned.evidence
                            else None,
                            _pending_distance_query,
                        ),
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
                        file_browse_unverified=planned.file_browse_unverified,
                        evidence=planned.evidence,
                        model_absent=model_absent,
                        lunar_query=planned.calendar.lunar_fallback_query
                        if planned.calendar
                        else None,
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
        self,
        request,
        request_id,
        plan,
        state,
        notices,
        response,
        *,
        model_absent=False,
    ):
        async with AsyncExitStack() as slots:
            if model_absent:
                await slots.enter_async_context(self.search.plain_mode())
                await slots.enter_async_context(
                    self.search.plain_slots.claim()
                )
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
        self,
        request,
        request_id,
        plan,
        search,
        state,
        notices,
        response,
        evidence,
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
            return None, False
        text = evidence.text if evidence else None
        if not (
            text
            and text.query == request.query
            and text.pending == request.pending
            and text.cue_query == request.query
        ):
            # A failed cue read also needs fresh evidence here.
            text = extract.read_text(request)
        if match := files_check.browse_candidate(
            request, state.topic, text, _browse_plan
        ):
            candidate, subjects = match
            verified = await asyncio.to_thread(
                _catalog_subject, self.settings, subjects, partial=True
            )
            if verified is False:
                result = await self._browse_results(
                    request,
                    request_id,
                    candidate.plan,
                    candidate.plan.apply(request.state),
                    [*notices, *candidate.notices],
                    response,
                )
                if result.status == "ok":
                    return result, False
            return None, verified is None
        return None, False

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
        model_absent,
        lunar_query,
        file_browse_unverified,
        evidence,
    ):
        version_filter, versions = (
            cues.absent_version_exclusion(request.query)
            if model_absent
            else (None, None)
        )
        if state.browse:
            return await self._browse_results(
                request,
                request_id,
                plan,
                state,
                _version_notices(notices, versions, applied=False),
                response,
                model_absent=model_absent,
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
        if model_absent:
            result = await self.search.plain_search(
                query,
                request_id,
                exclude_version=version_filter,
            )
        else:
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
        # Keep the ordinary search if planning already lacked catalog evidence.
        if not file_browse_unverified:
            (
                browse,
                file_browse_unverified,
            ) = await self._browse_below_relevance(
                request,
                request_id,
                plan,
                search,
                state,
                notices,
                response,
                evidence,
            )
            if browse:
                return browse
        if file_browse_unverified:
            search.warnings.append("file_browse_verification_unavailable")
        search = await self._link_resources(
            request, search, plan.resource_target, state
        )
        return response(
            "ok",
            f"找到 {len(search.cards)} 筆資料集。",
            state,
            search,
            notices=_version_notices(notices, versions, applied=True),
            plan=plan,
            retrieval_text=retrieval_text,
            followup_notice=followup,
        )

    async def _plain(
        self,
        request,
        request_id,
        deadline,
        start,
        timing,
        reason="none",
        *,
        model_absent=False,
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
        if model_absent:
            message += _plain_condition_omissions(request, original, message)
        return response("degraded", message, search)
