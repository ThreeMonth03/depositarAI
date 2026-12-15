"""Check proposed time conditions against Read evidence and prior state."""

from dataclasses import dataclass

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from . import ConditionOutcome
from .. import decision_evidence, extract
from ..calendar import (
    covering_range,
    period_touches,
    coverage_cutoff,
    coverage_start,
    date_edit_text,
    exclusion_lower_bound,
    quantity_only_evidence,
    time_qualifier,
)
from ..condition_state import (
    carried_time,
    keeps_condition,
    with_confirmed_time,
    without_time,
)
from ..contract import MESSAGES, Interval, LunarTime, TurnPlan, TurnResponse
from ..time import resolve_relative


def _relative_plan(request, plan, calendar, text, relative_cues, response):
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
                text.temporal_query,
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
        explicit_clear = plan.time_op == "clear" and text.explicit_time_clear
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


def _civil_interval(request, plan, calendar, text, dates, relative_cues):
    if plan.lunar_time or relative_cues:
        return None
    if calendar.edit_range:
        start, end = calendar.edit_range
        return Interval(start=start, end=end)
    previous = request.state.time if plan.action == "refine" else None
    if previous is not None:
        if refined := _refined_civil_interval(
            request, plan, previous, text, dates
        ):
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


def _refined_civil_interval(request, plan, previous, text, dates):
    added = extract.read_value(dates.added_period)
    if added is not None and period_touches(previous, added):
        start, end = covering_range(previous, added)
        return Interval(start=start, end=end)
    if request.pending or plan.time_op == "clear":
        return None
    ranges = text.refinement_ranges
    if len(ranges) == 1:
        (bounds,) = ranges
        return Interval(start=bounds[0], end=bounds[1])
    return None


def _literal_lunar_time(text):
    if text is None:
        return None
    try:
        lunar = LunarTime(calendar="lunar", text=text)
    except ValidationError:
        return None
    return lunar if lunar.text == text else None


def _calendar_plan(
    request,
    planning_request,
    plan,
    calendar,
    text,
    dates,
    relative_cues,
    response,
):
    """Keep lunar grounding and exact civil correction in order."""
    if calendar.lunar_date and plan.time_op == "set":
        if (lunar := _literal_lunar_time(text.literal_lunar)) is None:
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
        interval = _civil_interval(
            request, plan, calendar, text, dates, relative_cues
        )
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


