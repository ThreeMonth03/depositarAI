"""Try the settings of a site on a saved or invented page.

A saved page is read without storing or sending it.
With --example, the command first writes an invented page and catalog.
"""

import argparse
import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence, Set
from contextlib import suppress
from dataclasses import replace
from itertools import batched, groupby
from operator import itemgetter
from pathlib import Path
from textwrap import fill
from typing import Any

from depositarai.catalog.metadata import public_package
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations.deployment.release import settings
from depositarai.operations.metadata_sync import (
    ckan,
    scan,
    scan_pair,
    transport,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.serialization import compact_json, strict_json
from depositarai.site import SITE, has_value, read_site

from . import example_catalog, site_yaml
from .install.catalog import show_losses, usable_fields

_SCHEMA = strict_json((settings.CHART / "values.schema.json").read_bytes())
FIELDS = tuple(_SCHEMA["definitions"]["siteFields"]["properties"])
# CKAN itself fills these on every site, so no setting needs them.
_OF_CKAN = re.compile(
    r"(author|maintainer)_email|creator_user_id|license_url|num_\w+|owner_org"
    r"|resources\.(cache_\w+|datastore_\w+|mimetype_inner|package_id|position"
    r"|resource_type|state)"
)
_MAX_UNREAD = 60
_OTHER_DATE = {"start_time": "end_time", "end_time": "start_time"}


class _Watched(dict[str, Any]):
    """A dataset or one of its files that notes which fields are read."""

    def __init__(
        self, record: Mapping[str, Any], read: set[str], prefix: str = ""
    ):
        super().__init__(record)
        self.read = read
        self.prefix = prefix

    def get(self, key: str, default: Any = None):
        self.read.add(self.prefix + key)
        return super().get(key, default)


def _by_its_key(entry: Any) -> Any:
    """Read an entry of a list such as `extras` by the name in its key."""
    if not isinstance(entry, dict) or not {"key", "value"} <= entry.keys():
        return entry
    # The other parts of such an entry are no fields.
    return {str(entry["key"]): entry["value"]}


def _filled(part: Mapping[str, Any], prefix: str = "") -> Iterator[str]:
    """Yield each path to a value that somebody can write in site.fields."""
    for name, value in part.items():
        if "." in name:
            continue
        items = map(_by_its_key, value) if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, dict):
                yield from _filled(item, f"{prefix}{name}.")
            elif has_value(item):
                yield prefix + name


def _can_suggest(name: Any, **settings: Any):
    """Tell whether the site file can hold a name that CKAN gives.

    Anything can stand there, so an e-mail address or a long text isn't shown.
    """
    if not isinstance(name, str) or len(name) > 100 or "@" in name:
        return False
    with suppress(ValueError):
        return bool(read_site(compact_json({**SITE.settings(), **settings})))
    return False


def _paths(field: str):
    paths = SITE.fields.get(field, field)
    return [paths] if isinstance(paths, str) else paths


def _show(text: str, label: str | None = None):
    margin = "" if label is None else f"  {label.ljust(13)} "
    print(
        fill(
            text,
            width=79,
            initial_indent=margin,
            subsequent_indent=" " * len(margin),
            break_long_words=False,
            break_on_hyphens=False,
        )
    )


def _advice(reason: str, types: Counter[str | None]):
    if reason == "every dataset must have type=dataset" and any(types):
        others = "others that can't stand there"
        found = ", ".join(
            f"{name or others} ({n:,})" for name, n in types.most_common()
        )
        return f"Add their type to site.types if you want them: {found}."
    field = reason.split()[0]
    if field not in FIELDS:
        return "No setting helps, only a change in CKAN."
    if " must " in reason:
        return (
            f"Write the path to a text into site.fields.{field}, even if "
            "your site uses the same name."
        )
    return f"Write the path to a shorter value into site.fields.{field}."


def _show_refused(
    rows: Sequence[Mapping[str, Any]], skipped: Mapping[str, str]
):
    types = {
        row["id"].lower(): kind if _can_suggest(kind, types=[kind]) else None
        for row in rows
        for kind in [row.get("type")]
    }
    print("\nIt would refuse the rest:")
    for reason, count in Counter(skipped.values()).most_common():
        ids = [key for key, value in skipped.items() if value == reason]
        advice = _advice(reason, Counter(types[key] for key in ids))
        _show(f"{reason}. {advice}", f"{count:,}")
        # Not wrapped, to stay a link in the terminal.
        print(f"{'':16}See {SITE.address}/dataset/{ids[0]}")


def _source(row: Mapping[str, Any], field: str, filled: Set[str]):
    """Return the path that a field takes its value from."""
    for path in _paths(field):
        value = replace(SITE, fields={field: path}).translate(row)[field]
        # An empty object is no value either.
        if value and has_value(value):
            return path
    # The reader has dropped a date in the year 1.
    dates = filled if field.endswith("_time") else ()
    return next((path for path in _paths(field) if path in dates), None)


def _trouble(record: Mapping[str, Any], field: str):
    """Say why the search can't use the value of a field."""
    other = _OTHER_DATE.get(field)
    if not other or field not in usable_fields({**record, other: None}):
        return "can't be read"
    if other in usable_fields({**record, field: None}):
        return "can't be used, because the period ends before it starts"
    return "can't be used, because the other date can't be read"


def _count_values(rows: Sequence[Mapping[str, Any]]):
    """Count each field by its path, or by the trouble with its value."""
    counts: dict[str, Counter[str]] = {field: Counter() for field in FIELDS}
    for row in rows:
        record, filled = ckan.public_record(row), set(_filled(row))
        usable = usable_fields(record)
        for field in FIELDS:
            if path := _source(row, field, filled):
                good = field in usable
                counts[field][path if good else _trouble(record, field)] += 1
    return counts


