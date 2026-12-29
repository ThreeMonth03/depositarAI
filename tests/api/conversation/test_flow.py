"""Exercise the checked conversation graph and its operator file."""

import ast
import asyncio
import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation import (
    catalog_records,
    references,
)
from depositarai.api.conversation.agents import load
from depositarai.api.conversation.agents.classes import operator_diagnostics
from depositarai.api.conversation.agents.load import (
    DEFAULT,
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.commit import PlannedSearch
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import MessagePiece, Piece, prepare
from depositarai.api.conversation.message import (
    Judged,
    JudgeMessage,
    MessageReading,
    rejected,
)
from depositarai.api.conversation.overview.ask import WriteDrafts
from depositarai.api.conversation.overview.reply import (
    OverviewEngine,
    SummaryReply,
)
from depositarai.api.conversation.planning import (
    NoPlan,
    PlannerDecision,
    PlanSearch,
)
from depositarai.api.conversation.show_flow import picture
from depositarai.api.conversation.turn.ask import Reply
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import (
    UNAVAILABLE,
    OverviewRequest,
)
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.catalog import CatalogLookups
from depositarai.operations.shared.paths import repository_root
from depositarai.website_backend.turn import _overview_query
from tests.api.conversation import test_overview as overview
from tests.api.conversation.agents.test_answer import SETTINGS, Site
from tests.api.conversation.fixtures.withdrawal import WithdrawalCase
from tests.fixtures.site_flow.judge import Refuse
from tests.support.dataset_fixtures import (
    CONDITIONS,
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
    browse_bundle,
    in_memory,
    report,
)
from tests.support.handbook import commands_under
from tests.support.site_flow import (
    Route,
    route,
    search,
    site_engine,
    summarize,
)

CHINESE_WORDS = repository_root() / "docs/guide/flow.zh-TW.yaml"
SITE_FLOW = repository_root() / "tests/fixtures/site_flow"


def rows(name="message"):
    return yaml.safe_load(DEFAULT.read_bytes())[name]


@pytest.mark.parametrize(
    ("name", "change", "error"),
    [
        ("judge", {"class": "unknown.Check"}, "cannot import"),
        ("judge", {"model": "scope"}, "only id"),
        ("judge", {"next": {}}, "next"),
        ("judge", {"next": {"judged": "agents", "other": "end"}}, "next"),
        (
            "read",
            {"next": {"read": "agents"}},
            "MessageReading.*Judged.*row 3",
        ),
        ("read", {"next": {"read": "read"}}, "must be below"),
        ("read", {"next": {"read": "missing"}}, "no row has"),
        ("read", {"next": {"read": "end"}}, "TurnResponse"),
        ("plan", {"next": {"planned": "apply"}}, "next"),
        ("edit", {"next": {"edited": "end"}}, "TurnResponse"),
    ],
)
def test_bad_edges_fail_before_a_turn(name, change, error):
    plan = rows()
    next(row for row in plan if row.get("id") == name).update(change)
    with pytest.raises(ValueError, match=f"row .*{error}"):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize(
    "entry",
    [
        {"message": "judge", "edit": "edit"},
        {"message": "read", "edit": "read"},
        {"message": "edit", "edit": "read"},
        {"message": "read", "edit": "missing"},
        {"message": "read", "edit": []},
    ],
)
def test_bad_entries_fail_at_start(entry):
    plan = rows()
    plan[0]["entry"] = entry
    with pytest.raises(SettingsError, match="row 1: entry"):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize("first", [{}, {"entry": {"message": "read"}}])
def test_a_list_for_messages_begins_with_its_entries(first):
    with pytest.raises(SettingsError, match="row 1: begin with entry"):
        prepare([first, *rows()[1:]], MessagePiece)


@pytest.mark.parametrize("name", ["message", "literal"])
@pytest.mark.parametrize("key", ["id", "next", "private_key"])
def test_only_entry_belongs_in_the_first_row(tmp_path, name, key):
    plan = yaml.safe_load(DEFAULT.read_bytes())[name]
    plan[0][key] = "EXAMPLE_PRIVATE_TEXT"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({name: plan}))
    with pytest.raises(
        SettingsError, match="row 1: .*use only entry"
    ) as caught:
        load.load(load.read_settings(None), tmp_path)
    assert "private_key" not in str(caught.value)
    assert "EXAMPLE_PRIVATE_TEXT" not in str(caught.value)
    with (
        operator_diagnostics(),
        pytest.raises(SettingsError, match=f'"{key}": use only entry'),
    ):
        load.load(load.read_settings(None), tmp_path)


def test_old_flow_reports_entry_and_moved_class_together(tmp_path):
    plan = rows()
    plan[0] = {
        "id": "dispatch",
        "class": "depositarai.api.conversation.message.Dispatch",
        "next": plan[0]["entry"],
    }
    plan[-1]["class"] = "depositarai.api.conversation.engine.PlainSearch"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(SettingsError) as error:
        site_engine(tmp_path)
    first, last = error.value.mistakes
    assert "row 1:" in first and "entry" in first
    assert f"row {len(plan)}:" in last and "ImportError" in last


def test_step_for_the_wrong_list_fails_at_start():
    plan = rows()
    plan[1]["class"] = f"{WriteDrafts.__module__}.WriteDrafts"
    with pytest.raises(SettingsError, match="row 2.*MessagePiece"):
        prepare(plan, MessagePiece)


def test_usual_must_name_an_outcome(monkeypatch):
    monkeypatch.setattr(PlanSearch, "usual", "planed")
    with pytest.raises(SettingsError, match="row 5: .*usual.*planned"):
        prepare(rows(), MessagePiece)


