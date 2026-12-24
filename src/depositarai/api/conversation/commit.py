"""Describe one committed search: its edits, its notices and its trace."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from depositarai.api.shared.stages import (
    Action,
    ConditionOutcome,
    record_planning,
)
from depositarai.conditions.query import is_area_preference

from . import cues
from . import notices as condition_notices
from .dates.calendar import reading_notices
from .dates.civil_dates import compares_quantities
from .file_grounding import split_clauses
from .turn.apply import Applied
from .turn.mentions import Mention, own_words
from .turn.wording import is_connecting
from .wire.catalog_edits import GROUP_EDITS
from .wire.condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .wire.notice_codes import join_notices
from .wire.planner_models import PlaceEdit, SearchAction, TurnPlan
from .wire.public_replies import MESSAGES
from .wire.types import PLACE_FIELDS, SearchState

MAX_NOTICES = 4
_YEARS = MIN_CONDITION_YEAR, MAX_CONDITION_YEAR


@dataclass(frozen=True)
class CommittedTurn:
    """The search that a turn commits, before retrieval runs."""

    plan: TurnPlan
    state: SearchState
    notices: Sequence[str] = ()
    # The fields of the conditions that a notice names.
    omitted: Sequence[str] = ()
    latest_first: bool = False
    translate: Callable[[str], Awaitable[tuple[str, ...]]] | None = None


def executed_plan(
    previous: SearchState, state: SearchState, action: SearchAction
) -> TurnPlan:
    """Return the edits that turn the previous search into this one."""
    base = SearchState() if action == "new_search" else previous
    subject = (state.topic, state.browse) != (base.topic, base.browse)
    edits = {
        name: _group_edit(getattr(base, name), getattr(state, name), *kinds)
        for name, kinds in GROUP_EDITS.items()
    }
    place = PlaceEdit(**{name: getattr(state, name) for name in PLACE_FIELDS})
    moved = any(
        getattr(state, name) != getattr(base, name) for name in PLACE_FIELDS
    )
    return TurnPlan.model_validate(
        {
            "action": action,
            "topic": state.topic if subject and state.topic else None,
            "browse": subject and state.browse,
            "place": place if moved else None,
            **_time_edit(base, state),
            **{
                name: edit
                for name, edit in edits.items()
                if name in {"formats", "extensions"} or edit != "keep"
            },
        }
    )


def _time_edit(base, state):
    operation = "clear"
    if (base.time, base.unapplied_time) == (state.time, state.unapplied_time):
        return {"time_op": "keep", "time": None}
    if state.time:
        operation = "set"
    elif state.unapplied_time:
        operation = "lunar"
    return {
        "time_op": operation,
        "time": state.time,
        "lunar_time": state.unapplied_time,
    }


def _group_edit(base, group, edit, include):
    if base == group:
        return "keep"
    if group is None:
        return edit(include="clear", exclude="clear")
    return edit(
        include=include(mode=group.mode, values=group.include)
        if group.include
        else "clear",
        exclude=list(group.exclude) or "clear",
    )


def turn_notices(
    query: str,
    previous: SearchState,
    mentions: tuple[Mention, ...],
    applied: Applied,
) -> list[str]:
    """Name what the search left out and how it read the rest."""
    kept = [
        mention
        for mention, place in zip(mentions, applied.placed.values())
        if place == "state"
    ]
    notices = [*applied.notices, *_unread_clauses(query, mentions)]
    lunar = applied.state.unapplied_time
    if lunar and lunar != previous.unapplied_time:
        notices.append(MESSAGES["lunar_time_unapplied"])
    for mention in kept:
        if mention.field == "time" and mention.values:
            notices += reading_notices(mention.text, _YEARS)
    if cues.is_value_question(query):
        notices.append(MESSAGES["value_not_answered"])
    if not notices and _is_without_effect(query, previous, mentions, applied):
        notices.append(MESSAGES["search_unchanged"])
    return pack_notices(notices)


def _is_without_effect(query, previous, mentions, applied):
    """Whether the search stays as it was, although the message says more."""
    if applied.state != previous or "order" in applied.placed.values():
        return False
    # The planner can overlook 沙丘 in 改找沙丘，年份照舊.
    rest = own_words(query, mentions).replace(previous.topic, "")
    return not is_connecting(rest)


def _unread_clauses(query, mentions):
    """Name the preferences and size limits that no reader handles."""

    def unread(text):
        return not any(mention.text in text for mention in mentions)

    if wishes := list(filter(unread, cues.preferences(query))):
        yield (
            condition_notices.omitted_notice(wishes)
            + (MESSAGES["preference_unapplied"])
        )
    clauses = [
        clause.strip()
        for clause in list(split_clauses(query))[::2]
        if compares_quantities(clause) and unread(clause)
    ]
    if clauses:
        yield condition_notices.other_clause_notice(clauses)


def pack_notices(notices: Sequence[str]) -> list[str]:
    """Join the notices beyond the limit into the last one."""
    notices = list(dict.fromkeys(filter(None, notices)))
    if len(notices) <= MAX_NOTICES:
        return notices
    last = MAX_NOTICES - 1
    return [*notices[:last], join_notices(notices[last:])]


def record_commit(
    action: str,
    previous: SearchState,
    state: SearchState,
    omitted: Sequence[str] = (),
) -> None:
    """Trace what became of each condition."""
    outcomes = {
        field: [outcome]
        for field in ("time", "place", *GROUP_EDITS)
        if (outcome := _outcome(action, field, previous, state))
    }
    for field in dict.fromkeys(omitted):
        outcomes.setdefault(field, []).append(
            ConditionOutcome.DROPPED_WITH_NOTICE
        )
    record_planning(
        "Commit",
        {
            "action": action,
            "has_topic": bool(state.topic),
            "browse": state.browse,
            "outcomes": outcomes,
        },
    )


def _outcome(action, field, previous, state):
    value = getattr(state, field)
    if field == "time" and state.unapplied_time:
        return ConditionOutcome.KEYWORD
    if value is None:
        return None
    if field == "place" and is_area_preference(value):
        return ConditionOutcome.RANK_ONLY
    if action == Action.CONTINUE and value == getattr(previous, field):
        return ConditionOutcome.KEEP_PREVIOUS
    return ConditionOutcome.FILTER
