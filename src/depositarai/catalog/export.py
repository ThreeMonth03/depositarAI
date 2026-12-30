"""Write the public records of a CKAN site into one SQLite file.

The input is JSON Lines, as ``ckanapi dump datasets --all`` writes them and
as the refresh keeps them, plain or gzip. This command sends no request.
"""

import argparse
import contextlib
import gzip
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote
from uuid import uuid4

from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.catalog.formats import canonical_format
from depositarai.catalog.public_values import public_value
from depositarai.catalog.resources import is_active
from depositarai.site import SITE, original_has_value

SCHEMA = """
CREATE TABLE site (key TEXT PRIMARY KEY, value);
CREATE TABLE datasets (
  id TEXT PRIMARY KEY, name TEXT, title TEXT, description TEXT, link TEXT,
  organization TEXT, author TEXT, license TEXT, start TEXT, "end" TEXT,
  start_year INTEGER, end_year INTEGER, created TEXT, modified TEXT,
  file_count INTEGER, raw TEXT, file_years TEXT, filter_labels TEXT);
CREATE TABLE files (
  id TEXT COLLATE NOCASE, dataset_id TEXT COLLATE NOCASE, name TEXT,
  description TEXT, link TEXT, format TEXT, size INTEGER, raw TEXT,
  canonical_format TEXT, formats TEXT,
  formats_complete INTEGER CHECK (formats_complete IN (0, 1)));
CREATE TABLE file_contents (
  dataset_id TEXT, file_id TEXT, file TEXT, kind TEXT, columns TEXT,
  header_complete INTEGER CHECK (header_complete IN (0, 1)), text TEXT);
CREATE TABLE labels (dataset_id TEXT, kind TEXT, value TEXT);
CREATE TABLE field_use (field TEXT PRIMARY KEY, datasets INTEGER);
CREATE INDEX files_dataset ON files (dataset_id);
CREATE INDEX labels_value ON labels (kind, value);
"""


class FilterFacts(NamedTuple):
    """What the filters of the site read from a dataset.

    The offline program only compares them, so that both choose the same.
    """

    # The first and the last year. None is an end that nobody can tell.
    years: tuple[int | None, int | None]
    # Years in file names outside of these. They leave a dataset uncertain.
    file_years: Sequence[int]
    # The formats of each file, and whether it can have no other.
    # The files are in the order of the record.
    formats: Sequence[tuple[Collection[str], bool]]
    # The publisher, licence, languages and data types, each as a list.
    labels: Mapping[str, Sequence[str]]
    # Whether the years are those of the title, for lack of a usable date.
    from_title: bool = False


def read_records(path: str | Path):
    """Yield the public datasets of a JSON Lines file."""
    opener = gzip.open if Path(path).suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            if record.get("private", False) is False and is_active(record):
                yield record


def _complete_header(item: Mapping[str, Any], names: list[str]) -> bool | None:
    context = item["context"]
    # The refresh masks email tokens before the export removes contacts.
    if item.get("truncated") or names != context["columns"]:
        return False
    if any("[email removed]" in name for name in names):
        return False
    layout = context.get("csv_layout")
    if not layout or item.get("truncated") is not False:
        return None
    return (
        layout["certain"]
        and len(names) == layout["column_count"]
        and layout["positions"] == list(range(1, len(names) + 1))
    )


def read_contents(path: str | Path):
    """Yield what the refresh read from CSV and PDF files."""
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            for item in record["resources"]:
                context = item["context"]
                columns = text = complete = None
                if context["format"] == "CSV":
                    names = public_value(context["columns"])
                    complete = _complete_header(item, names)
                    columns = json.dumps(names, ensure_ascii=False)
                else:
                    text = public_value(item["index_text"])
                yield (
                    context["format"],
                    columns,
                    complete,
                    text,
                    record["dataset_id"],
                    context["resource_id"],
                )


def entries(value: Any):
    """Return the objects of a list, and nothing for any other shape."""
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, dict)]


# Filters read these fields. The site reads an extra of the same name only if
# its settings map it.
_FILTERED = (
    *("isopen", "license_id", "license_title"),
    *("language", "data_type", "organization"),
    *("start_time", "end_time"),
)


def public_record(package: Mapping[str, Any]):
    """Return the publishable fields, with CKAN extras beside the others."""
    package = dict(package)
    resources = entries(package.get("resources"))
    for extra in entries(package.pop("extras", None)):
        key = str(extra.get("key"))
        # A mapped field has its value already, also if that is empty.
        if key in SITE.fields and key in package:
            continue
        if key in _FILTERED:
            key = f"extra_{key}"
        if package.get(key) in (None, "", [], {}):
            package[key] = extra.get("value")
    # Only the site's file list can supply files, even when it is empty.
    package["resources"] = [item for item in resources if is_active(item)]
    return public_value(package)


def plain(row: Sequence[Any]):
    """Write what doesn't fit into a column as JSON text."""
    return [
        value
        if value is None
        or isinstance(value, (str, float))
        or (isinstance(value, int) and value.bit_length() < 64)
        else json.dumps(value, ensure_ascii=False)
        for value in row
    ]


def year(value: Any):
    if not original_has_value("start_time", value):
        return None
    match = re.match(r"\d{4}(?!\d)", str(value or ""))
    return int(match[0]) if match else None


def record_labels(record: Mapping[str, Any]):
    """Yield the values of every field that is a list of names."""
    for kind, items in record.items():
        for item in items if isinstance(items, list) else ():
            if isinstance(item, dict):
                item = item.get("display_name") or item.get("name")
            if isinstance(item, str):
                yield kind, item


