"""Write public SQLite copies and file summaries for catalog tests."""

import contextlib
import gzip
import json
import sqlite3

from depositarai.catalog import export
from depositarai.operations.shared.paths import repository_root

SKILL = repository_root() / "skills/ckan-catalog/SKILL.md"


def package(number, **fields):
    return {
        "id": f"id-{number:04d}",
        "name": f"dataset-{number}",
        "title": f"Dataset {number}",
        "notes": "",
        "resources": [],
        **fields,
    }


def write(tmp_path, *packages, contents=()):
    source = tmp_path / "records.jsonl.gz"
    with gzip.open(source, "wt", encoding="utf-8") as lines:
        lines.writelines(json.dumps(item) + "\n" for item in packages)
    output = tmp_path / "catalog.sqlite"
    export.export(
        export.read_records(source),
        output,
        "https://ckan.example.test/",
        contents,
    )
    return output


def rows(path, query):
    with contextlib.closing(sqlite3.connect(path)) as database:
        return database.execute(query).fetchall()


def saved_contents(tmp_path, *files):
    """Write summaries as a catalog bundle keeps them."""
    path = tmp_path / "contents.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as lines:
        for dataset, file, kind, columns, text in files:
            context = {"resource_id": file, "format": kind, "columns": columns}
            item = {"context": context, "index_text": text}
            row = {"dataset_id": dataset, "resources": [item]}
            lines.write(json.dumps(row) + "\n")
    return export.read_contents(path)
