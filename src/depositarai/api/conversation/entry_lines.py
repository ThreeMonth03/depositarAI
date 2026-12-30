"""Write what the catalog says about a dataset itself, a line for each entry.

The model chooses the entries that a question asks for, and a program writes
them. The values are those of the check page and the card, so a dataset has one
answer everywhere.
"""

from collections.abc import Mapping
from typing import Any, Literal, NamedTuple, get_args

from depositarai.api.retrieval.card_fields import (
    MAX_SUMMARY_CHARS,
    licence_line,
)
from depositarai.api.retrieval.card_text import _ellipsize, process_text
from depositarai.catalog.choices import CHOICES_BY_NAME, Text
from depositarai.catalog.public_values import citation_text
from depositarai.conditions.completeness import description_items
from depositarai.conditions.entries import ENTRY_NAMES, LAST_UPDATED, Item

EntryName = Literal[
    "publisher",
    "author",
    "licence",
    "time",
    "place",
    "data_type",
    "language",
    "process",
    "last_updated",
    "file_count",
]
# The check page takes the author only for a dataset without an organization.
# A question is about one of them, so each has its own line here.
_NAMES = ENTRY_NAMES | {
    "publisher": Text("發布單位", "Organization"),
    "author": Text("作者", "Author"),
    "last_updated": LAST_UPDATED,
    "file_count": Text("檔案數", "Files"),
}


class EntryLine(NamedTuple):
    text: Text
    value: Text
    # Without a value, a file may still have the answer.
    has_value: bool


def entry_lines(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    display: Mapping[str, Any],
) -> dict[EntryName, EntryLine]:
    items = description_items(document, metadata, display)
    count = str(document["resource_count"])
    items |= {
        "publisher": _given(citation_text(document["organization_title"])),
        "author": _given(display["citation"].get("author") or ""),
        # As long as on the card, because the check page has less room.
        "process": _given(
            _ellipsize(process_text(document, display), MAX_SUMMARY_CHARS)
        ),
        "last_updated": _given(document["metadata_modified"][:10]),
        "file_count": Item(
            "stated", no_public_files(metadata) or Text(count, count)
        ),
    }
    lines = {key: _line(key, items[key]) for key in get_args(EntryName)}
    # A direct question about the licence gets the same line.
    text = licence_line(document, metadata)
    lines["licence"] = lines["licence"]._replace(text=text)
    return lines


def _given(text: str):
    return Item("stated", Text(text, text)) if text else Item("missing")


def _line(key: EntryName, item: Item):
    (zh, en), value = _NAMES[key], item.value(key)
    return EntryLine(
        Text(f"{zh} — {value.zh}", f"{en} — {value.en}"),
        value,
        item.state in {"stated", "read"},
    )


def no_public_files(metadata: Mapping[str, Any]):
    """Return what the card says for a dataset without public files."""
    access = CHOICES_BY_NAME["file_access"]
    return access.on_card.get(metadata.get("inferred_file_access", ""))
