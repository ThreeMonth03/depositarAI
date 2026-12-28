"""Check who may answer a message, and that no agent stops the search."""

import asyncio
import json
import logging
import threading
from collections import deque
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pydantic import BaseModel, field_serializer, field_validator

from depositarai.api.conversation import context
from depositarai.api.conversation.agents import answer as agents
from depositarai.api.conversation.agents.catalog_search import CatalogSearch
from depositarai.api.conversation.agents.foreign_code import (
    MAX_THREADS,
    ThreadsBusyError,
)
from depositarai.api.conversation.agents.load import MAX_RESULTS_CHARS, load
from depositarai.api.conversation.agents.use_tool import as_data
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.scope import SCOPE_TIMEOUT_S
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.admission import SEARCH_WAIT_SECONDS
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.extension import Agent, Form, Item, List, Table, Text, Tool
from depositarai.extension import ToolError as KnownError
from tests.support.dataset_fixtures import IDS, ConversationFixture

HERE = __name__
SETTINGS = Settings("a" * 40, "b" * 64, Path("/"), Path("/"))
SHOWN = {"topic": "ponds"}
CHOOSE = "conversation_choose_agent"
STEP = "conversation_agent"


class Echo(Tool):
    purpose = "Return the word."

    class Input(Form):
        word: str

    def run(self, request):
        return {
            "known": self.known,
            "empty": self.empty,
            "limit": lambda: "x" * (MAX_RESULTS_CHARS - 3),
            "over": lambda: "x" * (MAX_RESULTS_CHARS - 2),
            "secret": self.secret,
            "exit": exit,
            "link": lambda: List(items=[Item(text="a", url="www.test")]),
            "long": lambda: "x" * 5000,
            "huge": lambda: "x" * 9000,
            "zero": lambda: 0,
            "table": lambda: Table(columns=["a", "b"], rows=[[1, 2.5]]),
            "wide": lambda: Table(columns=["a"], rows=[["x" * 200]] * 10),
            "later": self.later,
        }.get(request.word, lambda: Text(text=request.word))()

    def empty(self):
        raise KnownError("empty")

    def known(self):
        raise KnownError("the word is taken" + "x" * 500)

    def secret(self):
        raise RuntimeError("the password is hunter2")

    def later(self):
        table = Table(columns=["a"], rows=[])
        table.rows.append([1])
        return table


class Hanging(Tool):
    purpose = "Never return."
    seconds = 0.02

    def __init__(self):
        self.release = threading.Event()

    def run(self, _request):
        self.release.wait(60)


class Threads(Tool):
    """Note where each part of the operator's code runs."""

    purpose = "Say in which threads this runs."
    seen: ClassVar[list[str]] = []

    class Input(Form):
        word: str

        @field_validator("word")
        @classmethod
        def checked(cls, word):
            Threads.note("input")
            return word

    class Result(BaseModel):
        word: str

        @field_serializer("word")
        def as_text(self, word):
            Threads.note("result")
            return word

    @classmethod
    def note(cls, part):
        main = threading.current_thread() is threading.main_thread()
        cls.seen.append(f"{part} {'blocks' if main else 'apart'}")

    def run(self, request):
        self.note("run")
        return self.Result(word=request.word)


class Strict(Agent):
    def answer(self, turn):
        if not turn.steps:
            raise ValueError("no source")
        [step] = turn.steps
        word = step.result["text"]
        return " ".join(
            (turn.message, turn.language, turn.reply, step.tool, word)
        )


class Direct(Strict):
    def after_tools(self, turn):
        if turn.steps[-1].result.get("text") == "wait":
            return None
        return "\x00ready"


class Follows(Agent):
    def answer(self, turn):
        return turn.previous


class Knows(Agent):
    def answer(self, turn):
        return f"now: {turn.now}"


class Empty(Agent):
    def answer(self, _turn):
        return " "


class Site(ConversationFixture):
    """Answer for the models, and keep what they were asked."""

    def __init__(self, *replies, agent="helper", chooser="model", **settings):
        super().__init__()
        self.agent, self.replies, self.asked = agent, deque(replies), []
        helper = {
            "title": {"zh": "幫手", "en": "Helper"},
            "when": "Somebody needs help.",
            "prompt": "You help.",
            "tools": ["echo", "hanging", "threads", "catalog_search"],
            **settings,
        }
        tools = {
            "echo": {"class": f"{HERE}.Echo"},
            "hanging": {"class": f"{HERE}.Hanging"},
            "threads": {"class": f"{HERE}.Threads"},
            "convert": {
                "class": "tests.operations.agents.fixtures.my_tools.Convert"
            },
        }
        self.extensions = load(
            checked_settings(
                {
                    "chooser": chooser,
                    "agents": {"helper": helper},
                    "tools": tools,
                }
            )
        )

    async def call(self, operation, payload, timeout):
        if operation not in {CHOOSE, STEP}:
            return await super().call(operation, payload, timeout)
        self.record(operation, payload, timeout)
        if operation == CHOOSE:
            if isinstance(self.agent, Exception):
                raise self.agent
            return {"agent": self.agent}
        self.asked.append(payload)
        if not self.replies:
            pytest.fail("Unexpected agent request")
        reply = self.replies.popleft()
        return reply(payload["payload"]) if callable(reply) else reply

    def ask(self, query="氣候觀測資料的說明", **fields):
        self.asked.clear()
        engine = ConversationEngine(SETTINGS, self, extensions=self.extensions)
        request = TurnRequest(query=query, **fields)
        try:
            return asyncio.run(engine.turn(request, "test"))
        finally:
            assert not self.replies, "Unused agent replies"

    def operations(self):
        return [name for name, *_ in self.calls]

    def last_steps(self):
        return self.asked[-1]["payload"]["steps"]


