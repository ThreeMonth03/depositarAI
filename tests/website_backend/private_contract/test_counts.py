"""Check count replies, saved searches and replay across versions."""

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
from depositarai.transport.version import SUPPORTED_CONTRACTS
from depositarai.website_backend.sessions import Session
from depositarai.website_backend.turn import _project_result, _settle

from .fixtures import _replies, _sent


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
@pytest.mark.parametrize("status", ("ok", "clarification_required"))
def test_count_reply_fields_follow_the_website_contract(status, version):
    counts = [
        reply
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.reason == "catalog_count"
    ]
    reply = next(item for item in counts if item.status == status)
    data = _sent(reply, version)
    assert data["message"] == reply.message
    assert ("count_selection" in data) == (reply.status == "ok")
    assert data["reason"] == reply.reason


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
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
    assert page["count_version"] == session.version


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
