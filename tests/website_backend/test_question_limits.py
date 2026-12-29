"""Check the same question limits at the website and the API."""

import json
from pathlib import Path

import pytest
from pydantic_core import ValidationError

from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.website_backend.user_turn import UserTurn, user_turn

QUESTIONS = Path(__file__).parents[2] / "web/tests/question-texts.json"


@pytest.mark.parametrize(
    ("part", "count", "suffix", "status"),
    json.loads(QUESTIONS.read_text("utf-8")),
)
def test_question_limits(part: str, count: int, suffix: str, status: str):
    raw = part * count + suffix
    if status == "ready":
        turn = user_turn({"version": 0, "query": raw})
        assert isinstance(turn, UserTurn)
        assert turn.query == TurnRequest(query=raw).query
        assert TurnRequest(query=turn.query).query == turn.query
    else:
        with pytest.raises(ValidationError):
            user_turn({"version": 0, "query": raw})
        with pytest.raises(ValidationError):
            TurnRequest(query=raw)
