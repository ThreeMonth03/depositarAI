"""Check the choice of store for consent and trace allowances."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import httpx
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.website_backend.app import create_app
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.sessions import Session, SessionError
from depositarai.website_backend.stores import capture_store, session_store
from depositarai.website_backend.visitor_data import Operator
from tests.support.private_files import private_text
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    FakeUpstream,
    public_headers,
)
from tests.trace.fixtures import NOTICE_VERSION


class PublicTraceStoreTests(unittest.IsolatedAsyncioTestCase):
    def test_a_shared_search_ends_with_the_website_not_the_redis_store(self):
        with tempfile.TemporaryDirectory() as directory:
            options = self.settings(Path(directory))
            ordinary = session_store(options)
            self.assertIsInstance(ordinary, RedisSessions)
            shared = capture_store(options, ordinary)
            token = shared.create(capture=True)
            shared.get(token).message = "private question"
            self.assertNotIn(token, ordinary.items)
            restarted = capture_store(options, ordinary)
            with self.assertRaises(SessionError):
                restarted.get(token)
            self.assertIs(
                ordinary,
                capture_store(replace(options, trace_root=None), ordinary),
            )

    def test_partial_redis_settings_cannot_silently_use_local_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            configured = self.settings(Path(directory))
            for missing in (
                "session_redis_host",
                "session_redis_password_file",
            ):
                with (
                    self.subTest(missing=missing),
                    self.assertRaisesRegex(ValueError, "session store"),
                ):
                    session_store(replace(configured, **{missing: None}))

    def settings(self, root):
        key = private_text(root / "edge-key", "d" * 64)
        password = private_text(root / "password", "f" * 64)
        private_text(root / "trace-allowance-key", "a" * 64 + "\n")
        return replace(
            SETTINGS,
            notice_root=root,
            operator=Operator("Example Operator", "privacy@example.test"),
            edge_secret_file=key,
            trace_root=root / "traces",
            session_redis_host="redis.invalid",
            session_redis_password_file=password,
        )

    async def test_verified_owner_keeps_the_redis_admission_key(self):
        with tempfile.TemporaryDirectory() as directory:
            store = session_store(self.settings(Path(directory)))
            self.addAsyncCleanup(store.close)
            owner = "guest:" + "a" * 64
            ordinary = Session(0, owner=store._identity(owner))
            recorded = Session(0, owner=owner)
            self.assertNotEqual(ordinary.owner, recorded.owner)
            self.assertEqual(
                store.client_key(ordinary),
                store.client_key(recorded, owner=owner),
            )

    async def test_allowance_uses_operator_key_separate_from_redis_password(
        self,
    ):
        async def claim(settings):
            store = session_store(settings)
            try:
                with mock.patch.object(
                    store, "_script", return_value=1
                ) as write:
                    await store.claim_trace_slot("192.0.2.0/24")
                return write.call_args.args[1:3]
            finally:
                await store.close()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = self.settings(root)
            original = await claim(settings)
            settings.session_redis_password_file.write_text("e" * 64)
            self.assertEqual(original, await claim(settings))
            (root / "trace-allowance-key").write_text("b" * 64)
            self.assertNotEqual(original, await claim(settings))

    async def test_public_session_store_outage_keeps_ordinary_failure(self):
        upstream = FakeUpstream()
        with tempfile.TemporaryDirectory() as directory:
            settings = self.settings(Path(directory))
            store = session_store(settings)
            self.addAsyncCleanup(store.close)
            transport = httpx.ASGITransport(
                app=create_app(settings, upstream, store)
            )
            with mock.patch.object(
                store.redis,
                "execute_command",
                side_effect=RedisTimeoutError,
            ) as redis:
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url=ORIGIN,
                    headers=public_headers(),
                ) as client:
                    plain = await client.post("/api/session", json={})
                    opted = await client.post(
                        "/api/session",
                        json={
                            "capture": True,
                            "consent_version": NOTICE_VERSION,
                        },
                    )
        self.assertEqual(503, plain.status_code, plain.text)
        self.assertEqual(plain.status_code, opted.status_code, opted.text)
        self.assertEqual(
            {"code": "session_store_unavailable"}, plain.json()["error"]
        )
        self.assertEqual(redis.call_count, 2)
        self.assertEqual(plain.json(), opted.json())
        self.assertEqual(
            plain.headers["Retry-After"], opted.headers["Retry-After"]
        )
        self.assertEqual(upstream.calls, [])

    async def test_redis_allowance_command_rejection_is_capture_specific(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = self.settings(Path(directory))
            store = session_store(settings)
            self.addAsyncCleanup(store.close)
            with mock.patch.object(
                store.redis, "execute_command", side_effect=ResponseError
            ):
                with self.assertRaises(SessionError) as rejected:
                    await store.claim_trace_slot("192.0.2.0/24")
                self.assertEqual(
                    "capture_unavailable", rejected.exception.code
                )
