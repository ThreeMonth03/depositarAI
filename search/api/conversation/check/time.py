"""Check proposed time conditions against Read evidence and prior state."""

import re
from dataclasses import replace

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from ...shared.dates import Interval
from .. import cues, extract, notices
from ..calendar import closed_range_edit, literal_interval
from ..calendar_masking import quantity_only_evidence
from ..calendar_ranges import (
    covering_range,
    excluded_range_label,
    period_touches,
    stated_range_parts,
)
from ..civil_dates import (
    coverage_cutoff,
    coverage_start,
    date_edit_text,
    exclusion_lower_bound,
    modified_date_scope,
    stated_coverage_dates,
    stated_date_literals,
    time_qualifier,
)
from ..commit import (
    carried_time,
    effective_date_bounds,
    keeps_condition,
    pending_half_year,
    single_closed_year,
    with_confirmed_time,
    without_time,
)
from ..file_grounding import carries_time
from ..planner_models import TurnPlan
from ..public_replies import MESSAGES
from ..time import (
    literal_named_year,
    literal_spec,
    named_years,
    relative_literals,
    resolve_relative,
    stated_open_year,
)
from ..turn_replies import TurnResponse
from ..wire_types import LunarTime
from . import evidence as decision_evidence
from .time_cues import (
    BOUND_EDIT,
    abbreviated_period,
    checked_closed_interval,
    endpoint_interval,
    grounded_interval,
    matches_filled_period,
    negated_range,
    stated_interval,
    time_shape,
    time_shape_label,
    unwritten_interval,
)

_KEEP_WHOLE_YEAR = re.compile(
    r"(?:仍|繼續|继续)?\s*(?:保留|沿用|維持|维持)\s*"
    r"(?:原本的?)?\s*(?:全年|整年)(?:\s*(?:[範范][圍围]|期間|期间))?"
)


def literal_time_patch(clause, previous):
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


_UNSAFE_PERIOD_EDIT = re.compile(
    r"\b(?:overlap(?:s|ping)?|disjoint|separate (?:coverage |date )?window|"
    r"(?:extend|expand|adjust|broaden|include|incorporate|bring in|take in)"
    r"\b.{0,55}\b(?:coverage|period|date range|observations from))\b"
    r"|重[疊叠]|交[集疊叠]|不相[連连]|(?:涵[蓋盖]|期間|範圍).{0,12}"
    r"(?:往[前後后]|納[入进進]|延[長长伸]|追加|一併|一起算)",
    re.I,
)


_REFERENTIAL_YEAR = re.compile(
    r"(?:only\s+)?(?:the\s+)?ones\s+from\s+([12]\d{3})[\s.!?]*$", re.I
)


def checked_coverage_edit(query, previous):
    target = cues.switch_operand(query) or ""
    if previous and (match := _REFERENTIAL_YEAR.fullmatch(target)):
        return Interval(start=match[1], end=match[1]), query
    return coverage_edit_guard(query, previous)


def coverage_edit_guard(query, previous):
    """Return a checked single-bound edit or the unrepresentable clause."""
    for clause in extract.query_clauses(query):
        if match := BOUND_EDIT.fullmatch(clause):
            return endpoint_interval(match, previous), clause
        added = extract.added_period(clause)
        if not added and extract._ADDED_TIME.fullmatch(clause):
            added = next(
                (bounds for _, _, bounds in stated_range_parts(clause)), None
            )
        if added and previous:
            if not period_touches(previous, added):
                return None, clause
            start, end = covering_range(previous, added)
            return Interval(start=start, end=end), clause
        if _UNSAFE_PERIOD_EDIT.search(clause) and (
            re.search(r"(?<!\d)[12]\d{3}(?!\d)", clause)
            or extract.time_wording(clause)
        ):
            return None, clause
    return None


