"""Synthetic consent, immutable turn projection and withdrawal races."""

import asyncio
import copy
import json
import logging
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn
from django.test import RequestFactory
from django.urls import resolve

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.sentences import checked_sentences
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_plan import (
    CatalogTurnPlan,
    TurnPlan,
)
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    AgentAnswer,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.retrieval.relevance import CALIBRATED_RELEVANCE_FLOOR
from depositarai.api.shared.admission import (
    MAX_REPLAY_BYTES,
    RERANK_REPLAY_FIELD,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_replies import measure_model_call
from depositarai.api.shared.stages import (
    MAX_STAGE_BYTES,
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
    capture_stages,
)
from depositarai.eligibility import EligibilityError
from depositarai.extension import Table
from depositarai.http_server.app_events import AppEventSink, TurnEvent
from depositarai.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
    MODEL_SHA256,
    PROMPT_SHA256,
    rank_scores,
    rebuild_replay,
    validate_request,
)
from depositarai.serialization import canonical_json
from depositarai.trace.contract import (
    TRACE_VERSION,
    CaptureChoice,
    validate_event,
)
from depositarai.trace.limits import TraceLimits
from depositarai.trace.store import TraceStore
from depositarai.trace.worker import TraceSink
from depositarai.website_backend.app import _capture_problem, create_app
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.sessions import (
    TRACE_VISITOR_WINDOW,
    Session,
    SessionError,
    Sessions,
    encode_session,
)
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import send_turn_and_update_session
from depositarai.website_backend.upstream import (
    Upstream,
    UpstreamError,
)
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from depositarai.website_backend.visitor_data import Operator
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    SHOWN_RECORDS,
    ConversationFixture,
    ConversationHTTPFixture,
    formats,
    in_memory,
    planner_reply,
    ranked_with_digests,
    report,
    result,
)
from tests.support.orders import orders
from tests.support.overview_fixtures import conditions, document, draft
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream
from tests.trace.fixtures import NOTICE_VERSION
from tests.trace.fixtures import event as trace_event
from tests.website_backend.test_website_identity import BOB, public_headers
from tests.website_backend.test_website_overview import (
    OverviewUpstream,
    ScoredFixture,
)

PRIVATE_DRAFT_VALUES = (
    "202-555-0147",
    "2001:db8::a42",
    "fixtureCredentialZ9pQ7k2",
)


class MemorySink:
    def __init__(self):
        self.events, self.gaps, self.revoked = [], [], {}
        self.reservations = set()
        self.failure = None
        self.deletion = "complete"

    def start(self):
        pass

    def close(self, timeout):
        self.timeout = timeout

    def reserve(self, test_id, _expires):
        self.reservations.add(test_id)
        return "ready"

    def extend_reservation(self, test_id, _expires):
        assert test_id in self.reservations

    def release_reservation(self, test_id):
        self.reservations.discard(test_id)

    def enqueue(self, event):
        if self.failure:
            raise self.failure
        self.events.append(copy.deepcopy(event))
        return "queued"

    def note_gap(self, test_id, epoch, turn, code):
        self.gaps.append((test_id, epoch, turn, code))

    def revoke(self, test_id, epoch):
        self.revoked[test_id] = epoch
        self.events = [
            event
            for event in self.events
            if event["shared_search_id"] != test_id
        ]
        return self.deletion

    def status(self, test_id):
        return {
            "capture_status": "revoked"
            if test_id in self.revoked
            else "queued",
            "deletion_status": self.deletion
            if test_id in self.revoked
            else "none",
        }


class RecordingHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.messages = []

    def emit(self, record):
        self.messages.append(self.format(record))


def local_tls_server(test, app, directory):
    cert, key = directory / "server.pem", directory / "server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-out",
            str(cert),
            "-keyout",
            str(key),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    listener = socket.socket()
    test.addCleanup(listener.close)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app, ssl_certfile=cert, ssl_keyfile=key, log_config=None
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()

    def stop():
        server.should_exit = True
        thread.join(5)
        test.assertFalse(thread.is_alive())

    test.addCleanup(stop)
    deadline = time.monotonic() + 5
    while (
        not server.started
        and thread.is_alive()
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    test.assertTrue(server.started)
    return f"https://127.0.0.1:{port}", cert


class EngineUpstream:
    def __init__(self, *, rerank_enabled=False):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                Path("/unused"),
                rerank_enabled=rerank_enabled,
            ),
            self.backend,
        )
        self.number = 0
        self.roles = {"2024": "include", "CSV": "include"}

    async def catalog_snapshot(self):
        """Name no catalog, so that no count can be recovered."""

    async def turn(
        self,
        payload,
        _client=None,
        _network=None,
        _session=None,
        *,
        capture_replay=False,
    ):
        self.number += 1
        first = self.number == 1
        self.backend.plan = {
            "kind": "new_search" if first else "refine",
            "topic": "氣候" if first else None,
            "roles": self.roles if first else {"2023年": "include"},
        }
        with capture_stages(capture_replay) as stages:
            response = await self.engine.turn(
                TurnRequest.model_validate(payload),
                f"upstream-{self.number}",
                capture_replay=capture_replay,
            )
        if stages is not None:
            response._stage_trace = stages.turn_data()
        return response


class GatedUpstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    async def turn(
        self, payload, client=None, network=None, session=None, **options
    ):
        self.started.set()
        await asyncio.to_thread(self.release.wait, 5)
        return await super().turn(payload, client, network, session, **options)


class LargeReplayBackend(ConversationFixture):
    format_padding = 0
    shared_publisher_cards = 0

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return ranked_with_digests([5.0] * len(payload["passages"]))
        if operation != "retrieve":
            return await super().call(operation, payload, timeout)
        found = report(
            payload["query"], count=0, conditions=payload["conditions"]
        )
        width, remainder = divmod(self.format_padding, 4000)
        for index in range(20):
            row = result(1, 1.0 / (1 + index))
            row.update(
                dataset_id=f"00000000-0000-0000-0000-{index + 1:012d}",
                name=f"dataset-{index}",
                organization_id=(
                    "shared"
                    if index >= 20 - self.shared_publisher_cards
                    else f"org-{index}"
                ),
                title=f"第 {index} 個氣候資料集",
                url=f"https://data.depositar.io/dataset/dataset-{index}",
                resource_formats=[
                    f"format-{j:03d}"
                    + "a" * (width + (index * 200 + j < remainder))
                    for j in range(200)
                ],
            )
            found["results"].append(row)
        return found


class ReplayHTTPBridge:
    def __init__(self, api):
        self.sent_stage_headers = []
        self.turn_rankings = []
        self.extra_stage = False
        self.bad_overview_citations = False
        self.wrong_overview_source = False
        self.transport = httpx.ASGITransport(app=api)
        self.async_client = httpx.AsyncClient

    async def request(self, request):
        response = await self.transport.handle_async_request(request)
        raw = await response.aread()
        if request.method == "GET":
            return response
        value = response.json()
        self.sent_stage_headers.append(
            (
                request.headers.get(STAGE_TRACE_HEADER),
                request.headers.get(STAGE_METRICS_HEADER),
            )
        )
        self.stage_reply = value.get("stage_trace")
        self.replay_reply = value.get(RERANK_REPLAY_FIELD)
        search = value.get("search")
        if search and search["rerank_scores"] is not None:
            self.turn_rankings.append(
                list(
                    zip(
                        (row["dataset_id"] for row in search["cards"]),
                        search["rerank_scores"],
                        strict=True,
                    )
                )
            )
        self.last = len(raw), response.headers, json.loads(request.content)
        if self.extra_stage:
            return httpx.Response(
                response.status_code, json={**value, "stage_trace": []}
            )
        if self.bad_overview_citations and request.url.path == "/v1/overview":
            value["stage_trace"]["dataset_cited"] = [False] * 5
            return httpx.Response(response.status_code, json=value)
        if self.wrong_overview_source and request.url.path == "/v1/overview":
            stage = value["stage_trace"]
            stage["candidates"][0]["sources"] = [2]
            stage["dataset_cited"] = [False, True, False, False, False]
            return httpx.Response(response.status_code, json=value)
        return response

    def client(self, **options):
        return self.async_client(
            transport=httpx.MockTransport(self.request), **options
        )


class StageBackend(LargeReplayBackend):
    overview_unavailable = False

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            topic = json.loads(payload["message"])["message"]
            plan = {
                "kind": "new_search",
                "topic": topic,
                "roles": self.plan.get("roles", {}),
            }
            return measure_model_call(
                operation,
                lambda *_: planner_reply(payload, plan),
                payload["message"],
                topic,
                {},
            )
        if operation == "rerank":
            return ranked_with_digests(
                [
                    int(text.split(maxsplit=3)[2]) / 4
                    for text in payload["passages"]
                ]
            )
        if operation != "conversation_overview":
            return await super().call(operation, payload, timeout)
        if self.overview_unavailable:
            return {"status": "unavailable", "sentences": [], "model_ms": 0.0}
        sentences, counts = checked_sentences(
            [
                draft(1, "收錄逐日的氣溫"),
                draft(2, "聯繫 " + " ".join(PRIVATE_DRAFT_VALUES), "no"),
                draft(2025550147, "收錄逐日的氣溫"),
            ],
            [
                dataset_input(
                    number,
                    document(str(number), title="氣溫觀測"),
                    conditions(None, None),
                )
                for number in (1, 2)
            ],
            payload["query"],
            english=False,
        )
        return {
            "status": "ok" if sentences else "none",
            "sentences": sentences,
            "sentence_counts": counts,
            "model_ms": 1.0,
        }


OPERATOR = Operator("Example Operator", "privacy@example.test")


