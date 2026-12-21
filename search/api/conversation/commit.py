"""Apply search plans and validate the conditions committed for retrieval."""

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from pydantic import Field

from search.catalog.policy import CATALOG_FIELDS
from search.planning.conditions import is_area_preference
from search.planning.predicates import MAX_DAY, MIN_DAY, date_bounds

from ..retrieval.schemas import ExtensionCondition, FormatCondition
from ..shared.dates import Interval
from ..shared.stages import (
    Action,
    ConditionOutcome,
    current_trace,
    record_planning,
)
from . import cues, places
from . import notices as condition_notices
from .calendar import half_year_reply, uncertain_date_text
from .calendar_masking import (
    date_is_title,
    quantity_only_evidence,
    without_quantities,
    without_titles,
)
from .calendar_ranges import english_month_text, range_text
from .check import ConditionResult
from .check.file_polarity import unnamed_file_negation
from .choice_grounding import ChoiceReply
from .civil_dates import (
    CalendarText,
    modified_date_scope,
    references_period,
    stated_civil_periods,
    stated_date_literals,
    stated_month_ranges,
    stated_years,
)
from .condition_edits import choose_formats
from .file_edits import FormatConflict, apply_format_edit
from .file_grounding import (
    _affirmative_format_text,
    _civil_bounds,
    _format_evidence,
    _split_clauses,
    literal_format_patch,
    omitted_file_formats,
    only_file_format,
    stated_formats,
    unsupported_format_only,
)
from .notice_codes import coded, join_notices
from .planner_models import TurnPlan
from .public_replies import MESSAGES
from .time import relative_literals, stated_day_offset
from .turn_replies import TurnResponse
from .wire_types import SearchState, TurnRequest

if TYPE_CHECKING:
    from .extract import TextEvidence, TurnEvidence
    from .mention_edits import SlotEdits


@dataclass(frozen=True)
class PreparedTurn:
    """A search plan and the context needed to apply and execute it."""

    plan: TurnPlan
    english: Sequence[str] = ()
    translate: Callable[[str], Awaitable[tuple[str, ...]]] | None = None
    calendar: CalendarText | None = None
    notices: Sequence[str] = ()
    followup_notice: str | None = None
    file_browse_unverified: bool = False
    switch_topic: bool = False
    conditions_checked: bool = False
    evidence: "TurnEvidence[TextEvidence | None] | None" = None
    raw_plan: TurnPlan | None = None
    slots: "SlotEdits | None" = None


@dataclass(frozen=True)
class CommittedSearch:
    plan: TurnPlan
    state: SearchState
    notices: list[str]
    area_omission: str | None = None
    omissions: tuple[ConditionResult, ...] = ()
    retrieval_topic: str | None = None


class ChoiceTurn(TurnRequest):
    """A verified choice and its required outcome before retrieval."""

    choice: ChoiceReply = Field(exclude=True)


def initial_topic(request):
    return (
        not (request.state.has_search or request.pending)
        and not isinstance(request, ChoiceTurn)
        and not unsupported_format_only(request.query)
        and cues.searchable_clue(request.query)
    )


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


def with_confirmed_time(plan, bounds):
    return TurnPlan.model_validate(
        {
            **without_time(plan).model_dump(),
            "time_op": "set",
            "time": dict(zip(("start", "end"), bounds)),
        }
    )


def pending_half_year(request):
    if request.state.topic and request.pending:
        return half_year_reply(request.pending, request.query)
    return None


_COMPLEX_REPLACEMENT_TIME = re.compile(
    r"不|取消|清除|排除|以前|之[前後后]|以[後后]|"
    r"\b(?:not|before|after|except|excluding|remove|clear)\b",
    re.I,
)


def closed_replacement_period(query, calendar, *, ignore_rolling=False):
    if calendar.reason:
        return None
    if bounds := calendar.assumed_range:
        return Interval(start=bounds[0], end=bounds[1])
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
        start, end = periods.pop()
        # Bare-year ranges can reach this fallback before order is resolved.
        if start <= end:
            return _civil_bounds(start, end)
    return None


