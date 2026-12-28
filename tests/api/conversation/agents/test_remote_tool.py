"""Check what an agent gets from the tool of an MCP server."""

import asyncio
import json
import logging
import tracemalloc
from contextvars import Context
from types import SimpleNamespace

import pytest
import yaml

from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.remote_tool import read_result
from depositarai.api.conversation.agents.use_tool import use_tool
from depositarai.api.conversation.wire.agent_settings import (
    SettingsError,
    checked_settings,
)
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.extension import Table, ToolError
from depositarai.operations.agents import mcp
from depositarai.transport.http import UrllibTransport
from tests.support.mcp_server import play, reply, result

SETTINGS = {
    "services": {
        "maps": {"address": "https://maps.example", "provider": "Maps"}
    },
    "tools": {
        "find": {
            "mcp": "maps",
            "tool": "findPlace",
            "purpose": "Find a place.",
            "seconds": 2,
            "input": {
                "the-name": {"type": "string", "description": "A name"},
                "kinds": {
                    "type": "string",
                    "enum": ["park", "lake"],
                    "list": True,
                    "optional": True,
                },
                "limit": {"type": "integer", "optional": True},
            },
        }
    },
}


@pytest.fixture
def use(monkeypatch):
    """Let an agent use the tool on a server with this reply."""
    stops = []

    def used(answer, **given):
        address, got, stop = play(answer)
        monkeypatch.setattr("depositarai.api.shared.mcp.KNOWN", {address})
        stops.append(stop)
        settings = checked_settings(SETTINGS)
        settings.services["maps"].address = address
        given = {"the-name": "Pond", "kinds": None, "limit": None, **given}
        turn = SimpleNamespace(request_id="r-1", timing={})
        step, shown = asyncio.run(
            use_tool(turn, load(settings), "find", given, 500)
        )
        return step, shown, got

    yield used
    for stop in stops:
        stop()


