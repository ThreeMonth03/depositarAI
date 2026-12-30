"""Check which card details and search words each client can read."""

import pytest

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.transport.version import (
    OLDEST_VERSION,
    RESULT_NOTE_VERSION,
    SUPPORTED_CONTRACTS,
)
from tests.website_backend.search_replies import full_search_reply

from .fixtures import _page, _replies, _sent, _validate


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_result_note_reaches_only_readers_that_know_it(version):
    note = "Two publishers"
    data = full_search_reply().model_dump()
    data["result_note"] = note
    reply = TurnResponse.model_validate(data)
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    if version < RESULT_NOTE_VERSION:
        assert "result_note" not in sent
    else:
        assert sent["result_note"] == note
        assert _page(sent)["result_note"] == note


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_search_words_require_contract_38_or_later(version):
    data = full_search_reply().model_dump()
    words = {
        "your_words": "Rain",
        "translation": "雨",
        "also_looked_for": [],
        "preferred_place": [],
        "translation_unavailable": False,
        "missing_phrases": [],
    }
    data["search_words"] = words
    reply = TurnResponse.model_validate(data)
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    assert sent.get("search_words") == (words if version >= 38 else None)
    page = _page(sent)
    assert page.get("search_words") == (words if version >= 38 else None)
    assert "retrieval_text" not in page
    assert "ranking_query" not in page


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_town_relation_reaches_only_readers_that_know_it(version):
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse) and item.search and item.search.cards
    )
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    card = sent["search"]["cards"][0]
    assert card.get("place_relation") == ("town" if version >= 38 else None)
    if "place_relation" not in card:
        return
    assert "place_relation" not in _page(sent)["search"]["cards"][0]
    assert (
        _page(sent, current=True)["search"]["cards"][0]["place_relation"]
        == "town"
    )


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_the_names_of_files_require_contract_40_or_later(version):
    reply = full_search_reply()
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    card = _page(sent, current=True)["search"]["cards"][0]
    shown = card["presentation"]
    if version < 36:
        assert shown["summary"]["text"] == "Water levels"
    assert shown.get("file_names") == (
        ["water.csv"] if version >= 40 else None
    )
    assert shown["filename_years"] == [2020]

    data = reply.model_dump()
    presentation = data["search"]["cards"][0]["presentation"]
    data["search"]["cards"][0]["presentation"] = {
        "file_names": presentation["file_names"]
    }
    only = type(reply).model_validate(data)
    assert "presentation" not in _sent(only, 39)["search"]["cards"][0]


@pytest.mark.parametrize("version", (39, 40))
def test_only_contract_40_and_the_current_page_receive_the_format_match(
    version,
):
    reply = full_search_reply()
    match = reply.model_dump()["search"]["cards"][0]["format_match"]
    sent = _sent(reply, version)
    _validate(version, "TurnResponse", sent)
    card = sent["search"]["cards"][0]
    assert card.get("format_match") == (match if version == 40 else None)
    if "format_match" not in card:
        return
    assert "format_match" not in _page(sent)["search"]["cards"][0]
    assert (
        _page(sent, current=True)["search"]["cards"][0]["format_match"]
        == match
    )


def test_card_status_ignores_unsupported_file_access():
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse) and item.state.file_access
    )
    card = reply.search.cards[0]
    card.condition_status = "unknown"
    card.condition_parts = {"file_access": "unknown"}
    old = _sent(reply, OLDEST_VERSION)["search"]["cards"][0]
    assert old["condition_status"] == "not_checked"
    assert old["condition_parts"] == {}
    card.condition_parts = {"formats": "match", "file_access": "unknown"}
    old = _sent(reply, OLDEST_VERSION)["search"]["cards"][0]
    assert old["condition_status"] == "match"
    assert old["condition_parts"] == {"formats": "match"}