def test_literal_search_pins_public_identifiers(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    index = {
        IDS[0]: (IDS[0], "uuid"),
        "https://example.org/dataset/river-water": (IDS[1], "slug"),
        "water": (IDS[1], "slug"),
    }
    monkeypatch.setattr(
        references, "lookups", lambda _: CatalogLookups(index, {})
    )
    monkeypatch.setattr(
        references, "withdrawals", lambda _: SimpleNamespace(ids=set())
    )
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    engine = ConversationEngine(settings, backend)
    for query, expected in (
        (IDS[0], [IDS[0]]),
        ("https://example.org/dataset/river-water", [IDS[1]]),
        ("water", None),
    ):
        reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
        assert reply.status == "ok"
        operation, payload, _ = backend.calls.pop()
        assert operation == "retrieve"
        assert payload.get("exact_ids") == expected
        words = reply.model_dump()["search_words"]
        assert words["your_words"] == payload["query"]
        assert not words["translation_unavailable"]
    assert not backend.calls and not backend.opinion_calls


def test_literal_repeat_keeps_the_cards_already_shown(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    backend.retrieval = report("water", count=2)
    engine = ConversationEngine(settings, backend)
    first = asyncio.run(
        engine.turn(TurnRequest(query="water", top_k=2), "test")
    )
    assert first.search is not None
    shown = [card.dataset_id for card in first.search.cards]
    # The next recall starts with a different dataset.
    found = report("water", count=len(shown) + 1)
    first_row, second_row, _ = found["results"]
    first_row["rank_fusion_score"] = 0.5
    second_row["rank_fusion_score"] = 1.0
    found["results"][:2] = [second_row, first_row]
    backend.retrieval = found
    repeat = ConditionEditRequest(
        state=first.state,
        edit={"op": "repeat"},
        previous_dataset_ids=shown,
        top_k=len(shown) + 1,
    )
    reply = asyncio.run(engine.turn(repeat, "test"))
    assert reply.search is not None
    assert [card.dataset_id for card in reply.search.cards] == [
        *shown,
        IDS[len(shown)],
    ]


def test_literal_search_has_no_summary_or_overflow_to_the_judge():
    from depositarai.api.shared.admission import Busy, FairQueue

    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    slots = FairQueue(waiting=0)
    engine = ConversationEngine(settings, backend, slots=slots)
    assert list(engine.extensions.steps) == [
        "topic",
        "edit",
        "search",
    ]
    assert not engine.extensions.summary

    async def ask():
        async with slots.claim("holder"):
            with pytest.raises(Busy):
                await engine.turn(TurnRequest(query="water"), "test", "guest")
        overview = OverviewEngine(settings, backend)
        request = OverviewRequest(
            query="water",
            dataset_ids=[IDS[0]],
            catalog_manifest_sha256="b" * 64,
        )
        assert (await overview.overview(request, "test")).status == "none"

    asyncio.run(ask())
    assert not backend.calls and not backend.opinion_calls


class DoubleJudge(JudgeMessage):
    async def run(self, turn, value):
        result = await super().run(turn, value)
        await turn.call("scope", {}, 1)
        return result


def test_a_site_judge_cannot_call_the_subject_model_twice(tmp_path):
    from depositarai.api.shared.admission import Busy

    plan = rows()
    judge = next(row for row in plan if row.get("id") == "judge")
    judge["class"] = f"{__name__}.DoubleJudge"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    engine = site_engine(tmp_path)

    async def ask():
        async with engine.slots.claim("a"):
            with pytest.raises(Busy) as caught:
                await engine.turn(TurnRequest(query="氣候"), "test", "a")
            assert caught.value.charged

    asyncio.run(ask())
    assert [op for op, *_ in engine.backend.calls] == ["scope"]


def test_a_full_queue_without_a_subject_model_returns_busy(monkeypatch):
    from depositarai.api.shared.admission import Busy

    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    backend = ConversationFixture()
    slots = FairQueue(waiting=0)
    engine = ConversationEngine(SETTINGS, backend, slots=slots)

    async def ask():
        async with slots.claim("holder"):
            with pytest.raises(Busy):
                await engine.turn(TurnRequest(query="water"), "test", "guest")

    asyncio.run(ask())
    assert not backend.calls and not backend.opinion_calls


def test_message_paths(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = site_engine(tmp_path)
    path = _message_path(route(engine, "氣候"))
    assert path == (
        "read —read→ judge —judged→ plan —planned→ "
        "apply —committed→ search —reply→ ok"
    )
    engine.backend.scope = {"decision": "unsafe"}
    refused = _message_path(route(engine, "氣候"))
    assert refused == "read —read→ judge —refused→ unsafe"
    with capsys.disabled():
        print("", path, refused, sep="\n")
    for suffix, heading in (
        ("", "How the search API handles a message"),
        (".zh-TW", "搜尋 API 如何處理一則訊息"),
    ):
        page = f"../reading-the-code{suffix}.md"
        assert commands_under(page, heading, "text").splitlines() == [
            path,
            refused,
        ]


def _message_path(result: Route):
    visited = [f"{name} —{port}→" for name, port in result.steps]
    reply = result.reply
    ending = reply.reason if reply.reason != "none" else reply.status
    return " ".join([*visited, ending])


def test_main_wiring_cannot_send_ordinary_plans_to_count(tmp_path):
    plan = rows()
    plan[2]["next"] = {"judged": "agents", "refused": "end"}
    plan[4]["next"] |= {"planned": "count", "count": "apply"}
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(
        SettingsError, match=r"row 5: next\.planned.*CountCatalog"
    ):
        site_engine(tmp_path)


def test_main_wiring_cannot_send_counts_to_ordinary_apply():
    plan = rows()
    plan[4]["next"]["count"] = "apply"
    plan.pop(6)
    with pytest.raises(
        SettingsError, match=r"row 5: next\.count.*CountCatalog"
    ):
        prepare(plan, MessagePiece)


class CustomCount(MessagePiece[PlannerDecision]):
    Input = PlannerDecision
    Output: ClassVar[dict[str, type]] = {"search_words": TurnResponse}

    async def run(self, turn, value):
        return "search_words", turn.response(
            "ok", "Custom", reason="catalog_count"
        )


def test_a_sites_own_count_keeps_its_answer(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = rows()
    row = next(row for row in plan if row.get("id") == "count")
    row.update(
        {"class": f"{__name__}.CustomCount", "next": {"search_words": "end"}}
    )
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.extensions = replace(
        engine.extensions, steps=prepare(plan, MessagePiece)
    )
    backend.plan = {"kind": "count", "topic": "people"}
    request = TurnRequest(query="How many people in 2020?")
    result = asyncio.run(engine.turn(request, "test"))
    assert result.message == "Custom"
    assert [op for op, *_ in backend.calls].count("conversation_plan") == 1


@pytest.fixture
def previous_site(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    yield site_engine(
        SITE_FLOW.parent / "previous_site", monkeypatch=monkeypatch
    )
    for name in ("old_step", "old_agent", "old_tools"):
        sys.modules.pop(name, None)


def test_site_route_checks_order_forbidden_steps_and_exact_calls(
    previous_site,
):
    site = previous_site
    site.backend.agent_choice = {"agent": "units"}
    args = {"length": 3, "unit": "foot"}
    use = {"tool": "convert", "input": args}
    batch = {"uses": [use, use]}
    done = {"answer": "0.914 metres"}
    query = "3 feet in metres?"
    result = route(site, query, batch, done)
    read, judge = ("read", "read"), ("judge", "agents")
    result.check(
        read,
        ("agents", "answered"),
        forbidden=["plan"],
        calls=[("convert", args)],
    )
    assert result.reply.answer.agent == "units"
    assert result.steps[0] == ("tidy", "ready")
    for required in [(judge, read), (read, read), (("read", "other"),)]:
        with pytest.raises(AssertionError):
            result.check(*required, calls=result.calls)
    with pytest.raises(AssertionError):
        result.check(forbidden=["judge"], calls=result.calls)
    for calls in ([], result.calls * 2, [("convert", {})]):
        with pytest.raises(AssertionError):
            result.check(calls=calls)
    with pytest.raises(AssertionError, match="missing"):
        route(site, query, batch)
    with pytest.raises(AssertionError, match="unused"):
        route(site, query, batch, done, done)
    site.backend.scope = {"decision": "unsafe"}
    refused = route(site, query)
    refused.check(("judge", "refused"), forbidden=["agents", "plan"])
    assert refused.reply.reason == "unsafe"


def test_route_distinguishes_numbers_from_booleans(previous_site):
    site = previous_site
    site.backend.agent_choice = {"agent": "units"}
    args = {"length": 1, "unit": "foot"}
    use = {"tool": "convert", "input": args}
    result = route(site, "One foot?", {"uses": [use]}, {"answer": "0.305 m"})
    result.check(calls=[("convert", {"unit": "foot", "length": 1})])
    wrong = [("convert", {**args, "length": True})]
    with pytest.raises(AssertionError) as error:
        result.check(calls=wrong)
    assert str(wrong) in str(error.value)
    assert str(result.calls) in str(error.value)


def test_route_forbids_a_step_that_raised(tmp_path, monkeypatch):
    async def broken(turn, value):
        raise ValueError

    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(tmp_path)
    monkeypatch.setattr(site.extensions.steps["plan"].piece, "run", broken)
    result = route(site, "氣候")
    assert result.reply.status == "unavailable"
    with pytest.raises(AssertionError, match="forbidden step plan"):
        result.check(forbidden=["plan"])
    with pytest.raises(AssertionError, match="expected"):
        result.check(("plan", "planned"))


def test_previous_site_keeps_counting_after_its_rewrite(
    previous_site, monkeypatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = previous_site
    engine.backend.plan = {"kind": "count"}
    request = TurnRequest(query="How many  datasets?")
    result = asyncio.run(engine.turn(request, "test"))
    assert result.reason == "catalog_count"
    assert result.count_selection is not None
    assert result.search is None
    assert result.plan is None
    calls = {op: payload for op, payload, *_ in engine.backend.calls}
    assert "conversation_choose_agent" in calls
    assert calls["scope"]["literal_query"] == "How many datasets?"
    engine.backend.calls.clear()
    engine.search.facets.bundle = browse_bundle()
    query = "How many herons did the survey find in Tainan in 2020?"
    result = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
    assert result.status == "clarification_required"
    assert result.reason == "catalog_count"
    assert [op for op, *_ in engine.backend.calls].count(
        "conversation_plan"
    ) == 1


def test_without_count_the_original_planner_browses_by_format(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = [row for row in rows() if row.get("id") != "count"]
    del next(row for row in plan if row.get("id") == "plan")["next"]["count"]
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.extensions = replace(
        engine.extensions, steps=prepare(plan, MessagePiece)
    )
    monkeypatch.setattr(
        "depositarai.api.conversation.execute.periods.sealed_bundle",
        lambda _: browse_bundle(),
    )
    backend.plan = {"kind": "new_search", "roles": {"CSV": "include"}}
    request = TurnRequest(query="How many datasets have a CSV file?")
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.state.browse and reply.search
    payload = backend.calls[1][1]
    assert "count" not in str(payload["reply_schema"])
    assert not payload.get("counts")


@pytest.mark.parametrize("extra", [False, True])
def test_a_judged_flow_requires_one_plain_step(extra):
    plan = rows()
    planner = next(row for row in plan if row.get("id") == "plan")
    if extra:
        plan.append({**plan[-1], "id": "second"})
        planner["class"] = f"{__name__}.TwoFallbacks"
        planner["next"]["other"] = "second"
    else:
        plan = plan[:3] + plan[-3:-1]
        plan[2]["class"] = f"{__name__}.NoFallback"
        plan[2]["next"] = {"judged": "stop"}
        plan.insert(
            3,
            {
                "id": "stop",
                "class": f"{__name__}.Stop",
                "next": {"answered": "end"},
            },
        )
    with pytest.raises(SettingsError, match="NoPlan") as caught:
        prepare(plan, MessagePiece)
    if extra:
        assert f"row {len(plan) - 1}" in str(caught.value)
        assert f"row {len(plan)}" in str(caught.value)


class Stop(MessagePiece):
    Input = Judged
    Output: ClassVar = {"answered": TurnResponse}

    async def run(self, turn, value):
        return "answered", turn.response("unavailable", UNAVAILABLE)


class NoFallback(MessagePiece):
    Input = MessageReading
    Output: ClassVar = {"judged": Judged}

    async def run(self, turn, value):
        return "judged", Judged(value, KINDS)


class TwoFallbacks(PlanSearch):
    Output: ClassVar = {**PlanSearch.Output, "other": NoPlan}


def test_every_step_must_be_reachable():
    plan = rows()
    plan.append({**plan[-1], "id": "unused"})
    with pytest.raises(SettingsError) as error:
        prepare(plan, MessagePiece)
    assert str(error.value) == (
        f"row {len(plan)}: id: no row above leads to it, "
        "so write this id under next there"
    )


def test_a_row_above_the_ones_that_name_it_learns_its_place():
    plan = rows()
    for row in plan[-2:]:
        row["next"]["reply"] = "again"
    plan.insert(
        -2,
        {
            "id": "again",
            "class": f"{__name__}.Again",
            "next": {"done": "end"},
        },
    )
    with pytest.raises(SettingsError) as error:
        prepare(plan, MessagePiece)
    last = len(plan)
    assert str(error.value) == (
        f"row {last - 2}: id: put this row below row {last - 1}, "
        f"row {last} because a row can only lead to rows below it"
    )
    prepare([*plan[:-3], *plan[-2:], plan[-3]], MessagePiece)


class Again(MessagePiece):
    Input = TurnResponse
    Output: ClassVar = {"done": TurnResponse}

    async def run(self, turn, value):
        return "done", value


def test_a_list_with_only_the_own_rows_asks_for_the_whole_one():
    plan = [{"entry": {"message": "read", "edit": "edit"}}, rows()[1]]
    plan[1]["next"]["read"] = "judge"
    with pytest.raises(
        SettingsError, match=r"row 1: entry\.edit: no row has this id.*whole"
    ):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize("name", ["message", "literal", "summary"])
def test_one_list_can_be_copied_alone(tmp_path, name):
    """A list must not use an anchor of another one."""
    text = DEFAULT.read_text()
    [alone] = re.findall(rf"^{name}:\n(?:[ #].*\n|\n)+", text, re.M)
    (tmp_path / "flow.yaml").write_text(alone)
    site = load.load(load.read_settings(None), tmp_path)
    assert site.flow_overrides == {name: load.FlowOverride()}


def _guide_symbols(path: Path):
    source = path.read_text()
    if path.suffix == ".ts":
        return set(re.findall(r"\bfunction (\w+)", source))
    tree = ast.parse(source)
    declarations = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    names = {
        node.name for node in ast.walk(tree) if isinstance(node, declarations)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            names.update(
                f"{node.name}.{child.name}"
                for child in node.body
                if isinstance(child, declarations)
            )
    names.update(
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    )
    names.update(
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    )
    names.update(
        word
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.findall(r"\b[a-zA-Z_]\w*\b", node.value)
    )
    return names


def _missing_guide_names(page: str, sources: dict[str, set[str]]):
    missing = []
    for line in page.splitlines():
        if not line.startswith("|"):
            continue
        cells = line.split("|")
        if cells[3].startswith(" `tests/"):
            cells = cells[:3]
        files = [
            name
            for name in re.findall(r"\[([^]]+)\]", line)
            if name in sources
        ]
        if not files:
            continue
        names = re.findall(r"`([a-zA-Z_]\w*(?:\.\w+)?)`", cells[2])
        if cells[3:] and "[" in cells[3] and not names:
            names = re.findall(r"`([a-zA-Z_]\w*(?:\.\w+)?)`", cells[3])
        if len(names) == len(files):
            missing.extend(
                (name, [file])
                for name, file in zip(names, files, strict=True)
                if name not in sources[file]
            )
        else:
            missing.extend(
                (name, files)
                for name in names
                if not any(name in sources[file] for file in files)
            )
    return missing


@pytest.mark.parametrize("suffix", ["", ".zh-TW"])
def test_the_handbook_names_the_code_in_each_file(suffix):
    page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
    links = dict(re.findall(r"^\[([^]]+)\]: .*?/blob/main/(.*)$", page, re.M))
    sources = {
        name: _guide_symbols(Path(path))
        for name, path in links.items()
        if path.endswith((".py", ".ts"))
    }
    assert not (missing := _missing_guide_names(page, sources)), missing

    # The examples also refer to code outside the function tables.
    sources["planning.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/planning.py")
    )
    sources["catalog_counts.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/catalog_counts.py")
    )
    sources["load.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/agents/load.py")
    )
    sources["turn_replies.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/wire/turn_replies.py")
    )
    sources["types.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/wire/types.py")
    )
    sources["web_spec_server.py"] = _guide_symbols(
        Path("tests/support/web_spec_server.py")
    )
    missing = []
    # FastAPI examples are on the left of the last table.
    examples = re.sub(r"^\|[^|]+\|", "|", page, flags=re.M)
    for name in re.findall(r"`([A-Za-z_]\w*)`", examples):
        if name in {
            "p",
            "s",
            "n",
            "c",
            "GET",
            "include",
            "message",
            "summary",
            "install",
        }:
            continue
        if not any(name in symbols for symbols in sources.values()):
            missing.append(name)
    assert not missing, missing
    for path in re.findall(r"`(tests/[\w/]+(?:\.py)?)`", page):
        assert Path(path).exists()
    # The debugger stops at a specific line in the named function.
    statements = re.findall(r"`(\w+ = [^`]+)`", page)
    actions = Path(links["actions.py"]).read_text()
    for statement in statements:
        assert statement in actions
    for name in re.findall(
        r"`(\w+)`[^\n]*?\[actions.py\]|\[actions.py\][^`]*`(\w+)`", page
    ):
        assert (name[0] or name[1]) in sources["actions.py"]
    for expression in re.findall(r'`(path\("healthz"[^`]+)`', page):
        assert expression in Path(links["website app.py"]).read_text()
    for path, name in re.findall(
        r"(tests/[\w/]+\.py)\s*\\?\s*-k (test_\w+)", page
    ):
        assert any(
            symbol.startswith(name) for symbol in _guide_symbols(Path(path))
        )


def test_the_handbook_shows_the_running_flow(monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    site = extensions_from_environment()
    chinese = Words(yaml.safe_load(CHINESE_WORDS.read_text()))
    for suffix, words in (("", None), (".zh-TW", chinese)):
        page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
        shown = page.split("```mermaid\n")[1].split("```")[0]
        assert shown == picture(site.steps, site.summary, words) + "\n"
    assert chinese.asked == set(chinese)


class Words(dict):
    """The words of a picture, and what the picture asked for."""

    def __init__(self, words):
        super().__init__(words)
        self.asked = set()

    def get(self, text, default=None):
        self.asked.add(text)
        return super().get(text, default)


def show_flow(folder: Path):
    """Draw a site's flow.yaml, which needs no other file."""
    command = "depositarai.api.conversation.show_flow"
    return subprocess.check_output(
        [sys.executable, "-m", command, "--folder", folder], text=True
    )


def test_full_flow_copy_and_literal_diagram(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("SEARCH_API_LITERAL_SEARCH", "1")
    source = DEFAULT.read_text().replace(": topic", ": subject")
    (tmp_path / "flow.yaml").write_text(source)
    assert "judge" in site_engine(tmp_path).extensions.steps
    site = site_engine(tmp_path, literal=True).extensions
    assert "subject" in site.steps and not site.summary
    shown = show_flow(tmp_path)
    assert "message ==> step_subject\n" in shown
    assert "edit --> step_edit\n" in shown
    assert "<b>LiteralTopic</b><br>Take the words of the visitor" in shown
    assert "JudgeMessage" not in shown
    assert "-.->" not in shown
    assert "summary" not in shown


def test_sorted_next_keys_keep_the_picture_and_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = yaml.safe_load(DEFAULT.read_text())
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan, sort_keys=True))
    default = ConversationEngine(SETTINGS, ConversationFixture())
    sorted_site = site_engine(tmp_path)
    assert _message_path(route(sorted_site, "氣候")) == _message_path(
        route(default, "氣候")
    )
    assert show_flow(tmp_path).strip() == picture(
        default.extensions.steps, default.extensions.summary
    )


def test_diagram_follows_the_crowded_restart_by_type(tmp_path):
    source = DEFAULT.read_text().replace(": plain", ": fallback")
    source = source.replace(": judge", ": decide")
    (tmp_path / "flow.yaml").write_text(source)
    shown = show_flow(tmp_path)
    assert "step_decide -.->|queue full| step_fallback" in shown
    assert shown.count("-.->") == 1
    assert "step_plan -->|no plan| step_fallback" in shown


def test_shared_model_server_has_no_crowded_route(monkeypatch):
    for role in ("SCOPE", "ANSWER"):
        monkeypatch.setenv(f"SEARCH_API_{role}_ADDRESS", "https://models.test")
    site = extensions_from_environment()
    assert "-.->" not in picture(site.steps, site.summary)


def test_the_diagram_names_missing_summary_rows(tmp_path):
    shutil.copy(SITE_FLOW / "no_summary.py", tmp_path)
    (tmp_path / "flow.yaml").write_text(
        "summary: [{id: skip, class: no_summary.Skip, next: {reply: end}}]"
    )
    shown = show_flow(tmp_path)
    assert 'summary_skip["<b>Skip</b>' in shown
    assert "click summary_skip" not in shown
    assert "%% Missing from summary: collect, write, check" in shown
    assert "Missing from message" not in shown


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


def test_site_engine_checks_settings_and_runs_literal_flow(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.yaml"
    file.write_text("agents: []")
    with pytest.raises(SettingsError, match="agents"):
        site_engine(tmp_path)
    file.write_text("{}")
    file = tmp_path / "extensions.json"
    file.write_text('{"agents": []}')
    with pytest.raises(SettingsError, match="agents"):
        site_engine(tmp_path)
    engine = site_engine(tmp_path, literal=True)
    assert engine.settings.literal_search
    assert not engine.extensions.summary
    assert "topic" in engine.extensions.steps


def test_search_reports_a_blocked_wakeup_before_waiting(tmp_path, monkeypatch):
    def denied(*args):
        raise PermissionError

    site = site_engine(tmp_path)
    monkeypatch.setattr(socket.socket, "send", denied)
    monkeypatch.setattr(site, "turn", pytest.fail)
    with pytest.raises(RuntimeError, match="socket pair"):
        search(site, "water")


def test_first_question_does_not_read_titles(monkeypatch):
    def fail(_):
        pytest.fail("There are no previous titles to read")

    monkeypatch.setattr(catalog_records, "sealed_bundle", fail)
    assert not catalog_records.shown_records(
        SETTINGS, TurnRequest(query="水質")
    )


def test_site_engine_supplies_previous_titles(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    engine = site_engine(tmp_path, monkeypatch=monkeypatch)
    engine.backend.plan = {"kind": "new_search", "topic": "水質"}
    request = TurnRequest(
        query="水質",
        state=SearchState(topic="氣候"),
        previous_dataset_ids=IDS[:1],
    )
    asyncio.run(engine.turn(request, "test"))
    [payload] = [
        data
        for op, data, *_ in engine.backend.calls
        if op == "conversation_plan"
    ]
    assert report("氣候")["results"][0]["title"] in str(payload)


def test_site_folder_sets_up_a_localized_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    (tmp_path / "flow.yaml").write_text(
        "message:\n- entry: {message: welcome, edit: welcome}\n"
        "- {id: welcome, class: welcome.Welcome, next: {sent: end}}\n"
    )
    shutil.copy(Path(__file__).parent / "fixtures/welcome.py", tmp_path)
    try:
        engine = site_engine(tmp_path)
        for locale, expected in [("en", "A"), ("zh-TW", "B"), (None, "B")]:
            request = TurnRequest(query="氣候", locale=locale)
            reply = asyncio.run(engine.turn(request, "test"))
            assert reply.followup_notice == expected
        assert not engine.backend.calls
    finally:
        sys.modules.pop("welcome", None)


def step_of_the_page(suffix=""):
    """Return the code of "Add a step of your own": file, rows and tests."""
    page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
    blocks = re.findall(
        r"^( *)```(?:python|yaml)\n(.*?)^\1```$", page, re.M | re.S
    )
    step, end, trial, start, both = (
        textwrap.dedent(text) for _, text in blocks
    )
    return step, end, trial, start, both


@pytest.fixture
def own_step(tmp_path, monkeypatch):
    """Follow the page: a folder with its step and a changed list."""
    monkeypatch.setattr(sys, "path", sys.path.copy())
    folder = tmp_path / "my-site/agents"
    folder.mkdir(parents=True)
    _, end, *_ = step_of_the_page()
    end = yaml.safe_load(end)
    plan = rows()
    assert [row["id"] for row in plan[-2:]] == [row["id"] for row in end[:2]]
    message = [*plan[:-2], *end]
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": message}))
    (folder / "extensions.yaml").write_text("{}")
    shutil.copy(Path(__file__).parent / "fixtures/our_datasets.py", folder)
    yield folder
    sys.modules.pop("our_datasets", None)


def test_the_step_of_the_page_also_follows_a_literal_search(
    own_step, monkeypatch
):
    """The page says what to change in the list literal."""
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    ours = yaml.safe_load(step_of_the_page()[1])[-1]
    *plan, search = rows("literal")
    assert search["id"] == "search"
    search["next"]["reply"] = ours["id"]
    plan = {"literal": [*plan, search, ours]}
    (own_step / "flow.yaml").write_text(yaml.safe_dump(plan))
    site = site_engine(own_step, literal=True)
    question = TurnRequest(query="氣候", locale="en")
    reply = asyncio.run(site.turn(question, "test"))
    assert reply.result_note.startswith("Datasets from our institute")


def test_the_page_shows_the_step_that_the_tests_use():
    shown = step_of_the_page()
    assert shown == step_of_the_page(".zh-TW")
    fixture = Path(__file__).parent / "fixtures/our_datasets.py"
    assert shown[0] == fixture.read_text()


@pytest.fixture
def new_question(own_step):
    """Go on with the page, to the section that changes the question."""
    *_, start, _ = step_of_the_page()
    first = yaml.safe_load(start)
    file = own_step / "flow.yaml"
    message = yaml.safe_load(file.read_text())["message"]
    topic = copy.deepcopy(first["message"])
    topic[1]["next"] = {"written_out": "topic"}
    plan = {
        "message": [*first["message"], *message[1:]],
        "literal": [*topic, *rows("literal")[1:]],
        "summary": [*first["summary"], *rows("summary")],
    }
    file.write_text(yaml.safe_dump(plan, sort_keys=False))
    shutil.copy(Path(__file__).parent / "fixtures/short_names.py", own_step)
    yield own_step
    sys.modules.pop("short_names", None)


def test_what_the_page_shows_works_where_a_reader_puts_it(new_question):
    """Also after the reader has entered an ID and names of their own."""
    site = new_question.parent
    for name, old, new in (
        ("our_datasets", '"org-1"', '"3f0c7a52-1b7e-4a55-9a0e-5d1c2b3a4f60"'),
        ("short_names", '"WQ-7": "water', '"RN-2": "rain'),
    ):
        file = new_question / f"{name}.py"
        text = file.read_text()
        assert old in text
        file.write_text(text.replace(old, new))
    _, _, trial, _, second = step_of_the_page()
    (site / "test_our_datasets.py").write_text(trial)
    (site / "test_short_names.py").write_text(second)
    page, heading = "../reading-the-code.md", "Add a step of your own"
    check, test = (
        commands_under(page, heading, block=block).strip().split(" ", 1)
        for block in (1, 2)
    )
    assert check[0] == test[0] == "python"
    # Both files in one run, because each start of Python takes seconds.
    both = test[1].removesuffix("/test_our_datasets.py")
    printed = []
    for words in (check[1], both):
        ended = subprocess.run(
            ["bash", "-c", f'"{sys.executable}" {words}'],
            check=False,
            env={
                **os.environ,
                "HOME": str(site.parent),
                "PYTHONPATH": "src",
                "PYTEST_ADDOPTS": "-p no:cacheprovider",
            },
            stdout=subprocess.PIPE,
            text=True,
        )
        assert not ended.returncode, ended.stdout
        printed.append(ended.stdout)
    assert "ours: our_datasets.CountOurs" in printed[0]
    assert "Missing from" not in printed[0]
    assert "2 passed" in printed[1]


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("WQ-7", "water quality monitoring"),
        ("找WQ-7的資料", "找water quality monitoring的資料"),
        ("WQ-70 and AWQ-7", "WQ-70 and AWQ-7"),
        ("WQ-7 " + "a" * 507, "WQ-7 " + "a" * 507),
    ],
)
def test_the_search_and_the_summary_get_the_new_question(
    new_question, typed, read, monkeypatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(new_question)
    assert (search(site, typed)[0], summarize(site, typed)[0]) == (read, read)
    question, reply = search(site_engine(new_question, literal=True), typed)
    assert (question, reply.status) == (read, "ok")


def test_the_website_gives_the_typed_question_to_the_summary(
    new_question, monkeypatch
):
    """That is why the page has a step for the summary too."""
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(new_question)
    site.backend.plan = {"kind": "new_search", "topic": "water quality"}
    question, reply = search(site, "WQ-7")
    assert (question, reply.status) == ("water quality monitoring", "ok")
    assert _overview_query(reply, "WQ-7") == "WQ-7"


@pytest.fixture
def annotated_engine(own_step, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    return site_engine(own_step)


@pytest.mark.parametrize(("relevant", "note"), [(None, 1), (3, 1), (0, 0)])
def test_the_step_counts_only_relevant_datasets(
    annotated_engine, relevant, note
):
    """There is no reranker here, so give the step its number."""
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候", locale="en"), "test")
    )
    reply.search.relevant_count = relevant
    step = annotated_engine.extensions.steps["ours"].piece
    _, counted = asyncio.run(step.run(SimpleNamespace(locale="zh-TW"), reply))
    assert counted.result_note.endswith(f"有 {note} 筆")


@pytest.mark.parametrize("fallback", [False, True])
def test_a_step_after_search_can_annotate_both_paths(
    annotated_engine, monkeypatch, caplog, fallback
):
    if fallback:
        annotated_engine.backend.fail = "conversation_plan"
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候"), "test")
    )
    assert reply.status == ("degraded" if fallback else "ok")
    assert reply.search
    checked = TurnResponse.model_validate_json(reply.model_dump_json())
    assert checked.result_note.endswith(" 1 筆")
    step = annotated_engine.extensions.steps["ours"]

    changes = [
        {"result_note": line}
        for line in ("\n", " \t ", "x\ny", " x", "x ", "x\u2028y")
    ]
    if fallback:
        changes.append({"notices": ["1"]})
    for change in changes:

        async def invalid_note(turn, value, change=change):
            return "counted", value.model_copy(update=change)

        monkeypatch.setattr(step.piece, "run", invalid_note)
        invalid = asyncio.run(
            annotated_engine.turn(TurnRequest(query="氣候"), "test")
        )
        assert invalid.status == "unavailable"
        assert invalid.search is None
    if fallback:
        line = json.loads(caplog.messages[-1])
        assert (line["step"], line["failure"]) == (
            "ours",
            "PlainSearch: use result_note instead of notices",
        )


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ("title", "search"),
        ("note", "result_note"),
        ("flag", "log_without_question"),
        ("valid", None),
    ],
)
def test_site_reply_checks_nested_fields_and_keeps_the_original(
    annotated_engine, monkeypatch, caplog, change, field
):
    seen = []

    async def update(turn, value):
        seen.append(value)
        value._stage_trace = {"fixture": True}
        if change == "title":
            value.search.cards[0].title = 42
        elif change == "note":
            value.result_note = ""
        elif change == "flag":
            value.log_without_question = None
        return "counted", value

    annotated_engine.backend.fail = "conversation_plan"
    step = annotated_engine.extensions.steps["ours"].piece
    monkeypatch.setattr(step, "run", update)
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候"), "test")
    )
    if change == "valid":
        assert reply.status == "degraded"
        assert reply is seen[0]
        assert reply._stage_trace == {"fixture": True}
    else:
        assert reply.status == "unavailable"
        line = json.loads(caplog.messages[-1])
        assert line["step"] == "ours"
        assert line["failure"] == f"invalid TurnResponse.{field}"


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