def _commit_period(request, plan, before, proposed, calendar):
    query = request.query
    if edit := checked_coverage_edit(query, before):
        interval, clause = edit
        return interval or before, None if interval else clause
    if cues.before_final_time_clear(query) is not None or any(
        cues.grounds_time_clear(query, clause)
        for clause in extract.query_clauses(query)
    ):
        return None, None
    if proposed is None:
        missed = named_years(query) if not request.state.has_search else []
        return before, "、".join(missed) or None
    if bounds := calendar.assumed_range or pending_half_year(request):
        return Interval(start=bounds[0], end=bounds[1]), None
    if proposed == before:
        return before, None
    return _checked_endpoints(request, plan, before, proposed, calendar), None


def _checked_endpoints(request, plan, before, proposed, calendar):
    text = extract.read_text(request)
    dates = extract.read_planning_value(text.dates)
    if dates.relative:
        return proposed
    if not (proposed.start and proposed.end):
        literals = [match for match, _ in stated_date_literals(calendar.query)]
        if modified_date_scope(calendar.query, literals):
            return proposed
    interval = _civil_interval(request, plan, calendar, text, ())
    if interval:
        return interval
    periods = extract.read_planning_value(dates.coverage_bounds)
    return _grounded_endpoints(before, proposed, periods)


def _grounded_endpoints(previous, proposed, periods):
    endpoints = []
    for index, field in enumerate(("start", "end")):
        candidate = getattr(proposed, field)
        if candidate and any(
            date_bounds(candidate)[index] == bounds[index]
            for bounds in periods
        ):
            endpoints.append(candidate)
        else:
            endpoints.append(getattr(previous, field, None))
    if not any(endpoints):
        return None
    try:
        return Interval(start=endpoints[0], end=endpoints[1])
    except ValidationError:
        return previous


def commit_coverage(request, plan, before, proposed, calendar):
    """Check changed endpoints and retain coverage on unresolved edits."""
    calendar = calendar or extract.calendar_for_search(request.query)
    if calendar.excluded_range:
        return before, [excluded_range_label(calendar.excluded_range)]
    if (
        plan.lunar_time
        or plan.period_selection
        or calendar.lunar_fallback_query
    ):
        return proposed, []
    expected, omission = _commit_period(
        request, plan, before, proposed, calendar
    )
    if expected == proposed or omission:
        return expected, [omission] if omission else []
    labels = []
    for field, label in (("start", "起點"), ("end", "終點")):
        value = getattr(proposed, field, None)
        prior = getattr(before, field, None)
        retained = getattr(expected, field, None)
        if value != retained and value != prior:
            labels.append(
                f"設定涵蓋期間{label}為 {value}"
                if value
                else f"清除涵蓋期間{label} {prior}"
            )
    return expected, labels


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


def _civil_interval(request, plan, calendar, text, relative_cues):
    if plan.lunar_time or relative_cues:
        return None
    if bounds := calendar.edit_range or _initial_open_year(
        plan, request, calendar
    ):
        start, end = bounds
        return Interval(start=start, end=end)
    previous = request.state.time if plan.action == "refine" else None
    if previous is not None:
        if refined := _refined_civil_interval(request, plan, previous, text):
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


def _can_recover_year(plan, query):
    decision = plan.decisions.time if plan.decisions else None
    return not plan.period_selection and (
        decision is None
        or decision.operation == "keep"
        or decision.operation == "clear"
        and not cues.grounds_time_clear(query, decision.text)
    )


def _initial_open_year(plan, request, calendar):
    if not (
        request.state.has_search
        or request.pending
        or calendar.lunar_date
        or plan.time_op != "keep"
    ):
        return stated_open_year(calendar.query)
    return None