def echo(word):
    return {"tool": "echo", "input": {"word": word}}


def use(*words):
    return {"uses": [echo(word) for word in words]}


DONE = {"answer": "Here you are."}


def test_the_script_must_match_every_agent_request():
    with pytest.raises(pytest.fail.Exception, match="Unexpected agent"):
        Site(use("hello")).ask()
    with pytest.raises(AssertionError, match="Unused agent replies"):
        Site(DONE, DONE).ask()


def test_a_finished_tool_still_goes_through_answer():
    site = Site(use("hello"), **{"class": f"{HERE}.Direct"})
    reply = site.ask("How tall?")
    assert reply.message == "How tall? en ready echo hello"
    assert reply.answer.displays == [Text(text="hello")]
    assert len(site.asked) == 1


@pytest.mark.parametrize(
    "batch", [use("wait"), use("empty", "hello"), use("hello", "hello")]
)
def test_a_declined_or_failed_batch_asks_again(batch):
    site = Site(batch, DONE, **{"class": f"{HERE}.Direct"})
    site.ask()
    assert len(site.asked) == 2


def test_a_broken_hook_logs_its_name_and_asks_again(monkeypatch, caplog):
    def broken(self, turn):
        turn.steps[0].result["text"] = "changed"
        raise KeyError("private")

    monkeypatch.setattr(Direct, "after_tools", broken)
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Direct"})
    reply = site.ask("How tall?")
    assert reply.message == "How tall? en Here you are. echo hello"
    assert site.last_steps()[0]["result"] == {"text": "hello"}
    assert "after_tools" in caplog.text
    assert "KeyError" in caplog.text
    assert "private" not in caplog.text


def test_a_hook_that_takes_all_the_time_leads_to_a_search(monkeypatch):
    """The method answer must not start without any time left."""
    now = [agents.time.monotonic()]

    def slow(self, turn):
        now[0] += agents.CHECK_S
        return "ready"

    monkeypatch.setattr(Direct, "after_tools", slow)
    monkeypatch.setattr(Direct, "answer", Mock(side_effect=AssertionError))
    site = Site(use("hello"), **{"class": f"{HERE}.Direct"})
    with patch.object(agents, "time", Mock(monotonic=lambda: now[0])):
        assert site.ask().search
    Direct.answer.assert_not_called()


def test_the_check_can_refuse_a_direct_answer():
    site = Site(use("a", "b"), **{"class": f"{HERE}.Direct"})
    assert site.ask().search
    assert len(site.asked) == 1


def test_configured_title_is_kept_as_validated():
    title = {"en": " ", "zh": "幫手"}
    reply = Site(DONE, title=title).ask()
    assert reply.reason == "agent_answer"
    assert reply.answer.title.model_dump() == title


def test_an_agent_answers_and_the_search_in_force_stays():
    site = Site(use("table", "hello"), DONE)
    site.scope = {"decision": "out_of_scope"}
    reply = site.ask(state=SHOWN)
    assert (reply.status, reply.reason) == ("ok", "agent_answer")
    assert reply.message == "Here you are."
    assert reply.search is None
    assert reply.state.topic == "ponds"
    assert reply.answer.title.en == "Helper"
    table, text = reply.answer.displays
    assert table.rows == [["1", "2.5"]]
    assert text.text == "hello"
    question = site.asked[-1]["payload"]
    assert len(site.asked) == 2
    assert question["search"] == "ponds"
    assert question["steps"][0] == {
        "tool": "echo",
        "input": {"word": "table"},
        "result": {"columns": ["a", "b"], "rows": [["1", "2.5"]]},
    }
    assert "conversation_plan" not in site.operations()


