"""Check the signatures, settings and answers of individual steps."""

import asyncio
import sys
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    DEFAULT,
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import ConversationFixture

from .fixtures import rows


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("pass", "method run"),
        ("def run(self, turn, value): pass", "async def run"),
        ("async def run(self, turn): pass", "check the arguments"),
        (
            "async def run(self, turn, value, EXAMPLE_PRIVATE_TEXT): pass",
            "check the arguments",
        ),
        (
            "async def run(self, turn, value): pass\n"
            "    possible_model = ('summary',)",
            "possible_models",
        ),
        (
            "async def run(self, turn, value): pass\n"
            "    possible_models = ('EXAMPLE_PRIVATE_TEXT',)",
            "possible_models",
        ),
        (
            "async def run(self, turn, value): pass\n"
            "    possible_models = (42,)",
            "possible_models",
        ),
        (
            "async def run(self, turn, value): pass\n"
            "    def __init__(self):\n"
            "        raise RuntimeError('EXAMPLE_PRIVATE_TEXT')",
            "constructor failed",
        ),
    ],
)
def test_invalid_methods_fail_at_start(tmp_path, monkeypatch, code, error):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv(VARIABLE, str(tmp_path / "extensions.json"))
    (tmp_path / "extensions.json").write_text("{}")
    (tmp_path / "bad_step.py").write_text(
        "from depositarai.api.conversation.flow import Piece\n"
        "class Bad(Piece):\n    Input = str\n    Output = {'out': str}\n    "
        + code
    )
    plan = rows()
    plan[2]["class"] = "bad_step.Bad"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    try:
        with pytest.raises(
            SettingsError, match=f"flow.yaml.*row 3.*{error}"
        ) as caught:
            extensions_from_environment()
        assert "EXAMPLE_PRIVATE_TEXT" not in str(caught.value)
        assert "bad_step" not in str(caught.value)
        assert "Bad" not in str(caught.value)
    finally:
        sys.modules.pop("bad_step", None)


@pytest.mark.parametrize("name", ["class", "judged"])
def test_duplicate_keys_fail_at_start(tmp_path, monkeypatch, name):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    line = (
        "    class: missing.Bad"
        if name == "class"
        else "      judged: nowhere"
    )
    source = DEFAULT.read_text().replace(
        "      judged: plan", line + "\n      judged: plan"
    )
    if name == "class":
        source = DEFAULT.read_text().replace(
            "- id: judge", "- id: judge\n" + line
        )
    (tmp_path / "flow.yaml").write_text(source)
    key = "class" if name == "class" else "next"
    with pytest.raises(
        SettingsError, match=f"flow.yaml.*row 3.*line .*{key} stands twice"
    ):
        extensions_from_environment()


@pytest.mark.parametrize(
    ("fields", "wrong"),
    [
        ({"text": ""}, "text"),
        ({"text": "x" * 2001}, "text"),
        ({"zh": ""}, "zh"),
        ({"en": None}, "en"),
        ({"agent": "?"}, "agent"),
    ],
)
def test_piece_answer_checks_arguments_immediately(fields, wrong):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Hours(Piece):
        Input = step.piece.Input
        Output: ClassVar = {"reply": TurnResponse}

        async def run(self, turn, value):
            given = {
                "text": "Open",
                "agent": "hours",
                "zh": "營業時間",
                "en": "Hours",
            }
            with pytest.raises(ValueError, match=wrong):
                turn.answer(**(given | fields))
            return "reply", turn.answer(**given)

    engine.extensions.steps["read"] = step._replace(
        piece=Hours(), targets={"reply": "end"}
    )
    reply = asyncio.run(engine.turn(TurnRequest(query="Hours?"), "test"))
    assert reply.message == "Open"
