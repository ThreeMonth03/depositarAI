"""Check session extensions in both stores and the deadlines on reload."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from depositarai.api.conversation.wire.types import SearchState
from depositarai.website_backend import redis_scripts, sessions
from depositarai.website_backend.public_reply import public_reply
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.session_limits import WARNING_SECONDS
from depositarai.website_backend.session_status import (
    change_session,
    session_status,
)
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
)
from depositarai.website_backend.sessions import encode_session as _encode
from depositarai.website_backend.trace import SearchTrace
from tests.support.web_support import SETTINGS

from .fixtures import Upstream


class RedisCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_extension_at_expiry_keeps_the_search(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, search = await store.open(None)
        search.advance_turn()
        store.clock = mock.Mock(side_effect=[1799.9999, 1800, 1801, 1802])
        await store.extend(token, None, 0)
        store.clock = lambda: 1802
        self.assertIs(search, await store.read(token, None))
        self.assertEqual(1, search.extensions)

    async def test_extension_counts_only_live_searches_in_memory(self):
        now = 0
        store = sessions.Sessions(capacity=4, clock=lambda: now)
        token, search = await store.open(None)
        search.advance_turn()
        now = 1700
        await store.open(None)
        third, _ = await store.open(None)
        _, old = await store.open(None)
        old.expires = now
        before = _encode(search), search.expires, search.expires_at_ms
        keys = set(store.items)
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await store.extend(token, None, 0)
        self.assertEqual(
            before, (_encode(search), search.expires, search.expires_at_ms)
        )
        self.assertEqual(keys, set(store.items))
        store.items[third].expires = now
        await store.extend(token, None, 0)
        self.assertEqual(1, search.extensions)

    async def test_redis_refuses_without_retrying_at_capacity(self):
        store = RedisSessions("fixture", "fixture", capacity=4)
        self.addAsyncCleanup(store.close)
        raw = _encode(Session(expires=0, version=1), shared=True)
        script = mock.AsyncMock(
            side_effect=[[raw, None, None, 999999, 60000, b"0"], -3]
        )
        with (
            mock.patch.object(store, "_script", script),
            self.assertRaisesRegex(SessionError, "session_capacity") as error,
        ):
            await store.extend("a" * 43, None, 0)
        self.assertEqual(429, error.exception.status)
        self.assertEqual(2, script.await_count)
        self.assertEqual(4, script.await_args.args[-1])

    async def test_extension_is_once_per_warning_and_keeps_the_turn(self):
        now = 0
        store = sessions.Sessions(clock=lambda: now)
        token, session = await store.open("owner")
        session.state = SearchState(topic="水質")
        session.advance_turn()
        session.remember_search()
        session.admitted_attempts.add("a" * 32)
        session.reply_expires = 1799.5
        session.saved_reply = SavedReply(
            revision="a", result={}, context_used={}
        )
        with self.assertRaisesRegex(SessionError, "session_changed"):
            await store.extend(token, "owner", 0)
        for count in range(5):
            now = session.expires - 1
            expiry = session.expires_at_ms
            for _ in range(2):
                result = await store.extend(token, "owner", count)
                self.assertEqual(count + 1, result.extensions)
            self.assertEqual(expiry + 1800000, session.expires_at_ms)
            scope = store.score_session(session)
            assert scope is not None
            self.assertEqual(session.expires_at_ms - 1000, scope.expires_at_ms)
            self.assertEqual(now + 1801, session.expires)
            self.assertEqual(1, session.version)
            self.assertEqual({"a" * 32}, session.admitted_attempts)
        self.assertIsNone(session.saved_reply)
        self.assertEqual(3 * 3600, session.expires)
        now = session.expires - 1
        for count in (0, 5):
            with self.assertRaisesRegex(SessionError, "session_changed"):
                await store.extend(token, "owner", count)
        now += 1
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.extend(token, "owner", 4)

    async def test_extension_requires_an_idle_owned_search(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open("owner")
        session.expires = 1
        with self.assertRaisesRegex(SessionError, "session_changed"):
            await store.extend(token, "owner", 0)
        session.advance_turn()
        with self.assertRaisesRegex(SessionError, "session_changed"):
            await store.extend(token, "owner", 1)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.extend(token, "other", 0)
        session.busy = True
        with self.assertRaisesRegex(SessionError, "session_busy"):
            await store.extend(token, "owner", 0)
        session.busy = False
        await store.clear(token, "owner", lambda _: {})
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.extend(token, "owner", 0)

    async def test_two_tabs_and_lost_reply_use_the_same_redis_extension(self):
        store = RedisSessions("fixture", "fixture", clock=lambda: 100.0)
        self.addAsyncCleanup(store.close)
        token = "a" * 43
        session = Session(expires=0, version=1)
        raw = _encode(session, shared=True)
        old = [raw, None, None, 999999, 500, b"0"]
        session.extensions = 1
        extended = [
            _encode(session, shared=True),
            None,
            None,
            2799999,
            1800500,
            b"1",
        ]
        script = mock.AsyncMock(side_effect=[old, 0, extended, extended])
        with mock.patch.object(store, "_script", script):
            for _ in range(2):
                result = await store.extend(token, None, 0)
                self.assertEqual(1, result.extensions)
                self.assertEqual(1900.5, result.expires)
        self.assertEqual(4, script.await_count)
        command, keys, before, after, warning, added, capacity = (
            script.await_args_list[1].args
        )
        self.assertEqual(redis_scripts.EXTEND, command)
        self.assertEqual(6, len(keys))
        self.assertEqual(raw, before)
        self.assertEqual(raw, extended[0])
        self.assertEqual(1, after)
        self.assertEqual((120000, 1800000), (warning, added))
        self.assertEqual(store.capacity, capacity)

    async def test_reset_between_the_redis_read_and_the_write_wins(self):
        store = RedisSessions("fixture", "fixture", clock=lambda: 100.0)
        self.addAsyncCleanup(store.close)
        raw = _encode(Session(expires=0, version=1), shared=True)
        with (
            mock.patch.object(
                store,
                "_script",
                side_effect=[[raw, None, None, 999999, 1, b"0"], -1],
            ),
            self.assertRaisesRegex(SessionError, "session_expired"),
        ):
            await store.extend("a" * 43, None, 0)

    async def test_extension_boundary_includes_the_first_warning_second(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.advance_turn()
        store.clock = lambda: session.expires - WARNING_SECONDS
        extended = await store.extend(token, None, 0)
        self.assertEqual(1, extended.extensions)

    async def test_redis_expiry_during_the_read_prevents_extension(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        raw = _encode(Session(0, version=1), shared=True)
        store.clock = mock.Mock(side_effect=[100, 101])
        with (
            mock.patch.object(
                store, "_script", return_value=[raw, None, None, 1, 1000, b"0"]
            ),
            self.assertRaisesRegex(SessionError, "session_expired"),
        ):
            await store.extend("a" * 43, None, 0)

    async def test_extension_reply_and_reload_share_the_server_deadline(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.state = SearchState(topic="水質")
        session.advance_turn()
        session.remember_search()
        store.clock = lambda: 1799.5
        request = SimpleNamespace(
            data={"extensions": 0},
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        sink = mock.Mock()
        trace = SearchTrace(SETTINGS, sink)
        session.capture_enabled = True
        session.shared_search_id = "c" * 32
        response = await change_session(request, store, trace)
        sink.extend_reservation.assert_called_once()
        self.assertEqual({"extension"}, response.data.keys())
        self.assertEqual(
            {"extensions": 1, "expires_in": 1800.5},
            response.data["extension"],
        )
        status = await session_status(request, store, trace, Upstream())
        resume = status.data["resume"]
        self.assertEqual(1, resume["extensions"])
        old = public_reply("sessionStatus", status.data, request=request)
        self.assertNotIn("extensions", old["resume"])
        request.headers["Accept"] = "application/json; depositar-session=2"
        new = public_reply("sessionStatus", status.data, request=request)
        self.assertEqual(1, new["resume"]["extensions"])
        self.assertEqual(1800.5, resume["expires_in"])
        self.assertEqual(1, resume["version"])
        self.assertEqual(1, resume["searches"][0]["version"])
        self.assertEqual("水質", resume["searches"][0]["state"]["topic"])
        self.assertEqual(store.max_turns, resume["max_turns"])

    async def test_resume_keeps_the_search_before_a_text_reply(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.state = SearchState(topic="rain")
        session.advance_turn()
        session.remember_search()
        session.state = SearchState(topic="wind")
        session.advance_turn()
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        status = await session_status(
            request, store, SearchTrace(SETTINGS, None), Upstream()
        )
        resume = status.data["resume"]
        self.assertEqual(0, resume["extensions"])
        self.assertEqual(2, resume["version"])
        self.assertEqual("rain", resume["searches"][0]["state"]["topic"])

    async def test_reload_and_extension_reject_an_elapsed_deadline(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.advance_turn()
        request = SimpleNamespace(
            data={"extensions": 0},
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        trace = SearchTrace(SETTINGS, None)
        store.clock = mock.Mock(side_effect=[1799, 1799, 1800])
        with self.assertRaisesRegex(SessionError, "session_expired") as error:
            await session_status(request, store, trace, Upstream())
        self.assertEqual(410, error.exception.status)
        store.clock = mock.Mock(side_effect=[1799, 3600])
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await change_session(request, store, trace)

    async def test_text_reply_without_history_has_a_server_deadline(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.advance_turn()
        store.clock = lambda: 1799
        await store.extend(token, None, 0)
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        status = await session_status(
            request, store, SearchTrace(SETTINGS, None), Upstream()
        )
        old = public_reply("sessionStatus", status.data, request=request)
        self.assertNotIn("resume", old)
        request.headers["Accept"] = "application/json; depositar-session=2"
        new = public_reply("sessionStatus", status.data, request=request)
        self.assertEqual(
            {
                "version": 1,
                "extensions": 1,
                "expires_in": 1801,
                "max_turns": store.max_turns,
                "searches": [],
            },
            new["resume"],
        )

    async def test_reload_uses_the_memory_store_clock(self):
        store = sessions.Sessions(clock=lambda: 100.0)
        token, session = await store.open(None)
        session.state = SearchState(topic="水質")
        session.advance_turn()
        session.remember_search()
        store.clock = lambda: session.expires - 12.5
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        with mock.patch("time.time", return_value=2_000_000_000):
            response = await session_status(
                request, store, SearchTrace(SETTINGS, None), Upstream()
            )
        self.assertEqual(12.5, response.data["resume"]["expires_in"])

    async def test_reload_uses_redis_lifetime_across_clock_offsets(self):
        path = Path(__file__).with_name("fixtures") / "previous_search.json"
        saved = json.loads(path.read_text())
        raw = json.dumps(saved["session"]).encode()
        store = RedisSessions("fixture", "fixture", clock=lambda: 100.0)
        self.addAsyncCleanup(store.close)
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + "a" * 43}),
            scope={"state": {"owner": None}},
        )
        expiry = 1_800_000_000_000
        record = [raw, None, None, expiry, 12345, b"0"]
        with mock.patch.object(store, "_script", return_value=record):
            for offset in (-3600, 3600):
                with (
                    self.subTest(offset=offset),
                    mock.patch(
                        "time.time", return_value=expiry / 1000 + offset
                    ),
                ):
                    response = await session_status(
                        request, store, SearchTrace(SETTINGS, None), Upstream()
                    )
                    resume = response.data["resume"]
                    self.assertAlmostEqual(12.345, resume["expires_in"])
                    self.assertEqual(1, resume["searches"][0]["version"])
                    session = await store.read("a" * 43, None)
                    self.assertEqual(expiry, session.expires_at_ms)

    async def test_nonpositive_redis_lifetime_ends_the_session(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        raw = _encode(Session(0), shared=True)
        for ttl in (-1, -2, 0):
            with (
                self.subTest(ttl=ttl),
                mock.patch.object(
                    store,
                    "_script",
                    return_value=[raw, None, None, 0, ttl, b"0"],
                ),
                self.assertRaisesRegex(
                    SessionError, "session_expired"
                ) as error,
            ):
                await store.read("a" * 43, None)
            self.assertEqual(410, error.exception.status)
