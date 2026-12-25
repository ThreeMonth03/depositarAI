"""Exercise the checked conversation graph and its operator file."""

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    DEFAULT,
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.commit import SearchToRun
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import Piece, prepare
from depositarai.api.conversation.message import Judged, Read
from depositarai.api.conversation.overview.ask import WriteDrafts
from depositarai.api.conversation.planning import Planned
from depositarai.api.conversation.show_flow import picture
from depositarai.api.conversation.turn.ask import Reply
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.agent_settings import SettingsError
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
from tests.api.conversation import test_conversation_retrieval as retrieval
from tests.api.conversation import test_overview as overview
from tests.api.conversation.agents.test_answer import SETTINGS, Site
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
)


def rows():
    return yaml.safe_load(DEFAULT.read_bytes())["message"]


@pytest.mark.parametrize(
    ("name", "change", "error"),
    [
        ("judge", {"class": "unknown.Check"}, "cannot import"),
        ("judge", {"model": "scope"}, "remove.*model"),
        ("judge", {"next": {}}, "next"),
        ("judge", {"next": {"judged": "agents", "other": "end"}}, "next"),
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
    site = extensions_from_environment()
    for suffix in ("", ".zh-TW"):
        page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
        assert (
            page.split("```mermaid\n")[1].split("```")[0]
            == picture(site.steps, site.summary) + "\n"
        )


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    (tmp_path / "site_steps.py").write_text("""
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.message import Judged, Read
from depositarai.api.conversation.turn.roles import KINDS

class Review(Piece):
    Input = Read
    Output = {"reviewed": Read}

    async def run(self, turn, value):
        turn.backend.reviewed = value
        return "reviewed", value

class Decide(Piece):
    Input = Read
    Output = {"judged": Judged}

    async def run(self, turn, value):
        assert value is turn.backend.reviewed
        return "judged", Judged(value, None, KINDS, {"second_opinion": "data"})
""")
    plan = rows()
    plan[1]["next"]["read"] = "review"
    plan[2]["class"] = "site_steps.Decide"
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


@pytest.mark.parametrize("name", [row["id"] for row in rows()])
def test_each_piece_can_be_replaced(name, monkeypatch):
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
    if name == "answer":
        backend.plan = {"kind": "record_question", "record": 1}
        request = TurnRequest(
            query="Who made it?",
            state=SearchState(topic="氣候"),
            previous_dataset_ids=IDS[:1],
        )
        record = ShownRecord(rank=1, title="Data", dataset_id=IDS[0])
        monkeypatch.setattr(
            "depositarai.api.conversation.catalog_answers.shown_records",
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
    if name in {"answer", "plain", "search"}:
        assert reply.message == "Open"
    else:
        assert reply.state.topic == "氣候"


async def _substitute(name, turn, value):
    request = turn.request
    if name == "dispatch":
        return "message", value
    if name == "read":
        return "read", Read(value.state, (), False)
    if name == "judge":
        return "judged", Judged(value, None, KINDS, {"second_opinion": "data"})
    if name == "agents":
        return "search", value
    if name == "plan":
        return "planned", Planned(value, Reply("new_search", "氣候"))
    if name in {"apply", "edit"}:
        plan = executed_plan(
            request.state, SearchState(topic="氣候"), "new_search"
        )
        return ("edited" if name == "edit" else "committed"), SearchToRun(
            plan, request.state
        )
    port = "answered" if name == "answer" else "reply"
    return port, turn.answer("Open", agent="hours", zh="營業時間", en="Hours")


@pytest.mark.parametrize("opinion", ["distress", "nothing"])
def test_replaced_judge_supplies_evidence_for_agents_and_privacy(opinion):
    site = Site({"answer": "Open"})
    step = site.extensions.steps["judge"]

    class Judge(Piece):
        Input = Read
        Output: ClassVar = {"judged": Judged}

        async def run(self, turn, value):
            verdicts = {"second_opinion": opinion}
            if opinion == "distress":
                return "judged", Judged(value, opinion, (), verdicts)
            return "judged", Judged(value, None, KINDS, verdicts)

    site.extensions.steps["judge"] = step._replace(piece=Judge())
    reply = site.ask()
    assert reply._verdicts == {"second_opinion": opinion}
    if opinion == "distress":
        assert reply.reason == "distress"
        assert reply.log_without_question
        assert not site.calls
    else:
        assert reply.message == "Open"
        assert not reply.log_without_question


def test_search_words_do_not_change_the_topic_or_plan():
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    step = engine.extensions.steps["apply"]

    class Synonyms(Piece):
        Input = SearchToRun
        Output: ClassVar = {"expanded": SearchToRun}

        async def run(self, turn, value):
            return "expanded", replace(value, search_words="氣象")

    engine.extensions.steps["apply"] = step._replace(
        targets={**step.targets, "committed": "synonyms"}
    )
    engine.extensions.steps["synonyms"] = step._replace(
        piece=Synonyms(), targets={"expanded": "search"}
    )
    request = TurnRequest(query="氣候")
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.state.topic == "氣候"
    assert reply.plan.apply(request.state) == reply.state
    assert reply.retrieval_text.query == "氣候 氣象"
    assert (
        next(payload for op, payload, _ in backend.calls if op == "retrieve")[
            "query"
        ]
        == "氣候 氣象"
    )


def test_picture_and_judge_use_the_same_setting(monkeypatch):
    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    assert "scope" not in picture(
        engine.extensions.steps, engine.extensions.summary
    )
    asyncio.run(engine.turn(TurnRequest(query="氣候"), "test"))
    assert not any(op == "scope" for op, *_ in backend.calls)


@pytest.mark.parametrize(
    ("returned", "expected"),
    [
        (("private words", None), "expected one of"),
        (("read", "private words"), "read requires Read"),
        (None, "return (outcome, value)"),
    ],
)
def test_failed_step_logs_only_the_contract(caplog, returned, expected):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Broken(Piece):
        Input = TurnRequest
        Output: ClassVar = {"read": Read}

        async def run(self, turn, value):
            return returned

    engine.extensions.steps["read"] = step._replace(piece=Broken())
    reply = asyncio.run(
        engine.turn(TurnRequest(query="private words"), "test")
    )
    assert reply.status == "unavailable"
    assert "conversation_failed" in caplog.text
    assert "step=read" in caplog.text
    assert expected in caplog.text
    assert "private words" not in caplog.text


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("pass", "method run"),
        ("def run(self, turn, value): pass", "async def run"),
        ("async def run(self, turn): pass", "take"),
        (
            "async def run(self, turn, value): pass\n"
            "    possible_models = (42,)",
            "possible_models",
        ),
        (
            "async def run(self, turn, value): pass\n"
            "    def __init__(self): raise RuntimeError()",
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
        with pytest.raises(SettingsError, match=f"flow.yaml.*judge.*{error}"):
            extensions_from_environment()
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
        "      judged: agents", line + "\n      judged: agents"
    )
    if name == "class":
        source = DEFAULT.read_text().replace(
            "- id: judge", "- id: judge\n" + line
        )
    (tmp_path / "flow.yaml").write_text(source)
    with pytest.raises(
        SettingsError, match=f"flow.yaml.*judge.*line .*{name} stands twice"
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
    step = engine.extensions.steps["dispatch"]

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

    engine.extensions.steps["dispatch"] = step._replace(
        piece=Hours(), targets={"reply": "end"}
    )
    reply = asyncio.run(engine.turn(TurnRequest(query="Hours?"), "test"))
    assert reply.message == "Open"


def test_read_uses_the_message_it_receives():
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["dispatch"]

    class Rewrite(Piece):
        Input = step.piece.Input
        Output: ClassVar = {"message": TurnRequest}

        async def run(self, turn, value):
            return "message", TurnRequest(query="只要 CSV")

    engine.extensions.steps["dispatch"] = step._replace(
        piece=Rewrite(), targets={"message": "read"}
    )
    received = []

    class Judge(Piece):
        Input = Read
        Output: ClassVar = {"reply": TurnResponse}

        async def run(self, turn, value):
            received.append(value)
            return "reply", turn.answer(
                "Open", agent="hours", zh="營業時間", en="Hours"
            )

    engine.extensions.steps["judge"] = step._replace(
        piece=Judge(), targets={"reply": "end"}
    )
    asyncio.run(engine.turn(TurnRequest(query="氣候"), "test"))
    assert received[0].edits_only
    assert received[0].mentions[0].field == "formats"


@pytest.mark.parametrize(
    ("index", "change", "error"),
    [
        (
            0,
            {
                "class": f"{WriteDrafts.__module__}.WriteDrafts",
                "next": {"incomplete": "end", "drafts": "check"},
            },
            "start with Input = OverviewRequest",
        ),
        (0, {"next": {"records": "end"}}, "Records.*write"),
        (1, {"next": {"drafts": "check"}}, "use exactly.*incomplete"),
        (1, {"next": {"incomplete": "end", "drafts": "end"}}, "Drafts.*check"),
        (2, {"class": "missing.Check"}, "cannot import"),
    ],
)
def test_summary_errors_name_the_row_and_repair(
    tmp_path, monkeypatch, index, change, error
):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    plan = yaml.safe_load(DEFAULT.read_bytes())
    row = plan["summary"][index]
    row.update(change)
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    with pytest.raises(
        SettingsError,
        match=f"flow.yaml: summary: row {index + 1}: {row['id']}.*{error}",
    ):
        extensions_from_environment()


def test_duplicate_summary_key_names_its_row(tmp_path, monkeypatch):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    line = "      drafts: check"
    (tmp_path / "flow.yaml").write_text(
        DEFAULT.read_text().replace(line, f"{line}\n{line}")
    )
    with pytest.raises(
        SettingsError, match="flow.yaml: summary: row 2: write: line .*drafts"
    ):
        extensions_from_environment()


def test_the_api_uses_the_sites_writer_and_translator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    (tmp_path / "site_summary.py").write_text("""
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.overview.ask import Records, Drafts

class Writer(Piece):
    Input = Records
    Output = {"written": Drafts}

    async def run(self, turn, value):
        return "written", Drafts(value, {"model_http_ms": 0})

class Translate(Piece):
    Input = Drafts
    Output = {"translated": Drafts}

    async def run(self, turn, value):
        output = ('{"datasets":[{"source":1,"contains":"收錄水溫",'
                  '"match":"yes"}]}')
        result = {**value.result, "visible_output": output}
        return "translated", Drafts(value.records, result)
""")
    plan = yaml.safe_load(DEFAULT.read_bytes())
    plan["summary"][1:2] = [
        {
            "id": "write",
            "class": "site_summary.Writer",
            "next": {"written": "translate"},
        },
        {
            "id": "translate",
            "class": "site_summary.Translate",
            "next": {"translated": "check"},
        },
    ]
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    case = overview.GenerateTests()
    case.setUp()
    try:
        monkeypatch.setattr(
            overview.overview.Settings,
            "from_environment",
            lambda: case.settings,
        )
        api = ConversationHTTPFixture(
            case, ConversationBackend(), eligibility_root=case.root
        )
        response = api.overview(query="找水質資料")
        assert response.status_code == 200
        assert "收錄水溫" in response.json()["sentences"][0]["text"]
    finally:
        case.doCleanups()
        sys.modules.pop("site_summary", None)
