"""Describe the CKAN site that the catalog comes from.

``site.json`` holds its address, its names and the table "our field: their
field". Another site gives such a file in the variable DEPOSITAR_SITE. It is
read once at the start, never from a request.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from depositarai.serialization import strict_json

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
    fields: Mapping[str, str]

    def translate(self, record: Any) -> Any:
        """Give a downloaded record our field names; keep all other fields."""
        if not isinstance(record, dict):
            return record
        ours = {
            field: _value(field, _look(record, path))
            for field, path in self.fields.items()
        }
        if record.get("type") in self.types:
            ours["type"] = "dataset"
        return {**record, **ours} if ours else record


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


def _value(field: str, value: Any) -> Any:
    """Bring a value into our form. The catalog refuses what is still wrong."""
    if field in _LISTS:
        items = value if isinstance(value, list) else [value]
        if all(item is None or isinstance(item, str) for item in items):
            return list(dict.fromkeys(i for i in items if i and i.strip()))
        return value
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


def read_site(raw: bytes) -> Site:
    """Read a site file, and refuse each key and value that isn't known."""
    try:
        site = Site(**strict_json(raw))
        good = {
            "address": _match([site.address], _ADDRESS),
            "name": site.name.keys() == {"zh", "en"}
            and _match(site.name.values(), r"\S(?:.{0,58}\S)?"),
            "filter": _match([site.filter], r"(?:[a-z_]+:[A-Za-z0-9_-]+)?"),
            "types": isinstance(site.types, list)
            and _match(site.types, r"[A-Za-z0-9_-]+"),
            "fields": site.fields.keys() <= _FIELDS
            and _match(site.fields.values(), r"[^\s.]+(?:\.[^\s.]+){0,4}"),
        }
    except (ValueError, TypeError, AttributeError) as error:
        raise SiteError(f"site file: {error}") from None
    if wrong := [key for key, passed in good.items() if not passed]:
        raise SiteError("site file: wrong value for " + ", ".join(wrong))
    return site


# The page is built with this address and these names.
BUILT_IN = read_site(Path(__file__).with_name("site.json").read_bytes())
_given = os.environ.get("DEPOSITAR_SITE")
SITE = read_site(_given.encode()) if _given else BUILT_IN
# What the page has to know, if the website runs with another site.
PUBLIC = (
    {}
    if SITE == BUILT_IN
    else {"site": {"address": SITE.address, "name": SITE.name}}
)
