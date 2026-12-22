"""Check search actions after the planner proposes them."""

import asyncio
import re

from search.catalog.policy import CATALOG_FIELDS
from search.catalog.query import MAX_QUERY_CHARS

from ...shared.catalog import catalog_has_exact_title
from ...shared.stages import (
    Action,
    current_trace,
    record_planning,
    stage_status,
)
from .. import cues, extract, places
from ..calendar import closed_range_edit
from ..choice_grounding import (
    is_result_reference,
    names_result_subject,
    qualifier_edit,
    refers_to_result_subset,
    stated_result_resolution,
    topic_qualifiers,
)
from ..commit import (
    ChoiceTurn,
    PreparedTurn,
    carried_time,
    replace_plan_topic,
)
from ..file_grounding import group_commands, split_clauses, stated_formats
from ..planner_models import PlannerTurnPlan, TurnPlan
from ..public_replies import MESSAGES
from ..translation import needs_translation
from ..turn_replies import TurnResponse
from ..wire_types import SearchState
from . import evidence as decision_evidence
from . import language as language_check
from . import place as place_check
from . import topic as topic_check


def switches_topic(request, clauses=None):
    return (
        not isinstance(request, ChoiceTurn)
        and bool(request.state.has_search or request.pending)
        and closed_range_edit(request.query, None) is None
        and (
            clauses.topic_switch is not None
            if clauses is not None
            else cues.switches_topic(request.query, request.state.topic or "")
        )
    )


def ground_question_switch(output, request, *, scope_search):
    if (
        not scope_search
        or isinstance(request, ChoiceTurn)
        or not isinstance(output, dict)
        or output.get("error")
    ):
        return output
    action, reason = output.get("action"), output.get("reason")
    topic = output.get("topic")
    if not (
        action == "clarify"
        and reason == "missing_topic"
        or action in {"new_search", "refine"}
        and reason not in {"off_topic", "unsafe"}
        and (not topic or topic == request.state.topic)
    ):
        return output
    if not (target := topic_check.question_switch_target(request)):
        return output
    validate_proposal(output)
    decisions = output.get("decisions")
    return {
        **output,
        "action": "new_search",
        "reason": "none",
        "clarification": None,
        "topic": target,
        "topic_zh": None,
        "decisions": {**decisions, "subject": None} if decisions else None,
    }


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
    cleaned = topic_check.comparison_subject(cues._normalized(topic or ""))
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


def _unrelated(words, prior):
    """Check that two topics share at most the head noun they end with."""
    if _topic_contains(prior, words) or _topic_contains(words, prior):
        return False
    new, old = list(_overlap_words(words)), list(_overlap_words(prior))
    # Siblings such as bird and lichen "population survey", or 鳥類分布 and
    # 道路交通「調查」, name different subjects of one kind. A shared
    # modifier instead keeps the new subject inside the committed one.
    while new and old and new[-1] == old[-1]:
        new.pop()
        old.pop()
    return set(new).isdisjoint(old)


def _requests_subject(request, candidates, committed):
    """Check for a search request whose object is a new, unrelated subject."""
    targets = [
        _topic_words(target)
        for clause in extract.query_clauses(request.query)
        if (target := cues.search_request_object(clause))
    ]
    return any(
        _topic_contains(target, words)
        and all(_unrelated(words, prior) for prior in committed)
        for target in targets
        for words in candidates
    )


def _committed_topics(request):
    yield _topic_words(request.state.topic)
    previous = request.previous_search
    if _matches_committed_search(previous, request.state):
        yield _topic_words(previous.query_zh)
        yield from map(_topic_words, previous.query_en)


def _matches_committed_search(previous, state):
    if previous is None:
        return False
    if previous.query == place_check.state_query(state):
        return True
    subject = place_check.ranking_subject(state.topic, state.place)
    return bool(subject) and previous.query == place_check.state_query(
        state, topic=subject
    )


