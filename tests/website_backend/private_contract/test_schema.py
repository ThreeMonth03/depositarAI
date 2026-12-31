"""Check the frozen reader schemas and both directions of the exchange."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from depositarai.api.conversation.wire.notice_codes import notice_details
from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.transport.version import (
    CONVERSATION_CONTRACT_VERSION,
    FOUND_FACTS_VERSION,
    OLDEST_VERSION,
    OVERVIEW_FIELDS_VERSION,
    PLACE_CHOICES_VERSION,
    SUPPORTED_CONTRACTS,
)
from depositarai.website_backend.sessions import Session, Sessions
from depositarai.website_backend.upstream import Upstream
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from scripts.ci.source.freeze_contract import SCHEMAS, reader_schema
from tests.support.web_support import SETTINGS

from .fixtures import _page, _read, _replies, _sent, _validate


def _changes(old, new, path=""):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys()):
            child = f"{path}.{key}" if path else key
            if key not in old or key not in new:
                yield child
            else:
                yield from _changes(old[key], new[key], child)
    elif type(old) is not type(new) or old != new:
        yield path


def test_private_contract_is_frozen():
    expected = {f"{v}.json" for v in SUPPORTED_CONTRACTS}
    actual = {path.name for path in SCHEMAS.glob("*.json")}
    message = (
        "Raise the contract number with a new CHANGES entry in "
        "transport/version.py. Run python -m scripts.ci.source.freeze_contract"
        " to freeze the new file. Remove files for unsupported numbers."
    )
    assert actual == expected, message
    for version in SUPPORTED_CONTRACTS:
        item = _read(version)["$defs"].get("CheckedItem", {})
        assert ("found" in item.get("properties", {})) == (
            version >= FOUND_FACTS_VERSION
        )
    current = CONVERSATION_CONTRACT_VERSION
    changes = list(_changes(_read(current), reader_schema()))
    assert not changes, f"Contract {current}: {', '.join(changes)}. {message}"


reply_cases = pytest.mark.parametrize(
    "reply",
    tuple(_replies()),
    ids=(
        "search",
        "empty",
        "file-access",
        "degraded",
        "distress",
        "about-site",
        "page-help",
        "count",
        "count-clarification",
        "agent",
        "missing-topic",
        "earlier-search",
        "place-choice",
        "overview",
    ),
)


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
@reply_cases
def test_replies_reach_the_frozen_reader(reply, version):
    sent = _sent(reply, version)
    _validate(version, type(reply).__name__, sent)
    if part := getattr(reply, "about_site", None):
        since = 43 if part == "help#page" else 42
        assert ("about_site" in sent) == (version >= since)
        page = _page(sent)
        assert page.get("about_site") == sent.get("about_site")
        for invalid in ("help#unknown", None):
            with pytest.raises(ValidationError):
                _page({**sent, "about_site": invalid})
    elif isinstance(reply, TurnResponse):
        assert "about_site" not in sent
    if isinstance(reply, OverviewResponse):
        assert sent["sentences"][1].get("resource_id") == (
            reply.sentences[1].resource_id
            if version >= OVERVIEW_FIELDS_VERSION
            else None
        )
        assert sent.get("output_language") == (
            "en" if version >= OVERVIEW_FIELDS_VERSION else None
        )


@reply_cases
def test_missing_contract_header_uses_the_minimum_supported_version(reply):
    assert _sent(reply) == _sent(reply, OLDEST_VERSION)


@reply_cases
def test_the_current_website_gets_every_field(reply):
    expected = json.loads(reply.model_dump_json())
    if isinstance(reply, TurnResponse) and (details := notice_details(reply)):
        expected["notice_details"] = details
    assert _sent(reply, CONVERSATION_CONTRACT_VERSION) == expected


def _requests():
    sessions = Sessions()
    session = Session(0)
    context = {
        "reference_time": "2026-01-01T00:00:00Z",
        "timezone": "Asia/Taipei",
    }
    options = {"version": 0, "locale": "en"}
    yield upstream_turn(
        user_turn({**options, "query": "Rain"}), session, sessions, context
    )
    session.state = SearchState(
        topic="Rain",
        place_choices={
            "Town": {
                "topic": "Rain",
                "areas": ["county:10002", "county:10004"],
            }
        },
    )
    session.retrieval_text = RetrievalText(query="Rain", search_words="water")
    session.version = 1
    session.remember_search()
    session.state = SearchState(
        topic="Rivers",
        formats={"include": ["CSV"]},
        place_choices={
            "Town": {
                "topic": "Rivers",
                "areas": ["county:10002", "county:10004"],
            }
        },
    )
    session.retrieval_text = RetrievalText(
        query="Rivers", search_words="streams"
    )
    session.version = 2
    session.message = "Rivers"
    session.has_previous_results = True
    session.previous_dataset_ids = ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",)
    for page in (
        {"query": "More?"},
        {
            "edit": {
                "op": "remove",
                "id": sessions.condition_ids(session)["formats_include"],
            }
        },
        {"edit": {"op": "repeat"}},
        {
            "edit": {
                "op": "add",
                "value": {
                    "group": "place_choice",
                    "name": "Town",
                    "code": "10002",
                },
            }
        },
        {"edit": {"op": "restore", "version": 1}},
    ):
        yield upstream_turn(
            user_turn({**page, "version": 2}), session, sessions, context
        )
    yield OverviewRequest(
        query="Rain",
        locale="en",
        catalog_manifest_sha256="b" * 64,
        dataset_ids=list(session.previous_dataset_ids),
        confirmed_sources=[1],
        place="near:65000100",
    )


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
@pytest.mark.parametrize(
    "outgoing",
    tuple(_requests()),
    ids=(
        "first",
        "follow-up",
        "remove",
        "repeat",
        "place",
        "restore",
        "overview",
    ),
)
def test_requests_reach_the_frozen_reader(outgoing, version):
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": version}
    with (
        patch.object(upstream, "_version", AsyncMock(return_value=info)),
        patch.object(upstream, "_post", AsyncMock()) as post,
    ):
        original = outgoing.model_dump()
        send = (
            upstream.overview
            if isinstance(outgoing, OverviewRequest)
            else upstream.turn
        )
        asyncio.run(send(original))
        data = json.loads(json.dumps(post.await_args.args[1]))
        _validate(version, type(outgoing).__name__, data)
        assert original == outgoing.model_dump()
        if version == CONVERSATION_CONTRACT_VERSION:
            assert data == original
        if (
            version < PLACE_CHOICES_VERSION
            and original.get("edit", {}).get("value", {}).get("group")
            == "place_choice"
        ):
            assert data["edit"] == {"op": "repeat"}
            assert data["state"]["place"] == "county:10002"
            assert data["state"]["place_source"] == "text"
            assert data["state"]["topic"] == "Rivers"
        if (
            version == OLDEST_VERSION
            and original.get("edit", {}).get("op") == "restore"
        ):
            assert data["state"]["topic"] == "Rain"
            assert data["retrieval_text"]["query"] == "Rain"