class AllowanceStoreFixture(Sessions):
    has_persistent_trace_allowances = True

    def __init__(self):
        super().__init__()
        self.claims = {}

    async def claim_trace_slot(self, network):
        now = self.clock()
        if self.claims.get(network, 0) > now:
            return False
        self.claims[network] = now + TRACE_VISITOR_WINDOW
        return True


# After client.close(), the tests read what the writer wrote. The one second
# of the product is too short for a slow disk, and the writer then stops.
PATIENT = TraceLimits(shutdown_seconds=10)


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


class ConsentedWebsiteTests(unittest.TestCase):
    def setUp(self):
        self.sink, self.sessions = MemorySink(), Sessions()
        self.upstream = FakeUpstream()
        self.settings = replace(
            SETTINGS, trace_root=Path("/unused-private"), trace_limits=PATIENT
        )
        self.headers = {"Origin": ORIGIN}

    def start(self, upstream=None, settings=None):
        client = ASGITestClient(
            create_app(
                settings or self.settings,
                upstream or self.upstream,
                self.sessions,
                self.sink,
            ),
            raise_app_exceptions=False,
        )
        self.addCleanup(client.close)
        return client

    def record_debug_logs(self):
        root, records = logging.getLogger(), RecordingHandler()
        self.addCleanup(root.setLevel, root.level)
        self.addCleanup(root.removeHandler, records)
        root.addHandler(records)
        root.setLevel(logging.DEBUG)
        return records

    def session(self, client, *, capture=True, headers=None):
        response = client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION}
            if capture
            else {},
            headers=headers or self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        return value, {
            **(headers or self.headers),
            "Authorization": "Bearer " + value["token"],
        }

    def turn(
        self, client, headers, *, version=0, query="氣候2024 CSV", top_k=5
    ):
        return client.post(
            "/api/turn",
            json={"query": query, "version": version, "top_k": top_k},
            headers=headers,
        )

    def answer_with(self, trace, session, reply):
        """Send one question whose answer comes from `reply`."""
        context = {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"}
        turn = TurnRequest(
            query="Rain?",
            state=session.state,
            context=context,
            **session.previous_turn(),
        )

        async def answer(payload, *_keys, **_options):
            return TurnResponse(
                status="ok",
                message="Rain",
                state=session.state,
                revision="b" * 40,
                **reply(payload),
            )

        with patch.object(self.upstream, "turn", answer):
            response, _ = asyncio.run(
                send_turn_and_update_session(
                    turn,
                    session,
                    self.upstream,
                    trace,
                    context,
                    problem,
                    event=TurnEvent("request", "session", turn.query),
                )
            )
        return response.data

    def test_withdrawal_during_an_earlier_question_removes_the_link(self):
        trace = SearchTrace(self.settings, self.sink)
        session = self.sessions.get(self.sessions.create(capture=True))
        for topic in ("Rain", "Wind"):
            session.state = SearchState(topic=topic)
            session.advance_turn()
            session.remember_search()

        def earlier(payload):
            self.assertEqual(["Rain"], payload["earlier_topics"])
            trace.withdraw(session)
            return {
                "reason": "earlier_search",
                "plan": CatalogTurnPlan(
                    action="ask_about_earlier_search",
                    earlier_search=1,
                    record_rank=None,
                ),
            }

        data = self.answer_with(trace, session, earlier)
        self.assertEqual(3, data["version"])
        self.assertEqual((), session.history)
        self.assertNotIn("earlier_search_version", data["result"])
        self.assertEqual([], self.sink.events)

    def test_a_withdrawn_search_keeps_no_count(self):
        counted = {
            "reason": "catalog_count",
            "count_selection": CountSelection(
                scope=SearchState(topic="Rain"),
                forms=["rain"],
                reference=False,
                quoted=[],
                basis="Rain",
                lang=0,
            ),
        }
        for during in (False, True):
            with self.subTest(during=during):
                trace = SearchTrace(self.settings, self.sink)
                session = self.sessions.get(self.sessions.create(capture=True))

                def count(_payload, session=session, trace=trace):
                    if during:
                        trace.withdraw(session)
                    return counted

                data = self.answer_with(trace, session, count)
                self.assertEqual(
                    None if during else 1, data["result"].get("count_version")
                )
                trace.withdraw(session)
                self.assertNotIn("Rain", encode_session(session).decode())
                with self.assertRaises(SessionError) as refused:
                    session.saved_search(1)
                self.assertEqual(
                    "earlier_search_unavailable", refused.exception.code
                )

    def test_literal_site_hides_words_even_with_an_older_api(self):
        settings = replace(
            self.settings, features={"features": {"literal_search": True}}
        )
        trace = SearchTrace(settings, self.sink)
        event = TurnEvent("request", "session", "rain")
        upstream = AsyncMock(spec=Upstream)
        upstream.turn.side_effect = self.upstream.turn
        asyncio.run(
            send_turn_and_update_session(
                TurnRequest(query="rain"),
                Session(expires=1),
                upstream,
                trace,
                {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
                problem,
                event=event,
            )
        )
        fields = event.fields(keep_raw=True)
        self.assertEqual(fields["input_kind"], "text")
        self.assertIsNone(fields["question_raw"])
        self.assertIsNone(fields["question_analysis"])

    def test_literal_site_rejects_consent_and_old_capture(self):
        settings = replace(
            self.settings, features={"features": {"literal_search": True}}
        )
        choice = CaptureChoice(capture=True, consent_version=NOTICE_VERSION)
        for public in (False, True):
            error = _capture_problem(choice, settings, public=public)
            self.assertIsNotNone(error)
            self.assertEqual(
                error.data["error"]["code"], "capture_unavailable"
            )

        trace = SearchTrace(settings, self.sink)
        session = Session(expires=1, capture_enabled=True)
        data = {"context": {}, "query": "rain", "top_k": 5}
        self.assertIsNone(trace.begin(session, data))
        self.assertEqual(session.trace_attempt, 0)

    def test_notice_policy_precedes_choice_and_requires_new_session(self):
        client = self.start()
        policy = client.get(
            "/api/access",
            headers={**self.headers, "X-Depositar-Access-Version": "3"},
        ).json()
        self.assertEqual(
            policy["trace_policy"],
            {
                "available": True,
                # An old page sends this one, and this page the version of
                # its own words, if it is in the list.
                "consent_version": "search-trace-v3",
                "consent_versions": ["search-trace-v3", NOTICE_VERSION],
                "notice_version": "search-trace-v3",
                "notice_versions": ["search-trace-v3", NOTICE_VERSION],
                "retention_days": 7.0,
            },
        )
        self.assertEqual(self.sessions.items, {})
        for choice in (
            {"capture": True},
            {"capture": 1},
            {"capture": True, "consent_version": "old"},
            {
                "capture": True,
                "consent_version": NOTICE_VERSION,
                "notice_version": "search-trace-v3",
            },
            {"capture": True, "consent_version": "search-trace-v2"},
        ):
            response = client.post(
                "/api/session", json=choice, headers=self.headers
            )
            self.assertEqual(response.status_code, 422)
        default, headers = self.session(client, capture=False)
        self.turn(client, headers, query="unconsented fixture")
        self.assertEqual(self.sink.events, [])
        self.assertNotIn("capture_rerank_inputs", self.upstream.calls[-1])
        self.assertFalse(self.upstream.capture_replay)
        fresh, _ = self.session(client)
        self.assertNotEqual(default["token"], fresh["token"])
        self.assertNotEqual(fresh["token"], fresh["trace"]["shared_search_id"])
        self.assertEqual(self.sessions.get(fresh["token"]).state.topic, "")
        self.assertIsNone(default["trace"]["shared_search_id"])

    def test_a_record_names_the_version_that_the_person_read(self):
        client = self.start()
        for field, version in (
            ("notice_version", "search-trace-v3"),
            ("consent_version", NOTICE_VERSION),
        ):
            opened = client.post(
                "/api/session",
                json={"capture": True, field: version},
                headers=self.headers,
            ).json()
            self.assertEqual(version, opened["trace"]["consent_version"])
            self.assertEqual(version, opened["trace"]["notice_version"])
            self.assertEqual(
                opened["trace"]["shared_search_id"],
                opened["trace"]["test_session_id"],
            )
            headers = {
                **self.headers,
                "Authorization": "Bearer " + opened["token"],
            }
            reply = self.turn(client, headers).json()
            self.assertEqual(version, reply["trace"]["consent_version"])
            consent = self.sink.events[-1]["consent"]
            self.assertEqual(version, consent["consent_version"])

    def test_previous_browser_can_search_after_notice_changes(self):
        client = self.start()
        access = client.get(
            "/api/access",
            headers={**self.headers, "X-Depositar-Access-Version": "2"},
        )
        self.assertEqual(
            {
                "available": False,
                "consent_version": "search-trace-v2",
                "notice_version": "search-trace-v2",
                "retention_days": 7.0,
            },
            access.json()["trace_policy"],
        )
        session, headers = self.session(client, capture=False)
        turn = self.turn(client, headers)
        self.assertEqual(200, turn.status_code, turn.text)
        for trace in (session["trace"], turn.json()["trace"]):
            self.assertFalse(trace["enabled"])
            self.assertEqual("search-trace-v2", trace["consent_version"])

    def test_status_read_is_payload_free_and_keeps_owner_and_origin_checks(
        self,
    ):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers)
        response = client.get(
            "/api/session",
            headers={"Authorization": headers["Authorization"]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"trace"})
        self.assertNotIn("氣候", response.text)
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.assertEqual(
            client.get(
                "/api/session",
                headers={**headers, "Origin": "https://evil.example"},
            ).status_code,
            403,
        )
        self.assertEqual(
            client.request(
                "GET", "/api/session", content=b"x", headers=headers
            ).status_code,
            400,
        )

    def test_disabled_operator_configuration_does_not_admit_optin(self):
        client = self.start(settings=SETTINGS)
        response = client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            "capture_unavailable", response.json()["error"]["code"]
        )
        self.assertEqual(self.sessions.items, {})
        self.assertEqual(self.sink.events, [])

    def test_capture_keeps_four_notices_and_the_followup(self):
        recorded = trace_event()
        trace = SearchTrace(self.settings, self.sink)
        token = self.sessions.create(
            capture=True,
            consented_at=recorded["timestamp"],
            consent_version=NOTICE_VERSION,
        )
        session = self.sessions.get(token)
        snapshot = trace.begin(
            session, {**recorded["input"], "context": recorded["context"]}
        )
        notices = ["A", "B", "C", "D"]
        followup = MESSAGES["recency_order"]
        reply = TurnResponse(
            status="ok",
            message="one dataset",
            state=SearchState.model_validate(recorded["state_after"]),
            plan=TurnPlan.model_validate(recorded["execution"]["plan"]),
            revision="b" * 40,
            notices=notices,
            followup_notice=followup,
        )
        session.state = reply.state
        session.advance_turn()
        trace.finish(session, snapshot, reply, time.monotonic())
        self.assertEqual([], self.sink.gaps)
        self.assertEqual(1, len(self.sink.events))
        self.assertEqual(
            [followup, *notices], self.sink.events[-1]["output"]["notices"]
        )

    def test_two_turns_replay_from_their_executed_plans(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.assertEqual(
            self.turn(
                client, headers, version=1, query="改2023年"
            ).status_code,
            200,
        )
        first, second = [validate_event(value) for value in self.sink.events]
        self.assertEqual(first["state_before"]["topic"], "")
        self.assertEqual(first["state_after"]["time"]["start"], "2024")
        self.assertEqual(second["state_before"], first["state_after"])
        self.assertEqual(second["state_after"]["time"]["start"], "2023")
        self.assertEqual(second["state_after"]["formats"], formats(["CSV"]))
        self.assertEqual(second["input"]["query"], "改2023年")
        for event in (first, second):
            self.assertEqual(TRACE_VERSION, event["trace_version"])
            self.assertEqual("condition_edits", event["execution"]["kind"])
            plan = TurnPlan.model_validate(event["execution"]["plan"])
            replayed = plan.apply(
                SearchState.model_validate(event["state_before"])
            )
            self.assertEqual(event["state_after"], replayed.model_dump())
        edit = second["execution"]["plan"]
        self.assertEqual(
            ("refine", "set", "keep"),
            (edit["action"], edit["time_op"], edit["formats"]),
        )
        search = second["output"]["search"]
        # This fixture's reranker reports an order without scores.
        self.assertIsNone(search["relevant_count"])
        self.assertEqual(
            [None] * len(search["cards"]),
            [card["rerank_score"] for card in search["cards"]],
        )
        self.assertIn("reranker_scores", second["unavailable_trace"])
        self.assertNotIn("executed_plan", second["unavailable_trace"])
        self.assertEqual(search["cards"][0]["rank"], 1)
        self.assertIn("unknown_condition_results_retained", search["warnings"])
        self.assertEqual(second["upstream_request_id"], "upstream-2")
        self.assertEqual(
            second["identities"]["catalog_manifest_sha256"], "b" * 64
        )
        self.assertIsNone(second["identities"]["model_identity"])
        self.assertNotIn("url", search["cards"][0])
        self.assertNotIn("snippet", search["cards"][0])
        self.sessions.get(value["token"]).state.formats.include.clear()
        self.assertEqual(first["state_after"]["formats"], formats(["CSV"]))
        self.assertTrue(second["capture"]["complete"])

    def test_a_catalog_answer_keeps_its_plan_and_the_search(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers).status_code)
        plan = CatalogTurnPlan(
            action="ask_about_identified_record", record_rank=1
        )

        async def answer(payload, *_keys, **_options):
            return TurnResponse(
                status="ok",
                reason="catalog_metadata",
                message="CSV",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                plan=plan,
            )

        with patch.object(self.upstream, "turn", answer):
            reply = self.turn(client, headers, version=1, query="格式？")
        self.assertEqual(200, reply.status_code)
        self.assertEqual([], self.sink.gaps)
        recorded = validate_event(self.sink.events[1])
        self.assertEqual(plan.model_dump(), recorded["execution"]["plan"])
        self.assertEqual(recorded["state_before"], recorded["state_after"])

    def test_earlier_question_is_recorded_without_a_new_search(self):
        upstream = EngineUpstream()
        client = self.start(upstream)
        _, headers = self.session(client)
        plans = {
            "氣候": {"kind": "new_search", "topic": "氣候"},
            "公車": {"kind": "new_search", "topic": "公車"},
            "氣候的第一筆是什麼？": {
                "kind": "record_question",
                "words": "氣候的",
                "list": "氣候",
            },
        }
        call = upstream.backend.call

        async def choose(operation, payload, timeout):
            if operation == "conversation_plan":
                upstream.backend.plan = plans[query]
            return await call(operation, payload, timeout)

        shown = [ShownRecord(rank=1, dataset_id=IDS[0], title="公車")]
        with (
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(upstream.backend, "call", choose),
        ):
            for version, query in enumerate(plans):
                reply = self.turn(
                    client, headers, version=version, query=query
                )
        self.assertEqual(200, reply.status_code)
        self.assertEqual([], self.sink.gaps)
        recorded = validate_event(self.sink.events[2])
        self.assertEqual("earlier_search", recorded["output"]["reason"])
        self.assertIsNone(recorded["output"]["search"])
        self.assertEqual(recorded["state_before"], recorded["state_after"])
        self.assertEqual(1, recorded["execution"]["plan"]["earlier_search"])

    def test_the_answer_of_an_agent_leaves_the_search_in_force(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers).status_code)
        shown = Table(columns=["measure"], rows=[["mean"]])
        answer = AgentAnswer(
            agent="statistics",
            title={"zh": "統計助手", "en": "Statistics"},
            displays=[shown],
        )

        async def turn(payload, *_keys, **_options):
            self.assertEqual("氣候", payload["state"]["topic"])
            return TurnResponse(
                status="ok",
                reason="agent_answer",
                message="平均是 5。",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                answer=answer,
            )

        with patch.object(self.upstream, "turn", turn):
            reply = self.turn(client, headers, version=1, query="平均？")
            again = self.turn(client, headers, version=2, query="中位數？")
        result = reply.json()["result"]
        self.assertEqual("平均是 5。", result["message"]["text"])
        self.assertEqual(answer.model_dump(), result["answer"])
        self.assertNotIn("reason", result)
        self.assertEqual(200, again.status_code)
        _, second, _ = self.sink.events
        self.assertEqual("agent_answer", second["output"]["reason"])
        self.assertEqual([], self.sink.gaps)

    def test_bilingual_rerank_requests_replay_from_private_trace(self):
        upstream = EngineUpstream(rerank_enabled=True)
        upstream.backend.english = {
            "topic_en": ["climate", "unused retrieval wording"]
        }
        original = upstream.backend.call
        recorded, documents = [], []

        def cpu_rank(payload):
            query, passages = validate_request(payload)
            return rank_scores(
                [
                    5.0
                    if query == "climate"
                    else CALIBRATED_RELEVANCE_FLOOR - 1 - i
                    for i in range(len(passages))
                ]
            )

        async def scored(operation, payload, timeout):
            if operation == "rerank":
                response = cpu_rank(payload)
                recorded.append((payload, response))
                return {
                    **response,
                    "_reranker_digests": [MODEL_SHA256, PROMPT_SHA256],
                }
            value = await original(operation, payload, timeout)
            if operation == "retrieve":
                value["results"][0].update(
                    title="Climate observations",
                    tags=["climate"],
                    notes="Monthly data.",
                )
                documents[:] = value["results"]
            return value

        upstream.backend.call = scored
        client = self.start(upstream)
        _, headers = self.session(client)
        records = self.record_debug_logs()
        response = self.turn(
            client, headers, query="2024 氣候 CSV sentinel-q", top_k=2
        )
        logging.getLogger("depositarai.website_backend").debug(
            "capture-control"
        )
        self.assertEqual(response.status_code, 200, response.text)
        # Neither the query, the plan nor a score reaches ordinary logs.
        logged = "\n".join(records.messages)
        self.assertIn("capture-control", logged)
        for secret in ("sentinel-q", "new_search", "5.0", "rerank_score"):
            self.assertNotIn(secret, logged)
        result = response.json()["result"]
        self.assertNotIn("plan", result)
        self.assertNotIn("rerank_scores", result["search"])
        self.assertNotIn("rerank_replay", result["search"])
        self.assertEqual(1, result["search"]["relevant_count"])
        self.assertEqual("ok", result["status"])
        self.assertNotIn("revision", result)
        self.assertNotIn("catalog_manifest_sha256", result["search"])
        self.assertNotIn("filter_scope", result["search"])
        event = validate_event(self.sink.events[0])
        search = event["output"]["search"]
        scores = [card["rerank_score"] for card in search["cards"]]
        self.assertEqual(5.0, scores[0])
        self.assertTrue(
            all(score < CALIBRATED_RELEVANCE_FLOOR for score in scores[1:])
        )
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual("new_search", event["execution"]["plan"]["action"])
        self.assertNotIn("reranker_scores", event["unavailable_trace"])
        self.assertNotIn("reranker_replay", event["unavailable_trace"])
        self.assertNotIn("reranker_complete_order", event["unavailable_trace"])
        replay = search["rerank_replay"]
        bundle = SimpleNamespace(
            bundle_id="1" * 64,
            manifest_sha256="b" * 64,
            documents=documents,
        )
        self.assertEqual(MODEL_ID, replay["model_id"])
        self.assertEqual(MODEL_REVISION, replay["model_revision"])
        self.assertEqual(MODEL_SHA256, replay["model_sha256"])
        self.assertEqual(PROMPT_SHA256, replay["prompt_sha256"])
        self.assertEqual(
            "release-111111111111-bbbbbbbbbbbb", replay["release_id"]
        )
        self.assertEqual("b" * 40, replay["release_revision"])
        self.assertEqual(
            {"climate", "氣候"}, {entry["text"] for entry in replay["queries"]}
        )
        self.assertNotIn("unused retrieval wording", json.dumps(event))
        displayed = [card["dataset_id"] for card in search["cards"]]
        inputs, requests = rebuild_replay(
            replay, displayed, bundle, "b" * 40, stages=event["stages"]
        )
        self.assertGreater(len(inputs), len(displayed))
        self.assertEqual(
            recorded,
            [(payload, cpu_rank(payload)) for payload in requests],
        )

    def _translated_website(self, directory, translation):
        backend = ConversationFixture()
        backend.plan = {
            "kind": "new_search",
            "topic": "climate observations",
        }
        backend.translation = {"topic_zh": translation}
        original = backend.call

        async def translated(operation, payload, timeout):
            if operation == "rerank":
                return ranked_with_digests([1.0] * len(payload["passages"]))
            return await original(operation, payload, timeout)

        backend.call = translated
        key = directory / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        api = create_api(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                key,
                rerank_enabled=True,
            ),
            backend,
        )
        upstream, ca = local_tls_server(self, api, directory)
        settings = replace(
            self.settings,
            upstream=upstream,
            key_file=key,
            upstream_ca_file=ca,
            trace_root=directory / "traces",
        )
        client = ASGITestClient(create_app(settings, Upstream(settings)))
        self.addCleanup(client.close)
        return client, TraceStore(settings.trace_root)

    def _wait_trace_status(self, client, headers, key, expected):
        deadline = time.monotonic() + PATIENT.shutdown_seconds
        while True:
            status = client.get("/api/session", headers=headers).json()[
                "trace"
            ]
            if status[key] == expected or time.monotonic() >= deadline:
                self.assertEqual(expected, status[key])
                return
            time.sleep(0.01)

    def test_tls_consent_trace_does_not_log_query_or_translation(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        translation = "氣候觀測翻譯"
        query = "Find climate observations original-sentinel"
        client, store = self._translated_website(
            Path(temporary.name), translation
        )
        records = self.record_debug_logs()
        value, headers = self.session(client)
        identifier = value["trace"]["shared_search_id"]
        response = self.turn(client, headers, query=query)
        self.assertEqual(200, response.status_code)
        reply = response.json()
        words = reply["result"].pop("search_words")
        self.assertEqual(translation, words["translation"])
        self.assertNotIn(translation, json.dumps(reply, ensure_ascii=False))
        self.assertNotIn(RERANK_REPLAY_FIELD, response.text)
        self._wait_trace_status(client, headers, "capture_status", "captured")
        self._assert_translation_trace(store, identifier, query, translation)

        withdrawn = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(200, withdrawn.status_code)
        self._wait_trace_status(client, headers, "deletion_status", "complete")
        self.assertFalse((store.root / identifier).exists())
        for path in store.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(query.encode(), path.read_bytes())
                self.assertNotIn(translation.encode(), path.read_bytes())
        self.assertEqual(
            200, self.turn(client, headers, version=1, query=query).status_code
        )
        self.assertFalse((store.root / identifier).exists())
        logged = "\n".join(records.messages)
        self.assertIn("receive_response_headers.complete", logged)
        for text in (query, "original-sentinel", translation):
            self.assertNotIn(text, logged)
            escaped = json.dumps(text)[1:-1]
            self.assertNotIn(escaped, logged)
            self.assertNotIn(escaped.replace("\\", "\\\\"), logged)

    def _assert_translation_trace(self, store, identifier, query, translation):
        event = validate_event(store.export(identifier)["events"][0])
        self.assertIn(query, json.dumps(event, ensure_ascii=False))
        replay = event["output"]["search"]["rerank_replay"]
        self.assertEqual(
            [
                {
                    "text": translation,
                    "sha256": sha256(translation.encode()).hexdigest(),
                }
            ],
            replay["queries"],
        )

    def test_older_reranker_ranks_without_replay_evidence(self):
        client = self.start(EngineUpstream(rerank_enabled=True))
        _, headers = self.session(client)
        response = self.turn(client, headers)
        self.assertEqual(200, response.status_code, response.text)
        event = self.sink.events[0]
        search = event["output"]["search"]
        self.assertEqual("applied", search["rerank_status"])
        self.assertIsNone(search["rerank_replay"])
        self.assertIn("reranker_replay", event["unavailable_trace"])

    def test_near_limit_twenty_cards_keep_search_and_omit_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            source = LargeReplayBackend()
            source.plan["roles"] = {"2024": "include", "CSV": "include"}
            api = create_api(
                Settings(
                    "b" * 40,
                    "b" * 64,
                    Path("/catalog") / ("sha256-" + "1" * 64),
                    key,
                    rerank_enabled=True,
                ),
                source,
            )
            client = self.start(
                settings=replace(self.settings, key_file=key),
                upstream=Upstream(replace(self.settings, key_file=key)),
            )
            bridge = ReplayHTTPBridge(api)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                self._check_replay_response_sizes(client, source, bridge)

    def test_condition_edit_captures_the_committed_topic_and_executed_plan(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            settings = replace(self.settings, key_file=key)
            source = LargeReplayBackend()
            source.plan["roles"] = {"2024": "include", "CSV": "include"}
            api = create_api(
                Settings(
                    "b" * 40,
                    "b" * 64,
                    Path("/catalog") / ("sha256-" + "1" * 64),
                    key,
                    True,
                    20,
                ),
                source,
            )
            client = self.start(Upstream(settings), settings)
            bridge = ReplayHTTPBridge(api)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                _, headers = self.session(client)
                first = self.turn(client, headers, top_k=5)
                self.assertEqual(200, first.status_code, first.text)
                condition_id = first.json()["condition_editor"]["ids"]["time"]
                edit = client.post(
                    "/api/turn",
                    headers=headers,
                    json={
                        "version": 1,
                        "edit": {"op": "remove", "id": condition_id},
                    },
                )
                restored = client.post(
                    "/api/turn",
                    headers=headers,
                    json={
                        "version": 2,
                        "edit": {"op": "restore", "version": 1},
                    },
                )
        self.assertEqual(200, edit.status_code, edit.text)
        event = validate_event(self.sink.events[-2])
        self.assertEqual(
            event["state_before"]["topic"], event["input"]["query"]
        )
        self.assertEqual("clear", event["execution"]["plan"]["time_op"])
        self.assertIsNone(event["state_after"]["time"])
        self.assertNotIn(condition_id, str(event))
        self.assertNotEqual("executed", event["stages"]["status"]["Propose"])
        self.assertIsNotNone(event["output"]["search"]["rerank_replay"])

        self.assertEqual(200, restored.status_code, restored.text)
        event = validate_event(self.sink.events[-1])
        self.assertIsNone(event["state_before"]["time"])
        self.assertEqual(
            first.json()["result"]["state"]["time"]["start"],
            event["state_after"]["time"]["start"],
        )
        self.assertEqual("new_search", event["execution"]["plan"]["action"])
        self.assertEqual(
            event["state_after"]["topic"], event["input"]["query"]
        )
        self.assertNotIn("history", event)

    def _check_replay_response_sizes(self, client, source, bridge):
        _, headers = self.session(client, capture=False)
        self.assertEqual(200, self.turn(client, headers, top_k=20).status_code)
        plain_size, plain_headers, plain_payload = bridge.last
        self._assert_no_replay_headers(plain_headers)
        self.assertIsNone(bridge.replay_reply)

        source.format_padding = MAX_TURN_RESPONSE_BYTES - plain_size - 700
        _, headers = self.session(client)
        response = self.turn(client, headers, top_k=20)
        near_size, near_headers, _ = bridge.last
        self.assertLess(MAX_TURN_RESPONSE_BYTES - 1024, near_size)
        self.assertEqual(200, response.status_code)
        self.assertLessEqual(near_size, MAX_TURN_RESPONSE_BYTES)
        self.assertEqual(20, len(response.json()["result"]["search"]["cards"]))
        self._assert_no_replay_headers(near_headers)
        self.assertIsNone(bridge.replay_reply)
        event = self.sink.events[-1]
        self.assertIsNone(event["output"]["search"]["rerank_replay"])
        self.assertIn("reranker_replay", event["unavailable_trace"])
        self.assertIsNone(event["stages"])
        self.assertIn("stage_observations", event["unavailable_trace"])

        source.format_padding = 0
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers, top_k=20).status_code)
        tagged_size, tagged_headers, tagged_payload = bridge.last
        self.assertEqual(plain_payload.keys(), tagged_payload.keys())
        self.assertIsNotNone(bridge.stage_reply)
        self.assertLess(
            tagged_size - plain_size, MAX_STAGE_BYTES + MAX_REPLAY_BYTES
        )
        self.assertEqual("executed", bridge.stage_reply["status"]["rerank"])
        self._assert_no_replay_headers(tagged_headers)
        replay = self.sink.events[-1]["output"]["search"]["rerank_replay"]
        self.assertEqual(bridge.replay_reply, replay)
        self.assertEqual(20, len(replay["inputs"]))
        self.assertGreater(len(canonical_json(replay)), 1024)
        self.assertLessEqual(len(canonical_json(replay)), MAX_REPLAY_BYTES)
        _, headers = self.session(client)
        with patch(
            "depositarai.website_backend.upstream.MAX_REPLAY_BYTES",
            len(canonical_json(replay)),
        ):
            self.turn(client, headers, top_k=20).raise_for_status()
        self.assertEqual(
            bridge.replay_reply,
            self.sink.events[-1]["output"]["search"]["rerank_replay"],
        )
        self._check_replay_field_limits(client, bridge)

    def _assert_no_replay_headers(self, headers):
        self.assertFalse(
            any(name.startswith("x-search-rerank-replay") for name in headers)
        )

    def _check_replay_field_limits(self, client, bridge):
        for module, api_sends_replay in (
            ("depositarai.api.conversation.app", False),
            ("depositarai.website_backend.upstream", True),
        ):
            with self.subTest(module=module):
                _, headers = self.session(client)
                with patch(f"{module}.MAX_REPLAY_BYTES", 1024):
                    reply = self.turn(client, headers, top_k=20)
                self.assertEqual(200, reply.status_code)
                self.assertEqual(
                    api_sends_replay, bridge.replay_reply is not None
                )
                event = self.sink.events[-1]
                self.assertIsNone(event["output"]["search"]["rerank_replay"])
                self.assertIn("reranker_replay", event["unavailable_trace"])

    def _stage_website(
        self, directory, *, backend=None, max_turns=1, sessions=None
    ):
        key = directory / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        settings = replace(
            self.settings,
            key_file=key,
            trace_root=directory / "traces",
            trace_limits=replace(
                self.settings.trace_limits, max_turns=max_turns
            ),
        )
        api = create_api(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                key,
                rerank_enabled=True,
            ),
            backend or StageBackend(),
        )
        bridge = ReplayHTTPBridge(api)
        client = ASGITestClient(
            create_app(settings, Upstream(settings), sessions)
        )
        self.addCleanup(client.close)
        return (
            client,
            bridge,
            TraceStore(settings.trace_root, settings.trace_limits),
        )

    def _turn_and_overview(self, client, capture, **turn_options):
        session, headers = self.session(client, capture=capture)
        turn = self.turn(client, headers, **turn_options)
        self.assertEqual(200, turn.status_code, turn.text)
        result = turn.json()["result"]
        result.pop("timing_ms")
        overview = client.post(
            "/api/overview", json={"version": 1}, headers=headers
        )
        self.assertEqual(200, overview.status_code, overview.text)
        return session["trace"]["shared_search_id"], result, overview.json()

    def test_replay_keeps_overview_selection_beyond_the_first_five_cards(self):
        backend = StageBackend()
        backend.shared_publisher_cards = 5
        backend.plan["roles"] = {"CSV": "include"}
        for query in ("Climate observations CSV", "氣候觀測 CSV"):
            with (
                self.subTest(query=query),
                tempfile.TemporaryDirectory() as temporary,
            ):
                client, bridge, store = self._stage_website(
                    Path(temporary), backend=backend
                )
                with patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ):
                    identifier, result, _ = self._turn_and_overview(
                        client, True, top_k=8, query=query
                    )
                client.close()
                (event,) = store.export(identifier)["events"]
                ids = [
                    card["dataset_id"] for card in result["search"]["cards"]
                ]
                selected = [ids[i] for i in (0, 1, 5, 6, 7)]
                self.assertEqual(selected, event["overview"]["dataset_ids"])
                self.assertEqual(event, validate_event(event))
                for invalid in (
                    selected[::-1],
                    [*selected[:-1], "00000000-0000-0000-0000-000000000099"],
                ):
                    event["overview"]["dataset_ids"] = invalid
                    with self.assertRaisesRegex(
                        ValueError, "trace_overview_datasets_invalid"
                    ):
                        validate_event(event)
                event["overview"]["dataset_ids"] = selected
                event["output"]["search"]["relevant_count"] = 7
                with self.assertRaisesRegex(
                    ValueError, "trace_overview_datasets_invalid"
                ):
                    validate_event(event)

    def test_search_ranking_and_overview_are_identical_with_consent(self):
        with tempfile.TemporaryDirectory() as temporary:
            backend = StageBackend()
            backend.plan["roles"] = {"2024": "include", "CSV": "include"}
            client, bridge, store = self._stage_website(
                Path(temporary), backend=backend
            )
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch(
                    "depositarai.website_backend.app.utc_now",
                    return_value="2026-12-07T00:00:00Z",
                ),
            ):
                disabled, plain, plain_overview = self._turn_and_overview(
                    client, False
                )
                self.assertIsNone(bridge.stage_reply)
                identifier, traced, traced_overview = self._turn_and_overview(
                    client, True
                )
            self.assertIsNone(disabled)
            self.assertEqual(
                [(None, None)] * 2 + [("1", "1")] * 2,
                bridge.sent_stage_headers,
            )
            self.assertEqual(plain, traced)
            self.assertEqual(plain_overview, traced_overview)
            self.assertEqual(
                [
                    {
                        "text": "〈氣溫觀測〉收錄逐日的氣溫（CSV）。",
                        "sources": [1],
                    }
                ],
                traced_overview["overview"]["sentences"],
            )
            expected = [
                (f"00000000-0000-0000-0000-{i:012d}", (i - 1) / 4)
                for i in range(20, 0, -1)
            ]
            self.assertEqual(
                [expected[:5], expected[:5]], bridge.turn_rankings
            )
            self.assertEqual(
                [identifier for identifier, _ in expected[:5]],
                [card["dataset_id"] for card in traced["search"]["cards"]],
            )
            self.assertNotIn("stage_trace", traced)
            self.assertNotIn("stage_trace", traced_overview)
            client.close()
            export = store.export(identifier)
            self.assertTrue(export["complete"])
            self.assertEqual(1, len(export["events"]))
            event = export["events"][0]
            self._check_private_overview_export(
                store, identifier, bridge.stage_reply, event
            )
            self._check_observed_turn(event, expected)

    def _check_private_overview_export(self, store, identifier, wire, event):
        stored = (store.root / identifier / "turn-001.json").read_text()
        self.assertEqual(7, event["trace_version"])
        self.assertEqual(wire, event["overview"])
        self.assertEqual(event, json.loads(stored))
        for payload in (json.dumps(wire), stored, json.dumps(event)):
            for private in (*PRIVATE_DRAFT_VALUES, "2025550147", "raw_text"):
                self.assertNotIn(private, payload)

    def _check_observed_turn(self, event, expected):
        stages, overview = event["stages"], event["overview"]
        self.assertIsNotNone(stages)
        (measured,) = stages["model_calls"]["conversation_plan"]
        self.assertEqual({"model_http_ms"}, set(measured))
        self.assertGreaterEqual(measured["model_http_ms"], 0)
        for stage in ("Read", "Propose", "Check", "Commit"):
            self.assertEqual("executed", stages["status"][stage])
            self.assertIn(stage, stages["planning"])
        self.assertEqual("executed", stages["status"]["conditions"])
        self.assertEqual("executed", stages["status"]["rerank"])
        self.assertEqual(
            expected,
            [(row["dataset_id"], row["score"]) for row in stages["rerank"]],
        )
        self.assertEqual(
            expected[:5],
            [
                (row["dataset_id"], row["rerank_score"])
                for row in event["output"]["search"]["cards"]
            ],
        )
        self.assertEqual("executed", overview["status"])
        self.assertEqual(
            [row["dataset_id"] for row in event["output"]["search"]["cards"]],
            overview["dataset_ids"],
        )
        self.assertEqual(3, overview["input_count"])
        self.assertEqual(
            [True, False, False, False, False], overview["dataset_cited"]
        )
        self.assertEqual(
            [
                {"sources": [1], "decision": "kept"},
                {"sources": [2], "decision": "invalid_text"},
                {"sources": [None], "decision": "invalid_sources"},
            ],
            overview["candidates"],
        )

    def test_unrequested_stages_are_rejected_on_turn_and_overview(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, _ = self._stage_website(Path(temporary))
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                _, headers = self.session(client, capture=False)
                self.assertEqual(200, self.turn(client, headers).status_code)
                bridge.extra_stage = True
                overview = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, overview.status_code)
                self.assertEqual(
                    503, self.turn(client, headers, version=1).status_code
                )

    def test_inconsistent_citation_results_are_unmeasured_in_trace(self):
        for field in ("bad_overview_citations", "wrong_overview_source"):
            with self.subTest(field=field):
                self.check_inconsistent_citation(field)

    def check_inconsistent_citation(self, field):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(Path(temporary))
            setattr(bridge, field, True)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                identifier, _, overview = self._turn_and_overview(client, True)
            self.assertEqual("ok", overview["overview"]["status"])
            client.close()
            stage = store.export(identifier)["events"][0]["overview"]
            self.assertEqual("evidence_unavailable", stage["reason"])
            self.assertNotIn("dataset_cited", stage)

    def test_overview_503_without_internal_error_is_unmeasured(self):
        with tempfile.TemporaryDirectory() as temporary:
            backend = StageBackend()
            backend.overview_unavailable = True
            client, bridge, store = self._stage_website(
                Path(temporary), backend=backend
            )
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                session, headers = self.session(client)
                self.assertEqual(200, self.turn(client, headers).status_code)
                outcome = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, outcome.status_code)
                self.assertEqual("unmeasured", bridge.stage_reply["status"])
            client.close()
            event = store.export(session["trace"]["shared_search_id"])[
                "events"
            ][0]
            self.assertEqual("unmeasured", event["overview"]["status"])

    def test_a_withdrawal_after_the_checks_keeps_a_consistent_trace(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(Path(temporary))
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch.object(AppEventSink, "submit") as submit,
                patch(
                    "depositarai.api.conversation.overview.reply.require_eligible",
                    side_effect=EligibilityError("withdrawn"),
                ),
            ):
                session, headers = self.session(client)
                self.assertEqual(200, self.turn(client, headers).status_code)
                outcome = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, outcome.status_code)
                event = submit.call_args.args[0].fields(False)
                self.assertEqual("unavailable", event["outcome"])
                self.assertEqual(
                    {"kept": 1, "invalid_text": 1, "invalid_sources": 1},
                    event["sentence_counts"],
                )
            client.close()
            identifier = session["trace"]["shared_search_id"]
            stage = store.export(identifier)["events"][0]["overview"]
            self.assertEqual("unavailable", stage["reason"])
            self.assertEqual([False] * 5, stage["dataset_cited"])
            self.assertEqual(
                "no_confirmed_source", stage["candidates"][0]["decision"]
            )

    def test_overview_retry_cannot_replace_a_newer_turn_with_the_same_cards(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(
                Path(temporary), max_turns=2
            )
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                session, headers = self.session(client)
                self._interleave_overviews(client, bridge, headers)
            client.close()
            turns = store.export(session["trace"]["shared_search_id"])[
                "events"
            ]
            self.assertEqual("not_requested", turns[0]["overview"]["reason"])
            self.assertEqual("validated", turns[1]["overview"]["reason"])

    def _interleave_overviews(self, client, bridge, headers):
        started, release = threading.Event(), threading.Event()
        request = bridge.request

        async def refuse_first_overview(outgoing):
            if outgoing.url.path == "/v1/overview" and not started.is_set():
                started.set()
                await asyncio.to_thread(release.wait, 5)
                return httpx.Response(429)
            return await request(outgoing)

        def overview(version):
            return client.post(
                "/api/overview", json={"version": version}, headers=headers
            )

        self.assertEqual(200, self.turn(client, headers).status_code)
        replies = []
        with patch.object(bridge, "request", refuse_first_overview):
            thread = threading.Thread(
                target=lambda: replies.append(overview(1))
            )
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                result = self.turn(
                    client, headers, version=1, query="氣候 CSV"
                )
                self.assertEqual(200, result.status_code, result.text)
                first, second = bridge.turn_rankings
                self.assertEqual(first, second)
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(429, replies[0].status_code)
        self.assertEqual(200, overview(2).status_code)
        self.assertEqual("氣候 CSV", bridge.last[2]["query"])

    def test_real_writer_round_trip_keeps_default_payload_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "traces"
            settings = replace(
                self.settings,
                trace_root=root,
                session_redis_host="session-redis",
                session_redis_password_file=Path("/unused-session-password"),
            )
            upstream = EngineUpstream()
            upstream.roles = {}
            client = ASGITestClient(
                create_app(settings, upstream, self.sessions)
            )
            self.addCleanup(client.close)
            _, default_headers = self.session(client, capture=False)
            self.turn(client, default_headers, query="unconsented sentinel")
            client.close()
            client = ASGITestClient(
                create_app(settings, EngineUpstream(), self.sessions)
            )
            self.addCleanup(client.close)
            value, headers = self.session(client)
            self.assertNotIn(value["token"], self.sessions.items)
            self.turn(client, headers)
            self.turn(client, headers, version=1, query="改2023年")
            self._wait_trace_status(
                client, headers, "capture_status", "captured"
            )
            identifier = value["trace"]["shared_search_id"]
            self.assertFalse(TraceStore(root).export(identifier)["complete"])
            client.close()
            exported = TraceStore(root).export(identifier)
            self.assertTrue(exported["complete"])
            self.assertEqual(len(exported["events"]), 2)
            self.assertNotIn("unconsented sentinel", json.dumps(exported))
            self.assertEqual(
                {name.name for name in root.iterdir()},
                {".trace.lock", identifier},
            )

    def test_unavailable_attempts_do_not_advance_committed_version(self):
        client = self.start()
        value, headers = self.session(client)
        self.upstream.error = UpstreamError()
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.error = None
        self.upstream.status = "unavailable"
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.status = "ok"
        self.assertEqual(self.turn(client, headers).status_code, 200)
        # Nobody has judged the words of a turn that has no reply at all.
        self.assertEqual([event["turn"] for event in self.sink.events], [1, 2])
        self.assertEqual(
            [event["output"]["version"] for event in self.sink.events], [0, 1]
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertEqual(
            self.sink.events[0]["capture"]["gaps"], ["result_unavailable"]
        )

    def test_a_private_message_leaves_no_trace(self):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers, query="河川水質")
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        self.upstream.log_without_question = True
        reply = self.turn(client, headers, version=1, query="測試私人訊息")
        self.assertEqual(200, reply.status_code)
        self.assertNotIn("log_without_question", reply.json()["result"])
        self.upstream.status, self.upstream.reason = "ok", "none"
        self.upstream.log_without_question = False
        self.turn(client, headers, version=1, query="地下水位")
        self.assertEqual([1, 2], [event["turn"] for event in self.sink.events])
        self.assertEqual([], self.sink.gaps)
        # The evaluator compares these two numbers.
        self.assertEqual(
            [1, 2], [event["output"]["version"] for event in self.sink.events]
        )
        self.assertNotIn(
            "測試私人訊息", json.dumps(self.sink.events, ensure_ascii=False)
        )

    def test_no_record_follows_a_search_that_nobody_judged(self):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers, query="河川水質")
        self.upstream.log_without_question = True
        for status in ("ok", "degraded"):
            self.upstream.status = status
            version = 1 if status == "ok" else 2
            reply = self.turn(
                client, headers, version=version, query="測試私人訊息"
            ).json()
            self.assertEqual("unavailable", reply["trace"]["capture_status"])
            # The visitor can still delete the earlier record.
            self.assertTrue(reply["trace"]["enabled"])
        self.upstream.status, self.upstream.log_without_question = "ok", False
        self.turn(client, headers, version=3, query="只要 PDF")
        self.assertEqual([1], [event["turn"] for event in self.sink.events])
        self.assertEqual([], self.sink.gaps)

    def test_a_record_that_failed_to_start_stops_with_its_search(self):
        client = self.start()
        _, headers = self.session(client)
        self.upstream.log_without_question = True
        with patch(
            "depositarai.website_backend.trace.SearchTrace.begin",
            side_effect=RuntimeError,
        ):
            self.turn(client, headers, query="測試私人訊息")
        self.upstream.log_without_question = False
        self.turn(client, headers, version=1, query="只要 PDF")
        self.assertEqual([], self.sink.events)

    def test_a_private_turn_stops_an_inflight_overview_record(self):
        found = ConversationHTTPFixture(self, ScoredFixture()).turn()
        upstream = OverviewUpstream(TurnResponse.model_validate(found.json()))
        client = self.start(upstream)
        _, headers = self.session(client)
        self.turn(client, headers).raise_for_status()

        async def during_summary(*args, **kwargs):
            upstream.result = upstream.result.model_copy(
                update={"log_without_question": True}
            )
            private = await asyncio.to_thread(
                self.turn, client, headers, version=1
            )
            private.raise_for_status()
            return upstream.sentences

        with (
            patch.object(upstream, "overview", during_summary),
            patch.object(self.sink, "enqueue_overview", create=True) as write,
        ):
            reply = client.post(
                "/api/overview", json={"version": 1}, headers=headers
            )
        self.assertEqual(200, reply.status_code, reply.text)
        write.assert_not_called()
        self.assertEqual(1, len(self.sink.events))

    def test_clarification_and_rejection_keep_the_state(self):
        client = self.start()
        _, headers = self.session(client)
        self.upstream.status = "clarification_required"
        self.turn(client, headers, query="最近水質")
        self.upstream.status = "rejected"
        self.turn(client, headers, version=1, query="無關問題")
        self.assertEqual(2, len(self.sink.events))
        for event in self.sink.events:
            self.assertEqual(event["state_before"], event["state_after"])
            self.assertIsNone(event["pending_after"])

    def test_degraded_turn_is_a_complete_unchanged_state_record(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.upstream.status = "degraded"
        response = self.turn(client, headers, version=1, query="只要 PDF")
        self.assertEqual(response.status_code, 200, response.text)
        event = validate_event(self.sink.events[-1])
        self.assertTrue(event["capture"]["complete"], event["capture"])
        self.assertEqual(event["output"]["status"], "degraded")
        self.assertIsNone(event["execution"]["plan"])
        self.assertEqual(event["state_before"], event["state_after"])
        self.assertEqual(event["state_before"], event["output"]["state"])
        self.assertIsNone(event["output"]["search"]["applied_conditions"])

    def test_sink_and_projection_failure_preserve_search_and_mark_gaps(self):
        client = self.start()
        value, headers = self.session(client)
        self.sink.failure = OSError("private sentinel")
        reply = self.turn(client, headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(
            reply.json()["trace"]["capture_status"], "unavailable"
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertEqual(self.sink.gaps[-1][-1], "unavailable")
        with patch(
            "depositarai.website_backend.trace.SearchTrace.begin",
            side_effect=ValueError,
        ):
            reply = self.turn(client, headers, version=1)
        self.assertEqual(reply.status_code, 200)
        self.assertFalse(self.sessions.get(value["token"]).busy)
        self.assertEqual(self.sessions.get(value["token"]).version, 2)
        self.assertEqual(self.sink.gaps[-1][-1], "projection_invalid")
        self.assertNotIn("private sentinel", reply.text)

    def test_withdrawal_leaves_the_ordinary_summary_record(self):
        # With shared sessions, a recorded search has a store of its own.
        for sessions in (Sessions(), AllowanceStoreFixture()):
            with self.subTest(store=type(sessions).__name__):
                self.check_summary_record(sessions)

    def check_summary_record(self, sessions):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(
                Path(temporary), sessions=sessions
            )
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch.object(AppEventSink, "submit", autospec=True) as submit,
            ):
                session, headers = self.session(client)
                self.assertEqual(
                    not sessions.has_persistent_trace_allowances,
                    session["token"] in sessions.items,
                )
                self.assertEqual(200, self.turn(client, headers).status_code)
                reply = client.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=headers,
                )
                self.assertEqual(200, reply.status_code)
                self._wait_trace_status(
                    client, headers, "deletion_status", "complete"
                )
                summary = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(200, summary.status_code)
            client.close()
            turn, event = [
                call.args[1].fields(False)
                for call in submit.call_args_list
                if call.args[0].source == "bff"
            ]
            self.assertEqual("turn", turn["event"])
            self.assertEqual("overview", event["event"])
            self.assertEqual("shown", event["outcome"])
            for field in ("session_id", "turn_version"):
                self.assertEqual(turn[field], event[field])
            self.assertNotEqual(turn["request_id"], event["request_id"])

    def test_withdraw_deletes_the_saved_searches(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        self.turn(client, headers)
        session = self.sessions.get(value["token"])
        self.assertEqual(1, len(session.history))
        reply = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(200, reply.status_code)
        self.assertEqual((), session.history)
        self.assertNotIn(
            "resume", client.get("/api/session", headers=headers).json()
        )
        response = client.post(
            "/api/turn",
            headers=headers,
            json={"version": 1, "edit": {"op": "restore", "version": 1}},
        )
        self.assertEqual(
            "earlier_search_unavailable", response.json()["error"]["code"]
        )

    def test_withdraw_fences_inflight_upstream_without_waiting(self):
        upstream = GatedUpstream()
        client = self.start(upstream)
        value, headers = self.session(client)
        replies = []
        thread = threading.Thread(
            target=lambda: replies.append(self.turn(client, headers))
        )
        thread.start()
        self.addCleanup(upstream.release.set)
        self.assertTrue(upstream.started.wait(2))
        try:
            response = client.request(
                "PATCH",
                "/api/session",
                json={"capture": False},
                headers=headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["trace"]["enabled"])
            self.assertEqual(
                response.json()["trace"]["deletion_status"], "complete"
            )
        finally:
            upstream.release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(replies[0].status_code, 200)
        self.assertFalse(replies[0].json()["trace"]["enabled"])
        self.assertEqual(self.sink.events, [])
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.turn(client, headers, version=1)
        self.assertEqual(self.sink.events, [])

    def test_withdraw_and_reset_report_pending_without_claiming_deleted(self):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers)
        self.sink.deletion = "pending"
        response = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(
            response.json()["trace"]["deletion_status"], "pending"
        )
        for body in ({"capture": True}, {"capture": 0}, {}):
            response = client.request(
                "PATCH", "/api/session", json=body, headers=headers
            )
            self.assertEqual(response.status_code, 422)
        response = client.delete("/api/session", headers=headers)
        self.assertEqual(
            response.json()["trace"]["deletion_status"], "pending"
        )
        self.assertEqual(self.sessions.items, {})

    def test_origin_and_token_cannot_be_replaced_by_test_identifier(self):
        client = self.start()
        value, headers = self.session(client)
        for change, status in (
            ({"Origin": "https://evil.example"}, 403),
            (
                {
                    "Authorization": "Bearer "
                    + value["trace"]["shared_search_id"]
                },
                401,
            ),
        ):
            response = client.request(
                "PATCH",
                "/api/session",
                json={"capture": False},
                headers={**headers, **change},
            )
            self.assertEqual(response.status_code, status)
        self.assertTrue(self.sessions.get(value["token"]).capture_enabled)
        self.assertEqual(self.sink.revoked, {})

    def test_development_labels_are_unavailable_source_identities(self):
        class UnboundUpstream(FakeUpstream):
            async def turn(
                self,
                payload,
                client=None,
                network=None,
                session=None,
                **options,
            ):
                result = await super().turn(
                    payload, client, network, session, **options
                )
                result.revision = "development"
                return result

        client = self.start(
            UnboundUpstream(), replace(self.settings, revision="development")
        )
        _, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        event = self.sink.events[0]
        self.assertIsNone(event["identities"]["bff_revision"])
        self.assertIsNone(event["identities"]["backend_revision"])
        self.assertIn("bff_identity", event["unavailable_trace"])
        self.assertIn("backend_identity", event["unavailable_trace"])

    def test_credentials_and_unlisted_fields_never_enter_event(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        headers.update(Cookie="cookie-sentinel", X_Config="config-sentinel")
        self.turn(client, headers)
        raw = json.dumps(self.sink.events)
        for sentinel in (
            value["token"],
            "cookie-sentinel",
            "config-sentinel",
            "/unused-private",
            "/unused",
        ):
            self.assertNotIn(sentinel, raw)
        self.assertNotIn("authorization", raw.lower())
        self.assertNotIn("resource_context", raw)
        self.assertNotIn("rank_fusion_score", raw)

    def public_client(
        self,
        *,
        configured=True,
        limits=PATIENT,
        upstream=None,
        store=None,
        operator=OPERATOR,
        sink=None,
    ):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = Path(temporary.name) / "edge-key"
        key.write_text("d" * 64)
        key.chmod(0o600)
        notice_root = Path(temporary.name)
        store = store or AllowanceStoreFixture()
        root = notice_root / "traces"
        settings = replace(
            SETTINGS,
            trace_root=root if configured else None,
            trace_limits=limits,
            edge_secret_file=key,
            notice_root=notice_root,
            operator=operator,
            session_redis_host=(
                "fixture" if isinstance(store, AllowanceStoreFixture) else None
            ),
        )
        client = ASGITestClient(
            create_app(settings, upstream or self.upstream, store, sink)
        )
        self.addCleanup(client.close)
        return client, root

    def public_policy(self, client):
        access = client.get(
            "/api/access",
            headers={
                **public_headers(),
                "Accept": "application/json; depositar-access=3",
            },
        )
        self.assertEqual(access.status_code, 200)
        return access.json()["trace_policy"]

    def disclosure(self, client):
        """Return what the page says about sharing, without the other logs."""
        value = client.get("/trace-policy.json").json()
        del value["records"]
        return value

    def test_public_allowance_or_setup_failure_still_returns_search(self):
        store = AllowanceStoreFixture()
        client, _ = self.public_client(store=store, sink=self.sink)
        for target, method, error in (
            (
                store,
                "claim_trace_slot",
                SessionError(503, "capture_unavailable"),
            ),
            (self.sink, "reserve", OSError("fixture setup failed")),
        ):
            with (
                self.subTest(method=method),
                patch.object(target, method, side_effect=error),
            ):
                value, headers = self.session(client, headers=public_headers())
                self.assertFalse(value["trace"]["enabled"])
                self.assertEqual(
                    "unavailable", value["trace"]["capture_status"]
                )
                result = self.turn(client, headers)
                self.assertEqual(200, result.status_code, result.text)
                self.assertEqual("ok", result.json()["result"]["status"])
                self.assertEqual(
                    200,
                    client.delete("/api/session", headers=headers).status_code,
                )
        self.assertEqual({}, store.claims)
        self.assertEqual([], self.sink.events)
        self.assertEqual(set(), self.sink.reservations)
        accepted, _ = self.session(client, headers=public_headers())
        self.assertTrue(accepted["trace"]["enabled"])

    def test_consent_stays_when_the_writer_is_unavailable(self):
        client = self.start()
        with patch.object(self.sink, "status", side_effect=OSError):
            value, headers = self.session(client, headers=self.headers)
            trace = value["trace"]
            self.assertTrue(trace["enabled"])
            self.assertEqual("unavailable", trace["capture_status"])
            status = client.get("/api/session", headers=headers).json()
            self.assertEqual(trace, status["trace"])

    def test_public_capture_requires_persistent_allowance_store(self):
        self.assert_public_capture_off("unavailable", store=self.sessions)

    def test_public_capture_requires_an_operator_to_write_to(self):
        self.assert_public_capture_off(
            "deletion_contact_missing", operator=None
        )

    def assert_public_capture_off(self, reason, **options):
        client, root = self.public_client(**options)
        policy = self.public_policy(client)
        self.assertFalse(policy["available"])
        self.assertEqual(reason, policy["unavailable_reason"])
        # The disclosure can be read after losing the visitor identity.
        self.assertEqual(policy, self.disclosure(client))
        value, headers = self.session(client, headers=public_headers())
        self.assertFalse(value["trace"]["enabled"])
        self.assertEqual("unavailable", value["trace"]["capture_status"])
        reply = self.turn(client, headers)
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual([], list(root.glob("*/turn-*.json")))

    def test_restart_ends_a_shared_search_and_says_nothing_of_its_record(self):
        store = AllowanceStoreFixture()
        before, _ = self.public_client(store=store, sink=self.sink)
        value, headers = self.session(before, headers=public_headers())
        self.assertTrue(value["trace"]["enabled"])
        for sharing in (True, False):
            with self.subTest(sharing=sharing):
                after, _ = self.public_client(
                    store=store, sink=self.sink, configured=sharing
                )
                withdrawal = after.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=headers,
                )
                self.assertEqual(410, withdrawal.status_code)
                reset = after.delete("/api/session", headers=headers)
                self.assertEqual(
                    {"status": "cleared", "trace": None}, reset.json()
                )

    def test_rejected_full_capture_pool_does_not_spend_network_allowance(self):
        client, _ = self.public_client(limits=TraceLimits(max_sessions=1))
        first, first_headers = self.session(client, headers=public_headers())
        self.assertTrue(first["trace"]["enabled"])
        second_network = {
            **public_headers(subject=BOB),
            "X-Depositar-Client-Network": "2001:db8:abcd::/48",
        }
        refused, headers = self.session(client, headers=second_network)
        self.assertFalse(refused["trace"]["enabled"])
        self.assertEqual("session_limit", refused["trace"]["capture_status"])
        turn = self.turn(client, headers)
        self.assertEqual(200, turn.status_code, turn.text)
        self.assertEqual(
            200,
            client.delete("/api/session", headers=first_headers).status_code,
        )
        accepted, _ = self.session(client, headers=second_network)
        self.assertTrue(accepted["trace"]["enabled"])

    def test_a_withdrawn_search_stays_until_its_record_is_deleted(self):
        client, _ = self.public_client(sink=self.sink)

        def record(network):
            return self.session(
                client,
                headers={
                    **public_headers(),
                    "X-Depositar-Client-Network": network,
                },
            )

        _, first = record("192.0.2.0/24")
        record("198.51.100.0/24")
        self.sink.deletion = "pending"
        client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=first
        ).raise_for_status()
        for deletion in ("pending", "unavailable"):
            with self.subTest(deletion):
                self.sink.deletion = deletion
                status = client.get("/api/session", headers=first)
                self.assertEqual(200, status.status_code, status.text)
                self.assertEqual(
                    deletion, status.json()["trace"]["deletion_status"]
                )
                refused, _ = record("203.0.113.0/24")
                self.assertEqual(
                    "session_limit", refused["trace"]["capture_status"]
                )
        self.sink.deletion = "complete"
        status = client.get("/api/session", headers=first)
        self.assertEqual("complete", status.json()["trace"]["deletion_status"])
        accepted, _ = record("203.0.113.0/24")
        self.assertTrue(accepted["trace"]["enabled"])
        self.assertEqual(
            410, client.get("/api/session", headers=first).status_code
        )

    def test_full_writer_does_not_spend_network_allowance(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        limits = TraceLimits(max_sessions=1)
        store = AllowanceStoreFixture()
        sink = TraceSink(Path(temporary.name) / "traces", limits)
        client, _ = self.public_client(limits=limits, store=store, sink=sink)
        _, first_headers = self.session(client, headers=public_headers())
        self.assertEqual(200, self.turn(client, first_headers).status_code)
        self._wait_trace_status(
            client, first_headers, "capture_status", "captured"
        )
        client.request(
            "PATCH",
            "/api/session",
            headers=first_headers,
            json={"capture": False},
        ).raise_for_status()
        self._wait_trace_status(
            client, first_headers, "deletion_status", "complete"
        )
        client.delete("/api/session", headers=first_headers).raise_for_status()

        network = "2001:db8:abcd::/48"
        visitor = {
            **public_headers(subject=BOB),
            "X-Depositar-Client-Network": network,
        }
        refused, headers = self.session(client, headers=visitor)
        self.assertFalse(refused["trace"]["enabled"])
        self.assertEqual("session_limit", refused["trace"]["capture_status"])
        self.assertNotIn(network, store.claims)
        self.assertEqual(200, self.turn(client, headers).status_code)

        later = time.monotonic() + limits.ttl_seconds + 1
        with patch(
            "depositarai.trace.worker.time",
            SimpleNamespace(monotonic=lambda: later),
        ):
            sink._reap()
        accepted, headers = self.session(client, headers=visitor)
        self.assertTrue(accepted["trace"]["enabled"])
        self.assertEqual(200, self.turn(client, headers).status_code)
        self._wait_trace_status(client, headers, "capture_status", "captured")

    def test_public_notice_and_trace_require_consent(self):
        client, root = self.public_client()
        missing = client.post(
            "/api/session", headers=public_headers(), json={"capture": True}
        )
        self.assertEqual(422, missing.status_code)
        self.assertEqual(missing.json()["error"]["code"], "invalid_request")
        self.assertEqual(
            self.public_policy(client),
            {
                "available": True,
                # An old page sends this one, and this page the version of
                # its own words, if it is in the list.
                "consent_version": "search-trace-v3",
                "consent_versions": ["search-trace-v3", NOTICE_VERSION],
                "notice_version": "search-trace-v3",
                "notice_versions": ["search-trace-v3", NOTICE_VERSION],
                "retention_days": 7.0,
                "operator": {
                    "name": OPERATOR.name,
                    "email": OPERATOR.email,
                },
                "deletion_contact": OPERATOR.email,
            },
        )
        self.assertEqual(self.public_policy(client), self.disclosure(client))
        _, headers = self.session(
            client, capture=False, headers=public_headers()
        )
        query = "找沿岸潮位觀測資料"
        response = self.turn(client, headers, query=query)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["trace"]["enabled"])
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual(list(root.glob("*/turn-*.json")), [])
        value, headers = self.session(client, headers=public_headers())
        identifier = value["trace"]["shared_search_id"]
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        self.assertNotEqual(identifier, value["token"])
        response = self.turn(client, headers, query="尋找海岸水位資料")
        self.assertEqual(response.status_code, 200, response.text)
        self._wait_trace_status(client, headers, "capture_status", "captured")
        path = root / identifier / "turn-001.json"
        self.assertEqual(list(root.glob("*/turn-*.json")), [path])
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(query, path.read_text())
        response = client.request(
            "PATCH", "/api/session", headers=headers, json={"capture": False}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self._wait_trace_status(client, headers, "deletion_status", "complete")
        self.assertFalse(path.exists())

    def test_public_capture_requires_configured_directory(self):
        self.assert_public_capture_off("unavailable", configured=False)

    def test_public_admission_is_shared_with_a_recorded_session(self):
        found = ConversationHTTPFixture(self, ScoredFixture()).turn()
        upstream = OverviewUpstream(TurnResponse.model_validate(found.json()))
        client, _ = self.public_client(sink=self.sink, upstream=upstream)
        for capture in (False, True):
            value, headers = self.session(
                client, capture=capture, headers=public_headers()
            )
            self.assertEqual(capture, value["trace"]["enabled"])
            self.turn(client, headers).raise_for_status()
            reply = client.post(
                "/api/overview", json={"version": 1}, headers=headers
            )
            self.assertEqual(200, reply.status_code, reply.text)

        first, recorded = upstream.clients
        self.assertEqual(first, recorded)
        self.assertIsNotNone(first)
        network, recorded_network = upstream.networks
        self.assertEqual(network, recorded_network)
        self.assertIsNotNone(network)
        self.assertEqual(
            [(first, network)] * 2,
            [(sent["client"], sent["network"]) for sent in upstream.options],
        )
        first_cache, recorded_cache = upstream.session_keys
        self.assertNotEqual(first_cache, recorded_cache)

    def test_recorded_sessions_stay_out_of_the_allowance_store(self):
        store = AllowanceStoreFixture()
        self.sessions = store
        client = self.start()
        value, headers = self.session(client)
        self.assertNotIn(value["token"], store.items)
        self.turn(client, headers).raise_for_status()
        self.assertEqual(len(self.sink.events), 1)

    def test_public_capture_limit_survives_new_identity_and_session_reset(
        self,
    ):
        starting = time.monotonic()
        store = AllowanceStoreFixture()
        store.clock = lambda: starting
        client, root = self.public_client(store=store)
        value, headers = self.session(client, headers=public_headers())
        self.assertTrue(value["trace"]["enabled"])
        response = client.delete("/api/session", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)

        other_visitor = public_headers(subject=BOB)
        # An old page refuses a reply with a version that it doesn't know.
        value = client.post(
            "/api/session",
            json={"capture": True, "notice_version": "search-trace-v3"},
            headers=other_visitor,
        ).json()
        self.assertEqual("search-trace-v3", value["trace"]["consent_version"])
        self.assertEqual("visitor_limit", value["trace"]["capture_status"])
        value, headers = self.session(client, headers=other_visitor)
        self.assertEqual(
            value["trace"],
            {
                "enabled": False,
                "shared_search_id": None,
                "test_session_id": None,
                "consent_version": NOTICE_VERSION,
                "notice_version": NOTICE_VERSION,
                "retention_days": 7.0,
                "capture_status": "network_limit",
                "deletion_status": "none",
            },
        )
        response = self.turn(client, headers, query="查找潮汐測站資料")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"]["status"], "ok")
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual(list(root.glob("*/turn-*.json")), [])

        other_network = {
            **other_visitor,
            "X-Depositar-Client-Network": "2001:db8:abcd::/48",
        }
        value, _ = self.session(client, headers=other_network)
        self.assertTrue(value["trace"]["enabled"])
        store.clock = lambda: starting + TRACE_VISITOR_WINDOW
        value, _ = self.session(client, headers=other_visitor)
        self.assertTrue(value["trace"]["enabled"])

    def test_public_capture_total_budget_preserves_search_results(self):
        # Leave room for the manifest and its gap, but not the turn payload.
        limits = replace(PATIENT, max_total_bytes=1024)
        upstream = EngineUpstream()
        upstream.roles = {"今年": "include"}
        client, root = self.public_client(limits=limits, upstream=upstream)
        value, headers = self.session(client, headers=public_headers())
        response = self.turn(client, headers, query="找今年的氣象觀測資料")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["search"]["cards"])
        self._wait_trace_status(
            client, headers, "capture_status", "total_limit"
        )
        client.close()
        record = TraceStore(root, limits).export(
            value["trace"]["shared_search_id"]
        )
        self.assertEqual(record["events"], [])
        self.assertEqual(
            record["manifest"]["gaps"], [{"turn": 1, "status": "total_limit"}]
        )