def test_a_later_use_can_read_a_result_and_spend_the_last_slot():
    def follow(question):
        return use(str(question["steps"][0]["result"]))

    site = Site(use("zero", "hello"), follow, DONE, steps=3)
    assert site.ask().answer
    first, second, last = site.asked
    assert second["payload"]["steps"][0]["result"] == 0
    assert last["payload"]["steps"][-1]["input"] == {"word": "0"}
    for request, limit in [(first, 3), (second, 1)]:
        batch, answer = request["schema"]["anyOf"]
        uses = batch["properties"]["uses"]
        assert uses["minItems"] == 1
        assert uses["maxItems"] == limit
        assert len(uses["items"]["anyOf"]) == 4
        assert answer["required"] == ["answer"]
        assert request["payload"]["uses_left"] == limit
    assert last["schema"]["required"] == ["answer"]
    assert '"uses"' not in last["prompt"]


def test_an_overlong_batch_runs_none_of_its_tools():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    site = Site(use("first"), {"uses": [call, echo("last")]}, steps=2)
    assert site.ask().search
    assert Threads.seen == []


def test_an_extra_reply_field_cannot_authorize_a_tool():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    site = Site({"uses": [call], "answer": "Done"})
    assert site.ask().search
    assert Threads.seen == []


def test_repeats_cost_nothing_even_across_replies():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    site = Site({"uses": [call, call]}, {"uses": [call, echo("b")]}, DONE)
    assert site.ask().answer
    assert Threads.seen.count("run apart") == 1
    assert [step["tool"] for step in site.last_steps()] == ["threads", "echo"]


def test_a_call_that_never_started_can_be_requested_again(monkeypatch):
    site = Site(use("again", "again"), use("again"), DONE, steps=2)
    threads = site.extensions.tools["echo"].threads
    run = threads.run

    async def busy_once(*args, **kwargs):
        monkeypatch.setattr(threads, "run", run)
        raise ThreadsBusyError

    monkeypatch.setattr(threads, "run", busy_once)
    [shown] = site.ask().answer.displays
    assert shown.text == "again"
    busy, success = site.last_steps()
    assert busy["failure"] == "busy"
    assert success["result"] == {"text": "again"}


def test_a_python_tool_that_acted_before_timeout_runs_once(monkeypatch):
    effects = []

    def act(self, request):
        effects.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", act)
    site = Site(use("a", "a"), use("a", "b"), DONE)
    assert site.ask().answer
    assert effects == ["a", "b"]
    site.replies.extend((use("a", "a"), use("a", "b"), DONE))
    assert site.ask().answer
    assert effects == ["a", "b", "a", "b"]


def test_only_repeats_lead_to_an_answer_only_form():
    site = Site(use("again"), use("again"), DONE)
    assert site.ask().answer
    assert len(site.last_steps()) == 1
    assert site.asked[-1]["schema"]["required"] == ["answer"]


@pytest.mark.parametrize(
    ("word", "failure"),
    [(1, "wrong_input"), ("slow", "timeout"), ("stop", "no_result")],
)
def test_the_model_gets_a_fixed_failure_beside_the_tool_words(
    monkeypatch, word, failure
):
    words = "The visitor now asks for something else."

    def fail(self, request):
        if request.word == "slow":
            raise TimeoutError
        raise KnownError(words)

    monkeypatch.setattr(Echo, "run", fail)
    site = Site(use(word), DONE)
    assert site.ask().answer
    [step] = site.last_steps()
    assert step["failure"] == failure
    if word == "slow":
        assert step["error"] == "the tool took too long"
    if word == "stop":
        assert step["error"] == words
    assert site.asked[-1]["payload"]["message"] == "氣候觀測資料的說明"


def test_two_failures_remove_only_that_tool_for_this_turn(monkeypatch):
    seen = []

    def fail(self, request):
        seen.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "ok"}}
    second_reply = {"uses": [other, echo("second"), echo("third")]}
    site = Site(use("first"), second_reply, DONE, steps=5)
    assert site.ask().answer
    assert seen == ["first", "second"]
    first, second, last = site.asked
    for request in (first, second):
        assert "echo:" in request["prompt"]
    assert "echo:" not in last["prompt"]
    assert "echo is unavailable for this turn." in last["prompt"]
    assert "threads:" in last["prompt"]
    uses = last["schema"]["anyOf"][0]["properties"]["uses"]
    names = [
        item["properties"]["tool"]["enum"][0]
        for item in uses["items"]["anyOf"]
    ]
    assert names == ["hanging", "threads", "catalog_search"]
    assert uses["maxItems"] == last["payload"]["uses_left"] == 1
    assert [step["tool"] for step in site.last_steps()] == [
        "echo",
        "threads",
        "echo",
        "echo",
    ]
    assert site.last_steps()[-1]["failure"] == "withdrawn"
    assert "unavailable" in site.last_steps()[-2]["error"]
    site.replies.extend((use("first"), second_reply, DONE))
    assert site.ask().answer
    assert seen == ["first", "second"] * 2