def admitted_rejection(reply, request, text):
    """Use the search admission decision for a planner's off-topic reply."""
    if reply.reason != "off_topic" or reply.plan is None:
        return None
    if not (request.state.has_search or request.pending):
        return TurnPlan(
            action="new_search",
            topic=reply.plan.topic
            or extract.topic_residual(text)
            or request.query,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        )
    previous = request.previous_search
    if request.previous_dataset_ids or not _matches_committed_search(
        previous, request.state
    ):
        return None
    plan = TurnPlan(
        action="refine",
        topic=None,
        topic_zh=previous.query_zh,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    key = "followup_not_answered"
    if needs_translation(request.query):
        key += "_en"
    return PreparedTurn(plan=plan, followup_notice=MESSAGES[key])


async def ground_search_action(
    plan, request, text, translate, cue, *, settings
):
    if refined := await _replace_qualifier(plan, request, settings):
        return refined
    if _narrows_results(plan, request):
        return _refine_result_subset(plan, request)
    clauses = extract.read_planning_value(text.clauses)
    # The full switch cue deliberately stops at explicit continuity wording.
    if not cue and clauses.retained_switch and plan.action == "refine":
        if clauses.carries_time and plan.decisions and plan.decisions.subject:
            cue = True
        elif cues.retains_conditions(request.query):
            return plan
    plan = await language_check.ground_english_subject(
        plan, request, text, translate
    )
    grounded = ground_topic(plan, request, text, switch_cue=cue)
    if grounded.topic or not plan.topic or plan.topic == request.state.topic:
        return grounded
    residual = extract.topic_residual(text)
    english = needs_translation(plan.topic)
    if not residual or english == needs_translation(residual):
        return grounded
    forms = await translate(plan.topic)
    if english and forms:
        plan = language_check.with_topic_zh(plan, forms[0])
    return ground_topic(plan, request, text, switch_cue=cue, forms=forms)


async def _replace_qualifier(plan, request, settings):
    old = request.state.topic
    if not old or request.pending or isinstance(request, ChoiceTurn):
        return None
    subject = plan.decisions.subject if plan.decisions else None
    edit = qualifier_edit(request.query, subject)
    if edit is None:
        return None
    family, value = edit
    edges = (
        tuple(topic_qualifiers(old, trailing=True)),
        tuple(topic_qualifiers(old, trailing=False)),
    )
    previous = next(
        (
            match
            for edge in edges
            for match in edge
            if match.lastgroup == family
        ),
        None,
    )
    if previous is None and _narrows_results(plan, request):
        return None
    if not _keeps_script(old, value, previous):
        return None
    topic = f"{old} {value}"
    if previous is not None and not await asyncio.to_thread(
        _qualifier_in_title, old, previous, edges, settings
    ):
        start, end = previous.span()
        topic = old[:start] + value + old[end:]
    return replace_plan_topic(
        plan.model_copy(update={"action": "refine"}),
        topic if len(topic) <= MAX_QUERY_CHARS else None,
    )


def _qualifier_in_title(topic, previous, edges, settings):
    # An exact saved title remains literal even after adding a modifier
    # outside it. Preserve it when the title catalog cannot be checked.
    start, end = previous.span()
    titles = (
        topic,
        *(
            topic[: match.start()]
            for match in edges[0]
            if match.start() >= end
        ),
        *(topic[match.end() :] for match in edges[1] if match.end() <= start),
    )
    return any(
        catalog_has_exact_title(settings, title, if_unavailable=True)
        for title in titles
    )


def _keeps_script(topic, value, previous):
    # A replacement keeps the replaced qualifier's language and an addition
    # keeps the topic's. Neither mixes Traditional and Simplified forms.
    reference, rest = topic, topic
    if previous is not None:
        start, end = previous.span()
        reference, rest = previous[0], topic[:start] + topic[end:]
    if needs_translation(value) != needs_translation(reference):
        return False
    added, kept = _han_forms(value), _han_forms(rest)
    return not (added and kept and added != kept)


def _han_forms(text):
    """Name the script of each character that only Big5 or only GB2312 has."""
    return {
        "traditional" if big5 else "simplified"
        for char in text
        if (big5 := _encodes(char, "big5")) != _encodes(char, "gb2312")
    }


def _encodes(char, codec):
    try:
        char.encode(codec)
    except UnicodeEncodeError:
        return False
    return True


def _narrows_results(plan, request):
    if (
        not request.state.has_search
        or isinstance(request, ChoiceTurn)
        or not refers_to_result_subset(request.query)
    ):
        return False
    # "The ones about earthquakes" can also replace the subject. A new search
    # for another subject stays one; naming the current subject narrows it.
    return (
        plan.action != "new_search"
        or not names_result_subject(request.query)
        or _names_committed_topic(plan, request)
    )


def _names_committed_topic(plan, request):
    words = _topic_words(plan.topic) + _topic_words(plan.topic_zh)
    return any(
        _topic_contains(words, prior) for prior in _committed_topics(request)
    )


def _refine_result_subset(plan, request):
    plan = plan.model_copy(update={"action": "refine"})
    if not plan.topic or is_result_reference(plan.topic):
        topic = (
            stated_result_resolution(request.query)
            if request.state.browse
            else None
        )
        return replace_plan_topic(plan, topic)
    old = request.state.topic
    if old and not _names_committed_topic(plan, request):
        topic = extract.join_fallback_topic((old, plan.topic), separator=" ")
        if topic != old:
            return replace_plan_topic(plan, topic)
    return plan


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
    if (
        switch_cue
        and (target := clauses.topic_switch)
        and cues._TITLE_OR_QUOTE.match(target)
    ):
        return replace_plan_topic(
            plan.model_copy(update={"action": "new_search"}), target
        )
    plan = _topic_candidate(plan, request, clauses, switch_cue)
    return _checked_topic(plan, request, text, switch_cue, forms)


def _topic_candidate(plan, request, clauses, switch_cue):
    if plan.action == "refine" and not plan.topic:
        if focus := cues.refinement_subject(request.query):
            return replace_plan_topic(plan, focus)
    if switch_cue and not plan.topic and clauses.topic_switch:
        if request.state.topic not in clauses.topic_switch:
            return replace_plan_topic(plan, clauses.topic_switch)
    return plan


def _checked_topic(plan, request, text, switch_cue, forms):
    residual = _topic_words(extract.topic_residual(text))
    candidates = tuple(map(_topic_words, (plan.topic, plan.topic_zh, *forms)))
    committed = tuple(_committed_topics(request))
    grounded = latest = any(
        _topic_contains(residual, words) for words in candidates
    )
    if (switch_cue or plan.action == "refine") and any(
        _topic_contains(residual + prior, candidates[0]) for prior in committed
    ):
        grounded = True
    same = any(words and words in committed for words in candidates)
    focus_update = plan.action == "refine" and _focus_update(request, text)
    if not (focus_update or latest and plan.topic and not same):
        if recovered := _recover_requested_topic(
            plan, request, text, committed
        ):
            return recovered
    return _related_topic(
        plan,
        request.state.topic,
        candidates,
        committed,
        grounded and not same,
        switch_cue=switch_cue,
        narrows=not latest or focus_update,
        requested=_requests_subject(request, candidates, committed),
    )


def _recover_requested_topic(plan, request, text, committed):
    if topic_check.has_resolved_scope(plan, request, text):
        if subject := _independent_request_subject(request, committed):
            return replace_plan_topic(
                plan.model_copy(update={"action": "new_search"}), subject
            )
    return None


def _independent_request_subject(request, committed):
    for subject in topic_check.stated_search_subjects(request.query):
        words = _topic_words(subject)
        if (
            words
            and not topic_check.refers_to_result(subject, request)
            and all(_unrelated(words, prior) for prior in committed)
        ):
            return subject
    return None


_SAME_SUBJECT = re.compile(
    r"(?:以|就)(?:這|这|同一)個?主題|"
    r"\b(?:this|that|the same) (?:topic|subject|search)\b",
    re.I,
)


def _focus_update(request, text):
    return bool(
        extract.read_planning_value(text.updated_object)
        or _SAME_SUBJECT.search(request.query)
        or any(
            map(cues.refinement_subject, extract.query_clauses(request.query))
        )
    )


def _switches(plan, contains_prior, *, switch_cue, narrows, requested):
    """Decide whether a grounded subject replaces the committed topic.

    A planner refinement keeps a sub-aspect such as "Only the headwater
    ones." It becomes a switch only when the latest turn asks for an
    unrelated subject in a search request of its own.
    """
    if switch_cue:
        return True
    if contains_prior or narrows:
        return False
    return plan.action == "new_search" or requested


def _related_topic(
    plan,
    old,
    candidates,
    committed,
    grounded,
    *,
    switch_cue,
    narrows,
    requested,
):
    if not grounded or not plan.topic:
        return plan.model_copy(
            update={
                "action": "refine",
                "topic": None,
                "topic_zh": None,
                "browse": False,
            }
        )
    contains_prior = any(
        _topic_contains(words, prior)
        for words in candidates
        for prior in committed
    )
    if _switches(
        plan,
        contains_prior,
        switch_cue=switch_cue,
        narrows=narrows,
        requested=requested,
    ):
        return plan.model_copy(update={"action": "new_search"})
    topic = plan.topic
    if not contains_prior and plan.action == "refine":
        topic = extract.join_fallback_topic((old, topic), separator=" ")
        if topic == old:
            topic = plan.topic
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


def browse_followup(plan, request, text: extract.TextEvidence):
    clauses = extract.read_planning_value(text.clauses)
    if (
        plan.topic
        and plan.action in {"new_search", "refine"}
        and clauses.topic_switch
        and not isinstance(request, ChoiceTurn)
    ):
        return plan.model_copy(update={"action": "new_search"})
    if plan.topic and plan.action == "new_search":
        return plan.model_copy(update={"action": "refine"})
    if (
        plan.action == "refine"
        and not plan.topic
        and not request.pending
        and not refers_to_result_subset(request.query)
    ):
        subjects, _ = text.fallback
        if subjects:
            return replace_plan_topic(plan, ", ".join(subjects))
    return plan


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
    plan = TurnPlan.model_validate(output)
    plan.mention_signature = None
    return plan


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


def switch_base(request, plan):
    """Expose only conditions explicitly carried into the new search."""
    if cues.keeps_switch_filters(request.query):
        state = request.state.model_copy(update={"topic": "", "browse": False})
        return request.model_copy(update={"state": state})
    decisions = plan.decisions
    remainder = request.query.replace(plan.topic or "", "", 1)
    kept = set()
    for decision_field, group in (
        ("time", "time"),
        ("format", "formats"),
        ("extensions", "extensions"),
    ):
        if "keep" in _switch_group_commands(
            request.query, remainder, decisions, decision_field, group
        ):
            kept.add(decision_field)
    if (
        decisions
        and decisions.place
        and decisions.place.reference == "previous"
    ):
        kept.add("place")
    if cues.retains_conditions(remainder):
        kept.update(_lexical_carries(remainder))
    if carries_named_format(request, decisions):
        kept.add("format")
    if places.relative_location(request.query) or cues.keeps_switch_area(
        remainder
    ):
        kept.add("place")
    state = SearchState()
    for group in kept:
        for name in {
            **decision_evidence.STATE_FIELD_IDS,
            "format": ("formats",),
            "extensions": ("extensions",),
            "place": ("place", "place_anchor", "place_source"),
        }[group]:
            setattr(state, name, getattr(request.state, name))
    return request.model_copy(update={"state": state})


def _switch_group_commands(query, remainder, decisions, field, group):
    commands = group_commands((query, remainder), group)
    decision = getattr(decisions, field, None)
    if (
        not commands
        and decision
        and decision.operation in {"keep", "set"}
        and decision.source == "turn"
        and any(
            clause.lstrip().startswith(decision.text)
            for clause in split_clauses(extract.without_titles(query))
        )
    ):
        return group_commands((decision.text,), group).values()
    return commands.values()


def _lexical_carries(query):
    for group, names in (
        ("time", r"日期|年[份代]|[時时]間|期[間间]"),
        ("format", r"格式"),
    ):
        if re.search(names, query):
            yield group


def carries_named_format(request, decisions):
    decision = decisions.format if decisions else None
    current = request.state.formats
    if not current or not decision or decision.operation != "keep":
        return False
    quote = decision.text
    return (
        decision.source == "turn"
        and quote in extract.without_titles(request.query)
        and re.match(r"只(?:看|用|要)\s*原[來来本]的?\s*", quote)
        and set(current.include) == stated_formats(quote)
    )


def checks_literal_switch(plan, request):
    # Decided plans already account for each literal condition. Full legacy
    # search requests also need this after replacing the committed subject.
    return bool(
        plan.decisions
        or plan.action == "new_search"
        and (
            request.state.browse
            and cues.switches_topic(request.query, "")
            or request.state.topic
            and next(topic_check.stated_search_subjects(request.query), None)
        )
    )
