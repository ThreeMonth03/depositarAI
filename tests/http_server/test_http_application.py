"""Protect async Django application isolation and request cleanup."""

import asyncio
import json
import os
import subprocess
import sys
import unittest
from contextlib import asynccontextmanager

import httpx
from asgi_lifespan import LifespanManager
from asgiref.testing import ApplicationCommunicator
from django.conf import settings
from django.http import JsonResponse
from django.urls import path
from rest_framework.response import Response

from depositarai.http_server.application import application
from depositarai.http_server.body import bounded_body, replay_body
from depositarai.http_server.request_audit import RequestAudit
from depositarai.http_server.responses import json_response
from depositarai.http_server.views import APIView


def http_scope():
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 1234),
    }


class HTTPSettingsTests(unittest.TestCase):
    def test_foreign_django_settings_are_refused(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "from django.conf import settings\n"
                "from depositarai.http_server.settings import configure\n"
                "settings.configure()\n"
                "configure()\n",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Django settings belong to another application", result.stderr
        )

    def test_standalone_configuration_preserves_process_timezone(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import os\n"
                "from django.conf import settings\n"
                "from depositarai.http_server.settings import configure\n"
                "configure()\n"
                "print(os.environ['TZ'], settings.DEPOSITAR_HTTP)\n",
            ],
            env={**os.environ, "TZ": "UTC0"},
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        self.assertEqual(result.stdout.strip(), "UTC0 True")


