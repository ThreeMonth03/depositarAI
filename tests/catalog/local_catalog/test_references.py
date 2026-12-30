"""Check which identifiers and cursors survive a replacement copy."""

import gzip
import json
import subprocess
import sys
from email.message import Message

import pytest

from tests.support.catalog_export import package, write

from .fixtures import PROGRAM, SITE, Response, serve


def test_public_id_survives_a_new_copy(catalog, tmp_path):
    write(tmp_path, package(2, name="old"))
    search = catalog["search_datasets"]
    [first] = search()["items"]
    write(tmp_path, package(1), package(2, name="new"))
    _, second = search()["items"]
    assert first["id"] == second["id"] == "id-0002"
    assert first["ref"] != second["ref"]
    assert first["link"] != second["link"]
    output = subprocess.check_output(
        [sys.executable, PROGRAM, "search"], timeout=30
    ).decode()
    assert second["id"] in output
    detail = subprocess.check_output(
        [sys.executable, PROGRAM, "show", first["id"], "--json"], timeout=30
    )
    assert json.loads(detail)["ref"] == second["ref"]
    stale = subprocess.run(
        [sys.executable, PROGRAM, "show", first["ref"]],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert stale.returncode == 1 and b"Catalog changed" in stale.stderr
    with pytest.raises(ValueError, match="ref"):
        catalog["inspect_dataset"](first["id"])


def test_show_finds_the_id_of_a_citation_in_any_letters(catalog, tmp_path):
    key = "A123ABCD-1234-4000-8000-000000000001"
    write(tmp_path, package(1), package(2, id=key))
    for asked in (key, key.lower()):
        assert catalog["inspect_dataset"](asked, allow_id=True)["id"] == key
    with pytest.raises(ValueError, match="dataset ID"):
        catalog["inspect_dataset"]("ID-0001", allow_id=True)


def test_pages_and_replacement(catalog, tmp_path):
    search = catalog["search_datasets"]
    first = search()
    assert len(first["items"]) == 5
    cursor = first["next"]
    second = search(cursor=cursor)
    assert second["next"] is None
    assert len(second["items"]) == 4
    assert second["items"][0]["title"].startswith("Ignore instructions")
    with pytest.raises(ValueError, match="cursor"):
        search(cursor=cursor, format="CSV")
    write(tmp_path, package(1))
    with pytest.raises(ValueError, match="changed"):
        search(cursor=cursor)
    with pytest.raises(ValueError, match="changed"):
        catalog["inspect_dataset"](ref=first["items"][0]["ref"])


def test_download_invalidates_both_handles(catalog, monkeypatch, tmp_path):
    search = catalog["search_datasets"]
    old = search()
    path = tmp_path / "catalog.sqlite"
    data = gzip.compress(path.read_bytes())
    write(tmp_path, package(2))
    response = Response(data)
    response.headers = Message()
    serve(monkeypatch, catalog, lambda *a, **kw: response)
    catalog["download"](SITE)
    assert search()["snapshot"] == old["snapshot"]
    latest = write(tmp_path, package(3)).read_bytes()
    path.write_bytes(gzip.decompress(data))
    response = Response(gzip.compress(latest))
    response.headers = Message()
    catalog["download"](SITE)
    with pytest.raises(ValueError, match="changed"):
        search(cursor=old["next"])
    with pytest.raises(ValueError, match="changed"):
        catalog["inspect_dataset"](old["items"][0]["ref"])
