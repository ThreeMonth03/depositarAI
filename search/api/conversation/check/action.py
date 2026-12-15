"""Check search actions after the planner proposes them."""

import re

from .. import cues, extract
from ..calendar import QUOTED_TITLE
from ..condition_state import ChoiceTurn, carried_time, replace_plan_topic
from ..contract import (
    MESSAGES,
    PlannerTurnPlan,
    TurnPlan,
    TurnResponse,
    carries_formats,
)
from ..decisions import ConditionDecision, ConditionDecisions
from . import place as place_check


_MAX_PROPOSAL_TOPIC = 256
_SWITCH_INTRO = re.compile(
    r"^(?:(?:接下[來来]|下一[項项])(?:請|请)?(?:查|找|採|采)|"
    r"把主[題题](?:轉|转|換|换)到|"
    r"第[二三四五六七八九十2-9]份(?:採|采|查|用)|"
    r"(?:please\s+)?(?:switch|change)\s+(?:it\s+)?to\s+|"
    r"next[,，]?\s+(?:please\s+)?(?:look for|search for|find)\s+)"
    r"\s*",
    re.IGNORECASE,
)


def _switch_target(request, clauses):
    if target := clauses.retained_switch:
        return target
    if not (intro := _SWITCH_INTRO.match(request.query)):
        return None
    target = next(extract.query_clauses(request.query[intro.end() :]), "")
    target = re.sub(r"\s+instead$", "", target, flags=re.IGNORECASE)
    # Use the same subject and condition checks as a literal 改查 operand.
    return cues.topic_switch_target(f"改查 {target}", request.state.topic)


def _stale_subject(plan, previous, target):
    decision = plan.decisions.subject if plan.decisions else None
    if decision and decision.operation == "keep":
        return True
    return not plan.topic or (
        previous.casefold() in plan.topic.casefold()
        and previous.casefold() not in target.casefold()
    )


def _replace_subject(plan, request, clauses, target):
    plan = replace_plan_topic(plan, target)
    decisions = plan.decisions or ConditionDecisions()
    patch = {
        "subject": ConditionDecision(
            operation="set", source="turn", text=target
        ),
    }
    # Leave explicit retention to the existing time and file checks.
    for field, retained in (
        ("time", clauses.carries_time),
        ("format", carries_formats(request.query)),
    ):
        decision = getattr(decisions, field)
        if retained or (
            decision
            and decision.operation == "keep"
            and decision.source == "previous"
        ):
            patch[field] = None
    return plan.model_copy(
        update={
            "action": "new_search",
            "decisions": decisions.model_copy(update=patch),
        }
    )


def _check_replacement(output, request, clauses):
    target = _switch_target(request, clauses)
    # Quoted operands can be titles or qualifiers interpreted by other checks.
    if target and (
        len(target) > _MAX_PROPOSAL_TOPIC or QUOTED_TITLE.search(target)
    ):
        return output
    location, changes_subject = place_check.replacement_location(
        request, target, clauses
    )
    if not target and not location:
        return output
    plan = PlannerTurnPlan.model_validate(output)
    if plan.period_selection or plan.resource_target:
        return output
    if (
        location
        and (
            repaired := place_check.replacement_plan(
                plan, request, location, target if changes_subject else None
            )
        )
        and len(repaired.topic) <= _MAX_PROPOSAL_TOPIC
    ):
        if changes_subject:
            repaired = _replace_subject(
                repaired, request, clauses, repaired.topic
            )
        return repaired.model_dump()
    if (
        plan.action != "clarify"
        and target
        and not place_check.place_only(target)
        and _stale_subject(plan, request.state.topic, target)
    ):
        return _replace_subject(plan, request, clauses, target).model_dump()
    return output


def _can_check_replacement(output, request, clauses):
    if not (
        request.state.topic
        and isinstance(output, dict)
        and not output.get("error")
        and not clauses.defers_search
        and not clauses.comparison_entities
    ):
        return False
    return output.get("action") in {"refine", "new_search"} or (
        output.get("action") == "clarify"
        and output.get("reason")
        in {"unsupported_condition", "location_not_supported"}
        and not output.get("clarification")
    )


