"""Check place and distance against the selected wording and prior place."""

from search.catalog.query import MAX_QUERY_CHARS

from .. import cues, extract, places
from ..condition_state import ChoiceTurn, carried_time, replace_plan_topic
from ..contract import TurnPlan, TurnRequest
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
