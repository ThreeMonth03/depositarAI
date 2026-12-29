"""Check the eligibility of offers and the identity of recovered replies."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.session_status import session_status
from depositarai.website_backend.sessions import SavedReply, Session
from depositarai.website_backend.trace import SearchTrace
from tests.support.web_support import SETTINGS
from tests.website_backend.search_replies import (
    full_search_reply,
    recovery_request,
)

from .fixtures import _replies


@pytest.mark.parametrize("eligible", [True, False, None])
def test_recovery_checks_only_offers_with_examples(eligible):
    result = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    saved = SavedReply(
        revision=result.revision,
        result=result.model_dump(),
        context_used={"reference_date": "2026-01-01", "timezone": "UTC"},
    )
    offers = saved.result["search"]["filter_suggestions"]
    offers.append({"group": "time", "count": 1})
    example = offers[0]["example"]
    if eligible is None:
        example.pop("dataset_id")
    request = recovery_request()
    session = Session(1, version=1)
    store = SimpleNamespace(
        reconcile=AsyncMock(return_value=(session, "committed", saved))
    )
    trace = SearchTrace(SETTINGS, AsyncMock())
    upstream = SimpleNamespace(eligible=AsyncMock(return_value=eligible))
    response = asyncio.run(session_status(request, store, trace, upstream))
    if eligible is None:
        upstream.eligible.assert_not_called()
    else:
        upstream.eligible.assert_awaited_once_with([example["dataset_id"]])
    public = browser_turn(response.data, SETTINGS.key_file, current=True)
    shown = public["result"]["search"]["filter_suggestions"]
    if eligible:
        assert len(shown) == 2
        assert "dataset_id" not in shown[0]["example"]
        assert shown[0]["example"]["title"] == "Rain"
    else:
        assert shown == [offers[1]]
    assert len(offers) == 2


def test_recovery_cannot_return_a_different_saved_reply():
    saved = SavedReply(
        revision="a", result=full_search_reply().model_dump(), context_used={}
    )
    other = saved.model_copy(update={"revision": "b"})
    session = Session(1, version=1)
    store = SimpleNamespace(
        reconcile=AsyncMock(
            side_effect=[
                (session, "committed", saved),
                (session, "committed", other),
            ]
        )
    )
    request = recovery_request()
    upstream = SimpleNamespace(eligible=AsyncMock(return_value=True))
    response = asyncio.run(
        session_status(request, store, SearchTrace(SETTINGS, None), upstream)
    )
    assert response.data == {"status": "committed", "version": 1}
