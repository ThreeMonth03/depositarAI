"""Exercise private abuse records at the BFF and API request boundaries."""

import asyncio
import gc
import hmac
import io
import json
import logging
import os
import tempfile
import unittest
import weakref
from contextlib import (
    ExitStack,
    asynccontextmanager,
    contextmanager,
    redirect_stderr,
    redirect_stdout,
)
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import httpx
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import Http404
from uvicorn import Config, Server

from depositarai.api.conversation import app as conversation_api
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.config import Settings
from depositarai.http_server import request_audit
from depositarai.http_server.request_audit import (
    RequestAudit,
    SourcePseudonyms,
    adopt_authenticated_id,
    mark_event,
)
from depositarai.website_backend.app import create_app as website
from depositarai.website_backend.identity import EDGE_PEER_NETWORKS
from depositarai.website_backend.sessions import SessionError, Sessions
from tests.support.dataset_fixtures import IDS, KEY, ConversationFixture
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

IP = "192.0.2.37"
NETWORK = "192.0.2.0/24"
EDGE_KEY = "d" * 64
GUEST_ID = "e" * 64
COOKIE = "fictional-private-cookie"
QUERY = "氣候合成查詢"
URI = "/fixture-private-path"
QUERY_STRING = "query=fixture-private-query-string"
MODEL_OUTPUT = "Synthetic overview output."
ABUSE_FIELDS = {"event", "route", "status", "duration_ms", "request_id"}
VALID_ID = "0123456789abcdef0123456789abcdef"


@asynccontextmanager
async def service(app):
    """Use Uvicorn's real HTTP protocol and exception logging."""
    config = Config(
        app,
        lifespan="off",
        http="h11",
        access_log=False,
        proxy_headers=False,
        log_config=None,
    )
    config.load()
    uvicorn = Server(config)
    loop = asyncio.get_running_loop()
    listener = await loop.create_server(
        lambda: config.http_protocol_class(config, uvicorn.server_state, {}),
        "127.0.0.1",
        0,
    )
    port = listener.sockets[0].getsockname()[1]
    try:
        async with (
            listener,
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False
            ) as client,
        ):
            yield client
    finally:
        # A client can read the body before Django closes the response and
        # the application writes the request completion record.
        await asyncio.wait_for(
            asyncio.gather(*uvicorn.server_state.tasks), timeout=2
        )


@contextmanager
def service_logs(stream):
    handler = logging.StreamHandler(stream)
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(stream))
        stack.enter_context(redirect_stderr(stream))
        for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
            logger = logging.getLogger(name)
            stack.enter_context(patch.object(logger, "handlers", [handler]))
            stack.enter_context(patch.object(logger, "propagate", False))
        yield


class SlowStream(io.StringIO):
    def __init__(self):
        super().__init__()
        self.loop = asyncio.get_running_loop()
        self.heartbeat = asyncio.Event()
        self.release = Event()
        self.read_during_write = False
        self.escaped = False

    def write(self, value):
        def tick():
            self.read_during_write = not self.release.is_set()
            self.release.set()
            self.heartbeat.set()

        self.loop.call_soon_threadsafe(tick)
        self.escaped = not self.release.wait(2)
        return super().write(value)


class PausedStream(io.StringIO):
    def __init__(self):
        super().__init__()
        self.entered = Event()
        self.release = Event()

    def write(self, value):
        self.entered.set()
        self.release.wait()
        return super().write(value)


class UnreachableStore(Sessions):
    async def check(self):
        raise SessionError(503, "session_store_unavailable")


class AbuseTraceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        service_key = self.secret(directory.name, "api", KEY)
        edge_key = self.secret(directory.name, "edge", EDGE_KEY)
        self.api_settings = Settings(
            "a" * 40,
            "b" * 64,
            Path("/catalog"),
            service_key,
            rerank_enabled=True,
        )
        self.web_settings = replace(
            SETTINGS, key_file=service_key, edge_secret_file=edge_key
        )
        self.backend = ConversationFixture()
        self.backend.overview["sentences"][0]["text"] = MODEL_OUTPUT
        self.api = conversation_api.create_app(self.api_settings, self.backend)
        self.stream = io.StringIO()
        self.handler = logging.getLogger("depositar.abuse").handlers[0]
        # All tests share the handler. A record that an earlier test left would
        # reach the stream of this one, and take a place in the queue.
        self.drain_records()
        self.addCleanup(setattr, self.handler, "stream", self.handler.stream)
        self.handler.stream = self.stream
        self.secrets = [IP, NETWORK, KEY, EDGE_KEY, GUEST_ID, COOKIE, URI]
        self.secrets.extend([QUERY, QUERY_STRING, MODEL_OUTPUT])

    @staticmethod
    def secret(directory, label, value):
        path = Path(directory) / label
        path.write_text(value + "\n")
        path.chmod(0o600)
        return path

    def client(self, app, headers=None, *, peer=IP):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(peer, 8080)),
            base_url="http://fixture.test",
            headers={
                "Cookie": "fixture=" + COOKIE,
                "X-Forwarded-For": IP,
                **(headers or {}),
            },
        )
        self.addAsyncCleanup(client.aclose)
        return client

    def records(self):
        self.drain_records()
        raw = self.stream.getvalue()
        for value in self.secrets:
            self.assertNotIn(value, raw)
            self.assertNotIn(json.dumps(value)[1:-1], raw)
        records = [json.loads(line) for line in raw.splitlines()]
        for record in records:
            optional = {"source"}
            if "admission_scope" in record:
                scope = record["admission_scope"]
                self.assertEqual(record["event"], "rate_limit")
                self.assertIn(scope, {"visitor", "network"})
                optional.add("admission_scope")
            self.assertEqual(set(record) - optional, ABUSE_FIELDS)
            self.assertRegex(record["request_id"], r"^[0-9a-f]{32}$")
            self.assertGreaterEqual(record["duration_ms"], 0)
            if "source" in record:
                self.assertRegex(record["source"], r"^[0-9a-f]{32}$")
                self.assertNotEqual(record["event"], "request")
        return records

    def drain_records(self):
        queue = getattr(self.handler, "queue", None)
        if queue is not None:
            queue.join()

    def events(self, request_id):
        return {
            record["event"]
            for record in self.records()
            if record["request_id"] == request_id
        }

    @staticmethod
    def edge_headers(origin=ORIGIN):
        return {
            "Origin": origin,
            "X-Depositar-Edge-Key": EDGE_KEY,
            "X-Depositar-Subject": GUEST_ID,
            "X-Depositar-Principal-Kind": "guest",
            "X-Depositar-Access-Mode": "anonymous",
            "X-Depositar-Turn-Limit": "10",
            "X-Depositar-Window-Seconds": "86400",
            "X-Depositar-Client-Network": NETWORK,
        }

    async def test_bff_correlates_turn_and_overview_and_logs_local_reset(self):
        sessions = Sessions()
        app = website(self.web_settings, sessions=sessions)
        client = self.client(app, self.edge_headers())
        session = await client.post("/api/session", json={})
        self.assertEqual(session.status_code, 200, session.text)
        token = session.json()["token"]
        self.secrets.append(token)
        client.headers["Authorization"] = "Bearer " + token
        transport = httpx.ASGITransport(app=self.api)
        httpx_client = httpx.AsyncClient
        with patch(
            "depositarai.website_backend.upstream.httpx.AsyncClient",
            side_effect=lambda **options: httpx_client(
                transport=transport, **options
            ),
        ):
            turn = await client.post(
                "/api/turn",
                json={"query": QUERY, "version": 0},
                headers={"X-Request-ID": VALID_ID},
            )
            self.assertEqual(turn.status_code, 200, turn.text)
            # Give the committed session a deterministic overview target.
            saved = sessions.get(token, "guest:" + GUEST_ID)
            saved.overview = OverviewRequest(
                query=QUERY,
                dataset_ids=IDS[:1],
                catalog_manifest_sha256="b" * 64,
            )
            saved.overview_version = saved.version
            overview = await client.post(
                "/api/overview",
                json={"version": 1},
                headers={"X-Request-ID": VALID_ID},
            )
            reset = await client.delete("/api/session")
        self.assertEqual(overview.status_code, 200, overview.text)
        self.assertIn(MODEL_OUTPUT, overview.text)
        self.assertEqual(reset.status_code, 200, reset.text)
        records = self.records()
        self.assertNotEqual(
            turn.headers["X-Request-ID"], overview.headers["X-Request-ID"]
        )
        for response, route, statuses in (
            (turn, "turn", [200, 200]),
            (overview, "overview", [200, 200]),
            (reset, "session", [200]),
        ):
            request_id = response.headers["X-Request-ID"]
            self.assertNotEqual(request_id, VALID_ID)
            self.assertNotIn(request_id, response.text)
            linked = [
                row for row in records if row["request_id"] == request_id
            ]
            self.assertEqual(
                [row["event"] for row in linked], ["request"] * len(statuses)
            )
            self.assertEqual(
                [row["route"] for row in linked], [route] * len(statuses)
            )
            self.assertEqual([row["status"] for row in linked], statuses)
        self.assertNotIn(VALID_ID, self.stream.getvalue())

    async def test_entry_gets_the_turn_signal_when_events_are_off(self):
        upstream = FakeUpstream()
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "0"}):
            app = website(self.web_settings, upstream)
        peer = str(EDGE_PEER_NETWORKS[0][1])
        client = self.client(app, self.edge_headers(), peer=peer)
        session = await client.post("/api/session", json={})
        for version, outcome, signal in (
            (0, ("ok", "none"), r"^[0-9a-f]{32}$"),
            (1, ("rejected", "unsafe"), "^unsafe$"),
        ):
            upstream.status, upstream.reason = outcome
            turn = await client.post(
                "/api/turn",
                json={"query": QUERY, "version": version},
                headers={
                    "Authorization": "Bearer " + session.json()["token"],
                    "X-Request-ID": VALID_ID,
                    "X-Depositar-Observe-Turn": "1",
                },
            )
            self.assertEqual(turn.status_code, 200, turn.text)
            self.assertRegex(turn.headers["X-Depositar-Turn-Signal"], signal)

    async def test_bff_accepts_one_id_from_an_authenticated_private_peer(self):
        app = website(
            replace(
                self.web_settings,
                native_public_origin="https://public.example.test",
            )
        )
        key = ("X-Depositar-Edge-Key", EDGE_KEY)
        forwarded = ("X-Request-ID", VALID_ID)
        private = "10.0.0.27"
        for peer, headers, status, adopted in (
            (private, [key, forwarded], 200, True),
            (private, [key, forwarded, forwarded], 200, False),
            (private, [key, ("X-Request-ID", VALID_ID.upper())], 200, False),
            (private, [forwarded], 401, False),
            (IP, [key, forwarded], 200, False),
            ("127.0.0.1", [key, forwarded], 200, False),
        ):
            with self.subTest(peer=peer, status=status, adopted=adopted):
                client = self.client(app, peer=peer)
                response = await client.get(
                    "/_depositar_public/v1/auth",
                    headers=[("Host", "public.example.test"), *headers],
                )
                self.assertEqual(response.status_code, status)
                request_id = response.headers["X-Request-ID"]
                self.assertEqual(request_id == VALID_ID, adopted)
                self.assertIn("request", self.events(request_id))

    async def test_api_ignores_ids_without_private_api_authentication(self):
        client = self.client(self.api)
        for path, auth, status in (
            ("/healthz", [], 200),
            ("/healthz", [("Authorization", "Bearer " + KEY)], 200),
            (URI, [], 401),
            (URI, [("Authorization", "Bearer wrong-key")], 401),
            (URI, [("Authorization", "Bearer " + KEY)] * 2, 400),
        ):
            with self.subTest(path=path, status=status):
                response = await client.get(
                    path, headers=auth + [("X-Request-ID", VALID_ID)]
                )
                self.assertEqual(response.status_code, status)
                self.assertNotEqual(response.headers["X-Request-ID"], VALID_ID)
        self.assertNotIn(VALID_ID, self.records_text())

    def records_text(self):
        self.drain_records()
        return self.stream.getvalue()

    async def test_api_validates_forwarded_ids_after_authentication(self):
        client = self.client(self.api, {"Authorization": "Bearer " + KEY})
        for values in (
            [],
            [VALID_ID, VALID_ID],
            [VALID_ID.upper()],
            [VALID_ID + " "],
            [VALID_ID + "\n"],
            [VALID_ID + "0"],
        ):
            with self.subTest(values=values):
                response = await client.get(
                    URI, headers=[("X-Request-ID", value) for value in values]
                )
                self.assertEqual(response.status_code, 404)
                request_id = response.headers["X-Request-ID"]
                self.assertEqual(response.json()["request_id"], request_id)
                self.assertNotEqual(request_id, VALID_ID)
        records = self.records()
        self.assertEqual(len(records), 6)
        self.assertEqual(len({row["request_id"] for row in records}), 6)
        self.assertEqual({row["route"] for row in records}, {"other"})

    async def test_unhandled_exceptions_keep_complete_service_logs_safe(self):
        for app, targets, path, headers in (
            (
                website(self.web_settings),
                (
                    "depositarai.http_server.body.strict_json",
                    "depositarai.website_backend.sessions.Sessions.create",
                    "depositarai.website_backend.app.WebsiteView.finalize_response",
                ),
                "/api/session",
                self.edge_headers(),
            ),
            (
                self.api,
                (
                    "depositarai.http_server.body.strict_json",
                    "depositarai.api.conversation.app.Turn.run_turn",
                    "depositarai.api.conversation.app.PrivateView.finalize_response",
                ),
                "/v1/turn",
                {"Authorization": "Bearer " + KEY, "X-Request-ID": VALID_ID},
            ),
        ):
            for target in targets:
                for error_type in (
                    RuntimeError,
                    BadRequest,
                    PermissionDenied,
                    Http404,
                ):
                    with self.subTest(
                        path=path, target=target, error=error_type.__name__
                    ):
                        await self.assert_safe_failure(
                            app, target, path, headers, error_type
                        )

    async def assert_safe_failure(
        self, app, target, path, headers, error_type
    ):
        secret_message = "unhandled fixture: " + " ".join(self.secrets)
        self.stream.seek(0)
        self.stream.truncate()
        with (
            service_logs(self.stream),
            patch(target, side_effect=error_type(secret_message)),
        ):
            logging.warning("fixture root logger")
            logging.getLogger("uvicorn.error").warning(
                "fixture uvicorn logger"
            )
            async with service(app) as client:
                payload = {"query": QUERY} if path == "/v1/turn" else {}
                response = await client.post(
                    path, json=payload, headers=headers
                )
        raw = self.records_text()
        self.assertIn("fixture root logger", raw)
        self.assertIn("fixture uvicorn logger", raw)
        self.assertNotIn("Traceback", raw)
        for value in self.secrets:
            self.assertNotIn(value, raw)
            self.assertNotIn(json.dumps(value)[1:-1], raw)
        self.assert_fixed_failure(response, path, raw, error_type)

    def assert_fixed_failure(self, response, path, raw, error_type):
        request_id = response.headers["X-Request-ID"]
        self.assertRegex(request_id, r"^[0-9a-f]{32}$")
        if path == "/api/session":
            self.assertEqual(response.status_code, 503)
            self.assertEqual(
                response.json(), {"error": {"code": "unavailable"}}
            )
            route = "session"
        else:
            self.assertEqual(response.status_code, 500)
            self.assertEqual(request_id, VALID_ID)
            self.assertEqual(
                response.json(),
                {
                    "error": {
                        "code": "internal_error",
                        "message": "Search could not be completed.",
                    },
                    "request_id": request_id,
                },
            )
            route = "turn"
        self.assertEqual(response.headers["Content-Type"], "application/json")
        rows = [
            json.loads(line)
            for line in raw.splitlines()
            if line.startswith("{")
        ]
        diagnostic = [row for row in rows if row.get("exception")]
        self.assertEqual(
            diagnostic,
            [
                {
                    "exception": error_type.__name__,
                    "request_id": request_id,
                    "route": route,
                }
            ],
        )
        self.assertTrue(
            any(
                row.get("event") == "request"
                and row["request_id"] == request_id
                and row["status"] == response.status_code
                for row in rows
            )
        )

    async def test_slow_stderr_write_does_not_block_either_service_loop(self):
        for app in (self.api, website(self.web_settings)):
            with self.subTest(app=app):
                stream = SlowStream()
                with patch.object(self.handler, "stream", stream):
                    try:
                        response = await self.client(app).get("/healthz")
                        await asyncio.wait_for(stream.heartbeat.wait(), 2)
                        self.assertTrue(stream.read_during_write)
                        self.assertEqual(response.status_code, 200)
                    finally:
                        stream.release.set()
                        await asyncio.to_thread(self.drain_records)
                    self.assertFalse(stream.escaped)

    async def test_closed_stderr_does_not_fail_either_service(self):
        for app in (self.api, website(self.web_settings)):
            with self.subTest(app=app):
                stream = io.StringIO()
                stream.close()
                with (
                    patch.object(self.handler, "stream", stream),
                    redirect_stderr(stream),
                ):
                    try:
                        failed = getattr(self.handler, "write_failures", 0)
                        response = await self.client(app).get("/healthz")
                        self.assertEqual(response.status_code, 200)
                        self.assertIn("X-Request-ID", response.headers)
                        self.drain_records()
                        self.assertEqual(
                            self.handler.write_failures, failed + 1
                        )
                    finally:
                        self.drain_records()

    async def test_full_audit_queue_drops_and_counts_new_records(self):
        stream = PausedStream()
        dropped = self.handler.dropped
        queue = self.handler.queue
        client = self.client(self.api)
        with patch.object(self.handler, "stream", stream):
            try:
                self.assertEqual(
                    (await client.get("/healthz")).status_code, 200
                )
                # The writer holds the one record, so nothing leaves the queue.
                self.assertEqual(queue.unfinished_tasks, 1)
                await asyncio.to_thread(stream.entered.wait)
                log = logging.getLogger("depositar.abuse")
                for _ in range(queue.maxsize + 2):
                    log.info("fixture record")
                self.assertEqual(queue.qsize(), queue.maxsize)
                self.assertEqual(self.handler.dropped, dropped + 2)
            finally:
                stream.release.set()
                self.drain_records()
        self.assertEqual(
            len(stream.getvalue().splitlines()), queue.maxsize + 1
        )

    async def test_request_warning_is_json_with_the_authenticated_id(self):
        from depositarai.http_server.request_audit import log_diagnostic

        async def warn(scope, receive, send):
            adopt_authenticated_id(scope)
            log_diagnostic(
                logging.getLogger("depositarai.api.retrieval"),
                "retrieval_degraded",
                stage="vector",
                fallback="keyword",
            )
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b""})

        audit = RequestAudit(warn, {"/v1/turn": "turn"}, Mock())
        with self.assertLogs("depositarai.api.retrieval") as logs:
            response = await self.client(audit).post(
                "/v1/turn", headers={"X-Request-ID": VALID_ID}
            )
        self.assertEqual(response.headers["X-Request-ID"], VALID_ID)
        self.assertEqual(
            json.loads(logs.records[0].getMessage()),
            {
                "event": "retrieval_degraded",
                "request_id": VALID_ID,
                "stage": "vector",
                "fallback": "keyword",
            },
        )

    async def test_a_full_session_store_is_not_a_search_quota(self):
        from depositarai.website_backend.boundary import problem

        async def refuse(scope, receive, send):
            response = problem(429, "session_capacity")
            await send(
                {"type": "http.response.start", "status": response.status_code}
            )
            await send({"type": "http.response.body", "body": b""})

        audit = RequestAudit(refuse, {"/api/session": "session"}, Mock())
        reply = await self.client(audit).post("/api/session")
        self.assertEqual(
            self.events(reply.headers["X-Request-ID"]),
            {"session_capacity", "request"},
        )

    async def test_bff_classifies_challenge_quota_and_redis_health(self):
        origin = "https://public.example.test"
        settings = replace(self.web_settings, native_public_origin=origin)
        app = website(settings, sessions=UnreachableStore(capacity=1))
        client = self.client(
            app, {"Host": "public.example.test", **self.edge_headers(origin)}
        )
        gate = await client.get(
            "/_depositar_public/v1/auth", headers={"X-Request-ID": VALID_ID}
        )
        self.assertEqual(gate.status_code, 200)
        self.assertNotEqual(gate.headers["X-Request-ID"], VALID_ID)
        self.assertEqual(
            self.events(gate.headers["X-Request-ID"]), {"challenge", "request"}
        )
        session_url = "/_depositar_public/v1/api/session"
        self.assertEqual(
            (await client.post(session_url, json={})).status_code, 200
        )
        for _ in range(2):
            quota = await client.post(session_url, json={})
            self.assertEqual(quota.status_code, 429)
            self.assertEqual(
                self.events(quota.headers["X-Request-ID"]),
                {"session_capacity", "request"},
            )
            self.assertNotIn(quota.headers["X-Request-ID"], quota.text)
        health = await client.get("/_depositar_public/v1/healthz")
        self.assertEqual(health.status_code, 503)
        self.assertEqual(
            self.events(health.headers["X-Request-ID"]),
            {"redis_health", "request"},
        )
        pseudonyms = [
            row["source"] for row in self.records() if "source" in row
        ]
        self.assertEqual(len(pseudonyms), 2)
        self.assertEqual(len(set(pseudonyms)), 1)

    async def test_api_classifies_wait_throttle_busy_degraded_and_cancel(self):
        active, queued = asyncio.Event(), asyncio.Event()

        async def hold_scope(operation, payload, timeout):
            if operation == "scope" and not active.is_set():
                active.set()
                await asyncio.Future()
            return await call(operation, payload, timeout)

        def observe(event):
            mark_event(event)
            if event == "queue":
                queued.set()

        call = self.backend.call
        with patch.object(conversation_api, "mark_event", observe):
            app = conversation_api.create_app(self.api_settings, self.backend)
        client = self.client(app, {"Authorization": "Bearer " + KEY})

        async def turn(request_id, owner):
            return await client.post(
                "/v1/turn",
                json={"query": QUERY},
                headers={
                    "X-Request-ID": request_id,
                    "X-Depositar-Client": owner * 64,
                },
            )

        with (
            patch.object(self.backend, "call", hold_scope),
            self.assertLogs("depositarai.api.conversation"),
        ):
            async with asyncio.TaskGroup() as group:
                first = group.create_task(turn("1" * 32, "a"))
                await asyncio.wait_for(active.wait(), 5)
                second = group.create_task(turn("2" * 32, "b"))
                await asyncio.wait_for(queued.wait(), 5)
                degraded = await turn("3" * 32, "a")
                with patch(
                    "depositarai.api.retrieval.engine.ConcurrencyLimit.claim",
                    side_effect=Busy("service busy"),
                ):
                    busy = await turn("4" * 32, "a")
                second.cancel()
                first.cancel()
        self.assertEqual(degraded.json()["status"], "degraded")
        self.assertEqual(busy.status_code, 429)
        self.assertEqual(self.events("1" * 32), {"cancel", "request"})
        self.assertEqual(self.events("2" * 32), {"queue", "cancel", "request"})
        self.assertEqual(
            self.events("3" * 32), {"rate_limit", "degraded", "request"}
        )
        self.assertEqual(
            self.events("4" * 32), {"rate_limit", "busy", "request"}
        )
        self.assertEqual(
            [
                row["admission_scope"]
                for row in self.records()
                if row["event"] == "rate_limit"
            ],
            ["visitor", "visitor"],
        )