def public_labels(facts: FilterFacts):
    """Leave out each label that the cleaning of the other columns changes.

    The offline program needs a list for every choice, also an empty one.
    """
    return {
        choice.name: [
            label
            for label in facts.labels[choice.name]
            if public_value(label) == label
        ]
        for choice in CKAN_CHOICES
    }


def add_dataset(
    database: sqlite3.Connection,
    site: str,
    record: dict[str, Any],
    facts: FilterFacts | None,
):
    files = record.pop("resources", [])
    identity = record["id"]
    name = record.get("name") or identity
    start, end = record.get("start_time"), record.get("end_time")
    if facts and facts.from_title:
        # The offline program takes years without a date for a title's.
        start = end = None
    organization = record.get("organization")
    if isinstance(organization, dict):
        organization = organization.get("title")
    row = (
        identity,
        name,
        record.get("title", ""),
        record.get("notes", ""),
        f"{site}/dataset/{quote(str(name), safe='')}",
        organization,
        record.get("author"),
        record.get("license_title") or record.get("license_id"),
        start,
        end,
        *(facts.years if facts else (year(start), year(end))),
        record.get("metadata_created"),
        record.get("metadata_modified"),
        len(files),
        json.dumps(record, ensure_ascii=False),
        json.dumps(facts.file_years) if facts else None,
        json.dumps(public_labels(facts), ensure_ascii=False)
        if facts
        else None,
    )
    database.execute(
        "INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        plain(row),
    )
    database.executemany(
        "INSERT INTO labels VALUES (?,?,?)",
        ((identity, *label) for label in record_labels(record)),
    )
    formats = [(None, None)] * len(files)
    if facts:
        formats = [(json.dumps(sorted(f)), c) for f, c in facts.formats]
    database.executemany(
        "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            plain((*file_row(site, identity, name, item), *read))
            for item, read in zip(files, formats, strict=True)
        ),
    )


def file_link(site: str, dataset: str, name: str, item: Mapping[str, Any]):
    """CKAN can serve a stored resource by ID without a download name."""
    url, resource = item.get("url"), item.get("id")
    if item.get("url_type") != "upload" or not isinstance(url, str):
        return url
    if not isinstance(resource, str) or not re.fullmatch(
        r"[a-zA-Z0-9_-]+", resource
    ):
        return url
    if item.get("package_id", dataset) != dataset:
        return url
    prefix, _, filename = url.rpartition("/")
    if not filename or re.search(r"[?#\\\s]|%2[fF]|%5[cC]", url):
        return url
    route = (
        re.escape(site)
        + r"(?:/[A-Za-z]{2}(?:_[A-Za-z]{2})?)?"
        + rf"/dataset/([a-zA-Z0-9_-]+)/resource/{resource}/download"
    )
    match = re.fullmatch(route, prefix)
    if match and match[1] in (dataset, name):
        return prefix
    return url


def file_row(site: str, dataset: str, name: str, item: Mapping[str, Any]):
    declared = item.get("format")
    return (
        item.get("id"),
        dataset,
        item.get("name"),
        item.get("description"),
        file_link(site, dataset, name, item),
        declared,
        item.get("size"),
        json.dumps(item, ensure_ascii=False),
        canonical_format(declared) if isinstance(declared, str) else None,
    )


def export(
    records: Iterable[Mapping[str, Any]],
    output: str | Path,
    site: str = SITE.address,
    contents: Iterable[
        tuple[str, str | None, bool | None, str | None, str, str]
    ] = (),
    filters: Mapping[str, FilterFacts] | None = None,
):
    """Write the file, and replace an older one only on success.

    Contents of a file that the records don't have are left out.

    :param filters: what the filters of the site read, by dataset ID.
        Without it, the program compares the declared dates and formats.
    """
    site, fields, count = site.rstrip("/"), Counter(), 0
    built = datetime.now(timezone.utc).isoformat(timespec="seconds")
    part = Path(str(output) + ".part")
    part.unlink(missing_ok=True)
    try:
        with contextlib.closing(sqlite3.connect(part)) as database:
            database.executescript(SCHEMA)
            for package in records:
                record = public_record(package)
                fields.update(list(record))
                read = (
                    filters[record["id"].lower()]
                    if filters is not None
                    else None
                )
                add_dataset(database, site, record, read)
                count += 1
            database.executemany(
                "INSERT INTO file_contents SELECT dataset_id, id, name, ?, ?,"
                " ?, ? FROM files WHERE dataset_id = ? AND id = ?",
                contents,
            )
            facts = {
                "address": site,
                "built": built,
                "datasets": count,
                "schema_version": 2,
                "snapshot_id": uuid4().hex,
            }
            if site == SITE.address:
                facts["name"] = SITE.name["en"]
            if filters is not None:
                # The first version had no labels.
                facts["filter_facts"] = 2
            database.executemany(
                "INSERT INTO field_use VALUES (?,?)", fields.items()
            )
            database.executemany(
                "INSERT INTO site VALUES (?,?)", facts.items()
            )
            database.commit()
        part.replace(output)
    finally:
        part.unlink(missing_ok=True)
    return count


def main():
    parser = argparse.ArgumentParser(
        prog="python3 -m depositarai.catalog.export", description=__doc__
    )
    parser.add_argument("records", help="JSON Lines file, plain or .gz")
    parser.add_argument("--site", default=SITE.address)
    parser.add_argument("--output", type=Path, default="catalog.sqlite")
    options = parser.parse_args()
    try:
        count = export(
            read_records(options.records), options.output, options.site
        )
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        sys.exit(f"No file was written. {type(error).__name__}: {error}")
    print(f"{options.output}: {count} datasets")


if __name__ == "__main__":
    main()
