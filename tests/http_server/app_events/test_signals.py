"""Check authenticated turn signals and interrupted replies."""

import json
import unittest
from unittest.mock import patch

from depositarai.http_server import app_events
from depositarai.http_server.app_events import (
    AppEventSink,
    observe_turn,
)
from depositarai.http_server.request_audit import (
    RequestAudit,
    adopt_authenticated_id,
    correlation_headers,
)

from .fixtures import QUESTION, REQUEST_ID, SESSION_ID


class TurnSignalTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_after_headers_cancels_an_unfinished_reply(self):
        async def app(scope, receive, send):
            del scope
            await send({"type": "http.response.start", "status": 200})
            await receive()
            raise RuntimeError("disconnected")

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {"type": "http", "path": "/turn", "headers": []}
        with self.assertLogs("depositar.abuse", level="INFO") as logged:
            await RequestAudit(app, {}, None)(scope, receive, send)
        self.assertEqual(
            [json.loads(row.getMessage())["event"] for row in logged.records],
            ["cancel", "request"],
        )

    async def test_failure_after_headers_ends_the_body_once(self):
        sent = []

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            del scope, receive
            await send({"type": "http.response.start", "status": 200})
            await send(
                {
                    "type": "http.response.body",
                    "body": b"part",
                    "more_body": True,
                }
            )
            raise RuntimeError("interrupted")

        def failure(scope):
            self.fail("The response already started")

        scope = {"type": "http", "path": "/turn", "headers": []}
        with self.assertLogs("depositar.abuse", "WARNING") as logs:
            await RequestAudit(app, {}, failure)(scope, None, send)
        self.assertEqual(
            "RuntimeError", json.loads(logs.records[0].message)["exception"]
        )
        self.assertNotIn("interrupted", logs.output[0])
        self.assertEqual(
            [message["type"] for message in sent],
            [
                "http.response.start",
                "http.response.body",
                "http.response.body",
            ],
        )
        self.assertEqual(sent[-1], {"type": "http.response.body", "body": b""})

    async def signal(
        self, *, question, unsafe=False, trusted=True, status=200
    ):
        async def app(scope, receive, send):
            del receive
            if trusted:
                adopt_authenticated_id(scope)
            with observe_turn(
                AppEventSink("bff"), REQUEST_ID, question, require_session=True
            ) as turn:
                turn.session_id = SESSION_ID
                turn.http_status = 200
                turn.status = "rejected" if unsafe else "ok"
                turn.reason = "unsafe" if unsafe else "none"
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [],
                }
            )

        messages = []

        async def send(message):
            messages.append(message)

        headers = [
            (b"x-request-id", REQUEST_ID.encode()),
            (b"x-depositar-observe-turn", b"1"),
        ]
        scope = {"type": "http", "path": "/turn", "headers": headers}
        await RequestAudit(app, {}, None)(scope, None, send)
        self.assertEqual(correlation_headers(), {})
        return dict(messages[0]["headers"]).get(b"x-depositar-turn-signal")

    async def test_authenticated_signal_contains_only_equality_or_outcome(
        self,
    ):
        digest = await self.signal(question="Synthetic  Question")
        self.assertRegex(digest, rb"^[a-f0-9]{32}$")
        self.assertEqual(
            digest, await self.signal(question="synthetic question")
        )
        self.assertNotEqual(
            digest, await self.signal(question="another question")
        )
        self.assertEqual(
            await self.signal(question="synthetic question", unsafe=True),
            b"unsafe",
        )
        self.assertIsNone(
            await self.signal(question="synthetic", trusted=False)
        )
        self.assertIsNone(await self.signal(question="synthetic", status=503))


class AppEventTests(unittest.TestCase):
    def test_failed_http_response_sends_no_signal(self):
        with (
            patch.object(app_events, "mark_turn_signal") as signal,
            observe_turn(
                None,
                REQUEST_ID,
                QUESTION,
                session_id=SESSION_ID,
                require_session=True,
            ) as event,
        ):
            event.http_status = 503
        signal.assert_not_called()

    def test_an_off_topic_refusal_is_not_an_unsafe_turn(self):
        with (
            patch.object(app_events, "mark_turn_signal") as signal,
            observe_turn(
                None,
                REQUEST_ID,
                QUESTION,
                session_id=SESSION_ID,
                require_session=True,
            ) as event,
        ):
            event.status = "rejected"
            event.reason = "off_topic"
            event.http_status = 200
        signal.assert_called_once_with(QUESTION, unsafe=False)
