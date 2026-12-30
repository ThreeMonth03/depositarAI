"""Declare the conditions that pick from the values of one catalog field.

The search, the website and the page read this table, also for the buttons,
the help page and what a result says. A new condition needs its names in the
two types and an entry in CHOICES. The index stays the same, because a search
leaves out the datasets that a choice rules out by their IDs.
"""

from __future__ import annotations

import html
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from .names import read_names
from .policy import catalog_label

CatalogField = Literal[
    "publisher", "data_type", "language", "licence", "file_access"
]
CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
    "licence_include",
    "licence_exclude",
    "file_access_include",
    "file_access_exclude",
]


class Text(NamedTuple):
    zh: str
    en: str


@dataclass(frozen=True)
class Choice:
    name: CatalogField
    label: Text
    # The list of the values in a CKAN record, or one text, also in an object.
    # It is empty if CKAN has no field for them.
    source: str = ""
    # The field with the value that a step of the catalog found.
    derived: str = ""
    # Many searches need the condition, so its button is always in the row.
    # The others are behind "More" until they are set.
    common: bool = False
    # A record without a value may still match, so a filter keeps it.
    unknown_if_missing: bool = False
    # The names of values that the page doesn't show as they are.
    value_labels: Mapping[str, Text] = field(default_factory=dict)
    # More of these names. The planner isn't told such a value of a filter.
    catalog_labels: Mapping[str, Text] = field(default_factory=dict)
    # What a result says if it has this value. For other values, it is silent.
    on_card: Mapping[str, Text] = field(default_factory=dict)
    # Then the result also links to the page of the publisher.
    ask_publisher: tuple[str, ...] = ()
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
    # A few of them, for the help page.
    examples: Text | None = None
    # What the condition says about a dataset, for the planner.
    meaning: str = ""
    # What a question can do with a value. A notice names the rest, which the
    # visitor can still choose from the list on the page.
    from_question: tuple[str, ...] = ("include", "exclude")

    @property
    def all_labels(self) -> dict[str, Text]:
        """Name the values as people read them."""
        return {**self.value_labels, **self.catalog_labels}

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


_LICENCE_LABELS = {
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
}

_FILE_ACCESS_LABELS = {
    "available": Text("有提供檔案", "Files provided"),
    "on_request": Text(
        "未公開（可洽發布者）", "Not public (ask the publisher)"
    ),
    "none": Text("沒有提供檔案", "No files provided"),
}

# The codes of depositar. Another site shows its own words.
_DATA_TYPE_LABELS = {
    "archive": Text("壓縮檔", "Archive"),
    "code": Text("程式碼", "Code"),
    "config": Text("設定檔", "Configuration"),
    "database": Text("資料庫", "Database"),
    "doc": Text("文件", "Document"),
    "graphic": Text("圖形", "Graphic"),
    "image": Text("影像", "Image"),
    "multimedia": Text("多媒體", "Multimedia"),
    "network": Text("網路資料", "Network data"),
    "other": Text("其他", "Other"),
    "raw": Text("原始資料", "Raw data"),
    "science": Text("科學資料", "Scientific data"),
    "software": Text("軟體", "Software"),
    "structured": Text("結構化資料", "Structured data"),
    "text": Text("文字", "Text"),
}

CHOICES = (
    Choice("publisher", Text("發布者", "Publisher"), "organization.title"),
    Choice(
        "data_type",
        Text("資料類型", "Data type"),
        "data_type",
        catalog_labels=_DATA_TYPE_LABELS,
    ),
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
        catalog_labels={
            "deu": Text("德文", "German"),
            "ind": Text("印尼文", "Indonesian"),
            "jpn": Text("日文", "Japanese"),
            "nld": Text("荷蘭文", "Dutch"),
            "spa": Text("西班牙文", "Spanish"),
            "vie": Text("越南文", "Vietnamese"),
        },
    ),
    Choice(
        "licence",
        Text("授權", "Licence"),
        "license_id",
        common=True,
        unknown_if_missing=True,
        gaps=("notspecified", "UNKNOWN"),
        # True for the licences that allow any use, also a commercial one.
        groups={"open": "isopen"},
        value_labels=_LICENCE_LABELS,
        meaning="what people may do with the data, not what it is about",
        # Reading "none that forbids X" as "no X" would offer data that the
        # visitor may not use.
        from_question=("include",),
        aliases=("授權條款", "授权", "license"),
        examples=Text("可以商用、CC BY", "for commercial use, CC BY"),
        words=read_names("licence", {*_LICENCE_LABELS, "notice"})["names"],
    ),
    Choice(
        "file_access",
        # Not "Files", because "any files about rivers" would lift it then.
        Text("取得方式", "File access"),
        derived="inferred_file_access",
        common=True,
        # A catalog from before the step has no value.
        unknown_if_missing=True,
        value_labels=_FILE_ACCESS_LABELS,
        on_card={
            "on_request": Text(
                "檔案未公開，請洽發布者。",
                "Files not public. Ask the publisher.",
            ),
            "none": Text("沒有提供檔案。", "No files provided."),
        },
        ask_publisher=("on_request",),
        meaning="whether people can download its files",
        from_question=("include",),
        examples=Text("可以下載", "that I can download"),
        words=read_names("file_access", _FILE_ACCESS_LABELS)["names"],
    ),
)
CHOICES_BY_NAME = {choice.name: choice for choice in CHOICES}
CATALOG_FIELDS = tuple(CHOICES_BY_NAME)
# Those that a publisher can fill in. A step fills the others.
CKAN_CHOICES = tuple(choice for choice in CHOICES if choice.source)


def empty_choices(
    records: Mapping[str, Mapping[str, Any]],
) -> frozenset[CatalogField]:
    """Return the choices for which no record has a value.

    A catalog from before a new step has none for it yet, and another site
    may never fill a field. Such a condition could only make every result
    uncertain, so the search doesn't offer it.
    """
    return frozenset(
        choice.name
        for choice in CHOICES
        if not any(map(choice.values, records.values()))
    )


def group_by_values(records: Mapping[str, Mapping[str, Any]]):
    """Return for each choice the record IDs under the values they have."""
    groups = {choice.name: {} for choice in CHOICES}
    for identifier, record in records.items():
        for choice in CHOICES:
            ids = groups[choice.name].setdefault(choice.values(record), [])
            ids.append(identifier)
    return groups