def _refined_civil_interval(request, plan, previous, text):
    # Civil refinement reads the addition inside the calendar error handler.
    added = text.added_period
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
            request, plan, calendar, text, relative_cues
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
    stated = extract.read_planning_value(dates.coverage_bounds)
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
    dates = extract.read_planning_value(text.dates)
    relative_cues = dates.relative
    if bounds := confirmed or extract.read_planning_value(
        dates.pending_half_year
    ):
        return with_confirmed_time(plan, bounds), []
    if interval := initial_explicit_range(calendar, text):
        plan = with_confirmed_time(plan, (interval.start, interval.end))
        return plan, [time_omission(request)]
    if extract.read_planning_value(inputs.evidence.clauses).carries_time:
        return carried_time(plan, request.state), []
    if dates.before_final_clear is not None and (
        dates.english_month
        or not calendar.reason
        and extract.read_planning_value(dates.exclusion_lower_bound)
    ):
        return without_time(plan), []
    retained = _retained_time(request, plan, calendar, dates)
    notices = []
    if (
        retained is not plan
        and plan.time
        and request.state.time
        and text.time_wording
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
    if keeps_condition(plan, decision) or (
        plan.action == "new_search"
        and plan.time
        and plan.time == request.state.time
        and decision.operation == "set"
    ):
        return carried_time(plan, request.state), []
    if decision.operation == "clear":
        if inputs.evidence.grounds_time_clear(decision.text):
            return without_time(plan), []
        return carried_time(plan, request.state), []
    if decision.operation == "keep":
        return carried_time(plan, request.state), []
    if inputs.calendar.lunar_date and plan.time_op == "set":
        return _apply_decision_time(
            plan, request, inputs, confirmed, response, time_omission
        )
    quote = decision.text or ""
    if plan.time and (
        bounds := grounded_interval(plan.time, request.state.time, quote)
    ):
        candidate = with_confirmed_time(plan, bounds)
        return _accepted_time_change(candidate, plan, request.state), []
    if plan.time_op == "keep":
        return _recover_decision_period(plan, request, inputs, quote, response)
    return _apply_decision_time(
        plan, request, inputs, confirmed, response, time_omission
    )


def _recover_decision_period(plan, request, inputs, quote, response):
    if time_qualifier(date_edit_text(quote)) and not extract.committed_year(
        request.state.time
    ):
        return response(
            "clarification_required",
            MESSAGES["ambiguous_time"],
            reason="ambiguous_time",
        )
    for source in (inputs.evidence, inputs.planner_text):
        if operand := source.date_operand(quote):
            return with_confirmed_time(plan, (operand.start, operand.end)), []
    if re.fullmatch(r"[12]\d{3}\s*年?", quote) and re.search(
        r"\bcoverage\s+(?:in|during)\s+", request.query, re.I
    ):
        year = quote[:4]
        return with_confirmed_time(plan, (year, year)), []
    return carried_time(plan, request.state), []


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
    if year is None:
        return first_turn_named_year(plan, request, planner_text, calendar)
    if plan.time_op == "keep":
        return year
    decision = getattr(plan.decisions, "time", None)
    if decision and decision.operation == "relax":
        return None
    if plan.time and (
        _ungrounded_time(plan.time, request, dates)
        or decision
        and quantity_only_evidence(request.query, decision.text)
    ):
        return year
    return None


def first_turn_named_year(plan, request, text, calendar):
    if (
        request.state.has_search
        or plan.time_op != "keep"
        or not _can_recover_year(plan, request.query)
        or calendar.lunar_date
        or text.explicit_time_clear
        or request.context is None
    ):
        return None
    bounds = literal_named_year(request.query, request.context.model_dump())
    return Interval.model_validate(bounds) if bounds else None


def check_time(
    plan,
    request,
    inputs,
    confirmed,
    response,
    limits,
    time_omission,
    date_omission,
):
    """Check time and return the plan and notices for Commit."""
    calendar = inputs.calendar
    if limits.time:
        return limits.apply(plan, request.state), []
    if plan.time and plan.time.role != "coverage":
        return _non_coverage_time(plan, request, time_omission)
    if checked := _checked_time_cues(plan, request, inputs, calendar):
        return checked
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
        extract.read_planning_value(inputs.evidence.dates),
    ):
        return with_confirmed_time(plan, (year.start, year.end)), []
    if checked := _check_absolute_interval(plan, request, inputs):
        return checked
    if interval := _untouched_switch_period(plan, request, inputs, calendar):
        return with_confirmed_time(plan, (interval.start, interval.end)), []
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


