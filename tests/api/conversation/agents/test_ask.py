"""Ask for the steps of an agent over HTTP, as gpt-oss 20B replies."""

import json
import os.path
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler

import pytest
from pydantic import Field, create_model

from depositarai.api.conversation.agents.ask import STEP, step_prompt
from depositarai.api.conversation.agents.foreign_code import ForeignCode
from depositarai.api.conversation.agents.load import (
    MAX_OFFER_CHARS,
    _tokens,
    checked_tool,
    result_space,
)
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.shared.answer_model import ReplyError
from depositarai.api.shared.model_service import ModelService
from depositarai.extension import Agent, Form, Item, List, ToolError
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.transport.http import HTTPResponse
from tests.api.conversation.fixtures.agents import Echo, Site, use
from tests.support.loopback import serve_loopback
from tests.support.model_requests import (
    EXPECTED_MODEL,
    OPTIONS,
    OurModel,
    dispatch,
)

WANTED = {"word": "hello"}


@pytest.mark.parametrize("kind", ["text", "list", "empty"])
def test_the_largest_agent_keeps_its_instructions_and_results(
    monkeypatch, kind
):
    async def inline(self, function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(ForeignCode, "run", inline)
    result = "魚" * 998
    words = list(map(str, range(8)))
    if kind == "empty":
        words = [word + "魚" * 1799 for word in words]
        result = ""
    if kind == "list":
        result = List(
            items=[Item(text="魚" * 300, note="水") for _ in range(20)]
        )
    monkeypatch.setattr(Echo, "run", lambda self, request: result)
    prompt = "說明" * 4000
    settings = {"prompt": prompt, "tools": ["echo"], "steps": 8}
    # Find the boundary from the actual prompt, including the site's rules.
    monkeypatch.setattr(Echo, "purpose", "查")
    sample = Site({"answer": "好"}, **settings)
    sample.ask()
    fixed = _tokens(sample.asked[0]["prompt"])
    length = 1 + 16384 - 2048 - 3 * 512 - 512 - 2000 - fixed
    monkeypatch.setattr(Echo, "purpose", "查" * length)
    site = Site(*(use(word) for word in words), {"answer": "好"}, **settings)
    question = "請問" * 256
    reply = site.ask(
        question,
        state={"topic": "海" * 512},
        previous_answer={"agent": "helper", "message": "河" * 512},
    )
    assert reply.message == "好"
    assert len(site.asked) == 9
    _check_requests(site, prompt, question)
    results = [step["result"] for step in site.last_steps()]
    used = sum(len(json.dumps(r, ensure_ascii=False)) for r in results)
    if kind == "empty":
        assert results == [""] * 8
    elif kind == "list":
        assert used <= 2000
        for preview in results:
            assert list(preview["titles"]) == [str(n) for n in range(1, 21)]
            assert preview["note"] == "all text cut"
    else:
        assert used == 2000
        assert all(r["start"].startswith('"魚') for r in results)
    monkeypatch.setattr(Echo, "purpose", "查" * (length + 1))
    with pytest.raises(
        SettingsError, match="agents.helper: .*fewer than 2000"
    ):
        Site(**settings)


def _check_requests(site, prompt, question):
    model = OurModel('{"answer":"好"}')
    for request in site.asked:
        dispatch(STEP, request, model)
    for _, body in model.requests:
        sent = json.loads(body)
        options = sent["options"]
        messages = sent["messages"]
        assert messages[0]["content"].startswith(prompt)
        given = json.loads(messages[1]["content"])
        assert given["message"] == question
        used = sum(_tokens(m["content"]) for m in messages)
        assert used + options["num_predict"] <= options["num_ctx"]


@pytest.mark.parametrize(
    ("steps", "room", "char", "size", "batch"),
    [
        (1, 2000, "魚", 20000, 1),
        (2, 2001, "x", 8000, 1),
        (3, 2500, '"', 1000, 2),
        (4, 3999, "\\", 1800, 3),
        (5, 4000, "魚", 1, 1),
        (6, 7999, "x", 5000, 6),
        (7, 8000, "魚", 3000, 2),
        (8, 2000, "魚", 1800, 1),
        (8, 2000, "\x00", 500, 8),
    ],
)
def test_all_calls_fit_with_errors_and_escaped_text(
    monkeypatch, steps, room, char, size, batch
):
    async def inline(self, function, *args, seconds):
        return function(*args)

    received, checked = [], []

    def run(self, request):
        received.append(request.word)
        if request.word[0] in "0246":
            raise ToolError("bad " + char * 500)
        return char * 9000

    def answer(self, turn):
        checked.extend(step.input["word"] for step in turn.steps)
        return turn.reply

    monkeypatch.setattr(ForeignCode, "run", inline)
    monkeypatch.setattr(Echo, "run", run)
    monkeypatch.setattr(Agent, "answer", answer)
    prompt = "說明" * 1500
    settings = {"prompt": prompt, "tools": ["echo"], "steps": steps}
    monkeypatch.setattr(Echo, "purpose", "查")
    fixed = _tokens(step_prompt(prompt, {"echo": checked_tool(Echo(), None)}))
    spare = 16384 - 2048 - 3 * 512 - 512 - fixed
    monkeypatch.setattr(Echo, "purpose", "查" * (1 + spare - room))
    words = [str(n) + char * size for n in range(steps)]
    calls = [use(*words[i : i + batch]) for i in range(0, steps, batch)]
    site = Site(*calls, {"answer": "好"}, **settings)
    assert site.extensions.agents["helper"].results_chars == room
    question = "請" * 512
    site.ask(
        question,
        state={"topic": "海" * 512},
        previous_answer={"agent": "helper", "message": char * 512},
    )
    _check_requests(site, prompt, question)
    assert received == checked == words
    history = site.last_steps()
    assert len(history) == steps
    outcomes = [step.get("error", step.get("result")) for step in history]
    used = sum(len(json.dumps(o, ensure_ascii=False)) for o in outcomes)
    assert used <= room
    _check_room(history, char, size, used)
    for n, step in enumerate(history):
        assert step["tool"] == "echo"
        assert step["input"] in (None, {"word": words[n]})
        if n % 2:
            assert step["result"]
        else:
            assert step["error"].startswith("bad ")
            assert step["failure"] == "no_result"
    if size == 1800 and steps == 8:
        assert any(step["input"] is None for step in history)


def _check_room(history, char, size, used):
    if size == 20000:
        assert history[0]["input"] is None
    if size == 1:
        assert all(step["input"] for step in history)
        assert used == 4000
    if char == "\x00":
        assert history[0]["error"].endswith("…")
        assert history[1]["result"]["start"].startswith('"\\u0000')


def test_an_ascii_remainder_still_takes_a_token(monkeypatch):
    settings = {"prompt": "說明" * 4000, "tools": ["echo"]}
    monkeypatch.setattr(Echo, "purpose", "查")
    site = Site({"answer": "OK"}, **settings)
    site.ask()
    prompt = site.asked[0]["prompt"]
    padding = (-sum(c.isascii() for c in prompt)) % 3
    spare = (
        16384 - 2048 - 3 * 512 - 512 - 2000 - _tokens(prompt + "x" * padding)
    )
    fit = "查" * (spare + 1) + "x" * padding
    monkeypatch.setattr(Echo, "purpose", fit)
    Site(**settings)
    monkeypatch.setattr(Echo, "purpose", fit + "x")
    with pytest.raises(SettingsError, match="fewer than 2000"):
        Site(**settings)


def test_the_prompt_shows_the_default_of_a_field():
    class Lookup(Echo):
        class Input(Form):
            word: str | None
            limit: int = Field(3, alias="max-items")
            page: int = 1

    tool = checked_tool(Lookup(), None)
    prompt = step_prompt("Help.", {"lookup": tool})
    line = prompt.split("lookup: Return the word.\n")[1].splitlines()[0]
    fields = json.loads(line)
    assert fields["word"] == tool.form["properties"]["word"]
    assert fields["max-items"] == {"type": "integer", "default": 3}
    assert fields["page"] == {"type": "integer", "default": 1}
    assert tool.form["properties"]["page"] == {"type": "integer"}


def test_the_limit_of_the_offer_counts_what_the_model_reads(monkeypatch):
    fields = {f"field_{n}": (int, 1000 + n) for n in range(30)}
    monkeypatch.setattr(Echo, "Input", create_model("Many", **fields))
    tool = checked_tool(Echo(), None)
    size = len(step_prompt("", {"echo": tool})) - len(step_prompt("", {}))
    purpose = Echo.purpose + "x" * (MAX_OFFER_CHARS - size)
    monkeypatch.setattr(Echo, "purpose", purpose)
    assert result_space("", {"echo": tool})
    monkeypatch.setattr(Echo, "purpose", purpose + "x")
    with pytest.raises(SettingsError, match="fewer tools"):
        result_space("", {"echo": tool})


def test_the_prompt_and_tool_fields_fit_together():
    site = Site({"answer": "OK"}, tools=["echo"], prompt="Help.  \n")
    site.ask()
    prompt = site.asked[0]["prompt"]
    assert prompt.startswith("Help.\n")
    assert 'echo: Return the word.\n    {"word": {"type": "string"}}' in prompt
    site = Site({"answer": "OK"}, tools=[])
    site.ask()
    assert "input fields" not in site.asked[0]["prompt"]


def test_the_last_reply_can_use_the_room_left_after_two_tools(monkeypatch):
    monkeypatch.setattr(Echo, "purpose", "查" * 6000)
    settings = {"tools": ["echo"], "prompt": "幫忙" * 1300, "steps": 3}
    site = Site(
        use("huge"), use("wide", "short"), {"answer": "OK"}, **settings
    )
    assert site.ask().message == "OK"
    first, second, last = site.last_steps()
    assert first["result"]["start"].startswith('"x')
    assert "rows" in second["result"]
    assert last["result"] == {"text": "short"}
    assert "echo:" not in site.asked[-1]["prompt"]


def ollama(asked):
    """Reply as the real model did on December 25, 2026.

    After its reasoning, it asks for a tool in its own way and leaves the
    content empty. Only with an open last message does it write our form.
    """
    given = json.loads(asked["messages"][1]["content"])
    message = {"role": "assistant", "content": ""}
    if given["steps"]:
        message["content"] = json.dumps({"answer": "It says HELLO."})
    elif asked["messages"][-1]["role"] == "assistant":
        use = {"tool": "echo", "input": WANTED}
        message["content"] = json.dumps({"uses": [use]})
    else:
        message["thinking"] = "The user wants an echo."
        call = {"index": 0, "name": "echo", "arguments": WANTED}
        message["tool_calls"] = [{"id": "call_1", "function": call}]
    return {"message": message, "done": True, "done_reason": "stop"}


@contextmanager
def model(monkeypatch, reply):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            entry = {"name": ANSWER_MODEL, "digest": ANSWER_MODEL_DIGEST}
            self.say({"models": [entry]})

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            requests.append(json.loads(self.rfile.read(length)))
            self.say(reply(requests[-1]))

        def say(self, value):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def log_message(self, *_):
            pass

    server, stop = serve_loopback(Handler)
    address = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("SEARCH_API_ANSWER_ADDRESS", address)
    try:
        yield requests
    finally:
        stop()


class RealSteps(Site):
    """Only the steps of the agent reach the model."""

    def __init__(self, **settings):
        super().__init__(**settings)
        self.models = ConversationBackend(
            settings=object(), scope_slots=1, answer_slots=1
        )

    async def call(self, operation, payload, timeout):
        if operation != STEP:
            return await super().call(operation, payload, timeout)
        return await self.models.call(operation, payload, timeout)


def test_an_agent_uses_a_tool_with_the_real_form_of_a_reply(monkeypatch):
    with model(monkeypatch, ollama) as requests:
        reply = RealSteps().ask()
    assert reply.message == "It says HELLO."
    assert len(requests) == 2
    [step] = json.loads(requests[1]["messages"][1]["content"])["steps"]
    assert step["tool"] == "echo"
    assert step["input"] == WANTED
    assert "result" in step


def test_the_prompt_has_the_fields_of_each_tool(monkeypatch):
    """Ollama shows the form of the reply to no model."""
    with model(monkeypatch, ollama) as requests:
        RealSteps().ask()
    fields = '{"word": {"type": "string"}}'
    assert fields in requests[0]["messages"][0]["content"]


def test_each_request_offers_only_the_uses_left(monkeypatch):
    async def inline(self, function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(ForeignCode, "run", inline)
    model_replies = iter([use("one"), use("two"), {"answer": "Done."}])
    transport = OurModel("")

    class RecordingSite(Site):
        async def call(self, operation, payload, timeout):
            if operation != STEP:
                return await super().call(operation, payload, timeout)
            transport.value["message"]["content"] = json.dumps(
                next(model_replies)
            )
            return dispatch(operation, payload, transport)

    assert RecordingSite(steps=2).ask().message == "Done."
    first, second, last = [json.loads(body) for _, body in transport.requests]
    answer = last["format"]
    assert answer["required"] == ["answer"]
    for request in (first, second, last):
        assert request["options"] == OPTIONS
        assert request["think"] == "low"
        assert request["model"] == EXPECTED_MODEL
    for request, left in ((first, 2), (second, 1)):
        batch, allowed = request["format"]["anyOf"]
        assert allowed == answer
        assert batch["properties"]["uses"]["maxItems"] == left
        prompt = request["messages"][0]["content"]
        given = json.loads(request["messages"][1]["content"])
        assert given["uses_left"] == left
        assert '"word": {"type": "string"}' in prompt
    # The service has read all of the first request but its last two fields.
    before, after = [r["messages"] for r in (first, second)]
    assert before[0] == after[0]
    shared = os.path.commonprefix([before[1]["content"], after[1]["content"]])
    assert shared.endswith('"steps": [')
    prompt = last["messages"][0]["content"]
    assert '"uses"' not in prompt
    assert "input fields" not in prompt
    assert "echo:" not in prompt
    assert '{"answer": "..."}' in prompt
    history = json.loads(last["messages"][1]["content"])["steps"]
    assert [step["input"]["word"] for step in history] == ["one", "two"]


def test_an_agent_cannot_use_a_complete_answer_at_the_limit():
    site = Site({"answer": "Hello."}, steps=2)
    site.ask("Hello?")
    [question] = site.asked
    model = OurModel('{"answer":"Hello."}', "length")
    with pytest.raises(ReplyError):
        dispatch(STEP, question, model)


def test_a_service_wraps_the_choice_and_returns_the_whole_batch():
    batch = {
        "uses": [
            {"tool": "echo", "input": WANTED},
            {"tool": "hanging", "input": {}},
        ]
    }
    site = Site({"answer": "Hello."}, steps=2)
    site.ask("Hello?")
    [question] = site.asked
    asked = {"messages": [], "format": question["schema"], "model": "test"}
    service = ModelService(model="test")
    sent = json.loads(service.request(asked).body)
    schema = sent["response_format"]["json_schema"]["schema"]
    assert schema["required"] == ["reply"]
    choice = schema["properties"]["reply"]["anyOf"][0]
    uses = choice["properties"]["uses"]
    assert uses["type"] == "array"
    for tool in uses["items"]["anyOf"]:
        assert tool["additionalProperties"] is False
        fields = tool["properties"]
        if fields["tool"]["enum"] == ["hanging"]:
            assert "input" not in fields
        else:
            assert fields["input"]["additionalProperties"] is False
    del batch["uses"][1]["input"]
    message = {"content": json.dumps({"reply": batch})}
    result = {"choices": [{"message": message, "finish_reason": "stop"}]}
    response = HTTPResponse(200, (), json.dumps(result).encode(), "")
    reply = json.loads(service.reply(asked, response))
    batch["uses"][1]["input"] = {}
    assert json.loads(reply["message"]["content"]) == batch
