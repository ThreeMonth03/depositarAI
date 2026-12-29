"""Check how downloads validate, replace and cache local copies."""

import gzip
import json
import sqlite3
from contextlib import closing
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from tests.support.catalog_export import package, write

from .fixtures import SITE, Response, serve


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (IncompleteRead(b"partial"), "interrupted"),
        (URLError("offline"), "connection"),
        (None, "Newer"),
    ],
)
def test_download_explains_the_failure(
    catalog, monkeypatch, tmp_path, error, hint
):
    path = tmp_path / "catalog.sqlite"
    old = path.read_bytes()
    newer = tmp_path / "newer"
    newer.write_bytes(old)
    with closing(sqlite3.connect(newer)) as db, db:
        db.execute("UPDATE site SET value=999 WHERE key='schema_version'")

    def receive(request, timeout):
        if error:
            raise error
        return BytesIO(gzip.compress(newer.read_bytes()))

    serve(monkeypatch, catalog, receive)
    with pytest.raises(ValueError, match=hint):
        catalog["download"](SITE)
    assert path.read_bytes() == old


@pytest.mark.parametrize("operation", ["write_text", "replace"])
def test_validator_failure_keeps_a_successful_download(
    catalog, monkeypatch, tmp_path, operation
):
    path = tmp_path / "catalog.sqlite"
    old = path.read_bytes()
    new = write(tmp_path, package(1)).read_bytes()
    path.write_bytes(old)
    tag = path.with_suffix(".etag")
    tag.write_text(
        json.dumps(
            [SITE + "/catalog.sqlite.gz", catalog["digest"](path), '"old"']
        )
    )
    requests = []

    def receive(request, timeout):
        requests.append(request)
        response = Response(gzip.compress(new))
        response.headers = Message()
        response.headers["ETag"] = '"new"'
        return response

    original = getattr(Path, operation)

    def fail_cache(file, *args, **kwargs):
        if file.name == tag.name:
            raise OSError
        return original(file, *args, **kwargs)

    serve(monkeypatch, catalog, receive)
    monkeypatch.setattr(Path, operation, fail_cache)
    assert catalog["download"](SITE) == "Catalog downloaded."
    assert path.read_bytes() == new
    assert not tag.exists()
    catalog["download"](SITE)
    assert requests[0].get_header("If-none-match") == '"old"'
    assert not requests[1].has_header("If-none-match")


@pytest.mark.parametrize(
    ("status", "hint"),
    [(403, "Stop.*operator"), (404, "Keep your copy.* /catalog tomorrow")],
)
def test_download_stops_on_refusal_or_missing_file(
    catalog, monkeypatch, tmp_path, status, hint
):
    path = tmp_path / "catalog.sqlite"
    old = path.read_bytes()
    headers = Message()
    headers["Retry-After"] = "30"

    def refused(request, timeout):
        raise HTTPError(request.full_url, status, "", headers, None)

    serve(monkeypatch, catalog, refused)
    with pytest.raises(ValueError, match=hint):
        catalog["download"](SITE)
    assert path.read_bytes() == old


@pytest.mark.parametrize("retry_status", [429, 503])
def test_download_is_atomic_and_conditional(
    catalog, monkeypatch, tmp_path, retry_status
):
    path = tmp_path / "catalog.sqlite"
    old = path.read_bytes()
    new = write(tmp_path, package(1)).read_bytes()
    path.write_bytes(old)
    data = gzip.compress(new)
    headers = Message()
    headers["ETag"] = '"new"'
    requests = []

    def receive(request, timeout):
        requests.append(request)
        response = Response(data)
        response.headers = headers
        return response

    serve(monkeypatch, catalog, receive)
    download = catalog["download"]
    for bad in (data[:-2], gzip.compress(b"not sqlite")):
        data, good = bad, data
        with pytest.raises(ValueError):
            download(SITE)
        assert path.read_bytes() == old
        data = good
    download(SITE)
    assert path.read_bytes() == new

    def refused(request, timeout):
        requests.append(request)
        raise HTTPError(request.full_url, status, "", headers, None)

    serve(monkeypatch, catalog, refused)
    status = 304
    download(SITE)
    assert requests[-1].get_header("If-none-match") == '"new"'
    headers["Retry-After"] = "30"
    status = retry_status
    with pytest.raises(ValueError, match="30"):
        download(SITE)
    assert path.read_bytes() == new


def test_wrong_tables_keep_the_previous_copy(catalog, tmp_path, monkeypatch):
    path = tmp_path / "catalog.sqlite"
    old = path.read_bytes()
    with closing(sqlite3.connect(tmp_path / "partial")) as db, db:
        db.execute("CREATE TABLE site (key, value)")
    data = gzip.compress((tmp_path / "partial").read_bytes())
    serve(monkeypatch, catalog, lambda *a, **kw: BytesIO(data))
    with pytest.raises(ValueError):
        catalog["download"](SITE)
    assert path.read_bytes() == old