class Synonyms(MessagePiece[PlannedSearch]):
    Input = PlannedSearch
    Output: ClassVar = {"expanded": PlannedSearch}

    async def run(self, turn, value):
        return "expanded", replace(value, added_words="氣象")


@pytest.fixture
def with_synonyms(tmp_path, monkeypatch):
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = rows()
    steps = {row["id"]: row for row in plan[1:]}
    steps["apply"]["next"]["committed"] = "synonyms"
    steps["edit"]["next"]["edited"] = "synonyms"
    plan.insert(
        plan.index(steps["search"]),
        {
            "id": "synonyms",
            "class": f"{__name__}.Synonyms",
            "next": {"expanded": "search"},
        },
    )
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    return site_engine(tmp_path, monkeypatch=monkeypatch)


def test_a_local_refusal_skips_synonyms_and_all_backend_calls(
    with_synonyms, monkeypatch
):
    site = with_synonyms
    judge = site.extensions.steps["judge"].piece
    monkeypatch.setattr(judge, "run", Refuse().run)
    result = route(site, "氣候")
    result.check(("plan", "refused"), forbidden=["synonyms", "search"])
    assert result.reply.status == "rejected"
    assert not site.backend.calls
    assert not site.backend.opinion_calls
    site.backend.retrieve.assert_not_called()


