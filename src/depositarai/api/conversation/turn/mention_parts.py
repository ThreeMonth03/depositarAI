"""What all readers of conditions share: a mention, and its clause."""

import dataclasses
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple, TypeVar

from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
)
from depositarai.api.conversation.places.matching import Anchor
from depositarai.catalog.choices import CatalogField

from .file_polarity import (
    refused_twice,
)
from .operands import Operand
from .wording import (
    keeps_value,
    refusal,
)

# "all" lifts every limit; "other" has no field in the committed state.
Field = Literal[
    "time", "formats", "extensions", "place", CatalogField, "all", "other"
]
# What the wording around a mention settles without the planner.
Cue = Literal[
    "",
    "from",
    "until",
    # Names one end of the period, so the other end stays.
    "start",
    "end",
    "unclear_bound",
    # Two refusals stand around a value, so neither rejects it.
    "refused_twice",
    # A word beside a file value may reject it, but no rule reads it.
    "unclear_refusal",
    # A refusal in the clause may be about it, so the planner must agree.
    "undecided",
    # Asks for this value beside the one in force: 也要 2016.
    "added",
    # 改成 2016 replaces the whole period, not one end of it. 改成 CSV
    # replaces the format.
    "whole",
    "exclude",
    "remove",
    # Only a requirement can end in 不用 CSV 了.
    "unneeded",
    # Inside a quoted title.
    "topic",
    # Results must lie in the place.
    "only",
    # Every file value with this cue is required at once.
    "together",
    # Data with or without it is fine: 不論有沒有 CSV.
    "optional",
    "lunar",
    # Asks for the newest data first, which is an order and no limit.
    "latest",
    # Around the named place, or around the area in force, as in 那附近.
    "nearby",
    # Around a result whose position is unknown: 第二筆附近.
    "beside",
    # Lifts the whole restriction on the field, or keeps it.
    "any",
    "keep",
]


@dataclass(frozen=True)
class Mention:
    field: Field
    text: str
    # Two endpoints, file values, or the area keys that the name may mean.
    values: tuple[str, ...] = ()
    cue: Cue = ""
    # Offsets refer to the normalized question, never to a planner rewrite.
    source: str = dataclasses.field(default="", compare=False, repr=False)
    span: tuple[int, int] = dataclasses.field(
        default=(0, 0), compare=False, repr=False
    )
    # The values of one list, as in "CSV or PDF", have the same number.
    run: int = dataclasses.field(default=0, compare=False)
    # Whether the message asks for this period and says nothing else.
    alone: bool = dataclasses.field(default=False, compare=False)
    # An operator fixes the role, unlike a word that can name a subject.
    signed: bool = dataclasses.field(default=False, compare=False)
    # Relative dates can reveal a reversed range only after conversion.
    reversed_range: bool = dataclasses.field(default=False, compare=False)
    # A feature can name an area and still belong to the subject.
    anchor: Anchor | None = None


class Found(NamedTuple):
    span: tuple[int, int]
    field: Field
    values: tuple[str, ...] = ()
    cue: Cue = ""
    signed: bool = False
    anchor: Anchor | None = None


Item = TypeVar("Item", Operand, Found)


def same_clause(text: str, span: tuple[int, int]):
    """Return the words of the clause on both sides of a mention."""
    before, after = text[: span[0]], text[span[1] :]
    return (
        DATE_CLAUSE.split(before)[-1],
        DATE_CLAUSE.split(after, maxsplit=1)[0],
    )


# 從 2022 年開始 is an open period, not only a new start.
def kept_or(cue: Cue, before: str, after: str) -> Cue:
    """In 不要拿掉台北, the refusal is about the removal."""
    refused = {"exclude", "undecided", "remove"}
    if cue in {"", "unclear_bound", *refused} and keeps_value(before, after):
        return "keep"
    twice = cue in refused and refused_twice(before, after)
    return "refused_twice" if twice else cue


def unread(items: Iterable[Item], found: Sequence[Operand | Found]):
    """Read the words of each item once; repeated readings are dropped."""
    fresh = []
    read = {at for item in found for at in range(*item.span)}
    for item in items:
        characters = range(*item.span)
        if read.isdisjoint(characters):
            read.update(characters)
            fresh.append(item)
    return fresh


def choice_refusal(before: str, after: str):
    # The planner still decides whether to exclude, lift a limit or
    # keep the phrase in the topic. A refusal rules out a request.
    cue = "undecided" if refusal(before, after) else ""
    return kept_or(cue, before, after)
