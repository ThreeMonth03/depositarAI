"""Check how the reader handles older copies and incomplete schemas."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from tests.support.catalog_export import package, write

from .fixtures import PROGRAM, file


def test_a_file_without_its_header_column_is_refused(catalog, tmp_path):
    path = tmp_path / "catalog.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE file_contents DROP COLUMN header_complete")
    with pytest.raises(sqlite3.OperationalError):
        catalog["validate"](path)


def drop_filter_facts(db):
    db.execute("ALTER TABLE datasets DROP COLUMN file_years")
    db.execute("ALTER TABLE datasets DROP COLUMN filter_labels")
    db.execute("ALTER TABLE files DROP COLUMN formats")
    db.execute("ALTER TABLE files DROP COLUMN formats_complete")


def test_an_older_copy_keeps_its_reading(catalog, tmp_path):
    path = write(
        tmp_path,
        package(1, title="113年度雨量", metadata_modified="2026"),
        package(2, start_time="2024", end_time="unreadable"),
        package(3, start_time="2024", end_time="2022"),
        package(4, start_time="2023", end_time="2025"),
        package(5, start_time="2020", end_time="2020"),
        package(6, resources=[file("a.zip", "SHP"), file("b.zip", "")]),
    )
    with closing(sqlite3.connect(path)) as db, db:
        drop_filter_facts(db)
    catalog["validate"](path)
    search = catalog["search_datasets"]
    result = search(year=2024)
    assert [item["id"] for item in result["items"]] == ["id-0004"]
    # Nobody can tell the years of 1, 2, 3 and 6.
    assert result["uncertain"] == 4
    result = search(format="SHP")
    assert [item["id"] for item in result["items"]] == ["id-0006"]
    # Only the file without a declared format can be a ZIP file.
    result = search(format="ZIP")
    assert (result["matched"], result["uncertain"]) == (0, 1)


def test_old_file_and_cli(catalog, tmp_path):
    path = tmp_path / "catalog.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        drop_filter_facts(db)
        db.execute(
            "DELETE FROM site WHERE key IN ('schema_version','snapshot_id')"
        )
        db.execute("ALTER TABLE files DROP COLUMN canonical_format")
        db.execute("ALTER TABLE file_contents DROP COLUMN header_complete")
    original = path.read_bytes()
    catalog["validate"](path)

    def cli(*args):
        return subprocess.check_output(
            [sys.executable, PROGRAM, *args], timeout=30
        ).decode()

    result = json.loads(cli("search", "--terms", "river", "河川", "--json"))
    overview = json.loads(
        cli("overview", "--terms", "river", "河川", "--json")
    )
    assert overview["datasets"] == 9 and overview["files"] == 10
    assert overview["formats"]["top"] == [["CSV", 5], ["PDF", 3], [".csv", 1]]
    assert overview["data_types"]["top"] == [["table", 1]]
    assert result["matched"] == 9
    ref = result["items"][0]["ref"]
    assert "水溫" in cli("show", ref)
    assert json.loads(cli("show", ref, "--json"))["ref"] == ref
    assert "Best evidence" in cli("search", "--terms", "河川")
    assert result["by_evidence"]["title"] == 5
    search = catalog["search_datasets"]
    absent = search(columns_any=["absent"])
    assert absent["uncertain"] == 5
    assert absent["uncertain_by_reason"]["header_unknown"] == 5
    assert search(columns_any=["水溫"])["matched"] == 2
    assert path.read_bytes() == original
    write(tmp_path, package(1))
    with pytest.raises(ValueError, match="changed"):
        catalog["inspect_dataset"](ref)
