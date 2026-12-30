"""What all readers of conditions share: a mention, and its clause."""

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple, TypeVar

from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    TOKEN_END,
    TOKEN_START,
    same_clause,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    bound_label,
    excludes_period,
    upper_bound,
)
from depositarai.api.conversation.format_wording import FORMAT_LABEL
from depositarai.api.conversation.places.matching import Anchor
from depositarai.catalog.choices import CatalogField

from .file_polarity import (
    refused_twice,
    separates_values,
)
from .operands import Operand
from .wording import (
    adds_period,
    keeps_value,
    refusal,
    replaces_others,
)

MAX_MENTIONS = 12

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
    # A catalog name without words that ask for it. It can be the subject.
    bare: bool = dataclasses.field(default=False, compare=False)

    def overlaps(self, other: "Mention"):
        """Whether both were read from some of the same words."""
        return self.span[0] < other.span[1] and other.span[0] < self.span[1]


class Found(NamedTuple):
    span: tuple[int, int]
    field: Field
    values: tuple[str, ...] = ()
    cue: Cue = ""
    signed: bool = False
    anchor: Anchor | None = None
    bare: bool = False


Item = TypeVar("Item", Operand, Found)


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


def numbered(mentions: Sequence[Mention]) -> dict[str, Mention]:
    """Give each mention the number that the planner knows it by."""
    return {str(number): item for number, item in enumerate(mentions, 1)}


def conditions_of(
    mentions: Sequence[Mention], roles: Mapping[str, str]
) -> tuple[tuple[Mention, ...], dict[str, str]]:
    """Leave out the bare names that are only words of the message.

    Without a role, a bare name is no condition yet, unless the message keeps
    it: that wording needs no role. An unsure name stays, so a notice tells
    that it is no filter. If the message also refuses the name, it stays with
    its role, so the topic keeps it: Moon Lab history, not from Moon Lab.
    """
    refused = [item.values for item in mentions if item.cue == "undecided"]
    kept = [
        (item, roles.get(key))
        for key, item in numbered(mentions).items()
        if not item.bare
        or roles.get(key, "keep" if item.cue == "keep" else "topic") != "topic"
        or (key in roles and not item.cue and item.values in refused)
    ]
    items = tuple(item for item, _ in kept)
    given = zip(numbered(items), (role for _, role in kept), strict=True)
    return items, {key: role for key, role in given if role}


_MINUS = re.compile(rf"{TOKEN_START}-$")
_TOKEN_END = re.compile(TOKEN_END)


def _signed(text: str, item: Found, following: Found | None):
    """Attach a sign only to the value it touches, outside quoted titles."""
    start, end = item.span
    if not item.values or not _TOKEN_END.match(text, end):
        return item
    before = text[:start]
    if item.field in {"formats", "extensions", "place"} and _MINUS.search(
        before
    ):
        return _negative(item, start - 1)
    if item.field == "formats" and (label := FORMAT_LABEL.search(before)):
        if "-" in label[0]:
            return _negative(item, label.start())
        # A single heading for a list, as in 格式:PDF 或 XLSX, belongs
        # to the list. Its members keep their separate planner phrases.
        if (
            following
            and following.field == item.field
            and separates_values(text[end : following.span[0]])
        ):
            return item
        return item._replace(span=(label.start(), end), signed=True)
    if item.field == "time" and (bound := bound_label(before)):
        return _signed_bound(item, before, bound)
    return item


def _signed_bound(item: Found, before: str, bound: re.Match[str]):
    cue = item.cue
    if cue in {"", "unclear_bound", "added", "whole", "from", "until"}:
        cue = "until" if upper_bound(bound) else "from"
    if excludes_period(before[: bound.start()], ""):
        cue = "exclude"
    return item._replace(
        span=(bound.start(), item.span[1]), cue=cue, signed=True
    )


def _negative(item: Found, start: int):
    """A second refusal cannot make the first one a requirement."""
    cue: Cue = "refused_twice" if item.cue else "exclude"
    return item._replace(span=(start, item.span[1]), cue=cue, signed=True)


def _without_values(
    spans: Iterable[tuple[int, int]],
    found: Sequence[Found],
    field: Field = "time",
):
    return unread((Found(span, field) for span in spans), found)


def _direction(
    text: str,
    item: Operand | Found,
    end: int,
    *,
    ends: bool,
    first: bool = False,
) -> Cue:
    """Say whether the value replaces those in force or joins them."""
    before = text[end : item.span[0]]
    # After another value, as in 把 PDF 換成 CSV, 換成 replaces only that one.
    # With "first", the message has no other value of this field before it.
    first = first or not end or bool(DATE_CLAUSE.search(before))
    if first and replaces_others(before):
        return "whole"
    after = same_clause("", text[item.span[1] :])[1] if ends else ""
    return "added" if adds_period(before, after) else ""
