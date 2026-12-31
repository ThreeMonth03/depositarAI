"""Check what an agent gets from the tool of an MCP server."""

import asyncio
import json
import logging
import tracemalloc
from contextvars import Context
from types import SimpleNamespace

import pytest
import yaml

from depositarai.api.conversation.agents.ask import step_prompt
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.remote_tool import read_result
from depositarai.api.conversation.agents.use_tool import use_tool
from depositarai.api.conversation.wire.agent_settings import (
    SettingsError,
    checked_settings,
)
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.extension import Service, Table, ToolError
from depositarai.operations.agents import mcp
from depositarai.transport.http import (
    HTTPResponse,
    ResponseTooLargeError,
    UrllibTransport,
)
from tests.api.conversation.fixtures.agents import DONE, Site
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


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ({"kinds": "lake"}, {"kinds": ["lake"]}),
        ({"kinds": "lake", "other": "park"}, None),
        ({"kinds": ["lake", "park"]}, {"kinds": ["lake", "park"]}),
        ({"kinds": None}, {}),
        ({"kinds": "sea"}, None),
        ({"kinds": {"name": "lake"}}, None),
        ({"kinds": "lake", "limit": "many"}, None),
        ({"kinds": "lake", "limit": "3"}, None),
        ({"kinds": "lake", "extra": 1}, None),
        ({"years": 2024}, {"years": [2024]}),
        ({"years": True}, None),
        ({"years": 2024, "kinds": "lake"}, None),
    ],
)
def test_only_a_valid_single_item_repairs_an_mcp_list(
    monkeypatch, given, expected
):
    sent = []

    def ask(self, method, **params):
        sent.append(params["arguments"])
        return {"content": []}

    monkeypatch.setattr(mcp.Server, "ask", ask)
    settings = checked_settings(SETTINGS)
    fields = settings.tools["find"].input
    fields["other"] = fields["kinds"]
    fields["years"] = fields["limit"].model_copy(update={"many": True})
    extensions = load(settings)
    turn = SimpleNamespace(request_id="r-1", timing={})

    async def inline(function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(extensions.tools["find"].threads, "run", inline)
    given = {"the-name": "Pond", **given}
    step, _ = asyncio.run(use_tool(turn, extensions, "find", given, 500))
    if expected is None:
        assert step.error.startswith("wrong input: ")
        assert sent == []
    else:
        assert not step.error
        assert sent == [{"the-name": "Pond", **expected}]


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_nonfinite_arguments_do_not_end_the_agent(monkeypatch, value):
    settings = checked_settings(SETTINGS)
    settings.tools["find"].input["limit"].type = "number"
    monkeypatch.setattr(
        UrllibTransport, "send", lambda *a, **kw: pytest.fail()
    )
    monkeypatch.setattr(
        "depositarai.api.shared.mcp.KNOWN", {"https://maps.example"}
    )
    call = {"tool": "find", "input": {"the-name": "Pond", "limit": value}}
    site = Site({"uses": [call]}, DONE)
    settings.agents["helper"] = site.extensions.agents["helper"].settings
    settings.agents["helper"].tools = ["find"]
    site.extensions = load(settings)

    async def inline(function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(site.extensions.tools["find"].threads, "run", inline)
    assert site.ask().answer
    assert site.last_steps()[0]["failure"] == "failed"


def test_call_identity_follows_address_key_and_remote_name():
    settings = checked_settings(SETTINGS)
    tool = load(settings).tools["find"].code
    first = tool.call_identity({"the-name": "Pond"})
    tool.settings.mcp = "alias"
    service = tool.services["maps"]
    tool.services = {"alias": service}
    assert tool.call_identity({"the-name": "Pond"}) == first
    for different in (
        Service(address=service.address, key="another"),
        Service(address="https://other.example"),
    ):
        tool.services = {"alias": different}
        assert tool.call_identity({"the-name": "Pond"}) != first
    tool.services = {"alias": service}
    tool.settings.tool = "another"
    assert tool.call_identity({"the-name": "Pond"}) != first


@pytest.mark.parametrize("same_batch", [False, True])
def test_an_uncertain_call_is_not_repeated_with_equivalent_arguments(
    monkeypatch, same_batch
):
    effects = []

    def act(self, method, **params):
        effects.append(params["arguments"])
        raise TimeoutError

    monkeypatch.setattr(mcp.Server, "ask", act)
    first = {"tool": "find", "input": {"the-name": "Pond", "kinds": "lake"}}
    again = {
        "tool": "find",
        "input": {"the-name": "Pond", "kinds": ["lake"], "limit": None},
    }
    other = {"tool": "find", "input": {"the-name": "River"}}
    replies = (
        [{"uses": [first, first, again, other]}]
        if same_batch
        else [{"uses": [first]}, {"uses": [first, again, other]}]
    )
    site = Site(*replies, DONE, steps=4)
    helper = site.extensions.agents["helper"].settings.model_dump(
        by_alias=True, exclude_none=True
    )
    site.extensions = load(
        checked_settings(
            {**SETTINGS, "agents": {"helper": {**helper, "tools": ["find"]}}}
        )
    )
    assert site.ask().answer
    assert effects == [
        {"the-name": "Pond", "kinds": ["lake"]},
        {"the-name": "River"},
    ]
    assert site.last_steps()[0]["input"] == first["input"]
    assert site.asked[-1]["payload"]["uses_left"] == 2
    site.replies.extend([*replies, DONE])
    assert site.ask().answer
    assert len(effects) == 4


@pytest.mark.parametrize(
    ("status", "failure"),
    [
        (None, "unreachable"),
        ("timeout", "timeout"),
        (401, "refused"),
        (403, "refused"),
        (429, "refused"),
        (500, "failed"),
        ("large", "failed"),
    ],
)
def test_the_mcp_failure_keeps_private_details_out(
    monkeypatch, status, failure
):
    def send(self, request, **limits):
        if status is None:
            raise OSError("private details")
        if status == "timeout":
            raise TimeoutError("private details")
        if status == "large":
            raise ResponseTooLargeError("private details")
        return HTTPResponse(status, (), b"", request.url)

    async def inline(function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(UrllibTransport, "send", send)
    monkeypatch.setattr(
        "depositarai.api.shared.mcp.KNOWN", {"https://maps.example"}
    )
    extensions = load(checked_settings(SETTINGS))
    monkeypatch.setattr(extensions.tools["find"].threads, "run", inline)
    turn = SimpleNamespace(request_id="r-1", timing={})
    step, _ = asyncio.run(
        use_tool(turn, extensions, "find", {"the-name": "Pond"}, 500)
    )
    if failure == "timeout":
        assert step.error == "the tool took too long"
    else:
        assert step.error == "the tool failed"
    assert step.failure == failure


def test_a_bad_list_leaves_room_for_other_fields(monkeypatch):
    monkeypatch.delattr(UrllibTransport, "send")
    extensions = load(checked_settings(SETTINGS))
    turn = SimpleNamespace(request_id="r-1", timing={})
    given = {"the-name": "Pond", "kinds": ["sea"] * 5, "limit": "many"}
    step, _ = asyncio.run(use_tool(turn, extensions, "find", given, 500))
    first, second = step.error.splitlines()
    assert first.startswith("wrong input: kinds.0:")
    assert second.startswith("limit:")


def test_the_prompt_shows_null_as_the_default_of_an_optional_argument():
    tool = load(checked_settings(SETTINGS)).tools["find"]
    prompt = step_prompt("Help.", {"find": tool})
    line = prompt.split("find: Find a place.\n")[1].splitlines()[0]
    fields = json.loads(line)
    assert fields["the-name"] == tool.form["properties"]["the-name"]
    assert fields["kinds"]["default"] is None
    assert fields["limit"]["default"] is None
    assert "default" not in tool.form["properties"]["kinds"]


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
    data = {"structuredContent": {"error": "no database"}, "isError": True}
    for blank in ({}, {"content": [{"type": "text", "text": " \n"}]}):
        step, _, _ = use(result(data | blank))
        assert step.error == '{"error": "no database"}'
    refused = {"error": {"code": -32603, "message": "Pond is a secret"}}
    with caplog.at_level(logging.WARNING):
        step, _, _ = use(reply(refused))
    assert step.error == "the tool failed"
    assert json.loads(caplog.messages[-1])["kind"] == "McpError"
    assert "secret" not in caplog.text


def test_a_broken_character_from_a_server_ends_only_the_tool(use):
    content = [{"type": "text", "text": "no \ud800"}]
    step, _, _ = use(result({"content": content, "isError": True}))
    assert (step.error, step.failure) == ("the tool failed", "failed")


def test_a_server_that_hangs_ends_like_a_slow_tool(use, caplog):
    # The socket can time out before the caller stops waiting for its thread.
    with caplog.at_level(logging.WARNING):
        step, shown, _ = use({**result({}), "open": 3})
    [failure] = [
        json.loads(line)
        for line in caplog.messages
        if "conversation_tool_failed" in line
    ]
    assert step.failure == "timeout"
    assert shown is None
    assert (
        step.error
        == {
            "TimeoutError": "the tool took too long",
            "ThreadTimeoutError": (
                "the tool took too long and may still be running"
            ),
        }[failure["kind"]]
    )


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
    reply = {"isError": True, "structuredContent": {"reason": "水位"}}
    with pytest.raises(ToolError, match="水位"):
        read_result({**reply, "content": [{"text": "  "}]})
    with pytest.raises(ToolError, match="^offline$"):
        read_result({**reply, "content": [{"text": "offline"}]})


def test_a_tool_needs_its_service():
    tools = SETTINGS["tools"]
    with pytest.raises(SettingsError, match="find: services has no maps"):
        checked_settings({"tools": tools})
