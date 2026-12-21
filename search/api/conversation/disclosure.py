"""Check proposed and literal operands against the committed search."""

from pydantic import ValidationError

from search.planning.predicates import MAX_DAY, MIN_DAY, date_bounds

from ..shared.dates import Interval
from . import cues, places
from . import notices as condition_notices
from .calendar_masking import without_quoted_titles
from .check.file_polarity import suffix_names
from .check.time_cues import grounded_interval, time_shape
from .civil_dates import stated_coverage_dates, stated_years
from .commit import (
    _disclosed,
    _omission_category,
    _reported_categories,
    effective_date_bounds,
    merge_disclosure_notices,
    pack_search_notices,
)
from .file_grounding import stated_formats
from .mention_edits import missing_roles
from .notice_codes import NoticeText, join_notices
from .planner_models import TurnPlan
from .time import resolve_relative
from .wire_types import TurnRequest


def read_raw_plan(output):
    try:
        return TurnPlan.model_validate(output)
    except ValidationError:
        return None


def disclose_missing_conditions(state, request, prepared, notices):
    """Compare written conditions with the state returned to the client."""
    if not isinstance(request, TurnRequest):
        return pack_search_notices(notices)
    previous = request.state
    calendar = prepared.calendar
    lower = (
        condition_notices.satisfied_lower_bound(state, calendar, request.query)
        if calendar
        else None
    )
    satisfied = {int(lower)} if lower else set()
    if state.unapplied_time:
        satisfied.update(
            year for _, year in stated_years(state.unapplied_time.text)
        )
    slots = prepared.slots
    labels = condition_notices.stated_condition_labels(
        slots.unassigned_text(state) if slots else request.query,
        state,
        previous,
        satisfied,
        original=slots.query if slots else None,
        format_original=slots.file_residual(slots.query, fields={"extensions"})
        if slots
        else None,
    )
    if slots:
        labels.extend(missing_roles(slots, state))
    labels.extend(missing_stated_places(request.query, state))
    if prepared.raw_plan is not None and not (
        slots and "time" in slots.fields
    ):
        labels.extend(
            _missing_planned_time(prepared.raw_plan, request, state, notices)
        )
    missing = [
        label
        for label in dict.fromkeys(labels)
        if not any(_discloses_operand(label, notice) for notice in notices)
    ]
    return merge_disclosure_notices(notices, missing)


def _discloses_operand(label, notice):
    if "未套用" not in notice:
        return _disclosed_ambiguous_place(label, notice)
    category = _omission_category(label)
    if category and category.startswith(("period_before ", "period_after ")):
        return _disclosed(label, notice) and (
            label in notice or category in _reported_categories((), (notice,))
        )
    if category and category.startswith(
        ("set_coverage_start ", "set_coverage_end ")
    ):
        return label in notice or category in _reported_categories(
            (), (notice,)
        )
    if _file_omission_reported(label, notice):
        return True
    if label.startswith("."):
        return label[1:] in suffix_names(notice)
    if label in stated_formats(label):
        return label in stated_formats(notice)
    return (
        _disclosed(label, notice)
        or _disclosed(condition_notices._omission_label(label), notice)
        or _disclosed_place_alias(label, notice)
        or _disclosed_ambiguous_place(label, notice)
    )


def _file_omission_reported(label, notice):
    key = _file_omission_key(label)
    return key is not None and any(
        _file_omission_key(operand["value"]) == key
        for item in getattr(notice, "items", ())
        if item["code"] == "conditions_omitted"
        for operand in item["params"]["labels"]
    )


def _file_omission_key(label):
    operation, _, operand = (_omission_category(label) or label).partition(" ")
    if operation.endswith(
        ("_extension", "_include_suffix", "_exclude_suffix")
    ):
        return ("extensions", operand.lstrip(".").casefold())
    if operation.endswith("_format"):
        return ("formats", operand.casefold())
    if label.startswith("."):
        return ("extensions", label[1:].casefold())
    if (values := stated_formats(label)) and len(values) == 1:
        return ("formats", next(iter(values)).casefold())
    return None


def _disclosed_ambiguous_place(label, notice):
    return isinstance(notice, NoticeText) and any(
        item.get("code") == "ambiguous_place"
        and item.get("params", {}).get("value") == label
        for item in notice.items
    )


