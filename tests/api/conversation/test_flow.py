"""Exercise the checked conversation graph and its operator file."""

import asyncio
import sys
from pathlib import Path

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import DEFAULT, load, prepare
from depositarai.api.conversation.show_flow import picture
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation import test_conversation_retrieval as retrieval
from tests.api.conversation import test_overview as overview
from tests.api.conversation.agents.test_answer import SETTINGS
from tests.support.dataset_fixtures import ConversationFixture


def rows():
    return yaml.safe_load(DEFAULT.read_bytes())


@pytest.mark.parametrize(
    ("name", "change", "error"),
    [
        ("check", {"class": "unknown.Check"}, "class"),
        ("check", {"model": "scope"}, "remove.*model"),
        ("check", {"next": {}}, "next"),
        ("check", {"next": {"checked": "agents", "other": "end"}}, "next"),
        ("read", {"next": {"read": "agents"}}, "Read"),
        ("read", {"next": {"read": "read"}}, "later"),
        ("read", {"next": {"read": "dispatch"}}, "later"),
        ("read", {"next": {"read": "end"}}, "TurnResponse"),
        (
            "dispatch",
            {"next": {"message": "read", "edit": "end"}},
            "TurnResponse",
        ),
    ],
)
def test_bad_edges_fail_before_a_turn(name, change, error):
    plan = rows()
    next(row for row in plan if row["id"] == name).update(change)
    with pytest.raises(ValueError, match=f"{name}.*{error}"):
        prepare(plan)


def test_every_step_must_be_reachable():
    plan = rows()
    plan.append({**plan[-1], "id": "unused"})
    with pytest.raises(ValueError, match="unused.*earlier"):
        prepare(plan)


def test_the_handbook_shows_the_running_flow(monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    for suffix in ("", ".zh-TW"):
        page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
        assert (
            page.split("```mermaid\n")[1].split("```")[0]
            == picture(load()) + "\n"
        )


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    (tmp_path / "site_steps.py").write_text("""
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.message import Checked, Read
from depositarai.api.conversation.turn.roles import KINDS

class Review(Piece):
    Input = Read
    Output = {"reviewed": Read}

    async def run(self, turn, value):
        turn.backend.reviewed = value
        return "reviewed", value

class Decide(Piece):
    Input = Read
    Output = {"checked": Checked}

    async def run(self, turn, value):
        assert value is turn.backend.reviewed
        return "checked", Checked(value, None, KINDS)
""")
    plan = rows()
    plan[1]["next"]["read"] = "review"
    plan[2]["class"] = "site_steps.Decide"
    plan.insert(
        2,
        {
            "id": "review",
            "class": "site_steps.Review",
            "next": {"reviewed": "check"},
        },
    )
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    return extensions_from_environment()


def test_operator_file_inserts_and_replaces_pieces(operator):
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend, extensions=operator)
    reply = asyncio.run(engine.turn(TurnRequest(query="氣候資料"), "test"))
    assert reply.status == "ok"
    assert not backend.opinion_calls
    assert [call[0] for call in backend.calls] == [
        "conversation_plan",
        "conversation_translate",
        "retrieve",
    ]


@pytest.mark.parametrize(
    ("case", "method"),
    [
        (
            retrieval.WithdrawalTests,
            "test_withdrawn_datasets_never_reach_cards_or_condition_checks",
        ),
        (
            overview.OverviewHTTPTests,
            "test_api_checks_eligibility_after_the_backend_returns",
        ),
        (
            overview.GenerateTests,
            "test_worker_checks_the_selected_sources_before_replying",
        ),
    ],
)
def test_operator_flow_keeps_evidence_checks(operator, case, method):
    case(method).debug()
