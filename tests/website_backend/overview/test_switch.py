"""Check how the live setting changes automatic and manual summaries."""

import asyncio
from dataclasses import replace
from unittest.mock import Mock

import httpx

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.website_backend.app import create_app
from depositarai.website_backend.overview import UserOverview
from depositarai.website_backend.sessions import Sessions
from tests.support.dataset_fixtures import IDS
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

from .fixtures import OverviewUpstream


def test_only_an_explicit_request_passes_the_live_switch(tmp_path):
    mode = tmp_path / "summary"
    settings = replace(SETTINGS, summary_mode_file=mode)
    automatic = UserOverview(version=1)
    clicked = UserOverview(version=1, manual=True)
    request = Mock()
    for value, suppressed in (
        (None, False),
        ("manual", True),
        ("automatic", False),
    ):
        if value is not None:
            mode.write_text(value)
        request.scope = {
            "state": {"summary_on_request": settings.summary_on_request()}
        }
        assert automatic.suppressed(request) == suppressed
        assert not clicked.suppressed(request)
    # A switch that can't be read must not start work on the cards.
    mode.unlink()
    mode.mkdir()
    assert settings.summary_on_request()


def test_live_switch_preserves_the_offer_for_a_click(tmp_path):
    asyncio.run(_check_switch(tmp_path))


async def _check_switch(tmp_path):
    mode = tmp_path / "summary"
    settings = replace(SETTINGS, summary_mode_file=mode)
    store = Sessions()
    token = store.create()
    upstream = OverviewUpstream(None)
    upstream.result = await FakeUpstream().turn({})
    app = create_app(settings, upstream, store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
    ) as client:
        turn = await client.post(
            "/api/turn", json={"version": 0, "query": "氣候"}
        )
        assert "X-Search-Summary" not in turn.headers
        session = store.get(token)
        session.previous_dataset_ids = tuple(IDS[:2])
        session.overview_version = 1
        session.overview = OverviewRequest(
            query="氣候", catalog_manifest_sha256="b" * 64, dataset_ids=IDS[:2]
        )
        mode.write_text("manual")
        refused = await client.post("/api/overview", json={"version": 1})
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "overview_unavailable"
        assert not upstream.overviews
        assert session.can_overview(1)
        clicked = await client.post(
            "/api/overview", json={"version": 1, "manual": True}
        )
        assert clicked.status_code == 200
        assert len(upstream.overviews) == 1
        assert not session.can_overview(1)
        turn = await client.post(
            "/api/turn", json={"version": 1, "query": "氣候"}
        )
        assert turn.headers["X-Search-Summary"] == "manual"
        mode.write_text("automatic")
        turn = await client.post(
            "/api/turn", json={"version": 2, "query": "氣候"}
        )
        assert "X-Search-Summary" not in turn.headers
