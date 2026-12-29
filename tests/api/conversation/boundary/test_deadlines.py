"""Check the time that the website gives a turn and a summary."""

from unittest.mock import patch

from depositarai.api.conversation.overview.reply import OverviewEngine
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.middleware import BoundaryMiddleware
from depositarai.http_server.app_events import AppEventSink
from tests.api.conversation.fixtures.boundary import ASGICase
from tests.support.dataset_fixtures import IDS


class ConversationASGITests(ASGICase):
    async def test_expired_body_budget_stops_dispatch(self):
        now = 100.0

        async def receive():
            nonlocal now
            now += 1
            return {"type": "http.request", "body": self.body}

        async def downstream(scope, receive, send):
            self.fail("Dispatched after expiry")

        events = AppEventSink("api")
        self.app = BoundaryMiddleware(
            downstream,
            self.settings.key_file,
            routes={"/v1/turn": "turn"},
            events=events,
        )
        scope = self.scope()
        scope["headers"].append((b"x-depositar-remaining-ms", b"50"))
        with patch("time.monotonic", side_effect=lambda: now):
            result = await self.exchange(scope, receive)
        self.assertEqual(503, self.response(result)[0])
        _, refused = events.queue.get_nowait()
        self.assertEqual("turn_deadline", refused.fields(False)["reason"])

    async def test_summary_worker_gets_only_the_remaining_milliseconds(self):
        async def downstream(scope, receive, send):
            engine = OverviewEngine(self.settings, self.backend)
            request = OverviewRequest(
                query="氣候",
                catalog_manifest_sha256="b" * 64,
                dataset_ids=IDS[:2],
            )
            await engine.overview(request, "test")
            await send(
                {"type": "http.response.start", "status": 200, "headers": []}
            )
            await send({"type": "http.response.body", "body": b"{}"})

        self.app = BoundaryMiddleware(
            downstream,
            self.settings.key_file,
            routes={"/v1/overview": "overview"},
        )
        scope = self.scope(path="/v1/overview")
        scope["headers"].append((b"x-depositar-remaining-ms", b"1750"))

        async def receive():
            return {"type": "http.request", "body": self.body}

        with patch("time.monotonic", return_value=100.0):
            await self.exchange(scope, receive)
        self.assertEqual(1.75, self.backend.calls[-1][2])

    async def test_turn_budget_is_private_and_bounded(self):
        async def downstream(scope, receive, send):
            await send(
                {"type": "http.response.start", "status": 200, "headers": []}
            )
            await send({"type": "http.response.body", "body": b"{}"})

        self.app = BoundaryMiddleware(
            downstream, self.settings.key_file, routes={"/v1/turn": "turn"}
        )
        header = "X-Depositar-Remaining-Ms"
        for value, status in (
            ("-1", 400),
            ("1.2", 400),
            ("1" * 5000, 400),
            ("0", 503),
            ("999999", 200),
        ):

            async def receive():
                return {"type": "http.request", "body": self.body}

            scope = self.scope()
            scope["headers"].append((header.lower().encode(), value.encode()))
            unauthorized = self.scope(headers=scope["headers"][1:])
            result = self.response(await self.exchange(unauthorized, receive))
            self.assertEqual(401, result[0])
            result = self.response(await self.exchange(scope, receive))
            self.assertEqual(status, result[0])
