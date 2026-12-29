"""Provide scripted agents and tools for conversation and website tests."""

import asyncio
import threading
from collections import deque
from pathlib import Path
from typing import ClassVar

import pytest
from pydantic import BaseModel, field_serializer, field_validator

from depositarai.api.conversation.agents.load import MAX_RESULTS_CHARS, load
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.extension import Agent, Form, Item, List, Table, Text, Tool
from depositarai.extension import ToolError as KnownError
from tests.support.dataset_fixtures import ConversationFixture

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
