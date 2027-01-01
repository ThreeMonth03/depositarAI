"""Check public entry authentication and the order of request checks."""

import json
import tempfile
import unittest
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.website_backend.app import create_app
from depositarai.website_backend.boundary import WebBoundary
from depositarai.website_backend.identity import EdgeIdentity
from depositarai.website_backend.origin import NATIVE_PUBLIC_PREFIX
from depositarai.website_backend.sessions import Sessions
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


class NativePublicBoundaryTests(unittest.TestCase):
    public_origin = "https://public.example.test"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        secret = Path(temporary.name) / "edge-key"
        secret.write_text("d" * 64)
        secret.chmod(0o600)
        settings = replace(
            SETTINGS,
            public_origin=self.public_origin,
            edge_secret_file=secret,
        )
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = ASGITestClient(
            create_app(settings, self.upstream, self.store),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = {
            "Host": "public.example.test",
            "Origin": self.public_origin,
            "X-Depositar-Edge-Key": "d" * 64,
            "X-Depositar-Subject": "a" * 64,
            "X-Depositar-Principal-Kind": "guest",
            "X-Depositar-Access-Mode": "anonymous",
            "X-Depositar-Turn-Limit": "3",
            "X-Depositar-Window-Seconds": "60",
            "X-Depositar-Client-Network": "192.0.2.0/24",
        }

    def test_public_session_needs_the_edge_key_and_guest_owner(self):
        path = NATIVE_PUBLIC_PREFIX + "/api/session"
        for invalid in ("", "f" * 64):
            denied = self.client.post(
                path,
                headers={**self.headers, "X-Depositar-Edge-Key": invalid},
                json={},
            )
            self.assertEqual(401, denied.status_code)
            self.assertEqual("Depositar", denied.headers["WWW-Authenticate"])
        self.assertFalse(self.store.items)
        response = self.client.post(path, headers=self.headers, json={})
        self.assertEqual(200, response.status_code, response.text)
        session = response.json()
        self.assertNotIn("revision", session)
        token = session["token"]
        headers = {**self.headers, "Authorization": "Bearer " + token}
        foreign = {**headers, "X-Depositar-Subject": "b" * 64}
        self.assertEqual(
            410, self.client.get(path, headers=foreign).status_code
        )
        self.assertEqual(
            200, self.client.get(path, headers=headers).status_code
        )
        self.assertEqual(
            410,
            self.client.get(
                "/api/session", headers={**headers, "Origin": ORIGIN}
            ).status_code,
        )

    def test_https_origin_and_edge_network_are_used_for_turns(self):
        path = NATIVE_PUBLIC_PREFIX + "/api/session"
        response = self.client.post(
            path,
            headers={
                **self.headers,
                "Origin": self.public_origin.replace("https:", "http:"),
            },
            json={},
        )
        self.assertEqual(403, response.status_code)
        token = self.client.post(path, headers=self.headers, json={}).json()[
            "token"
        ]
        headers = {
            **self.headers,
            "Authorization": "Bearer " + token,
            "Forwarded": "for=203.0.113.10",
            "X-Real-IP": "203.0.113.10",
            "X-Forwarded-For": "203.0.113.10",
        }
        response = self.client.post(
            NATIVE_PUBLIC_PREFIX + "/api/turn",
            headers=headers,
            json={"query": "氣候", "version": 0},
        )
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()["result"]
        self.assertIsNone(result["search"])
        self.assertNotIn("revision", result)
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertEqual(
            [self.store.network_key("192.0.2.0/24")], self.upstream.networks
        )
        self.assertEqual(
            "private",
            self.client.get("/api/access", headers={"Origin": ORIGIN}).json()[
                "mode"
            ],
        )

    def test_a_request_for_another_host_opens_no_search(self):
        response = self.client.post(
            NATIVE_PUBLIC_PREFIX + "/api/session",
            headers={**self.headers, "Host": "other.example.test"},
            json={},
        )
        self.assertEqual(421, response.status_code)
        self.assertFalse(self.store.items)

    def test_mixed_public_route_version_is_an_explicit_rejection(self):
        path = NATIVE_PUBLIC_PREFIX.replace("/v1", "/v2") + "/api/access"
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(409, response.status_code)
        self.assertEqual(
            {"error": {"code": "public_entry_contract_changed"}},
            response.json(),
        )


class RawWebBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_origin_and_identity_reject_before_body_and_session_work(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / "edge-key"
            secret.write_text("1" * 64 + "\n")
            secret.chmod(0o600)
            store, upstream = Sessions(), FakeUpstream()
            app = create_app(
                replace(SETTINGS, edge_secret_file=secret), upstream, store
            )
            cases = (
                ([(b"origin", b"https://evil.example")], 403, 0),
                ([(b"origin", ORIGIN.encode())], 401, 1),
                ([(b"origin", ORIGIN.encode())] * 2, 400, 0),
            )
            for headers, status, authentication_calls in cases:
                sent = []

                async def unread():
                    self.fail("Body read before origin/identity rejection")

                async def send(message: dict[str, Any]):
                    sent.append(message)

                scope = {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/session",
                    "headers": headers,
                    "query_string": b"",
                }
                with patch.object(
                    app.identity,
                    "authenticate",
                    wraps=app.identity.authenticate,
                ) as authenticate:
                    await app(scope, unread, send)
                self.assertEqual(sent[0]["status"], status)
                self.assertEqual(authenticate.call_count, authentication_calls)
            self.assertEqual(store.items, {})
            self.assertEqual(upstream.calls, [])

    async def test_replay_replaces_headers_and_reject_keeps_its_own_envelope(
        self,
    ):
        sent, received = [], []
        incoming = iter(
            [
                {"type": "http.request", "body": b"{}"},
                {"type": "http.disconnect"},
            ]
        )
        original = [
            (b"cache-control", b"public"),
            (b"x-content-type-options", b"fixture"),
            (b"fixture", b"retained"),
        ]

        async def receive():
            return next(incoming)

        async def send(message: dict[str, Any]):
            sent.append(message)

        async def downstream(
            scope: dict[str, Any],
            replay: Callable[[], Awaitable[dict[str, Any]]],
            send: Callable[[dict[str, Any]], Awaitable[None]],
        ):
            received.extend([await replay(), await replay()])
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": list(original),
                }
            )

        app = WebBoundary(
            downstream, SETTINGS, EdgeIdentity(), routes={"/healthz": "health"}
        )
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/healthz",
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", b"2"),
            ],
        }
        await app(scope, receive, send)
        self.assertEqual(
            received,
            [
                {"type": "http.request", "body": b"{}", "more_body": False},
                {"type": "http.disconnect"},
            ],
        )
        self.assertEqual(
            sent[0]["headers"][:3],
            [
                (b"fixture", b"retained"),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        )
        sent.clear()
        scope["headers"] = [(b"content-type", b"text/plain")]

        async def unread():
            self.fail("Body read before media-type rejection")

        await app(scope, unread, send)
        self.assertEqual(sent[0]["status"], 415)
        self.assertNotIn(b"retry-after", dict(sent[0]["headers"]))
        self.assertNotIn(b"x-content-type-options", dict(sent[0]["headers"]))
        self.assertEqual(
            json.loads(sent[1]["body"]), {"error": {"code": "json_required"}}
        )
