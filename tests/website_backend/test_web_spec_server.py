"""Check the server that stands in for nginx in browser specs."""

import re

from tests.support import web_spec_server
from tests.support.asgi_client import ASGITestClient


def test_the_site_has_the_headers_of_the_nginx_configuration(
    tmp_path, monkeypatch
):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("site")
    (tmp_path / "404.html").write_text("missing")
    (tmp_path / "assets/a.js").write_text("code")
    monkeypatch.setattr(web_spec_server, "DIST", tmp_path)
    backend = web_spec_server.web_fixture.website("http://127.0.0.1:1")
    with ASGITestClient(web_spec_server.site(backend)) as client:
        replies = {
            path: client.get(path)
            for path in ("/privacy", "/assets/a.js", "/v1/turn", "/healthz")
        }
        refused = client.post("/privacy")
        assert refused.status_code == 405
        assert refused.headers["Allow"] == "GET, HEAD"
    nginx = web_spec_server.NGINX.read_text()
    names = re.findall(r"^add_header (\S+)", nginx, re.M)
    assert "Content-Security-Policy" in names
    assert "Allow" in names
    always = set(map(str.lower, names)) - {"allow"}
    for path, reply in replies.items():
        if path != "/healthz":
            assert "allow" not in reply.headers
        assert always <= set(reply.headers)
    assert replies["/healthz"].headers["Allow"] == "GET"
    assert [reply.status_code for reply in replies.values()] == [
        200,
        200,
        404,
        200,
    ]
    assert replies["/privacy"].text == "site"
    assert replies["/privacy"].headers["cache-control"] == "no-store"
    assert "immutable" in replies["/assets/a.js"].headers["cache-control"]