def test_a_model_refusal_stops_at_the_judge(with_synonyms):
    site = with_synonyms
    site.backend.scope = {"decision": "unsafe"}
    result = route(site, "氣候")
    result.check(("judge", "refused"), forbidden=["synonyms", "search"])
    assert [op for op, *_ in site.backend.calls] == ["scope"]
    assert [op for op, *_ in site.backend.opinion_calls] == [
        "conversation_second_opinion"
    ]


def test_a_count_skips_synonyms(with_synonyms):
    site = with_synonyms
    site.backend.plan = {"kind": "count"}
    result = route(site, "How many datasets?")
    result.check(
        ("plan", "count"),
        ("count", "list_matches"),
        ("search", "reply"),
        forbidden=["synonyms"],
    )
    assert result.reply.reason == "catalog_count"


def test_a_full_queue_skips_synonyms(with_synonyms):
    site = with_synonyms
    site.slots = FairQueue(waiting=0)
    site.slots.used = site.slots.capacity
    result = route(site, "氣候")
    result.check(
        ("judge", "judged"), ("plain", "reply"), forbidden=["plan", "synonyms"]
    )
    assert result.reply.status == "degraded"


def test_added_words_do_not_change_the_topic_or_plan(with_synonyms):
    engine = with_synonyms
    backend = engine.backend
    backend.english = {"topic_en": ["climate", "weather", "Climate!"]}
    request = TurnRequest(query="氣候")
    result = route(engine, "氣候")
    result.check(("apply", "committed"), ("synonyms", "expanded"))
    reply = result.reply
    assert reply.state.topic == "氣候"
    assert reply.plan.apply(request.state) == reply.state
    assert reply.retrieval_text.query == "氣候"
    assert reply.ranking_query == "氣候 氣象"
    words = reply.model_dump()["search_words"]
    assert words["your_words"] == "氣候"
    assert words["translation"] == "climate"
    assert words["also_looked_for"] == ["氣象", "weather"]
    assert reply.retrieval_text.search_words == "氣象"
    for edit in ({"op": "restore", "state": reply.state}, {"op": "repeat"}):
        backend.calls.clear()
        request_edit = ConditionEditRequest.model_validate(
            {
                "state": {"topic": "水質"}
                if edit["op"] == "restore"
                else reply.state,
                "edit": edit,
                "retrieval_text": reply.retrieval_text,
                "top_k": 20,
            }
        )
        repeated = asyncio.run(engine.turn(request_edit, "test"))
        assert repeated.retrieval_text.query == "氣候"
        assert repeated.ranking_query == "氣候 氣象"
        assert repeated.model_dump()["search_words"] == words
        assert repeated.state == reply.state
        assert [
            p["query"] for op, p, _ in backend.calls if op == "retrieve"
        ] == ["氣候 氣象"]
    assert (
        next(payload for op, payload, _ in backend.calls if op == "retrieve")[
            "query"
        ]
        == "氣候 氣象"
    )


