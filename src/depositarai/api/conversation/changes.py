"""Say what one message did to the conditions of a search."""

from collections.abc import Iterable, Iterator
from typing import Any

from depositarai.catalog.choices import CATALOG_FIELDS

from .wire_types import ConditionChanges, SearchState

# A field, the side and mode of its group, and one value.
Condition = tuple[str, str, str, Any]


def condition_changes(
    before: SearchState, after: SearchState
) -> ConditionChanges | None:
    """Compare the conditions before and after a message.

    A first question has nothing to compare with, and a search that never
    had a condition has nothing to say.
    """
    if before == SearchState():
        return None
    old, new = before.time, after.time
    if old and new and old.compile() == new.compile():
        # 2020 and January to December 2020 are one period.
        before = before.model_copy(update={"time": new})
    had, has = list(conditions(before)), list(conditions(after))
    if not (had or has):
        return None
    return ConditionChanges(
        added=_state(item for item in has if item not in had),
        removed=_state(item for item in had if item not in has),
        kept=_state(item for item in has if item in had),
    )


def conditions(state: SearchState) -> Iterator[Condition]:
    """Split a state into single values, such as one format."""
    for field in ("time", "unapplied_time", "place"):
        if value := getattr(state, field):
            yield field, "", "", value
    for field in ("formats", "extensions", *CATALOG_FIELDS):
        if group := getattr(state, field):
            # "CSV and PDF" is not the same condition as "CSV or PDF".
            for value in group.include:
                yield field, "include", group.mode, value
            for value in group.exclude:
                yield field, "exclude", "any", value


def _state(chosen: Iterable[Condition]) -> SearchState:
    fields: dict[str, Any] = {}
    for field, side, mode, value in chosen:
        if side:
            # The included values come first, so their mode counts.
            group = fields.setdefault(field, {"mode": mode})
            group.setdefault(side, []).append(value)
        else:
            fields[field] = value
    return SearchState.model_validate(fields)