def _retained_time(request, plan, calendar, dates):
    """Keep committed time on refinements with no time wording."""
    if (
        plan.action != "refine"
        or plan.time_op in {"keep", "clear"}
        or dates.relative
        or calendar.lunar_date
        or dates.time_wording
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


def _ungrounded_time(interval, request, dates):
    """Check each effective bound at the same precision used in retrieval."""
    committed = request.state.time
    stated = extract.read_value(dates.coverage_bounds)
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


def checked_model_clear(plan, request, waived, text: extract.TextEvidence):
    if (
        plan.time_op == "clear"
        and not waived
        and not text.grounds_time_clear(plan.time_clear_text)
    ):
        return carried_time(plan, request.state).model_copy(
            update={"time_clear_text": None}
        )
    return plan.model_copy(update={"time_clear_text": None})


def initial_explicit_range(calendar, text: extract.TextEvidence):
    """Prefer one explicit range when a first turn also asks for recency."""
    if not calendar.reason and text.initial_topic and text.rolling_only:
        return text.closed_period(calendar, ignore_rolling=True)
    return None


def _bounds_from_quantities(interval, request, dates):
    if request.pending:
        return False
    if dates.time_wording:
        return False
    years = {value[:4] for value in (interval.start, interval.end) if value}
    return bool(years) and years <= dates.quantity_years


def _check_time(plan, request, inputs, confirmed, response, time_omission):
    planning_request, calendar = inputs.request, inputs.calendar
    text = inputs.evidence
    dates = extract.read_value(text.dates)
    relative_cues = dates.relative
    if bounds := confirmed or extract.read_value(dates.pending_half_year):
        return with_confirmed_time(plan, bounds), []
    if interval := initial_explicit_range(calendar, text):
        plan = with_confirmed_time(plan, (interval.start, interval.end))
        return plan, [time_omission(request)]
    if extract.read_value(inputs.evidence.clauses).carries_time:
        return carried_time(plan, request.state), []
    if dates.before_final_clear is not None and (
        dates.english_month
        or not calendar.reason
        and extract.read_value(dates.exclusion_lower_bound)
    ):
        return without_time(plan), []
    retained = _retained_time(request, plan, calendar, dates)
    notices = []
    if (
        retained is not plan
        and plan.time
        and request.state.time
        and extract.read_value(text.raw_time_wording)
    ):
        notices.append(MESSAGES["time_edit_unapplied"])
    plan = _relative_plan(
        request, retained, calendar, text, relative_cues, response
    )
    if isinstance(plan, TurnResponse):
        return plan
    adapted = _calendar_plan(
        request,
        planning_request,
        plan,
        calendar,
        text,
        dates,
        relative_cues,
        response,
    )
    if isinstance(adapted, TurnResponse):
        return adapted
    plan, civil, calendar_notices = adapted
    if (
        plan.time
        and not (civil or relative_cues)
        and _ungrounded_time(plan.time, request, dates)
    ):
        if _bounds_from_quantities(plan.time, request, dates):
            plan = plan.model_copy(update={"time_op": "keep", "time": None})
            return plan, notices
        return response(
            "clarification_required",
            MESSAGES["time_not_stated"],
            reason="unsupported_condition",
        )
    return plan, notices + calendar_notices


def _checked_decision_time(
    plan, request, inputs, confirmed, response, time_omission
):
    decision = plan.decisions.time
    if plan.period_selection is not None:
        return without_time(plan), []
    if keeps_condition(plan, decision):
        return carried_time(plan, request.state), []
    if decision.operation in {"keep", "clear"}:
        return without_time(plan), []
    if plan.time and plan.time.role != "coverage":
        return without_time(plan), []
    if inputs.calendar.lunar_date and plan.time_op == "set":
        return _apply_decision_time(
            plan, request, inputs, confirmed, response, time_omission
        )
    sources = (inputs.evidence, inputs.planner_text)
    if operand := _decided_date(sources, decision.text or ""):
        candidate = with_confirmed_time(plan, (operand.start, operand.end))
        return _accepted_time_change(candidate, plan, request.state), []
    if time_qualifier(
        date_edit_text(decision.text)
    ) and not extract.committed_year(request.state.time):
        return response(
            "clarification_required",
            MESSAGES["ambiguous_time"],
            reason="ambiguous_time",
        )
    if plan.time_op == "keep":
        return without_time(plan), []
    if plan.time_op == "set" and not _stated_time_operand(
        sources, decision.text or ""
    ):
        return without_time(plan), []
    return _apply_decision_time(
        plan, request, inputs, confirmed, response, time_omission
    )


def _apply_decision_time(
    plan, request, inputs, confirmed, response, time_omission
):
    checked = _check_time(
        plan, request, inputs, confirmed, response, time_omission
    )
    if isinstance(checked, TurnResponse):
        return checked
    candidate, time_notices = checked
    return (
        _accepted_time_change(candidate, plan, request.state),
        time_notices,
    )


def _decided_date(sources, text):
    return next(
        (
            operand
            for source in sources
            if (operand := source.date_operand(text))
        ),
        None,
    )


def _stated_time_operand(sources, text):
    return any(
        literal in text
        for source in sources
        for literal in source.coverage_date_literals()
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


def _recover_coverage_year(plan, request, planner_text, calendar, dates):
    if calendar.edit_range or plan.period_selection:
        return None
    year = planner_text.explicit_coverage_year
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
            or _ungrounded_time(plan.time, request, dates)
            or decision
            and quantity_only_evidence(request.query, decision.text)
        )
    ):
        return year
    return None


