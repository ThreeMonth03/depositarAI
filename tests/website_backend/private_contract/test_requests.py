"""Check how the website sends turns and summaries to earlier APIs."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from depositarai.api.conversation.wire.older_websites import (
    TURN_CONTRACT_HEADER,
)
from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.transport.version import (
    CONVERSATION_CONTRACT_VERSION,
    COUNT_SELECTION_VERSION,
    OLDEST_VERSION,
    TURN_LOCALE_VERSION,
)
from depositarai.website_backend import upstream as api
from depositarai.website_backend.sessions import (
    Session,
    SessionError,
    Sessions,
)
from depositarai.website_backend.upstream import Upstream, UpstreamError
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.web_support import SETTINGS
from tests.website_backend.search_replies import full_search_reply

from .fixtures import _replies, _sent, _validate


def test_turn_uses_one_version_and_one_margin(monkeypatch):
    clock = 0
    calls = []
    limits = []
    info = {
        "conversation_contract_version": 32,
        "catalog_manifest_sha256": "b" * 64,
        "eligibility": {"sha256": "c" * 64},
    }

    def handle(request):
        nonlocal clock
        calls.append(request.method)
        if request.method == "GET":
            clock += 2
            return httpx.Response(200, json=info)
        assert "locale" not in json.loads(request.content)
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
    _validate(38, "ConditionEditRequest", request.model_dump())
    with pytest.raises(SessionError):
        user_turn({"version": 2, "edit": {**edit, "topic": "Changed"}})


def test_earlier_topics_alone_need_the_contract_lookup():
    upstream = Upstream(SETTINGS)
    payload = {"query": "Rain", "earlier_topics": ["Water"]}
    with patch.object(
        upstream,
        "_version",
        return_value={"conversation_contract_version": 32},
    ):
        old = asyncio.run(upstream._turn_payload(payload))
    assert old == {"query": "Rain"}
    assert payload["earlier_topics"] == ["Water"]


@pytest.mark.parametrize("version", [32, 39, 40])
def test_only_a_current_api_gets_the_earlier_searches(version):
    upstream = Upstream(SETTINGS)
    earlier = {"earlier_searches": [{"topic": "Water"}]}
    payload = {"query": "Rain", **earlier}
    with patch.object(
        upstream,
        "_version",
        return_value={"conversation_contract_version": version},
    ):
        sent = asyncio.run(upstream._turn_payload(payload))
    assert sent == {"query": "Rain"} | (earlier if version == 40 else {})
    assert payload == {"query": "Rain", **earlier}


def test_overview_advertises_the_reader_and_accepts_the_previous_reply():
    upstream = Upstream(SETTINGS)
    reply = next(r for r in _replies() if isinstance(r, OverviewResponse))
    older = _sent(reply, TURN_LOCALE_VERSION)
    assert "field" not in older["sentences"][0]
    assert OverviewResponse.model_validate(older).sentences[0].field is None
    with patch.object(upstream, "_post", AsyncMock()) as post:
        asyncio.run(upstream.overview({}))
    headers = post.await_args.kwargs["admission"]
    assert headers[TURN_CONTRACT_HEADER] == str(CONVERSATION_CONTRACT_VERSION)


def test_api_that_counts_only_years_refuses_a_month():
    upstream = Upstream(SETTINGS)
    month = {"start": "2024-02", "end": "2024-02"}
    years = {"group": "time", "start_year": 2024, "end_year": 2024}

    def sent(version, **fields):
        info = {"conversation_contract_version": version}
        payload = {
            "state": {"topic": "Rain"},
            "edit": {"op": "add", "value": {**years, **fields}},
        }
        with patch.object(upstream, "_version", AsyncMock(return_value=info)):
            assert asyncio.run(upstream._turn_payload(payload)) == payload

    sent(COUNT_SELECTION_VERSION, period=month)
    sent(COUNT_SELECTION_VERSION - 1)
    with pytest.raises(UpstreamError) as error:
        sent(COUNT_SELECTION_VERSION - 1, period=month)
    assert error.value.status == 422


@pytest.mark.parametrize(
    "payload",
    (
        {
            "query": "Rain",
            "state": {
                "topic": "Rain",
                "file_access": {"include": ["available"]},
            },
        },
        {
            "state": {"topic": "Rain"},
            "edit": {
                "op": "add",
                "value": {
                    "group": "file_access_include",
                    "values": ["available"],
                },
            },
        },
    ),
    ids=("saved-state", "edit"),
)
def test_api_without_file_access_refuses_the_filter(payload):
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": OLDEST_VERSION}
    with patch.object(upstream, "_version", AsyncMock(return_value=info)):
        with pytest.raises(UpstreamError) as error:
            asyncio.run(upstream._turn_payload(payload))
        assert error.value.status == 422