def _check_absolute_interval(plan, request, inputs):
    calendar = inputs.calendar
    if not plan.time or calendar.lunar_date or calendar.edit_range:
        return None
    evidence = inputs.evidence
    decision = getattr(plan.decisions, "time", None)
    query = evidence.temporal_query
    if bounds := stated_interval(query):
        candidate, missed = checked_closed_interval(plan, request, bounds)
        if decision:
            candidate = _accepted_time_change(candidate, plan, request.state)
        return candidate, missed
    if not decision or not decision.text:
        return None
    quote = decision.text
    if quantity_only_evidence(request.query, quote):
        return carried_time(plan, request.state), []
    if not evidence.has_raw_time or not (
        extract.time_wording(quote) or re.search(r"[12]\d{3}", quote)
    ):
        return unwritten_interval(plan, request, quote)
    return None


def _non_coverage_time(plan, request, time_omission):
    decision = getattr(plan.decisions, "time", None)
    omitted = [] if decision else [time_omission(request)]
    return carried_time(plan, request.state), omitted


def _untouched_switch_period(plan, request, inputs, calendar):
    if (
        plan.time_op in {"keep", "clear"}
        and plan.action == "new_search"
        and not inputs.evidence.initial_topic
        and not inputs.evidence.explicit_time_clear
    ):
        return _switch_literal_period(request, calendar)
    return None


def _checked_time_cues(plan, request, inputs, calendar):
    query = inputs.evidence.temporal_query
    if calendar.lunar_date or plan.lunar_time or plan.period_selection:
        return None
    if cues.before_final_time_clear(query) is not None:
        return without_time(plan), []
    if omitted := negated_range(query, plan):
        plan = carried_time(plan, request.state).model_copy(
            update={"negated_time": True}
        )
        return plan, [notices.omitted_notice([omitted])]
    if plan.time_op == "clear" and inputs.evidence.explicit_time_clear:
        return plan, []
    if calendar.excluded_range or exclusion_lower_bound(calendar):
        return None
    context = request.context.model_dump() if request.context else None
    if bounds := literal_named_year(query, context):
        return with_confirmed_time(plan, (bounds["start"], bounds["end"])), []
    if not plan.relative_time and (phrases := _calendar_year_phrases(query)):
        return carried_time(plan, request.state), [
            notices.omitted_notice(phrases)
        ]
    if absolute := _checked_absolute_plan(plan, request.query, query):
        return absolute, []
    if calendar.reason:
        return None
    return _checked_period_shape(plan, request, query)


def _referential_year(query):
    match = _REFERENTIAL_YEAR.fullmatch(cues.switch_operand(query) or "")
    return match[1] if match else None


def _checked_absolute_plan(plan, original, temporal):
    if year := _referential_year(original):
        return with_confirmed_time(plan, (year, year))
    return (
        plan if plan.time and abbreviated_period(plan.time, temporal) else None
    )


def confirmed_referential_calendar(calendar, plan, query):
    year = _referential_year(query)
    if year and plan.time and (plan.time.start, plan.time.end) == (year, year):
        return replace(calendar, edit_range=(year, year))
    return calendar


def _calendar_year_phrases(query):
    phrases = []
    for phrase in relative_literals(query):
        try:
            if literal_spec(phrase)[:2] == ("calendar", "year"):
                phrases.append(phrase)
        except ValueError:
            continue
    return phrases


