"""Check how the website sends turns and summaries to earlier APIs."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from depositarai.api.conversation.wire.older_websites import (
    TURN_CONTRACT_HEADER,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION
from depositarai.website_backend import upstream as api
from depositarai.website_backend.sessions import (
    Session,
    SessionError,
    Sessions,
)
from depositarai.website_backend.upstream import Upstream
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.web_support import SETTINGS
from tests.website_backend.search_replies import full_search_reply

from .fixtures import _validate


def test_turn_uses_one_version_and_one_margin(monkeypatch):
    clock = 0
    calls = []
    limits = []
    info = {
        "conversation_contract_version": 42,
        "catalog_manifest_sha256": "b" * 64,
        "eligibility": {"sha256": "c" * 64},
    }

    def handle(request):
        nonlocal clock
        calls.append(request.method)
        if request.method == "GET":
            clock += 2
            return httpx.Response(200, json=info)
        assert json.loads(request.content)["locale"] == "en"
        clock += 119
        return httpx.Response(200, json=full_search_reply().model_dump())

    factory = httpx.AsyncClient

    def client(**kwargs):
        limits.append(kwargs["timeout"].read)
        return factory(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(api, "monotonic", lambda: clock)
    monkeypatch.setattr(api, "read_secret", lambda _: "a" * 64)
    monkeypatch.setattr(api.httpx, "AsyncClient", client)
    upstream = Upstream(SETTINGS)

    async def run():
        async with api.turn_budget():
            before = await upstream.catalog_snapshot()
            await upstream.turn({"query": "Rain", "locale": "en"})
            assert before == ("b" * 64, "c" * 64)
            assert await upstream.catalog_snapshot() == before

    asyncio.run(run())
    assert calls == ["GET", "POST", "GET"]
    assert limits == [5, 122, 1]


def test_topic_only_edit_keeps_the_saved_subject_and_translation():
    session = Session(2)
    session.state = SearchState(
        topic="Rain",
        formats={"include": ["CSV"]},
        time={"start": "2020", "end": "2021"},
        place="county:10002",
    )
    session.retrieval_text = RetrievalText(
        query="Rain that a school measured",
        query_zh="雨",
        search_words="water",
    )
    edit = {"op": "topic_only"}
    request = upstream_turn(
        user_turn({"version": 2, "edit": edit}),
        session,
        Sessions(),
        {"reference_time": "2026-01-01T00:00:00Z", "timezone": "Asia/Taipei"},
    )
    assert request.plan().apply(session.state) == SearchState(topic="Rain")
    assert request.retrieval_text == RetrievalText(query="Rain", query_zh="雨")
    assert session.state.formats
    _validate(42, "ConditionEditRequest", request.model_dump())
    with pytest.raises(SessionError):
        user_turn({"version": 2, "edit": {**edit, "topic": "Changed"}})


def test_overview_advertises_the_reader():
    upstream = Upstream(SETTINGS)
    with patch.object(upstream, "_post", AsyncMock()) as post:
        asyncio.run(upstream.overview({}))
    headers = post.await_args.kwargs["admission"]
    assert headers[TURN_CONTRACT_HEADER] == str(CONVERSATION_CONTRACT_VERSION)
