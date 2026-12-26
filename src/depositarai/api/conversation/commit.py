"""Prepare a search and record the conditions it applied."""

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as data_field

from depositarai.api.shared.stages import (
    Action,
    ConditionOutcome,
    record_planning,
)
from depositarai.conditions.query import is_area_preference

from . import cues
from . import notices as condition_notices
from .dates.calendar import corrected_range_notice, reading_notices
from .dates.civil_dates import compares_quantities
from .format_wording import split_clauses
from .turn.apply import Applied
from .turn.mentions import Mention, lost_qualifier, says_more, words_beside
from .turn.wording import keeps_value
from .wire.catalog_edits import GROUP_EDITS
from .wire.condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .wire.notice_codes import join_notices
from .wire.public_replies import MESSAGES
from .wire.turn_plan import TurnPlan
from .wire.types import SearchState

MAX_NOTICES = 4
_YEARS = MIN_CONDITION_YEAR, MAX_CONDITION_YEAR


@dataclass(frozen=True)
class PlannedSearch:
    """The plan and its starting state determine the search.

    Append search_words only to the retrieval text. The topic and the
    plan still describe the visitor's search.
    """

    plan: TurnPlan
    previous: SearchState
    notices: Sequence[str] = ()
    # The fields of the conditions that a notice names.
    omitted: Sequence[str] = ()
    latest_first: bool = False
    exact_ids: Sequence[str] = ()
    search_words: str = ""

    state: SearchState = data_field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "state", self.plan.apply(self.previous))


def turn_notices(
    query: str,
    previous: SearchState,
    mentions: tuple[Mention, ...],
    applied: Applied,
    *,
    kind: str = "refine",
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
        if mention.reversed_range:
            notices.append(corrected_range_notice(*mention.values))
        elif mention.field == "time" and mention.values:
            notices += reading_notices(mention.text, _YEARS)
    if cues.is_value_question(query):
        notices.append(MESSAGES["value_not_answered"])
    if not notices and _is_without_effect(query, previous, mentions, applied):
        notices.append(MESSAGES["search_unchanged"])
    elif (
        kind == "refine"
        and previous.topic
        and applied.state.topic == previous.topic
        and any(item.field == "time" for item in kept)
        and not notices
        and (words := lost_qualifier(query, previous.topic, mentions))
    ):
        notices.append(condition_notices.omitted_notice([f"「{words}」"]))
    return pack_notices(notices)


def _is_without_effect(
    query: str,
    previous: SearchState,
    mentions: tuple[Mention, ...],
    applied: Applied,
):
    """Whether the search stays as it was, although the message says more."""
    if applied.state != previous or "order" in applied.placed.values():
        return False
    if len(mentions) == 1 and mentions[0].cue == "keep":
        before, after = words_beside(query, mentions)
        if keeps_value(before, after):
            return False
    return says_more(query, previous.topic, mentions)


def _unread_clauses(query: str, mentions: tuple[Mention, ...]):
    """Name the preferences and size limits that no reader handles."""

    def unread(text: str):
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


def _outcome(
    action: str, field: str, previous: SearchState, state: SearchState
):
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
