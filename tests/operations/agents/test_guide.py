"""Run what the guide about agents and tools shows, word for word."""

import io
import json
import re
import shlex
import shutil
import sys

import pytest

from depositarai.api.shared import mcp, model_service
from depositarai.operations.agents import cli
from depositarai.operations.shared.paths import repository_root
from depositarai.transport.http import HTTPResponse
from tests.support.mcp_server import recorded

ROOT = repository_root()
EXAMPLE = ROOT / "examples/agents"
MODULES = ("my_agent", "my_flow", "my_tools")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """Work beside a copy of the example, as a reader does."""
    shutil.copytree(EXAMPLE, tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    yield tmp_path
    for name in MODULES:
        sys.modules.pop(name, None)


@pytest.fixture(params=["your-own-agents.md", "your-own-agents.zh-TW.md"])
def blocks(request):
    text = (ROOT / "docs/guide/operations" / request.param).read_text()
    return re.findall(r"^```(\w+)\n(.*?)^```$", text, re.M | re.S)


def test_the_files_of_the_guide_are_those_of_the_example(blocks):
    files = [file.read_text() for file in EXAMPLE.iterdir() if file.is_file()]
    shown = [text for kind, text in blocks if kind in {"python", "yaml"}]
    assert len(shown) == 8
    for text in shown:
        assert any(text in file for file in files), text


def _model(_self, operation, payload):
    """Stand in for a model that does everything right."""
    if operation == "scope":
        return {"decision": "out_of_scope"}
    if operation == "conversation_second_opinion":
        return {"asks_for": "nothing"}
    question = payload["payload"]
    if operation == "conversation_choose_agent":
        units = re.search("feet|英里", question["message"])
        return {"agent": "units" if units else "search"}
    if question["steps"]:
        return {"answer": "3 feet are 0.914 metres."}
    use = {"tool": "convert", "input": {"length": 3, "unit": "foot"}}
    return {"uses": [use]}


class _Maps:
    """Stand in for the MCP server, with the words of a real one."""

    def send(self, request, **_):
        assert request.url == "https://maps.example.org/mcp"
        wanted = json.loads(request.body)
        for each in recorded(2026):
            if each["request"]["body"] == wanted:
                body = each["reply"]["body"].encode()
                return HTTPResponse(200, (), body, request.url)
        raise AssertionError(wanted)


def test_the_commands_of_the_guide_work(blocks, folder, capsys, monkeypatch):
    monkeypatch.setattr(cli.Models, "dispatch", _model)
    monkeypatch.setattr(mcp, "UrllibTransport", _Maps)
    ran = []
    for (kind, text), (shows, output) in zip(blocks, [*blocks[1:], ("", "")]):
        if kind != "sh" or not text.startswith("agents "):
            continue
        command, *arguments = shlex.split(text)
        assert command == "agents"
        assert cli.main(arguments) == 0
        shown = capsys.readouterr().out
        ran.append(arguments[0])
        if shows == "text" or arguments[0] == "mcp":
            assert shown == output
        if arguments[0] == "ask":
            assert "page: 3 feet are 0.914 metres.\n" in shown
    assert "page:    Small Lake | 1.5 | lake\n" in shown
    assert ran == ["check", "tool", "ask", "ask", "choose", "mcp", "tool"]


@pytest.mark.parametrize(
    ("message", "answer", "shown"),
    [
        ("3 feet in metres?", "It is 0.914 m.", "0.914 m. (computed)"),
        ("3 英尺是幾公尺？", "是 0.914 公尺。", "公尺。（由程式換算）"),
        ("3 feet in metres?", "It is 0.9 m.", "no tool returned 0.9"),
    ],
)
def test_the_own_check_of_the_guide_works(
    folder, capsys, message, answer, shown
):
    settings = folder / "extensions.yaml"
    settings.write_text(settings.read_text() + "    class: my_agent.Careful\n")
    replies = folder / "replies.yaml"
    use = "- uses: [{tool: convert, input: {length: 3, unit: foot}}]\n"
    replies.write_text(f"{use}- {{answer: {answer}}}\n")
    options = ("--agent", "units", "--replies", str(replies))
    cli.main(["ask", str(settings), message, *options])
    assert shown in capsys.readouterr().out


def test_the_flow_of_the_guide_is_one_tool(folder, capsys, monkeypatch):
    import my_flow

    votes = {"model-a": "praise", "model-b": "complaint", "model-c": "praise"}
    (folder / "models_service_key").write_text("key-1")
    (folder / "models_service_key").chmod(0o600)
    monkeypatch.setattr(model_service, "KEYS", folder)

    def answer(request, timeout):
        assert timeout < my_flow.Vote.seconds
        address = "https://models.example.org/v1/chat/completions"
        assert request.full_url == address
        assert request.get_header("Authorization") == "Bearer key-1"
        content = votes[json.loads(request.data)["model"]]
        message = {"choices": [{"message": {"content": content}}]}
        return io.BytesIO(json.dumps(message).encode())

    monkeypatch.setattr(my_flow, "urlopen", answer)
    settings = folder / "flow.yaml"
    given = '{"comment": "Well done."}'
    assert cli.main(["tool", str(settings), "vote", given]) == 0
    assert '{"comment is": "praise", "votes": 2}' in capsys.readouterr().out
    votes["model-a"] = "unsure"
    assert cli.main(["tool", str(settings), "vote", given]) == 1
    assert "the three models don't agree" in capsys.readouterr().out
