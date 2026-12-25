"""Declare the conditions that pick from the values of one catalog field.

The search, the website and the page read this table. A new condition needs
its names in the two types and an entry in CHOICES. The index stays the same,
because a search leaves out the datasets that a choice rules out by their IDs.
"""

from __future__ import annotations

import html
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from .policy import catalog_label

CatalogField = Literal["publisher", "data_type", "language", "licence"]
CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
    "licence_include",
    "licence_exclude",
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
    # What the condition says about a dataset, for the planner.
    meaning: str = ""
    # What a question can do with a value. A notice names the rest, which the
    # visitor can still choose from the list on the page.
    from_question: tuple[str, ...] = ("include", "exclude")

    def declared_labels(self, source: Mapping[str, Any]) -> set[str]:
        """Keep only labels the source actually published as plain text."""
        owner, _, name = self.source.rpartition(".")
        held = source.get(owner) if owner else source
        declared = held.get(name) if isinstance(held, dict) else None
        values = (
            declared if isinstance(declared, (list, tuple)) else [declared]
        )
        clean = set()
        for raw in values:
            if not isinstance(raw, str):
                continue
            text = unicodedata.normalize("NFKC", html.unescape(raw))
            # Prose cleanup can hide controls that disqualify a label.
            label = " ".join(part for part in text.split(" ") if part)
            if catalog_label(label):
                clean.add(label)
        return clean.difference(self.gaps, self.groups)

    def declared_groups(self, source: Mapping[str, Any]) -> tuple[str, ...]:
        """Read the publisher's flags that add groups to this choice."""
        return tuple(
            name
            for name, key in self.groups.items()
            if source.get(key) is True
        )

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
    Choice(
        "licence",
        Text("授權", "Licence"),
        "license_id",
        unknown_if_missing=True,
        gaps=("notspecified",),
        # True for the licences that allow any use, also a commercial one.
        groups={"open": "isopen"},
        value_labels={
            "open": Text("開放（可商用）", "Open (commercial use allowed)"),
            # These IDs of CKAN name no version, so the names don't either.
            "cc-by": Text("CC BY", "CC BY"),
            "cc-by-sa": Text("CC BY-SA", "CC BY-SA"),
            "cc-by-nc-sa": Text("CC BY-NC-SA", "CC BY-NC-SA"),
            "cc-zero": Text("CC0 1.0", "CC0 1.0"),
            "pd": Text("公眾領域", "Public domain"),
            "twogd": Text("政府資料開放授權條款", "Taiwan OGDL"),
            "odc-odbl": Text("ODbL 1.0", "ODbL 1.0"),
            "gfdl": Text("GFDL", "GFDL"),
            "other": Text("其他授權", "Another licence"),
        },
        meaning="what people may do with the data, not what it is about",
        # Reading "none that forbids X" as "no X" would offer data that the
        # visitor may not use.
        from_question=("include",),
        aliases=("授權條款", "授权", "license"),
        words={
            "可以商用": ("open",),
            "可商用": ("open",),
            "能商用": ("open",),
            "商業使用": ("open",),
            "商业使用": ("open",),
            "商業用途": ("open",),
            "商业用途": ("open",),
            "開放授權": ("open",),
            "开放授权": ("open",),
            "自由使用": ("open",),
            "use commercially": ("open",),
            "use it commercially": ("open",),
            "use them commercially": ("open",),
            "used commercially": ("open",),
            "commercial use": ("open",),
            "commercial reuse": ("open",),
            "commercial purpose": ("open",),
            "open licence": ("open",),
            "open license": ("open",),
            "openly licensed": ("open",),
            # The open licences allow this too.
            "非商業使用": ("open", "cc-by-nc-sa"),
            "非商業用途": ("open", "cc-by-nc-sa"),
            "非商業": ("open", "cc-by-nc-sa"),
            "非商用": ("open", "cc-by-nc-sa"),
            "非商业": ("open", "cc-by-nc-sa"),
            "non-commercial use": ("open", "cc-by-nc-sa"),
            "non-commercial": ("open", "cc-by-nc-sa"),
            "noncommercial": ("open", "cc-by-nc-sa"),
            "創用 CC": ("cc-by", "cc-by-sa", "cc-by-nc-sa", "cc-zero"),
            "創用CC": ("cc-by", "cc-by-sa", "cc-by-nc-sa", "cc-zero"),
            "Creative Commons": (
                "cc-by",
                "cc-by-sa",
                "cc-by-nc-sa",
                "cc-zero",
            ),
            "CC BY": ("cc-by",),
            "CC BY 4.0": ("cc-by",),
            "CC BY-SA": ("cc-by-sa",),
            "CC BY-SA 4.0": ("cc-by-sa",),
            "CC BY-NC-SA": ("cc-by-nc-sa",),
            "CC BY-NC-SA 4.0": ("cc-by-nc-sa",),
            "Creative Commons Zero": ("cc-zero",),
            "CC0": ("cc-zero",),
            "CC0 1.0": ("cc-zero",),
            "公眾領域": ("pd", "cc-zero"),
            "公有領域": ("pd", "cc-zero"),
            "公有领域": ("pd", "cc-zero"),
            "public domain": ("pd", "cc-zero"),
            "政府資料開放授權條款": ("twogd",),
            "政府資料開放授權": ("twogd",),
            "Open Government Data License": ("twogd",),
            "OGDL": ("twogd",),
            "Open Database License": ("odc-odbl",),
            "ODbL": ("odc-odbl",),
            "GNU Free Documentation License": ("gfdl",),
            "GFDL": ("gfdl",),
            # The site has no dataset with one of these.
            "CC BY-NC": (),
            "CC BY-ND": (),
            "CC BY-NC-ND": (),
            "ODC-By": (),
            "Open Government Licence": (),
            "GNU General Public License": (),
            "Apache License": (),
            "MIT License": (),
            "BSD License": (),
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
