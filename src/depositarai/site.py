"""Describe the CKAN site that the catalog comes from.

``site.json`` holds its address, its names and the table "our field: their
field". Another site gives such a file in the variable DEPOSITAR_SITE. It is
read once at the start, never from a request.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from depositarai.serialization import compact_json, strict_json

_LISTS = {"keywords", "language", "data_type"}
_DATES = {"start_time", "end_time", "created_time"}
# No table can change the ID, the name, the state or "private" of a dataset.
_FIELDS = _LISTS | _DATES | {"title", "notes", "remarks", "spatial"}
_DAY = re.compile(r"\s*([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ].*)?", re.S)
# The host has a dot and is no IP address. The path has no "." or "..".
_ADDRESS = (
    r"https://(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}"
    r"(?:/(?!\.{1,2}(?:/|$))[A-Za-z0-9._~-]+)*"
)
_EXPECTED = {
    "address": "https, a host name and at most a path, without a last slash",
    "name": "zh and en, each with 1 to 60 characters",
    "title": "1 to 40 characters, or no such key",
    "filter": 'one part such as organization:parks, or ""',
    "types": 'a list such as ["info"], or []',
    "fields": f"one of {', '.join(sorted(_FIELDS))}, and a path of 1 to 5 "
    "names such as extras.spatial, or a nonempty list of such paths",
}


class SiteError(ValueError):
    """The site file has a value that the product can't work with."""


@dataclass(frozen=True)
class Site:
    address: str
    name: Mapping[str, str]
    # A part of the site for the catalog, such as "organization:parks".
    filter: str
    # Other types than "dataset" that the catalog takes.
    types: Sequence[str]
    fields: Mapping[str, str | list[str]]
    # What visitors read at the top of the page.
    title: str = "depositar AI"

    def source(self) -> dict[str, Any]:
        """Return what decides about the catalog, so all but the title."""
        return {k: v for k, v in vars(self).items() if k != "title"}

    def translate(self, record: Any) -> Any:
        """Give a downloaded record our field names; keep all other fields."""
        if not isinstance(record, dict):
            return record
        ours = {
            field: _first(record, field, paths)
            for field, paths in self.fields.items()
        }
        if record.get("type") in self.types:
            ours["type"] = "dataset"
        return {**record, **ours} if ours else record


def _paths(paths: str | list[str]) -> list[str]:
    return paths if isinstance(paths, list) else [paths]


def has_value(value: Any) -> bool:
    """Tell whether a field has a value, including unmapped descriptions."""
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and value != []


def _first(record: Mapping[str, Any], field: str, paths: str | list[str]):
    for path in _paths(paths):
        value = _value(field, _look(record, path))
        if has_value(value):
            return value
    return [] if field in _LISTS else None


def _look(value: Any, path: str) -> Any:
    """Follow a path. In a list it collects the values of all entries."""
    for name in path.split("."):
        if isinstance(value, list):
            # CKAN keeps additional fields as a list of keys and values.
            found = [
                entry.get("value" if entry.get("key") == name else name)
                for entry in value
                if isinstance(entry, dict)
            ]
            value = [
                item
                for one in found
                for item in (one if isinstance(one, list) else [one])
                if item is not None
            ]
        else:
            value = value.get(name) if isinstance(value, dict) else None
    return value


def _list_value(value: Any) -> Any:
    # Scheming can store a list as JSON text, also inside a translation.
    # An extras path collects even a single text into a list.
    text = value[0] if isinstance(value, list) and len(value) == 1 else value
    if isinstance(text, str) and text.strip().startswith("["):
        try:
            parsed = strict_json(text.encode())
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(parsed, list):
                value = parsed
    items = value if isinstance(value, list) else [value]
    if all(item is None or isinstance(item, str) for item in items):
        return list(dict.fromkeys(i for i in items if i and i.strip()))
    return value


def original_has_value(field: str, value: Any) -> bool:
    """Count only values that were present before the mapping."""
    return has_value(_value(field, value))


def _value(field: str, value: Any) -> Any:
    """Bring a value into our form. The catalog refuses what is still wrong."""
    if field in _LISTS:
        return _list_value(value)
    if isinstance(value, list) and len(value) < 2:
        value = value[0] if value else None
    day = field in _DATES and isinstance(value, str) and _DAY.fullmatch(value)
    if day:
        # Some sites write the year 1 for "no date".
        return None if day[1].startswith("0001-") else day[1]
    return value


def _match(values: Iterable[Any], pattern: str) -> bool:
    return all(
        isinstance(v, str) and v.isprintable() and re.fullmatch(pattern, v)
        for v in values
    )


def page_title(value: Any) -> str:
    if not _match([value], r"\S(?:.{0,38}\S)?"):
        raise SiteError(f"page.title: expected {_EXPECTED['title']}")
    return value


def catalog_source(value: Any):
    """Compare the catalog settings independently of the page title."""
    if not value:
        return ""
    raw = value.encode() if isinstance(value, str) else compact_json(value)
    return compact_json(read_site(raw).source()).decode()


def read_site(raw: bytes, *, built_in: bool = False) -> Site:
    """Read a site file, and name each key and value that isn't right.

    An address can contain a password, so no message repeats a value. It shows
    an unknown key in quotes and shortened.
    """
    try:
        given = strict_json(raw)
        if not isinstance(given, dict):
            raise ValueError("expected a JSON object")
        if unknown := given.keys() - _EXPECTED.keys():
            raise ValueError(f"unknown key {min(unknown)!r:.42}")
        # Remove after 2027-03-31: earlier site files carry the title.
        site = Site(**given)
        table = site.fields if isinstance(site.fields, dict) else {}
        good = {
            "address": _match([site.address], _ADDRESS),
            "name": isinstance(site.name, dict)
            and site.name.keys() == {"zh", "en"}
            and _match(site.name.values(), r"\S(?:.{0,58}\S)?"),
            "title": _match([site.title], r"\S(?:.{0,38}\S)?"),
            "filter": _match([site.filter], r"(?:[a-z_]+:[A-Za-z0-9_-]+)?"),
            "types": isinstance(site.types, list)
            and _match(site.types, r"[A-Za-z0-9_-]+"),
            "fields": isinstance(site.fields, dict),
        } | {
            f"fields.{field if field in _FIELDS else repr(field):.42}": (
                field in _FIELDS
                and bool(_paths(paths))
                and _match(_paths(paths), r"[^\s.]+(?:\.[^\s.]+){0,4}")
            )
            for field, paths in table.items()
        }
        if wrong := [
            f"{key}: expected {_EXPECTED[key.split('.')[0]]}"
            for key, passed in good.items()
            if not passed
        ]:
            raise ValueError("; ".join(wrong))
    except (ValueError, TypeError) as error:
        raise SiteError(f"site file: {error}") from None
    if (
        not built_in
        and "title" not in given
        and site.address != BUILT_IN.address
    ):
        return replace(site, title=site.name["en"])
    return site


# The page is built with this address and these names.
_default = Path(__file__).with_name("site.json").read_bytes()
BUILT_IN = read_site(_default, built_in=True)
_given = os.environ.get("DEPOSITAR_SITE")
SITE = read_site(_given.encode()) if _given else BUILT_IN
if _title := os.environ.get("DEPOSITAR_PAGE_TITLE"):
    SITE = replace(SITE, title=page_title(_title))
# What the page has to know, if the website runs with another site.
PUBLIC = (
    {}
    if SITE == BUILT_IN
    else {"site": {n: getattr(SITE, n) for n in ("address", "name", "title")}}
)
