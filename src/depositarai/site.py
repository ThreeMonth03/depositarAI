"""Describe the CKAN site that the catalog comes from.

``site.json`` holds its address, its names, the table "our field: their field"
and the searches that the page shows as examples. Another site gives such a
file in the variable DEPOSITAR_SITE. It is read once at the start, never from
a request.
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
_EXPECTED = {
    "address": "https, a host name and at most a path, without a last slash",
    "name": "zh and en, each with 1 to 60 characters",
    "filter": 'one part such as organization:parks, or ""',
    "types": 'a list such as ["info"], or []',
    "fields": f"one of {', '.join(sorted(_FIELDS))}, and a path of 1 to 5 "
    "names such as extras.spatial",
    "examples": "at most 3, each with a label of 1 to 60 characters and a "
    "query of 1 to 512, both in zh and en",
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
    fields: Mapping[str, str]
    # What visitors can search for, as a label for a button and the question.
    examples: Sequence[Mapping[str, Mapping[str, str]]] = ()

    @property
    def source(self) -> dict[str, Any]:
        """Return what decides about the catalog. Examples are for the page."""
        return {k: v for k, v in vars(self).items() if k != "examples"}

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


def _texts(value: Any, longest: int) -> bool:
    """Tell whether there is a text in both languages."""
    return (
        isinstance(value, dict)
        and value.keys() == {"zh", "en"}
        and _match(value.values(), rf"\S(?:.{{0,{longest - 2}}}\S)?")
    )


def _examples(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) <= 3
        and all(
            isinstance(one, dict)
            and one.keys() == {"label", "query"}
            and _texts(one["label"], 60)
            and _texts(one["query"], 512)
            for one in value
        )
    )


def read_site(raw: bytes) -> Site:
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
        site = Site(**given)
        table = site.fields if isinstance(site.fields, dict) else {}
        good = {
            "address": _match([site.address], _ADDRESS),
            "name": _texts(site.name, 60),
            "filter": _match([site.filter], r"(?:[a-z_]+:[A-Za-z0-9_-]+)?"),
            "types": isinstance(site.types, list)
            and _match(site.types, r"[A-Za-z0-9_-]+"),
            "fields": isinstance(site.fields, dict),
            "examples": _examples(site.examples),
        } | {
            f"fields.{field if field in _FIELDS else repr(field):.42}": (
                field in _FIELDS
                and _match([path], r"[^\s.]+(?:\.[^\s.]+){0,4}")
            )
            for field, path in table.items()
        }
        if wrong := [
            f"{key}: expected {_EXPECTED[key.split('.')[0]]}"
            for key, passed in good.items()
            if not passed
        ]:
            raise ValueError("; ".join(wrong))
    except (ValueError, TypeError) as error:
        raise SiteError(f"site file: {error}") from None
    return site


# The page is built with this address, these names and these examples.
BUILT_IN = read_site(Path(__file__).with_name("site.json").read_bytes())


def given_site(text: str | None) -> Site:
    """Read the variable DEPOSITAR_SITE. Without it, the site is our own."""
    return read_site(text.encode()) if text else BUILT_IN


SITE = given_site(os.environ.get("DEPOSITAR_SITE"))
# What the page has to know, if the website runs with another site.
PUBLIC = (
    {}
    if SITE == BUILT_IN
    else {
        "site": {
            "address": SITE.address,
            "name": SITE.name,
            "examples": list(SITE.examples),
        }
    }
)
