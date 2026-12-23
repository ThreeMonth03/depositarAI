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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from depositarai.site import SITE

SCHEMA = """
CREATE TABLE site (key TEXT PRIMARY KEY, value);
CREATE TABLE datasets (
  id TEXT PRIMARY KEY, name TEXT, title TEXT, description TEXT, link TEXT,
  organization TEXT, author TEXT, license TEXT, start TEXT, "end" TEXT,
  start_year INTEGER, end_year INTEGER, created TEXT, modified TEXT,
  file_count INTEGER, raw TEXT);
CREATE TABLE files (
  id TEXT COLLATE NOCASE, dataset_id TEXT COLLATE NOCASE, name TEXT,
  description TEXT, link TEXT, format TEXT, size INTEGER, raw TEXT);
CREATE TABLE file_contents (
  dataset_id TEXT, file_id TEXT, file TEXT, kind TEXT, columns TEXT,
  text TEXT);
CREATE TABLE labels (dataset_id TEXT, kind TEXT, value TEXT);
CREATE TABLE field_use (field TEXT PRIMARY KEY, datasets INTEGER);
CREATE INDEX files_dataset ON files (dataset_id);
CREATE INDEX labels_value ON labels (kind, value);
"""
# Contact persons stay out of the file, whatever a site calls the field.
_PERSONAL = re.compile(
    r"contact|maintainer|e-?mail|phone|creator_user_id", re.IGNORECASE
)
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}[@＠][A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)
# International numbers, Taiwanese numbers, and any number after a word such
# as "tel". Document numbers after 第 and parts of links or DOIs stay.
_PHONE = re.compile(
    r"""
    (?<![\w./=-]) \+\d{1,3} (?:[-\ ()]{0,2}\d){7,12} (?![\w-])
    | (?<![\w./=\#-]) (?<!\w:) (?<!第) (?<!第\ )
      (?: 09\d\d[-\ ]?\d{3}[-\ ]?\d{3}
        | \(0\d{1,3}\)\ ?\d{2,4}[-\ ]?\d{3,4}
        | 0[1-9]\d{0,2}-\d{3,4}[-\ ]?\d{3,4} )
      (?![\w-])
    | (?: (?<=電話) | (?<=手機) | (?<=傳真)
        | (?<=tel) | (?<=fax) | (?<=phone) )
      [:：.〆\ ]{0,3} \(?\d (?:[-()\ ]{0,2}\d){6,11} (?!\w)
    """,
    re.ASCII | re.IGNORECASE | re.VERBOSE,
)


def read_records(path):
    """Yield the public datasets of a JSON Lines file."""
    opener = gzip.open if Path(path).suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            if record.get("private", False) is False and is_active(record):
                yield record


def is_active(item):
    return item.get("state", "active") == "active"


def read_contents(path):
    """Yield what the refresh read from CSV and PDF files."""
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            for item in record["resources"]:
                context = item["context"]
                columns = text = None
                if context["format"] == "CSV":
                    columns = json.dumps(
                        public_value(context["columns"]), ensure_ascii=False
                    )
                else:
                    text = public_value(item["index_text"])
                yield (
                    context["format"],
                    columns,
                    text,
                    record["dataset_id"],
                    context["resource_id"],
                )


def public_value(value: Any) -> Any:
    """Drop empty values, contact fields, e-mail addresses and phones."""
    if isinstance(value, str):
        # SQLite refuses half of a surrogate pair.
        value = value.encode("utf-8", "replace").decode("utf-8")
        value = _EMAIL.sub("[e-mail removed]", value)
        return _PHONE.sub(" [phone number removed]", value)
    if isinstance(value, list):
        return [public_value(item) for item in value]
    if isinstance(value, dict):
        return {
            public_value(key): public_value(item)
            for key, item in value.items()
            if item not in (None, "", [], {}) and not _PERSONAL.search(key)
        }
    return value


def entries(value):
    """Return the objects of a list, and nothing for any other shape."""
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, dict)]


def public_record(package):
    """Return the publishable fields, with CKAN extras beside the others."""
    package = dict(package)
    package["resources"] = [
        item for item in entries(package.get("resources")) if is_active(item)
    ]
    for extra in entries(package.pop("extras", None)):
        key = str(extra.get("key"))
        if package.get(key) in (None, "", [], {}):
            package[key] = extra.get("value")
    return public_value(package)


def plain(row):
    """Write what doesn't fit into a column as JSON text."""
    return [
        value
        if value is None
        or isinstance(value, (str, float))
        or (isinstance(value, int) and value.bit_length() < 64)
        else json.dumps(value, ensure_ascii=False)
        for value in row
    ]


def year(value):
    match = re.match(r"\d{4}(?!\d)", str(value or ""))
    return int(match[0]) if match else None


def record_labels(record):
    """Yield the values of every field that is a list of names."""
    for kind, items in record.items():
        for item in items if isinstance(items, list) else ():
            if isinstance(item, dict):
                item = item.get("display_name") or item.get("name")
            if isinstance(item, str):
                yield kind, item


def add_dataset(database, site, record):
    files = record.pop("resources", [])
    identity = record["id"]
    name = record.get("name") or identity
    start, end = record.get("start_time"), record.get("end_time")
    organization = record.get("organization")
    if isinstance(organization, dict):
        organization = organization.get("title")
    row = (
        identity,
        name,
        record.get("title", ""),
        record.get("notes", ""),
        f"{site}/dataset/{quote(str(name))}",
        organization,
        record.get("author"),
        record.get("license_title") or record.get("license_id"),
        start,
        end,
        year(start),
        year(end),
        record.get("metadata_created"),
        record.get("metadata_modified"),
        len(files),
        json.dumps(record, ensure_ascii=False),
    )
    database.execute(
        "INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        plain(row),
    )
    database.executemany(
        "INSERT INTO labels VALUES (?,?,?)",
        ((identity, *label) for label in record_labels(record)),
    )
    database.executemany(
        "INSERT INTO files VALUES (?,?,?,?,?,?,?,?)",
        (plain(file_row(identity, item)) for item in files),
    )


def file_row(dataset, item):
    return (
        item.get("id"),
        dataset,
        item.get("name"),
        item.get("description"),
        item.get("url"),
        item.get("format"),
        item.get("size"),
        json.dumps(item, ensure_ascii=False),
    )


def export(records, output, site=SITE.address, contents=()):
    """Write the file, and replace an older one only on success.

    Contents of a file that the records don't have are left out.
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
                add_dataset(database, site, record)
                count += 1
            database.executemany(
                "INSERT INTO file_contents SELECT dataset_id, id, name, ?, ?,"
                " ? FROM files WHERE dataset_id = ? AND id = ?",
                contents,
            )
            facts = {"address": site, "built": built, "datasets": count}
            if site == SITE.address:
                facts["name"] = SITE.name["en"]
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
