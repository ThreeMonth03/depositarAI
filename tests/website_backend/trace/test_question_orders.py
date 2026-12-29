"""Check the order of a question and competing changes to a shared search."""

import asyncio
import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory
from django.urls import resolve

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.http_server.app_events import TurnEvent
from depositarai.trace.contract import validate_event
from depositarai.website_backend.app import create_app
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import send_turn_and_update_session
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.dataset_fixtures import ConversationFixture, in_memory
from tests.support.orders import orders
from tests.support.web_support import SETTINGS, FakeUpstream
from tests.trace.fixtures import NOTICE_VERSION

from .fixtures import MemorySink


class QuestionOrders(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = Sessions()
        self.sink = MemorySink()
        self.upstream = FakeUpstream()
        settings = replace(SETTINGS, trace_root=Path("/unused-private"))
        self.app = create_app(
            settings, self.upstream, self.sessions, self.sink
        ).app
        self.factory = RequestFactory()

    async def request(self, method, path, data=None, headers=None):
        request = self.factory.generic(
            method,
            path,
            json.dumps(data) if data else "",
            content_type="application/json",
            headers={**self.headers, **(headers or {})},
        )
        request.scope = {
            "state": {
                "access": SimpleNamespace(network=None),
                "owner": None,
                "key_file": SETTINGS.key_file,
                "request_id": "request",
                "summary_on_request": False,
            }
        }
        view = resolve(path, urlconf=self.app.urlconf).func
        return await view(request)

    async def open_search(self):
        self.attempt = {"X-Search-Turn": "v2:2:" + "a" * 32}
        self.calls = []
        self.sink.events.clear()
        self.sent, self.receive = asyncio.Event(), asyncio.Event()
        self.ready, self.publish = asyncio.Event(), asyncio.Event()
        self.token = self.sessions.create(
            capture=True,
            consented_at="2026-01-01T00:00:00Z",
            consent_version=NOTICE_VERSION,
        )
        self.headers = {"Authorization": "Bearer " + self.token}
        self.session = self.sessions.get(self.token)
        self.sink.reserve(self.session.shared_search_id, self.session.expires)
        for topic in ("Rain", "Wind"):
            self.session.state = SearchState(topic=topic)
            self.session.advance_turn()
            self.session.remember_search()

    async def ask(self):
        fallback = self.upstream.turn

        async def answer(payload, *_keys, **_options):
            if payload["query"] != "Rain?":
                return await fallback(payload, *_keys, **_options)
            self.calls.append(payload["query"])
            self.topics = payload.get("earlier_topics", [])
            self.sent.set()
            await self.receive.wait()
            if not self.topics:
                return await fallback(payload)
            return TurnResponse(
                status="ok",
                reason="earlier_search",
                message="Rain",
                state=self.session.state,
                revision="b" * 40,
                plan=CatalogTurnPlan(
                    action="ask_about_earlier_search",
                    earlier_search=1,
                    record_rank=None,
                ),
            )

        with patch.object(self.upstream, "turn", answer):
            response = await self.request(
                "POST",
                "/api/turn",
                {"query": "Rain?", "version": 2},
                self.attempt,
            )

        self.status = response.status_code

        async def deliver(message):
            if message["type"] == "http.response.start":
                self.ready.set()
                await self.publish.wait()
            else:
                self.reply = json.loads(message["body"])

        await self.app.handler.send_response(response.render(), deliver)

    async def wait_for(self, reached):
        waiting = asyncio.create_task(reached.wait())
        done, _ = await asyncio.wait(
            [waiting, self.task],
            timeout=10,
            return_when=asyncio.FIRST_COMPLETED,
        )
        waiting.cancel()
        if waiting not in done:
            self.task.cancel()
            self.fail("The question didn't get to this step.")

    async def question_step(self, step):
        if step in {"send", "refuse"}:
            self.task = asyncio.create_task(self.ask())
            await self.wait_for(self.sent if step == "send" else self.ready)
        elif step == "receive":
            self.receive.set()
            await self.wait_for(self.ready)
        elif step == "publish":
            self.publish.set()
            await self.task

    question = ("send", "receive", "publish")

    async def test_a_shared_count_commits_one_browse_and_one_record(self):
        from tests.support.dataset_fixtures import browse_bundle

        token = self.sessions.create(
            capture=True,
            consented_at="2026-01-01T00:00:00Z",
            consent_version=NOTICE_VERSION,
        )
        session = self.sessions.get(token)
        trace = SearchTrace(SETTINGS, self.sink)
        context = {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"}
        backend = ConversationFixture()
        backend.plan = {
            "kind": "count",
            "topic": None,
            "roles": {"CSV": "include"},
        }
        engine = ConversationEngine(
            Settings("a" * 40, "b" * 64, Path("catalog"), Path("key")),
            backend,
        )

        async def answer(payload, *_args, **_options):
            request = (
                ConditionEditRequest if "edit" in payload else TurnRequest
            ).model_validate(payload)
            return await engine.turn(request, "test")

        with (
            patch.object(asyncio, "to_thread", in_memory),
            patch.object(self.upstream, "turn", answer),
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            ) as bundle,
        ):
            opening = {"edit": {"op": "restore", "version": 1}, "version": 1}
            for data, status in (
                ({"query": "How many CSV datasets?", "version": 0}, 200),
                (opening, 503),
                (opening, 200),
            ):
                turn = upstream_turn(
                    user_turn(data), session, self.sessions, context
                )
                bundle.side_effect = OSError if status == 503 else None
                result_event = TurnEvent("request", "session", turn.query)
                response, _ = await send_turn_and_update_session(
                    turn,
                    session,
                    self.upstream,
                    trace,
                    context,
                    problem,
                    event=result_event,
                )
                self.assertEqual(status, response.status_code)
                if not data["version"]:
                    self.assertEqual(1, session.version)
                    self.assertEqual("catalog_count", result_event.reason)
                    self.assertTrue(result_event.has_search)
                    self.assertEqual(
                        "catalog_count", result_event.scope_outcome()
                    )
                    self.assertEqual(1, len(self.sink.events))
                    self.assertTrue(response.data["result"]["search"]["cards"])
        self.assertEqual([], self.sink.gaps)
        count, failed, opened = self.sink.events
        self.assertEqual("unavailable", failed["output"]["status"])
        self.assertEqual("catalog_count_page", count["output"]["reason"])
        self.assertEqual(
            "catalog-selection", count["output"]["search"]["ranking"]
        )
        self.assertEqual(count, validate_event(count))
        self.assertEqual("", opened["input"]["query"])
        self.assertTrue(opened["state_after"]["browse"])
        self.assertEqual("new_search", opened["execution"]["plan"]["action"])
        self.assertEqual(opened, validate_event(opened))
        invalid = copy.deepcopy(opened)
        invalid["output"]["search"]["ranking"] = "opensearch-haystack-rrf"
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(invalid)
        for key in ("state_after", "output"):
            invalid = copy.deepcopy(opened)
            state = (
                invalid[key] if key == "state_after" else invalid[key]["state"]
            )
            state["formats"] = None
            with self.assertRaisesRegex(ValueError, "trace_replay_mismatch"):
                validate_event(invalid)

    async def test_withdrawal_at_every_position(self):
        for order in orders(self.question, ("withdraw",)):
            with self.subTest(order=order):
                await self.open_search()
                for step in order:
                    if step == "withdraw":
                        withdrawal = await self.request(
                            "PATCH", "/api/session", {"capture": False}
                        )
                        trace = withdrawal.data["trace"]
                        self.assertEqual("complete", trace["deletion_status"])
                    else:
                        await self.question_step(step)
                await self.check_withdrawal(order)

    async def check_withdrawal(self, order):
        before = order.index("withdraw")
        self.assertEqual(["Rain"] if before else [], self.topics)
        self.assertEqual(200, self.status)
        reply = self.reply
        self.assertEqual(3, reply["version"])
        if before:
            self.assertEqual("Rain", reply["result"]["message"]["text"])
        self.assertEqual(before >= 2, reply["trace"]["enabled"])
        self.assertEqual(
            1 if before >= 2 else None,
            reply["result"].get("earlier_search_version"),
        )
        self.assertEqual((), self.session.history)
        self.assertEqual([], self.sink.events)
        self.assertEqual([], self.sink.gaps)
        self.assertFalse(self.session.capture_enabled)
        self.assertEqual(3, self.session.version)
        recovered = await self.request(
            "GET", "/api/session", headers=self.attempt
        )
        result = recovered.data["result"]
        self.assertNotIn("earlier_search_version", result)
        saved = self.session.saved_reply.result
        self.assertNotIn("earlier_search_version", saved)

    def competing_orders(self, action):
        for order in orders(self.question, (action,)):
            if order[0] == action:
                # The first request has already lost admission.
                yield (action, "refuse", "publish")
            else:
                yield order

    async def test_new_search_at_every_position(self):
        for order in self.competing_orders("delete"):
            with self.subTest(order=order):
                await self.open_search()
                for step in order:
                    if step == "delete":
                        response = await self.request("DELETE", "/api/session")
                        self.assertEqual("cleared", response.data["status"])
                    else:
                        await self.question_step(step)
                self.assertNotIn(self.token, self.sessions.items)
                self.assertEqual([], self.sink.events)
                self.assertEqual(
                    [] if order[0] == "delete" else ["Rain?"], self.calls
                )
                if order.index("delete") < 2:
                    self.assertEqual(410, self.status)
                    self.assertEqual(
                        "session_expired", self.reply["error"]["code"]
                    )
                else:
                    self.assertEqual(200, self.status)
                    self.assertEqual(3, self.reply["version"])

    async def test_extension_at_every_position(self):
        for order in orders(self.question, ("extend",)):
            with self.subTest(order=order):
                await self.open_search()
                expires = self.session.expires
                self.sessions.clock = lambda: expires - 1
                for step in order:
                    if step == "extend":
                        response = await self.request(
                            "PATCH", "/api/session", {"extensions": 0}
                        )
                    else:
                        await self.question_step(step)
                busy = order.index("extend") == 1
                if busy:
                    self.assertEqual(429, response.status_code)
                    self.assertEqual(
                        "session_busy", response.data["error"]["code"]
                    )
                else:
                    self.assertEqual(200, response.status_code)
                    self.assertEqual(
                        1, response.data["extension"]["extensions"]
                    )
                self.assertEqual(int(not busy), self.session.extensions)
                self.assertAlmostEqual(
                    expires + self.sessions.ttl * int(not busy),
                    self.session.expires,
                    delta=1,
                )
                self.assertEqual(3, self.session.version)
                self.assertEqual(3, self.reply["version"])
                self.assertEqual(["Rain?"], self.calls)

    async def test_second_tab_at_every_position(self):
        for order in self.competing_orders("tab"):
            with self.subTest(order=order):
                await self.open_search()
                for step in order:
                    if step == "tab":
                        response = await self.request(
                            "POST",
                            "/api/turn",
                            {"query": "Snow?", "version": 2},
                        )
                    else:
                        await self.question_step(step)
                self.assertEqual(3, self.session.version)
                self.assertEqual(1, len(self.sink.events))
                if order[0] == "tab":
                    self.assertEqual(200, response.status_code)
                    self.assertEqual(409, self.status)
                    self.assertEqual(
                        "session_changed", self.reply["error"]["code"]
                    )
                    self.assertEqual(
                        ["Snow?"],
                        [call["query"] for call in self.upstream.calls],
                    )
                    self.assertEqual([], self.calls)
                else:
                    self.assertEqual(200, self.status)
                    self.assertEqual(["Rain?"], self.calls)
                    self.assertEqual([], self.upstream.calls)
                    expected = (
                        "session_busy"
                        if order.index("tab") == 1
                        else "session_changed"
                    )
                    self.assertEqual(expected, response.data["error"]["code"])
