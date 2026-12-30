"""Check how filter offers and alternatives reach older readers."""

from unittest.mock import patch

import pytest
from pydantic_core import ValidationError

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.http_server.views import JSONRenderer
from depositarai.transport.version import (
    ALTERNATIVES_VERSION,
    REMOVAL_OFFERS_VERSION,
    SUPPORTED_CONTRACTS,
)

from .fixtures import _page, _replies, _sent, _validate


@pytest.mark.parametrize("group,count", [("formats_include", 21), ("all", 7)])
@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_empty_search_offers_reach_contract_38_and_later(
    version, group, count
):
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    offer = {"group": group, "count": count}
    data = reply.model_dump()
    data["search"]["filter_suggestions"] = [offer]
    reply = TurnResponse.model_validate(data)
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    assert sent["search"].get("filter_suggestions") == (
        [offer] if version >= REMOVAL_OFFERS_VERSION else None
    )


def _with_alternatives():
    return next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and item.search.alternatives
    )


@pytest.mark.parametrize("count", (1, 21))
@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_removal_offers_keep_examples_and_large_counts(count, version):
    data = _with_alternatives().model_dump()
    search = data["search"]
    (offer,) = search["filter_suggestions"]
    card = search["cards"][0]
    offer["example"] = {
        key: card[key]
        for key in (
            "dataset_id",
            "title",
            "url",
            "resource_formats",
            "temporal_coverage",
            "licence",
        )
    }
    with pytest.raises(ValidationError, match="invalid filter suggestions"):
        TurnResponse.model_validate(data)
    offer["example"]["dataset_id"] = "00000000-0000-4000-8000-000000000001"
    offer["count"] = count
    reply = TurnResponse.model_validate(data)
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    if version >= REMOVAL_OFFERS_VERSION:
        assert sent["search"]["filter_suggestions"] == [offer]


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_alternatives_reach_only_readers_that_know_them(version):
    reply = _with_alternatives()
    search = _sent(reply, version)["search"]
    assert search.get("alternatives") == (
        reply.search.alternatives if version >= ALTERNATIVES_VERSION else None
    )


@pytest.mark.parametrize("current", (False, True), ids=("older", "current"))
def test_alternatives_on_the_browser_page(current):
    reply = _with_alternatives()
    data = reply.model_dump()
    shown = _page(data, current=current)["search"]
    assert shown.get("alternatives") == (
        reply.search.alternatives if current else None
    )
    assert shown["facets"] == data["search"]["facets"]


def test_tight_reply_keeps_cards_and_selected_labels_before_alternatives():
    reply = _with_alternatives()
    full = _sent(reply, ALTERNATIVES_VERSION)
    del full["search"]["alternatives"]
    with patch(
        "depositarai.api.conversation.reply_size.turn_response_budget",
        return_value=len(JSONRenderer().render(full)),
    ):
        assert _sent(reply, ALTERNATIVES_VERSION) == full


def test_a_short_reply_keeps_the_selected_facet_without_alternatives():
    reply = _with_alternatives()
    full = _sent(reply, ALTERNATIVES_VERSION)
    del full["search"]["alternatives"]
    with patch(
        "depositarai.api.conversation.reply_size.turn_response_budget",
        return_value=len(JSONRenderer().render(full)) - 1,
    ):
        sent = _sent(reply, ALTERNATIVES_VERSION)
    assert sent["search"]["facets"] == {
        "file_access": [{"selected": 0, "count": 1}]
    }
    assert "alternatives" not in sent["search"]


def test_alternatives_alone_must_fit_the_reply():
    data = _with_alternatives().model_dump()
    data["search"]["facets"] = {}
    reply = TurnResponse.model_validate(data)
    with patch(
        "depositarai.api.conversation.reply_size.turn_response_budget",
        return_value=1,
    ):
        assert (
            "alternatives" not in _sent(reply, ALTERNATIVES_VERSION)["search"]
        )


def test_a_reply_at_the_limit_keeps_its_alternatives():
    reply = _with_alternatives()
    full = _sent(reply, ALTERNATIVES_VERSION)
    with patch(
        "depositarai.api.conversation.reply_size.turn_response_budget",
        return_value=len(JSONRenderer().render(full)),
    ):
        assert _sent(reply, ALTERNATIVES_VERSION) == full


def test_selected_facets_alone_must_fit_the_reply():
    data = _with_alternatives().model_dump()
    del data["search"]["alternatives"]
    reply = TurnResponse.model_validate(data)
    full = _sent(reply, ALTERNATIVES_VERSION)
    with patch(
        "depositarai.api.conversation.reply_size.turn_response_budget",
        return_value=len(JSONRenderer().render(full)) - 1,
    ):
        sent = _sent(reply, ALTERNATIVES_VERSION)
    assert sent["search"]["facets"] == {
        "file_access": [{"selected": 0, "count": 1}]
    }


def test_a_fifth_notice_cannot_enter_a_reply():
    data = _with_alternatives().model_dump()
    data["notices"] = ["Notice"] * 5
    with pytest.raises(ValidationError, match="notices"):
        TurnResponse.model_validate(data)


def test_three_cards_can_still_offer_a_filter_to_remove():
    data = _with_alternatives().model_dump()
    search = data["search"]
    card = search["cards"][0]
    for rank in (2, 3):
        identifier = f"00000000-0000-4000-8000-{rank:012d}"
        search["cards"].append(
            {**card, "rank": rank, "dataset_id": identifier}
        )
    search["candidate_count"] = 3
    reply = TurnResponse.model_validate(data)
    assert reply.search.filter_suggestions


@pytest.mark.parametrize(
    "labels", [["available"], ["on_request", "on_request"], [" "], ["x"] * 32]
)
def test_invalid_alternatives_cannot_replace_counted_choices(labels):
    data = _with_alternatives().model_dump()
    data["search"]["alternatives"]["file_access"] = labels
    with pytest.raises(ValidationError):
        TurnResponse.model_validate(data)


@pytest.mark.parametrize("current", (False, True), ids=("older", "current"))
def test_only_pages_with_removal_offers_show_four_suggestions(current):
    result = next(
        item.model_dump()
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    search = result["search"]
    search["filter_suggestions"] = [
        {"group": group, "count": count}
        for group, count in zip(
            ("formats_include", "time", "place", "language_include"),
            (21, 4, 3, 2),
            strict=True,
        )
    ]
    for conditions in (
        result["state"],
        search["parsed_conditions"],
        search["applied_conditions"],
    ):
        conditions.update(place="county:10002", language={"include": ["eng"]})
    reply = TurnResponse.model_validate(result)
    shown = _page(reply.model_dump(), current=current)["search"]
    assert shown.get("filter_suggestions") == (
        search["filter_suggestions"] if current else None
    )
