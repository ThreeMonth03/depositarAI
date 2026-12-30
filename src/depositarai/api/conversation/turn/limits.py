"""Name the limits of a search, and read the planner's answer for each."""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.conversation.notices import area_label, period_label
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.catalog.choices import CHOICES, Choice

from .mention_parts import Mention, conditions_of, numbered
from .roles import offered_roles, says_to_keep
from .topic_text import only_conditions, says_more

LIMIT_ROLES = ("keep", "remove")

_FIELD_NAMES = {
    "time": "period",
    "formats": "file format",
    "extensions": "file suffix",
    "place": "place",
    **{
        choice.name: f"dataset {choice.label.en.lower()}" for choice in CHOICES
    },
    "all": "every limit",
    "other": "other condition",
}
# Beside a phrase, the name also says what the condition means.
FIELD_MEANINGS = _FIELD_NAMES | {
    choice.name: f"{_FIELD_NAMES[choice.name]}: {choice.meaning}"
    for choice in CHOICES
    if choice.meaning
}
_FIELDS = {label: name for name, label in _FIELD_NAMES.items()}


def subject_and_filters(state: SearchState):
    """Describe the subject and the limits of a search for the planner."""
    period = state.time and period_label(state.time.start, state.time.end)
    lunar = state.unapplied_time and state.unapplied_time.text
    search = {
        "subject": state.topic,
        "period": period or lunar,
        "file format": _file_label(state.formats),
        "file suffix": _file_label(state.extensions),
        "place": state.place and area_label(state.place),
        **{
            _FIELD_NAMES[choice.name]: _choice_label(
                choice, getattr(state, choice.name)
            )
            for choice in CHOICES
        },
    }
    return {name: value for name, value in search.items() if value}


def asked_limits(
    query: str, mentions: Sequence[Mention], *searches: SearchState
):
    """Name the limits of these searches that the planner answers for.

    改成 PDF has no words that could be about another limit. In "the novel
    1984", the year can be a part of the subject. Then its field is open. A
    bare name is only a word so far, so 英文 alone leaves every limit open.
    """
    conditions, _ = conditions_of(mentions, {})
    settling = [
        item
        for item in conditions
        if not item.values
        or all(says_to_keep(search, item) for search in searches)
        or "topic" not in offered_roles(item, searches)
    ]
    limits = _open_limits(settling, *searches)
    return [] if limits and only_conditions(query, conditions) else limits


def _open_limits(conditions: Sequence[Mention], *searches: SearchState):
    """Name the limits of these searches that no condition is about."""
    settled = {"subject", *(_FIELD_NAMES[item.field] for item in conditions)}
    limits = [
        name
        for search in searches
        if search.has_search
        for name in subject_and_filters(search)
    ]
    return [name for name in dict.fromkeys(limits) if name not in settled]


def _choice_label(choice: Choice, group: CatalogCondition | None):
    """Show a count when the values are words of the catalog."""
    if group is None:
        return None
    values = {*group.include, *group.exclude}
    if values <= {*choice.value_labels}:
        return _file_label(group)
    sides = (group.include, "selected"), (group.exclude, "excluded")
    return ", ".join(
        f"{len(values) if values[1:] else 'one'} {side}"
        for values, side in sides
        if values
    )


def _file_label(
    group: CatalogCondition | FormatCondition | ExtensionCondition | None,
):
    if group is None:
        return None
    joiner = " and " if group.mode == "all" else " or "
    excluded = [f"not {value}" for value in group.exclude]
    included = [joiner.join(group.include)] if group.include else []
    return ", ".join(included + excluded)


def own_limits(
    raw: Mapping[str, Any],
    query: str,
    state: SearchState,
    mentions: Sequence[Mention],
) -> dict[str, str]:
    """Take the answers about the limits in force that add something.

    The words that the program knows come first. 取消所有條件 ends every
    limit, and no word of 換成石虎，其他條件不變 is left to end one. An answer
    that only repeats the kind says nothing, and the program may correct the
    kind.
    """
    given, topic, roles = raw.get("limits", {}), raw["topic"], raw["roles"]
    settling = [
        (item, roles.get(key))
        for key, item in numbered(mentions).items()
        if roles.get(key) != "topic"
    ]
    conditions = [item for item, _ in settling]
    if ("all", "remove") in {(item.field, role) for item, role in settling}:
        return {}
    # "The location is up to you" has only words that name no subject.
    settled = topic or conditions
    if settled and not says_more(query, topic or "", conditions):
        return {}
    limits = _open_limits(conditions, state)
    answers = {name: given[name] for name in limits if name in given}
    starts_over = raw["kind"] == "new_search"
    # 改成 PDF asks for a condition, and 其他不變 keeps some limit.
    wants_some = any(
        says_to_keep(state, item) or role not in {"remove", None}
        for item, role in settling
    )
    if {*answers.values()} == {"remove"} and (
        starts_over or wants_some and len(answers) > 1
    ):
        return {}
    told = "keep" if starts_over and topic else "remove"
    return {
        _FIELDS[name]: told
        for name, answer in answers.items()
        if answer == told
    }
