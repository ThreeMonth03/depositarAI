"""Declare the conditions that pick from the values of one catalog field.

The search, the website and the page read this table. A new condition needs
its names in the two types and an entry in CHOICES. The index stays the same,
because a search leaves out the datasets that a choice rules out by their IDs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

CatalogField = Literal["publisher", "data_type", "language"]
CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
]


class Text(NamedTuple):
    zh: str
    en: str


@dataclass(frozen=True)
class Choice:
    name: CatalogField
    label: Text
    # The list of the values in a CKAN record, or one text, also in an object.
    source: str
    # The field with the value that the catalog derived for the others.
    derived: str = ""
    # A record without a value may still match, so a filter keeps it.
    unknown_if_missing: bool = False
    # The names of values that the page doesn't show as they are.
    value_labels: Mapping[str, Text] = field(default_factory=dict)
    # Values that only say that the record has none.
    gaps: tuple[str, ...] = ()
    # A value for several others, with the CKAN field that is true for them.
    # Only that field adds it. A record that writes the same name has no value.
    groups: Mapping[str, str] = field(default_factory=dict)
    # What people also call the condition, besides its label.
    aliases: tuple[str, ...] = ()
    # What people write for values. The planner decides what a phrase does.
    # A phrase without values can't be a condition, and a notice says so.
    words: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def values(self, record: Mapping[str, Any]) -> tuple[str, ...]:
        """Return the values of a catalog record, or else the derived one."""
        derived = record.get(self.derived)
        return tuple(record.get(self.name, ())) or (
            (derived,) if derived else ()
        )


CHOICES = (
    Choice("publisher", Text("發布者", "Publisher"), "organization.title"),
    Choice("data_type", Text("資料類型", "Data type"), "data_type"),
    Choice(
        "language",
        Text("語言", "Language"),
        "language",
        derived="inferred_language",
        unknown_if_missing=True,
        aliases=("语言",),
        value_labels={
            "zho": Text("中文", "Chinese"),
            "eng": Text("英文", "English"),
            "tgl": Text("他加祿語", "Tagalog"),
            "cmn": Text("華語", "Mandarin"),
            "nan": Text("閩南語", "Southern Min"),
            "nut": Text("儂語", "Nung"),
            "lha": Text("拉哈語", "Laha"),
        },
    ),
)
CATALOG_FIELDS = tuple(choice.name for choice in CHOICES)


def group_by_values(records):
    """Return for each choice the record IDs under the values they have."""
    groups = {choice.name: {} for choice in CHOICES}
    for identifier, record in records.items():
        for choice in CHOICES:
            ids = groups[choice.name].setdefault(choice.values(record), [])
            ids.append(identifier)
    return groups
