"""Check search actions after the planner proposes them."""

from search.catalog.policy import CATALOG_FIELDS

from ...shared.stages import (
    Action,
    current_trace,
    record_planning,
    stage_status,
)
from .. import cues, extract
from ..commit import ChoiceTurn, carried_time, replace_plan_topic
from ..contract import (
    MESSAGES,
    PlannerTurnPlan,
    TurnPlan,
    TurnResponse,
)


def recover_retained_switch(output, request, scope_search, clauses):
    """Ground an explicit topic switch when only known conditions follow it."""
    if (
        not scope_search
        or request.pending
        or not request.state.time
        or isinstance(request, ChoiceTurn)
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
    ):
        return False
    clauses = extract.read_planning_value(text.clauses)
    if reply.reason == "catalog_reference":
        return bool(
            request.state.topic
            and cues.refinement_subject(request.query)
            and not clauses.known_item
            and not clauses.file_contents
        )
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


def record_check(plan, *, status=None):
    if current_trace.get() is None:
        return
    if isinstance(plan, TurnPlan):
        fields = [
            field
            for field, edited in (
                ("time", plan.time_op != "keep"),
                ("formats", plan.formats != "keep"),
                ("extensions", plan.extensions != "keep"),
                (
                    "place",
                    plan.place_evidence
                    or plan.decisions
                    and plan.decisions.place,
                ),
                *(
                    (field, getattr(plan, field, None))
                    for field in CATALOG_FIELDS
                ),
            )
            if edited
        ]
        action = plan.action
    else:
        fields = []
        action = getattr(plan, "action", None)
        if action == "needs_file_contents":
            action = Action.ASK_SHOWN_RECORD
        if action is None:
            action = {
                "rejected": Action.REJECT,
                "clarification_required": Action.CLARIFY,
            }.get(status)
    if action is not None:
        stage_status("Check", "executed")
        record_planning("Check", {"action": action, "fields": fields})
