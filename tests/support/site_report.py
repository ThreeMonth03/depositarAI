"""Print where the parts of the product look for the site of the catalog."""

import json
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from depositarai.api.conversation.overview import ask as overview
from depositarai.catalog import export, formats, resources
from depositarai.catalog.presentation import public_key
from depositarai.operations.documents import source as documents
from depositarai.operations.metadata_sync import source, storage, visibility
from depositarai.site import PUBLIC, SITE

FILE = (
    "/dataset/a/resource/00000000-0000-4000-8000-000000000001/download/a.xyz"
)


def filters(after_id):
    request = source._page_request(after_id, 1)
    return parse_qs(urlsplit(request.full_url).query).get("fq")


def takes_document(url):
    try:
        return bool(documents._source_url_bytes(url))
    except documents.SourceError:
        return False


def downloaded_facts():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "catalog.sqlite"
        export.export([], path)
        with sqlite3.connect(path) as database:
            return database.execute(
                "SELECT key, value FROM site WHERE key IN ('address', 'name')"
                " ORDER BY key"
            ).fetchall()


if __name__ == "__main__":
    url = resources.canonical_dataset_url("bridges")
    ours = "https://data.depositar.io"
    print(
        json.dumps(
            {
                "link": url,
                "pasted_link": public_key(url),
                "link_kind": [
                    formats.link_kind(url),
                    formats.link_kind(ours + "/dataset/bridges"),
                ],
                "upload": [
                    formats.file_extensions(SITE.address + FILE),
                    formats.file_extensions(ours + FILE),
                ],
                "documents": [
                    path
                    for path in (
                        FILE,
                        "/a%20b..c/.d.csv",
                        "/a/../b.csv",
                        "/../b.csv",
                        "/%2e%2E/b.csv",
                        "/.%2e",
                        "/a%2Fb.csv",
                        "/a%5cb.csv",
                        "/a\\b.csv",
                        "%2Fa/../../b.csv",
                        "base/b.csv",
                    )
                    if takes_document(SITE.address + path)
                ],
                "cache": storage.MARKER,
                "search": source.ENDPOINT,
                "filters": [filters(None), filters("a")],
                "visibility": visibility.ACTIONS,
                "prompt": "datasets on Open Data, a public"
                in overview.prompt(english=False),
                "reply": PUBLIC,
                "download": downloaded_facts(),
            }
        )
    )
