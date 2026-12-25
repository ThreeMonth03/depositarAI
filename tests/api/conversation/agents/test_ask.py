"""Ask for the steps of an agent over HTTP, as gpt-oss 20B replies."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler

from depositarai.api.conversation.agents.ask import STEP
from depositarai.api.conversation.worker import ConversationBackend
from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from tests.support.loopback import serve_loopback

from .test_answer import Site

WANTED = {"word": "hello"}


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
        message["content"] = json.dumps({"tool": "echo", "input": WANTED})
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
            entry = {"name": PLANNER_MODEL, "digest": PLANNER_MODEL_DIGEST}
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