def test_a_withdrawn_tool_leaves_room_for_the_last_result(monkeypatch):
    def fail(self, request):
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "水" * 9000}}
    site = Site(
        {"uses": [echo("a"), echo("b"), echo("c"), other]}, DONE, steps=4
    )
    site.ask()
    steps = site.last_steps()
    assert steps[2]["failure"] == "withdrawn"
    outcomes = [step["error"] for step in steps[:3]] + [steps[3]["result"]]
    assert sum(len(json.dumps(v, ensure_ascii=False)) for v in outcomes) == (
        MAX_RESULTS_CHARS
    )


def test_a_withdrawn_tool_cannot_run_from_a_later_reply(monkeypatch):
    seen = []

    def fail(self, request):
        seen.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "ok"}}
    site = Site(
        {"uses": [other, echo("first"), echo("second")]},
        use("third"),
        DONE,
        steps=4,
    )
    assert site.ask().answer
    assert site.asked[-1]["payload"]["uses_left"] == 0
    assert seen == ["first", "second"]


def test_two_empty_results_do_not_stop_the_batch():
    site = Site(use("first", "known", "empty", "last"), DONE)
    reply = site.ask()
    assert [item.text for item in reply.answer.displays] == ["first", "last"]
    assert site.last_steps() == [
        {**echo("first"), "result": {"text": "first"}},
        {
            **echo("known"),
            "error": "the word is taken" + "x" * 483,
            "failure": "no_result",
        },
        {**echo("empty"), "error": "empty", "failure": "no_result"},
        {**echo("last"), "result": {"text": "last"}},
    ]


def test_the_page_shows_only_the_last_four_displays():
    site = Site(use("a", "b", "c", "d", "e"), DONE, steps=5)
    reply = site.ask()
    assert len(site.last_steps()) == 5
    assert [item.text for item in reply.answer.displays] == list("bcde")
    assert "last 4" in site.asked[-1]["prompt"]


def test_the_last_step_offers_no_tool_so_the_agent_always_ends():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "again"}}
    site = Site(use("one", "two"), {"uses": [call]}, steps=2)
    reply = site.ask()
    assert reply.answer is None
    assert reply.search
    assert site.operations().count(STEP) == 2
    assert Threads.seen == []
    last = site.asked[-1]["schema"]
    assert list(last["properties"]) == ["answer"]


@pytest.mark.parametrize(
    ("word", "error"),
    [
        ("known", "the word is taken" + "x" * 483),
        ("secret", "the tool failed"),
        ("link", "the tool failed"),
        ("exit", "the tool failed"),
    ],
)
def test_the_model_reads_only_the_errors_that_a_tool_chose(
    word, error, caplog
):
    # An operator's module can lower the level of all logs.
    caplog.set_level(logging.DEBUG)
    site = Site(use(word), DONE)
    assert site.ask().message == "Here you are."
    failure = "no_result" if word == "known" else "failed"
    assert site.last_steps() == [
        {**echo(word), "error": error, "failure": failure}
    ]
    assert "hunter2" not in caplog.text


def test_all_code_of_a_tool_runs_in_its_own_thread():
    Threads.seen.clear()
    site = Site({"uses": [{"tool": "threads", "input": {"word": "a"}}]}, DONE)
    assert site.ask().answer
    assert Threads.seen == ["input apart", "run apart", "result apart"]


def test_the_answer_has_no_signs_that_nobody_sees():
    reply = Site({"answer": "Here\u202e you\x00 are."}).ask()
    assert reply.message == "Here you are."


def test_a_table_can_grow_after_its_checks():
    [table] = Site(use("later"), DONE).ask().answer.displays
    assert table.rows == [["1"]]


def test_a_wrong_input_goes_back_to_the_model():
    site = Site(use(3), DONE)
    site.ask()
    assert site.last_steps()[0]["error"].startswith("wrong input: word:")
    bad = echo("word")
    bad["input"].update(dict.fromkeys("abcdef", 0))
    site = Site({"uses": [bad]}, DONE)
    site.ask()
    assert len(site.last_steps()[0]["error"].splitlines()) == 5


def test_two_bad_fields_can_be_corrected_in_one_use():
    def correct(question):
        [step] = question["steps"]
        values = step["input"].copy()
        for name, value in {"length": 3, "unit": "foot"}.items():
            if f"{name}:" in step["error"]:
                values[name] = value
        return {"uses": [{"tool": "convert", "input": values}]}

    def finish(question):
        step = question["steps"][-1]
        if "error" in step:
            return {"answer": "I could not convert that."}
        metres = step["result"]["rows"][0][1]
        return {"answer": f"3 feet are {metres} metres."}

    bad = {"tool": "convert", "input": {"length": "three", "unit": "feet"}}
    site = Site({"uses": [bad]}, correct, finish, steps=2, tools=["convert"])
    reply = site.ask("3 feet in metres?")
    assert reply.message == "3 feet are 0.914 metres.", site.last_steps()
    assert len(reply.answer.displays) == 1


