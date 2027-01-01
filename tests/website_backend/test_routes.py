"""Check website routes, request deadlines and the live site notice."""

import asyncio
import json
import tempfile
import threading
import unittest
from collections.abc import Awaitable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from depositarai.website_backend import site_notice
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


class WebBodyDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_body_cancels_receive_with_website_error(
        self,
    ):
        store, upstream = Sessions(), FakeUpstream()
        token = store.create()
        app = create_app(SETTINGS, upstream, store)
        original_wait = asyncio.wait_for

        async def shortened_wait(awaitable: Awaitable[Any], timeout: float):
            self.assertEqual(timeout, 5)
            return await original_wait(awaitable, timeout=0.01)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            for method, path in (
                ("GET", "/healthz"),
                ("HEAD", "/"),
                ("DELETE", "/api/session"),
                ("POST", "/api/session"),
                ("POST", "/api/turn"),
            ):
                with self.subTest(method=method, path=path):
                    entered, cancelled = asyncio.Event(), asyncio.Event()

                    async def stalled_body():
                        entered.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            cancelled.set()
                        yield b""

                    headers = {
                        "Origin": ORIGIN,
                        "Authorization": "Bearer " + token,
                        "Content-Length": "2" if method == "POST" else "0",
                        "Content-Type": "application/json",
                    }
                    with patch(
                        "depositarai.http_server.body.asyncio.wait_for",
                        side_effect=shortened_wait,
                    ):
                        response = await client.request(
                            method,
                            path,
                            content=stalled_body(),
                            headers=headers,
                        )
                    self.assertEqual(response.status_code, 408)
                    self.assertNotIn("Retry-After", response.headers)
                    if method != "HEAD":
                        self.assertEqual(
                            response.json()["error"]["code"], "request_timeout"
                        )
                    self.assertTrue(entered.is_set())
                    self.assertTrue(cancelled.is_set())
        self.assertEqual(len(store.items), 1)
        self.assertFalse(store.get(token).busy)
        self.assertFalse(upstream.calls)


class WebsiteRouteTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions()
        self.client = ASGITestClient(
            create_app(SETTINGS, FakeUpstream(), self.store)
        )
        self.addCleanup(self.client.close)

    def test_website_does_not_serve_frontend_files_or_fallback_pages(self):
        for path in ("/", "/index.html", "/assets/site.css", "/missing"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)

    def test_api_routes_are_exact_and_missing_routes_do_not_create_sessions(
        self,
    ):
        for path in ("/api/access/", "/api/missing", "/api/assets/site.css"):
            with self.subTest(path=path):
                response = self.client.get(path, headers={"Origin": ORIGIN})
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        self.assertEqual(
            self.client.get("/api/access").json(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "access_verified": True,
                "can_search": True,
                "limits": {"turns": None, "window_seconds": None},
                "trace_policy": {
                    "available": False,
                    "consent_version": "search-trace-v2",
                    "notice_version": "search-trace-v2",
                    "retention_days": 7.0,
                },
            },
        )

    def test_access_reloads_kubelet_projected_notice(self):
        projected = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = projected / site_notice.FILENAME
        data = projected / "..data"
        key.symlink_to(Path(data.name) / key.name)
        settings = replace(SETTINGS, projected_notice_root=projected)
        client = ASGITestClient(create_app(settings, FakeUpstream()))
        self.addCleanup(client.close)
        headers = {"X-Depositar-Access-Version": "3"}
        baseline = self.client.get("/api/access", headers=headers).json()

        def access():
            response = client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["cache-control"])
            value = response.json()
            shown = value.pop("site_notice", None)
            self.assertEqual(baseline, value)
            return shown

        def project(generation: str, payload: bytes):
            directory = projected / generation
            directory.mkdir()
            (directory / key.name).write_bytes(payload)
            link = projected / "..data_tmp"
            link.symlink_to(generation, target_is_directory=True)
            link.replace(data)

        clock = self.enterContext(
            patch.object(site_notice, "datetime", wraps=datetime)
        )
        clock.now.return_value = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
        notice = {
            "start": "2030-01-15T13:00:00Z",
            "end": "2030-01-15T14:00:00Z",
            "kind": "scheduled",
            "text": "預定維護。",
        }
        self.assertIsNone(access())
        project("..one", json.dumps(notice).encode())
        self.assertEqual(notice, access())
        replacement = notice | {"kind": "degraded", "text": "搜尋較慢。"}
        project("..two", json.dumps(replacement).encode())
        self.assertEqual(replacement, access())
        clock.now.return_value = datetime(2030, 1, 15, 14, tzinfo=timezone.utc)
        self.assertIsNone(access())
        project(
            "..empty", json.dumps(notice | {"end": notice["start"]}).encode()
        )
        self.assertIsNone(access())
        clock.now.return_value = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
        full = json.dumps(notice).encode().ljust(site_notice.MAX_BYTES)
        project("..full", full)
        self.assertEqual(notice, access())
        project("..three", full + b"x")
        self.assertIsNone(access())
        project(
            "..four", json.dumps(notice | {"text": "<b>維護</b>"}).encode()
        )
        self.assertIsNone(access())
        project("..broken", b"{")
        self.assertIsNone(access())
        project("..five", json.dumps(notice).encode())
        self.assertEqual(notice, access())
        key.unlink()
        self.assertIsNone(access())

    def test_an_expired_search_goes_without_another_request(self):
        now, reaped, sleep = [0], threading.Event(), asyncio.sleep
        store = Sessions(ttl=1, clock=lambda: now[0])
        store.create()
        now[0], reap = 1, store.reap
        self.enterContext(patch.object(asyncio, "sleep", lambda _: sleep(0)))
        with (
            patch.object(store, "reap", lambda: (reap(), reaped.set())),
            ASGITestClient(create_app(SETTINGS, FakeUpstream(), store)),
        ):
            self.assertTrue(reaped.wait(10))
            self.assertEqual({}, store.items)

    def test_shutdown_clears_ram_sessions(self):
        self.store.create()
        self.assertTrue(self.store.items)
        self.client.close()
        self.assertEqual(self.store.items, {})
