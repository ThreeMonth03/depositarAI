"""Ask the planner what a turn wants and what each numbered mention does."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import Any, Literal

from depositarai.api.conversation.cues import stated_rank
from depositarai.api.conversation.translation import MAX_TOPIC_CHARS
from depositarai.api.conversation.wire.types import EVERY_DATASET, SearchState
from depositarai.api.shared.answer_model import closed_object
from depositarai.api.shared.schemas import StrictModel
from depositarai.ollama import AnswerModelClient

from .limits import (
    FIELD_MEANINGS,
    LIMIT_ROLES,
    asked_limits,
    subject_and_filters,
)
from .mention_parts import MAX_MENTIONS, Mention, numbered
from .prompts import (
    COUNTS,
    DOUBTED,
    EARLIER,
    ENDS_LIMIT,
    LIMITS,
    OPEN_QUESTION,
    PROMPT,
    SECOND_TRY,
    WHICH_LIST,
)
from .roles import (
    COUNT_KINDS,
    KINDS,
    OVERRULED_KINDS,
    SEARCH_KINDS,
    offered_roles,
    says_to_keep,
)

# The planner's word for a refinement whose topic is the whole new subject.
REPLACE = "replace"
PLANNER_SEARCHES = (*SEARCH_KINDS, REPLACE)
MAX_SHOWN_RECORDS = 20
MAX_TITLE_CHARS = 128
# A few words, after a short reasoning.
LIST_TOKENS = 768


@dataclass(frozen=True)
class Before:
    """What came before the message, other than the search in force."""

    # What the user asked before the program asked which dataset was meant.
    open_question: str | None = None
    # The earlier searches, the latest first.
    searches: Sequence[SearchState] = ()


_NOTHING_BEFORE = Before()

Values = Sequence[str | int]
Order = Callable[[Values], Values]
Titles = Mapping[int, str]


def turn_message(
    query: str,
    state: SearchState,
    mentions: tuple[Mention, ...],
    shown: Titles,
    before: Before = _NOTHING_BEFORE,
    order: Order = tuple,
) -> str:
    """Describe the turn; shown maps each result number to its title."""
    searches = state, *before.searches
    slots = planner_slots(mentions, *searches)
    question = before.open_question
    earlier = {
        str(number): subject_and_filters(search)
        for number, search in enumerate(before.searches, 1)
    }
    given = {
        "search": subject_and_filters(state) if state.has_search else None,
        **({"earlier": earlier} if earlier else {}),
        "shown": {
            str(number): title[:MAX_TITLE_CHARS]
            for number, title in islice(shown.items(), MAX_SHOWN_RECORDS)
        },
        **({"open_question": question} if question else {}),
        "conditions": {
            key: {
                "field": FIELD_MEANINGS[mention.field],
                "phrase": mention.text,
                # Without the list, the model reasons its way to a role that
                # the schema then turns into any other one.
                "roles": order(offered_roles(mention, searches)),
            }
            for key, mention in slots.items()
        },
        # What stands last weighs most, and the titles are only a help.
        "message": query,
    }
    return json.dumps(given, ensure_ascii=False)


def planner_slots(
    mentions: Sequence[Mention], state: SearchState, *others: SearchState
):
    """Number the mentions; the rest stay unused and reach a notice.

    A limit that each of the searches keeps needs no role, because its
    wording settles it. Bare names get only the numbers that are left.
    """
    slots = numbered(mentions)
    first = sorted(slots, key=lambda key: slots[key].bare)[:MAX_MENTIONS]
    return {
        key: item
        for key, item in slots.items()
        if key in first
        and not all(says_to_keep(search, item) for search in (state, *others))
    }


def reply_schema(
    state: SearchState,
    mentions: tuple[Mention, ...],
    shown: Titles,
    order: Order = tuple,
    allowed: Sequence[str] = KINDS,
    *,
    query: str = "",
    earlier: Sequence[SearchState] = (),
) -> dict[str, Any]:
    """Constrain the reply. The order hook rearranges every enum alike."""

    def choice(values: Values, kind: str = "string"):
        return {"type": kind, "enum": list(order(values))}

    def number(values: Values):
        return {"anyOf": [{"type": "null"}, choice(values, "integer")]}

    def reply(kinds: Sequence[str], topic: Mapping[str, Any]):
        # Ollama writes properties in order. The topic settles the kind.
        fields = {"topic": topic, "kind": choice(kinds)}
        if earlier:
            fields["back_to"] = number(range(1, len(earlier) + 1))
        if shown and not stated_rank(query):
            fields["record"] = number(tuple(shown)[:MAX_SHOWN_RECORDS])
        fields["roles"] = closed_object(roles)
        if limits := asked_limits(query, mentions, state, *earlier):
            answers = dict.fromkeys(limits, choice(LIMIT_ROLES))
            fields["limits"] = closed_object(answers)
        return closed_object(fields)

    topic = {"type": "string", "minLength": 1, "maxLength": MAX_TOPIC_CHARS}
    needed = {"refine": state.has_search, "record_question": shown}
    kinds = [kind for kind in allowed if needed.get(kind, True)]
    if "refine" in kinds:
        kinds.insert(kinds.index("refine") + 1, REPLACE)
    roles = {
        key: choice(offered_roles(mention, (state, *earlier)))
        for key, mention in planner_slots(mentions, state, *earlier).items()
    }
    optional = {"anyOf": [{"type": "null"}, topic]}
    if mentions or shown or state.has_search:
        return reply(kinds, optional)
    # A first search needs a subject, and a refusal can do without one.
    others = tuple(kind for kind in kinds if kind not in PLANNER_SEARCHES)
    searches = tuple(kind for kind in kinds if kind in PLANNER_SEARCHES)
    return {"anyOf": [reply(others, optional), reply(searches, topic)]}


class PlannerRequest(StrictModel):
    """One question for the planner, as the engine hands it to the worker."""

    message: str
    reply_schema: dict[str, Any]
    open_question: bool = False
    doubted: bool = False
    counts: bool = False
    limits: bool = False
    earlier: bool = False
    which_list: bool = False
    # Only says which model to ask, so the model never sees it.
    follow_up: bool = False
    # Tell the model why it must plan again so it can revise its reply.
    second_try: (
        Literal[
            "unusable", "unchanged", "no_topic", "possible_search", "refused"
        ]
        | None
    ) = None


def planner_request(
    query: str,
    state: SearchState,
    mentions: tuple[Mention, ...],
    shown: Titles,
    order: Order = tuple,
    before: Before = _NOTHING_BEFORE,
    allowed: Sequence[str] = KINDS,
) -> PlannerRequest:
    return PlannerRequest(
        message=turn_message(query, state, mentions, shown, before, order),
        reply_schema=reply_schema(
            state,
            mentions,
            shown,
            order,
            allowed,
            query=query,
            earlier=before.searches,
        ),
        open_question=before.open_question is not None,
        doubted=allowed == OVERRULED_KINDS,
        counts=any(kind in allowed for kind in COUNT_KINDS),
        limits=bool(asked_limits(query, mentions, state, *before.searches)),
        earlier=bool(before.searches),
        follow_up=state.has_search or bool(shown),
    )


def list_request(
    query: str, topic: str | None, earlier_topics: Sequence[str]
) -> PlannerRequest:
    """Ask which list a question about a dataset means, by its subject."""
    page = topic or EVERY_DATASET
    given = {"page": page, "before": [*earlier_topics], "question": query}
    subjects = [*dict.fromkeys([page, *earlier_topics])]
    subject = {"type": "string", "enum": subjects}
    copied = {"type": "string", "minLength": 1, "maxLength": len(query)}
    words = {"anyOf": [{"type": "null"}, copied]}
    return PlannerRequest(
        message=json.dumps(given, ensure_ascii=False),
        reply_schema=closed_object({"words": words, "list": subject}),
        which_list=True,
        follow_up=True,
    )


def generate(
    planner: AnswerModelClient, request: PlannerRequest, *, think: str = "low"
) -> dict[str, Any]:
    """Return the planner's raw result for one turn."""
    notes = COUNTS * request.counts
    notes += LIMITS * request.limits
    notes += EARLIER * request.earlier
    notes += OPEN_QUESTION * request.open_question
    notes += DOUBTED * request.doubted
    notes += SECOND_TRY[request.second_try] if request.second_try else ""
    if request.second_try == "unchanged" and request.limits:
        notes += ENDS_LIMIT
    given = request.message, request.reply_schema
    if request.which_list:
        return planner.generate(
            WHICH_LIST, *given, think="low", max_tokens=LIST_TOKENS
        )
    return planner.generate(PROMPT + notes, *given, think=think)