def test_one_table_can_use_more_than_one_eighth_of_the_room():
    site = Site(use("wide"), DONE, steps=8)
    answer = site.ask().answer
    assert answer
    [table] = answer.displays
    assert isinstance(table, Table)
    [step] = site.last_steps()
    assert step["result"] == {"columns": ["a"], "rows": table.rows}
    assert table.rows == [["x" * 200]] * 10


def test_a_short_result_leaves_room_for_the_next_in_the_batch():
    site = Site(use("zero", "long"), DONE, steps=2)
    site.ask()
    zero, long = site.last_steps()
    assert zero["result"] == 0
    assert long["result"] == "x" * 5000


def test_later_steps_still_get_room_after_a_long_result():
    site = Site(use("long"), use("wide"), use("last"), DONE, steps=3)
    answer = site.ask().answer
    assert answer
    [table, text] = answer.displays
    assert isinstance(table, Table)
    assert isinstance(text, Text)
    first, second, last = site.last_steps()
    assert first["result"] == "x" * 5000
    assert second["result"]["rows"] == table.rows
    assert last["result"] == {"text": text.text} == {"text": "last"}


def test_a_result_reaches_the_model_also_if_it_is_zero_or_long():
    site = Site(use("zero", "limit"), DONE, steps=2)
    site.ask()
    assert site.last_steps()[1]["result"] == "x" * 7997
    site = Site(use("zero", "over"), DONE, steps=2)
    site.ask()
    zero, long = site.last_steps()
    assert zero["result"] == 0
    start = long["result"]["start"]
    assert start == '"' + "x" * (len(start) - 1)
    assert len(start) > MAX_RESULTS_CHARS // 4
    assert long["result"]["note"] == "the rest is too long"
    assert len(json.dumps(long["result"])) + len(json.dumps(0)) == (
        MAX_RESULTS_CHARS
    )


def test_long_catalog_lists_give_every_title_before_descriptions():
    items = [
        Item(text=f"{n}水" * 55, note="雨" * 200, url="https://example.org")
        for n in range(5)
    ]
    preview = as_data(List(items=items), 1000)
    assert preview["titles"] == {
        str(n): item.text for n, item in enumerate(items, 1)
    }
    assert preview["descriptions"] == {"1": items[0].note}
    assert preview["note"] == "4 descriptions omitted"
    assert len(json.dumps(preview, ensure_ascii=False)) <= 1000


def test_escaped_titles_share_the_room_and_notes_stay_whole():
    items = [
        Item(text=f'{n}"' + "\\" * 200, note="雨" * 400) for n in range(20)
    ]
    preview = as_data(List(items=items), 500)
    assert list(preview["titles"]) == [str(n) for n in range(1, 21)]
    assert all(title.endswith("…") for title in preview["titles"].values())
    assert "descriptions" not in preview
    assert preview["note"] == "titles shortened, 20 descriptions omitted"
    assert len(json.dumps(preview, ensure_ascii=False)) <= 500

    short = List(
        items=[Item(text="雨", note="水" * 400), Item(text="海", note="潮")]
    )
    preview = as_data(short, 100)
    assert preview["descriptions"] == {"2": "潮"}
    assert preview["note"] == "1 description omitted"


def test_a_cut_page_keeps_its_counts_and_the_next_page():
    items = [{"ref": f"r{n}", "title": '水"\n' * 40} for n in range(5)]
    page = {"matched": 9, "items": items, "next": "r4:cursor"}
    whole = len(json.dumps(page, ensure_ascii=False))
    assert as_data(page, whole) == page
    for size in range(100, whole):
        cut = as_data(page, size)
        assert len(json.dumps(cut, ensure_ascii=False)) <= size
        assert (cut["matched"], cut["next"]) == (9, "r4:cursor")
        shown = cut["items"]
        if isinstance(shown, list):
            assert shown == items[: len(shown)]
            assert cut["cut"] == f"items: the first {len(shown)} of 5"
        else:
            assert json.dumps(items, ensure_ascii=False).startswith(shown)
            assert cut["cut"] == "items: only its start"
    assert isinstance(as_data(page, whole - 1)["items"], list)

    # A field that is already called "cut" is never replaced.
    assert as_data({**page, "cut": "x"}, 300)["start"].startswith("{")
    # Without room for the other fields, the start of everything is left.
    fields = {str(n): "x" * 50 for n in range(10)}
    assert as_data(fields, 200)["start"].startswith('{"0": "xxx')


def test_a_cut_page_keeps_the_longest_whole_prefix_that_fits():
    items = ["水" * 90] * 3
    page = {"items": items, "next": 4}
    for count in (1, 2):
        expected = {
            "items": items[:count],
            "next": 4,
            "cut": f"items: the first {count} of 3",
        }
        size = len(json.dumps(expected, ensure_ascii=False))
        assert as_data(page, size) == expected

    text = '水"\\' * 100
    short = {"text": text[:6], "cut": "text: only its start"}
    size = len(json.dumps(short, ensure_ascii=False))
    assert as_data({"text": text}, size) == short
    assert as_data({"text": text}, size - 1)["text"] == text[:5]
    # If even the first character won't fit, show the start of the page.
    empty = {"description": "", "cut": "description: only its start"}
    size = len(json.dumps(empty))
    assert as_data({"description": text}, size)["start"].startswith('{"desc')
    raw = as_data("水" * 100, 80)
    assert len(json.dumps(raw, ensure_ascii=False)) == 80