class HTTPApplicationTests(unittest.IsolatedAsyncioTestCase):
    def test_views_bootstrap_django_in_a_fresh_process(self):
        env = os.environ.copy()
        env.pop("DJANGO_SETTINGS_MODULE", None)
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import depositarai.http_server.views",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_concurrent_factories_keep_routes_separate(self):
        entered = {name: asyncio.Event() for name in ("api", "web")}
        release = asyncio.Event()

        def create(name):
            class Endpoint(APIView):
                async def get(self, request):
                    del request
                    entered[name].set()
                    await release.wait()
                    return Response({"route": name})

            return application([path("", Endpoint.as_view())])

        apps = [create("api"), create("web")]
        self.assertIs(apps[0].handler, apps[1].handler)
        self.assertIsNot(apps[0].urlconf, apps[1].urlconf)
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(apps[0]),
                base_url="http://testserver",
            ) as api,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(apps[1]),
                base_url="http://testserver",
            ) as web,
        ):
            tasks = [
                asyncio.create_task(client.get("/")) for client in (api, web)
            ]
            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        *(event.wait() for event in entered.values())
                    ),
                    2,
                )
            finally:
                release.set()
            responses = await asyncio.gather(*tasks)
        self.assertEqual(
            [response.json() for response in responses],
            [{"route": "api"}, {"route": "web"}],
        )
        self.assertEqual(settings.INSTALLED_APPS, [])

    async def test_json_contract_ignores_accept_and_charset(self):
        class Endpoint(APIView):
            async def post(self, request):
                return Response(request.data)

        app = application([path("", Endpoint.as_view())])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/",
                content='{"query":"臺灣"}'.encode(),
                headers={
                    "Accept": "text/html",
                    "Content-Type": "application/json; charset=iso-8859-1",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.json(), {"query": "臺灣"})

    async def test_native_disconnect_joins_cancelled_view(self):
        entered = asyncio.Event()
        cleaned = asyncio.Event()

        class Endpoint(APIView):
            async def get(self, request):
                del request
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned.set()

        app = application([path("", Endpoint.as_view())])
        connection = ApplicationCommunicator(app, http_scope())
        await connection.send_input({"type": "http.request", "body": b""})
        await asyncio.wait_for(entered.wait(), 2)
        await connection.send_input({"type": "http.disconnect"})
        await connection.wait(timeout=2)
        self.assertTrue(cleaned.is_set())
        self.assertTrue(connection.output_queue.empty())

    async def test_view_error_uses_the_application_failure_response(self):
        class Endpoint(APIView):
            async def get(self, request):
                raise RuntimeError("private detail")

        app = application(
            [path("", Endpoint.as_view())],
            failure_response=lambda scope: JsonResponse(
                {"error": "unavailable"}, status=503
            ),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client:
            response = await client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "unavailable"})

    async def test_cancelled_handler_failure_is_audited_without_recovery(self):
        entered = asyncio.Event()

        async def handler(scope, receive, send):
            entered.set()
            self.assertEqual((await receive())["type"], "http.disconnect")
            raise ValueError("private")

        app = application([])
        app.handler = handler
        audit = RequestAudit(app, {}, lambda _: self.fail("recovered"))
        with self.assertLogs("depositar.abuse", "WARNING") as logs:
            task = asyncio.create_task(
                audit(http_scope(), asyncio.Event().wait, None)
            )
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        record = json.loads(logs.records[0].getMessage())
        self.assertEqual(record["exception"], "ValueError")
        self.assertNotIn("private", logs.output[0])

    async def test_repeated_cancellation_waits_for_view_cleanup(self):
        entered, cleaning, release, cleaned = (
            asyncio.Event() for _ in range(4)
        )

        class Endpoint(APIView):
            async def get(self, request):
                del request
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
                    cleaned.set()

        app = application([path("", Endpoint.as_view())])
        initial_tasks = asyncio.all_tasks()
        connection = ApplicationCommunicator(app, http_scope())
        await connection.send_input({"type": "http.request", "body": b""})
        try:
            await asyncio.wait_for(entered.wait(), 2)
            connection.future.cancel()
            await asyncio.wait_for(cleaning.wait(), 2)
            connection.future.cancel()
            checkpoint = asyncio.Event()
            asyncio.get_running_loop().call_soon(checkpoint.set)
            await asyncio.wait_for(checkpoint.wait(), 2)
            self.assertFalse(connection.future.done())
            self.assertFalse(cleaned.is_set())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(connection.future, 2)
            self.assertTrue(cleaned.is_set())
            self.assertEqual(asyncio.all_tasks() - initial_tasks, set())
            self.assertTrue(connection.output_queue.empty())
        finally:
            release.set()
            if not connection.future.done():
                connection.future.cancel()
            await asyncio.wait_for(
                asyncio.gather(connection.future, return_exceptions=True), 2
            )

    async def test_server_task_cancellation_waits_for_subprocess_cleanup(self):
        entered = asyncio.Event()
        cleaned = asyncio.Event()
        processes = []

        class Endpoint(APIView):
            async def get(self, request):
                del request
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", "import time; time.sleep(30)"
                )
                processes.append(process)
                entered.set()
                try:
                    await process.wait()
                finally:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    cleaned.set()

        app = application([path("", Endpoint.as_view())])
        initial_tasks = asyncio.all_tasks()
        connection = ApplicationCommunicator(app, http_scope())
        await connection.send_input({"type": "http.request", "body": b""})
        try:
            await asyncio.wait_for(entered.wait(), 2)
            connection.future.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(connection.future, 2)
            self.assertTrue(cleaned.is_set())
            self.assertIsNotNone(processes[0].returncode)
            self.assertTrue(connection.output_queue.empty())
            self.assertEqual(asyncio.all_tasks() - initial_tasks, set())
        finally:
            for process in processes:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            await connection.wait(timeout=2)

    async def test_application_lifetimes_are_independent(self):
        running = set()

        def create(name):
            @asynccontextmanager
            async def lifespan(app):
                del app
                running.add(name)
                try:
                    yield
                finally:
                    running.remove(name)

            return application([], lifespan=lifespan)

        api = create("api")
        web = create("web")
        async with LifespanManager(api):
            self.assertEqual(running, {"api"})
            async with LifespanManager(web):
                self.assertEqual(running, {"api", "web"})
            self.assertEqual(running, {"api"})
        self.assertEqual(running, set())

    async def test_lifespan_failures_are_reported_without_exception_details(
        self,
    ):
        for phase in ("startup", "shutdown"):
            with self.subTest(phase=phase):

                @asynccontextmanager
                async def lifespan(app):
                    del app
                    if phase == "startup":
                        raise RuntimeError("private configuration")
                    yield
                    raise RuntimeError("private configuration")

                messages = iter(
                    [
                        {"type": "lifespan.startup"},
                        {"type": "lifespan.shutdown"},
                    ]
                )
                sent = []

                async def receive():
                    return next(messages)

                async def send(message):
                    sent.append(message)

                with self.assertRaisesRegex(
                    RuntimeError, r"^Application lifecycle failed\.$"
                ):
                    await application([], lifespan=lifespan)(
                        {"type": "lifespan"}, receive, send
                    )
                self.assertEqual(
                    sent[-1],
                    {
                        "type": "lifespan." + phase + ".failed",
                        "message": "Application lifecycle failed.",
                    },
                )
                self.assertNotIn("private configuration", json.dumps(sent))

    async def test_raw_json_rejection_never_reads_untrusted_body(self):
        sent = []

        async def receive():
            self.fail("a boundary rejection must not consume the request body")

        async def send(message):
            sent.append(message)

        await json_response(
            {"error": "拒絕"},
            status=413,
            headers={"X-Request-Id": "bounded-id"},
        )(http_scope(), receive, send)
        self.assertEqual(sent[0]["status"], 413)
        self.assertIn((b"x-request-id", b"bounded-id"), sent[0]["headers"])
        self.assertEqual(json.loads(sent[1]["body"]), {"error": "拒絕"})
        with self.assertRaises(ValueError):
            json_response({"value": float("nan")})


