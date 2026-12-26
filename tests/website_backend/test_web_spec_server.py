"""Check the server that stands in for nginx in browser specs."""

import asyncio
import re

import httpx

from tests.support import web_fixture, web_spec_server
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


def test_the_full_queue_fixture_understands_subject_checks():
    backend = web_fixture.Backend(slot=web_fixture.SearchSlot())
    for query, decision in (
        (web_fixture.DISTRESS_QUERY, "distress"),
        ("自殺率", "data"),
    ):
        reply = asyncio.run(
            backend.call("scope", {"message": query, "search": None}, 2)
        )
        assert reply == {"asks_for": decision}


def test_only_the_fixture_can_hold_and_release_the_search_slot():
    async def exercise():
        slot = web_fixture.SearchSlot()
        backend = web_fixture.Backend(slot=slot)
        app = web_spec_server.site(None, slot)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://example.test"
        ) as client:
            for _ in range(2):
                query = web_fixture.HOLD
                payload = {"query": query, "literal_query": query}
                holder = asyncio.create_task(
                    backend.call("scope", payload, 20)
                )
                try:
                    started = await client.get("/__fixture/slot/started")
                    assert started.status_code == 204
                    assert not holder.done()
                finally:
                    released = await client.post("/__fixture/slot/release")
                assert released.status_code == 204
                assert await holder == {"decision": "search"}
                assert not slot.started.is_set()
                assert not slot.release.is_set()

    asyncio.run(exercise())