def recover_retained_switch(output, request, scope_search, clauses):
    """Check a proposed switch before recovery can carry the prior topic."""
    if not scope_search or request.pending or isinstance(request, ChoiceTurn):
        return output
    if _can_check_replacement(output, request, clauses):
        repaired = _check_replacement(output, request, clauses)
        if repaired is not output:
            return repaired
    if (
        not request.state.time
        or not isinstance(output, dict)
        or output.get("action") != "clarify"
        or output.get("reason") != "unsupported_condition"
        or output.get("clarification")
        or output.get("error")
    ):
        return output
    retention = clauses.condition_retention
    if not any(keep for keep, _ in retention) or not all(
        keep or clear for keep, clear in retention
    ):
        return output
    topic = clauses.retained_switch
    if not topic:
        return output
    PlannerTurnPlan.model_validate(output)
    return TurnPlan(
        action="new_search",
        topic=topic,
        time_op="set",
        time=request.state.time,
        formats="clear",
        extensions="clear",
        reason="none",
    ).model_dump()


def catalogue_plan(plan, clauses):
    """Recover a closed lookup only after successful scope classification."""
    if plan.reason == "off_topic":
        if topic := clauses.titled_lookup or clauses.catalog_use_subject:
            return TurnPlan(
                action="new_search",
                topic=topic,
                time_op="keep",
                time=None,
                formats="keep",
                reason="none",
            )
    return plan


def topic_switch_plan(plan, request, text: extract.TextEvidence):
    clauses = extract.read_planning_value(text.clauses)
    if (
        plan.action == "refine"
        and plan.topic
        and not isinstance(request, ChoiceTurn)
        and bool(request.state.topic or request.pending)
        and text.literal_switch_range is None
        and clauses.topic_switch is not None
    ):
        return plan.model_copy(update={"action": "new_search"})
    if (
        plan.action in {"new_search", "refine"}
        and request.state.topic
        and not request.pending
        and not isinstance(request, ChoiceTurn)
        and clauses.condition_switch
    ):
        # Literal format edits were handled before planning. Version labels
        # have no filter, and relative dates still use the grounded time plan.
        plan = plan.model_copy(
            update={
                "action": "refine",
                "topic": None,
                "topic_zh": None,
                "formats": "keep",
                "extensions": "keep",
            }
        )
        if not clauses.condition_switch_is_time:
            return carried_time(plan, request.state)
    return plan


def browse_followup(plan, request, text: extract.TextEvidence):
    if plan.topic and plan.action == "new_search":
        return plan.model_copy(update={"action": "refine"})
    if plan.action == "refine" and not plan.topic and not request.pending:
        subjects, _ = text.fallback
        if subjects:
            return replace_plan_topic(plan, ", ".join(subjects))
    return plan


def override_rejected_search(reply, request, scope_search, state_query):
    if not (
        scope_search
        and isinstance(reply, TurnResponse)
        and reply.status == "rejected"
        and reply.reason == "off_topic"
    ):
        return None
    if request.state.topic:
        previous = request.previous_search
        if (
            request.previous_dataset_ids
            or previous is None
            or previous.query != state_query(request.state)
        ):
            return None
        return TurnPlan(
            action="refine",
            topic=None,
            topic_zh=previous.query_zh,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        )
    return TurnPlan(
        action="new_search",
        topic=request.query,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )


def recover_condition_question(reply, request, text: extract.TextEvidence):
    """Check whether search-first may recover a clarification."""
    if (
        not isinstance(reply, TurnResponse)
        or reply.status != "clarification_required"
        or reply.reason == "catalog_reference"
    ):
        return False
    clauses = extract.read_planning_value(text.clauses)
    if clauses.defers_search or (
        not request.state.has_search
        and (
            clauses.query_cues.result_contents
            or clauses.known_item
            or text.unresolved_reference
        )
    ):
        return False
    return not (
        reply.reason == "missing_topic"
        and reply.message == MESSAGES["direction_topic"]
        and not request.state.has_search
    )


def subject_action(plan):
    decision = plan.decisions.subject
    if decision is None:
        return {}
    if decision.operation == "keep":
        return {"action": "refine", "topic": None, "topic_zh": None}
    return {"action": "new_search"}


def validate_proposal(output):
    """Validate lengths and action shape before accepting a proposal."""
    PlannerTurnPlan.model_validate(output)
    return TurnPlan.model_validate(output)


def missing_refine_topic(plan, state):
    return plan.action == "refine" and not state.has_search
