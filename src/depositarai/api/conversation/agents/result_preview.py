"""Fit a tool result into the space left for it in the model request."""

import json
from bisect import bisect_right
from typing import Any

from pydantic import BaseModel

from depositarai.extension import List, Table, Text

from .ask import json_size


def as_data(result: Any, size: int):
    """Return a result as JSON data, or its start if it is long.

    :raises TypeError: for a result that JSON can't hold.
    :raises UnicodeEncodeError: for a text with a broken character.
    """
    is_table = isinstance(result, Table)
    is_list = isinstance(result, List)
    if isinstance(result, BaseModel):
        display = isinstance(result, Text | Table | List)
        result = result.model_dump(
            mode="json", exclude={"kind"} if display else None
        )
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    # Python can hold a broken character, but no request can.
    text.encode()
    if len(text) <= size:
        return json.loads(text)
    if is_table:
        return _first_rows(result, size)
    if is_list:
        return _list_preview(result, size)
    if (
        isinstance(result, dict)
        and "cut" not in result
        and (cut := _short_fields(result, size))
    ):
        return cut
    preview = {"start": "", "note": "the rest is too long"}
    return {**preview, "start": _start(text, size - json_size(preview))}


def _start(text: str, left: int):
    lengths = range(1, len(text) + 1)
    count = bisect_right(lengths, left, key=lambda n: json_size(text[:n]) - 2)
    return text[:count]


def _short_fields(data: dict[str, Any], size: int):
    """Cut only the longest field, because another can name the next page."""
    longest = max(data, key=lambda name: json_size(data[name]))
    value = data[longest]
    if isinstance(value, list):

        def first(count: int):
            note = f"{longest}: the first {count} of {len(value)}"
            return {**data, longest: value[:count], "cut": note}

        # The search takes a few looks, even at a list of 200,000 items.
        count = bisect_right(
            range(1, len(value)), size, key=lambda n: json_size(first(n))
        )
        if count:
            return first(count)
    cut = {**data, longest: "", "cut": f"{longest}: only its start"}
    if (left := size - json_size(cut)) < 1:
        return None
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False)
    )
    return {**cut, longest: _start(text, left)}


def _list_preview(data: dict[str, Any], size: int):
    """Keep the numbering even when the titles alone need shortening."""
    items = dict(enumerate(data["items"], 1))
    notes = {str(n): item["note"] for n, item in items.items() if item["note"]}
    longest = max(len(item["text"]) for item in items.values())

    def titles(width: int):
        return {
            str(n): item["text"]
            if len(item["text"]) <= width
            else item["text"][: width - 1] + "…"
            for n, item in items.items()
        }

    full = titles(longest)

    complete = _numbered_list(full, notes, len(notes))
    if json_size(complete) <= size:
        return complete

    def shortened(width: int):
        preview = _numbered_list(titles(width), {}, len(notes))
        left_out = f", {preview['note']}" if notes else ""
        return {**preview, "note": f"titles shortened{left_out}"}

    if json_size(_numbered_list(full, {}, len(notes))) > size:
        width = bisect_right(
            range(1, longest + 1), size, key=lambda n: json_size(shortened(n))
        )
        if width:
            return shortened(width)
        # At 250 characters, 20 numbered ellipses leave room only for
        # a short note. A zero width would keep all but the last letter.
        note = "all text cut" if notes else "titles cut"
        preview = {"titles": titles(1), "note": note}
        if json_size(preview) > size:
            # Even one character can take two places in JSON.
            preview["titles"] = {str(n): "…" for n in items}
        return preview

    descriptions = {}
    for number, note in notes.items():
        candidate = {**descriptions, number: note}
        if json_size(_numbered_list(full, candidate, len(notes))) <= size:
            descriptions = candidate
    return _numbered_list(full, descriptions, len(notes))


def _numbered_list(
    titles: dict[str, str], descriptions: dict[str, str], total: int
):
    preview: dict[str, Any] = {"titles": titles}
    if descriptions:
        preview["descriptions"] = descriptions
    missing = total - len(descriptions)
    if missing:
        noun = "description" if missing == 1 else "descriptions"
        preview["note"] = f"{missing} {noun} omitted"
    return preview


def _first_rows(table: dict[str, Any], size: int):
    """Keep the whole rows that fit, and say how many there are."""
    rows = table["rows"]
    for count in range(len(rows) - 1, -1, -1):
        note = f"the first {count} of {len(rows)} rows"
        cut = {**table, "rows": rows[:count], "note": note}
        if json_size(cut) <= size:
            return cut
    return {"rows": [], "note": f"the first 0 of {len(rows)} rows"}