def test_the_step_that_adds_too_many_words_fails():
    plan = executed_plan(SearchState(), SearchState(topic="氣候"), "refine")
    planned = PlannedSearch(plan, SearchState())
    # One space stands between the topic and the words.
    replace(planned, added_words="a" * 509)
    with pytest.raises(ValueError, match="512"):
        replace(planned, added_words="a" * 510)


def test_search_words_with_a_preferred_place(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    state = SearchState(topic="水質", place="prefer:10009")
    request = ConditionEditRequest.model_validate(
        {
            "state": state,
            "edit": {"op": "repeat"},
            "retrieval_text": {
                "query": state.topic,
                "query_en": ["water-quality", "WQ", "W.Q."],
            },
        }
    )
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(request, "test"))
    (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
    assert payload["query"] == "雲林 水質"
    assert payload["alternates"] == [
        "Yunlin water quality",
        "Yunlin WQ",
        "Yunlin W Q",
    ]
    words = reply.model_dump()["search_words"]
    assert words["preferred_place"] == ["雲林", "Yunlin"]
    assert words["your_words"] == "水質"
    assert words["translation"] == "water quality"
    assert words["also_looked_for"] == ["WQ", "W Q"]


@pytest.mark.parametrize(
    ("topic", "failed"),
    [("NASA", False), ("iNaturalist", False), ("NASA", True)],
)
def test_search_words_distinguish_no_other_form_from_failure(
    monkeypatch, topic, failed, caplog
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    backend.plan = {"kind": "new_search", "topic": topic}
    backend.translation = {"topic_zh": topic}
    if failed:
        backend.fail = "conversation_translate"
    backend.retrieval = report(topic, count=0)
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(TurnRequest(query=topic), "test"))
    assert reply.status == "ok"
    assert not reply.search.cards
    words = reply.model_dump()["search_words"]
    assert words["translation"] is None
    assert words["translation_unavailable"] is failed
    assert ("conversation_translation_failed" in caplog.text) is failed
    assert "conversation_translate" in reply.timing_ms


def test_search_words_follow_the_recall_limit(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    topic = " ".join(["ox"] * 64)
    backend.plan = {"kind": "new_search", "topic": f"{topic} extra"}
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(
        engine.turn(TurnRequest(query=f"{topic} extra"), "test")
    )
    words = reply.model_dump()["search_words"]
    assert words["your_words"] == topic
    assert reply.status == "ok"
    assert not words["translation_unavailable"]


@pytest.mark.parametrize(
    ("phrase", "title", "notes", "withdrawn", "missing"),
    [
        ('"river study"', "Study of river", "", False, True),
        ('"river study"', "river", "study", False, True),
        ('"river study"', "rivers study", "", False, True),
        ('"river study"', "river studies", "", False, True),
        ('"river study"', "River study 2024", "", False, False),
        ('"river study"', "River\nstudy", "", False, False),
        ('"river study"', "", "A RIVER STUDY.", False, False),
        ('"river study"', "river study", "", True, True),
        ("「水質」", "河川水質監測", "", False, False),
        ("「水質」", "水文", "", False, True),
        ("「臺北」", "", "台北", False, False),
        ("「台風」", "颱風", "", False, True),
    ],
)
def test_quoted_phrase_in_the_catalog(
    monkeypatch, phrase, title, notes, withdrawn, missing
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    bundle = browse_bundle()
    doc = bundle.documents[0]
    doc.update(title=title, notes=notes)
    monkeypatch.setattr(
        "depositarai.api.shared.catalog.sealed_bundle", lambda _: bundle
    )
    if withdrawn:
        monkeypatch.setattr(
            "depositarai.api.shared.catalog.withdrawals",
            lambda _: SimpleNamespace(ids={doc["dataset_id"]}),
        )
    backend = ConversationFixture()
    backend.plan = {"kind": "new_search", "topic": phrase[1:-1]}
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(TurnRequest(query=phrase), "test"))
    words = reply.model_dump()["search_words"]
    assert words["missing_phrases"] == ([phrase[1:-1]] if missing else [])


def test_only_quoted_search_words_need_a_phrase_notice(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    bundle = browse_bundle()
    bundle.documents[-1].update(title="River study")
    monkeypatch.setattr(
        "depositarai.api.shared.catalog.sealed_bundle", lambda _: bundle
    )
    backend = ConversationFixture()
    backend.plan = {
        "kind": "new_search",
        "topic": "river study and water levels",
    }
    engine = ConversationEngine(SETTINGS, backend)
    query = 'Find "river study" and "water levels", "CSV" only'
    reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
    assert reply.status == "ok"
    assert reply.model_dump()["search_words"]["missing_phrases"] == [
        "water levels"
    ]


def test_picture_and_judge_use_the_same_setting(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    shown = picture(engine.extensions.steps, engine.extensions.summary)
    assert "scope" not in shown
    assert "-.->" not in shown
    asyncio.run(engine.turn(TurnRequest(query="氣候"), "test"))
    assert not any(op == "scope" for op, *_ in backend.calls)


@pytest.mark.parametrize(
    ("failure", "stage"),
    [
        ("map", "condition_filter_unavailable"),
        ("browse", "browse_unavailable"),
        ("withdrawals", "eligibility_unavailable"),
        ("retrieve", "retrieval_unavailable"),
        ("condition_states", "condition_filter_unavailable"),
    ],
)
def test_search_logs_one_failure(
    caplog, tmp_path, failure, stage, monkeypatch
):
    backend = ConversationFixture()
    settings = SETTINGS
    if failure == "withdrawals":
        settings = replace(settings, eligibility_root=tmp_path)
    else:
        backend.fail = failure
    if failure == "condition_states":
        backend.retrieval = {
            **report("氣候", conditions=CONDITIONS),
            "vector_fallback": True,
        }
    engine = ConversationEngine(settings, backend)
    request = ConditionEditRequest.model_validate(
        {
            "edit": {
                "op": "restore",
                "state": {"topic": "氣候", **CONDITIONS},
            },
            "state": {"topic": "水質"},
        }
    )
    if failure in {"map", "browse"}:
        from depositarai.api.conversation.execute import search

        async def missing(*_):
            return None

        monkeypatch.setattr(search.asyncio, "to_thread", missing)
        state = (
            {"browse": True}
            if failure == "browse"
            else {
                "topic": "水質",
                "place": "county:63000",
                "place_source": "map",
            }
        )
        request = ConditionEditRequest.model_validate(
            {
                "edit": {"op": "restore", "state": state},
                "state": {"topic": "氣候"},
            }
        )
    reply = asyncio.run(engine.turn(request, "test"))
    assert (reply.status, reply.message) == ("unavailable", UNAVAILABLE)
    assert reply.search is None
    assert reply.state == request.state
    assert stage not in reply.model_dump_json()
    assert [
        json.loads(line)
        for line in caplog.messages
        if "conversation_failed" in line
    ] == [
        {"event": "conversation_failed", "request_id": "test", "stage": stage}
    ]


@pytest.mark.parametrize(
    ("returned", "expected"),
    [
        (("private words", None), "expected one of"),
        (("read", "private words"), "read requires MessageReading"),
        (None, "return (outcome, value)"),
    ],
)
def test_failed_step_logs_only_the_contract(caplog, returned, expected):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Broken(Piece):
        Input = TurnRequest
        Output: ClassVar = {"read": MessageReading}

        async def run(self, turn, value):
            return returned

    engine.extensions.steps["read"] = step._replace(piece=Broken())
    reply = asyncio.run(
        engine.turn(TurnRequest(query="private words"), "test")
    )
    assert reply.status == "unavailable"
    assert "conversation_failed" in caplog.text
    assert json.loads(caplog.messages[-1])["step"] == "read"
    assert expected in caplog.text
    assert "private words" not in caplog.text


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


def test_read_uses_the_message_it_receives(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(lambda _: TurnRequest(query="只要 CSV"))
    original = TurnRequest(query="氣候", locale="en")
    asyncio.run(engine.turn(original, "test"))
    backend = engine.backend
    assert original.query == "氣候"
    assert backend.calls[0][1]["literal_query"] == "只要 CSV"
    assert backend.opinion_calls[0][1]["message"] == "只要 CSV"
    assert json.loads(backend.calls[1][1]["message"])["message"] == "只要 CSV"
    received = []

    class Judge(Piece):
        Input = MessageReading
        Output: ClassVar = {"reply": TurnResponse}

        async def run(self, turn, value):
            assert turn.locale == "en"
            assert turn.request.locale == "en"
            assert turn.request.query == "只要 CSV"
            received.append(value)
            return "reply", turn.answer(
                "Open", agent="hours", zh="營業時間", en="Hours"
            )

    step = engine.extensions.steps["judge"]
    engine.extensions.steps["judge"] = step._replace(
        piece=Judge(), targets={"reply": "end"}
    )
    asyncio.run(engine.turn(original, "test"))
    assert received[0].edits_only
    assert received[0].condition_mentions[0].field == "formats"


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        (
            {"query": "WQ-7 " * 200},
            "invalid TurnRequest.query: use 1 to 512 characters",
        ),
        ({"query": ""}, "invalid TurnRequest.query: use 1 to 512 characters"),
        (
            {"query": "🌊"},
            "invalid TurnRequest.query: "
            "use words or numbers, without control characters",
        ),
        ({"top_k": 0, "private": 1}, "invalid TurnRequest.top_k"),
        ({"scope_override": None}, "invalid TurnRequest.scope_override"),
        ({"earlier_topics": ""}, "invalid TurnRequest.earlier_topics"),
    ],
)
def test_the_log_blames_the_step_that_made_a_wrong_question(
    monkeypatch, caplog, change, failure
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(lambda value: value.model_copy(update=change))
    reply = asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert reply.status == "unavailable"
    assert not engine.backend.calls
    line = json.loads(caplog.messages[-1])
    assert (line["step"], line["failure"]) == ("rewrite", failure)


def test_a_new_question_is_cleaned_like_a_typed_one(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(
        lambda value: value.model_copy(update={"query": " ＣＳＶ\n data "})
    )
    asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert engine.backend.calls[0][1]["literal_query"] == "CSV data"


def test_a_new_question_reaches_each_step_of_a_literal_search(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    engine = rewriting(
        lambda value: value.model_copy(update={"query": "water quality"}),
        settings,
    )
    seen = []
    search = engine.extensions.steps["search"].piece
    original = search.run

    async def run(turn, value):
        seen.append((turn.request.query, value.state.topic))
        return await original(turn, value)

    monkeypatch.setattr(search, "run", run)
    reply = asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert reply.status == "ok"
    assert seen == [("water quality", "water quality")]


def rewriting(change, settings=SETTINGS):
    """Put a step before all others that changes the message."""
    engine = ConversationEngine(settings, ConversationFixture())
    first = "topic" if settings.literal_search else "read"
    step = engine.extensions.steps[first]

    class Rewrite(MessagePiece):
        Input = TurnRequest
        Output: ClassVar = {"message": TurnRequest}

        async def run(self, turn, value):
            return "message", change(value)

    engine.extensions.steps[first] = step._replace(entries=())
    engine.extensions.steps["rewrite"] = step._replace(
        piece=Rewrite(), targets={"message": first}
    )
    return engine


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
        (0, {"next": {"records": "end"}}, "SummaryRecords.*row 2"),
        (1, {"next": {"drafts": "check"}}, "missing.*incomplete"),
        (
            1,
            {"next": {"incomplete": "end", "drafts": "end"}},
            "SummaryDrafts.*row 3",
        ),
        (2, {"class": "missing.Check"}, "cannot import"),
    ],
)
def test_summary_errors_name_the_row_and_repair(
    tmp_path, monkeypatch, index, change, error
):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    plan = {"summary": yaml.safe_load(DEFAULT.read_bytes())["summary"]}
    row = plan["summary"][index]
    row.update(change)
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    with pytest.raises(
        SettingsError,
        match=f"flow.yaml: summary: row {index + 1}: .*{error}",
    ):
        extensions_from_environment()


def test_duplicate_summary_key_names_its_row(tmp_path, monkeypatch):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    line = "drafts: check"
    (tmp_path / "flow.yaml").write_text(
        DEFAULT.read_text().replace(line, f"{line}, {line}")
    )
    with pytest.raises(
        SettingsError, match="flow.yaml: summary: row 2: line .*next"
    ):
        extensions_from_environment()


def test_the_api_uses_the_sites_writer_and_translator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    shutil.copy(SITE_FLOW / "site_summary.py", tmp_path)
    plan = {"summary": yaml.safe_load(DEFAULT.read_bytes())["summary"]}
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


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_piece_exception_respects_cancellation(error, caplog):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Broken(Piece):
        Input = TurnRequest
        Output: ClassVar = {"read": MessageReading}

        async def run(self, turn, value):
            raise error("private words")

    engine.extensions.steps["read"] = step._replace(piece=Broken())
    task = engine.turn(TurnRequest(query="氣候"), "test")
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(task)
    else:
        assert asyncio.run(task).status == "unavailable"
        assert json.loads(caplog.messages[-1])["step"] == "read"
        assert json.loads(caplog.messages[-1])["kind"] == "RuntimeError"
        assert "private words" not in caplog.text
    assert engine.slots.used == 0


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


def test_worker_reports_broken_contract(caplog, monkeypatch):
    monkeypatch.setattr(
        overview.overview.Settings, "from_environment", lambda: SETTINGS
    )

    class Broken(Piece):
        Input = OverviewRequest
        Output: ClassVar = {"reply": SummaryReply}

        async def run(self, turn, value):
            return "reply", {"private words": value}

    backend = ConversationBackend()
    step = extensions_from_environment().summary["collect"]
    backend.summary = {
        "broken": step._replace(piece=Broken(), targets={"reply": "end"})
    }
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:1], catalog_manifest_sha256="b" * 64
    )
    with pytest.raises(BackendFailure, match="backend unavailable"):
        backend._exchange(
            "conversation_overview", request.model_dump_json().encode()
        )
    assert json.loads(caplog.messages[-1])["step"] == "broken"
    assert "reply requires SummaryReply" in caplog.text
    assert "private words" not in caplog.text


def test_overview_rejects_a_source_outside_the_request(monkeypatch):
    backend = ConversationFixture()
    backend.overview["sentences"][0]["sources"] = [1, 5]
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:2], catalog_manifest_sha256="b" * 64
    )
    _check_rejected_overview(monkeypatch, backend, request)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "ok"},
        {"status": "none"},
        {"status": "ok", "sentences": []},
        {"status": "none", "sentences": [{"text": "水。", "sources": [1]}]},
    ],
)
def test_worker_rejects_missing_or_inconsistent_sentences(fields):
    with pytest.raises(ValueError, match="sentences"):
        SummaryReply.model_validate(fields)


