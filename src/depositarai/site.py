"""Describe the CKAN site that the catalog comes from.

``site.json`` holds its address, its names and the table "our field: their
field". Another site gives such a file in the variable DEPOSITAR_SITE. It is
read once at the start, never from a request.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from zoneinfo import available_timezones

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
# What each key must be. A site can leave out all but the first two.
_KEYS = {
    "address": "https, a host name and at most a path, without a last slash",
    "name": "zh and en, each with 1 to 60 characters",
    "country": "its English name such as Canada, up to 60 characters",
    "timezone": "a time zone that this machine knows, such as America/Toronto",
    "filter": 'one part such as organization:parks, or ""',
    "types": 'a list such as ["info"], or []',
    "fields": f"a table with names among {', '.join(sorted(_FIELDS))}",
}
_TITLE_FORM = r"\S(?:.{0,38}\S)?"
_TITLE = "1 to 40 characters, or no such key"
_PATHS = (
    "one to five names without spaces, with dots between them, such as "
    "extras.spatial, or a list of such paths"
)


class SiteError(ValueError):
    """The site file has a value that the product can't work with."""

    def __init__(self, message: str, *, paths: Sequence[str] = ()):
        super().__init__(message)
        self.paths = paths


def safe_key(name: Any) -> str:
    """A complex key or a pasted URL can contain private data."""
    if isinstance(name, str) and re.fullmatch(r"[\w.-]{1,64}", name):
        return name
    return "key"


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
    # The next two make no other site: the address, names and logo stay.
    # What the datasets are about. The language models read this name.
    country: str = field(default="Taiwan", compare=False)
    # The clock for words such as "last year" if a browser names none.
    timezone: str = field(default="Asia/Taipei", compare=False)

    @property
    def in_taiwan(self) -> bool:
        return self.country.casefold() == Site.country.casefold()

    def source(self) -> dict[str, Any]:
        """Return the settings that decide which records the catalog holds."""
        return {
            "address": self.address,
            "filter": self.filter,
            "types": self.types,
            "fields": self.fields,
        }

    def settings(self) -> dict[str, Any]:
        """Add the names. The installer and the refresh need no other key."""
        return {**self.source(), "name": self.name}

    def for_country(self, text: str, elsewhere: Mapping[str, str]) -> str:
        """Fit a text for a language model to the country of the site.

        :param text: what the model reads on a site about Taiwan
        :param elsewhere: each part that only fits Taiwan, and what takes
            its place on a site about another country
        """
        if self.in_taiwan:
            return text
        for part, other in elsewhere.items():
            assert part in text, part
            text = text.replace(part, other)
        return text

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


def _part(entry: Mapping[str, Any], name: str) -> Any:
    # CKAN keeps additional fields as a list of keys and values. There, no
    # other part of an entry is a field of the dataset.
    if "key" in entry and "value" in entry:
        return entry["value"] if entry["key"] == name else None
    return entry.get(name)


def _look(value: Any, path: str) -> Any:
    """Follow a path. In a list it collects the values of all entries."""
    for name in path.split("."):
        if isinstance(value, list):
            found = [_part(e, name) for e in value if isinstance(e, dict)]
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
    if field in _DATES and type(value) is int:
        value = str(value)  # A year can be a number.
    if field in _DATES and isinstance(value, str):
        if day := _DAY.fullmatch(value):
            value = day[1]
        # Some sites write the year 1 for "no date".
        if re.fullmatch(r"\s*0001(?:-[0-9]{1,2}){0,2}\s*", value):
            return None
    return value


def _match(values: Iterable[Any], pattern: str) -> bool:
    return all(
        isinstance(v, str) and v.isprintable() and re.fullmatch(pattern, v)
        for v in values
    )


def page_title(value: Any) -> str:
    if not _match([value], _TITLE_FORM):
        raise SiteError(f"page.title: expected {_TITLE}")
    return value


def _configured(value: Any) -> Site:
    if value is None or value == "":
        return BUILT_IN
    raw = value.encode() if isinstance(value, str) else compact_json(value)
    return read_site(raw)


def site_settings(value: Any) -> str:
    """Give DEPOSITAR_SITE the full source file in its existing format."""
    if value is None or value == "":
        return ""
    return compact_json(_configured(value).settings()).decode()


def catalog_source(value: Any) -> dict[str, Any]:
    return _configured(value).source()


def catalog_changes(value: Any, *saved: Any) -> str:
    """Name the keys that differ from any saved source, without its values."""
    current = catalog_source(value)
    previous = [catalog_source(item) for item in saved]
    return ", ".join(
        key
        for key, field in current.items()
        if any(old[key] != field for old in previous)
    )


def _passes(key: str, value: Any) -> bool:
    if key == "address":
        return _match([value], _ADDRESS)
    if key == "name":
        return (
            isinstance(value, dict)
            and value.keys() == {"zh", "en"}
            and _match(value.values(), r"\S(?:.{0,58}\S)?")
        )
    if key == "country":
        return _match([value], r"\S(?:.{0,58}\S)?")
    if key == "timezone":
        return isinstance(value, str) and value in available_timezones()
    if key == "filter":
        return _match([value], r"(?:[a-z_]+:[A-Za-z0-9_-]+)?")
    if key == "types":
        return isinstance(value, list) and _match(value, r"[A-Za-z0-9_-]+")
    return isinstance(value, dict)


def _faults(given: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Name each key that is unknown, missing or wrong."""
    # Remove the title after 2027-03-31: earlier site files carry it.
    for key in sorted(given.keys() - _KEYS.keys() - {"title"}):
        name = safe_key(key)
        yield (
            f"site.{name}",
            (f"site: unknown key {name!r:.42}. Use only {', '.join(_KEYS)}"),
        )
    for key, expected in _KEYS.items():
        if key in given and not _passes(key, given[key]):
            yield f"site.{key}", f"site.{key}: expected {expected}"
        elif key not in given and key in ("address", "name"):
            yield f"site.{key}", f"site.{key} is missing: expected {expected}"
    if "title" in given and not _match([given["title"]], _TITLE_FORM):
        yield "site.title", f"site.title: expected {_TITLE}"
    table = given.get("fields")
    for ours, paths in table.items() if isinstance(table, dict) else ():
        if ours not in _FIELDS:
            name = safe_key(ours)
            yield (
                f"site.fields.{name}",
                (
                    f"site.fields: unknown field {name!r:.42}. Use only "
                    + ", ".join(sorted(_FIELDS))
                ),
            )
        elif not _paths(paths) or not _match(
            _paths(paths), r"[^\s.]+(?:\.[^\s.]+){0,4}"
        ):
            yield (
                f"site.fields.{ours}",
                f"site.fields.{ours}: expected {_PATHS}",
            )


def read_site(raw: bytes, *, built_in: bool = False) -> Site:
    """Read a site file, and name each key and value that isn't right.

    An address can contain a password, so no message repeats a value. It shows
    an unknown key in quotes and shortened.
    """
    try:
        given = strict_json(raw)
    except ValueError:
        given = None
    if not isinstance(given, dict):
        raise SiteError(
            "site: expected a table with address and name, or such a table "
            "as JSON text"
        )
    if faults := [*_faults(given)]:
        paths, messages = zip(*faults, strict=True)
        raise SiteError("\n".join(messages), paths=paths)
    site = Site(**{"filter": "", "types": [], "fields": {}, **given})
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