def _checked_period_shape(plan, request, query):
    if shape := time_shape(query, request.state.time):
        interval, _ = shape
        if (
            interval
            and interval.end
            and len(interval.end) == 10
            and not getattr(plan.decisions, "time", None)
        ):
            # The legacy calendar distinguishes a new cutoff from an
            # endpoint edit of an existing interval.
            return None
        return _match_period_shape(plan, request.state, shape)
    if edit := checked_coverage_edit(query, request.state.time):
        interval, clause = edit
        if interval:
            if plan.time and plan.time.compile() == interval.compile():
                return plan, []
            if plan.time and grounded_interval(
                plan.time, request.state.time, query
            ):
                return None
            return with_confirmed_time(
                plan, (interval.start, interval.end)
            ), []
        return carried_time(plan, request.state), [
            notices.other_clause_notice([clause])
        ]
    return None


def _match_period_shape(plan, state, shape):
    expected, clause = shape
    if expected and plan.time_op == "keep":
        return with_confirmed_time(plan, (expected.start, expected.end)), []
    if expected and plan.time and matches_filled_period(plan.time, expected):
        plan = with_confirmed_time(plan, (expected.start, expected.end))
        if (
            getattr(getattr(plan.decisions, "time", None), "operation", None)
            == "relax"
        ):
            return _accepted_time_change(plan, plan, state), []
        return plan, []
    return carried_time(plan, state), [
        notices.omitted_notice(
            [time_shape_label(expected, state.time, clause)]
        )
    ]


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
        and bool(extract.read_planning_value(text.clauses).historic_eras)
        and not extract.read_planning_value(text.dates).time_wording
        and not extract.read_planning_value(text.raw_relative)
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


def date_and_format_patch(text: extract.TextEvidence, calendar, named_year):
    bounds = (
        stated_open_year(calendar.query)
        if not (calendar.reason or calendar.lunar_date)
        else None
    )
    interval = (
        Interval(start=bounds[0], end=bounds[1])
        if bounds
        else named_year
        or text.closed_period(calendar)
        or text.whole_date_operand
    )
    if not (interval or calendar.reason):
        ranges = tuple(stated_range_parts(calendar.query))
        if len(ranges) == 1 and (bounds := ranges[0][2]):
            start, end = bounds
            if date_bounds(start)[0] <= date_bounds(end)[1]:
                interval = Interval(start=start, end=end)
    return {
        "time_op": "set" if interval else "keep",
        "time": interval,
        "lunar_time": None,
        "relative_time": None,
        "period_selection": None,
        "time_clear_text": None,
    }


def _switch_literal_period(request, calendar):
    if calendar.reason or calendar.excluded_range:
        return None
    query = calendar.query
    if not tuple(stated_coverage_dates(query)):
        return None
    if period := extract.literal_search_time(query, request, calendar):
        return period
    ranges = tuple(stated_range_parts(query))
    if len(ranges) == 1 and (bounds := ranges[0][2]):
        start, end = bounds
        try:
            return Interval(start=start, end=end)
        except ValidationError:
            return None
    return None


def reconcile_period(request, plan, proposed):
    """Apply switch operands and name remaining literal coverage omissions."""
    query = request.query
    calendar = extract.calendar_for_search(query)
    if (
        cues.before_final_time_clear(query) is not None
        or calendar.excluded_range
        or calendar.lunar_date
        or plan.period_selection
    ):
        return proposed, []
    decision = getattr(plan.decisions, "time", None)
    if (
        plan.action == "new_search"
        and plan.time_op == "keep"
        and (decision is None or decision.operation in {"keep", "clear"})
    ):
        proposed = _switch_literal_period(request, calendar) or proposed
    return proposed, _unapplied_periods(query, proposed)


def _unapplied_periods(query, proposed):
    low, high = effective_date_bounds(proposed)
    return [
        match[0]
        for match, (start, end) in stated_coverage_dates(query)
        if proposed is None or not (low <= start and end <= high)
    ]