def test_summary_step_cannot_add_an_invisible_field():
    fields = {"status": "none", "sentences": []}
    reply = SummaryReply.model_validate(fields)
    with pytest.raises(ValueError, match="notice"):
        SummaryReply.model_validate({**fields, "notice": "private words"})
    with pytest.raises(TypeError):
        reply["notice"] = "private words"


def test_overview_rejects_unknown_worker_fields(monkeypatch):
    backend = ConversationFixture()
    backend.overview["notice"] = "private words"
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:1], catalog_manifest_sha256="b" * 64
    )
    _check_rejected_overview(monkeypatch, backend, request)


def _check_rejected_overview(monkeypatch, backend, request):
    monkeypatch.setattr(
        "depositarai.api.conversation.overview.reply.require_eligible",
        lambda *_: None,
    )
    reply = asyncio.run(
        OverviewEngine(SETTINGS, backend).overview(request, "test")
    )
    assert reply.status == "unavailable"
    assert not reply.sentences


def test_previous_site_picture_follows_the_steps(previous_site):
    site = previous_site.extensions
    for words, label in (
        (None, "queue full"),
        (yaml.safe_load(CHINESE_WORDS.read_text()), "排隊名額已滿"),
    ):
        shown = picture(site.steps, site.summary, words)
        assert "step_judge ==> step_plan" in shown
        assert "step_plan ==> step_apply" in shown
        assert "step_apply ==> step_search" in shown
        assert f"step_judge -.->|{label}| step_plain" in shown