def _disclosed_place_alias(label, notice):
    named = places.stated_places(label, include_excluded=True)
    if not named:
        return False
    reported = places.stated_places(notice, include_excluded=True)
    return any(
        set(keys) & set(other)
        for keys in named.values()
        for other in reported.values()
    )


def _missing_planned_time(plan, request, state, notices):
    if (
        any(
            _reported_code(notice, "lunar_time_unapplied", "time_unapplied")
            for notice in notices
        )
        or cues.before_final_time_clear(request.query) is not None
    ):
        return
    text = without_quoted_titles(request.query)
    if plan.relative_time and plan.relative_time.text in text:
        yield from _missing_relative_time(plan.relative_time, request, state)
    decision = getattr(plan.decisions, "time", None)
    expected = plan.time
    if not (
        expected
        and state.time
        and decision
        and decision.operation in {"set", "relax"}
        and decision.text in text
        and grounded_interval(expected, request.state.time, decision.text)
    ):
        return
    # Ordinary year and open-bound mentions are handled by Read evidence.
    # A written closed operand can still differ from the returned endpoints.
    if expected.start and expected.end and expected.start != expected.end:
        yield from _missing_closed_endpoints(
            expected,
            state.time,
            condition_notices.coverage_text(text, state.topic),
            request.state.time,
        )


def _missing_closed_endpoints(expected, actual, text, previous):
    # A decision quote can name the date but omit its role in the turn.
    if shape := time_shape(text, previous):
        written_interval, _ = shape
        if (
            not written_interval
            or expected.compile() != written_interval.compile()
        ):
            return
    written = {bounds for _, bounds in stated_coverage_dates(text)}
    for name, operation, index in (("start", "起點", 0), ("end", "終點", 1)):
        value = getattr(expected, name)
        current = getattr(actual, name)
        if (
            date_bounds(value)[:2] in written
            and not (
                current
                and date_bounds(value)[index] == date_bounds(current)[index]
            )
            and not condition_notices.names_open_bound(text, value)
        ):
            yield f"設定涵蓋期間{operation}為 {value}"


def _missing_relative_time(relative, request, state):
    context = request.context.model_dump() if request.context else None
    try:
        expected = Interval.model_validate(
            resolve_relative(relative, context, request.query)
        )
    except (ValueError, OverflowError):
        return
    if not state.time or state.time.compile() != expected.compile():
        yield relative.text


def _reported_code(notice, *codes):
    return any(
        item.get("code") in codes for item in getattr(notice, "items", ())
    )


def truthful_search_notices(notices, state, query):
    """Reconcile applied claims with the state returned to the client."""
    checked = []
    for notice in notices:
        if isinstance(notice, NoticeText):
            checked.append(
                join_notices(
                    _truthful_notice_item(item, state, query)
                    for item in notice.items
                )
            )
        else:
            checked.append(notice)
    return pack_search_notices(list(dict.fromkeys(checked)))


def _truthful_notice_item(item, state, query):
    params = item.get("params", {})
    code = item.get("code")
    if code == "range_corrected":
        start, end = params["start"], params["end"]
        if not (
            state.time
            and effective_date_bounds(state.time)
            == (
                date_bounds(start)[0] if start else MIN_DAY,
                date_bounds(end)[1] if end else MAX_DAY,
            )
        ):
            return condition_notices.omitted_notice(
                [condition_notices.period_label(start, end)]
            )
    if code == "applied_area" and (
        not state.place or params["value"] != places.area_label(state.place)
    ):
        value = params["value"]
        if _disclosed_place_alias(value, query):
            return condition_notices.omitted_notice([value])
        return ""
    return NoticeText(item["text"], [item])


def missing_stated_places(query, state):
    mentioned = places.stated_places(query)
    topic = places.stated_places(state.topic, include_excluded=True)
    for name, options in sorted(mentioned.items()):
        if options and not (
            name.casefold() in state.topic.casefold()
            or any(set(options) & set(keys) for keys in topic.values())
            or _has_place(state, options)
        ):
            yield name


def _has_place(state, options):
    anchor = state.place_anchor
    return any(
        key
        and any(
            option == key
            or option.removeprefix("county:") == key.partition(":")[2]
            for option in options
        )
        for key in (state.place, anchor.key if anchor else None)
    )
