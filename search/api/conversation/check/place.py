"""Check place and distance against the selected wording and prior place."""

import re

from search.catalog.query import MAX_QUERY_CHARS

from .. import cues, decision_evidence, extract, places
from ..condition_state import ChoiceTurn, carried_time, replace_plan_topic
from ..contract import TurnPlan, TurnRequest
from ..decisions import ConditionDecisions, PlaceDecision
from ..extract import read_planning_value as _read_value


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


_SAME_SUBJECT = re.compile(
    r"^(?:同[類类][^,，。]{0,12}?(?:請|请)?(?:查|找)\s*|"
    r"(?:the\s+)?same\s+[^,.!?]{1,40}?\s+in\s+)",
    re.IGNORECASE,
)


def place_only(target):
    location = places.leading_locality(target)
    return bool(
        location
        and not location[1]
        or places.ambiguous_area_operand(target)
        or places.relative_location(target)
    )


def replacement_location(request, target, clauses):
    if match := _SAME_SUBJECT.match(request.query):
        text = next(extract.query_clauses(request.query[match.end() :]), "")
        location = places.leading_locality(text)
        return location[0] if location else None, False
    if target and (name := _topic_locality(target)):
        return name, not place_only(target)
    if clauses.place_replacement:
        if update := places.area_update(request.query):
            return update[0], False
        if location := places.leading_locality(request.query):
            return location[0], False
    return None, False


def _topic_locality(topic):
    if location := places.leading_locality(topic):
        return location[0]
    if match := re.search(r"\bin\s+(.+)$", topic, re.IGNORECASE):
        location = places.leading_locality(match[1])
        if location and not location[1]:
            return location[0]
    return None


def _replacement_place_decision(plan, previous, name):
    current = plan.decisions.place if plan.decisions else None
    if (
        current
        and current.operation == "set"
        and current.reference == "named"
        and current.text.casefold() == name.casefold()
    ):
        return current
    role = "preference"
    if previous.place and not previous.place.startswith("prefer:"):
        role = "area"
    elif not previous.place and previous.place_anchor:
        role = "anchor"
    return PlaceDecision(operation="set", source="turn", text=name, role=role)


def replacement_plan(plan, request, name, target):
    """Replace the old locality in both the topic and the place decision."""
    previous = request.state
    if request.map_area or (previous.place or "").startswith("bbox:"):
        return None
    old_name = _topic_locality(previous.topic)
    if not old_name or old_name.casefold() in request.query.casefold():
        return None
    if old_name.casefold() not in (plan.topic or previous.topic).casefold():
        return None
    topic = target or previous.topic.replace(old_name, name, 1)
    if len(topic) > MAX_QUERY_CHARS:
        return None
    decisions = plan.decisions or ConditionDecisions()
    place = _replacement_place_decision(plan, previous, name)
    return TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "action": "new_search" if target else "refine",
            "topic": topic,
            "topic_zh": None,
            "browse": False,
            "reason": "none",
            "decisions": decisions.model_copy(
                update={"subject": None, "place": place}
            ),
        }
    )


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
