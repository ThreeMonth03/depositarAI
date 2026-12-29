"""Check what the model and the agent see after a batch."""

import asyncio
import json
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.agents import answer
from depositarai.api.conversation.agents.foreign_code import (
    ForeignCode,
    ThreadsBusyError,
)
from depositarai.api.conversation.agents.use_tool import as_data
from depositarai.extension import Item, List, ToolError
from tests.api.conversation.fixtures.agents import (
    DONE,
    HERE,
    Direct,
    Site,
    use,
)


def direct(*replies):
    return Site(*replies, **{"class": f"{HERE}.Direct"})


def test_only_the_answer_needs_a_worker_without_a_hook():
    site = Site(use("hello"), DONE)
    worker = site.extensions.agents["helper"].threads
    worker.running = 4
    # The plain answer still needs a thread. Only that failure is reported.
    explain = Mock()
    site.extensions = replace(site.extensions, explain=explain)
    assert site.ask().search
    assert len(site.asked) == 2
    assert explain.call_count == 1
    assert "agent helper" in explain.call_args.args[0]


@pytest.mark.parametrize("value", [False, 1, type("Text", (str,), {})("x")])
def test_a_bad_proposal_is_explained_and_the_model_answers(monkeypatch, value):
    monkeypatch.setattr(Direct, "after_tools", lambda self, turn: value)
    site = direct(use("hello"), DONE)
    explain = Mock()
    site.extensions = replace(site.extensions, explain=explain)
    assert (
        site.ask("How tall?").message
        == "How tall? en Here you are. echo hello"
    )
    method, error = explain.call_args.args
    assert "after_tools" in method
    assert isinstance(error, ValueError)


def test_cancelling_a_hook_cancels_the_turn(monkeypatch):
    async def run(self, function, *args, seconds):
        if function.__name__ == "after_tools":
            raise asyncio.CancelledError
        return function(*args)

    monkeypatch.setattr(ForeignCode, "run", run)
    site = direct(use("hello"))
    with pytest.raises(asyncio.CancelledError):
        site.ask()
    assert len(site.asked) == 1


@pytest.mark.parametrize("deadline", [False, True])
@pytest.mark.parametrize(
    "cleanup", [asyncio.CancelledError, RuntimeError, TimeoutError, ToolError]
)
def test_an_interrupted_batch_records_only_finished_calls(
    monkeypatch, caplog, deadline, cleanup
):
    async def run(self, function, *args, seconds):
        word = args[1]["word"]
        if word == "crowded":
            raise ThreadsBusyError
        if word == "last":
            if deadline:
                limit.reschedule(0)
            else:
                asyncio.current_task().cancel()
            try:
                await asyncio.Event().wait()
            finally:
                # The cleanup of a cancelled call can fail, too.
                raise cleanup
        return function(*args)

    def timeout(seconds):
        nonlocal limit
        limit = asyncio.timeout(seconds)
        return limit

    limit = None
    clock = Mock(timeout=timeout, CancelledError=asyncio.CancelledError)
    monkeypatch.setattr(answer, "asyncio", clock)
    monkeypatch.setattr(ForeignCode, "run", run)
    site = Site(use("private", "known", "crowded", "last"))
    if deadline:
        assert site.ask().search
    else:
        with pytest.raises(asyncio.CancelledError):
            site.ask()
    [record] = [
        json.loads(line)
        for line in caplog.messages
        if "conversation_agent_batch_interrupted" in line
    ]
    assert record == {
        "event": "conversation_agent_batch_interrupted",
        "request_id": "test",
        "completed": [
            {"tool": "echo", "outcome": "ok"},
            {"tool": "echo", "outcome": "no_result"},
        ],
    }


def test_an_interrupted_batch_omits_the_tool_withdrawn_before_its_use(
    monkeypatch, caplog
):
    async def run(self, function, *args, seconds):
        if args[1]["word"] == "last":
            raise asyncio.CancelledError
        raise TimeoutError

    monkeypatch.setattr(ForeignCode, "run", run)
    batch = use("one", "two", "three")
    batch["uses"].append({"tool": "threads", "input": {"word": "last"}})
    site = Site(batch, steps=4)
    with pytest.raises(asyncio.CancelledError):
        site.ask()
    [record] = [
        json.loads(line)
        for line in caplog.messages
        if "conversation_agent_batch_interrupted" in line
    ]
    assert record["completed"] == [{"tool": "echo", "outcome": "timeout"}] * 2


