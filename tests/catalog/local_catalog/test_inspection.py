"""Check how inspection exposes metadata for individual files."""

import json
import sqlite3
from contextlib import closing

import pytest

from tests.support.catalog_export import package, saved_contents, write

from .fixtures import QUERY, file


@pytest.mark.parametrize("raw", ["null", "[]", "42"])
def test_non_object_file_metadata_keeps_search_working(catalog, tmp_path, raw):
    path = tmp_path / "catalog.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE files SET raw = ? WHERE id = 'daily'", (raw,))
    catalog["validate"](path)
    (item,) = catalog["search_datasets"](**QUERY)["items"]
    detail = catalog["inspect_dataset"](item["ref"])
    assert "last_modified" not in detail["files"][0]


def test_inspect_distinguishes_same_named_files(catalog, tmp_path, capsys):
    phone = "0912-345-678"
    changed = "2025-03-01T11:30:00"
    daily = dict(
        file("readings"),
        id="daily",
        description=f"Daily readings {phone}",
        last_modified=changed,
        size=0,
    )
    monthly = dict(file("readings"), id="monthly", description="Monthly")
    write(
        tmp_path,
        package(1, resources=[daily, monthly, file("undated")]),
        contents=saved_contents(
            tmp_path,
            *(
                ("id-0001", key, "CSV", ["date"], "")
                for key in ("daily", "monthly")
            ),
        ),
    )
    (item,) = catalog["search_datasets"]()["items"]
    fields = {"description", "size", "last_modified"}
    assert all(fields.isdisjoint(f) for f in item["files"])
    assert catalog["search_datasets"](terms=["Monthly"])["matched"] == 0
    detail = catalog["inspect_dataset"](item["ref"])
    first, second, third = detail["files"]
    assert first["columns_seen"] == second["columns_seen"] == ["date"]
    assert first["description"].startswith("Daily readings")
    assert phone not in json.dumps(detail)
    assert first["size"] == 0
    assert first["last_modified"] == changed
    assert second["description"] == "Monthly"
    assert "size" not in second and "last_modified" not in second
    assert fields.isdisjoint(third)
    catalog["human"](detail)
    shown = capsys.readouterr().out
    assert "Daily readings" in shown and "Monthly" in shown
    assert "size 0" in shown and changed in shown
    assert phone not in shown


def test_the_declared_format_stays_beside_the_recognized_one(
    catalog, tmp_path
):
    files = [file("daily", "text/csv"), file("table", None)]
    contents = [("CSV", '["date"]', True, None, "id-0001", "table")]
    write(tmp_path, package(1, resources=files), contents=contents)
    [item] = catalog["search_datasets"](format="CSV")["items"]
    detail = catalog["inspect_dataset"](item["ref"])
    for found in (item, detail):
        assert [(f["format"], f["formats"]) for f in found["files"]] == [
            ("text/csv", ["CSV"]),
            (None, ["CSV"]),
        ]


def test_the_terminal_shows_control_characters_as_blanks(
    catalog, tmp_path, capsys
):
    odd = "A\x1b[2J\rB\nC\x9bD\x7f水"
    record = package(
        1,
        title=odd,
        organization={"title": odd},
        license_id="local",
        license_title=odd,
        start_time=odd,
        resources=[{**file(odd), "description": odd, "last_modified": odd}],
    )
    write(tmp_path, record)
    result = catalog["search_datasets"]()
    [item] = result["items"]
    detail = catalog["inspect_dataset"](item["ref"])
    assert item["title"] == detail["files"][0]["description"] == odd
    catalog["human"](result)
    catalog["human"](detail)
    shown = capsys.readouterr().out
    assert all(line.isprintable() for line in shown.split("\n"))
    assert shown.count("A [2J B C D 水") == 14
