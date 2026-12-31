"""Prepare a search and record the conditions it applied."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as data_field
from itertools import pairwise
from typing import TYPE_CHECKING

from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared.stages import (
    Action,
    ConditionOutcome,
    record_planning,
)
from depositarai.conditions.query import is_area_preference

from . import cues
from . import notices as condition_notices
from .dates.calendar import corrected_range_notice, reading_notices
from .dates.calendar_masking import (
    TOKEN_END,
    TOKEN_START,
    with_breaks,
    without_quoted_titles,
)
from .dates.civil_dates import compares_quantities
from .format_wording import split_clauses
from .turn.apply import Applied
from .turn.mention_parts import Mention
from .turn.reply import subject_lost
from .turn.topic_text import refuses, words_beside, words_left
from .turn.wording import (
    is_connecting,
    keeps_value,
    listed_end,
    subject_refusals,
)
from .wire.catalog_edits import GROUP_EDITS
from .wire.condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .wire.notice_codes import join_notices
from .wire.public_replies import MESSAGES
from .wire.turn_plan import TurnPlan
from .wire.turn_replies import MAX_NOTICES, TurnResponse
from .wire.types import CountSelection, SearchState

if TYPE_CHECKING:
    from .execute.browse import CountScan

_YEARS = MIN_CONDITION_YEAR, MAX_CONDITION_YEAR


@dataclass(frozen=True)
class PlannedSearch:
    """The plan and its starting state determine the search.

    To replace the visitor's words, return a new TurnRequest before
    ReadMessage. To change just the planned topic, replace the topic in
    PlannerDecision.plan before ApplyPlan. To look for more words, such as
    synonyms, read state.topic and set added_words. Skip empty topics and
    references if you want to leave dataset IDs alone. Search ignores these
    words for browsing and count selections. PlainSearch takes another path.

    Extra words enter the ranking query and can appear under "Also looked
    for". On edits, nonempty words replace saved ones. An empty string can
    leave the saved words in use.

    The topic, one space and added_words must fit in 512 characters.
    If replace raises ValueError, return the original value.

    ApplyPlan and EditConditions set message_words, what the visitor wrote
    beside the topic. Search looks for them, too, if there is room. The page
    doesn't show them again.
    """

    plan: TurnPlan
    previous: SearchState
    notices: Sequence[str] = ()
    # The fields of the conditions that a notice names.
    omitted: Sequence[str] = ()
    latest_first: bool = False
    exact_ids: Sequence[str] = ()
    added_words: str = ""
    message_words: str = ""
    reference: bool = False
    count_selection: CountSelection | None = None
    # A new question has a full answer. An edit only has the selection.
    count_answer: TurnResponse | None = None
    count_scan: "CountScan | None" = None

    state: SearchState = data_field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "state", self.plan.apply(self.previous))
        if self.added_words and self.state.topic:
            # Fail in the step that adds too many, not later in Search.
            RetrievalText(
                query=self.state.topic, search_words=self.added_words
            ).expanded()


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
    if rejected := unread_exclusions(
        query, mentions, applied.state.topic, previous.topic
    ):
        notices.append(condition_notices.omitted_notice(rejected))
    if signs := dropped_signs(query, mentions):
        notices.append(condition_notices.omitted_notice(signs))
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
    return pack_notices(notices)


def unread_exclusions(
    query: str, mentions: Sequence[Mention], topic: str, previous: str
):
    """Leave numbered phrases, quoted titles and subject edits alone."""
    subject = cues.literal_text(topic)
    text = cues._normalized(query)
    versions = cues.excluded_versions(text)
    rejected = []
    for (start, end), phrase in subject_refusals(text):
        if versions and any(
            version.start() <= start < version.end() for version in versions[1]
        ):
            continue
        if any(
            start < item.span[1] and item.span[0] < end for item in mentions
        ):
            continue
        end = listed_end(text, end, [item.span[0] for item in mentions])
        value = text[start:end].strip()
        if compares_quantities(phrase):
            continue
        if is_connecting(value) or cues.literal_text(phrase) in subject:
            continue
        if subject_lost(value, previous, topic):
            continue
        rejected.append(f"排除 {value}")
    return rejected


_TOPIC_SIGN = re.compile(
    rf"{TOKEN_START}(?:-[^\W\d_]\w*|\w+\*){TOKEN_END}"
    rf"|(?<=\w ){TOKEN_START}OR(?= \w)"
)


def dropped_signs(query: str, mentions: Sequence[Mention]):
    """Only subject signs lose their meaning in literal retrieval.

    A connector between two file values still means a choice of formats.
    """
    text = without_quoted_titles(query)
    signs = []
    for match in _TOPIC_SIGN.finditer(text):
        start, end = match.span()
        if any(item.span[0] <= start < item.span[1] for item in mentions):
            continue
        if match[0] == "OR" and any(
            first.run == last.run and first.span[1] <= start < last.span[0]
            for first, last in pairwise(mentions)
        ):
            continue
        signs.append(text[start:end])
    return signs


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
        before, after = words_beside(with_breaks(query), mentions)
        if keeps_value(before, after):
            return False
    left = words_left(query, previous.topic, mentions)
    if not is_connecting(left):
        return True
    subject = cues.literal_text(previous.topic)
    if not subject:
        return refuses(left)
    # 不要鳥類 says more than 鳥類, and 鳥類不變 asks for what happened.
    before, _, after = cues.literal_text(query).partition(subject)
    return refuses(left) and not keeps_value(before, after)


def without_unread_clauses(words: str):
    """Leave out the wishes and size limits that _unread_clauses names."""
    parts = [*split_clauses(words), ""]
    read = (
        clause + end
        for clause, end in zip(parts[::2], parts[1::2], strict=True)
        if not cues.preferences(clause) and not compares_quantities(clause)
    )
    return "".join(read).strip(" ,，;；")


def _unread_clauses(query: str, mentions: tuple[Mention, ...]):
    """Name the preferences and size limits that no reader handles."""

    def unread(text: str):
        return not any(mention.text in text for mention in mentions)

    if wishes := list(filter(unread, cues.preferences(query))):
        yield (
            condition_notices.omitted_notice(wishes)
            + MESSAGES["preference_unapplied"]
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