def _applied_state(plan, request, prepared, time_omission):
    calendar = prepared.calendar
    if isinstance(request, ChoiceTurn):
        plan = _verified_choice_plan(plan, request)
    plan, omissions = _drop_conflicting_files(plan, request.state)
    labels = _omission_labels(omissions)
    notices: list[str] = (
        [condition_notices.omitted_notice(labels)] if labels else []
    )
    application = plan
    previous = request.state
    if plan.topic and plan.action == Action.NEW_SEARCH:
        if cues.keeps_switch_filters(request.query):
            application = plan.model_copy(update={"action": "refine"})
        elif prepared.switch_topic and (
            previous.time or previous.place or previous.place_anchor
        ):
            application = plan.model_copy(update={"action": "refine"})
            previous = previous.model_copy(
                update={"formats": None, "extensions": None}
            )
    state = application.apply(previous)
    if (
        calendar is not None
        and not (prepared.slots and "time" in prepared.slots.fields)
        and not (plan.decisions and plan.decisions.time)
        and not calendar.reason
        and not date_is_title(request.query)
        and date_commit_question(request, state, calendar)
    ):
        fixed = _apply_first_turn_time(plan, request, calendar, time_omission)
        return replace(
            fixed, notices=[*notices, *fixed.notices], omissions=omissions
        )
    return CommittedSearch(plan, state, notices, omissions=omissions)


def _verified_choice_plan(plan, request):
    try:
        if _matches_choice(request, plan.apply(request.state)):
            return plan
    except FormatConflict:
        pass
    choice = request.choice
    return TurnPlan(
        action="refine" if choice.refine else "new_search",
        topic=choice.topic,
        time_op="keep",
        time=None,
        reason="none",
        formats=choose_formats(request.state, [choice.format])
        if choice.format
        else "keep",
    )


def _drop_conflicting_files(plan, previous):
    base = previous if plan.action == "refine" else SearchState()
    patch, omitted = {}, []
    for name, group, label in (
        ("formats", FormatCondition, "衝突的檔案格式"),
        ("extensions", ExtensionCondition, "衝突的副檔名"),
    ):
        try:
            apply_format_edit(getattr(base, name), getattr(plan, name), group)
        except FormatConflict:
            patch[name] = "keep"
            omitted.append(_omitted(name, [label]))
    return plan.model_copy(update=patch), tuple(omitted)


def carried_time(plan, previous):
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


def replace_plan_topic(plan, topic, *, topic_zh=None):
    return TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "topic": topic,
            "topic_zh": topic_zh,
            "browse": plan.browse and not topic,
        }
    )


def _apply_first_turn_time(plan, request, calendar, time_omission):
    """Commit grounded coverage if there is one usable reading."""
    if interval := closed_replacement_period(request.query, calendar):
        candidate = with_confirmed_time(plan, (interval.start, interval.end))
        state = candidate.apply(request.state)
        if not date_commit_question(request, state, calendar):
            return CommittedSearch(candidate, state, [])
    plan = carried_time(plan, request.state)
    labels = condition_notices.open_bound_labels(request.query)
    if not labels and (text := uncertain_date_text(request.query)):
        labels = [text]
    notice = (
        condition_notices.omitted_notice(labels)
        if labels
        else time_omission(request)
    )
    # The notice renderer describes disjoint periods together.
    notices: list[str] = (
        []
        if condition_notices.cross_period_words(request.query)
        and not request.state.time
        else [notice]
    )
    return CommittedSearch(plan, plan.apply(request.state), notices)


def single_closed_year(time, low, high):
    if not (time and time.start and time.end):
        return False
    return (low, high) == date_bounds(time.start[:4])[:2]


def effective_date_bounds(time):
    return (
        date_bounds(time.start)[0] if time and time.start else MIN_DAY,
        date_bounds(time.end)[1] if time and time.end else MAX_DAY,
    )


def _narrows_to_closed_period(previous, candidate, bounds):
    if previous is None or not (
        candidate and candidate.start and candidate.end
    ):
        return False
    first, last = effective_date_bounds(previous)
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
    half = pending_half_year(request)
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