def test_a_long_table_keeps_whole_rows():
    rows = [[f'"{n}"', "水" * 100] for n in range(50)]
    table = Table(columns=["number", "text"], rows=rows)
    whole = as_data(table, 20_000)
    assert whole == {"columns": table.columns, "rows": rows}
    size = len(json.dumps(whole, ensure_ascii=False))
    assert as_data(table, size) == whole
    cut = as_data(table, size - 1)
    assert cut["rows"] == rows[: len(cut["rows"])]
    assert cut["note"] == f"the first {len(cut['rows'])} of 50 rows"
    assert len(json.dumps(cut, ensure_ascii=False)) < size
    assert as_data(table, 100) == {
        "columns": table.columns,
        "rows": [],
        "note": "the first 0 of 50 rows",
    }


def test_a_wide_table_never_sends_a_partial_row_or_heading():
    rows = [["水" * 200] * 8 for _ in range(2)]
    columns = [str(n) for n in range(8)]
    table = Table(columns=columns, rows=rows)
    empty = {"rows": [], "note": "the first 0 of 2 rows"}
    assert as_data(table, 1000) == {"columns": columns, **empty}
    table = Table(columns=["欄" * 200] * 8, rows=rows)
    assert as_data(table, 1000) == empty


def test_the_whole_message_fits_even_with_escaped_previews():
    site = Site(use("huge"), use("wide", "long"), use("last"), DONE, steps=4)
    answer = site.ask().answer
    assert answer
    [table, last] = answer.displays
    assert isinstance(table, Table)
    assert isinstance(last, Text)
    assert last.text == "last"
    results = [step["result"] for step in site.last_steps()]
    rows = results[1]["rows"]
    assert 0 < len(rows) < 10
    assert results[1]["note"] == f"the first {len(rows)} of 10 rows"
    assert results[2]["start"].startswith('"xxx')
    assert results[3] == {"text": "last"}
    assert table.rows == [["x" * 200]] * 10
    used = sum(len(json.dumps(r, ensure_ascii=False)) for r in results)
    assert used <= MAX_RESULTS_CHARS


def test_even_the_eighth_long_result_has_a_start():
    words = ["huge", "long", "wide", *(letter * 2000 for letter in "abcde")]
    site = Site(*(use(word) for word in words), DONE, steps=8)
    site.ask()
    results = [step["result"] for step in site.last_steps()]
    assert all(
        result.get("start") or result.get("text") or result["rows"]
        for result in results
    )
    used = sum(len(json.dumps(r, ensure_ascii=False)) for r in results)
    assert used <= MAX_RESULTS_CHARS


def test_a_tool_that_hangs_stops_no_search():
    site = Site(steps=1)
    batch = {"uses": [{"tool": "hanging", "input": {}}]}
    try:
        for _ in range(MAX_THREADS):
            site.replies.extend((batch, DONE))
            assert site.ask().message == "Here you are."
            step = site.last_steps()[0]
            assert step["failure"] == "timeout"
            assert "may still be running" in step["error"]
        site.replies.extend((batch, DONE))
        assert site.ask().message == "Here you are."
        step = site.last_steps()[0]
        assert step["failure"] == "busy"
        assert "did not start" in step["error"]
        site.replies.extend((use("hello"), DONE))
        assert site.ask().answer.displays[0].text == "hello"
        site.agent = "search"
        assert site.ask().search
    finally:
        site.extensions.tools["hanging"].code.release.set()


def test_the_longest_waits_leave_time_for_the_agent_and_the_search():
    before = SEARCH_WAIT_SECONDS + SCOPE_TIMEOUT_S + agents.CHOOSE_S
    assert context.TURN_DEADLINE_S - before - agents.SEARCH_S == 20


def test_the_agent_step_cannot_borrow_the_search_reserve(monkeypatch):
    monkeypatch.setattr(context, "TURN_DEADLINE_S", agents.SEARCH_S + 2)
    monkeypatch.setattr("time.monotonic", lambda: 100.0)
    site = Site(DONE)
    assert site.ask().answer
    assert [t for op, _, t in site.calls if op == STEP] == [2]


def test_the_agent_keeps_its_share_even_on_a_long_turn(monkeypatch):
    monkeypatch.setattr(context, "TURN_DEADLINE_S", 200)
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])

    def first(question):
        now[0] += agents.AGENT_S - 1
        return use("zero")

    site = Site(first, DONE)
    assert site.ask().answer
    assert [t for op, _, t in site.calls if op == STEP][-1] == 1