class RequestCorrelationTests(unittest.TestCase):
    def test_authenticated_id_without_an_audit_request_is_ignored(self):
        scope = {
            "headers": [(b"x-request-id", VALID_ID.encode("ascii"))],
            "state": {},
        }
        adopt_authenticated_id(scope)
        self.assertEqual(scope["state"], {})


class SourcePseudonymTests(unittest.TestCase):
    def test_key_expiry_does_not_keep_the_request(self):
        async def check():
            keys = SourcePseudonyms()
            self.addCleanup(keys.clear)
            request = None

            async def app(scope, receive, send):
                nonlocal request
                keys.digest(NETWORK)
                request = weakref.ref(request_audit._current.get())

            audit = RequestAudit(app, {}, Mock())
            await audit({"type": "http", "path": "/"}, Mock(), Mock())
            gc.collect()
            self.assertIsNone(request())

        asyncio.run(check())

    def test_key_rotates_and_idle_expiry_drops_it(self):
        pseudonyms = SourcePseudonyms()
        loop = Mock()
        loop.time.return_value = 100
        first, second = b"\x01" * 32, b"\x02" * 32
        with (
            patch(
                "depositarai.http_server.request_audit.asyncio.get_running_loop",
                return_value=loop,
            ),
            patch(
                "depositarai.http_server.request_audit.secrets.token_bytes",
                side_effect=[first, second],
            ),
        ):
            old = pseudonyms.digest(NETWORK)
            self.assertEqual(
                hmac.digest(first, NETWORK.encode(), "sha256")[:16].hex(), old
            )
            self.assertEqual(pseudonyms.digest(NETWORK), old)
            expiry, expire = loop.call_at.call_args.args
            self.assertEqual(expiry, 100 + 24 * 60 * 60)
            # A request can arrive before the scheduled expiry callback.
            loop.time.return_value = expiry
            self.assertNotEqual(pseudonyms.digest(NETWORK), old)
            _, expire = loop.call_at.call_args.args
            expire()
            self.assertIsNone(pseudonyms._key)
