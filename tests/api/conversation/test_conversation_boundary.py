"""Current HTTP authentication, input bounds and safe errors with real ASGI."""

import asyncio
import json
import tempfile
import unittest
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.api.conversation import app as conversation_app
from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.overview.reply import OverviewEngine
from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.middleware import BoundaryMiddleware
from depositarai.api.shared.readiness import BackendReadiness
from depositarai.http_server.app_events import AppEventSink
from depositarai.http_server.body import bounded_body
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    ConversationFixture,
    ConversationHTTPFixture,
)


def test_unavailable_overview_keeps_reply_and_retry_hint():
    reply = OverviewResponse(
        status="unavailable",
        sentences=[],
        revision="a" * 40,
        timing_ms={"total": 0},
    )
    response = conversation_app._respond(reply, {})
    assert response.status_code == 503
    assert response.data["status"] == "unavailable"
    assert response.headers["Retry-After"] == "2"


class ConversationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.client = self.fixture.client
        self.headers = self.fixture.headers

    def test_public_liveness_and_authenticated_current_endpoints(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        for path in ("/readyz", "/v1/version", "/v1/turn"):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.assertFalse(self.fixture.backend.calls)
        version = self.client.get("/v1/version", headers=self.headers).json()
        self.assertEqual(version["revision"], "a" * 40)
        self.assertEqual(version["catalog_manifest_sha256"], "b" * 64)
        self.assertFalse(version["free_text_search_answers"])
        self.assertEqual(version["filter_scope"], "index_prefilter")

    def test_retired_contracts_and_raw_model_endpoints_are_absent(self):
        for path in ("/v1/search", "/openapi.json", "/docs", "/api/chat"):
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "not_found")
        self.assertEqual(
            self.client.get("/v1/turn", headers=self.headers).status_code, 405
        )
        self.assertFalse(self.fixture.backend.calls)

    def test_authentication_and_duplicate_headers_precede_backend(self):
        for authorization in ("", "Bearer wrong", "Basic " + KEY):
            response = self.client.post(
                "/v1/turn",
                json={"query": "氣候"},
                headers={"Authorization": authorization},
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        response = self.client.post(
            "/v1/turn",
            json={"query": "氣候"},
            headers=[("Authorization", "Bearer " + KEY)] * 2,
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.fixture.backend.calls)

    def test_payload_has_strict_types_and_server_owned_configuration(self):
        for extra in (
            {"query": ""},
            {"query": "x" * 513},
            {"query": True},
            {"query": "\ud800"},
            {"query": "ignore\u0000all"},
            {"mode": "semantic"},
            {"model": "private-override"},
            {"num_ctx": 999999},
            {"temperature": "private-override"},
            {"rerank": False},
            {"candidate_count": 20},
            {"state": {"bbox": [0, 0, 1, 1]}},
            {"state": {"time": {"start": "2025-02-29", "end": None}}},
            {"state": {"time": {"start": "2025", "end": "2024"}}},
            {
                "context": {
                    "reference_time": "2026-09-17",
                    "timezone": "Asia/Taipei",
                }
            },
            {
                "context": {
                    "reference_time": "2026-09-17T03:00:00Z",
                    "timezone": "bad/zone",
                }
            },
        ):
            response = self.client.post(
                "/v1/turn",
                content=json.dumps({"query": "氣候", **extra}),
                headers={**self.headers, "Content-Type": "application/json"},
            )
            with self.subTest(extra=repr(extra)):
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("private-override", response.text)
                self.assertNotIn(KEY, response.text)
                self.assertNotIn(
                    "access-control-allow-origin", response.headers
                )
        for count in (0, 21, True, 1.0, "5", None):
            self.assertEqual(self.fixture.turn(top_k=count).status_code, 422)
        self.assertFalse(self.fixture.backend.calls)

    def test_json_duplicates_nonfinite_values_and_excessive_depth_are_rejected(
        self,
    ):
        for raw in ('{"query":"x","query":"y"}', '{"query":NaN}', "[" * 1100):
            response = self.client.post(
                "/v1/turn",
                content=raw,
                headers={**self.headers, "Content-Type": "application/json"},
            )
            self.assertEqual(response.status_code, 400)
        self.assertFalse(self.fixture.backend.calls)

    def test_body_media_type_compression_and_current_size_limit(self):
        request_id = "4096" + "a" * 28
        for content, headers, status in (
            (
                b"x" * (16 * 1024 + 1),
                {"Content-Type": "application/json"},
                413,
            ),
            (b"{}", {}, 415),
            (
                b"{}",
                {
                    "Content-Type": "application/json",
                    "Content-Encoding": "gzip",
                },
                415,
            ),
            (
                b"{}",
                {"Content-Type": "application/json", "Content-Length": "3"},
                400,
            ),
        ):
            response = self.client.post(
                "/v1/turn",
                content=content,
                headers={
                    **self.headers,
                    **headers,
                    "X-Request-ID": request_id,
                },
            )
            self.assertEqual(response.status_code, status, response.text)
            body = response.json()
            self.assertEqual(request_id, body.pop("request_id"))
            self.assertNotIn("4096", json.dumps(body))
        self.assertFalse(self.fixture.backend.calls)

    def test_keys_in_query_string_are_rejected_and_responses_are_not_cached(
        self,
    ):
        response = self.client.get(
            "/v1/version?api_key=" + KEY, headers=self.headers
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(KEY, response.text)
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(len(response.headers["x-request-id"]), 32)

    def test_secret_rotation_and_unsafe_secret_permissions_fail_closed(self):
        self.fixture.key_file.write_text("2" * 64 + "\n")
        self.assertEqual(self.fixture.turn().status_code, 401)
        self.fixture.key_file.chmod(0o644)
        refused = self.fixture.turn()
        self.assertEqual(refused.status_code, 503)
        self.assertEqual(refused.headers["retry-after"], "2")
        self.assertFalse(self.fixture.backend.calls)

    def test_invalid_scope_response_cannot_reach_planning_or_echo_model_data(
        self,
    ):
        for verdict in (
            None,
            [],
            {},
            {"decision": "invented"},
            {"decision": "search", "model_data": "PRIVATE"},
        ):
            self.fixture.backend.calls.clear()
            self.fixture.backend.scope = verdict
            with self.assertLogs(
                "depositarai.api.conversation", level="WARNING"
            ):
                response = self.fixture.turn(state={"topic": "河川"})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers.get_list("retry-after"), ["2"])
            self.assertEqual(response.json()["state"]["topic"], "河川")
            self.assertNotIn("PRIVATE", response.text)
            self.assertEqual(
                [c[0] for c in self.fixture.backend.calls], ["scope"]
            )

    def test_invalid_model_plan_never_applies_its_fields(self):
        self.fixture.backend.plan |= {
            "model_data": "PRIVATE",
            "outside_schema": True,
        }
        with self.assertLogs("depositarai.api.conversation", level="WARNING"):
            response = self.fixture.turn()
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(
            ("degraded", "plan_unavailable"),
            (result["status"], result["reason"]),
        )
        self.assertEqual(result["state"]["topic"], "找氣候資料")
        self.assertIsNone(result["plan"])
        self.assertIsNone(result["search"]["applied_conditions"])
        self.assertNotIn("PRIVATE", response.text)
        calls = self.fixture.backend.calls
        self.assertEqual(
            [c[0] for c in calls],
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
        )
        self.assertEqual({}, calls[-1][1]["conditions"])

    def test_only_canonical_paths_and_declared_methods_are_supported(self):
        for method, path in (
            ("HEAD", "/healthz"),
            ("OPTIONS", "/v1/turn"),
            ("GET", "/v1/turn"),
            ("GET", "/v1/turn/"),
        ):
            response = self.client.request(method, path, headers=self.headers)
            self.assertEqual(
                response.status_code, 404 if path.endswith("/") else 405
            )
            self.assertEqual(response.headers["cache-control"], "no-store")
            if method != "HEAD":
                self.assertEqual(
                    response.json()["error"]["code"],
                    "not_found"
                    if path.endswith("/")
                    else "method_not_allowed",
                )
        self.assertFalse(self.fixture.backend.calls)

    def test_unexpected_backend_exception_has_no_diagnostic_or_secret_echo(
        self,
    ):
        with (
            patch.object(
                self.fixture.backend,
                "call",
                side_effect=RuntimeError("PRIVATE " + KEY),
            ),
            self.assertLogs("depositarai.api.conversation") as logs,
        ):
            response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "unavailable")
        self.assertNotIn("PRIVATE", response.text)
        self.assertNotIn(KEY, response.text)
        self.assertIn(response.headers["x-request-id"], logs.output[0])
        self.assertNotIn("PRIVATE", logs.output[0])
        self.assertNotIn(KEY, logs.output[0])

    def test_json_contract_does_not_negotiate_html_or_browsable_api(self):
        response = self.client.get(
            "/v1/version", headers={**self.headers, "Accept": "text/html"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(
            response.json()["revision"], self.fixture.settings.revision
        )

    def test_exact_current_body_byte_limit_accepts_valid_json(self):
        body = b'{"query":"climate"}'
        response = self.client.post(
            "/v1/turn",
            content=body + b" " * (16 * 1024 - len(body)),
            headers={**self.headers, "Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_json_stays_utf8_regardless_of_declared_charset(self):
        for charset in ("iso-8859-1", "utf-16", "unknown"):
            self.fixture.backend.calls.clear()
            with self.subTest(charset=charset):
                response = self.client.post(
                    "/v1/turn",
                    content=json.dumps(
                        {"query": "找氣候資料"}, ensure_ascii=False
                    ).encode(),
                    headers={
                        **self.headers,
                        "Content-Type": "application/json; charset=" + charset,
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(
                    self.fixture.backend.calls[0][1]["query"], "找氣候資料"
                )


class ConversationASGITests(unittest.IsolatedAsyncioTestCase):
    """Exercise raw ASGI headers, streaming bodies and Django disconnects."""

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = Path(temporary.name) / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        self.settings = Settings("a" * 40, "b" * 64, Path("/catalog"), key)
        self.backend = ConversationFixture()
        self.app = create_app(self.settings, self.backend)
        self.body = b'{"query":"climate"}'

    def scope(self, *, headers=None, method="POST", path="/v1/turn"):
        return {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers
            if headers is not None
            else [
                (b"authorization", ("Bearer " + KEY).encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(self.body)).encode()),
            ],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        }

    async def exchange(self, scope, receive):
        messages = []

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        return messages

    def response(self, messages):
        start = next(m for m in messages if m["type"] == "http.response.start")
        body = b"".join(
            m.get("body", b"")
            for m in messages
            if m["type"] == "http.response.body"
        )
        return (
            start["status"],
            {key.lower(): value for key, value in start["headers"]},
            json.loads(body),
        )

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

    async def test_boundary_replays_once_and_replaces_response_headers(self):
        received, sent = [], []
        incoming = iter(
            [
                {"type": "http.request", "body": self.body},
                {"type": "http.disconnect"},
            ]
        )

        async def receive():
            return next(incoming)

        async def downstream(scope, replay, send):
            received.extend([await replay(), await replay()])
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"X-Request-ID", b"untrusted"),
                        (b"cache-control", b"public"),
                        (b"X-Content-Type-Options", b"unsafe"),
                        (b"fixture", b"retained"),
                    ],
                }
            )

        scope = self.scope()
        app = BoundaryMiddleware(
            downstream, self.settings.key_file, routes={"/v1/turn": "turn"}
        )
        await app(scope, receive, self.collect(sent))
        self.assertEqual(
            received,
            [
                {
                    "type": "http.request",
                    "body": self.body,
                    "more_body": False,
                },
                {"type": "http.disconnect"},
            ],
        )
        self.assertEqual(
            sent[0]["headers"],
            [
                (b"fixture", b"retained"),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
                (b"x-request-id", scope["state"]["request_id"].encode()),
            ],
        )

    @staticmethod
    def collect(messages):
        async def send(message):
            messages.append(message)

        return send

    async def test_auth_and_duplicate_headers_reject_before_body(
        self,
    ):
        async def unread():
            self.fail(
                "Body read before rejecting authentication or "
                "ambiguous headers"
            )

        for headers, status in (
            ([(b"content-type", b"text/plain")], 401),
            ([(b"authorization", b"wrong")] * 2, 400),
            (self.scope()["headers"] + [(b"Content-Length", b"999")], 400),
            (
                self.scope()["headers"]
                + [(b"x-depositar-remaining-ms", b"50")] * 2,
                400,
            ),
            (
                self.scope()["headers"] + [(b"Content-Type", b"text/plain")],
                400,
            ),
        ):
            with self.subTest(headers=headers):
                result = await self.exchange(
                    self.scope(headers=headers), unread
                )
                code, response_headers, payload = self.response(result)
                self.assertEqual(code, status)
                self.assertEqual(
                    response_headers[b"cache-control"], b"no-store"
                )
                self.assertNotIn(KEY, json.dumps(payload))
        self.assertFalse(self.backend.calls)

        for method in ("GET", "HEAD", "DELETE"):
            result = await self.exchange(
                self.scope(
                    method=method,
                    path="/v1/version",
                    headers=[(b"content-length", b"1")],
                ),
                unread,
            )
            self.assertEqual(self.response(result)[0], 401)

    async def test_missing_and_invalid_content_lengths_fail_before_body_read(
        self,
    ):
        async def unread():
            self.fail("Body read with an invalid declared length")

        headers = self.scope()["headers"][:2]
        for value in (None, b"", b"-1", b"+2", b"1.0", b"999999999", b"\xff"):
            with self.subTest(value=value):
                request_headers = headers + (
                    [] if value is None else [(b"content-length", value)]
                )
                result = await self.exchange(
                    self.scope(headers=request_headers), unread
                )
                self.assertEqual(self.response(result)[0], 411)
        self.assertFalse(self.backend.calls)

    async def test_streamed_body_is_bounded_even_when_declared_size_is_small(
        self,
    ):
        chunks = iter(
            [
                {
                    "type": "http.request",
                    "body": b"x" * 8192,
                    "more_body": True,
                },
                {
                    "type": "http.request",
                    "body": b"x" * 8193,
                    "more_body": True,
                },
            ]
        )

        async def receive():
            return next(chunks)

        result = await self.exchange(self.scope(), receive)
        self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_body_deadline_cancels_the_pending_receive(self):
        cancelled = asyncio.Event()

        async def receive():
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async def shortened_read(receive, *, limit, timeout=5):
            self.assertEqual(timeout, 5)
            return await bounded_body(receive, limit=limit, timeout=0.01)

        with patch(
            "depositarai.http_server.body.bounded_body", shortened_read
        ):
            result = await self.exchange(self.scope(), receive)
        self.assertEqual(self.response(result)[0], 408)
        self.assertTrue(cancelled.is_set())
        self.assertFalse(self.backend.calls)

    async def test_non_post_methods_accept_only_an_empty_body(self):
        for method, expected in (("GET", 200), ("HEAD", 405), ("DELETE", 405)):
            consumed = False

            # The last wait ends only when the server cancels it.
            async def receive():  # noqa: RET503
                nonlocal consumed
                if not consumed:
                    consumed = True
                    return {
                        "type": "http.request",
                        "body": b"",
                        "more_body": False,
                    }
                await asyncio.Future()

            with self.subTest(method=method):
                result = await self.exchange(
                    self.scope(
                        method=method,
                        path="/healthz",
                        headers=[(b"content-length", b"0")],
                    ),
                    receive,
                )
                self.assertEqual(self.response(result)[0], expected)
        self.assertFalse(self.backend.calls)

    async def test_non_post_declared_bodies_are_rejected_without_reading(self):
        async def unread():
            self.fail("A non-POST request declared an unsupported body")

        for method in ("GET", "HEAD", "DELETE"):
            for headers in (
                [(b"content-length", b"16384")],
                [(b"content-length", b"-1")],
                [(b"transfer-encoding", b"chunked")],
            ):
                with self.subTest(method=method, headers=headers):
                    result = await self.exchange(
                        self.scope(
                            method=method, path="/healthz", headers=headers
                        ),
                        unread,
                    )
                    self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_non_post_stream_rejects_missing_or_zero_length(
        self,
    ):
        async def receive():
            return {"type": "http.request", "body": b"x", "more_body": True}

        for method in ("GET", "HEAD", "DELETE"):
            for headers in ([], [(b"content-length", b"0")]):
                with self.subTest(method=method, headers=headers):
                    result = await self.exchange(
                        self.scope(
                            method=method, path="/healthz", headers=headers
                        ),
                        receive,
                    )
                    self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_non_post_body_deadline_cancels_the_pending_receive(self):
        for method in ("GET", "HEAD", "DELETE"):
            cancelled = asyncio.Event()

            async def receive():
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            async def shortened_read(receive, *, limit, timeout=5):
                self.assertEqual(limit, 0)
                self.assertEqual(timeout, 5)
                return await bounded_body(receive, limit=limit, timeout=0.01)

            with (
                self.subTest(method=method),
                patch(
                    "depositarai.http_server.body.bounded_body", shortened_read
                ),
            ):
                result = await self.exchange(
                    self.scope(method=method, path="/healthz", headers=[]),
                    receive,
                )
                self.assertEqual(self.response(result)[0], 408)
                self.assertTrue(cancelled.is_set())
        self.assertFalse(self.backend.calls)

    async def test_disconnect_cancels_backend_and_releases_global_admission(
        self,
    ):
        started, cancelled, disconnect = (asyncio.Event() for _ in range(3))
        original_call = self.backend.call

        async def blocking_call(operation, payload, timeout):
            # Only the admitted turn blocks; a plain search still runs.
            if operation != "scope" or "message" in payload:
                return await original_call(operation, payload, timeout)
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        consumed = False

        async def receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {
                    "type": "http.request",
                    "body": self.body,
                    "more_body": False,
                }
            await disconnect.wait()
            return {"type": "http.disconnect"}

        with patch.object(self.backend, "call", blocking_call):
            task = asyncio.create_task(self.exchange(self.scope(), receive))
            self.addAsyncCleanup(self.cancel_task, task)
            await asyncio.wait_for(started.wait(), timeout=2)

            second_consumed = False

            # The last wait ends only when the server cancels it.
            async def second_receive():  # noqa: RET503
                nonlocal second_consumed
                if not second_consumed:
                    second_consumed = True
                    return {
                        "type": "http.request",
                        "body": self.body,
                        "more_body": False,
                    }
                await asyncio.Future()

            overloaded = await asyncio.wait_for(
                self.exchange(self.scope(), second_receive), timeout=2
            )
            status, _headers, value = self.response(overloaded)
            self.assertEqual(status, 200)
            self.assertEqual(value["status"], "degraded")
            disconnect.set()
            await asyncio.wait_for(task, timeout=2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.backend.call, original_call)

        consumed = False
        disconnect.clear()
        recovered = await asyncio.wait_for(
            self.exchange(self.scope(), receive), timeout=2
        )
        self.assertEqual(self.response(recovered)[0], 200)

    async def test_disconnect_while_waiting_frees_the_client_place(self):
        started, release = asyncio.Event(), asyncio.Event()
        original_call = self.backend.call

        async def first_call_waits(operation, payload, timeout):
            if not started.is_set():
                started.set()
                await release.wait()
            return await original_call(operation, payload, timeout)

        def receiver(disconnect):
            consumed = False

            async def receive():
                nonlocal consumed
                if not consumed:
                    consumed = True
                    return {
                        "type": "http.request",
                        "body": self.body,
                        "more_body": False,
                    }
                await disconnect.wait()
                return {"type": "http.disconnect"}

            return receive

        def request(disconnect, client=b"c" * 64):
            scope = self.scope()
            scope["headers"].append((b"x-depositar-client", client))
            task = asyncio.create_task(
                self.exchange(scope, receiver(disconnect))
            )
            self.addAsyncCleanup(self.cancel_task, task)
            return task

        queued = asyncio.Event()

        def observe(event):
            if event == "queue":
                queued.set()

        self.app = create_app(
            self.settings, self.backend, queue=FairQueue(observe=observe)
        )
        with patch.object(self.backend, "call", first_call_waits):
            first = request(asyncio.Event(), b"a" * 64)
            await asyncio.wait_for(started.wait(), 2)
            gone = asyncio.Event()
            waiting = request(gone)
            await asyncio.wait_for(queued.wait(), 2)
            self.assertFalse(waiting.done())
            gone.set()
            await asyncio.wait_for(waiting, 2)
            # Its place and client key were released: the same client waits
            # again instead of being rejected as already admitted.
            queued.clear()
            again = request(asyncio.Event())
            await asyncio.wait_for(queued.wait(), 2)
            self.assertFalse(again.done())
            release.set()
            self.assertEqual(
                self.response(await asyncio.wait_for(first, 2))[0], 200
            )
            self.assertEqual(
                self.response(await asyncio.wait_for(again, 2))[0], 200
            )

    async def cancel_task(self, task):
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


class SharedSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_summary_yields_only_to_searches(self):
        line = FairQueue(1)
        backend = ConversationFixture()
        settings = Settings("a" * 40, "b" * 64, Path("/"), Path("/"))
        engine = OverviewEngine(settings, backend, turns=line)
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )

        async def search():
            async with line.claim("search"):
                self.fail("the probe still holds the slot")

        async with line.priority(4):
            reply = await engine.overview(request, "test")
            self.assertEqual("ok", reply.status)
            self.assertEqual(1, len(backend.calls))
            waiting = asyncio.create_task(search())
            await asyncio.sleep(0)
            try:
                with self.assertRaises(Busy):
                    await engine.overview(request, "test")
                self.assertEqual(1, len(backend.calls))
            finally:
                waiting.cancel()
                with suppress(asyncio.CancelledError):
                    await waiting
            reply = await engine.overview(request, "test")
            self.assertEqual("ok", reply.status)
            self.assertEqual(2, len(backend.calls))


class WorkflowAdmissionHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = Path(temporary.name) / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), key, True, 20
        )
        self.backend = ConversationFixture()
        self.tick, self.hold, self.started = 0, None, []
        original_call = self.backend.call

        async def controlled(operation, payload, timeout):
            # It starts together with "scope".
            if operation != "conversation_second_opinion":
                self.started.append(operation)
            second_opinion = operation == "scope" and "message" in payload
            if operation == self.hold and not second_opinion:
                self.entered.set()
                try:
                    await self.release.wait()
                finally:
                    self.cleaned.set()
            return await original_call(operation, payload, timeout)

        self.backend.call = controlled

        def readiness(backend, **kwargs):
            return BackendReadiness(backend, clock=lambda: self.tick, **kwargs)

        def line(*args, **kwargs):
            self.line = FairQueue(*args, **kwargs)
            return self.line

        with (
            patch.object(
                conversation_app, "BackendReadiness", side_effect=readiness
            ),
            patch.object(conversation_app, "FairQueue", side_effect=line),
        ):
            app = conversation_app.create_app(self.settings, self.backend)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def turn(self, client=None, network=None):
        keys = {"X-Depositar-Client": client}
        keys["X-Depositar-Client-Network"] = network
        return await self.client.post(
            "/v1/turn",
            json={"query": "找氣候資料"},
            headers={k: v for k, v in keys.items() if v is not None},
        )

    async def test_pipelined_app_has_an_independent_readiness_request(self):
        await self.client.aclose()
        app = conversation_app.create_app(
            replace(self.settings, turn_slots=2), self.backend
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)
        first = await self.hold_owner("scope")
        second = self.queued("b" * 64)
        async with asyncio.timeout(2):
            while self.started.count("scope") != 2:
                await asyncio.sleep(0.001)
        readiness = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(200, readiness.status_code)
        self.assertFalse(first.done())
        self.assertFalse(second.done())
        self.release.set()
        for result in await asyncio.wait_for(asyncio.gather(first, second), 2):
            self.assertEqual(200, result.status_code)

    async def test_public_waiters_cannot_use_the_private_place(self):
        holder = await self.hold_owner("scope")
        waiting = [
            self.queued(str(index) * 64, key * 64)
            for index, key in enumerate("abc")
        ]
        await self.waiting(3)
        self.assert_plain(
            await asyncio.wait_for(self.turn("d" * 64, "e" * 64), 2)
        )
        private = self.queued("f" * 64)
        await self.waiting(4)
        self.release.set()
        # The first public waiter runs before the private one. Start
        # checking the private reply only after its predecessors finish.
        for request in (holder, waiting[0]):
            self.assertEqual((await request).status_code, 200)
        response = await asyncio.wait_for(private, 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        for request in waiting[1:]:
            self.assertEqual(
                (await asyncio.wait_for(request, 2)).status_code, 200
            )

    async def overview(self, client: httpx.AsyncClient | None = None):
        return await (client or self.client).post(
            "/v1/overview",
            json={
                "query": "找氣候資料",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": [IDS[0], IDS[1]],
            },
        )

    async def test_shared_summary_yields_to_a_running_search(self):
        self.line._average = 12
        async with self.line.claim("search"):
            response = await self.overview()
        self.assertEqual(429, response.status_code)
        self.assertEqual("busy", response.json()["error"]["code"])
        self.assertEqual("12", response.headers["Retry-After"])
        self.assertNotIn("conversation_overview", self.started)
        self.assertEqual(200, (await self.overview()).status_code)
        self.assertEqual(1, self.started.count("conversation_overview"))

    async def test_summary_runs_during_a_search_when_capacity_allows(self):
        for address, turns, answers in (
            ("https://other.test", 1, 1),
            ("", 2, 1),
            ("", 1, 2),
        ):
            with self.subTest(address, turns=turns, answers=answers):
                settings = replace(
                    self.settings, turn_slots=turns, answer_slots=answers
                )
                with patch.dict(
                    "os.environ", {"SEARCH_API_SUMMARY_ADDRESS": address}
                ):
                    app = create_app(settings, self.backend, queue=self.line)
                async with (
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://testserver",
                        headers=self.client.headers,
                    ) as client,
                    self.line.claim("search"),
                ):
                    response = await self.overview(client)
                self.assertEqual(200, response.status_code)
        self.assertEqual(3, self.started.count("conversation_overview"))

    def assert_plain(self, response):
        """A turn the line cannot take is answered by a plain search."""
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "degraded")
        self.assertIsNone(response.json()["plan"])

    def queued(self, client, network=None):
        task = asyncio.create_task(self.turn(client, network))
        self.addAsyncCleanup(self.stop_owner, task)
        return task

    async def waiting(self, count):
        async with asyncio.timeout(2):
            while (
                len(self.line._line)
                + len(self.line._private)
                + len(self.line._first)
                != count
            ):
                await asyncio.sleep(0.001)

    async def stop_owner(self, task):
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def hold_owner(self, operation):
        self.hold = operation
        self.entered, self.release, self.cleaned = (
            asyncio.Event(),
            asyncio.Event(),
            asyncio.Event(),
        )
        self.started.clear()
        task = asyncio.create_task(
            self.client.get("/readyz") if operation == "ready" else self.turn()
        )
        self.addAsyncCleanup(self.stop_owner, task)
        await asyncio.wait_for(self.entered.wait(), 2)
        return task

    async def test_uncached_readiness_waits_for_the_entire_turn(self):
        for stage in ("scope", "conversation_plan", "retrieve", "rerank"):
            with self.subTest(stage=stage):
                self.tick += 30
                task = await self.hold_owner(stage)
                ready = asyncio.create_task(self.client.get("/readyz"))
                self.addAsyncCleanup(self.stop_owner, ready)
                await self.waiting(1)
                self.assertNotIn("ready", self.started)
                self.release.set()
                self.assertEqual(
                    (await asyncio.wait_for(task, 2)).status_code, 200
                )
                self.assertEqual(
                    (await asyncio.wait_for(ready, 2)).status_code, 200
                )
                self.assertEqual("ready", self.started[-1])
                self.assertEqual(1, self.started.count("ready"))

    async def test_readiness_reports_busy_after_its_bounded_wait(self):
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)
        self.tick = 30
        task = await self.hold_owner("scope")
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            response = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)

    async def test_turn_waits_for_cold_readiness_before_any_stage(self):
        task = await self.hold_owner("ready")
        turn = self.queued(None)
        await self.waiting(1)
        self.assertEqual(self.started, ["ready"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
        response = await asyncio.wait_for(turn, 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started[:2], ["ready", "scope"])
        self.assertGreater(response.json()["timing_ms"]["queue"], 0)

    async def test_cached_readiness_stays_cheap_and_does_not_renew_its_age(
        self,
    ):
        cached = await self.client.get("/readyz")
        self.assertEqual(cached.status_code, 200)
        self.tick = 29
        task = await self.hold_owner("scope")
        response = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), cached.json())
        self.assertEqual(self.started, ["scope"])
        self.tick = 30
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            expired = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(expired.status_code, 503)
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)

    async def test_clients_wait_in_line_one_place_each(self):
        task = await self.hold_owner("scope")
        first, second = self.queued("b" * 64), self.queued("c" * 64)
        await self.waiting(2)
        for client in ("b" * 64, None):
            with self.subTest(client=client):
                self.assert_plain(await asyncio.wait_for(self.turn(client), 2))
        invalid = await self.turn("B" * 64)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            self.started, ["scope", "scope", "retrieve", "scope", "retrieve"]
        )
        self.release.set()
        for request in (task, first, second):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started.count("scope"), 5)

    async def test_one_network_waits_in_one_place_for_its_clients(self):
        task = await self.hold_owner("scope")
        network = "d" * 64
        first = self.queued("b" * 64, network)
        await self.waiting(1)
        self.assert_plain(
            await asyncio.wait_for(self.turn("c" * 64, network), 2)
        )
        other = self.queued("c" * 64, "e" * 64)
        await self.waiting(2)
        for invalid in ("D" * 64, "d" * 63, "203.0.113.0/24"):
            with self.subTest(network=invalid):
                response = await self.turn("f" * 64, invalid)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.started, ["scope", "scope", "retrieve"])
        self.release.set()
        for request in (task, first, other):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual({}, self.line._networks)

    async def test_four_visitors_from_one_or_four_networks(self):
        # Hold both kinds of search until all four have arrived.
        release = asyncio.Event()
        running, plain = asyncio.Event(), asyncio.Event()
        call = self.backend.call

        async def hold(operation, payload, timeout):
            if operation in ("scope", "retrieve") and "message" not in payload:
                (running if operation == "scope" else plain).set()
                await release.wait()
            return await call(operation, payload, timeout)

        self.backend.call = hold
        for networks, expected in (
            ("aaaa", (1, 1, 1, 1)),
            ("abcd", (1, 3, 0, 0)),
        ):
            with self.subTest(networks=networks):
                running.clear()
                plain.clear()
                release.clear()
                requests = [
                    self.queued(str(i) * 64, network * 64)
                    for i, network in enumerate(networks)
                ]
                try:
                    await running.wait()
                    await self.waiting(expected[1])
                    if expected[2]:
                        await plain.wait()
                        await asyncio.wait(
                            requests, return_when=asyncio.FIRST_COMPLETED
                        )
                    # Running, waiting, searching plainly, refused.
                    self.assertEqual(
                        (
                            self.line.used,
                            len(self.line._line),
                            int(plain.is_set()),
                            sum(task.done() for task in requests),
                        ),
                        expected,
                    )
                finally:
                    release.set()
                replies = await asyncio.gather(*requests)
                outcomes = [
                    reply.json()["error"]["code"]
                    if reply.status_code == 429
                    else reply.json()["status"]
                    for reply in replies
                ]
                self.assertCountEqual(
                    outcomes,
                    ["ok"] * (expected[0] + expected[1])
                    + ["degraded"] * expected[2]
                    + ["busy"] * expected[3],
                )

    async def test_waiting_line_is_bounded_and_a_cancelled_waiter_leaves(self):
        task = await self.hold_owner("scope")
        waiting = [self.queued(str(n) * 64) for n in range(4)]
        await self.waiting(4)
        self.assert_plain(await asyncio.wait_for(self.turn("e" * 64), 2))
        waiting[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting[0]
        await self.waiting(3)
        waiting[0] = self.queued("0" * 64)
        await self.waiting(4)
        self.release.set()
        for request in (task, *waiting):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(0, self.line.used)

    async def test_condition_edit_uses_the_search_queue_and_never_falls_back(
        self,
    ):
        owner = await self.hold_owner("scope")
        client, network = "a" * 64, "b" * 64
        body = {
            "state": {"topic": "氣候", "time": {"start": "2024", "end": None}},
            "edit": {"op": "remove", "group": "time"},
        }
        headers = {
            "X-Depositar-Client": client,
            "X-Depositar-Client-Network": network,
        }
        waiting = asyncio.create_task(
            self.client.post("/v1/turn", json=body, headers=headers)
        )
        self.addAsyncCleanup(self.stop_owner, waiting)
        await self.waiting(1)
        duplicate = await self.client.post(
            "/v1/turn",
            json=body,
            headers={**headers, "X-Depositar-Client": "c" * 64},
        )
        self.assertEqual(429, duplicate.status_code, duplicate.text)
        self.assertIn("retry-after", duplicate.headers)
        self.assertEqual(["scope"], self.started)
        self.release.set()
        self.assertEqual(200, (await owner).status_code)
        edited = await waiting
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertIsNone(edited.json()["state"]["time"])
        self.assertEqual(1, self.started.count("scope"))
        self.assertEqual(1, self.started.count("conversation_plan"))

    async def test_wait_deadline_checks_the_subject_before_plain_search(self):
        self.line.wait_seconds = 0.01
        task = await self.hold_owner("scope")
        response = await asyncio.wait_for(self.turn("b" * 64), 2)
        self.assert_plain(response)
        self.assertGreaterEqual(response.json()["timing_ms"]["queue"], 10)
        self.assertEqual(self.started, ["scope", "scope", "retrieve"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)

    async def test_failed_readiness_releases_capacity_for_a_turn(self):
        self.backend.fail = "ready"
        self.assertEqual((await self.client.get("/readyz")).status_code, 503)
        self.backend.fail = None
        self.assertEqual((await self.turn()).status_code, 200)

    async def test_failed_turn_releases_capacity_for_readiness(self):
        self.backend.fail = "scope"
        with self.assertLogs("depositarai.api.conversation", level="WARNING"):
            failed = await self.turn()
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.headers.get_list("retry-after"), ["2"])
        self.backend.fail = None
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)

    async def test_cancelled_readiness_releases_capacity_for_a_turn(self):
        task = await self.hold_owner("ready")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.cleaned.is_set())
        self.hold = None
        self.assertEqual((await self.turn()).status_code, 200)

    async def test_cancelled_turn_releases_capacity_for_readiness(self):
        task = await self.hold_owner("scope")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.cleaned.is_set())
        self.hold = None
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)