class BoundedBodyTests(unittest.IsolatedAsyncioTestCase):
    async def test_replay_forwards_later_event_objects_unchanged(self):
        later = {"type": "http.request", "body": b"later", "more_body": True}
        disconnected = {"type": "http.disconnect"}
        events = iter([later, disconnected])

        async def receive():
            return next(events)

        replay = replay_body(b"cached", receive)
        self.assertEqual(
            await replay(),
            {"type": "http.request", "body": b"cached", "more_body": False},
        )
        self.assertIs(await replay(), later)
        self.assertIs(await replay(), disconnected)

    async def test_replay_is_request_local_and_forwards_cancellation(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def receive():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        first, second = (
            replay_body(b"", receive),
            replay_body(b"other", receive),
        )
        self.assertEqual(
            await first(),
            {"type": "http.request", "body": b"", "more_body": False},
        )
        self.assertEqual((await second())["body"], b"other")
        task = asyncio.create_task(first())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            self.assertTrue(cancelled.is_set())
        finally:
            if not task.done():
                task.cancel()
            await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), 2
            )

    async def test_chunks_are_capped_by_actual_total_bytes(self):
        messages = asyncio.Queue()
        await messages.put(
            {"type": "http.request", "body": b"ab", "more_body": True}
        )
        await messages.put({"type": "http.request", "body": b"cd"})
        self.assertEqual(await bounded_body(messages.get, limit=4), b"abcd")

        await messages.put(
            {"type": "http.request", "body": b"ab", "more_body": True}
        )
        await messages.put(
            {"type": "http.request", "body": b"cde", "more_body": True}
        )
        await messages.put({"type": "http.request", "body": b"unread"})
        with self.assertRaises(ValueError):
            await bounded_body(messages.get, limit=4)
        self.assertEqual(messages.qsize(), 1)

    async def test_zero_limit_accepts_only_an_empty_body(self):
        messages = asyncio.Queue()
        await messages.put({"type": "http.request"})
        self.assertEqual(await bounded_body(messages.get, limit=0), b"")
        await messages.put({"type": "http.request", "body": b"x"})
        with self.assertRaises(ValueError):
            await bounded_body(messages.get, limit=0)

    async def test_disconnect_and_invalid_asgi_messages_are_rejected(self):
        for message in (
            {"type": "http.disconnect"},
            {"type": "websocket.receive", "bytes": b"data"},
            {},
            {"type": "http.request", "body": "text"},
            {"type": "http.request", "more_body": "true"},
            None,
        ):
            with self.subTest(message=message):
                messages = asyncio.Queue()
                await messages.put(message)
                with self.assertRaises(ValueError):
                    await bounded_body(messages.get, limit=4)

    async def test_deadline_covers_all_chunks_and_cancels_pending_receive(
        self,
    ):
        cancelled, cleaned = asyncio.Event(), asyncio.Event()
        initial_tasks = asyncio.all_tasks()
        chunks = 0

        async def receive():
            nonlocal chunks
            try:
                # Finish a prefix before yielding to the deadline callback.
                if chunks >= 2:
                    await asyncio.sleep(0)
                chunks += 1
            except asyncio.CancelledError:
                cancelled.set()
                await asyncio.sleep(0)
                cleaned.set()
                raise
            else:
                return {"type": "http.request", "more_body": True}

        task = asyncio.create_task(
            bounded_body(receive, limit=0, timeout=0.025)
        )
        try:
            done, _ = await asyncio.wait({task}, timeout=2)
            self.assertIn(task, done, "overall body deadline did not expire")
            with self.assertRaises(TimeoutError):
                await task
            self.assertGreaterEqual(chunks, 2)
            self.assertTrue(cancelled.is_set())
            self.assertTrue(cleaned.is_set())
        finally:
            if not task.done():
                task.cancel()
            await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), 2
            )
        self.assertEqual(asyncio.all_tasks() - initial_tasks, set())

    async def test_caller_cancellation_joins_pending_receive(self):
        entered = asyncio.Event()
        cleaned = asyncio.Event()
        initial_tasks = asyncio.all_tasks()

        async def receive():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        task = asyncio.create_task(bounded_body(receive, limit=0))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cleaned.is_set())
        self.assertEqual(asyncio.all_tasks() - initial_tasks, set())