def _show_fields(rows: Sequence[Mapping[str, Any]]):
    counts = _count_values(rows)
    print()
    _show(
        f"This is how many of the {len(rows):,} datasets have a value that "
        "the search can use, and where it comes from:"
    )
    for field in FIELDS:
        found = counts[field]
        paths = _paths(field)
        text = ", ".join(f"{found.pop(p, 0):,} from {p}" for p in paths)
        # What is left are the values that it can't use.
        for trouble, lost in found.most_common():
            others = "others" if lost > 1 else "other"
            text = f"{text.removesuffix('.')}. {lost:,} {others} {trouble}."
        _show(text, field)


def _show_unread(rows: Sequence[Mapping[str, Any]]):
    read: set[str] = set()
    counts: Counter[str] = Counter()
    for row in rows:
        record = ckan.public_record(row)
        files = [
            _Watched(file, read, "resources.")
            for file in record.get("resources") or ()
        ]
        scan_pair.stored_record(_Watched({**record, "resources": files}, read))
        counts.update(set(_filled(row)))
    # A field in the settings has replaced the site's own of the same name.
    read -= {"resources", *SITE.fields}
    read.update(path for field in FIELDS for path in _paths(field))
    known = tuple(path + "." for path in read)
    unread = [
        path
        for path in sorted(counts, key=lambda path: (-counts[path], path))
        if not (path + ".").startswith(known)
        and not _OF_CKAN.fullmatch(path)
        and _can_suggest(path, fields={"title": path})
    ]
    if not unread:
        return
    print()
    _show(
        "The search doesn't read the following fields. The number says how "
        "many of these datasets have a value there. If a field means the same "
        "as one of the ten above, write its path into site.fields:"
    )
    for count, paths in groupby(unread[:_MAX_UNREAD], counts.get):
        _show(", ".join(paths), f"{count:,}")
    if left := len(unread[_MAX_UNREAD:]):
        _show(
            f"Fields that are as rare or rarer, and not shown here: {left:,}."
        )


def _report(rows: Sequence[Mapping[str, Any]], count: Any):
    skipped: dict[str, str] = {}
    losses: dict[str, set[str]] = {}
    pages = iter(
        [
            {"count": count, "results": list(page)}
            for page in [*batched(rows, scan.PAGE_ROWS)] or [()]
        ]
        + [{"count": 0, "results": []}]
    )
    stopped = None
    try:
        scan.collect(
            lambda *_: next(pages), math.inf, skipped=skipped, losses=losses
        )
    except MetadataSourceError as error:
        if next(pages, None):
            raise ValueError(f"The copy would stop{_place(error)}") from None
        stopped = error
    taken = [
        public_package(row) for row in rows if row["id"].lower() not in skipped
    ]
    print(f"The search would take {len(taken):,} of {len(rows):,} datasets.")
    if skipped:
        _show_refused(rows, skipped)
    if taken:
        _show_fields(taken)
        _show_unread(taken)
    if stopped:
        print()
        _show(f"The copy would stop with these settings. {stopped}")
    if losses:
        print()
        show_losses(taken, losses)
    return int(stopped is not None)


def _place(error: MetadataSourceError):
    """Say where and why the copy stops. A wrong ID can be any text."""
    if error.code != "source_record_invalid":
        return f": {error}"
    known = CKAN_UUID.fullmatch(error.identifier or "")
    return (
        f" at the dataset {error.identifier if known else 'without an ID'}. "
        "Each dataset needs an ID from CKAN, private: false and state: active."
    )


def _saved(file: Path):
    """Return the datasets of a saved reply, sorted as in the copy, and
    the number that CKAN gives.
    """
    with file.open("rb") as saved:
        raw = saved.read(transport.MAX_PAGE_BYTES + 1)
    if len(raw) > transport.MAX_PAGE_BYTES:
        raise ValueError(
            f"{file.name}: larger than {transport.MAX_PAGE_BYTES // 1024**2} "
            "MiB, the limit of the copy. Save a page with fewer rows."
        )
    try:
        page = ckan.decode_page(raw)
        return sorted(page["results"], key=itemgetter("id")), page.get("count")
    except (MetadataSourceError, KeyError, TypeError):
        raise ValueError(
            f"{file.name}: expected the reply of package_search, saved as it "
            "came from CKAN"
        ) from None


def main():
    parser = argparse.ArgumentParser(
        description="Show what the search takes from the datasets of a site.",
        usage="%(prog)s [-h] settings page | --example FOLDER",
    )
    parser.add_argument(
        "settings",
        nargs="?",
        type=Path,
        help="site.yaml, the settings of the site",
    )
    parser.add_argument(
        "page",
        nargs="?",
        type=Path,
        help="reply of package_search, saved from CKAN",
    )
    parser.add_argument(
        "--example",
        type=Path,
        metavar="FOLDER",
        help="write a page and a catalog of an invented site to a new folder, "
        "and try this page",
    )
    options = parser.parse_args()
    example, page = options.example, options.page
    if (example and options.settings) or not (example or page):
        parser.error("give site.yaml and a saved page, or only --example")
    try:
        if example:
            settings.restart_with_site(example_catalog.SITE)
            example_catalog.write_example(example)
            page = example / "datasets.json"
            print(f"Wrote datasets.json and catalog.sqlite to {example}.\n")
        else:
            site = site_yaml.read_settings(options.settings).get("site")
            settings.restart_with_site(site)
        return _report(*_saved(page))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
