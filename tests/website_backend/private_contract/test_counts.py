"""Check count replies, saved searches and replay across versions."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pydantic_core import ValidationError

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.transport.version import (
    CONVERSATION_CONTRACT_VERSION,
    COUNT_SELECTION_VERSION,
    SUPPORTED_CONTRACTS,
    TURN_LOCALE_VERSION,
)
from depositarai.website_backend.sessions import Session, SessionError
from depositarai.website_backend.turn import _project_result, _settle
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.web_support import SETTINGS

from .fixtures import _replies, _sent, _validate


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
@pytest.mark.parametrize("status", ("ok", "clarification_required"))
def test_count_reply_fields_follow_the_website_contract(status, version):
    before_locale = version < TURN_LOCALE_VERSION
    counts = [
        reply
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.reason == "catalog_count"
    ]
    reply = next(item for item in counts if item.status == status)
    data = _sent(reply, version)
    assert data["message"] == reply.message
    assert ("count_selection" in data) == (
        reply.status == "ok" and version >= COUNT_SELECTION_VERSION
    )
    if version == 39 and reply.status == "ok":
        _validate(version, "TurnResponse", data)
        assert (
            not {"kind", "translation_failed", "added_fields"}
            & data["count_selection"].keys()
        )
    known = "catalog_metadata" if reply.status == "ok" else "missing_topic"
    assert data["reason"] == (known if before_locale else reply.reason)


@pytest.mark.parametrize(
    "version", range(TURN_LOCALE_VERSION, CONVERSATION_CONTRACT_VERSION + 1)
)
def test_count_list_button_requires_count_selection(version):
    """The page offers its button only for a count_version."""
    count = next(
        reply
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    received = TurnResponse.model_validate(_sent(count, version))
    session = Session(1)
    _settle(session, received, TurnRequest(query="How many datasets?"))
    page = _project_result(session, received)
    assert page["catalog_count"] is True
    assert "count_selection" not in page
    if version >= COUNT_SELECTION_VERSION:
        assert page["count_version"] == session.version
        return
    assert "count_version" not in page
    with pytest.raises(SessionError):
        session.saved_search(session.version)


@pytest.mark.parametrize("operation", ("previous-count", "repeat"))
def test_previous_count_and_restore_reach_the_previous_release(operation):
    upstream = Upstream(SETTINGS)
    count = next(
        reply.count_selection
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    if operation == "previous-count":
        request = TurnRequest(
            query="How many of them?",
            state=count.scope,
            previous_count=count,
        )
    else:
        request = ConditionEditRequest(
            state=count.scope, edit={"op": "repeat"}, count_selection=count
        )
    with patch.object(upstream, "_contract", AsyncMock(return_value=39)):
        payload = request.model_dump()
        old = asyncio.run(upstream._turn_payload(payload))
        _validate(39, type(request).__name__, old)
        assert payload == request.model_dump()
        assert "previous_count" not in old


@pytest.mark.parametrize("operation", ("repeat", "restore"))
def test_a_count_cannot_open_under_different_filters(operation):
    count = CountSelection(
        scope=SearchState(topic="Rain", formats={"include": ["PDF"]}),
        forms=["Rain"],
        reference=False,
        quoted=[],
        basis="Rain, PDF",
        lang=1,
    )
    state = SearchState(topic="Rain")
    edit = {"op": operation}
    if operation == "restore":
        edit["state"] = state
    with pytest.raises(ValidationError, match="needs its saved search"):
        ConditionEditRequest(state=state, edit=edit, count_selection=count)


def test_api_without_count_selection_rejects_count_replay():
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": COUNT_SELECTION_VERSION - 1}
    count = next(
        reply.count_selection
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    request = ConditionEditRequest(
        state=count.scope, edit={"op": "repeat"}, count_selection=count
    )
    with (
        patch.object(upstream, "_version", AsyncMock(return_value=info)),
        patch.object(upstream, "_post", AsyncMock()) as post,
        pytest.raises(UpstreamError) as error,
    ):
        asyncio.run(upstream.turn(request.model_dump()))
    assert error.value.status == 422
    post.assert_not_awaited()