def test_the_picture_follows_the_path_even_with_an_earlier_target_row():
    site = extensions_from_environment()
    steps = dict(reversed(site.steps.items()))
    shown = picture(steps, site.summary)
    assert "step_read ==> step_judge" in shown
    assert "step_search ==> reply" in shown


def test_the_picture_leads_from_a_message_to_the_summary():
    site = extensions_from_environment()
    shown = picture(site.steps, site.summary)
    usual = re.findall(r"^ +(\w+) ==> (\w+)$", shown, re.MULTILINE)
    ways = dict(usual)
    assert len(ways) == len(usual)
    way = ["message"]
    while way[-1] in ways:
        way.append(ways[way[-1]])
    assert " ".join(way) == (
        "message step_read step_judge step_plan step_apply step_search reply "
        "summary_collect summary_write summary_check overview"
    )
    assert "step_plan -->|no plan| step_plain" in shown
    assert "step_count --> step_apply" not in shown
    assert "step_judge -->|site has agents| step_agents" in shown
    assert "Models: subject model (scope), answer" in shown


def test_the_picture_puts_each_step_into_its_file():
    site = extensions_from_environment()
    shown = picture(site.steps, site.summary)
    frames = re.findall(
        r"subgraph (file\d)\[.*<br>(.*)\"\]\n((?: {12}.*\n)+)", shown
    )
    colors = {color for color, _, _ in frames}
    assert len(colors) == len(frames) == 7
    for color, file, boxes in frames:
        for name, box_color in re.findall(r"(\w+)\[.*:::(\w+)", boxes):
            assert box_color == color.replace("file", "color")
            link = f'src/depositarai/api/conversation/{file}" _blank'
            assert re.search(rf"click {name} href .*{link}", shown)
            assert Path(link.partition('"')[0]).is_file()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("summary: [{id: x}]\nsummary: []", "line 2: summary stands twice"),
        (
            "summary:\n- id: EXAMPLE_PRIVATE_TEXT\n  class: !!int xyz",
            "summary: row 1: line 3: class",
        ),
        (
            "message: [{}, {id: EXAMPLE_PRIVATE_TEXT, class: missing.Bad}]",
            "message: row 2: id",
        ),
        (
            "message: [{}, {id: x, class: EXAMPLE_PRIVATE_TEXT.Bad}]",
            "message: row 2: class",
        ),
        (
            "summary: [{id: x, class: "
            "depositarai.api.conversation.overview.ask.CollectRecords, "
            "next: {records: EXAMPLE_PRIVATE_TEXT}}]",
            "row 1: next.records",
        ),
        (
            "summary: [{id: x, class: "
            "depositarai.api.conversation.overview.ask.CollectRecords, "
            "next: {records: EXAMPLE_PRIVATE_TEXT, extra: end}}]",
            "row 1: next",
        ),
    ],
)
def test_flow_location_without_values(tmp_path, source, expected):
    (tmp_path / "flow.yaml").write_text(source)
    with pytest.raises(SettingsError) as caught:
        load.load(load.read_settings(None), tmp_path)
    assert expected in str(caught.value)
    assert "EXAMPLE_PRIVATE_TEXT" not in str(caught.value)


def test_installed_flow_is_read_once(monkeypatch):
    calls = []
    read = load.read_yaml

    def record(*args):
        calls.append(args[0])
        return read(*args)

    monkeypatch.setattr(load, "read_yaml", record)
    load._load_flow(None)
    assert calls == [DEFAULT]


def test_bad_connections_keep_file_text_out_of_service_errors(tmp_path):
    plan = rows()
    plan[1]["id"] = "private_source"
    plan[0]["entry"]["message"] = "private_source"
    plan[1]["next"]["read"] = "private_target"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(SettingsError) as caught:
        site_engine(tmp_path)
    assert "private_" not in str(caught.value)
    assert "row 2: next.read" in str(caught.value)
    assert "MessageReading" in str(caught.value)
    assert "row 3" in str(caught.value)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "private_source"},
        {"private_key": 1},
        {"next": {"private_outcome": "end"}},
    ],
)
def test_wrong_names_stay_out_of_service_errors(change):
    plan = rows()
    plan[1]["id"] = "private_source"
    plan[2].update(change)
    with pytest.raises(SettingsError) as caught:
        prepare(plan, MessagePiece)
    assert "private_" not in str(caught.value)
