"""Define what a turn may ask for and what one mention may do.

Each enum starts with the value that changes nothing. The planner reads only
the prompt, so the order of the values does not change its choice.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES
from depositarai.conditions.predicates import date_bounds

from .file_polarity import may_refuse
from .mention_parts import Mention, numbered
from .period_mentions import UNTIL_NOW
from .topic_text import words_beside
from .wording import is_connecting

COUNT_KINDS = ("count", "top_publisher", "years")
SEARCH_KINDS = ("new_search", "refine")
KINDS = ("clarify", *SEARCH_KINDS, "record_question", "unsafe")
# What a message may become that only the second opinion lets through.
OVERRULED_KINDS = ("unsafe", *SEARCH_KINDS)

_FILES = ("unsure", "include", "also", "only", "topic", "remove", "exclude")
_TIME = ("unsure", "include", "from", "until", "topic", "remove", "exclude")
ROLES = {
    "time": _TIME,
    "formats": _FILES,
    "extensions": _FILES,
    **dict.fromkeys(CATALOG_FIELDS, _FILES),
    # A place in the subject is still a place: 台中港 is in 台中.
    "place": ("unsure", "include", "near", "remove", "exclude"),
    "all": ("unsure", "topic", "remove"),
    "other": ("unsure", "include", "topic"),
}

# The wording around a mention may rule out every other role.
_BOUND_ROLES = {"topic", "remove", "include"}
# The planner reads 2016 年以後 as "from". It gets that word where the code
# has read the same bound, and "include" then means the same.
_START_ROLES = _BOUND_ROLES | {"from"}
_END_ROLES = _BOUND_ROLES | {"until"}
_CUE_ROLES = {
    "from": _START_ROLES,
    "until": _END_ROLES,
    "start": _START_ROLES,
    "end": _END_ROLES,
    # Lifting a limit on PDF would let in the PDF files that the user rejects.
    # If the planner may lift it, it does so for 不要 PDF as well.
    "exclude": {"exclude"},
    "undecided": {"exclude", "remove", "topic"},
    "remove": {"remove"},
    "unneeded": {"remove"},
    "topic": {"topic"},
    "optional": {"topic"},
    "any": {"topic", "remove"},
    "lunar": {"topic", "exclude", "include"},
    "nearby": {"topic", "near", "include"},
    "beside": set(),
}


# Only a group, such as "open", has datasets of other values in it.
_GROUPED = {choice.name: choice for choice in CHOICES if choice.groups}
# The planner must read these words, because the code does not.
UNREAD_CUES = {
    "unclear_bound",
    "refused_twice",
    "unclear_refusal",
    "undecided",
}


def _written_choices(mention: Mention, state: SearchState):
    if not mention.signed:
        return _CUE_ROLES.get(mention.cue, set(ROLES[mention.field]))
    if mention.cue in UNREAD_CUES:
        return set()
    if mention.cue in _CUE_ROLES:
        return _CUE_ROLES[mention.cue] & {mention.cue, "remove"}
    # A format label asks for the value. With a selection in force, the
    # label alone cannot say whether the new format joins or replaces it.
    if getattr(state.formats, "include", ()):
        return {"also", "only"}
    return {"include"}


def allowed_roles(mention: Mention, state: SearchState) -> tuple[str, ...]:
    """Return the roles that neither the wording nor the search rules out.

    The planner is offered these roles, and any other answer is refused.
    """
    allowed = _written_choices(mention, state)
    ruled_out = set() if has_condition(state, mention) else {"remove"}
    if mention.cue not in {"unclear_bound", "from", "until", "start", "end"}:
        ruled_out |= {"from", "until"}
    # "Change it to 2018" leaves no room to exclude 2018.
    # "Change it to 2018, no, drop it" still needs that choice.
    if mention.alone:
        ruled_out.add("exclude")
    if ROLES[mention.field] is _FILES:
        ruled_out |= _file_limits(mention, state)
    return tuple(
        role
        for role in ROLES[mention.field]
        if role in allowed - ruled_out or role == "unsure"
    )


def offered_roles(
    mention: Mention, searches: Sequence[SearchState]
) -> tuple[str, ...]:
    """Return the roles that fit one of the searches a message may change.

    include has to fit them all. Beside a format in force, it would leave
    open whether that format stays.
    """
    offers = [allowed_roles(mention, search) for search in searches]
    return tuple(
        role
        for role in ROLES[mention.field]
        if (all if role == "include" else any)(role in it for it in offers)
    )


def fitted_role(mention: Mention, role: str, state: SearchState) -> str:
    """Say what a role for one of several searches means for this one.

    Without a format in force, there is nothing that CSV joins or replaces.
    """
    allowed = allowed_roles(mention, state)
    if role in allowed:
        return role
    joins = role in {"also", "only"} and "include" in allowed
    return "include" if joins else "unsure"


def _file_limits(mention: Mention, state: SearchState):
    group = getattr(state, mention.field)
    held = set(getattr(group, "include", ()))
    # Beside a format in force, include would leave its fate open.
    ruled_out = {"include" if held else "also"}
    if mention.field in {"formats", "extensions"} and mention.cue not in {
        "exclude",
        "refused_twice",
        "unclear_refusal",
        "undecided",
    }:
        ruled_out.add("exclude")
    if mention.cue == "unneeded" and held.isdisjoint(mention.values):
        ruled_out.add("remove")
    if mention.cue in {"undecided", "unclear_refusal"} and not set(
        getattr(group, "exclude", ())
    ).isdisjoint(mention.values):
        ruled_out.add("remove")
    if held.issuperset(mention.values):
        ruled_out.add("also")
    return ruled_out


def plain_roles(
    query: str, mentions: Sequence[Mention], state: SearchState
) -> dict[str, str]:
    """Return the roles that need no planner: 那 2016 年呢 asks for 2016.

    A CSV beside the format in force could join or replace it, so it stays
    unsure and the person is told. The same holds for every wish beside a
    word that may refuse it. No code reads the words beside a licence or a
    language, so 不能商用 and the conditions near it ask for nothing.
    """
    doubt = may_refuse(" ".join(words_beside(query, mentions))) or any(
        item.field in CATALOG_FIELDS and item.values for item in mentions
    )
    roles = {}
    for key, mention in numbered(mentions).items():
        offered = {*allowed_roles(mention, state)} - {"unsure", "topic"}
        if mention.cue in UNREAD_CUES:
            offered = set()
        elif "include" in offered:
            offered = {"include"}
        if doubt and not offered <= {"exclude", "remove"}:
            offered = set()
        roles[key] = offered.pop() if len(offered) == 1 else "unsure"
    return roles


def _alternatives(one: Mention, other: Mention):
    """Whether "or" joins them, as in "CC BY or for commercial use"."""
    first, last = sorted((one.span, other.span))
    between = one.source[first[1] : last[0]]
    _, *after = re.split(r"\bor\b|或", between, flags=re.I)
    return bool(after) and is_connecting(after[-1])


def narrowed(
    mentions: Sequence[Mention],
    roles: Mapping[str, str],
    labels: Mapping[str, Mapping[str, Any]],
) -> tuple[Mention, ...]:
    """Let the narrower of two phrases win: 可以商用的 CC BY 資料 means CC BY.

    The values of one condition mean "or", so the wider phrase would bring
    back every open licence. It takes the values of the narrower one, which
    already fulfils it. A phrase that finds no dataset decides nothing, and
    with "or" between two phrases each keeps its values.
    """
    found = {
        item: {
            key
            for key, row in labels.items()
            if not {*item.values}.isdisjoint(_GROUPED[item.field].values(row))
        }
        for number, item in numbered(mentions).items()
        if item.field in _GROUPED
        and roles.get(number) in {"include", "also", "only"}
    }
    values = {}
    for item in sorted(found, key=lambda item: len(found[item])):
        within = (
            value
            for other in values
            if other.field == item.field
            and set() < found[other] < found[item]
            and not _alternatives(other, item)
            for value in values[other]
        )
        values[item] = tuple(within) or item.values
    return tuple(
        replace(item, values=values.get(item, item.values))
        for item in mentions
    )


def says_to_keep(state: SearchState, mention: Mention) -> bool:
    """Whether the wording alone settles that a condition stays."""
    return mention.cue == "keep" and (
        not mention.values or has_condition(state, mention)
    )


def has_condition(state: SearchState, mention: Mention) -> bool:
    """Whether the search has the condition that a removal would name."""
    if mention.cue == "any":
        return True
    condition = getattr(state, mention.field, None)
    if not (condition and mention.values):
        return False
    if mention.field == "place":
        areas = {key.partition(":")[2] for key in mention.values}
        return condition.partition(":")[2] in areas
    if mention.field == "time":
        bounds = condition.start, condition.end
        # "2020" and "2020 to now" can name the period from 2020 on. "2020
        # to 2023" can't.
        from_start = condition.start and UNTIL_NOW.search(mention.text)
        if None in bounds and len({*mention.values}) > 1 and not from_start:
            return False
        return all(
            not bound
            or date_bounds(bound)[side]
            == date_bounds(mention.values[side])[side]
            for side, bound in enumerate(bounds)
        )
    held = {*condition.include, *condition.exclude}
    return not held.isdisjoint(mention.values)
