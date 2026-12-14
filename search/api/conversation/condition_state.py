"""Apply search plans and validate the conditions committed for retrieval."""

from dataclasses import dataclass, replace
import re

from pydantic import Field

from search.planning.predicates import MAX_DAY, MIN_DAY, date_bounds

from . import cues, notices as condition_notices, places
from .calendar import (
    english_month_text,
    half_year_reply,
    modified_date_scope,
    range_text,
    references_period,
    stated_civil_periods,
    stated_date_literals,
    stated_month_ranges,
    stated_years,
    without_quantities,
    without_titles,
)
from .contract import (
    MESSAGES,
    ChoiceReply,
    FormatConflict,
    Interval,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
    _civil_bounds,
    _split_clauses,
    unsupported_format_only,
)
from .time import relative_literals, stated_day_offset


@dataclass(frozen=True)
class CommittedSearch:
    plan: TurnPlan
    state: SearchState
    notices: list[str]
    area_omission: str | None = None


class ChoiceTurn(TurnRequest):
    """A verified choice and its required outcome before retrieval."""

    choice: ChoiceReply = Field(exclude=True)


def initial_topic(request):
    return (
        not (request.state.topic or request.pending)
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


def _applied_state(plan, request, response, calendar, time_omission):
    if isinstance(request, ChoiceTurn):
        if (plan.topic or request.state.topic) != request.choice.topic:
            return choice_question(response)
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
        return choice_question(response)
    if (
        calendar is not None
        and not (plan.decisions and plan.decisions.time)
        and (question := date_commit_question(request, state, calendar))
    ):
        if initial_topic(request):
            return _apply_first_turn_time(
                plan, request, calendar, time_omission
            )
        return response(
            "clarification_required", question, reason="ambiguous_time"
        )
    return CommittedSearch(plan, state, [])


def _apply_first_turn_time(plan, request, calendar, time_omission):
    """Commit grounded coverage if there is one usable reading."""
    if interval := closed_replacement_period(request.query, calendar):
        candidate = with_confirmed_time(plan, (interval.start, interval.end))
        state = candidate.apply(request.state)
        if not date_commit_question(request, state, calendar):
            return CommittedSearch(candidate, state, [])
    plan = without_time(plan)
    return CommittedSearch(
        plan, plan.apply(request.state), [time_omission(request)]
    )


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
    text = without_titles(english_month_text(query)[0])
    if calendar.edit_range:
        text = " 到 ".join(calendar.edit_range)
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
    if modified and single_closed_year(time, low, high):
        named = named or f"{time.start[:4]} 年"
        return f"「{named}」應涵蓋哪一段期間？請提供起訖年份。"
    if _narrows_to_closed_period(
        request.state.time, time, (low, high)
    ) and _negated_exclusivity(query):
        named = named or range_text(time.start, time.end)
        return f"「{named}」應涵蓋哪一段期間？請提供起訖日期。"
    return None


def choice_question(response):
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


def keeps_condition(plan, decision):
    return decision.operation == "keep" and (
        plan.action == "refine" or decision.source == "turn"
    )


def commit_search(
    plan,
    request,
    response,
    calendar,
    supports_place,
    *,
    clears_all,
    unavailable,
    time_omission,
) -> CommittedSearch | TurnResponse:
    committed = _applied_state(
        plan, request, response, calendar, time_omission
    )
    if isinstance(committed, TurnResponse):
        return committed
    plan, state = committed.plan, committed.state
    if plan.decisions and plan.decisions.place and not request.map_area:
        area_state = places.decided_place(
            plan,
            request,
            state,
            response,
            supports_place,
            keeps_condition=keeps_condition,
        )
    else:
        area_state = places.legacy_place(
            request,
            state,
            response,
            supports_place,
            clears_all=clears_all,
            unavailable=unavailable,
        )
    if isinstance(area_state, TurnResponse):
        return area_state
    state, area_omission = area_state
    return replace(committed, state=state, area_omission=area_omission)
