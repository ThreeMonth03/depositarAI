"""Check claim ownership, lost replies and cancellation during release."""

import asyncio
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import httpx
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.admission import ConcurrencyLimit
from depositarai.http_server.request_audit import RequestAudit
from depositarai.website_backend import redis_scripts, sessions
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.session_status import session_status
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
    decode_session,
)
from depositarai.website_backend.sessions import encode_session as _encode
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import observe_website_turn
from depositarai.website_backend.upstream import UpstreamError
from tests.support.web_support import SETTINGS, FakeUpstream

from .fixtures import Upstream, lose_reply, previous_release


class ClaimTests(unittest.IsolatedAsyncioTestCase):
    """Pause the real turn at the Redis command boundary."""

    def setUp(self):
        self.store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(self.store.close)
        self.raw = _encode(Session(0), shared=True)
        self.claim: bytes | None = None
        self.ledger: bytes | None = None
        self.released = []
        self.releasing = asyncio.Event()
        self.resume_release = asyncio.Event()
        self.resume_release.set()
        self.snapshot = None
        self.store.redis.execute_command = self.command
        self.other = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(self.other.close)
        self.other.redis.execute_command = self.command
        self.trace_sink = mock.Mock()
        self.trace = SearchTrace(SETTINGS, self.trace_sink)
        self.events = mock.Mock()
        self.slots = ConcurrencyLimit(2)

    async def command(self, command, *args):
        if command == "GET":
            return self.snapshot
        self.assertEqual(command, "EVAL")
        script, count, *values = args
        return await self.script(script, values[:count], *values[count:])

    async def script(self, script, keys, *args):
        if script == redis_scripts.READ_TURN:
            return [self.raw, self.claim, self.ledger, 999999, 60000, b"0"]
        if script == redis_scripts.CLAIM:
            return self.claim_turn(*args)
        if script == redis_scripts.UPDATE:
            if self.claim != args[2].encode():
                return -1
            if self.raw != args[0]:
                return 0
            self.raw = args[1]
            self.ledger = None
            return 1
        if script == redis_scripts.SAVE_SNAPSHOT:
            self.assertEqual(self.claim, args[0].encode())
            self.snapshot = args[1]
            return 1
        if script == redis_scripts.TAKE_HELP:
            return None
        self.assertEqual(script, redis_scripts.RELEASE)
        self.releasing.set()
        await self.resume_release.wait()
        return self.release_turn(*args)

    def release_turn(self, claim, attempt, *_):
        self.released.append(claim.encode())
        if self.claim != claim.encode():
            return
        if attempt and self.ledger:
            previous = self.ledger.removesuffix(attempt.encode() + b":")
            self.ledger = previous if previous.count(b":") > 1 else None
        self.claim = None

    def claim_turn(self, *args):
        if self.claim:
            return 2
        attempt = args[4].encode() + b":"
        seen = self.ledger or f"{args[3]}:".encode()
        if b":" + attempt in seen:
            return 3
        if args[4] and args[6]:
            self.ledger = seen + attempt
        self.claim = args[1].encode()
        return [0, 999999]

    async def turn(
        self,
        upstream,
        name,
        *,
        attempt=None,
        store=None,
        version=0,
        query="水質",
        edit=None,
    ):
        headers = {"Authorization": "Bearer " + "a" * 43}
        if attempt:
            headers["X-Search-Turn"] = f"v2:{version}:" + attempt
        request = SimpleNamespace(
            data={
                "version": version,
                **({"edit": edit} if edit else {"query": query}),
            },
            headers=httpx.Headers(headers),
            scope={
                "state": {
                    "owner": None,
                    "request_id": name,
                    "access": SimpleNamespace(network=None),
                }
            },
        )
        return await observe_website_turn(
            request,
            upstream,
            store or self.store,
            store or self.store,
            self.slots,
            self.trace,
            "b" * 40,
            self.events,
        )

    @staticmethod
    def lookup(attempt):
        token = "a" * 43
        return SimpleNamespace(
            headers=httpx.Headers(
                {
                    "Authorization": "Bearer " + token,
                    "X-Search-Turn": f"v2:0:{attempt}",
                }
            ),
            scope={"state": {"owner": None}},
        )

    async def test_failed_snapshot_write_is_audited_on_a_successful_turn(
        self,
    ):
        self.store.redis.execute_command = lose_reply(
            self.command, redis_scripts.SAVE_SNAPSHOT, after=False
        )

        async def app(scope, receive, send):
            reply = await self.turn(Upstream(), "first", attempt="a" * 32)
            await send(
                {
                    "type": "http.response.start",
                    "status": reply.status_code,
                    "headers": [],
                }
            )

        audit = RequestAudit(app, {}, lambda _: self.fail("recovered"))
        with self.assertLogs("depositar.abuse", "INFO") as logs:
            await audit(
                {"type": "http", "path": "/api/turn"}, None, mock.AsyncMock()
            )
        events = [json.loads(row.getMessage()) for row in logs.records]
        self.assertEqual(
            ["redis_health", "request"], [row["event"] for row in events]
        )
        self.assertEqual(200, events[0]["status"])
        self.assertIsNone(self.claim)
        self.assertIsNone(self.snapshot)

    async def test_lost_snapshot_read_does_not_hide_a_committed_reply(self):
        upstream = Upstream()
        attempt = "a" * 32
        sent = await self.turn(upstream, "first", attempt=attempt)
        reads = 0

        async def lose_second_read(*args):
            nonlocal reads
            if args[0] == "GET":
                reads += 1
                if reads == 2:
                    raise RedisTimeoutError
            return await self.command(*args)

        self.other.redis.execute_command = lose_second_read
        found = await session_status(
            self.lookup(attempt), self.other, self.trace, upstream
        )
        self.assertEqual(sent.data["result"], found.data["result"])
        self.assertEqual(1, len(upstream.calls))

    async def test_a_reply_is_read_only_under_its_own_search_key(self):
        self.other.redis.execute_command = mock.AsyncMock(return_value=None)
        self.assertIsNone(await self.other._read_snapshot("search", "reply"))
        self.other.redis.execute_command.assert_awaited_once_with(
            "GET", "search:reply:reply"
        )

    async def test_a_count_needs_the_same_catalog_before_and_after(self):
        upstream = Upstream()
        upstream.turn = mock.AsyncMock(
            return_value=TurnResponse(
                status="ok",
                reason="catalog_count",
                message="1 dataset",
                state=SearchState(),
                revision="b" * 40,
            )
        )
        snapshot = ("b" * 64, "c" * 64)
        upstream.catalog_snapshot = mock.AsyncMock(return_value=snapshot)
        attempt = "a" * 32
        await self.turn(upstream, "first", attempt=attempt)
        saved = await self.other._read_snapshot("key", attempt)
        self.assertEqual(snapshot, saved.count_snapshot)
        self.assertEqual(2, upstream.catalog_snapshot.await_count)

    async def test_only_a_count_reads_the_catalog_twice(self):
        upstream = Upstream()
        snapshot = mock.AsyncMock(return_value=("b" * 64, "c" * 64))
        upstream.catalog_snapshot = snapshot
        await self.turn(upstream, "first", attempt="a" * 32)
        snapshot.assert_awaited_once()

    async def test_a_turn_without_an_attempt_still_runs(self):
        response = await self.turn(Upstream(), "first")
        self.assertEqual(200, response.status_code)

    async def test_a_reply_that_nobody_can_read_is_not_gone(self):
        upstream = Upstream()
        attempt = "a" * 32
        sent = await self.turn(upstream, "first", attempt=attempt)
        for error in (RedisTimeoutError(), ResponseError("LOADING")):

            async def fail_read(*args, error=error):
                if args[0] == "GET":
                    raise error
                return await self.command(*args)

            self.other.redis.execute_command = fail_read
            with (
                self.subTest(error=error),
                self.assertRaises(SessionError) as failed,
            ):
                await session_status(
                    self.lookup(attempt), self.other, self.trace, upstream
                )
            self.assertEqual(
                (503, "session_store_unavailable"),
                (failed.exception.status, failed.exception.code),
            )
        self.other.redis.execute_command = self.command
        found = await session_status(
            self.lookup(attempt), self.other, self.trace, upstream
        )
        self.assertEqual(sent.data["result"], found.data["result"])

    async def test_crash_between_commit_and_reply_keeps_the_search(self):
        upstream = Upstream()
        attempt = "a" * 32
        self.store.redis.execute_command = lose_reply(
            self.command,
            redis_scripts.SAVE_SNAPSHOT,
            after=False,
            error=asyncio.CancelledError,
        )
        # A dead worker cannot run the lease release in its finally block.
        with (
            mock.patch.object(self.store, "_release_claim"),
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.turn(upstream, "first", attempt=attempt)
        self.assertIsNotNone(self.claim)
        self.assertIsNone(self.snapshot)
        committed = decode_session(self.raw)
        self.assertEqual(1, committed.version)
        self.assertEqual(attempt, committed.last_attempt)
        self.assertEqual(self.claim.decode(), committed.snapshot_id)
        lookup = self.lookup(attempt)
        with self.assertRaises(SessionError) as busy:
            await session_status(lookup, self.other, self.trace, upstream)
        self.assertEqual(
            (429, "busy"), (busy.exception.status, busy.exception.code)
        )

        self.claim = None  # The lease expires.
        found = await session_status(lookup, self.other, self.trace, upstream)
        self.assertEqual({"status": "committed", "version": 1}, found.data)
        duplicate = await self.turn(
            upstream, "repeat", attempt=attempt, store=self.other
        )
        self.assertEqual(409, duplicate.status_code)
        self.assertEqual("session_changed", duplicate.data["error"]["code"])
        self.assertEqual(1, len(upstream.calls))

        edited = await self.turn(
            upstream,
            "next",
            version=1,
            attempt="b" * 32,
            query="只要 CSV",
            store=self.other,
        )
        self.assertEqual(200, edited.status_code)
        self.assertEqual(2, edited.data["version"])
        state = edited.data["result"]["state"]
        self.assertEqual("河川水質", state["topic"])
        self.assertEqual(["CSV"], state["formats"]["include"])
        self.assertEqual(2, len(upstream.calls))
        self.assertEqual(
            committed.state.model_dump(), upstream.calls[1]["state"]
        )

    async def test_a_previous_release_search_accepts_a_year_edit(self):
        attempt = "2" * 32
        self.raw, self.snapshot = previous_release(
            attempt,
            {
                "topic": "water",
                "formats": {"include": ["CSV"]},
                "time": {"start": "2021", "end": "2021"},
            },
        )
        upstream = Upstream()
        saved = await session_status(
            self.lookup(attempt), self.other, self.trace, upstream
        )
        edit = {
            "op": "update",
            "id": saved.data["condition_editor"]["ids"]["time"],
            "value": {"group": "time", "start_year": 2024, "end_year": 2024},
        }
        reply = await self.turn(
            upstream, "edit", version=1, attempt="b" * 32, edit=edit
        )
        self.assertEqual(200, reply.status_code, reply.data)
        self.assertEqual(2, reply.data["version"])
        state = decode_session(self.raw).state
        self.assertEqual(state.model_dump(), reply.data["result"]["state"])
        self.assertEqual("water", state.topic)
        self.assertEqual(["CSV"], state.formats.include)
        self.assertEqual("2024-01-01", state.time.start)
        self.assertEqual("2024-12-31", state.time.end)

    async def test_committed_without_a_reply_in_both_stores(self):
        attempt = "a" * 32
        token = "a" * 43
        memory = sessions.Sessions()
        record = Session(
            expires=memory.clock() + memory.ttl,
            version=1,
            last_attempt=attempt,
            state=SearchState(topic="水質"),
        )
        memory.items[token] = record
        # Redis published the snapshot ID before the optional reply.
        self.raw = _encode(replace(record, snapshot_id="c" * 32), shared=True)
        lookup = self.lookup(attempt)
        for store in (memory, self.other):
            with self.subTest(store=type(store).__name__):
                upstream = FakeUpstream()
                found = await session_status(
                    lookup, store, self.trace, upstream
                )
                self.assertEqual(
                    {"status": "committed", "version": 1}, found.data
                )
                repeat = await self.turn(
                    upstream, "repeat", attempt=attempt, store=store
                )
                self.assertEqual(409, repeat.status_code)
                self.assertEqual(
                    "session_changed", repeat.data["error"]["code"]
                )
                self.assertEqual([], upstream.calls)
                following = await self.turn(
                    upstream,
                    "next",
                    version=1,
                    attempt="b" * 32,
                    query="只要 CSV",
                    store=store,
                )
                self.assertEqual(200, following.status_code)
                self.assertEqual(2, following.data["version"])
                (sent,) = upstream.calls
                self.assertEqual("水質", sent["state"]["topic"])
                self.assertEqual("只要 CSV", sent["query"])

    async def test_only_four_attempts_can_be_reconciled_together(self):
        store = sessions.Sessions()
        token, session = await store.open(None)
        session.advance_turn()
        session.last_attempt = "d" * 32
        attempts = [f"0:{key * 32}" for key in "abcde"]
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        request.headers["X-Search-Turn"] = ",".join(attempts[:4])
        result = await session_status(request, store, self.trace, Upstream())
        self.assertEqual("committed", result.data["status"])
        request.headers["X-Search-Turn"] = ",".join(attempts)
        with self.assertRaises(SessionError) as error:
            await session_status(request, store, self.trace, Upstream())
        self.assertEqual(422, error.exception.status)

    async def test_only_the_sending_attempt_can_read_help_once(self):
        store = sessions.Sessions(clock=lambda: 0)
        token, session = await store.open(None)
        session.state = SearchState(topic="rain")
        attempt = "b" * 32
        async with store.turn(token, 0, None, attempt=attempt) as turn:
            turn.upstream_busy = True
            turn.help_reply = (
                attempt,
                SavedReply(revision="a", result={}, context_used={}),
            )
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": None}},
        )
        request.headers["X-Search-Turn"] = f"0:{'c' * 32},0:{attempt}"
        other = await session_status(request, store, self.trace, Upstream())
        self.assertEqual(204, other.status_code)
        self.assertEqual("not_admitted", other["X-Search-Turn-Status"])
        request.headers["X-Search-Turn"] = f"0:{attempt}"
        reply = await session_status(request, store, self.trace, Upstream())
        self.assertEqual(
            session.state.model_dump(), reply.data["result"]["state"]
        )
        again = await session_status(request, store, self.trace, Upstream())
        self.assertEqual(204, again.status_code)
        self.assertNotIn("X-Search-Turn-Status", again)

    async def test_charged_busy_stays_fenced_across_workers(self):
        attempt = "a" * 32
        upstream = Upstream()
        upstream.error = UpstreamError(429, charged=True)
        upstream.resume.clear()
        task = asyncio.create_task(
            self.turn(upstream, "first", attempt=attempt)
        )
        try:
            await upstream.entered.wait()
            with self.assertRaisesRegex(SessionError, "busy"):
                await self.other.reconcile("a" * 43, None, 0, [attempt])
        finally:
            upstream.resume.set()
            response = await task
        self.assertEqual(429, response.status_code)
        self.assertTrue(response.charged)
        _, status, _ = await self.other.reconcile("a" * 43, None, 0, [attempt])
        self.assertEqual("failed", status)
        duplicate = await self.turn(
            upstream, "second", attempt=attempt, store=self.other
        )
        self.assertEqual(409, duplicate.status_code)
        self.assertEqual("attempt_failed", duplicate.data["error"]["code"])
        self.assertEqual(1, len(upstream.calls))

    async def test_a_question_that_met_a_failed_store_can_be_sent_again(self):
        """The page asks first, and gets the proof that nothing ran."""
        attempt = "a" * 32
        for script in (redis_scripts.READ_TURN, redis_scripts.CLAIM):
            with self.subTest(script=script):
                self.raw = _encode(Session(0), shared=True)
                self.ledger = None
                self.store.redis.execute_command = lose_reply(
                    self.command, script, after=False
                )
                upstream = Upstream()
                refused = await self.turn(upstream, "first", attempt=attempt)
                self.assertEqual(503, refused.status_code)
                self.assertEqual(
                    "session_store_unavailable", refused.data["error"]["code"]
                )
                proof = await session_status(
                    self.lookup(attempt), self.other, self.trace, upstream
                )
                self.assertEqual(
                    "not_admitted", proof.headers["X-Search-Turn-Status"]
                )
                again = await self.turn(upstream, "first", attempt=attempt)
                self.assertEqual(200, again.status_code)
                self.assertEqual(1, len(upstream.calls))

    async def test_lost_claim_releases_only_the_lease(self):
        attempt = "a" * 32
        for error in (RedisTimeoutError, RedisConnectionError):
            with self.subTest(error=error):
                self.raw = _encode(Session(0), shared=True)
                self.ledger = None
                upstream = Upstream()
                self.store.redis.execute_command = lose_reply(
                    self.command,
                    redis_scripts.CLAIM,
                    after=True,
                    error=error,
                )
                result = await self.turn(upstream, "first", attempt=attempt)
                self.assertEqual(503, result.status_code)
                self.assertEqual([], upstream.calls)
                self.assertIsNone(self.claim)
                _, status, _ = await self.other.reconcile(
                    "a" * 43, None, 0, [attempt]
                )
                self.assertEqual("failed", status)
                duplicate = await self.turn(
                    upstream, "second", attempt=attempt, store=self.other
                )
                self.assertEqual(409, duplicate.status_code)
                self.assertEqual([], upstream.calls)
                retry = await self.turn(
                    upstream, "next", attempt="b" * 32, store=self.other
                )
                self.assertEqual(200, retry.status_code)

    async def test_lost_claim_cannot_release_a_new_owner(self):
        original = None

        async def replace_lease(*args):
            nonlocal original
            result = await self.command(*args)
            if args[:2] == ("EVAL", redis_scripts.CLAIM):
                original = self.claim
                self.claim = b"newer"
                raise RedisTimeoutError
            return result

        self.store.redis.execute_command = replace_lease
        result = await self.turn(Upstream(), "first", attempt="a" * 32)
        self.assertEqual(503, result.status_code)
        self.assertEqual(b"newer", self.claim)
        self.assertEqual(b"0:" + b"a" * 32 + b":", self.ledger)
        self.assertEqual([original], self.released)

    async def test_cancelled_claim_retains_the_attempt(self):
        attempt = "a" * 32
        self.store.redis.execute_command = lose_reply(
            self.command,
            redis_scripts.CLAIM,
            after=True,
            error=asyncio.CancelledError,
        )
        with self.assertRaises(asyncio.CancelledError):
            await self.turn(Upstream(), "first", attempt=attempt)
        self.assertIsNone(self.claim)
        _, status, _ = await self.other.reconcile("a" * 43, None, 0, [attempt])
        self.assertEqual("failed", status)

    async def test_lost_refund_releases_only_the_refused_attempt(self):
        failed, refused = "a" * 32, "b" * 32
        for after in (False, True):
            with self.subTest(after=after):
                self.ledger = f"0:{failed}:".encode()
                self.store.redis.execute_command = lose_reply(
                    self.command, redis_scripts.RELEASE, after=after
                )
                upstream = Upstream()
                upstream.error = UpstreamError(429)
                result = await self.turn(upstream, "first", attempt=refused)
                self.assertEqual(429, result.status_code)
                self.assertIsNone(self.claim)
                self.assertEqual(f"0:{failed}:".encode(), self.ledger)
                _, status, _ = await self.other.reconcile(
                    "a" * 43, None, 0, [refused]
                )
                self.assertEqual("not_admitted", status)

    async def test_refund_retry_cannot_release_a_new_owner(self):
        async def replace_lease(*args):
            result = await self.command(*args)
            if args[:2] == ("EVAL", redis_scripts.RELEASE):
                self.claim = b"newer"
                self.ledger = b"0:" + b"b" * 32 + b":"
            return result

        self.store.redis.execute_command = lose_reply(
            replace_lease,
            redis_scripts.RELEASE,
            after=True,
            error=RedisConnectionError,
        )
        upstream = Upstream()
        upstream.error = UpstreamError(429)
        result = await self.turn(upstream, "first", attempt="a" * 32)
        self.assertEqual(429, result.status_code)
        self.assertEqual(b"newer", self.claim)
        self.assertEqual(b"0:" + b"b" * 32 + b":", self.ledger)
        self.assertEqual(2, len(self.released))
        self.assertEqual(self.released[0], self.released[1])

    async def test_lost_release_after_commit_keeps_the_reply(self):
        attempt = "a" * 32
        self.store.redis.execute_command = lose_reply(
            self.command, redis_scripts.RELEASE, after=False
        )
        result = await self.turn(Upstream(), "first", attempt=attempt)
        self.assertEqual(200, result.status_code)
        self.assertIsNone(self.claim)
        _, status, reply = await self.other.reconcile(
            "a" * 43, None, 0, [attempt]
        )
        self.assertEqual("committed", status)
        self.assertEqual(result.data["result"], reply.result)

    async def test_release_stops_after_one_retry(self):
        async def unavailable(command, script, count, *values):
            if script == redis_scripts.RELEASE:
                self.released.append(values[count].encode())
                raise RedisTimeoutError
            return await self.command(command, script, count, *values)

        self.store.redis.execute_command = unavailable
        upstream = Upstream()
        upstream.error = UpstreamError(429, charged=True)
        result = await self.turn(upstream, "first", attempt="a" * 32)
        self.assertEqual(503, result.status_code)
        self.assertIsNotNone(self.claim)
        self.assertEqual([self.claim, self.claim], self.released)
        self.assertEqual(b"0:" + b"a" * 32 + b":", self.ledger)

    async def test_lost_update_allows_replay_by_a_second_worker(self):
        attempt = "b" * 32
        for error in (RedisTimeoutError, RedisConnectionError):
            for after in (False, True):
                with self.subTest(error=error, after=after):
                    await self.check_lost_update(attempt, error, after)

    async def test_a_rejected_update_does_not_retry_the_write(self):
        self.store.redis.execute_command = lose_reply(
            self.command,
            redis_scripts.UPDATE,
            after=False,
            error=ResponseError,
        )
        response = await self.turn(Upstream(), "first", attempt="a" * 32)
        self.assertEqual(503, response.status_code)
        self.assertEqual(0, decode_session(self.raw).version)
        self.assertIsNone(self.snapshot)

    async def check_lost_update(self, attempt, error, after):
        self.raw = _encode(Session(0), shared=True)
        self.snapshot = None
        upstream = Upstream()
        self.store.redis.execute_command = lose_reply(
            self.command,
            redis_scripts.UPDATE,
            after=after,
            error=error,
        )
        response = await self.turn(upstream, "first", attempt=attempt)
        session, status, reply = await self.other.reconcile(
            "a" * 43, None, 0, [attempt]
        )
        self.assertEqual(1, len(upstream.calls))
        self.assertEqual(1, session.version)
        self.assertEqual("committed", status)
        self.assertIsNotNone(reply)
        self.assertEqual(200, response.status_code)
        self.assertEqual(response.data["result"], reply.result)

    async def test_timeout_cannot_reclaim_a_replaced_lease(self):
        async def replace_lease(*args):
            if args[:2] == ("EVAL", redis_scripts.UPDATE):
                self.claim = b"newer"
                raise RedisTimeoutError
            return await self.command(*args)

        self.store.redis.execute_command = replace_lease
        response = await self.turn(Upstream(), "first", attempt="a" * 32)
        self.assertEqual(409, response.status_code)
        self.assertEqual(b"newer", self.claim)
        self.assertEqual(0, decode_session(self.raw).version)
        self.assertIsNone(self.snapshot)

    async def test_another_snapshot_cannot_confirm_a_lost_update(self):
        async def replace_snapshot(*args):
            if args[:2] == ("EVAL", redis_scripts.UPDATE):
                current = decode_session(self.raw)
                current.advance_turn()
                current.snapshot_id = "f" * 32
                self.raw = _encode(current, shared=True)
                raise RedisTimeoutError
            return await self.command(*args)

        self.store.redis.execute_command = replace_snapshot
        response = await self.turn(Upstream(), "first", attempt="a" * 32)
        self.assertEqual(409, response.status_code)
        self.assertIsNone(self.snapshot)

    async def test_only_the_winner_commits_a_search_after_lease_loss(self):
        first, second = Upstream(), Upstream()
        first.resume.clear()
        second.resume.clear()
        old = asyncio.create_task(self.turn(first, "old"))
        await first.entered.wait()
        self.claim = None  # The lease expired.
        new = asyncio.create_task(self.turn(second, "new"))
        await second.entered.wait()
        first.resume.set()
        self.assertEqual(409, (await old).status_code)
        second.resume.set()
        self.assertEqual(200, (await new).status_code)
        self.trace_sink.enqueue.assert_not_called()
        lost, saved = [
            call.args[0].fields(False)
            for call in self.events.submit.call_args_list
        ]
        self.assertEqual(409, lost["http_status"])
        self.assertEqual("session_changed", lost["reason"])
        self.assertIsNone(lost["turn_version"])
        self.assertFalse(lost["has_search"])
        self.assertEqual(1, saved["turn_version"])
        self.assertTrue(saved["has_search"])

    async def cancel_during_release(self, *, replace_claim):
        upstream = Upstream()
        upstream.resume.clear()
        self.resume_release.clear()
        task = asyncio.create_task(self.turn(upstream, "old"))
        await upstream.entered.wait()
        original = self.claim
        task.cancel()
        await self.releasing.wait()
        if replace_claim:
            self.claim = b"newer"
        task.cancel()
        await asyncio.sleep(0)
        self.resume_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual([original], self.released)

    async def test_cancellation_before_a_failed_release_is_audited(self):
        entered = asyncio.Event()

        async def fail(*args):
            raise SessionError(503, "session_store_unavailable")

        async def app(scope, receive, send):
            async with self.store.turn("token", 0, None):
                self.store._script = fail
                entered.set()
                await asyncio.Event().wait()

        audit = RequestAudit(app, {}, lambda _: self.fail("recovered"))
        with self.assertLogs("depositar.abuse", "WARNING") as logs:
            task = asyncio.create_task(
                audit({"type": "http", "path": "/"}, None, None)
            )
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        record = json.loads(logs.records[0].getMessage())
        self.assertEqual(record["exception"], "SessionError")

    async def test_failed_release_preserves_cancellation(self):
        self.resume_release.clear()

        async def fail(*args):
            await self.script(*args)
            raise SessionError(503, "store_unavailable")

        self.store._script = fail
        task = asyncio.create_task(
            self.store._release_claim("key", "claim", "", 1)
        )
        await self.releasing.wait()
        task.cancel()
        await asyncio.sleep(0)
        self.resume_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.released, [b"claim"])

    async def test_cancellation_during_release_allows_another_turn(self):
        await self.cancel_during_release(replace_claim=False)
        response = await self.turn(Upstream(), "next")
        self.assertEqual(200, response.status_code)

    async def test_cancelled_release_cannot_free_a_new_claim(self):
        await self.cancel_during_release(replace_claim=True)
        self.assertEqual(b"newer", self.claim)
