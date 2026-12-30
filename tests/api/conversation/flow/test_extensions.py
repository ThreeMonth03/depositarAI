"""Check how operator steps replace the judge and other pieces."""

import asyncio
import shutil
import sys
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.commit import PlannedSearch
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.message import (
    Judged,
    MessageReading,
    rejected,
)
from depositarai.api.conversation.planning import PlannerDecision
from depositarai.api.conversation.turn.reply import Reply
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)
from tests.api.conversation.fixtures.agents import SETTINGS, Site
from tests.api.conversation.fixtures.overview import (
    GenerateCase,
    OverviewHTTPCase,
)
from tests.api.conversation.fixtures.withdrawal import WithdrawalCase
from tests.support.dataset_fixtures import IDS, ConversationFixture, in_memory
from tests.support.site_flow import route

from .fixtures import SITE_FLOW, rows


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    shutil.copy(SITE_FLOW / "site_steps.py", tmp_path)
    plan = rows()
    plan[1]["next"]["read"] = "review"
    plan[2]["class"] = "site_steps.Decide"
    plan[2]["next"] = {"judged": "agents"}
    plan.insert(
        2,
        {
            "id": "review",
            "class": "site_steps.Review",
            "next": {"reviewed": "judge"},
        },
    )
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    yield extensions_from_environment()
    sys.modules.pop("site_steps", None)


def test_a_full_line_uses_the_site_judge_and_the_site_plain_step(operator):
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend, extensions=operator)

    async def ask():
        async with engine.slots.claim("a"):
            return await engine.turn(TurnRequest(query="氣候"), "test", "a")

    reply = asyncio.run(ask())
    assert reply.status == "degraded"
    assert reply._log_codes == {
        "second_opinion": "data",
        "cause": "client already admitted",
    }
    assert [op for op, *_ in backend.calls] == ["retrieve"]
    assert not backend.opinion_calls


def test_operator_file_inserts_and_replaces_pieces(operator, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend, extensions=operator)
    result = route(engine, "氣候資料")
    result.check(("read", "read"), ("review", "reviewed"), ("judge", "judged"))
    assert result.reply.status == "ok"
    assert not backend.opinion_calls
    assert [call[0] for call in backend.calls] == [
        "conversation_plan",
        "conversation_translate",
        "retrieve",
    ]


@pytest.mark.parametrize(
    ("case", "method"),
    [
        pytest.param(
            WithdrawalCase,
            "check_withdrawn_datasets",
            id="WithdrawalTests-"
            "test_withdrawn_datasets_never_reach_cards_or_condition_checks",
        ),
        pytest.param(
            OverviewHTTPCase,
            "check_api_checks_eligibility_after_the_backend_returns",
            id="OverviewHTTPTests-test_api_checks_eligibility_after_the_backend_returns",
        ),
        pytest.param(
            GenerateCase,
            "check_worker_checks_the_selected_sources_before_replying",
            id="GenerateTests-test_worker_checks_the_selected_sources_before_replying",
        ),
    ],
)
def test_operator_flow_keeps_evidence_checks(operator, case, method):
    test = case(method)
    try:
        test.debug()
    finally:
        # debug() skips cleanups if the HTTP fixture fails to start.
        test.doCleanups()