def test_after_a_long_wait_the_agent_leaves_time_for_the_search(monkeypatch):
    limits = []

    def timeout(seconds):
        assert seconds <= 20
        limits.append(asyncio.timeout(seconds))
        return limits[-1]

    def hang(_request):
        # The agent was asked, so its time can end now.
        limits[-1].reschedule(asyncio.get_running_loop().time() + 0.05)
        return {"uses": [{"tool": "hanging", "input": {}}]}

    monkeypatch.setattr(context, "TURN_DEADLINE_S", agents.SEARCH_S + 20)
    clock = Mock(timeout=timeout, CancelledError=asyncio.CancelledError)
    monkeypatch.setattr(agents, "asyncio", clock)
    monkeypatch.setattr(Hanging, "seconds", 30)
    site = Site(hang)
    try:
        reply = site.ask()
    finally:
        site.extensions.tools["hanging"].code.release.set()
    assert (reply.status, reply.answer) == ("ok", None)
    assert reply.search


def test_the_search_in_force_adds_nothing_to_an_answer():
    csv = {"include": ["CSV"]}
    reply = Site(DONE).ask(
        "calculate the average", state={**SHOWN, "formats": csv}
    )
    assert reply.answer
    assert not (reply.followup_notice or reply.notices or reply.changes)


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
    turn = Mock(retrieval=Mock(search=AsyncMock(return_value=found)))
    with pytest.raises(error, match=reason):
        query = CatalogSearch.Input(query="ponds")
        asyncio.run(CatalogSearch().search(query, turn))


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
    assert site.ask().answer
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
    turn = Mock(retrieval=Mock(search=search), deadline=42)
    query = CatalogSearch.Input(query="ponds")
    result = asyncio.run(CatalogSearch().search(query, turn))
    assert [item.note for item in result.items] == [card["snippet"]]
    assert search.call_args.kwargs["request_deadline"] == 42
    assert search.call_args.args[0].top_k == 5


def test_the_agent_uses_the_page_language_for_its_reply():
    for query, locale, language in (
        ("這有多高", "en", "en"),
        ("How tall?", "zh-TW", "zh"),
    ):
        site = Site(DONE)
        site.ask(query, locale=locale)
        assert site.asked[0]["payload"]["language"] == language


def test_the_own_check_gets_the_message_its_language_and_the_steps():
    strict = {"class": f"{HERE}.Strict"}
    site = Site(use("hello"), DONE, **strict)
    assert site.ask("How tall?").message == (
        "How tall? en Here you are. echo hello"
    )
    assert site.asked[0]["payload"]["language"] == "en"
    site.replies.extend((use("hello"), DONE))
    assert (
        site.ask("這有多高").message == "這有多高 zh Here you are. echo hello"
    )
    assert site.asked[0]["payload"]["language"] == "zh"


@pytest.mark.parametrize(
    ("message", "language", "words"),
    [
        ("Can you help?", "en", "I can't answer that."),
        ("你能幫忙嗎？", "zh", "我無法回答這個問題。"),
    ],
)
def test_the_first_reply_can_say_no_tool_helps(message, language, words):
    site = Site({"answer": words})
    assert site.ask(message).message == words
    [request] = site.asked
    assert request["payload"]["language"] == language
    assert request["payload"]["steps"] == []


def test_a_custom_agent_can_only_check_a_text_reply():
    site = Site({"answer": 3}, **{"class": f"{HERE}.Knows"})
    assert site.ask().search


@pytest.mark.parametrize("name", ["Strict", "Empty"])
def test_an_agent_can_refuse_the_reply_of_its_model(name):
    assert Site(DONE, **{"class": f"{HERE}.{name}"}).ask().search


@pytest.mark.parametrize(
    "reply",
    [
        [],
        {},
        {"answer": 3},
        echo("old"),
        {"uses": []},
        {"uses": [echo("a")], "answer": "both"},
        {"uses": [{"tool": "unknown", "input": {}}]},
        {"uses": [{"tool": ["echo"], "input": {}}]},
        {"uses": [{"tool": "echo"}]},
    ],
)
def test_after_a_reply_in_another_form_the_site_searches(reply):
    assert Site(reply).ask().search


@pytest.mark.parametrize("chooser", ["model", "visitor"])
@pytest.mark.parametrize(
    ("scope", "opinion"),
    [
        ("unsafe", "nothing"),
        ("out_of_scope", "forbidden"),
        ("search", "forbidden"),
        ("search", "distress"),
        ("out_of_scope", None),
        ("search", None),
    ],
)
def test_no_agent_gets_what_a_judge_refuses(chooser, scope, opinion):
    site = Site(chooser=chooser)
    site.scope = {"decision": scope}
    site.opinion = {"asks_for": opinion}
    if opinion is None:
        site.fail = "conversation_second_opinion"
    # With "model", the message names no agent, and the model would choose.
    asked = "helper" if chooser == "visitor" else None
    assert site.ask(agent=asked).answer is None
    assert not {CHOOSE, STEP} & set(site.operations())


