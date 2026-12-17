"""Check place and distance against the selected wording and prior place."""

from search.catalog.query import MAX_QUERY_CHARS

from .. import cues, extract, periods, places
from ..commit import ChoiceTurn, carried_time, replace_plan_topic
from ..contract import TurnPlan, TurnRequest
from ..decisions import PlaceAnchor
from ..extract import read_planning_value as _read_value
from . import evidence as decision_evidence


def record_anchor_patch(plan, planning_request):
    place = plan.decisions.place
    if place and place.reference == "record":
        return {
            "place_evidence": decision_evidence.record_place_evidence(
                place, planning_request
            )
        }
    return {}


def keep_nearby_refinement(
    plan, request, raw, clauses: extract.ClauseEvidence
):
    """A bare place change has no new time or file conditions."""
    if (
        isinstance(plan, TurnPlan)
        and request.state.topic
        and not request.pending
        and request.query != raw.query
        and clauses.place_replacement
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


def preserve_search_subject(request, plan, text: extract.TextEvidence):
    if isinstance(request, ChoiceTurn) or request.pending:
        return plan
    query, previous = request.query, request.state.topic
    topic = plan.topic
    if previous and (update := _read_value(text.area_update)):
        topic = places.area_update_topic(query, previous, topic, update)
        plan = plan.model_copy(update={"action": "refine"})
    elif previous and (plan.time_op == "set" or plan.formats != "keep"):
        if updated := _read_value(text.updated_object):
            topic = updated
            plan = plan.model_copy(update={"action": "refine"})
    current = topic or previous
    if current:
        missing = [
            era
            for era in _read_value(text.clauses).historic_eras
            if era.casefold() not in current.casefold()
        ]
        if missing:
            topic = " ".join((current, *missing))
    if topic != plan.topic and topic and len(topic) <= MAX_QUERY_CHARS:
        return replace_plan_topic(plan, topic)
    return plan


def without_exclusions(topic, found: cues.Cues):
    return cues.without_places(topic, found.places)


def distance_omitted(
    request, text: extract.TextEvidence | None, pending_query
):
    distance = (
        _read_value(text.distance)
        if text is not None and text.original_query == request.query
        else places.distance_evidence(request.query)
    )
    if distance:
        return True
    if not isinstance(request, TurnRequest) or not request.pending:
        return False
    return places.distance_evidence(pending_query(request))


def commit_place(request, plan, base, candidate, supported):
    place = candidate.place, candidate.place_anchor
    previous = base.place, base.place_anchor
    if place == previous:
        return place, []
    if candidate.browse and place[0] in places._standalone_areas(
        request.query
    ):
        return place, []
    decision = plan.decisions.place if plan.decisions else None
    if (
        request.map_area
        or plan.place_evidence
        or (decision and decision.operation in {"set", "relax"})
    ):
        return place, []
    if supported and (
        places._turn_area(request)[0]
        or places._listed_areas(request.query)
        or cues.place_replacement(request.query)
        or places.relative_location(request.query)
    ):
        return place, []
    value = place[0] or (place[1].key if place[1] else None)
    if not value:
        value = previous[0] or previous[1].key
        return previous, [f"清除地區 {value}"]
    return previous, [f"設定地區 {value}"]


def checked_area(
    plan,
    request,
    state,
    response,
    supports_place,
    *,
    keeps_condition,
    clears_all,
    unavailable,
):
    """Select the existing area policy after the other filters apply."""
    listed = places.listed_place(request, state, supports_place)
    if listed is not None:
        area_state = listed
    elif plan.decisions and plan.decisions.place and not request.map_area:
        area_state = places.decided_place(
            plan,
            request,
            state,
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
    return area_state


def _area_operation(operation, area, previous, supported, shown):
    if operation.verb == "keep":
        return previous.place, previous.place_anchor
    if operation.verb == "clear":
        return None, None
    key, source = _operation_anchor(operation, previous, shown)
    if not key or not supported:
        raise ValueError("unresolved area")
    applied = places._applied_area(key, operation.role)
    if operation.verb in {"add", "subtract"}:
        applied = places.edit_named_area(area, applied, operation.verb)
        key = applied
    if not applied and operation.role != "anchor":
        raise ValueError("unrepresentable area role")
    return applied, PlaceAnchor(key=key, source=source)


def _operation_anchor(operation, previous, shown):
    operand = operation.operand
    if operation.reference == "shown":
        ranks = periods.addressed_ranks(operand, ())
        keys = {
            item.key
            for item in shown
            if item.position in ranks
            or item.title.casefold() == operand.casefold()
        }
        return (
            places.supported_anchor(keys.pop()) if len(keys) == 1 else None
        ), "record"
    if operation.reference == "previous":
        key = (
            places._prior_anchor(previous)
            if places.relative_location(operand)
            else None
        )
        return key, "committed_area"
    key, _ = places.named_area(operand, operation.role)
    return key, "turn"


def apply_place_operations(base, previous, operations, supported, shown):
    """Preserve place and anchor together for an unrepresentable edit."""
    area, anchor = base.place, base.place_anchor
    fallback, notices, missed = [], [], []
    for operation in operations:
        try:
            area, anchor = _area_operation(
                operation, area, previous, supported, shown
            )
        except ValueError:
            missed.append(operation)
            if operation.verb == "set" and not base.has_search:
                fallback.append(operation.operand)
                _, choices = places.named_area(
                    operation.operand, operation.role
                )
                if choices:
                    _, notice = places.ambiguous_keyword(
                        operation.operand, choices
                    )
                    notices.append(notice.text)
    return area, anchor, fallback, notices, missed
