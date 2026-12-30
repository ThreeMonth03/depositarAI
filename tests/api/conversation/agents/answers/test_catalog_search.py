"""Check the catalog search tool and the results visible to the agent."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from depositarai.api.conversation.agents.catalog_search import CatalogSearch
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.extension import List
from depositarai.extension import ToolError as KnownError
from tests.api.conversation.fixtures.agents import DONE, Site


@pytest.mark.parametrize(
    "status, error, reason",
    [
        (
            "unavailable",
            BackendFailure,
            "the search doesn't work at the moment",
        ),
        ("ok", KnownError, "the catalog has nothing on this subject"),
    ],
)
def test_the_agent_distinguishes_failure_from_no_matches(
    status, error, reason
):
    found = {"status": status, "cards": [], "relevant_count": 0}
    search = AsyncMock(return_value=found)
    turn = Mock(retrieval=Mock(search=search), deadline=42)
    with pytest.raises(error, match=reason):
        query = CatalogSearch.Input(query="ponds")
        asyncio.run(CatalogSearch().search(query, turn, deadline=42))


@pytest.mark.parametrize(
    ("status", "calls", "failures"),
    [
        ("unavailable", 2, ["failed", "failed", "withdrawn"]),
        ("ok", 3, ["no_result"] * 3),
    ],
)
def test_catalog_search_withdrawal_in_a_batch(status, calls, failures):
    uses = [
        {"tool": "catalog_search", "input": {"query": query}}
        for query in ("ponds", "rivers", "lakes")
    ]
    site = Site({"uses": uses}, DONE)
    found = {"status": status, "cards": [], "relevant_count": 0}
    with patch.object(RetrievalEngine, "search", return_value=found) as search:
        assert site.ask().answer
    assert search.call_count == calls
    assert [step["failure"] for step in site.last_steps()] == failures


def test_catalog_search_checks_its_input_before_searching():
    call = {"tool": "catalog_search", "input": {"query": ""}}
    site = Site({"uses": [call]}, DONE)
    with patch.object(RetrievalEngine, "search") as search:
        assert site.ask().answer
    search.assert_not_called()
    assert site.last_steps()[0]["failure"] == "wrong_input"


def test_an_agent_can_search_the_catalog():
    call = {"tool": "catalog_search", "input": {"query": "ponds"}}
    site = Site({"uses": [call]}, DONE)
    [shown] = site.ask().answer.displays
    assert isinstance(shown, List)
    assert shown.items[0].url.startswith("https://")


def test_the_tool_sees_only_relevant_cards_within_the_turn():
    card = {"title": "P", "snippet": "x" * 400, "url": "https://example.org"}
    found = {"status": "ok", "cards": [card, card], "relevant_count": 1}
    search = AsyncMock(return_value=found)
    query = CatalogSearch.Input(query="ponds")
    for end_of_turn, end_of_tool in ((42, 50), (50, 42)):
        turn = Mock(retrieval=Mock(search=search), deadline=end_of_turn)
        result = asyncio.run(
            CatalogSearch().search(query, turn, deadline=end_of_tool)
        )
        assert search.call_args.kwargs["request_deadline"] == 42
    assert [item.note for item in result.items] == [card["snippet"]]
    assert search.call_args.args[0].top_k == 5