@pytest.mark.parametrize("name", [row["id"] for row in rows()[1:]])
def test_each_piece_can_be_replaced(name, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    step = engine.extensions.steps[name]
    request = TurnRequest(query="氣候")
    if name == "edit":
        request = ConditionEditRequest.model_validate(
            {
                "edit": {"op": "restore", "state": {"topic": "氣候"}},
                "state": {"topic": "水質"},
            }
        )
    if name == "agents":
        engine.extensions = Site({"answer": "Open"}, agent="search").extensions
        step = engine.extensions.steps[name]
    if name == "count":
        backend.plan = {"kind": "count", "topic": "氣候"}
    if name == "answer":
        backend.plan = {"kind": "record_question", "record": 1}
        request = TurnRequest(
            query="Who made it?",
            state=SearchState(topic="氣候"),
            previous_dataset_ids=IDS[:1],
        )
        record = ShownRecord(rank=1, title="Data", dataset_id=IDS[0])
        monkeypatch.setattr(
            "depositarai.api.conversation.catalog_records.shown_records",
            lambda *_: [record],
        )
    if name == "plain":
        backend.fail = "conversation_plan"

    seen = []

    async def run(self, turn, value):
        seen.append(value)
        return await _substitute(name, turn, value)

    replacement = type(
        "Replacement",
        (Piece,),
        {
            "Input": step.piece.Input,
            "Output": step.piece.Output,
            "run": run,
        },
    )
    engine.extensions.steps[name] = step._replace(piece=replacement())
    reply = asyncio.run(engine.turn(request, "test"))
    assert len(seen) == 1
    assert reply.status == "ok"
    if name in {"answer", "count", "plain", "search"}:
        assert reply.message == "Open"
    else:
        assert reply.state.topic == "氣候"


async def _substitute(name, turn, value):
    request = turn.request
    if name == "read":
        return "read", MessageReading(value.state, (), False)
    if name == "judge":
        turn.verdicts["second_opinion"] = "data"
        return "judged", Judged(value, KINDS)
    if name == "agents":
        return "search", value
    if name == "plan":
        return "planned", PlannerDecision(value, Reply("new_search", "氣候"))
    if name == "count":
        return "answered", turn.response("ok", "Open", reason="catalog_count")
    if name in {"apply", "edit"}:
        plan = executed_plan(
            request.state, SearchState(topic="氣候"), "new_search"
        )
        return ("edited" if name == "edit" else "committed"), PlannedSearch(
            plan, request.state
        )
    port = "answered" if name == "answer" else "reply"
    return port, turn.answer("Open", agent="hours", zh="營業時間", en="Hours")


@pytest.mark.parametrize("opinion", ["distress", "nothing"])
def test_replaced_judge_supplies_evidence_for_agents_and_privacy(opinion):
    site = Site()
    if opinion != "distress":
        site.replies.append({"answer": "Open"})
    step = site.extensions.steps["judge"]

    class Judge(Piece):
        Input = MessageReading
        Output: ClassVar = {"agents": Judged, "refused": TurnResponse}

        async def run(self, turn, value):
            turn.verdicts["second_opinion"] = opinion
            if opinion == "distress":
                return "refused", rejected(turn, opinion)
            return "agents", Judged(value, KINDS)

    site.extensions.steps["judge"] = step._replace(piece=Judge())
    reply = site.ask()
    assert reply._log_codes == {"second_opinion": opinion}
    if opinion == "distress":
        assert reply.reason == "distress"
        assert reply.log_without_question
        assert not site.calls
    else:
        assert reply.message == "Open"
        assert not reply.log_without_question


def test_file_question_in_distress_gets_only_help(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    backend.opinion = {"asks_for": "distress"}
    engine = ConversationEngine(SETTINGS, backend)
    request = TurnRequest(
        query="這份資料有哪些欄位？", state={"topic": "潮位"}
    )
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.reason == "distress"
    assert reply.followup_notice is None
    assert not reply.notices


@pytest.mark.parametrize("reason", ["unsafe", "distress", "off_topic"])
def test_judge_before_a_site_answer(reason):
    site = Site()
    site.scope = {
        "decision": "unsafe" if reason == "unsafe" else "out_of_scope"
    }
    if reason == "distress":
        site.opinion = {"asks_for": "distress"}

    class Hours(Piece):
        Input = Judged
        Output: ClassVar = {"reply": TurnResponse}

        async def run(self, turn, value):
            return "reply", turn.answer(
                "Open", agent="hours", zh="營業時間", en="Hours"
            )

    steps = site.extensions.steps
    steps["judge"].targets["agents"] = "hours"
    steps["hours"] = steps["agents"]._replace(
        piece=Hours(), targets={"reply": "end"}
    )
    reply = site.ask()
    if reason == "off_topic":
        assert reply.message == "Open"
    else:
        assert reply.reason == reason
        assert reply.log_without_question == (reason == "distress")
