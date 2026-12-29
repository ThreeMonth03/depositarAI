"""Check the commands and page sizes documented in the catalog skill."""

import gzip
import json
import re
import shlex
import sys
from email.message import Message

import pytest

from tests.support.catalog_export import SKILL
from tests.support.handbook import commands_under

from .fixtures import PROGRAM, QUERY, SITE, Response, serve


def test_the_skill_commands(catalog, tmp_path, monkeypatch, capsys):
    page = SKILL.read_text()
    download, search, show = commands_under(SKILL, "CKAN catalog").splitlines()
    data = gzip.compress((tmp_path / "catalog.sqlite").read_bytes())
    (tmp_path / "catalog.sqlite").unlink()

    def receive(request, timeout):
        assert request.full_url == SITE + "/catalog.sqlite.gz"
        response = Response(data)
        response.headers = Message()
        return response

    serve(monkeypatch, catalog, receive)

    def run(command, *options):
        python, *args = shlex.split(command)
        assert python == "python3" and args[0] == PROGRAM.name
        monkeypatch.setattr(sys, "argv", [*args, *options])
        catalog["main"]()
        return capsys.readouterr().out

    assert run(download.replace("SITE", SITE)) == "Catalog downloaded.\n"
    output = run(search)
    assert "Matches 1 Uncertain 3" in output
    assert "Best evidence title 1" in output
    flag = re.search(r"`(--json)`", page)[1]
    found = json.loads(run(search, flag))
    search_tool = re.search(r"Call\s+`(\w+)`", page)[1]
    assert found == catalog["call"]({"name": search_tool, "arguments": QUERY})
    (item,) = found["items"]
    assert item["id"] == "id-0001"
    assert item["years"] == [2022, 2024]
    assert found["by_evidence"] == {"title": 1}
    assert found["uncertain"] == 3
    assert item["files"][0]["columns_matched"] == ["水溫"]
    option = re.search(r"`(--include-uncertain)`", page)[1]
    full = json.loads(run(search, option, flag))
    assert full["items"][0] == item
    assert len(full["items"]) == 4
    for key in ("id", "ref"):
        command = show.replace("ID_OR_REF", item[key])
        assert item["title"] in run(command)
        detail = json.loads(run(command, flag))
        assert detail["id"] == item["id"]
        assert detail["files"][0]["columns_seen"] == ["日期", "水溫"]


def test_the_skill_range(catalog, monkeypatch, capsys):
    page = SKILL.read_text()
    _, search, _ = commands_under(SKILL, "CKAN catalog").splitlines()
    option, years = re.search(r"`(--year [^`]+)` or `([^`]+)`", page).groups()
    args = shlex.split(search)
    index = args.index("--year")
    args[index : index + 2] = shlex.split(option)
    flag = re.search(r"`(--json)`", page)[1]
    monkeypatch.setattr(sys, "argv", [*args[1:], flag])
    catalog["main"]()
    result = json.loads(capsys.readouterr().out)
    filters = json.loads("{" + years + "}")
    assert result == catalog["search_datasets"](**{**QUERY, **filters})
    assert result["matched"] == 1


def test_the_skill_page_sizes(catalog):
    search = catalog["search_datasets"]
    first = search()
    assert len(first["items"]) == 5
    assert first["next"]
    second = search(cursor=first["next"])
    assert len(second["items"]) == 4
    assert second["next"] is None
    assert len(search(limit=10)["items"]) == 9
    with pytest.raises(ValueError, match="limit"):
        search(limit=11)
