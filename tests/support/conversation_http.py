"""Fixtures for conversation behavior tests and replay."""

import asyncio
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from search.api.conversation.app import create_app
from search.api.conversation.engine import ConversationEngine
from search.api.conversation.wire_types import TurnRequest
from search.api.conversation.worker import PROMPT as PLANNER_PROMPT
from search.api.conversation.worker import plan as worker_plan
from search.api.retrieval.schemas import FormatCondition
from search.api.shared.config import Settings
from search.planning.conditions import validate_conditions
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    browse_bundle,
    include,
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


def prompt_example(query):
    """The planner prompt's example plan for one quoted query."""
    lines = PLANNER_PROMPT.splitlines()
    index = next(
        i
        for i, line in enumerate(lines)
        if f'"{query}"' in line and line.endswith("->")
    )
    return json.loads(lines[index + 1])


def research_output(topic):
    return {
        "status": "ok",
        "visible_output": json.dumps(
            {
                "action": "new_search",
                "topic": topic,
                "time": {
                    "kind": "relative",
                    "mode": "rolling",
                    "unit": "year",
                    "value": 10,
                    "text": "近十年",
                },
                "formats": {"include": "keep", "exclude": ["PDF"]},
                "extensions": "keep",
                "reason": "none",
            },
            ensure_ascii=False,
        ),
    }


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


def slot_replies(*roles, variants=None, preserve_fields=False):
    """Declare the fixture's roles in the schema's written mention order."""

    def decorate(test):
        test.slot_fixture = (roles, variants or {}, preserve_fields)
        return test

    return decorate


def with_slot_reply(model, mentions, roles, *, preserve_fields=False):
    assert len(mentions) == len(roles), (mentions, roles)
    model = {
        **model,
        "mention_roles": {
            key: {"role": role}
            for key, role in zip(mentions, roles, strict=True)
        },
    }
    if not preserve_fields:
        fields = {field for field, _ in mentions.values()}
        model.update(dict.fromkeys(fields & {"formats", "extensions"}, "keep"))
        time = model.get("time")
        if "time" in fields and isinstance(time, dict) and "start" in time:
            model["time"] = "keep"
    return model


def fixture_roles(mentions, fixture):
    default, variants, _ = fixture
    return variants.get(tuple(text for _, text in mentions.values()), default)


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
        self.slot_fixture = getattr(
            getattr(self, self._testMethodName, None), "slot_fixture", None
        )
        self.client = ASGITestClient(
            create_app(self.settings, self.backend), raise_app_exceptions=False
        )
        self.addCleanup(self.client.close)
        self.enterContext(
            patch(
                "search.api.conversation.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )

    def send(self, *, clarification=False, **kwargs):
        headers = {"Authorization": "Bearer " + KEY}
        if clarification:
            headers["X-Depositar-Clarification"] = "1"
        return self.client.post(
            "/v1/turn",
            headers=headers,
            json={"query": "找氣候資料", "context": CLOCK, **kwargs},
        )

    def catalog_model_extras(self):
        excluded = {"include": "keep", "exclude": ["影像"]}
        return (
            {"publisher": include("北岸台", "Bay Lab")},
            {"data_type": excluded},
            {"language": include("日文")},
            {"catalog_pairing": True},
            {"publisher": "clear"},
            {"data_type": None},
            {"language": {"malformed": ["model-only value"]}},
            {
                "publisher": include("北岸台"),
                "data_type": excluded,
                "language": include("日文"),
                "catalog_pairing": True,
            },
        )

    @contextmanager
    def mock_planner(self):
        """Send fixture replies through the worker's production schema."""
        call = self.backend.call

        async def worker_backend(operation, payload, timeout):
            if operation == "conversation_plan":
                self.backend.calls.append((operation, payload, timeout))
                return worker_plan(payload)
            return await call(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", worker_backend),
            patch("search.api.conversation.worker.ModelTransport"),
            patch("search.api.conversation.worker.LocalPlanner") as planner,
        ):
            generate = planner.return_value.generate

            def reply(prompt, message, schema, **kwargs):
                result = generate(prompt, message, schema, **kwargs)
                mentions = json.loads(message).get("mentions")
                if result["status"] != "ok" or not mentions:
                    return result
                try:
                    model = json.loads(result["visible_output"])
                except json.JSONDecodeError:
                    return result
                if not isinstance(model, dict) or "mention_roles" in model:
                    return result
                assert self.slot_fixture is not None, (
                    "missing fixture roles",
                    mentions,
                )
                return {
                    **result,
                    "visible_output": json.dumps(
                        with_slot_reply(
                            model,
                            mentions,
                            fixture_roles(mentions, self.slot_fixture),
                            preserve_fields=self.slot_fixture[2],
                        ),
                        ensure_ascii=False,
                    ),
                }

            planner.side_effect = lambda *_: SimpleNamespace(generate=reply)
            yield generate

    def use_model_output(self, **fields):
        generate = self.enterContext(self.mock_planner())
        generate.return_value = {
            "status": "ok",
            "visible_output": json.dumps(
                {
                    "action": "new_search",
                    "topic": "衣物回收",
                    "time": "keep",
                    "formats": "keep",
                    "extensions": "keep",
                    "reason": "none",
                    **fields,
                },
                ensure_ascii=False,
            ),
        }
        return generate

    def assert_grammar_turn(self, request, plan, expected):
        self.backend.calls.clear()
        self.backend.plan = plan
        response = self.send(**request)
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        retrieval = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        if expected is None:
            self.assertEqual("ok", reply["status"])
            self.assertEqual(1, len(retrieval))
            self.assertEqual(
                plan["topic"] or request["state"]["topic"],
                reply["state"]["topic"],
            )
            query = request["query"]
            for field in ("formats", "extensions"):
                condition = reply["state"][field]
                if condition is not None:
                    self.assertTrue(
                        all(
                            value.casefold() in query.casefold()
                            for value in condition["include"]
                            + condition["exclude"]
                        )
                    )
            return
        self.assertEqual("ok", reply["status"])
        self.assertEqual(1, len(retrieval))
        topic = plan["topic"] or request.get("state", {}).get("topic")
        self.assertEqual(topic, retrieval[0]["query"])
        for field, value in expected.items():
            self.assertEqual(value, reply["state"][field])
            self.assertEqual(
                validate_conditions({field: value}),
                validate_conditions(
                    {field: retrieval[0]["conditions"][field]}
                ),
            )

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
        start = monotonic()
        response = client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={"query": "找氣候資料", "context": CLOCK},
        )
        elapsed = monotonic() - start
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["search"], elapsed

    def turn_with_model(self, output, **turn):
        """Send one turn planned by the worker over a fake model.

        Return the reply and the planner's system prompt and user message.
        """
        with self.mock_planner() as generate:
            generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(output),
            }
            value = self.send(**turn).json()
        return value, generate.call_args_list[0].args[:2]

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
