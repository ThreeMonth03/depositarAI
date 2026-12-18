"""Check search actions after the planner proposes them."""

import re

from search.catalog.policy import CATALOG_FIELDS

from ...shared.stages import (
    Action,
    current_trace,
    record_planning,
    stage_status,
)
from .. import cues, extract
from ..commit import ChoiceTurn, carried_time, replace_plan_topic
from ..file_grounding import file_request_words
from ..planner_models import PlannerTurnPlan, TurnPlan
from ..public_replies import MESSAGES
from ..turn_replies import TurnResponse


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


_TOPIC_WORD = re.compile(r"[\u3400-\u9fff]+|[^\W_]+", re.UNICODE)


def _topic_words(topic):
    # Han runs have no written word boundaries. Keep the whole run for
    # grounding and use its adjacent pairs only to check topic overlap.
    cleaned = file_request_words(cues._normalized(topic or ""))
    normalized = cleaned.replace("臺", "台").replace("的", "").casefold()
    return tuple(
        word
        for word in _TOPIC_WORD.findall(normalized)
        if any(char.isalpha() for char in word)
    )


def _topic_contains(words, candidate):
    return bool(candidate) and all(
        word in words
        or (
            "\u3400" <= word[0] <= "\u9fff"
            and any(word in part for part in words)
        )
        for word in candidate
    )


def _overlap_words(words):
    for word in words:
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            yield from (word[i : i + 2] for i in range(len(word) - 1))
        else:
            yield word


def _committed_topics(request):
    yield _topic_words(request.state.topic)
    previous = request.previous_search
    if previous and previous.query == request.state.topic:
        yield _topic_words(previous.query_zh)
        yield from map(_topic_words, previous.query_en)


def ground_topic(plan, request, text, *, switch_cue, forms=()):
    """Resolve the topic relationship before checking independent filters."""
    old = request.state.topic
    if not old or isinstance(request, ChoiceTurn):
        return plan
    clauses = extract.read_planning_value(text.clauses)
    if request.pending and plan.action == "refine" and not switch_cue:
        return plan
    if extract.read_planning_value(text.area_update):
        return plan.model_copy(update={"action": "refine"})
    if clauses.place_replacement:
        return plan
    if plan.action == "refine" and not plan.topic:
        if focus := cues.refinement_subject(request.query):
            plan = replace_plan_topic(plan, focus)
    if switch_cue and not plan.topic and clauses.topic_switch:
        if old in clauses.topic_switch:
            return plan
        plan = replace_plan_topic(plan, clauses.topic_switch)
    residual = _topic_words(extract.topic_residual(text))
    candidates = tuple(map(_topic_words, (plan.topic, plan.topic_zh, *forms)))
    committed = tuple(_committed_topics(request))
    grounded = any(_topic_contains(residual, words) for words in candidates)
    if (switch_cue or plan.action == "refine") and any(
        _topic_contains(residual + prior, candidates[0]) for prior in committed
    ):
        grounded = True
    same = any(words and words in committed for words in candidates)
    return _related_topic(
        plan,
        old,
        candidates,
        committed,
        grounded and not same,
        switch_cue=switch_cue,
    )


def _related_topic(plan, old, candidates, committed, grounded, *, switch_cue):
    if not grounded or not plan.topic:
        return plan.model_copy(
            update={
                "action": "refine",
                "topic": None,
                "topic_zh": None,
                "browse": False,
            }
        )
    if switch_cue or (
        plan.action == "new_search" and _independent(candidates, committed)
    ):
        return plan.model_copy(update={"action": "new_search"})
    topic = (
        _refined_topic(plan, old, candidates, committed)
        if plan.action == "refine"
        else plan.topic
    )
    if plan.decisions and plan.decisions.unsupported:
        decisions = plan.decisions
        labels = [
            label
            for label in decisions.unsupported
            if not any(
                _topic_contains(words, _topic_words(label))
                for words in candidates
            )
        ]
        plan = plan.model_copy(
            update={
                "decisions": decisions.model_copy(
                    update={"unsupported": labels}
                )
            }
        )
    return plan.model_copy(
        update={
            "action": "refine",
            "topic": topic,
            "topic_zh": plan.topic_zh if topic == plan.topic else None,
        }
    )


def _independent(candidates, committed):
    old = {word for words in committed for word in _overlap_words(words)}
    return all(
        old.isdisjoint(_overlap_words(words))
        and not any(_topic_contains(words, prior) for prior in committed)
        for words in candidates
    )


def _refined_topic(plan, old, candidates, committed):
    if any(
        _topic_contains(words, prior)
        for words in candidates
        for prior in committed
    ):
        return plan.topic
    focus = plan.topic
    joined = extract.join_fallback_topic((old, focus), separator=" ")
    return focus if joined == old else joined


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


def subject_action(plan, request):
    decision = plan.decisions.subject
    if decision is None or request.state.topic:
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
        if action is None and status is not None:
            action = {
                "rejected": Action.REJECT,
                "clarification_required": Action.CLARIFY,
            }.get(status)
    if action is not None:
        stage_status("Check", "executed")
        record_planning("Check", {"action": action, "fields": fields})