def test_an_empty_proposal_is_checked_like_an_empty_answer(monkeypatch):
    monkeypatch.setattr(Direct, "after_tools", lambda self, turn: "")
    monkeypatch.setattr(Direct, "answer", lambda self, turn: turn.reply)
    site = direct(use("hello"))
    assert site.ask().search
    assert len(site.asked) == 1


@pytest.mark.parametrize("spent", [4.5, 5])
def test_the_hook_and_the_check_share_one_budget(monkeypatch, spent):
    now = [float(round(time.monotonic()))]
    waits = []

    async def run(self, function, *args, seconds):
        if function.__name__ == "offer":
            waits.append(seconds)
            now[0] += spent
        elif function.__name__ == "_shown":
            waits.append(seconds)
        return function(*args)

    def offer(self, turn):
        assert turn.reply == ""
        assert [s.result["text"] for s in turn.steps] == ["hello"]
        return "ready"

    monkeypatch.setattr(ForeignCode, "run", run)
    monkeypatch.setattr(Direct, "after_tools", offer)
    monkeypatch.setattr(answer, "time", Mock(monotonic=lambda: now[0]))
    site = direct(use("hello"))
    reply = site.ask("How tall?")
    if spent == 5:
        assert reply.search
        assert waits == [5]
    else:
        assert reply.message == "How tall? en ready echo hello"
        assert waits == [5, 0.5]


def test_the_page_keeps_the_last_four_displays():
    reply = Site(
        use("one", "two", "three", "four", "five"), DONE, steps=5
    ).ask()
    assert [item.text for item in reply.answer.displays] == [
        "two",
        "three",
        "four",
        "five",
    ]


def test_a_preview_spends_its_last_character_on_a_whole_title():
    items = [
        Item(text="A", url="https://example.test/" + "x" * 200),
        Item(text="B" * 80),
    ]
    titles = {"1": "A", "2": "B" * 80}
    size = len(json.dumps({"titles": titles}))
    assert as_data(List(items=items), size) == {"titles": titles}
    short = as_data(List(items=items), size - 1)
    assert short["note"] == "titles shortened"
    assert short["titles"]["1"] == "A"
    assert short["titles"]["2"].endswith("…")
    assert len(json.dumps(short, ensure_ascii=False)) == size - 1


def test_a_preview_includes_a_description_that_just_fits():
    items = [
        Item(text="A", note="river"),
        Item(text="B", note="x" * 200),
    ]
    preview = {
        "titles": {"1": "A", "2": "B"},
        "descriptions": {"1": "river"},
        "note": "1 description omitted",
    }
    size = len(json.dumps(preview))
    assert as_data(List(items=items), size) == preview
    assert as_data(List(items=items), size - 1) == {
        "titles": preview["titles"],
        "note": "2 descriptions omitted",
    }

    # A complete preview avoids the cost of an omission notice.
    complete = {"titles": preview["titles"], "descriptions": {"1": "river"}}
    items[1] = Item(text="B", url="https://example.test/")
    assert as_data(List(items=items), len(json.dumps(complete))) == complete


def test_the_titles_fit_exactly_even_when_the_notes_do_not():
    item = Item(text="A" * 100, note="water" * 70)
    full = {"titles": {"1": item.text}, "note": "1 description omitted"}
    size = len(json.dumps(full))
    assert as_data(List(items=[item]), size) == full
    trimmed = as_data(List(items=[item]), size - 1)
    assert trimmed["titles"]["1"].endswith("…")
    assert len(json.dumps(trimmed, ensure_ascii=False)) == size - 1


@pytest.mark.parametrize(
    ("title", "notes", "message"),
    [
        ("水" * 300, 0, "titles cut"),
        ("水" * 300, 1, "all text cut"),
        ('"', 20, "all text cut"),
    ],
)
def test_the_smallest_share_keeps_every_item_number(title, notes, message):
    items = [
        Item(text=title, note="雨" * 400 if n < notes else "")
        for n in range(20)
    ]
    preview = as_data(List(items=items), 250)
    assert preview["note"] == message
    assert list(preview["titles"]) == [str(n) for n in range(1, 21)]
    assert len(json.dumps(preview, ensure_ascii=False)) <= 250


def test_a_single_ellipsis_per_title_can_fill_the_share():
    items = [Item(text="水" * 300, note="雨") for _ in range(20)]
    items[0] = Item(text="水", note="雨")
    expected = {
        "titles": {"1": "水", **{str(n): "…" for n in range(2, 21)}},
        "note": "titles shortened, 20 descriptions omitted",
    }
    size = len(json.dumps(expected, ensure_ascii=False))
    assert as_data(List(items=items), size) == expected