def test_the_site_starts_without_asking_a_server(monkeypatch):
    monkeypatch.delattr(UrllibTransport, "send")
    tool = load(checked_settings(SETTINGS)).tools["find"]
    assert tool.code.purpose == "Find a place."
    # A request must not go on after nobody waits for the tool any more.
    assert tool.code.seconds == tool.seconds == 2
    kind = {"type": "string", "enum": ["park", "lake"]}
    assert tool.form == {
        "type": "object",
        "properties": {
            "the-name": {"type": "string", "description": "A name"},
            "kinds": {
                "anyOf": [{"type": "array", "items": kind}, {"type": "null"}]
            },
            "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "required": ["the-name", "kinds", "limit"],
        "additionalProperties": False,
    }


@pytest.mark.parametrize(("end", "expected"), [(11, 11), (20, 12)])
def test_a_late_worker_keeps_the_earlier_end(monkeypatch, end, expected):
    extensions = load(checked_settings(SETTINGS))
    turn = SimpleNamespace(request_id="r-1", timing={})
    clock = SimpleNamespace(monotonic=lambda: 10)
    deadlines = []

    async def late(function, *args, seconds):
        clock.monotonic = lambda: 10.5
        return Context().run(function, *args)

    def ask(self, method, **params):
        deadlines.append(self.deadline)
        return {"content": []}

    agents = "depositarai.api.conversation.agents"
    monkeypatch.setattr(f"{agents}.use_tool.time", clock)
    monkeypatch.setattr(f"{agents}.remote_tool.time", clock)
    monkeypatch.setattr(extensions.tools["find"].threads, "run", late)
    monkeypatch.setattr(mcp.Server, "ask", ask)
    with before_deadline(end):
        step, _ = asyncio.run(
            use_tool(turn, extensions, "find", {"the-name": "Pond"}, 500)
        )
    assert not step.error
    assert deadlines == [expected]


def test_an_argument_named_like_a_schema_keyword_is_still_a_field():
    find = {**SETTINGS["tools"]["find"], "input": {"$ref": {"type": "string"}}}
    settings = checked_settings({**SETTINGS, "tools": {"find": find}})
    tool = load(settings).tools["find"]
    assert tool.form["properties"] == {"$ref": {"type": "string"}}
    given = {"$ref": "Pond"}
    assert tool.code.Input.model_validate(given).model_dump(by_alias=True) == (
        given
    )


def test_direct_tool_use_keeps_its_own_deadline(monkeypatch):
    tool = load(checked_settings(SETTINGS)).tools["find"].code
    deadlines = []

    def ask(self, method, **params):
        deadlines.append(self.deadline)
        return {"content": []}

    monkeypatch.setattr(
        "depositarai.api.conversation.agents.remote_tool.time",
        SimpleNamespace(monotonic=lambda: 10),
    )
    monkeypatch.setattr(mcp.Server, "ask", ask)
    tool.run(tool.Input.model_validate({"the-name": "Pond"}))
    assert deadlines == [12]


def test_imported_required_null_reaches_the_server(monkeypatch):
    form = {
        "properties": {
            "year": {"type": ["integer", "null"]},
            "limit": {"type": "integer"},
        },
        "required": ["year"],
    }
    tool = SimpleNamespace(
        name="find", form=form, annotations={}, description=None, title=None
    )
    service = SETTINGS["services"]["maps"]
    text = mcp.as_settings("maps", service, [tool])
    extensions = load(checked_settings(yaml.safe_load(text)))
    sent = []

    def ask(self, method, **params):
        sent.append(params["arguments"])
        return {"content": []}

    monkeypatch.setattr(mcp.Server, "ask", ask)
    turn = SimpleNamespace(request_id="r-1", timing={})

    def call(given):
        return asyncio.run(use_tool(turn, extensions, "find", given, 500))[0]

    assert call({"year": None, "limit": None}).error == ""
    assert call({"year": 2020}).error == ""
    assert call({}).error.startswith("wrong input: year:")
    assert sent == [{"year": None}, {"year": 2020}]


def test_a_bad_list_leaves_room_for_other_fields(monkeypatch):
    monkeypatch.delattr(UrllibTransport, "send")
    extensions = load(checked_settings(SETTINGS))
    turn = SimpleNamespace(request_id="r-1", timing={})
    given = {"the-name": "Pond", "kinds": ["sea"] * 5, "limit": "many"}
    step, _ = asyncio.run(use_tool(turn, extensions, "find", given, 500))
    first, second = step.error.splitlines()
    assert first.startswith("wrong input: kinds.0:")
    assert second.startswith("limit:")


def test_optional_fields_can_be_left_out(monkeypatch):
    tool = load(checked_settings(SETTINGS)).tools["find"]
    sent = []

    def ask(self, method, **params):
        sent.append(params["arguments"])
        return {"content": []}

    monkeypatch.setattr("depositarai.api.shared.mcp.Server.ask", ask)
    given = {"the-name": "Pond"}
    tool.code.run(tool.code.Input.model_validate(given))
    assert sent == [given]
    assert tool.form["required"] == ["the-name", "kinds", "limit"]


def test_the_server_gets_only_what_the_model_fills_in(use):
    step, shown, [got] = use(result({"content": []}), kinds=["lake"])
    given = {"the-name": "Pond", "kinds": ["lake"]}
    assert got["body"]["params"]["arguments"] == given
    assert got["body"]["params"]["name"] == "findPlace"
    assert (step.result, step.error, shown) == ("done", "", None)


@pytest.mark.parametrize(
    "wrong", [{"kinds": ["sea"]}, {"limit": "many"}, {"day": "today"}]
)
def test_a_wrong_input_never_reaches_the_server(use, wrong):
    step, _, got = use(result({}), **wrong)
    assert step.error.startswith("wrong input: ")
    assert got == []


def test_the_model_reads_why_a_tool_failed_but_no_other_words(use, caplog):
    failed = {"content": [{"type": "text", "text": "no such place"}]}
    step, shown, _ = use(result({**failed, "isError": True}))
    assert (step.error, shown) == ("no such place", None)
    refused = {"error": {"code": -32603, "message": "Pond is a secret"}}
    with caplog.at_level(logging.WARNING):
        step, _, _ = use(reply(refused))
    assert step.error == "the tool failed"
    assert json.loads(caplog.messages[-1])["kind"] == "McpError"
    assert "secret" not in caplog.text


def test_a_server_that_hangs_ends_like_a_slow_tool(use):
    step, _, _ = use({**result({}), "open": 3})
    assert step.error == "the tool took too long"


ROWS = [{"name": "Pond", "area": 1.5}, {"name": "Lake", "deep": True}]


@pytest.mark.parametrize("found", [ROWS, {"result": ROWS}, {"places": ROWS}])
def test_plain_rows_are_a_table(found):
    table = read_result({"structuredContent": found, "content": []})
    assert isinstance(table, Table)
    assert table.columns == ["name", "area", "deep"]
    assert table.rows == [["Pond", "1.5", ""], ["Lake", "", "True"]]


@pytest.mark.parametrize(
    "found",
    [
        0,
        [],
        {"total": 3},
        {"places": ROWS, "total": 120},
        {"result": []},
        ["Pond"],
        [{"name": "Pond", "at": [1, 2]}],
        [{"name": "x" * 201}],
        [{"name": "Pond"}] * 51,
        [{str(number): number} for number in range(9)],
    ],
)
def test_the_model_alone_reads_what_the_page_can_not_show(found):
    text = {"type": "text", "text": "the same as text"}
    assert read_result({"structuredContent": found, "content": [text]}) == (
        found
    )


def test_a_server_can_not_fill_the_memory():
    rows = [{str(number): number} for number in range(3000)]
    tracemalloc.start()
    assert read_result({"structuredContent": rows}) == rows
    _, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert most < 20_000_000


IMAGE = {"type": "image", "data": "AAAA", "mimeType": "image/png"}


@pytest.mark.parametrize(
    ("parts", "read"),
    [
        ([{"type": "text", "text": "a"}] * 2, "a\na"),
        ([{"type": "resource", "resource": {"text": "a file"}}], "a file"),
        (
            [{"type": "resource_link", "uri": "file:///a", "name": "a"}],
            "file:///a",
        ),
        (
            [{"type": "text", "text": "a"}, IMAGE],
            {"text": "a", "note": "1 images, sounds or files are left out"},
        ),
        ([], "done"),
    ],
)
def test_the_model_reads_all_texts(parts, read):
    assert read_result({"content": parts}) == read


def test_an_image_alone_is_no_result():
    with pytest.raises(ToolError, match="^1 images, sounds or files are left"):
        read_result({"content": [IMAGE]})


def test_a_failed_call_keeps_its_error_even_with_rows():
    with pytest.raises(ToolError):
        read_result({"isError": True, "structuredContent": ROWS})


def test_a_tool_needs_its_service():
    tools = SETTINGS["tools"]
    with pytest.raises(SettingsError, match="find: services has no maps"):
        checked_settings({"tools": tools})