def _checked_time(
    plan,
    request,
    inputs,
    confirmed,
    response,
    limits,
    time_omission,
    date_omission,
):
    calendar = inputs.calendar
    if limits.time:
        return limits.apply(plan, request.state), []
    if calendar.reason:
        return carried_time(plan, request.state), [
            date_omission(calendar, request.query),
        ]
    if bounds := confirmed or calendar.assumed_range:
        return with_confirmed_time(plan, bounds), []
    if year := _recover_coverage_year(
        plan,
        request,
        inputs.planner_text,
        calendar,
        extract.read_value(inputs.evidence.dates),
    ):
        return with_confirmed_time(plan, (year.start, year.end)), []
    checked = (
        _checked_decision_time(
            plan, request, inputs, confirmed, response, time_omission
        )
        if plan.decisions and plan.decisions.time
        else _checked_legacy_time(
            plan, request, inputs, confirmed, response, limits, time_omission
        )
    )
    if not isinstance(checked, TurnResponse):
        return checked
    notice = (
        ([time_omission(request)] if inputs.evidence.has_raw_time else [])
        if checked.message == MESSAGES["time_not_stated"]
        else [time_omission(request)]
    )
    return carried_time(plan, request.state), notice


def _checked_legacy_time(
    plan, request, inputs, confirmed, response, limits, time_omission
):
    checked = _check_time(
        plan, request, inputs, confirmed, response, time_omission
    )
    if isinstance(checked, TurnResponse):
        if limits.active:
            return carried_time(plan, request.state), []
        return checked
    plan, time_notices = checked
    return plan, time_notices


def _era_only(request, text):
    return (
        not request.pending
        and bool(extract.read_value(text.clauses).historic_eras)
        and not extract.read_value(text.dates).time_wording
        and not extract.read_value(text.raw_relative)
    )


def historical_plan(plan, request, text):
    if not _era_only(request, text):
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


def keep_decided_time(original, legacy):
    """Keep the grounded time operands across a legacy subject repair."""
    if not (original.decisions and original.decisions.time):
        return legacy
    return legacy.model_copy(
        update={
            name: getattr(original, name)
            for name in decision_evidence.DECISION_OPERANDS["time"]
        }
    )


@dataclass(frozen=True)
class CheckedTime:
    plan: TurnPlan
    outcomes: tuple[ConditionOutcome, ...]
    notices: list[str]


def _time_outcome(plan, previous):
    if plan.time_op == "keep":
        if plan.action == "refine" and (
            previous.time or previous.unapplied_time
        ):
            return ConditionOutcome.KEEP_PREVIOUS
        return ConditionOutcome.NONE
    if plan.time_op == "clear":
        return ConditionOutcome.CLEARED
    if plan.lunar_time:
        if plan.lunar_time == previous.unapplied_time:
            return ConditionOutcome.KEEP_PREVIOUS
        return ConditionOutcome.KEYWORD
    if plan.time:
        if plan.time == previous.time:
            return ConditionOutcome.KEEP_PREVIOUS
        return ConditionOutcome.FILTER
    return ConditionOutcome.NONE


def check_time(
    plan,
    request,
    inputs,
    confirmed,
    response,
    limits,
    time_omission,
    date_omission,
) -> CheckedTime:
    """Check time while preserving the operands and notices for Commit.

    Outcomes record the checked condition followed by any omitted edit.
    A dropped edit can accompany a retained condition or a new filter.
    """
    checked, notices = _checked_time(
        plan,
        request,
        inputs,
        confirmed,
        response,
        limits,
        time_omission,
        date_omission,
    )
    outcome = _time_outcome(checked, request.state)
    if notices:
        omitted = (ConditionOutcome.DROPPED_WITH_NOTICE,)
        outcomes = (
            omitted
            if outcome is ConditionOutcome.NONE
            else (outcome, *omitted)
        )
    else:
        outcomes = (outcome,)
    return CheckedTime(checked, outcomes, notices)


def date_and_format_patch(text: extract.TextEvidence, calendar):
    interval = text.closed_period(calendar)
    return {
        "time_op": "set" if interval else "keep",
        "time": interval,
        "lunar_time": None,
        "relative_time": None,
        "period_selection": None,
        "time_clear_text": None,
    }
