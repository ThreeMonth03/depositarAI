"""Check column matching within one file and its CLI and MCP options."""

import json
import subprocess
import sys

import pytest

from tests.support.catalog_export import package, write

from .fixtures import PROGRAM, SITE, file


def test_all_columns_in_one_file(catalog, tmp_path):
    write(
        tmp_path,
        package(1, resources=[file("daily"), file("other")]),
        package(2, resources=[file("stations"), file("dates")]),
        package(3, resources=[file("partial")]),
        package(4, resources=[file("unread")]),
        package(5, resources=[file("complete")]),
        contents=[
            (
                "CSV",
                '["Station_ID","Station_ID","Date"]',
                True,
                None,
                "id-0001",
                "daily",
            ),
            ("CSV", '["date"]', True, None, "id-0001", "other"),
            (
                "CSV",
                '["station_id","station_id"]',
                True,
                None,
                "id-0002",
                "stations",
            ),
            ("CSV", '["date"]', True, None, "id-0002", "dates"),
            ("CSV", '["station_id"]', False, None, "id-0003", "partial"),
            (
                "CSV",
                '["date","station_id"]',
                True,
                None,
                "id-0005",
                "complete",
            ),
        ],
    )
    search = catalog["search_datasets"]
    names = [" ＳＴＡＴＩＯＮ＿ＩＤ ", "date", "DATE"]
    base = search(format="CSV", include_uncertain=True)
    result = search(format="CSV", columns_all=names, include_uncertain=True)
    assert (result["matched"], result["uncertain"]) == (2, 2)
    before = [item["id"] for item in base["items"]]
    assert before == [f"id-{n:04d}" for n in range(1, 6)]
    first, second, partial, unread = result["items"]
    # File 2 has the names in different files. The two uncertain entries
    # follow both confirmed matches, in their original relative order.
    assert [item["id"] for item in result["items"]] == [
        before[0],
        before[4],
        before[2],
        before[3],
    ]
    assert second["files"][0]["columns_matched"] == ["date", "station_id"]
    [daily] = first["files"]
    assert daily["link"] == SITE + "/daily"
    assert daily["columns_matched"] == ["Station_ID", "Station_ID", "Date"]
    assert daily["column_collisions"] == [[1, 2]]
    assert partial["unknown"] == ["header_incomplete"]
    assert unread["unknown"] == ["header_missing"]
    assert search(columns_any=names)["matched"] == 4
    assert search(columns_all=["station_id"])["matched"] == 4
    assert search(terms=["other"], columns_all=names)["matched"] == 0


def test_all_columns_on_cli_and_mcp(catalog):
    names = ["日期", "水溫"]
    args = ["search", "--format", "CSV", "--columns-all", *names]
    output = subprocess.check_output(
        [sys.executable, PROGRAM, *args, "--json"], timeout=30
    )
    params = {
        "name": "search_datasets",
        "arguments": {"format": "CSV", "columns_all": names},
    }
    reply = catalog["respond"]("tools/call", params)
    result = json.loads(output)
    assert result == reply["structuredContent"]
    [item] = result["items"]
    [daily] = item["files"]
    assert daily["columns_matched"] == names
    assert daily["link"] == SITE + "/daily"


def test_column_modes_are_exclusive(catalog):
    params = {
        "name": "search_datasets",
        "arguments": {"columns_any": ["x"], "columns_all": ["y"]},
    }
    reply = catalog["respond"]("tools/call", params)
    assert reply["isError"]
    message = reply["content"][0]["text"]
    assert "columns_any" in message and "columns_all" in message
    error = subprocess.run(
        [
            sys.executable,
            PROGRAM,
            "search",
            "--columns-any",
            "x",
            "--columns-all",
            "y",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert error.returncode == 1
    assert "--columns-any" in error.stderr and "--columns-all" in error.stderr


@pytest.mark.parametrize("mode", ["any", "all"], ids=["any", "all"])
def test_column_examples_in_tools_list(catalog, tmp_path, mode):
    search, *_ = catalog["respond"]("tools/list", {})["tools"]
    fields = search["inputSchema"]["properties"]
    key = "columns_" + mode
    field = fields[key]
    assert field["type"] == "array"
    description = field["description"].lower()
    assert mode in description and "same file" in description
    assert "uncertain" in description and "header" in description
    [names] = field["examples"]
    assert len(names) == 2
    write(
        tmp_path,
        package(1, resources=[file("table")]),
        contents=[("CSV", json.dumps(names), True, None, "id-0001", "table")],
    )
    result = catalog["search_datasets"](**{key: names})
    assert result["matched"] == 1
    assert result["items"][0]["files"][0]["columns_matched"] == names
