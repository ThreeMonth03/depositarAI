"""Fixtures for conversation behavior tests and replay."""

import asyncio
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire_types import TurnRequest
from depositarai.api.conversation.worker import plan as worker_plan
from depositarai.api.retrieval.schemas import FormatCondition
from depositarai.api.shared.config import Settings
from depositarai.planning.conditions import validate_conditions
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    browse_bundle,
)

CLOCK = {"reference_time": "2026-09-18T01:00:00Z", "timezone": "Asia/Taipei"}


RESEARCH_QUERY = (
    "嗨，我是研究生，最近在寫論文，主題是台灣東部海岸的珊瑚白化跟"
    "海水溫度的關係，老師說要找近十年的資料，最好是政府或研究機構"
    "公開的，格式沒差但不要 PDF，謝謝！"
)


# Reported value and comparison questions; prompt examples use variants.
DATA_QUESTIONS = (
    "請直接告訴我 2024 年全台灣平均降雨量是多少毫米？",
    "翡翠水庫的水質好還是石門水庫好？為什麼？",
    "幫我把這份水質資料裡面的大腸桿菌群數值做平均計算並列出異常站點",
)


TIME_WAIVERS = (
    "我不知道有哪些年份，隨便給我最新的就好",
    "不知道",
    "隨便",
    "最新的就好",
    "都可以",
    "不限",
    "不限時間",
    "時間不限",
    "沒有限制",
    "I don't care",
    "any time",
)


class PlanSequence(ConversationFixture):
    """Answer each planner call with the next listed output or error."""

    def __init__(self, *outputs):
        super().__init__()
        self.outputs = list(outputs)

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            output = self.outputs.pop(0)
            if isinstance(output, Exception):
                self.calls.append((operation, payload, timeout))
                raise output
            self.plan = output
        return await super().call(operation, payload, timeout)


CSV_ONLY = FormatCondition(include=["CSV"])


class ConversationHTTPCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        key = Path(self.temp.name) / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), key, True, 20
        )
        self.backend = ConversationFixture()
        self.client = ASGITestClient(
            create_app(self.settings, self.backend), raise_app_exceptions=False
        )
        self.addCleanup(self.client.close)
        self.enterContext(
            patch(
                "depositarai.api.conversation.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )

    def send(self, **kwargs):
        return self.client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={"query": "找氣候資料", "context": CLOCK, **kwargs},
        )

    @contextmanager
    def mock_planner(self):
        """Answer through the worker, over a model that a test controls."""
        call = self.backend.call

        async def worker_backend(operation, payload, timeout):
            if operation == "conversation_plan":
                self.backend.calls.append((operation, payload, timeout))
                return worker_plan(payload)
            return await call(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", worker_backend),
            patch("depositarai.api.conversation.worker.ModelTransport"),
            patch(
                "depositarai.api.conversation.worker.LocalPlanner"
            ) as planner,
        ):
            yield planner.return_value.generate

    def assert_retrieved_conditions(self, query, previous, topic, **expected):
        self.backend.calls.clear()
        reply = self.send(query=query, state=previous).json()
        self.assertEqual("ok", reply["status"], reply)
        self.assertEqual(topic, reply["state"]["topic"])
        payload = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual(topic, payload["query"])
        for field, value in expected.items():
            self.assertEqual(value, reply["state"][field])
            self.assertEqual(
                validate_conditions({field: value}),
                validate_conditions({field: payload["conditions"][field]}),
            )

    def facet_test_client(self):
        client = self.enterContext(
            ASGITestClient(create_app(self.settings, self.backend))
        )
        ready = client.get(
            "/readyz", headers={"Authorization": "Bearer " + KEY}
        )
        self.assertEqual(200, ready.status_code, ready.text)
        return client

    def facet_search(self, client):
        response = client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={"query": "找氣候資料", "context": CLOCK},
        )
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["search"]

    def assert_condition_search(self, query, state=None, **conditions):
        self.backend.calls.clear()
        reply = self.send(query=query, state=state or {}).json()
        self.assertEqual("ok", reply["status"], reply["message"])
        requests = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual([conditions], [p["conditions"] for p in requests])
        return reply

    def run_turn(self, backend, **request):
        engine = ConversationEngine(self.settings, backend)
        return asyncio.run(
            engine.turn(TurnRequest(context=CLOCK, **request), "retry")
        )