def date_commit_question(request, state, calendar):
    """Check literal coverage against the actual candidate retrieval bounds."""
    query = calendar.condition_text or places.without_distance(request.query)
    if state.time is None and cues.before_final_time_clear(query) is not None:
        return None
    if calendar.lunar_date and (
        state.unapplied_time or calendar.lunar_fallback_query
    ):
        return None
    text = condition_notices.without_coverage_titles(
        english_month_text(query)[0]
    )
    if calendar.edit_range:
        text = " 到 ".join(filter(None, calendar.edit_range))
    dates = tuple(stated_date_literals(text))
    modified = not calendar.edit_range and modified_date_scope(
        text, [match for match, _ in dates]
    )
    time = state.time
    low, high = effective_date_bounds(time)
    named = "、".join(dict.fromkeys(match[0] for match, _ in dates))
    if (
        dates
        and not condition_notices.satisfied_lower_bound(state, calendar, query)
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
    if time is None or time.start is None or time.end is None:
        return None
    if modified and single_closed_year(time, low, high):
        named = named or f"{time.start[:4]} 年"
        return f"「{named}」應涵蓋哪一段期間？請提供起訖年份。"
    if _narrows_to_closed_period(
        request.state.time, time, (low, high)
    ) and _negated_exclusivity(query):
        named = named or range_text(time.start, time.end)
        return f"「{named}」應涵蓋哪一段期間？請提供起訖日期。"
    return None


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


def keeps_condition(plan, decision):
    return decision.operation == "keep" and (
        plan.action == "refine" or decision.source == "turn"
    )


def commit_search(
    prepared,
    request,
    response,
    supports_place,
    *,
    check_area,
    clears_all,
    unavailable,
    time_omission,
) -> CommittedSearch | TurnResponse:
    committed = _applied_state(prepared.plan, request, prepared, time_omission)
    plan, state = committed.plan, committed.state
    area_state = check_area(
        plan,
        request,
        state,
        response,
        supports_place,
        keeps_condition=keeps_condition,
        clears_all=clears_all,
        unavailable=unavailable,
    )
    if isinstance(area_state, TurnResponse):
        return area_state
    state, area_omission = area_state
    if state.topic != (
        (plan.topic or request.state.topic) if not plan.browse else ""
    ):
        plan = replace_plan_topic(plan, state.topic)
    notices = committed.notices
    omissions = committed.omissions
    if isinstance(area_omission, ConditionResult):
        notices = [
            *notices,
            condition_notices.omitted_notice(area_omission.labels),
        ]
        omissions = (*omissions, area_omission)
        area_omission = None
    elif isinstance(area_omission, places.PlaceNotice):
        notices = [*notices, area_omission.text]
        area_omission = None
    return replace(
        committed,
        plan=plan,
        state=state,
        notices=notices,
        area_omission=area_omission,
        omissions=omissions,
    )


def finish_search(committed, request, calendar, cue_notices, distance_omitted):
    """Report the omissions from the decisions that ran."""
    committed = _with_distance_omission(
        committed, request.query, distance_omitted
    )
    plan, state = committed.plan, committed.state
    area_omission = committed.area_omission
    committed_notices = committed.notices
    decisions = plan.decisions
    lunar_fallback = bool(calendar and calendar.lunar_fallback_query)
    outcomes = _applied_conditions(plan, state, request.state, lunar_fallback)
    outcomes.extend(committed.omissions)
    range_notices = _range_notices(calendar, state.time)
    if decisions:
        omitted, notices = _decision_results(
            plan, state, request, area_omission, lunar_fallback=lunar_fallback
        )
        outcomes.extend(omitted)
        cue_notices = _specific_time_notices(cue_notices, omitted)
        if labels := _undisclosed_labels(omitted, cue_notices):
            notices.append(condition_notices.omitted_notice(labels))
        committed_notices = _literal_omission_notices(
            committed.omissions, omitted, committed_notices, cue_notices
        )
        if decisions.time and decisions.format and decisions.place:
            return _decided_notices(
                calendar,
                cue_notices,
                committed_notices,
                notices,
                range_notices,
            ), outcomes
        cue_notices = (*cue_notices, *notices)
    else:
        legacy = (_omitted("place", [area_omission]),) if area_omission else ()
        committed_notices = _literal_omission_notices(
            committed.omissions, legacy, committed_notices, cue_notices
        )
    notices = _finish_legacy_notices(
        [*cue_notices, *committed_notices],
        committed,
        request,
        calendar,
        range_notices,
        outcomes,
    )
    return notices, outcomes


def merge_disclosure_notices(notices, missing):
    """Give missing operands priority within the four-notice limit."""
    extra = condition_notices.omitted_notice(missing)
    if not extra:
        return pack_search_notices(notices)
    for index, notice in enumerate(notices):
        if merged := condition_notices.merge_omitted_notice(notice, extra):
            return pack_search_notices(
                [merged, *notices[:index], *notices[index + 1 :]]
            )
    return pack_search_notices([extra, *notices])


def pack_search_notices(notices):
    """Keep disclosures first and pack overflow into the last notice."""
    notices = list(filter(None, notices))
    return (
        [*notices[:3], join_notices(notices[3:])]
        if len(notices) > 4
        else notices
    )


def _with_distance_omission(committed, query, distance_omitted):
    distance = condition_notices.DISTANCE_CONDITION
    omission = committed.area_omission
    place = committed.state.place
    # A named area's coverage or ranking does not apply a written radius.
    numeric = places._radius(cues._without_quoted_text(query)) is not None
    if place and (place.startswith("radius:") or not numeric):
        return (
            replace(committed, area_omission=None)
            if omission == distance
            else committed
        )
    if omission == distance or not distance_omitted():
        return committed
    if not omission:
        return replace(committed, area_omission=distance)
    return replace(
        committed,
        omissions=(*committed.omissions, _omitted("place", [distance])),
    )


def _specific_time_notices(cues, omitted):
    if any(result.field == "time" for result in omitted):
        vague = condition_notices.omitted_notice(
            [condition_notices.UNRESOLVED_PERIOD]
        )
        return tuple(notice for notice in cues if notice != vague)
    return cues


def _undisclosed_labels(omitted, cues):
    return [
        label
        for label in _omission_labels(omitted)
        if not any(_disclosed(label, notice) for notice in cues)
    ]


def _disclosed(label, notice):
    if "未套用" not in notice:
        return False
    if label in notice:
        return True
    years = re.findall(r"(?<![0-9])[12]\d{3}(?![0-9])", label)
    return len(years) >= 1 and all(year in notice for year in years)


def _decided_notices(calendar, cues, committed, decisions, ranges):
    carried = (
        notice
        for notice in cues
        if calendar
        and calendar.reason
        or "目前無法依此篩選，未套用" in notice
        or any(
            item["code"] == "conditions_omitted"
            for item in getattr(notice, "items", ())
        )
    )
    return list(dict.fromkeys((*carried, *committed, *decisions, *ranges)))


def _finish_legacy_notices(
    notices,
    committed,
    request,
    calendar,
    range_notices,
    outcomes,
):
    state, decisions = committed.state, committed.plan.decisions
    query = places.without_distance(request.query)
    if not (decisions and decisions.place):
        omitted = _legacy_place_notice(
            notices, state, outcomes, committed.area_omission
        )
        if omitted:
            outcomes.append(omitted)
            notices.append(condition_notices.omitted_notice(omitted.labels))
    if not (decisions and decisions.time):
        notices.extend(_legacy_time_notices(outcomes, calendar))
    if calendar is None:
        return notices
    notices.extend(range_notices)
    query = calendar.condition_text or query
    notices = list(dict.fromkeys(notices))
    if not (decisions and decisions.format):
        notices = condition_notices.named_format_notices(notices, query)
    return condition_notices.add_stated_notices(
        pack_search_notices(notices),
        state,
        calendar,
        query,
        decisions=decisions,
    )


def _literal_omission_notices(omissions, omitted, notices, cues):
    existing = _omission_labels(omitted)
    reported = _reported_categories(existing, (*notices, *cues))
    for notice in (*notices, *cues):
        if "未套用" in notice:
            existing.append(notice)
        for item in getattr(notice, "items", ()):
            if item.get("code") == "ambiguous_place":
                existing.append(item["params"]["value"])
    missing = [
        value
        for value in _omission_labels(omissions)
        if not any(value in item for item in existing)
        and _omission_category(value) not in reported
    ]
    if not missing:
        return notices
    return [*notices, condition_notices.omitted_notice(missing)]


def _reported_categories(labels, notices):
    """Return the omission categories that labels and notices report.

    Spellings of one region, such as 臺灣西部 and 西部, share a category,
    so a literal omission is reported once whatever its spelling.
    """
    reported = set(map(_omission_category, labels))
    reported.update(
        label["value"]
        for notice in notices
        for item in getattr(notice, "items", ())
        if item.get("code") == "conditions_omitted"
        for label in item["params"]["labels"]
        if label["kind"] == "category"
    )
    reported.discard(None)
    return reported


def _omission_category(value):
    (label,) = condition_notices.omission_labels([value])
    return label["value"] if label["kind"] == "category" else None


def _legacy_place_notice(notices, state, outcomes, omission):
    if not state.browse and any(
        result.field == "place"
        and result.outcome is not ConditionOutcome.DROPPED_WITH_NOTICE
        for result in outcomes
    ):
        label = places.area_label(state.place)
        notices.insert(
            0, coded("applied_area", f"已套用地區：{label}。", value=label)
        )
    return _omitted("place", [omission]) if omission else None


def _legacy_time_notices(outcomes, calendar):
    if any(result.outcome is ConditionOutcome.KEYWORD for result in outcomes):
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


def _omitted(field, labels):
    return ConditionResult(
        field, ConditionOutcome.DROPPED_WITH_NOTICE, tuple(labels)
    )


def _omission_labels(results):
    return list(
        dict.fromkeys(
            label
            for result in results
            if result.outcome is ConditionOutcome.DROPPED_WITH_NOTICE
            for label in result.labels
            if label
        )
    )


def _decision_results(plan, state, request, area_omission, *, lunar_fallback):
    decisions = plan.decisions
    unsupported, dates, notices = _decision_time_results(
        plan, state, request, lunar_fallback=lunar_fallback
    )
    omitted = []
    unsupported = [
        label
        for label in unsupported
        if _unapplied_format_edit(label, state, request.state) is not False
        and not _applied_format_specialization(
            request.query, label, state.formats
        )
    ]
    if unsupported:
        omitted.append(_omitted("unsupported", unsupported))
    if any(dates):
        omitted.append(_omitted("time", dates))
    if decisions.format and decisions.format.operation in {"set", "relax"}:
        labels = _unapplied_file_decision(plan, state, request)
        if any(labels):
            omitted.append(_omitted("formats", labels))
    if decisions.place and area_omission:
        omitted.append(_omitted("place", [area_omission]))
    return omitted, notices


def _decision_time_results(plan, state, request, *, lunar_fallback):
    decision = plan.decisions.time
    missing = list(plan.decisions.unsupported)
    if decision is None:
        return missing, [], []
    lunar = state.unapplied_time if plan.time_op == "lunar" else None
    if lunar or lunar_fallback:
        labels = {lunar.text} if lunar else set()
        # An amount misread as a date can still be an explicit numeric limit.
        if not quantity_only_evidence(request.query, decision.text):
            labels.add(decision.text)
        missing = [label for label in missing if label not in labels]
        return missing, [], [MESSAGES["lunar_time_unapplied"]]
    if (
        not plan.period_selection
        and not plan.negated_time
        and decision.operation in {"set", "relax"}
        and not quantity_only_evidence(
            request.query, decision.text, incidental_only=True
        )
        and (
            not state.time
            or plan.time_op == "keep"
            or decision.operation == "relax"
            and state.time == request.state.time
        )
    ):
        return missing, [decision.text], []
    return missing, [], []


def _unapplied_file_decision(plan, state, request):
    decision = plan.decisions.format
    text = decision.text or ""
    if omitted := omitted_file_formats(text):
        return omitted
    if unnamed_file_negation(text) or _file_decision_accounted_for(
        plan, request, state, text
    ):
        return []
    previous = request.state
    if (
        unapplied := _unapplied_format_edit(text, state, previous)
    ) is not None:
        return [text] if unapplied else []
    if decision.operation == "relax":
        before = previous.formats, previous.extensions
        after = state.formats, state.extensions
        return [text] if before == after else []
    present = set()
    if state.formats:
        present.update(state.formats.include + state.formats.exclude)
    if named := stated_formats(text):
        return [text] if named - present else []
    return [text]


def _file_decision_accounted_for(plan, request, state, text):
    return (
        plan.formats != "keep"
        or plan.extensions != "keep"
        or _applied_format_specialization(request.query, text, state.formats)
    )


def _applied_format_specialization(query, quote, formats):
    if not formats:
        return False
    named, alternatives = _format_evidence(_affirmative_format_text(query))
    quoted = stated_formats(quote)
    return bool(
        alternatives
        and quoted
        and quoted <= named | alternatives
        and named <= set(formats.include)
        and (quoted & alternatives or only_file_format(quote))
    )


def _unapplied_format_edit(text, state, previous):
    """Compare only the file groups explicitly edited by the clause."""
    try:
        edit = literal_format_patch(text, previous)
        if edit is None or edit == "keep":
            return None
        expected = apply_format_edit(previous.formats, edit)
    except (FormatConflict, ValueError):
        return True
    groups = ("include", "exclude", "mode")
    if edit != "clear":
        groups = tuple(
            name
            for name in groups
            if getattr(edit, "include" if name == "mode" else name) != "keep"
        )
    return any(
        _file_group_value(expected, name)
        != _file_group_value(state.formats, name)
        for name in groups
        if name != "mode" or expected and expected.include
    )


def _file_group_value(condition, name):
    value = getattr(condition, name, None)
    return value if name == "mode" else frozenset(value or ())


def _applied_conditions(plan, state, previous, lunar_fallback):
    """Describe the conditions in the validated candidate search state."""
    outcomes = []
    for field in ("time", "formats", "extensions", "place", *CATALOG_FIELDS):
        value = getattr(state, field)
        if value is None:
            continue
        if field == "place" and is_area_preference(value):
            outcome = ConditionOutcome.RANK_ONLY
        elif value == getattr(previous, field) and (
            plan.action == Action.CONTINUE or _explicit_keep(plan, field)
        ):
            outcome = ConditionOutcome.KEEP_PREVIOUS
        else:
            outcome = ConditionOutcome.FILTER
        outcomes.append(ConditionResult(field, outcome))
    if state.unapplied_time or lunar_fallback:
        outcomes.append(ConditionResult("time", ConditionOutcome.KEYWORD))
    return outcomes


def _explicit_keep(plan, field):
    key = "format" if field in {"formats", "extensions"} else field
    decision = getattr(plan.decisions, key, None)
    return decision is not None and keeps_condition(plan, decision)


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


def clear_all_notice(previous):
    removed = "、".join(
        label
        for field, label in _CLEARED_CONDITIONS
        if getattr(previous, field)
    )
    return coded(
        "conditions_cleared",
        f"已清除的條件：{removed}。" if removed else "目前沒有已套用的條件。",
        labels=[
            {"kind": "category", "value": field}
            for field, _ in _CLEARED_CONDITIONS
            if getattr(previous, field)
        ],
    )


def plain_search(text, previous, reason):
    message = MESSAGES["degraded" if reason == "none" else reason]
    dropped = [
        _omitted(field, ["年份或時間範圍" if field == "time" else label])
        for field, label in _CLEARED_CONDITIONS
        if getattr(previous, field)
    ]
    if labels := _omission_labels(dropped):
        message += f"上一輪的{'、'.join(labels)}沒有沿用。"
    message += "如需套用條件，請使用條件列。"
    return (
        SearchState(topic=text),
        coded(
            "degraded" if reason == "none" else reason,
            message,
            labels=list(condition_notices.omission_labels(labels)),
        ),
        dropped,
    )


def record_search_commit(reply, committed, previous, outcomes):
    if current_trace.get() is None or reply.status != "ok":
        return
    if reply.state != committed.state:
        # A catalog selection may replace the search prepared for retrieval.
        outcomes = [
            *_applied_conditions(reply.plan, reply.state, previous, False),
            *(
                result
                for result in outcomes
                if result.outcome is ConditionOutcome.DROPPED_WITH_NOTICE
            ),
        ]
    record_commit(reply.plan.action, reply.state, outcomes)


def record_commit(action, state, results):
    if current_trace.get() is None:
        return
    outcomes = {}
    for result in results:
        values = outcomes.setdefault(result.field, [])
        if result.outcome not in values:
            values.append(result.outcome)
    record_planning(
        "Commit",
        {
            "action": action,
            "has_topic": bool(state.topic),
            "browse": state.browse,
            "outcomes": outcomes,
        },
    )
