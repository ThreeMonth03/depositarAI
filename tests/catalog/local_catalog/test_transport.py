"""Check HTTPS, redirects and the local exception for plain HTTP."""

import gzip
from email.message import Message
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from .fixtures import SITE, Response, serve


@pytest.mark.parametrize(
    "site",
    ["http://example.test", "ftp://example.test", "example.test", "https://"],
)
def test_download_needs_https(catalog, monkeypatch, site):
    serve(monkeypatch, catalog, lambda *_, **__: pytest.fail("a request"))
    with pytest.raises(ValueError, match="HTTPS"):
        catalog["download"](site)


LOCAL = "http://127.0.0.1:18083/catalog.sqlite.gz"


@pytest.mark.parametrize(
    ("site", "target", "allowed"),
    [
        (SITE, "https://files.example.test/catalog.sqlite.gz", True),
        (SITE, "http://example.test/catalog.sqlite.gz", False),
        (SITE, "ftp://example.test/catalog.sqlite.gz", False),
        (SITE, LOCAL, False),
        (LOCAL, "http://localhost:18083/catalog.sqlite.gz", True),
        (LOCAL, "http://example.test/catalog.sqlite.gz", False),
    ],
)
def test_a_redirect_keeps_https(catalog, site, target, allowed):
    request = catalog["urllib"].request.Request(site)
    follow = partial(
        catalog["SecureRedirects"]().redirect_request,
        request,
        None,
        302,
        "Found",
        Message(),
        target,
    )
    if allowed:
        assert follow().full_url == target
    else:
        with pytest.raises(ValueError, match="HTTPS"):
            follow()


def test_a_trial_on_this_computer_needs_no_https(
    catalog, monkeypatch, tmp_path
):
    data = gzip.compress((tmp_path / "catalog.sqlite").read_bytes())
    response = Response(data)
    response.headers = Message()
    serve(monkeypatch, catalog, lambda *_, **__: response)
    done = catalog["download"]("http://127.0.0.1:18083/")
    assert done == "Catalog downloaded."


def test_plain_http_never_leaves_this_computer(catalog, monkeypatch, tmp_path):
    data = gzip.compress((tmp_path / "catalog.sqlite").read_bytes())

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            """Keep the test quiet."""

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with HTTPServer(("127.0.0.1", 0), Site) as server:
        Thread(target=server.handle_request, daemon=True).start()
        done = catalog["download"](f"http://127.0.0.1:{server.server_port}")
    assert done == "Catalog downloaded."
