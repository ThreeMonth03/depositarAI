"""Say how complete the description of a dataset is.

The page of a dataset and the operator's report show the same ten entries.
An entry gets a point if the publisher gave it, and half a point if this site
found it in the title, the text or the files. Data of any quality can have a
complete description, so the points say nothing about the data.

Version 2 of the rules takes the author of a dataset without an organization.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any, Literal, NamedTuple

from depositarai.catalog.choices import CHOICES, Text
from depositarai.catalog.coordinates import points
from depositarai.catalog.formats import declared_format, format_labels
from depositarai.catalog.licences import LICENCE, card_licence, licence_name
from depositarai.catalog.public_values import citation_text
from depositarai.catalog.regions import ENGLISH_COUNTY_NAMES
from depositarai.catalog.resources import MAX_COLUMNS
from depositarai.catalog.search_terms import catalog_comparison_key
from depositarai.catalog.spatial import area_name

from .predicates import project_time

# Change it with the rules, so that nobody compares points of two versions.
RULES_VERSION = 2
State = Literal["stated", "read", "missing", "unreadable"]
POINTS: Mapping[State, float] = {
    "stated": 1,
    "read": 0.5,
    "missing": 0,
    "unreadable": 0,
}
_SHOWN_COLUMNS = 12
_SHOWN_WIDTH = 120
_CHOICES = {choice.name: choice for choice in CHOICES}
_GIVEN = Text("已填寫", "Given")
_MAPPED = Text("有地理範圍", "Mapped area")
_ONLY_TITLE = Text("僅重複標題", "Only repeats the title")
_ADDS_LITTLE = Text("比標題多出的內容很少", "Adds little to the title")
_ONLY_OPEN = Text(
    "僅標示為開放，未註明授權", "Only marked as open, no licence named"
)
_NO_FILES = Text("資料集沒有檔案", "The dataset has no files")
# The codes of depositar. Another site shows its own words.
_DATA_TYPES = {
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
_COORDINATE = re.compile("[座坐]標")
_AXES = (
    re.compile(r"緯度|latitude|(?:^|[_\s])lat(?:$|[_\s])", re.I),
    re.compile(r"經緯?度|longitude|(?:^|[_\s])(?:lon|lng)(?:$|[_\s])", re.I),
)
_DECIMAL = re.compile(r"-?\d+\.\d+")


class Item(NamedTuple):
    state: State
    words: Text = Text("", "")
    # Where this site found it.
    source: Literal["", "title", "text", "files", "coordinates"] = ""


def description_items(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    display: Mapping[str, Any],
):
    """Judge the ten entries without listing the tables."""
    contexts = document["resource_context"]
    return {
        "licence": _licence(document, metadata),
        "notes": _notes(document),
        "formats": _formats(document, metadata),
        "time": _time(metadata),
        "place": _place(metadata, contexts),
        "process": _stated(display["process_step"]),
        "tags": _tags(document, metadata),
        "publisher": _publisher(document, display),
        "language": _language(metadata),
        "data_type": _labels(metadata["data_type"], _DATA_TYPES),
    }


def completeness(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    display: Mapping[str, Any],
):
    """Judge one dataset of a loaded catalog."""
    items = description_items(document, metadata, display)
    return {
        "rules": RULES_VERSION,
        "score": sum(POINTS[item.state] for item in items.values()),
        "items": items,
        "missing": [k for k, item in items.items() if not POINTS[item.state]],
        "tables": _tables(document["resource_context"]),
    }


def _short(text: str):
    """Leave out contact details, and cut it after about two lines."""
    text = citation_text(text.replace("[email removed]", ""))
    width = 0
    for end, character in enumerate(text):
        width += 1 + (unicodedata.east_asian_width(character) in "WF")
        if width > _SHOWN_WIDTH:
            start = text[:end]
            if character.isascii() and character.isalnum():
                # Don't stop within a word.
                start = start.rpartition(" ")[0] or start
            return start.rstrip() + "…"
    return text


def _stated(text: str):
    if not text:
        return Item("missing")
    short = _short(text)
    return Item("stated", Text(short, short) if short else _GIVEN)


def _listed(names: Iterable[Text]):
    names = list(names)
    first, more = names[:4], len(names) - 4
    zh = "、".join(name.zh for name in first)
    en = ", ".join(name.en for name in first)
    if more > 0:
        zh, en = f"{zh}等 {len(names)} 個", f"{en} and {more} more"
    return Text(_short(zh), _short(en))


def _labels(values: Sequence[str], names: Mapping[str, Text]):
    if not values:
        return Item("missing")
    words = _listed(names.get(value) or Text(value, value) for value in values)
    return Item("stated", words if words.zh else _GIVEN)


def _publisher(document: Mapping[str, Any], display: Mapping[str, Any]):
    """Name the organization, or else the author of the record."""
    if name := _short(document["organization_title"]):
        return Item("stated", Text(name, name))
    author = display["citation"].get("author")
    if not author:
        return Item("missing")
    return Item("stated", Text(f"作者：{author}", f"Author: {author}"))


def _notes(document: Mapping[str, Any]):
    notes = document["notes"]
    if not _repeats(notes, document["title"]):
        return _stated(notes)
    given, title = map(catalog_comparison_key, (notes, document["title"]))
    # Signs alone, such as "……", say nothing.
    if not given:
        return Item("missing")
    return Item("missing", _ONLY_TITLE if given == title else _ADDS_LITTLE)


def _repeats(notes: str, title: str):
    """Tell whether a description adds at most two characters to the title."""
    if notes == title:
        return True
    notes, title = map(catalog_comparison_key, (notes, title))
    if len(notes) > len(title) + 2:
        return False
    same = SequenceMatcher(None, notes, title, autojunk=False)
    parts = [part.size for part in same.get_matching_blocks()]
    return len(notes) - sum(size for size in parts if size > 1) <= 2


def _tags(document: Mapping[str, Any], metadata: Mapping[str, Any]):
    words = [*document["tags"], *metadata["keywords"]]
    topics = [word for word in words if re.fullmatch(r"Q\d+", word)]
    if words and len(topics) == len(words):
        plural = "s" * (len(topics) > 1)
        return Item(
            "stated",
            Text(
                f"{len(topics)} 個 Wikidata 主題",
                f"{len(topics)} Wikidata topic{plural}",
            ),
        )
    return _labels([word for word in words if word not in topics], {})


def _time(metadata: Mapping[str, Any]):
    time = project_time(metadata)
    if time["time_status"] == "invalid":
        return Item("unreadable")
    if time["time_status"] == "absent":
        return Item("missing")
    if time["time_source"] == "title":
        return Item("read", _period(metadata["title_coverage"]), "title")
    return Item("stated", _period(metadata["temporal"]))


def _period(dates: Mapping[str, str | None]):
    start, end = dates["start"], dates["end"]
    if start and end and start != end:
        return Text(f"{start} 到 {end}", f"{start} to {end}")
    if start and end:
        return Text(start, start)
    if start:
        return Text(f"{start} 起", f"Since {start}")
    return Text(f"到 {end} 為止", f"Until {end}")


def _place(metadata: Mapping[str, Any], contexts: Sequence[Mapping[str, Any]]):
    extent = metadata.get("extent", {})
    county = metadata.get("inferred_county")
    towns = extent.get("codes") or ([county] if county else [])
    codes = dict.fromkeys(town[:5] for town in towns)
    words = _listed(Text(area_name(c), ENGLISH_COUNTY_NAMES[c]) for c in codes)
    source = extent.get("provenance")
    if source in {"geometry", "bbox_derived"}:
        return Item("stated", words if codes else _MAPPED)
    if codes:
        files = source == "file_coordinates"
        return Item("read", words, "files" if files else "text")
    if found := _coordinates(contexts):
        return Item("read", found, "coordinates")
    return Item("unreadable" if metadata["spatial_issues"] else "missing")


def _coordinates(contexts: Sequence[Mapping[str, Any]]):
    """Find columns for both axes, or both in a row without names."""
    for context in contexts:
        columns = context["columns"]
        names = [
            column
            for column in columns
            if _COORDINATE.search(column)
            and not any(axis.search(column) for axis in _AXES)
        ][:2] or [next(filter(axis.search, columns), "") for axis in _AXES]
        if all(names):
            return _listed(Text(name, name) for name in dict.fromkeys(names))
        for pair in zip(columns, columns[1:]):
            text = ", ".join(pair)
            if all(map(_DECIMAL.fullmatch, pair)) and next(points(text), None):
                return Text(text, text)
    return None


def _language(metadata: Mapping[str, Any]):
    choice = _CHOICES["language"]
    codes = choice.values(metadata)
    item = _labels(codes, choice.value_labels)
    if metadata["language"] or not codes:
        return item
    return Item("read", item.words, "text")


def _licence(document: Mapping[str, Any], metadata: Mapping[str, Any]):
    licence = card_licence(document, metadata)
    if licence is None:
        return Item("missing")
    if licence.get("id") in LICENCE.groups:
        return Item("missing", _ONLY_OPEN)
    return Item("stated", licence_name(licence))


def _formats(document: Mapping[str, Any], metadata: Mapping[str, Any]):
    # A card shows these labels, too.
    item = _labels(format_labels(document, metadata), {})
    if item.state == "missing":
        return (
            item
            if document["resource_count"]
            else item._replace(words=_NO_FILES)
        )
    if any(map(declared_format, metadata["resource_evidence"])):
        return item
    return Item("read", item.words, "files")


def _tables(contexts: Sequence[Mapping[str, Any]]):
    """List the columns once for all files that have the same ones."""
    groups: dict[tuple[Any, ...], list[str]] = {}
    for context in contexts:
        if columns := tuple(context["columns"]):
            layout = context.get("csv_layout") or {}
            # Without a layout, the catalog may have cut the columns off.
            known = len(columns) if len(columns) < MAX_COLUMNS else None
            count = layout.get("column_count", known)
            places = tuple(layout.get("positions", ()))
            key = columns, count, layout.get("header_line"), places
            groups.setdefault(key, []).append(citation_text(context["name"]))
    return [
        {
            "files": files,
            "columns": [citation_text(c) for c in columns[:_SHOWN_COLUMNS]],
            "count": count,
            "named": not _is_data(columns),
        }
        for (columns, count, *_), files in groups.items()
    ]


def _is_data(columns: Sequence[str]):
    """Tell a row of measurements from the names of columns, such as years."""
    numbers = [c for c in columns if re.fullmatch(r"-?\d+(?:\.\d+)?", c)]
    return len(numbers) * 2 >= len(columns) and any(
        map(_DECIMAL.fullmatch, numbers)
    )
