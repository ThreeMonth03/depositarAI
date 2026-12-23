"""Describe one committed search: its edits, its notices and its trace."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from depositarai.catalog.policy import CATALOG_FIELDS
from depositarai.planning.conditions import is_area_preference

from ..shared.stages import Action, ConditionOutcome, record_planning
from . import cues
from . import notices as condition_notices
from .calendar import reading_notices
from .catalog_edits import CatalogEdit, CatalogInclude
from .civil_dates import compares_quantities
from .condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .file_edits import (
    ExtensionEdit,
    ExtensionInclude,
    FormatEdit,
    IncludeEdit,
)
from .file_grounding import split_clauses
from .notice_codes import coded, join_notices
from .planner_models import PlaceEdit, SearchAction, TurnPlan
from .public_replies import MESSAGES
from .turn.apply import Applied
from .turn.mentions import Mention
from .turn.roles import holds
from .turn.wording import asks_for_these_only
from .wire_types import PLACE_FIELDS, SearchState

MAX_NOTICES = 4
_YEARS = MIN_CONDITION_YEAR, MAX_CONDITION_YEAR
_CONDITION_LABELS = (
    ("place", "地區"),
    ("time", "時間"),
    ("unapplied_time", "農曆日期"),
    ("formats", "檔案格式"),
    ("extensions", "副檔名"),
    ("publisher", "發布者"),
    ("data_type", "資料類型"),
    ("language", "語言"),
)
# The fields that hold several values, with the parts of their edits.
_GROUPS = {
    "formats": (FormatEdit, IncludeEdit),
    "extensions": (ExtensionEdit, ExtensionInclude),
    **dict.fromkeys(CATALOG_FIELDS, (CatalogEdit, CatalogInclude)),
}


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
        for name, kinds in _GROUPS.items()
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
    kind: str,
) -> list[str]:
    """Name what the search left out and how it read the rest."""
    kept = [
        mention
        for mention, place in zip(mentions, applied.placed.values())
        if place == "state"
    ]
    notices = [*applied.notices, *_unread_clauses(query, mentions)]
    state = applied.state
    if previous.has_search and ("all", "any") in {
        (mention.field, mention.cue) for mention in kept
    }:
        notices.append(clear_all_notice(previous, state))
    elif kind == "new_search":
        notices.append(_ended_notice(previous, state))
    elif kind == "refine":
        notices += _lost_notices(query, previous, state, mentions, kept)
    if state.unapplied_time and state.unapplied_time != (
        previous.unapplied_time
    ):
        notices.append(MESSAGES["lunar_time_unapplied"])
    for mention in kept:
        if mention.field == "time" and mention.values:
            notices += reading_notices(mention.text, _YEARS)
    if cues.is_value_question(query):
        notices.append(MESSAGES["value_not_answered"])
    return pack_notices(notices)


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


def clear_all_notice(previous: SearchState, state: SearchState) -> str:
    """Name the conditions that ended, or say that there were none."""
    if any(getattr(previous, field) for field, _ in _CONDITION_LABELS):
        return _ended_notice(previous, state)
    return coded("conditions_cleared", "目前沒有已套用的條件。", labels=[])


def _ended_notice(previous, state, fields=tuple(dict(_CONDITION_LABELS))):
    """Name the conditions that ended, and not those that the user kept."""
    ended = {
        field: label
        for field, label in _CONDITION_LABELS
        if field in fields
        and getattr(previous, field)
        and not getattr(state, field)
    }
    if not ended:
        return ""
    return coded(
        "conditions_cleared",
        f"已清除的條件：{'、'.join(ended.values())}。",
        labels=[{"kind": "category", "value": field} for field in ended],
    )


def _lost_notices(query, previous, state, mentions, kept):
    """Name what a refinement ended although the message did not say so."""
    if any(item.field == "time" and item.cue != "any" for item in kept):
        yield _opened_end_notice(previous.time, state.time)
    ends = [
        item for item in mentions if item.cue in {"any", "exclude", "remove"}
    ]
    if any(item.field == "all" for item in ends):
        return
    # Another period or place replaces the one in force by its name.
    said = {item.field for item in mentions if not holds(previous, item)}
    said.update(item.field for item in ends)
    yield _ended_notice(previous, state, {"time", "place", "language"} - said)
    if not _replaces_files(query, mentions):
        yield _lost_files_notice(previous, state, ends)


def _replaces_files(query, mentions):
    """Whether 只要 CSV ends the other formats, unlike "just add CSV"."""
    cues = {
        item.cue
        for item in mentions
        if item.field in {"formats", "extensions"}
    }
    joins = "whole" not in cues and cues & {"added", "keep"}
    return asks_for_these_only(query) and not joins


def _lost_files_notice(previous, state, ends):
    """Name each file value that the search lost, apart from the given ones."""
    lifted = {item.field for item in ends if not item.values}
    named = {value for item in ends for value in item.values}
    lost = [
        value
        for field in ("formats", "extensions")
        if field not in lifted
        for value in _included(previous, field)
        if value not in named.union(_included(state, field))
    ]
    if not lost:
        return ""
    return coded(
        "conditions_cleared",
        f"已清除的條件：{'、'.join(lost)}。",
        labels=list(condition_notices.omission_labels(lost)),
    )


def _included(state, field):
    return getattr(getattr(state, field), "include", ())


def _opened_end_notice(previous, period):
    """Say that "until 2015" ended a period that started in 2018."""
    if not (previous and period):
        return ""
    if previous.start and not period.start:
        label = condition_notices.period_label(previous.start, None)
    elif previous.end and not period.end:
        label = condition_notices.period_label(None, previous.end)
    else:
        return ""
    return coded(
        "conditions_cleared",
        f"已清除的條件：{label}。",
        labels=list(condition_notices.omission_labels([label])),
    )


def pack_notices(notices: Sequence[str]) -> list[str]:
    """Join the notices beyond the limit into the last one."""
    notices = list(dict.fromkeys(filter(None, notices)))
    if len(notices) <= MAX_NOTICES:
        return notices
    last = MAX_NOTICES - 1
    return [*notices[:last], join_notices(notices[last:])]


def plain_search(text: str, previous: SearchState, reason: str):
    """Commit a search for the literal text, which ends every condition."""
    dropped = [
        (field, "年份或時間範圍" if field == "time" else label)
        for field, label in _CONDITION_LABELS
        if getattr(previous, field)
    ]
    labels = [label for _, label in dropped]
    code = "degraded" if reason == "none" else reason
    message = str(MESSAGES[code])
    if labels:
        message += f"上一輪的{'、'.join(labels)}沒有沿用。"
    message += "如需套用條件，請使用條件列。"
    return (
        SearchState(topic=text),
        coded(
            code,
            message,
            labels=list(condition_notices.omission_labels(labels)),
        ),
        [field for field, _ in dropped],
    )


def record_commit(
    action: str,
    previous: SearchState,
    state: SearchState,
    omitted: Sequence[str] = (),
) -> None:
    """Trace what became of each condition."""
    outcomes = {
        field: [outcome]
        for field in ("time", "place", *_GROUPS)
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
