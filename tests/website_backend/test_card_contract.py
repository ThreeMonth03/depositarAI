"""Check which card fields reach an older website."""

import pytest

from depositarai.api.conversation.wire.turn_replies import TurnResponse

from .search_replies import full_search_reply
from .test_private_contract import _sent, _validate


@pytest.mark.parametrize("presentation", [None, {"filename_years": [2020]}])
def test_older_readers_accept_cards_without_file_names(presentation):
    data = full_search_reply().model_dump()
    data["search"]["cards"][0]["presentation"] = presentation
    sent = _sent(TurnResponse.model_validate(data), 39)
    _validate(39, "TurnResponse", sent)
    assert sent["search"]["cards"][0].get("presentation") == presentation