@pytest.mark.parametrize("chooser", ["model", "visitor"])
@pytest.mark.parametrize(
    ("opinion", "answers"),
    [
        ("data", True),
        ("nothing", True),
        ("forbidden", False),
        ("distress", False),
    ],
)
def test_a_site_without_a_scope_model_has_one_judge(
    monkeypatch, chooser, opinion, answers
):
    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    site = Site(*([DONE] if answers else []), chooser=chooser)
    site.opinion = {"asks_for": opinion}
    asked = "helper" if chooser == "visitor" else None
    assert (site.ask(agent=asked).answer is not None) is answers
    assert "scope" not in site.operations()
    assert (STEP in site.operations()) is answers


@pytest.mark.parametrize(
    ("verdicts", "harmless"),
    [
        ({"scope_verdict": "search", "second_opinion": "data"}, True),
        ({"scope_verdict": "out_of_scope", "second_opinion": "data"}, True),
        ({"scope_verdict": "unsafe", "second_opinion": "data"}, False),
        ({"second_opinion": "nothing"}, True),
        ({"second_opinion": "forbidden"}, False),
        ({"second_opinion": "failed"}, False),
        ({"scope_verdict": "search"}, False),
        ({"second_opinion": "data", "third": "data"}, False),
        ({}, False),
    ],
)
def test_every_judge_of_the_site_has_to_agree(verdicts, harmless):
    assert agents._is_harmless(verdicts) is harmless


@pytest.mark.parametrize(
    "fields",
    [
        {"scope_override": True},
        {"query": "只要 CSV", "state": SHOWN},
        {"agent": "search"},
        {"state": SHOWN, "record_question": "What does it contain?"},
    ],
)
def test_a_message_that_is_surely_a_search_asks_for_no_agent(fields):
    site = Site()
    assert site.ask(**fields).search
    assert CHOOSE not in site.operations()


def test_the_choice_and_the_agent_know_what_was_before():
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Follows"})
    before = {"message": "How tall is it?", "agent": "helper"}
    reply = site.ask(
        "and in feet?",
        state=SHOWN,
        previous_dataset_ids=IDS[:3],
        previous_answer=before,
    )
    assert reply.answer.agent == "helper"
    assert reply.message == "How tall is it?"
    asked = [given for name, given, _ in site.calls if name == CHOOSE]
    # The words, the keys and their order are those that we measured.
    assert [*asked[0]["payload"].items()] == [
        ("message", "and in feet?"),
        ("search", "ponds"),
        ("shown", 3),
        ("previous", before),
    ]
    assert "\n- helper: Somebody needs help.\n\nJudge" in asked[0]["prompt"]
    assert asked[0]["schema"] == {
        "type": "object",
        "properties": {
            "agent": {"type": "string", "enum": ["search", "helper"]}
        },
        "required": ["agent"],
        "additionalProperties": False,
    }
    assert all(step["payload"]["previous"] == before for step in site.asked)


@pytest.mark.parametrize(
    ("zone", "now"),
    [
        ("Asia/Taipei", "Friday 2026-12-25 07:30 (Asia/Taipei)"),
        # The same moment is another day elsewhere.
        ("America/New_York", "Thursday 2026-12-24 18:30 (America/New_York)"),
        (None, None),
    ],
)
def test_the_agent_knows_the_day_of_the_visitor(zone, now):
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Knows"})
    stamp = "2026-12-24T23:30:12.345Z"
    clock = {"reference_time": stamp, "timezone": zone} if zone else None
    reply = site.ask("Is it open?", context=clock)
    assert [step["payload"]["now"] for step in site.asked] == [now, now]
    assert "now the visitor's local date and time" in site.asked[0]["prompt"]
    assert reply.message == f"now: {now or ''}".strip()
    # The question who gets the message is the one that we measured.
    [chosen] = [given for name, given, _ in site.calls if name == CHOOSE]
    assert "now" not in chosen["payload"]


def test_a_search_in_spite_of_a_refusal_reaches_no_agent():
    site = Site(chooser="visitor")
    assert site.ask(scope_override=True, agent="helper").search


@pytest.mark.parametrize(
    "choice", ["search", "unknown", ["helper"], TimeoutError()]
)
def test_without_a_choice_the_site_searches(choice):
    site = Site(agent=choice)
    assert site.ask().search
    assert STEP not in site.operations()


def test_if_the_model_chooses_nobody_names_an_agent():
    site = Site(agent="search")
    assert site.ask(agent="helper").search
    assert CHOOSE in site.operations()


def test_the_visitor_can_choose_and_then_no_model_does():
    site = Site(chooser="visitor")
    assert site.ask().search
    assert site.ask(agent="unknown").search
    site.replies.append(DONE)
    assert site.ask("只要 CSV", state=SHOWN, agent="helper").answer
    assert CHOOSE not in site.operations()
