"""Read the publisher's words and their source fields."""

import json
import re
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

from depositarai.api.conversation.wire.public_replies import SourceField
from depositarai.catalog.search_terms import literal_text

from .evidence import Evidence, Preview, description_evidence

_YEAR = re.compile(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)")

_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0003ffff]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")


def absent_words(request: str, dataset: Mapping[str, Any]):
    """Return the parts of a request that a record in its script lacks.

    The model takes them for contents of the dataset unless it is told.
    Across languages the comparison says nothing, so the result is empty.
    """
    # The requested place is a filter, not a word supplied by the publisher.
    fields = [_publisher_fields(dataset)]
    for file in dataset.get("resources", ()):
        if isinstance(file, Preview):
            fields += file.more_columns
    record = literal_text(_normal(json.dumps(fields, ensure_ascii=False)))
    request = _normal(request).casefold()
    if not _HAN.search(record):
        words = re.findall(r"[^\W\d_]{3,}", _HAN.sub(" ", request))
        return [
            word
            for word in words
            if not re.search(rf"(?<![^\W_]){word.rstrip('s')}", record)
        ]
    absent = []
    for run in re.findall(rf"{_HAN.pattern}{{2,}}", request):
        pairs = map("".join, zip(run, run[1:]))
        gaps = "".join(
            pair if literal_text(pair) not in record else " " for pair in pairs
        )
        # Neighbouring pairs share a character: 地籍, 籍圖 is 地籍圖.
        absent += [gap[::2] + gap[-1] for gap in gaps.split()]
    return absent


def _publisher_fields(record: Mapping[str, Any]):
    return {key: value for key, value in record.items() if key != "area"}


def _normal(text: str):
    """Give compatibility characters and hyphens one form."""
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\u2010", "-").replace("\u2011", "-")


_FIELD_NAMES: dict[str, SourceField] = {
    "title": "title",
    "organization": "publisher",
    "coverage": "period",
    "formats": "format",
    "format": "format",
    "name": "filename",
    "columns": "column",
    "excerpt": "excerpt",
}


def _field_name(key: str, record: Mapping[str, Any]) -> SourceField | None:
    if key == "coverage" and record[key].get("source") == "title":
        return "title"
    if (
        key == "name"
        and "description" in record
        and not isinstance(record, Preview)
    ):
        return None
    return _FIELD_NAMES.get(key)


def _fields(record: Mapping[str, Any]) -> Iterator[Evidence]:
    """Keep the model input order, including text that has no card field."""
    resource_id = record.resource_id if isinstance(record, Preview) else None
    for key, item in _publisher_fields(record).items():
        if key == "description":
            yield description_evidence(record, _normal(item))
        elif key == "resources":
            for file in item:
                yield from _fields(file)
        elif key == "columns" and isinstance(record, Preview):
            yield from _values_in_field(
                record.all_columns, "column", resource_id
            )
        else:
            yield from _values_in_field(
                item, _field_name(key, record), resource_id
            )


def _values_in_field(
    value: object, field: SourceField | None, resource_id: str | None
) -> Iterator[Evidence]:
    if isinstance(value, str):
        yield Evidence(field, _normal(value), resource_id)
    elif isinstance(value, dict):
        yield from _values_in_field(list(value.values()), field, resource_id)
    elif isinstance(value, list):
        for item in value:
            yield from _values_in_field(item, field, resource_id)
