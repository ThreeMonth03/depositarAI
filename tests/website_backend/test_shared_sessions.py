"""Run two website servers against a disposable, authenticated Redis."""

import asyncio
import base64
import json
import os
import socket
import tempfile
import unittest
import zlib
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import (
    OutOfMemoryError,
    ResponseError,
)
from redis.exceptions import (
    TimeoutError as RedisTimeoutError,
)

from depositarai.api.conversation.app import _turn_response_data
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_DATASETS,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import (
    TURN_CONTRACT_HEADER,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.results import _card
from depositarai.api.retrieval.schemas import (
    Card,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.admission import ConcurrencyLimit, FairQueue
from depositarai.api.shared.schemas import Feedback
from depositarai.catalog.formats import MAX_EXTENSION_CHARS
from depositarai.conditions.predicates import FORMATS
from depositarai.http_server.request_audit import RequestAudit
from depositarai.secrets import read_secret
from depositarai.website_backend import redis_scripts, redis_sessions, sessions
from depositarai.website_backend.app import _observe_website_turn, create_app
from depositarai.website_backend.public_models import PublicSearch
from depositarai.website_backend.public_reply import browser_turn, public_reply
from depositarai.website_backend.redis_sessions import (
    KEY_PREFIX,
    RedisSessions,
)
from depositarai.website_backend.session_limits import (
    REDIS_MAX_MEMORY,
    SESSION_CAPACITY,
    SNAPSHOT_CAPACITY,
    SNAPSHOT_TTL_SECONDS,
    WARNING_SECONDS,
)
from depositarai.website_backend.session_status import (
    change_session,
    session_status,
)
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
    decode_session,
)
from depositarai.website_backend.sessions import encode_session as _encode
from depositarai.website_backend.stores import capture_store, session_store
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import queue_overview
from depositarai.website_backend.upstream import UpstreamError
from depositarai.website_backend.visitor_data import Operator
from tests.support import dataset_fixtures
from tests.support.private_files import private_text
from tests.support.session_cache_fixture import GenerationCacheFixture
from tests.support.web_support import (
    ORIGIN,
    SEARCH_PLAN,
    SETTINGS,
    FakeUpstream,
    plain_search,
)
from tests.trace.fixtures import NOTICE_VERSION

from .search_replies import full_search_reply


def previous_turn():
    reply = full_search_reply()
    search = reply.model_dump()["search"]
    search["alternatives"] = {"language": ["zho"]}
    current = PublicSearch.model_validate(search)
    search = current.model_dump(mode="json")
    card = search["cards"][0]
    # A new optional field requires a value in this fixture.
    assert set(search) == PublicSearch.model_fields.keys() - {"data_version"}
    assert set(card) == type(current.cards[0]).model_fields.keys()
    assert (
        set(card["resource_context"][0])
        == type(current.cards[0].resource_context[0]).model_fields.keys()
    )
    assert set(card["presentation"]) == (
        type(current.cards[0].presentation).model_fields.keys() - {"summary"}
    )
    data = _turn_response_data(
        reply, reply.model_dump(), {TURN_CONTRACT_HEADER: "35"}
    )
    public = browser_turn(
        {
            "version": 1,
            "result": data,
            "context_used": {
                "reference_date": "2026-01-01",
                "timezone": "Asia/Taipei",
            },
        },
        SETTINGS.key_file,
    )
    # The website may ignore new fields that the older API reader rejects.
    assert data["search"]["cards"] == public["result"]["search"]["cards"]
    return public


class SessionSchemaTests(unittest.TestCase):
    def test_public_suggestions_and_invalid_counts(self):
        group = {"formats": {"include": ["CSV"]}}
        suggestion = {"group": "formats_include", "count": 6}
        reply = TurnResponse.model_validate(
            {
                "status": "ok",
                "message": "Example",
                "state": {"topic": "氣候", **group},
                "revision": "b" * 40,
                "plan": SEARCH_PLAN,
                "search": {
                    **plain_search().model_dump(),
                    "parsed_conditions": group,
                    "applied_conditions": group,
                    "filter_scope": "index_prefilter",
                    "filter_suggestions": [suggestion],
                },
            }
        )
        search = reply.model_dump()["search"]
        public = PublicSearch.model_validate(search).model_dump()
        self.assertEqual([suggestion], public["filter_suggestions"])
        for invalid in (
            [{**suggestion, "count": 0}],
            [{**suggestion, "group": "formats_exclude"}],
            [suggestion, suggestion],
            [{**suggestion, "count": 10001}],
            [{**suggestion, "group": "all"}, suggestion],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                TurnResponse.model_validate(
                    {
                        **reply.model_dump(),
                        "search": {**search, "filter_suggestions": invalid},
                    }
                )

    def test_the_size_limit_counts_bytes(self):
        session = Session(1, message="水" * 512)
        size = len(_encode(session))
        self.assertGreater(size, 3 * 512)
        for limit in (size, size - 1):
            with (
                self.subTest(limit=limit),
                mock.patch.object(sessions, "MAX_SESSION_STATE_BYTES", limit),
                nullcontext()
                if limit == size
                else self.assertRaisesRegex(ValueError, "its reserved size"),
            ):
                _encode(session)

    def test_everything_the_next_turn_needs_survives_a_stored_record(self):
        first = "00000000-0000-0000-0000-000000000001"
        second = "00000000-0000-0000-0000-000000000002"
        box = "bbox:121.5000000,25.0000000,121.6000000,25.1000000"
        states = (
            # The words of the planner stay what the user searched for.
            SearchState(topic="Keep", formats={"exclude": ["TIFF"]}),
            SearchState(topic="ＣＬＥＡＲ", language={"include": ["英文"]}),
            SearchState(
                topic="公車站牌",
                place_anchor={"key": "near:67000360", "source": "turn"},
            ),
            SearchState(browse=True).with_place("region:北部", source=None),
            SearchState(browse=True).with_place("region:北部", source="map"),
            SearchState(browse=True).with_place(box, source=None),
        )
        for state in states:
            with self.subTest(state=state):
                saved = Session(
                    0,
                    owner="a" * 64,
                    state=state,
                    retrieval_text=RetrievalText(
                        query="河川水質", search_words="溪流"
                    ),
                    version=3,
                    has_previous_results=True,
                    previous_dataset_ids=(first, second),
                    focused_dataset_id=second,
                    record_question="這份檔案有多大？",
                    message="找河川水質，不要 PDF",
                    overview=OverviewRequest(
                        query="河川水質",
                        catalog_manifest_sha256="b" * 64,
                        dataset_ids=[first],
                        confirmed_sources=[1],
                    ),
                    overview_version=3,
                    snapshot_id="1" * 32,
                )
                self.assertEqual(saved, decode_session(_encode(saved)))

    def test_history_is_bounded_by_count_and_encoded_bytes(self):
        session = Session(0)
        for n in range(1, 8):
            session.advance_turn()
            session.state = SearchState(topic=f"{n}" + "水" * 200)
            session.message = "Only the current message"
            session.retrieval_text = RetrievalText(query=session.state.topic)
            session.remember_search()
        raw = _encode(session)
        self.assertEqual([3, 4, 5, 6, 7], [s.version for s in session.history])
        self.assertEqual(session, decode_session(raw))
        for search in json.loads(raw)["history"]:
            self.assertEqual(
                {"version", "state", "retrieval_text"}, search.keys()
            )
        with mock.patch.object(
            sessions, "MAX_SESSION_STATE_BYTES", len(raw) - 1
        ):
            trimmed = decode_session(_encode(session))
        self.assertEqual([4, 5, 6, 7], [s.version for s in trimmed.history])
        self.assertEqual(session, trimmed)
        self.assertEqual(7, trimmed.version)
        with self.assertRaises(SessionError):
            trimmed.saved_search(3)

    def test_only_topics_from_saved_searches_go_to_the_planner(self):
        session = Session(1)
        for version, topic in enumerate(
            ("bus", "bird", "bus", "公車", "河" * 300, "cycle"), 1
        ):
            session.version = version
            session.state = SearchState(topic=topic)
            session.remember_search()
        self.assertEqual(
            ["河" * 128, "公車", "bus", "bird"],
            session.previous_turn()["earlier_topics"],
        )
        self.assertEqual(3, session.earlier_searches()[2].version)
        # Other filters for the same topic are no other choice.
        session.state = SearchState(
            topic="cycle", formats={"include": ["CSV"]}
        )
        self.assertEqual(4, len(session.earlier_searches()))
        session.history = ()
        turn = TurnRequest(
            query="What is it?", state=session.state, **session.previous_turn()
        )
        self.assertNotIn("earlier_topics", turn.model_dump())

    def test_repeat_replaces_the_saved_search_and_deletion_stops_history(self):
        session = Session(0, state=SearchState(topic="rain"))
        for _ in range(2):
            session.advance_turn()
            session.remember_search()
        self.assertEqual([2], [item.version for item in session.history])
        session.deletion_status = "deleted"
        session.advance_turn()
        session.state = SearchState(topic="wind")
        session.remember_search()
        self.assertEqual([2], [item.version for item in session.history])

    def test_only_the_latest_filters_for_an_earlier_topic_are_offered(self):
        session = Session(0)
        for state in (
            SearchState(topic="rain"),
            SearchState(topic="rain", formats={"include": ["CSV"]}),
            SearchState(topic="wind"),
        ):
            session.advance_turn()
            session.state = state
            session.remember_search()
        self.assertEqual([2], [s.version for s in session.earlier_searches()])

    def test_a_message_can_return_to_each_other_saved_search(self):
        """The filters tell two searches for the topic on the page apart."""
        first = SearchState(topic="rain")
        csv = SearchState(topic="rain", formats={"include": ["CSV"]})
        wind = SearchState(topic="wind")
        session = Session(0)
        for state in (first, wind, csv, first, csv):
            session.advance_turn()
            session.state = state
            session.remember_search()
        turn = session.previous_turn()
        self.assertEqual([first, wind], turn["earlier_searches"])
        self.assertEqual(["wind"], turn["earlier_topics"])
        sent = TurnRequest(query="Go back", state=session.state, **turn)
        self.assertEqual([first, wind], sent.earlier_searches)

    def test_a_search_that_was_listed_and_counted_is_sent_once(self):
        wind = SearchState(topic="wind")
        count = CountSelection(
            scope=wind,
            forms=["wind"],
            reference=False,
            quoted=[],
            basis="“wind”",
            lang=1,
        )
        session = Session(0)
        for state, selection in ((wind, None), (wind, count)):
            session.advance_turn()
            session.state = state
            session.remember_search(selection)
        self.assertEqual(2, len(session.history))
        session.state = SearchState(topic="rain")
        self.assertEqual([wind], session.previous_turn()["earlier_searches"])

    def test_long_topics_with_the_same_prefix_stay_distinct(self):
        from depositarai.api.conversation.turn.ask import read_list

        session = Session(1)
        prefix = "water " * 22
        for topic in (prefix + "Taipei", prefix + "Tainan", "rain"):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        topics = session.previous_turn()["earlier_topics"]
        reply = json.dumps({"list": topics[1], "words": "Taipei"})
        number = read_list(reply, "Taipei", "rain", topics)
        self.assertEqual(1, session.earlier_searches()[number - 1].version)
        self.assertIn("Taipei", topics[1])

    def test_tied_labels_cannot_replace_another_topic_or_the_page(self):
        prefix = "水" * 128
        suffix = "河" * 64
        unique = "rain" * 40
        session = Session(1)
        for topic in (unique, prefix + "甲" + suffix, prefix + "乙" + suffix):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        for page in (prefix, "水" * 61 + "..." + suffix):
            session.state = SearchState(topic=page)
            labels = session.previous_turn()["earlier_topics"]
            self.assertEqual(3, len(set(labels)))
            self.assertNotIn(page, labels)
            self.assertEqual(unique[:128], labels[-1])
            self.assertTrue(all(len(label) <= 128 for label in labels))

        session.advance_turn()
        session.state = SearchState(topic="all datasets")
        session.remember_search()
        session.state = SearchState(browse=True)
        labels = session.previous_turn()["earlier_topics"]
        self.assertNotIn("all datasets", labels)

    def test_a_version_prefix_can_also_be_a_saved_label(self):
        session = Session(0)
        prefix = "水" * 128
        suffix = "河" * 64
        for topic in (prefix + "甲" + suffix, prefix + "乙" + suffix):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        session.state = SearchState(topic=("1. " + prefix)[:128])
        labels = session.previous_turn()["earlier_topics"]
        self.assertEqual(labels[1], (".1. " + prefix)[:128])
        session.advance_turn()
        session.remember_search()
        session.state = SearchState(topic=(".1. " + prefix)[:128])
        labels = session.previous_turn()["earlier_topics"]
        self.assertEqual(3, len(set(labels)))
        self.assertNotIn(session.state.topic, labels)

    def test_memory_and_redis_keep_their_own_owner_formats(self):
        session = Session(0, owner="guest:" + "a" * 64)
        session.state = SearchState(topic="water")
        session.version = 1
        session.remember_search()
        raw = _encode(session)
        with self.assertRaises(SessionError):
            decode_session(raw)
        session.owner = "b" * 64
        self.assertEqual(
            session, decode_session(_encode(session, shared=True))
        )

    def test_extension_count_stays_out_of_schema_five(self):
        session = Session(0, version=1)
        before = _encode(session, shared=True)
        session.extensions = 1
        after = _encode(session, shared=True)
        self.assertEqual(before, after)
        self.assertEqual(5, json.loads(after)["schema_version"])
        self.assertEqual(1, decode_session(after).version)

    def test_an_older_record_has_no_history(self):
        session = Session(1, version=3, state=SearchState(topic="水"))
        old = json.loads(_encode(session))
        self.assertNotIn("history", old)
        saved = decode_session(json.dumps(old).encode())
        self.assertEqual((), saved.history)
        with self.assertRaises(SessionError):
            saved.saved_search(1)

    def test_a_record_of_another_version_asks_for_a_new_search(self):
        record = json.loads(_encode(Session(0)))
        without_text = {**record}
        del without_text["retrieval_text"]
        for changed in (
            {**record, "schema_version": 2},
            {**record, "pending": None},
            without_text,
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(SessionError) as caught:
                    decode_session(json.dumps(changed).encode())
                self.assertEqual(
                    (410, "session_expired"),
                    (caught.exception.status, caught.exception.code),
                )


def previous_release(attempt, state):
    # Version 5 from the previous writer, with a compressed turn.
    session = {
        "owner": None,
        "network": None,
        "schema_version": 5,
        "state": state,
        "retrieval_text": None,
        "version": 1,
        "has_previous_results": False,
        "previous_dataset_ids": [],
        "focused_dataset_id": None,
        "record_question": None,
        "message": None,
        "overview": None,
        "overview_version": None,
        "client": "3" * 32,
        "last_attempt": attempt,
        "snapshot_id": "1" * 32,
    }
    raw = json.dumps(session, separators=(",", ":")).encode()
    saved = {
        "revision": "a" * 40,
        "result": {
            "status": "degraded",
            "message": "Example",
            "state": SearchState.model_validate(state).model_dump(),
            "search": {
                **plain_search().model_dump(),
                "api_version": "1-draft",
            },
            "reason": "none",
            "timing_ms": {},
            "revision": "a" * 40,
            "notices": [],
        },
        "context_used": {
            "reference_date": "2026-01-02",
            "timezone": "Asia/Taipei",
        },
    }
    packed = zlib.compress(json.dumps(saved).encode())
    return raw, packed


def lose_reply(execute, script, *, after, error=RedisTimeoutError):
    """Lose one response, before or after the write."""
    lost = False

    async def command(*args):
        nonlocal lost
        if lost or args[:2] != ("EVAL", script):
            return await execute(*args)
        lost = True
        if after:
            await execute(*args)
        raise error

    return command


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
        return await _observe_website_turn(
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
        request.headers["X-Search-Turn"] = f"0:{attempt}"
        reply = await session_status(request, store, self.trace, Upstream())
        self.assertEqual(
            session.state.model_dump(), reply.data["result"]["state"]
        )
        again = await session_status(request, store, self.trace, Upstream())
        self.assertEqual(204, again.status_code)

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


async def receive_get(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> bytes:
    while True:
        count = int((await reader.readline())[1:])
        fields = []
        for _ in range(count):
            size = int((await reader.readline())[1:])
            fields.append((await reader.readexactly(size + 2))[:-2])
        if fields[0] == b"GET":
            return fields[1]
        if fields[0] not in (b"AUTH", b"CLIENT"):
            raise AssertionError("Unexpected Redis command")
        writer.write(b"+OK\r\n")
        await writer.drain()


class RedisCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_command_cannot_supply_the_next_reply(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        store.redis.connection_pool.max_connections = 1
        peers = asyncio.Queue()
        open_stream = asyncio.open_connection

        async def connect(**options):
            client, server = socket.socketpair()
            reader, writer = await open_stream(sock=client)
            # Unix sockets have no TCP_NODELAY option.
            self.enterContext(
                mock.patch.object(
                    writer.transport, "get_extra_info", return_value=None
                )
            )
            peer = await open_stream(sock=server)
            self.addCleanup(peer[1].close)
            peers.put_nowait(peer)
            return reader, writer

        first, second = map(store._key, ("a", "b"))
        with mock.patch.object(asyncio, "open_connection", connect):
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                pending = tasks.create_task(store._call("GET", first))
                reader, writer = await peers.get()
                self.assertEqual(
                    first.encode(), await receive_get(reader, writer)
                )
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                # A's reply is still held. Its socket must already be closed.
                self.assertEqual(b"", await reader.read())

                pending = tasks.create_task(store._call("GET", second))
                reader, writer = await peers.get()
                self.assertEqual(
                    second.encode(), await receive_get(reader, writer)
                )
                writer.write(b"$8\r\nrecord B\r\n")
                await writer.drain()
                self.assertEqual(b"record B", await pending)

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
            self.assertRaisesRegex(SessionError, "session_capacity"),
        ):
            await store.extend("a" * 43, None, 0)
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
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await session_status(request, store, trace, Upstream())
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
                self.assertRaisesRegex(SessionError, "session_expired"),
            ):
                await store.read("a" * 43, None)

    async def test_open_search_and_pending_overview_survive_an_update(self):
        # Exercise the turn and _record_turn with the fixture Upstream.
        # Keep the Redis session and the actual compressed _save_snapshot
        # argument together. Only the Redis transport is replaced here.
        path = Path(__file__).with_name("fixtures") / "previous_search.json"
        saved = json.loads(path.read_text())
        raw = json.dumps(saved["session"], ensure_ascii=False).encode()
        packed = base64.b64decode(saved["snapshot"], validate=True)
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        token = "a" * 43
        request = SimpleNamespace(
            headers=httpx.Headers(
                {
                    "Authorization": "Bearer " + token,
                    "X-Search-Turn": "0:" + "2" * 32,
                }
            ),
            scope={"state": {"owner": None}},
        )
        upstream = Upstream()
        with (
            mock.patch.object(
                store,
                "_script",
                return_value=[raw, None, None, 999999, 60000, b"0"],
            ),
            mock.patch.object(store, "_call", return_value=packed),
        ):
            response = await session_status(
                request, store, SearchTrace(SETTINGS, None), upstream
            )
            session = await store.read(token, None)
        wire = browser_turn(response.data, SETTINGS.key_file)
        self.assertEqual([1], wire["search_versions"])
        self.assertEqual(1, wire["version"])
        self.assertEqual("河川水質", wire["result"]["state"]["topic"])
        self.assertEqual(
            ["CSV"], wire["result"]["state"]["formats"]["include"]
        )
        (card,) = wire["result"]["search"]["cards"]
        self.assertEqual("河川水質", card["title"])
        self.assertEqual((card["dataset_id"],), session.previous_dataset_ids)
        self.assertEqual(session.state, session.saved_search(1).state)
        # A rollback reads the same fields, including the unspent request.
        self.assertEqual(saved["session"], json.loads(_encode(session)))
        reply = await queue_overview(
            session, 1, upstream, FairQueue(), mock.Mock(), mock.Mock()
        )
        self.assertEqual(200, reply.status_code)
        self.assertEqual("找河川水質 CSV", upstream.overviews[0]["query"])
        self.assertEqual(
            [card["dataset_id"]], upstream.overviews[0]["dataset_ids"]
        )
        self.assertFalse(session.can_overview(1))

    async def test_command_timeout_closes_connection_without_retry(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        pool = store.redis.connection_pool
        connection = pool.make_connection()
        with (
            mock.patch.object(pool, "get_connection", return_value=connection),
            mock.patch.object(pool, "release"),
            mock.patch.object(connection, "disconnect") as disconnect,
            mock.patch.object(
                store.redis,
                "_send_command_parse_response",
                side_effect=RedisTimeoutError,
            ) as command,
        ):
            with self.assertRaises(SessionError) as failure:
                await store._call("GET", "fixture")
            self.assertEqual(
                failure.exception.code, "session_store_unavailable"
            )
            command.assert_awaited_once()
            disconnect.assert_awaited_once()

    async def test_previous_release_session_and_saved_reply(self):
        attempt = "2" * 32
        raw, packed = previous_release(attempt, {"topic": "water"})
        store = RedisSessions("example.test", "fixture")
        self.addAsyncCleanup(store.close)
        request = SimpleNamespace(
            headers=httpx.Headers(
                {
                    "Authorization": "Bearer " + "a" * 43,
                    "X-Search-Turn": "0:" + attempt,
                }
            ),
            scope={"state": {"owner": None}},
        )
        with (
            mock.patch.object(
                store,
                "_script",
                return_value=[raw, None, None, 999999, 60000, b"0"],
            ),
            mock.patch.object(
                store,
                "_call",
                side_effect=[packed, packed, packed, None],
            ),
        ):
            response = await session_status(
                request, store, SearchTrace(SETTINGS, None), FakeUpstream()
            )
            lost = await session_status(
                request, store, SearchTrace(SETTINGS, None), FakeUpstream()
            )
        self.assertEqual({"status": "committed", "version": 1}, lost.data)
        self.assertEqual(SNAPSHOT_TTL_SECONDS, 600)
        wire = browser_turn(response.data, SETTINGS.key_file)
        self.assertEqual(wire["version"], 1)
        self.assertEqual(wire["result"]["state"]["topic"], "water")
        self.assertNotIn("api_version", wire["result"]["search"])
        self.assertEqual(wire["condition_editor"], wire["condition_tools"])

    async def test_disabled_trace_index_reports_capture_unavailable(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        with self.assertRaises(SessionError) as failure:
            _ = store.trace_allowance_index
        self.assertEqual(failure.exception.code, "capture_unavailable")

    async def test_missing_state_array_reports_store_unavailable(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        with mock.patch.object(store, "_script", return_value=None):
            with self.assertRaises(SessionError) as failure:
                await store._load_turn("fixture", None)
            self.assertEqual(
                failure.exception.code, "session_store_unavailable"
            )


class OverviewRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_only_restores_the_original_empty_slot(self):
        store = RedisSessions("example.test", "fixture")
        self.addAsyncCleanup(store.close)
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=["00000000-0000-4000-8000-000000000001"],
        )
        original = Session(0, version=1, overview=request, overview_version=1)
        empty = replace(original, overview=None)
        cases = (
            (empty, True),
            (original, False),
            (replace(empty, version=2, overview_version=2), False),
        )
        for latest, restore in cases:
            with (
                self.subTest(latest=latest, restore=restore),
                mock.patch.object(
                    store, "_load", return_value=(b"current", latest)
                ),
                mock.patch.object(store, "_update") as update,
            ):
                await store._restore_overview("key", "owner", original)
                if restore:
                    update.assert_awaited_once_with(
                        "key", b"current", original
                    )
                else:
                    update.assert_not_awaited()


class Upstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.entered, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.overviews = []
        self.catalog = "b" * 64
        self.results = _results()
        self.retrieval_text = None

    async def turn(
        self,
        payload,
        client=None,
        network=None,
        session=None,
        *,
        capture_replay=False,
    ):
        self.entered.set()
        await self.resume.wait()
        result = await super().turn(
            payload, client, network, session, capture_replay=capture_replay
        )
        if result.status != "ok":
            return result
        state = SearchState.model_validate(payload["state"])
        if "edit" in payload:
            request = ConditionEditRequest.model_validate(payload)
            plan = request.plan()
            return result.model_copy(
                update={
                    "state": plan.apply(state),
                    "search": self.results,
                    "plan": plan,
                    "retrieval_text": request.retrieval_text,
                }
            )
        if not state.topic:
            state.topic = "河川水質"
            state.time = SearchState.model_validate(
                {"time": {"start": "2020", "end": "2025"}}
            ).time
        if "CSV" in payload["query"]:
            state.formats = result.state.formats
        return result.model_copy(
            update={
                "state": state,
                "search": self.results,
                "retrieval_text": self.retrieval_text,
            }
        )

    async def overview(self, payload, **_options):
        self.overviews.append(payload)
        if self.catalog != payload["catalog_manifest_sha256"]:
            raise UpstreamError(503)
        return OverviewResponse(status="none", sentences=[], revision="b" * 40)


def _results():
    return plain_search().model_copy(
        update={
            "relevant_count": 1,
            "cards": [
                Card.model_validate(
                    {
                        **_card(dataset_fixtures.result(1, 1.0), 1),
                        "dataset_id": "00000000-0000-4000-8000-000000000001",
                        "condition_status": "not_checked",
                    }
                )
            ],
        }
    )


def _full_results():
    card = _results().cards[0].model_dump()
    cards = []
    for rank in range(1, 21):
        dataset_id = f"00000000-0000-4000-8000-{rank:012x}"
        cards.append(
            {
                **card,
                "rank": rank,
                "dataset_id": dataset_id,
                "url": f"https://example.test/dataset/{dataset_id}",
                "snippet": "河川測站監測資料。水位與水質定期更新。" * 103,
            }
        )
    return RetrievalResponse.model_validate(
        {
            **plain_search().model_dump(),
            "cards": cards,
            "candidate_count": 20,
            "relevant_count": 20,
            "ranking": "nvidia-rerank",
            "rerank_status": "applied",
        }
    )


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
        password = root / "password"
        password.write_text("f" * 64)
        password.chmod(0o600)
        allowance = root / "trace-allowance-key"
        allowance.write_text("a" * 64 + "\n")
        allowance.chmod(0o600)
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
        headers = {
            "Origin": ORIGIN,
            "X-Depositar-Edge-Key": "d" * 64,
            "X-Depositar-Subject": "a" * 64,
            "X-Depositar-Principal-Kind": "guest",
            "X-Depositar-Access-Mode": "anonymous",
            "X-Depositar-Turn-Limit": "10",
            "X-Depositar-Window-Seconds": "86400",
            "X-Depositar-Client-Network": "192.0.2.0/24",
        }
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
                    transport=transport, base_url=ORIGIN, headers=headers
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


class SharedSessionsFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store_class = RedisSessions
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.key_file = Path(directory.name) / "api-key"
        self.key_file.write_text("1" * 64)
        self.key_file.chmod(0o600)
        self.password = read_secret(
            Path(os.environ["DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE"])
        )
        self.a, self.upstream_a, self.store_a = self.website("a")
        self.b, self.upstream_b, self.store_b = self.website("b")

    def backend(
        self, *, password=None, trace_allowance_key=b"t" * 32, **limits
    ):
        store = self.store_class(
            os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            password if password is not None else self.password,
            port=int(os.getenv("DEPOSITAR_TEST_SESSION_REDIS_PORT", "6379")),
            trace_allowance_key=trace_allowance_key,
            **limits,
        )
        self.addAsyncCleanup(store.close)
        return store

    def website(self, revision, *, trace_root=None, **limits):
        upstream, store = Upstream(), self.backend(**limits)
        settings = replace(
            SETTINGS,
            revision=revision,
            key_file=self.key_file,
            session_redis_host=os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            session_redis_password_file=Path(
                os.environ["DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE"]
            ),
            trace_root=trace_root,
        )
        app = create_app(settings, upstream, store)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )
        self.addAsyncCleanup(client.aclose)
        return client, upstream, store

    async def start(self, client):
        response = await client.post("/api/session", json={})
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        self.addAsyncCleanup(self.store_a.clear, token, None, bool)
        return token

    @staticmethod
    def bearer(token):
        return {"Authorization": "Bearer " + token}

    async def turn(
        self,
        client,
        token,
        version,
        query="河川水質",
        *,
        attempt=None,
        protected=False,
    ):
        headers = self.bearer(token)
        if attempt is not None:
            prefix = "v2:" if protected else ""
            headers["X-Search-Turn"] = f"{prefix}{version}:{attempt}"
        return await client.post(
            "/api/turn",
            json={"query": query, "version": version},
            headers=headers,
        )

    async def reconcile(self, token, version=0, attempt="a" * 32):
        headers = {
            **self.bearer(token),
            "X-Search-Turn": f"{version}:{attempt}",
        }
        return await self.b.get("/api/session", headers=headers)

    async def edit(self, client, token, edit, attempt, version=1):
        return await client.post(
            "/api/turn",
            json={"version": version, "edit": edit},
            headers={
                **self.bearer(token),
                "X-Search-Turn": f"{version}:{attempt}",
            },
        )

    def assert_committed_without_reply(self, response, version=1):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(), {"status": "committed", "version": version}
        )

    def problem(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["error"]["code"], code)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_extension_is_read_only_above_half_capacity(self):
        store = self.backend(capacity=4)
        token = await self.open_owned(store)
        key, redis = store._key(token), store.redis
        async with store.turn(token, 0, "owner:a") as active:
            active.advance_turn()
        async with store.turn(token, 1, "owner:a", attempt="a" * 32):
            pass
        await store.save_feedback(token, active, Feedback(1, None, "helpful"))
        second = await self.open_owned(store, owner="owner:b")
        third = await self.open_owned(store, owner="owner:c")
        indexes = list(store._indexes(active))
        deadline = active.expires_at_ms - (store.ttl - 60) * 1000
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            await redis.pexpireat(key + suffix, deadline)
        for index in indexes:
            await redis.zadd(index, {key: deadline})

        async def snapshot():
            return await redis.eval(
                """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local values = {}
local function expiry(key)
    local left = redis.call('PTTL', key)
    return left < 0 and left or ms + left
end
for i, key in ipairs(KEYS) do
    values[i] = {redis.call('GET', key), expiry(key)}
end
for i = 1, #ARGV do
    local index = ARGV[i]
    values[#values + 1] = {
        redis.call('ZSCORE', index, KEYS[1]),
        redis.call('ZCARD', index), expiry(index)
    }
end
return values
""",
                5,
                key,
                key + ":cache-generation",
                key + ":turn",
                key + ":attempts",
                key + ":feedback",
                *indexes,
            )

        before = await snapshot()
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await store.extend(token, "owner:a", 0)
        self.assertEqual(before, await snapshot())
        await redis.zadd(indexes[0], {store._key(third): 1})
        result = await store.extend(token, "owner:a", 0)
        self.assertEqual(1, result.extensions)
        self.assertEqual(3, await redis.zcard(indexes[0]))
        self.assertIsNotNone(await store.read(second, "owner:b"))

    async def test_two_workers_extend_only_the_live_search_and_its_fences(
        self,
    ):
        store = self.store_a
        token, session = await store.open("owner", network="network")
        self.addAsyncCleanup(store.clear, token, "owner", bool)
        key, redis = store._key(token), store.redis
        async with store.turn(token, 0, "owner") as active:
            active.advance_turn()
            active.state = SearchState(topic="水質")
            active.remember_search()
        async with store.turn(token, 1, "owner", attempt="a" * 32):
            pass
        await store.save_feedback(token, session, Feedback(1, None, "helpful"))
        old = session.expires_at_ms
        deadline = old - (store.ttl - 60) * 1000
        indexes = store._indexes(session)
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            await redis.pexpireat(key + suffix, deadline)
        for index in indexes:
            await redis.zadd(index, {key: deadline})
        reply = key + ":reply:help"
        await redis.set(reply, "reply", pxat=deadline)
        extended = await asyncio.gather(
            store.extend(token, "owner", 0),
            self.store_b.extend(token, "owner", 0),
        )
        for result in extended:
            self.assertEqual(1, result.extensions)
            self.assertEqual(old + 60000, result.expires_at_ms)
        count = key + ":extensions"
        self.assertEqual(b"1", await redis.get(count))
        self.assertAlmostEqual(
            await redis.pttl(key), await redis.pttl(count), delta=1000
        )
        for index in indexes:
            self.assertEqual(old + 60000, await redis.zscore(index, key))
            self.assertGreater(await redis.pttl(index), 1800000)
        self.assertLessEqual(await redis.pttl(reply), 60000)
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            self.assertGreater(await redis.pttl(key + suffix), 1800000)
        await store.clear(token, "owner", bool)
        self.assertIsNone(await redis.get(count))
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await self.store_b.extend(token, "owner", 0)

    async def test_update_timeout_recovers_the_same_turn_across_servers(self):
        redis = self.store_a.redis
        for after in (False, True):
            with self.subTest(after=after):
                token = await self.start(self.a)
                calls = len(self.upstream_a.calls)
                command = lose_reply(
                    redis.execute_command, redis_scripts.UPDATE, after=after
                )
                with mock.patch.object(redis, "execute_command", command):
                    response = await self.turn(
                        self.a, token, 0, attempt="a" * 32, protected=True
                    )
                recovered = await self.reconcile(token)
                self.assertEqual(200, recovered.status_code, recovered.text)
                self.assertEqual(1, recovered.json()["version"])
                self.assertIn("result", recovered.json())
                self.assertEqual(200, response.status_code, response.text)
                self.assertEqual(response.json(), recovered.json())
                self.assertEqual(calls + 1, len(self.upstream_a.calls))
                self.assertEqual([], self.upstream_b.calls)

    async def test_reload_with_skewed_website_clock(self):
        token = await self.start(self.a)
        reply = await self.turn(self.a, token, 0)
        self.assertEqual(200, reply.status_code)
        expiry = self.upstream_a.score_sessions[0].expires_at_ms
        for offset in (-3600, 3600):
            with (
                self.subTest(offset=offset),
                mock.patch("time.time", return_value=expiry / 1000 + offset),
            ):
                response = await self.b.get(
                    "/api/session", headers=self.bearer(token)
                )
                self.assertEqual(200, response.status_code)
                resume = response.json()["resume"]
                self.assertEqual(1, resume["version"])
                self.assertGreater(resume["expires_in"], 0)
                self.assertLessEqual(resume["expires_in"], self.store_b.ttl)
                session = await self.store_b.read(token, None)
                self.assertEqual(expiry, session.expires_at_ms)

    async def test_record_without_expiry_cannot_resume_or_run(self):
        token = await self.start(self.a)
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        key = self.store_a._key(token)
        redis = self.store_a.redis
        await redis.set(key, await redis.get(key))
        self.assertEqual(-1, await redis.pttl(key))
        response = await self.b.get("/api/session", headers=self.bearer(token))
        self.problem(response, 410, "session_expired")
        self.problem(await self.turn(self.b, token, 1), 410, "session_expired")
        self.assertEqual([], self.upstream_b.calls)

    async def test_public_trace_allowance_is_atomic_across_releases(self):
        network = "2001:db8:ce00::/48"
        store = self.store_a
        index = store.trace_allowance_index
        key = store._trace_digest("trace-visitor:" + network)
        self.addAsyncCleanup(store._call, "ZREM", index, key)
        claims = await asyncio.gather(
            store.claim_trace_slot(network),
            self.store_b.claim_trace_slot(network),
        )
        self.assertEqual(sorted(claims), [False, True])
        # Expire the synthetic member without waiting for the actual window.
        await store._call("ZADD", index, "XX", 0, key)
        self.assertTrue(await self.store_b.claim_trace_slot(network))

    async def test_public_allowance_survives_session_password_rotation(self):
        network = "2001:db8:ce01::/48"
        original = self.store_a
        new_password = self.backend(password="e" * 64)
        new_key = self.backend(trace_allowance_key=b"r" * 32)
        for store in (original, new_key):
            self.addAsyncCleanup(
                store._call,
                "ZREM",
                store.trace_allowance_index,
                store._trace_digest("trace-visitor:" + network),
            )
        self.assertTrue(await original.claim_trace_slot(network))
        # Both website servers share the Redis data despite having different
        # session password settings. Authentication is outside this assertion.
        with mock.patch.object(new_password, "_script", original._script):
            self.assertFalse(await new_password.claim_trace_slot(network))
        self.assertTrue(await new_key.claim_trace_slot(network))

    async def test_trace_consent_stays_local_and_ordinary_sessions_use_redis(
        self,
    ):
        client, _, _ = self.website(
            "trace", trace_root=Path("/tmp/trace-fixture")
        )
        ordinary = await self.start(client)
        self.assertEqual(
            (await self.turn(self.b, ordinary, 0)).status_code, 200
        )
        response = await client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION},
        )
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        self.assertTrue(response.json()["trace"]["enabled"])
        local = await self.turn(client, token, 0)
        self.assertEqual(local.status_code, 200, local.text)
        self.assertTrue(local.json()["trace"]["enabled"])
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 410)
        withdrawn = await client.patch(
            "/api/session",
            json={"capture": False},
            headers=self.bearer(token),
        )
        self.assertEqual(withdrawn.status_code, 200, withdrawn.text)
        self.assertFalse(withdrawn.json()["trace"]["enabled"])
        second = await self.turn(client, token, 1)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(second.json()["trace"]["enabled"])

    async def test_condition_id_survives_switch_using_the_committed_version(
        self,
    ):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(200, first.status_code, first.text)
        tools = first.json()["condition_editor"]
        reconciled = await self.reconcile(token)
        self.assertEqual(tools, reconciled.json()["condition_editor"])
        edit = {"op": "remove", "id": tools["ids"]["time"]}
        second = await self.b.post(
            "/api/turn",
            json={"version": 1, "edit": edit},
            headers=self.bearer(token),
        )
        self.assertEqual(200, second.status_code, second.text)
        self.assertEqual(
            {"op": "remove", "group": "time"},
            self.upstream_b.calls[-1]["edit"],
        )
        self.assertIsNone(second.json()["result"]["state"]["time"])
        stale = await self.a.post(
            "/api/turn",
            json={"version": 2, "edit": edit},
            headers=self.bearer(token),
        )
        self.problem(stale, 422, "invalid_condition_id")

    async def test_concurrent_edits_recover_only_the_winning_attempt(self):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0)
        condition_id = first.json()["condition_editor"]["ids"]["time"]
        winner, loser = "a" * 32, "b" * 32
        update = {
            "op": "update",
            "id": condition_id,
            "value": {"group": "time", "start_year": 2024, "end_year": 2024},
        }
        remove = {"op": "remove", "id": condition_id}
        self.upstream_a.entered.clear()
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.edit(self.a, token, update, winner))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            busy = await self.edit(self.b, token, remove, loser)
            self.problem(busy, 429, "session_busy")
        finally:
            self.upstream_a.resume.set()
            saved = await task
        self.assertEqual(200, saved.status_code, saved.text)
        self.problem(
            await self.edit(self.b, token, update, winner),
            409,
            "session_changed",
        )
        self.problem(
            await self.edit(self.b, token, remove, loser),
            409,
            "session_changed",
        )
        self.problem(
            await self.edit(self.b, token, remove, loser, version=2),
            422,
            "invalid_condition_id",
        )
        recovered = await self.reconcile(token, 1, winner)
        self.assertEqual(saved.json(), recovered.json())
        self.problem(
            await self.reconcile(token, 1, loser), 409, "session_changed"
        )
        self.assertEqual(2, len(self.upstream_a.calls))
        self.assertEqual([], self.upstream_b.calls)

    async def test_only_load_more_sends_the_first_search_across_servers(self):
        message = "河川水質 不要 PDF"
        years = {"group": "time", "start_year": 2021, "end_year": 2024}
        files = {"group": "formats_include", "mode": "any", "values": ["CSV"]}
        for edit, needs_id, sent in (
            ({"op": "repeat"}, False, message),
            ({"op": "update", "value": years}, True, None),
            ({"op": "remove"}, True, None),
            ({"op": "add", "value": files}, False, None),
        ):
            with self.subTest(op=edit["op"]):
                token = await self.start(self.a)
                first = await self.turn(self.a, token, 0, message)
                self.assertEqual(200, first.status_code, first.text)
                if needs_id:
                    ids = first.json()["condition_editor"]["ids"]
                    edit["id"] = ids["time"]
                reply = await self.edit(self.b, token, edit, "b" * 32)
                self.assertEqual(200, reply.status_code, reply.text)
                outgoing = self.upstream_b.calls[-1]
                self.assertEqual(edit["op"], outgoing["edit"]["op"])
                self.assertEqual(sent, outgoing.get("previous_message"))
                shown = [
                    card.dataset_id for card in self.upstream_a.results.cards
                ]
                self.assertEqual(
                    shown if sent else None,
                    outgoing.get("previous_dataset_ids"),
                )

    async def test_edit_reuses_text_across_servers_without_a_snapshot(
        self,
    ):
        token = await self.start(self.a)
        text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        self.upstream_a.retrieval_text = text
        first = await self.turn(self.a, token, 0)
        self.assertEqual(200, first.status_code, first.text)
        self.assertNotIn("retrieval_text", first.json()["result"])
        key = self.store_a._key(token)
        redis = self.store_a.redis
        record = json.loads(await redis.get(key))
        self.assertIsNone(record["snapshot_id"])
        remove = {
            "op": "remove",
            "id": first.json()["condition_editor"]["ids"]["time"],
        }
        reply = await self.edit(self.b, token, remove, "b" * 32)
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertEqual(
            text.model_dump(), self.upstream_b.calls[-1]["retrieval_text"]
        )
        self.assertIsNone(reply.json()["result"]["state"]["time"])
        cleared = await self.b.delete(
            "/api/session", headers=self.bearer(token)
        )
        self.assertEqual(200, cleared.status_code, cleared.text)
        self.assertIsNone(await redis.get(key))

    async def test_switch_rollback_and_replacing_the_old_server(self):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0)
        self.assertEqual(first.status_code, 200, first.text)
        second = await self.turn(self.b, token, 1, "只要 CSV")
        self.assertEqual(second.status_code, 200, second.text)
        state = second.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["time"], {"start": "2020", "end": "2025"})
        self.assertEqual(state["formats"]["include"], ["CSV"])

        self.upstream_a.status = "clarification_required"
        self.upstream_a.reason = "missing_topic"
        clarify = await self.turn(self.a, token, 2, "附近")
        self.assertEqual(clarify.status_code, 200, clarify.text)
        self.assertEqual(self.upstream_a.calls[-1]["state"], state)
        self.assertEqual(
            clarify.json()["result"]["state"]["formats"]["include"], ["CSV"]
        )
        self.assertEqual(clarify.json()["version"], 3)

        await self.a.aclose()
        await self.store_a.close()
        await self.b.aclose()
        await self.store_b.close()
        replacement, upstream, _ = self.website("replacement")
        reply = await self.turn(replacement, token, 3, "改查全台")
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["version"], 4)
        self.assertEqual(upstream.calls[-1]["state"], state)
        self.assertEqual(upstream.clients[-1], self.upstream_a.clients[-1])

    async def test_previous_results_cross_servers_without_a_reply_snapshot(
        self,
    ):
        token = await self.start(self.a)
        text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        self.upstream_a.retrieval_text = self.upstream_b.retrieval_text = text
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        self.upstream_b.results = plain_search()
        second = await self.turn(self.b, token, 1)
        self.assertEqual(200, second.status_code, second.text)
        self.assertEqual(
            text.model_dump(), self.upstream_b.calls[-1]["previous_search"]
        )
        self.assertEqual([], second.json()["result"]["search"]["cards"])
        self.assertEqual(200, (await self.turn(self.a, token, 2)).status_code)
        self.assertNotIn("previous_search", self.upstream_a.calls[-1])

    async def test_reconcile_reads_the_matching_commit_from_another_server(
        self,
    ):
        token = await self.start(self.a)
        attempt = "0:" + "a" * 32
        headers = {**self.bearer(token), "X-Search-Turn": attempt}
        absent = await self.b.get("/api/session", headers=headers)
        self.assertEqual(absent.status_code, 204, absent.text)

        committed = await self.a.post(
            "/api/turn",
            json={"query": "河川水質", "version": 0},
            headers=headers,
        )
        self.assertEqual(committed.status_code, 200, committed.text)
        version = committed.json()["result"]["search"]["data_version"]
        self.assertRegex(version, r"^data-[a-f0-9]{24}$")
        self.assertNotIn("X-BFF-Revision", committed.headers)
        state = await self.store_a.redis.get(self.store_a._key(token))
        self.assertNotIn(b'"result":', state)
        self.assertEqual(
            set(committed.json()),
            {
                "version",
                "result",
                "context_used",
                "trace",
                "interaction",
                "condition_editor",
                "condition_tools",
                "search_versions",
            },
        )
        recovered = await self.b.get("/api/session", headers=headers)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json(), committed.json())
        feedback = await self.b.post(
            "/api/interactions",
            json={
                "version": 1,
                "action": "helpful",
                "proof": committed.json()["interaction"]["answer"],
            },
            headers=self.bearer(token),
        )
        self.assertEqual(204, feedback.status_code, feedback.text)
        self.assertNotIn("X-BFF-Revision", recovered.headers)
        self.assertEqual(self.upstream_b.calls, [])
        mismatch = await self.b.get(
            "/api/session",
            headers={**headers, "X-Search-Turn": "0:" + "b" * 32},
        )
        self.problem(mismatch, 409, "session_changed")

    async def test_feedback_is_replaced_across_servers(self):
        token = await self.start(self.a)
        first = (await self.turn(self.a, token, 0)).raise_for_status().json()
        key = self.store_a._key(token) + ":feedback"

        async def vote(client, action):
            response = await client.post(
                "/api/interactions",
                json={
                    "version": first["version"],
                    "action": action,
                    "proof": first["interaction"]["answer"],
                },
                headers=self.bearer(token),
            )
            self.assertEqual(response.status_code, 204, response.text)

        await asyncio.gather(vote(self.a, "helpful"), vote(self.b, "helpful"))
        self.assertEqual(
            json.loads(await self.store_a.redis.get(key)), {"1:0": "helpful"}
        )
        await vote(self.b, "not_helpful")
        await vote(self.a, "not_helpful")
        self.assertEqual(
            json.loads(await self.store_b.redis.get(key)),
            {"1:0": "not_helpful"},
        )
        await self.store_a.clear(token, None, bool)
        self.assertIsNone(await self.store_b.redis.get(key))

    async def test_distress_is_read_once_across_workers_without_a_commit(self):
        self.upstream_a.status, self.upstream_a.reason = "rejected", "distress"
        self.upstream_a.log_without_question = True
        for protected in (False, True):
            token = await self.start(self.a)
            key = self.store_a._key(token)
            before = await self.store_a.redis.get(key)
            reply = await self.turn(
                self.a, token, 0, attempt="a" * 32, protected=protected
            )
            self.assertEqual(200, reply.status_code)
            self.assertEqual(before, await self.store_b.redis.get(key))
            self.assertEqual(
                204,
                (await self.reconcile(token, attempt="b" * 32)).status_code,
            )
            reads = await asyncio.gather(
                self.reconcile(token), self.reconcile(token)
            )
            self.assertEqual([200, 204], sorted(r.status_code for r in reads))
            saved = next(r for r in reads if r.status_code == 200)
            self.assertEqual(reply.json(), saved.json())
            self.assertNotIn("interaction", saved.json())

    async def test_failed_attempts_are_fenced_across_servers(self):
        token = await self.start(self.a)
        first, second, fresh = (digit * 32 for digit in "abc")
        key = self.store_a._key(token)
        absent = await self.reconcile(token, attempt=first)
        self.assertEqual(absent.status_code, 204)
        self.assertEqual(
            absent.headers["X-Search-Turn-Status"], "not_admitted"
        )
        self.upstream_a.error = UpstreamError(503)
        for attempt in (first, second):
            self.problem(
                await self.turn(
                    self.a, token, 0, attempt=attempt, protected=True
                ),
                503,
                "upstream_unavailable",
            )
        for attempt in (first, second):
            status = await self.reconcile(token, attempt=attempt)
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()["status"], "failed")
            repeated = await self.turn(
                self.b, token, 0, attempt=attempt, protected=True
            )
            self.problem(repeated, 409, "attempt_failed")
        self.assertEqual(len(self.upstream_a.calls), 2)
        self.assertEqual(self.upstream_b.calls, [])
        self.assertGreater(await self.store_b.redis.pttl(key + ":attempts"), 0)
        successful = await self.turn(
            self.b, token, 0, attempt=fresh, protected=True
        )
        self.assertEqual(successful.json()["version"], 1)
        self.assertIsNone(await self.store_a.redis.get(key + ":attempts"))

    async def test_full_site_keeps_state_after_snapshot_budget_fills(self):
        from depositarai.website_backend.redis_sessions import SNAPSHOT_QUEUE

        self.upstream_a.results = _full_results()
        self.assertGreaterEqual(SESSION_CAPACITY, 1000)
        first = await self.start(self.a)
        reply = await self.turn(self.a, first, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(len(reply.json()["result"]["search"]["cards"]), 20)
        self.assertGreaterEqual(len(reply.content), 125_000)
        self.assertLessEqual(len(reply.content), 133_000)
        for _ in range(SESSION_CAPACITY - 1):
            last = await self.start(self.a)
            reply = await self.turn(self.a, last, 0, attempt="a" * 32)
            self.assertEqual(reply.status_code, 200)

        redis = self.store_a.redis
        self.assertEqual(await redis.llen(SNAPSHOT_QUEUE), SNAPSHOT_CAPACITY)
        self.assert_committed_without_reply(await self.reconcile(first))
        saved = await self.reconcile(last)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), reply.json())
        refused = await self.b.post("/api/session", json={})
        self.problem(refused, 429, "session_capacity")

        followup = await self.turn(
            self.b, first, 1, "只要 CSV", attempt="b" * 32
        )
        self.assertEqual(followup.status_code, 200, followup.text)
        self.assertEqual(followup.json()["version"], 2)
        state = followup.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["formats"]["include"], ["CSV"])
        self.assertEqual(await redis.llen(SNAPSHOT_QUEUE), SNAPSHOT_CAPACITY)

    async def test_snapshot_expires_before_session_and_preserves_commit(self):
        token = await self.start(self.a)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.SNAPSHOT_TTL_SECONDS",
            1,
        ):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual((await self.reconcile(token)).json(), reply.json())
        await asyncio.sleep(1.05)
        self.assert_committed_without_reply(await self.reconcile(token))
        self.problem(
            await self.reconcile(token, attempt="b" * 32),
            409,
            "session_changed",
        )
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 200)

    async def test_oversized_snapshot_preserves_commit(self):
        token = await self.start(self.a)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.MAX_SNAPSHOT_BYTES", 1
        ):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assert_committed_without_reply(await self.reconcile(token))

    async def test_redis_snapshot_write_failure_preserves_commit(self):
        from redis.exceptions import ResponseError

        from depositarai.website_backend.redis_scripts import SAVE_SNAPSHOT

        token = await self.start(self.a)
        redis = self.store_a.redis
        execute = redis.execute_command

        async def fail_snapshot(*command):
            if command[:2] == ("EVAL", SAVE_SNAPSHOT):
                raise ResponseError("snapshot write refused")
            return await execute(*command)

        with mock.patch.object(redis, "execute_command", fail_snapshot):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assert_committed_without_reply(await self.reconcile(token))
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 200)

    async def test_maximum_width_fields_fit_the_state_budget(self):
        token = await self.start(self.a)
        key, redis = self.store_a._key(token), self.store_a.redis
        # Multibyte text, both condition groups and all overview IDs.
        word = "𠮷"
        extensions = [
            ".".join([chr(97 + index) * 16] * 3) for index in range(8)
        ]
        self.assertEqual(len(extensions[0]), MAX_EXTENSION_CHARS)
        session = Session(
            expires=0,
            owner="a" * 64,
            network="b" * 64,
            state=SearchState.model_validate(
                {
                    "topic": word * 256,
                    "publisher": {
                        "include": [word * 430],
                        "exclude": [word * 429 + "別"],
                    },
                    "unapplied_time": {
                        "calendar": "lunar",
                        "text": word * 128,
                    },
                    "formats": {
                        "mode": "all",
                        "include": list(FORMATS[:4]),
                        "exclude": list(FORMATS[-4:]),
                    },
                    "extensions": {
                        "mode": "all",
                        "include": extensions[:4],
                        "exclude": extensions[4:],
                    },
                }
            ),
            version=20,
            overview_version=20,
            overview=OverviewRequest(
                query=word * 512,
                submitted_query=word * 511 + "別",
                catalog_manifest_sha256="c" * 64,
                dataset_ids=[
                    f"00000000-0000-4000-8000-{index:012x}"
                    for index in range(MAX_OVERVIEW_DATASETS)
                ],
                confirmed_sources=[1, 2, 3, 4, 5],
            ),
            last_attempt="a" * 32,
            snapshot_id="b" * 32,
            retrieval_text=RetrievalText(
                query=word * 512,
                query_zh=word * 256,
                query_en=["a" * 128, "b" * 128, "c" * 128],
            ),
            previous_dataset_ids=tuple(
                f"00000000-0000-4000-8000-{index:012x}" for index in range(20)
            ),
            # No record question: asking one clears the longer overview.
            message=word * 512,
        )
        claim = "b" * 32
        await redis.set(key + ":turn", claim, ex=60)
        raw = await redis.get(key)
        self.assertEqual(
            1, await self.store_a._update(key, raw, session, claim)
        )

    async def test_reconcile_never_reports_an_inflight_turn_as_uncommitted(
        self,
    ):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.error = UpstreamError(429, charged=True)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            response = await self.reconcile(token, attempt=attempt)
            self.problem(response, 429, "busy")
        finally:
            self.upstream_a.resume.set()
            response = await task
        self.problem(response, 429, "busy")
        self.assertEqual("1", response.headers["X-Depositar-Turn-Charged"])
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual("failed", outcome.json()["status"])
        duplicate = await self.turn(
            self.b, token, 0, attempt=attempt, protected=True
        )
        self.problem(duplicate, 409, "attempt_failed")
        self.assertEqual([], self.upstream_b.calls)

    async def test_same_turn_commits_once_and_stale_version_cannot_run(self):
        token = await self.start(self.a)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.turn(self.a, token, 0))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            duplicate = await self.turn(self.b, token, 0)
            self.problem(duplicate, 429, "session_busy")
        finally:
            self.upstream_a.resume.set()
            result = await task
        self.assertEqual(result.status_code, 200, result.text)
        stale = await self.turn(self.b, token, 0)
        self.problem(stale, 409, "session_changed")
        self.assertEqual(self.upstream_b.calls, [])

    async def test_upstream_busy_does_not_exhaust_turn_attempts(self):
        token = await self.start(self.a)
        self.upstream_a.error = UpstreamError(429, 1)
        for index in range(64):
            response = await self.turn(
                self.a, token, 0, attempt=f"{index:032x}", protected=True
            )
            self.problem(response, 429, "busy")

        response = await self.turn(
            self.b, token, 0, attempt=f"{64:032x}", protected=True
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 1)

    async def test_full_attempt_history_allows_a_single_manual_submission(
        self,
    ):
        token = await self.start(self.a)
        self.upstream_a.error = UpstreamError(503)
        for index in range(64):
            response = await self.turn(
                self.a, token, 0, attempt=f"{index:032x}", protected=True
            )
            self.problem(response, 503, "upstream_unavailable")

        fresh = f"{64:032x}"
        response = await self.turn(
            self.b, token, 0, attempt=fresh, protected=True
        )
        self.problem(response, 409, "attempt_capacity")
        for protected in (True, False):
            response = await self.turn(
                self.b, token, 0, attempt=f"{0:032x}", protected=protected
            )
            self.problem(response, 409, "attempt_failed")
        self.assertEqual(self.upstream_b.calls, [])

        saved = await self.turn(self.b, token, 0, attempt=fresh)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["version"], 1)
        stale = await self.turn(self.a, token, 0, attempt=fresh)
        self.problem(stale, 409, "session_changed")

    async def test_batch_lookup_reads_a_matching_commit_from_another_server(
        self,
    ):
        token = await self.start(self.a)
        winner = "b" * 32
        saved = await self.turn(self.a, token, 0, attempt=winner)
        self.assertEqual(saved.status_code, 200, saved.text)
        candidates = [f"0:{c * 32}" for c in "abcd"]
        response = await self.b.get(
            "/api/session",
            headers={
                **self.bearer(token),
                "X-Search-Turn": ",".join(candidates),
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), saved.json())
        self.assertEqual(self.upstream_b.calls, [])

    async def test_busy_attempt_release_preserves_other_admissions(self):
        token = await self.start(self.a)
        failed, refused = "a" * 32, "b" * 32
        self.upstream_a.error = UpstreamError(503)
        self.problem(
            await self.turn(self.a, token, 0, attempt=failed, protected=True),
            503,
            "upstream_unavailable",
        )
        self.upstream_a.error = UpstreamError(429, 1)
        self.problem(
            await self.turn(self.a, token, 0, attempt=refused, protected=True),
            429,
            "busy",
        )
        response = await self.reconcile(token, attempt=refused)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(
            response.headers["X-Search-Turn-Status"], "not_admitted"
        )
        response = await self.reconcile(token, attempt=failed)
        self.assertEqual(response.json()["status"], "failed")

    async def test_busy_after_lease_loss_keeps_the_attempt_fenced(self):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.error = UpstreamError(429, 1)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            key = self.store_a._key(token) + ":turn"
            self.assertEqual(await self.store_a.redis.delete(key), 1)
        finally:
            self.upstream_a.resume.set()
            response = await task
        self.problem(response, 429, "busy")
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual(outcome.json()["status"], "failed")

    async def test_reset_fences_an_inflight_turn(self):
        token = await self.start(self.a)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.turn(self.a, token, 0))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            clear = await self.b.delete(
                "/api/session", headers=self.bearer(token)
            )
            self.assertEqual(clear.status_code, 200, clear.text)
        finally:
            self.upstream_a.resume.set()
            result = await task
        self.problem(result, 410, "session_expired")
        self.problem(await self.turn(self.b, token, 0), 410, "session_expired")

    async def test_two_servers_use_the_shared_session_identity_and_expiry(
        self,
    ):
        token = await self.start(self.a)
        other = await self.start(self.b)
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        self.assertEqual(200, (await self.turn(self.b, other, 0)).status_code)
        self.assertEqual(200, (await self.turn(self.b, token, 1)).status_code)
        scope = self.upstream_a.score_sessions[0]
        self.assertNotEqual(scope.key, self.upstream_b.score_sessions[0].key)
        self.assertEqual(scope, self.upstream_b.score_sessions[1])
        clear = await self.b.delete("/api/session", headers=self.bearer(token))
        self.assertEqual(200, clear.status_code, clear.text)
        self.problem(await self.turn(self.a, token, 2), 410, "session_expired")

    async def test_reset_changes_cache_generation_for_both_apis(self):
        fixture = GenerationCacheFixture(self, self.store_a, self.store_b)
        await fixture.check_reset()

    async def test_reset_revokes_session_at_redis_memory_limit(self):
        token = await self.start(self.a)
        redis = self.store_a.redis
        block_size = 1024 * 1024
        # Allocate inside Redis so the write request itself stays small.
        fill = """
return redis.call('SET', KEYS[1], string.rep('x', ARGV[1]), 'EX', 60)
"""
        headers = self.bearer(token)
        keys = []
        try:
            with self.assertRaises(OutOfMemoryError):
                for block in range(REDIS_MAX_MEMORY // block_size + 1):
                    key = f"{KEY_PREFIX}test-memory:{block}"
                    await redis.eval(fill, 1, key, block_size)
                    keys.append(key)
            response = await self.b.delete("/api/session", headers=headers)
        finally:
            if keys:
                await redis.delete(*keys)
        self.assertEqual(response.status_code, 200, response.text)
        response = await self.a.get("/api/session", headers=headers)
        self.problem(response, 410, "session_expired")

    async def test_reset_revokes_session_when_generation_advance_fails(self):
        redis = self.store_a.redis
        live_index = KEY_PREFIX + "live"
        live_before = await redis.zcard(live_index)
        token = await self.start(self.a)
        invalid_generation = KEY_PREFIX + "test-invalid-generation"
        await redis.set(invalid_generation, "invalid", ex=60)
        self.addAsyncCleanup(redis.execute_command, "DEL", invalid_generation)

        headers = self.bearer(token)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.CACHE_GENERATION",
            invalid_generation,
        ):
            response = await self.b.delete("/api/session", headers=headers)
        self.problem(response, 503, "session_store_unavailable")
        response = await self.a.get("/api/session", headers=headers)
        self.problem(response, 410, "session_expired")
        self.assertEqual(await redis.zcard(live_index), live_before)

    async def test_late_cache_write_stays_in_the_retired_generation(self):
        fixture = GenerationCacheFixture(self, self.store_a, self.store_b)
        await fixture.check_late_write()

    async def test_lost_lease_cannot_commit_over_a_new_claim(self):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.resume.clear()
        self.upstream_b.resume.clear()
        task_a = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
        key = self.store_a._key(token) + ":turn"
        self.assertEqual(await self.store_a.redis.delete(key), 1)
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual(outcome.json()["status"], "failed")
        self.problem(
            await asyncio.wait_for(
                self.turn(self.b, token, 0, attempt=attempt, protected=True),
                5,
            ),
            409,
            "attempt_failed",
        )
        task_b = asyncio.create_task(self.turn(self.b, token, 0))
        try:
            await asyncio.wait_for(self.upstream_b.entered.wait(), 5)
            self.upstream_a.resume.set()
            self.problem(await task_a, 409, "session_changed")
        finally:
            self.upstream_a.resume.set()
            self.upstream_b.resume.set()
            await asyncio.gather(task_a, task_b)
        self.assertEqual(task_b.result().json()["version"], 1)

    async def test_expiry_does_not_slide_and_releases_all_capacity(self):
        a, b = [
            self.backend(
                ttl=1, capacity=1, owner_capacity=1, network_capacity=1
            )
            for _ in range(2)
        ]
        token, _ = await a.open("owner:a", network="example", capture=False)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await b.read(token, "owner:b")
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await b.open("owner:b", network=None, capture=False)
        await asyncio.sleep(0.55)
        await b.read(token, "owner:a")
        await asyncio.sleep(0.65)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await b.read(token, "owner:a")
        next_token, _ = await b.open(
            "owner:a", network="example", capture=False
        )
        await a.clear(next_token, "owner:a", bool)

    async def session_keys(self, token):
        """Return the keys of a session that exist, and where it counts."""
        redis, key = self.store_a.redis, self.store_a._key(token)
        script = """
local held = {}
for _, suffix in ipairs(ARGV) do
    if redis.call('GET', KEYS[1] .. suffix) then
        held[#held + 1] = suffix
    end
end
-- The website may not list these indexes. This changes nothing, and answers
-- only if the index has the session.
for i = 2, #KEYS do
    if redis.call('ZADD', KEYS[i], 'XX', 'INCR', 0, KEYS[1]) then
        held[#held + 1] = KEYS[i]
    end
end
return held
"""
        indexes = [
            KEY_PREFIX + "live",
            KEY_PREFIX + "owner:" + self.store_a._identity("owner:a"),
            *(
                KEY_PREFIX + "network:" + self.store_a._digest("cap:" + name)
                for name in ("home", "phone")
            ),
        ]
        suffixes = ("", ":cache-generation", ":turn", ":attempts", ":feedback")
        held = await redis.eval(
            script, 1 + len(indexes), key, *indexes, *suffixes
        )
        return {name.decode() for name in held}

    async def open_owned(self, store, network="home", owner="owner:a"):
        token, _ = await store.open(owner, network=network)
        self.addAsyncCleanup(self.clear_owned, token, owner)
        return token

    async def clear_owned(self, token, owner):
        await self.store_a.clear(token, owner, bool)

    async def test_a_new_session_ends_the_oldest_idle_one_of_its_owner(self):
        a, b = self.store_a, self.store_b
        other = await self.open_owned(a, owner="owner:b")
        first = await self.open_owned(a)
        await a.save_feedback(
            first,
            await a.read(first, "owner:a"),
            Feedback(1, 1, "helpful"),
        )
        with self.assertRaisesRegex(SessionError, "attempt_failed"):
            for _ in range(2):
                async with a.turn(first, 0, "owner:a", attempt="1" * 32):
                    pass
        self.assertLessEqual(
            {"", ":cache-generation", ":attempts", ":feedback"},
            await self.session_keys(first),
        )
        second = await self.open_owned(b, network="phone")
        # Everything of the first session goes, also from its other network.
        third = await self.open_owned(b, network="phone")
        self.assertEqual(set(), await self.session_keys(first))
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await a.read(first, "owner:a")
        for token, owner in (
            (other, "owner:b"),
            (second, "owner:a"),
            (third, "owner:a"),
        ):
            self.assertEqual(0, (await a.read(token, owner)).version)

    async def test_a_new_session_never_ends_a_running_search(self):
        a, b = self.store_a, self.store_b
        first = await self.open_owned(a)
        async with a.turn(first, 0, "owner:a") as session:
            await self.open_owned(b)
            third = await self.open_owned(b)
            async with b.turn(third, 0, "owner:a"):
                with self.assertRaises(SessionError) as refused:
                    await self.open_owned(b)
                self.assertEqual(
                    (429, "session_busy"),
                    (refused.exception.status, refused.exception.code),
                )
            session.version += 1
        self.assertEqual(1, (await b.read(first, "owner:a")).version)
        self.assertEqual(0, (await b.read(third, "owner:a")).version)

    async def test_a_refused_session_leaves_the_earlier_ones(self):
        store = self.backend(network_capacity=2)
        own = []
        for _ in range(2):
            own.append(await self.open_owned(store))
            # Redis knows only the millisecond in which a session ends. Two
            # sessions with the same one have no order.
            await asyncio.sleep(0.002)
        for owner in ("owner:b", "owner:c"):
            await self.open_owned(store, network="phone", owner=owner)
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await self.open_owned(store, network="phone")
        for token in own:
            await store.read(token, "owner:a")
        # In a full network, the ended session makes the room for the new one.
        await self.open_owned(store)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.read(own[0], "owner:a")

    async def test_sessions_opened_at_once_keep_the_limit_of_the_owner(self):
        stores = [self.store_a, self.store_b] * 6
        tokens = await asyncio.gather(*map(self.open_owned, stores))
        found = [await self.session_keys(token) for token in tokens]
        self.assertEqual(2, sum(map(bool, found)), found)

    async def test_an_ended_session_takes_its_kept_reply_along(self):
        store, attempt = self.store_a, "a" * 32
        body = (await self.turn(self.a, await self.start(self.a), 0)).json()
        saved_reply = SavedReply(
            revision="a" * 40,
            result=body["result"],
            context_used=body["context_used"],
        )
        for ends in ("cleared", "replaced"):
            with self.subTest(ends):
                token = await self.open_owned(store)
                async with store.turn(
                    token, 0, "owner:a", attempt=attempt
                ) as session:
                    session.version = 1
                    session.last_attempt = attempt
                    session.saved_reply = saved_reply
                kept = store._snapshot_key(
                    store._key(token), session.snapshot_id
                )
                _, status, reply = await self.store_b.reconcile(
                    token, "owner:a", 0, [attempt]
                )
                self.assertEqual("committed", status)
                self.assertEqual(saved_reply, reply)
                if ends == "cleared":
                    await store.clear(token, "owner:a", bool)
                else:
                    for _ in range(2):
                        await self.open_owned(store)
                self.assertIsNone(await store.redis.get(kept))
                with self.assertRaisesRegex(SessionError, "session_expired"):
                    await store.reconcile(token, "owner:a", 0, [attempt])

    async def test_the_permissions_of_an_older_release_only_lose_the_help(
        self,
    ):
        # A rollback can restore the old list, without the right to ZRANGE.
        # ZREVRANGE takes the same arguments, and no release allows it.
        from redis.exceptions import NoPermissionError

        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.zrevrange("depositar:session:", 0, -1)
        older = redis_scripts.CREATE.replace("'ZRANGE'", "'ZREVRANGE'")
        self.assertNotEqual(redis_scripts.CREATE, older)
        with mock.patch.object(redis_scripts, "CREATE", older):
            own = [await self.open_owned(self.store_a) for _ in range(2)]
            with self.assertRaises(SessionError) as refused:
                await self.open_owned(self.store_a)
        self.assertEqual(
            (429, "session_capacity"),
            (refused.exception.status, refused.exception.code),
        )
        for token in own:
            self.assertEqual(
                0, (await self.store_b.read(token, "owner:a")).version
            )

    async def test_network_and_turn_limits_are_shared(self):
        a, b = [
            self.backend(network_capacity=1, max_turns=1) for _ in range(2)
        ]
        token, _ = await a.open("owner:a", network="example", capture=False)
        self.addAsyncCleanup(a.clear, token, "owner:a", bool)
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await b.open("owner:b", network="example", capture=False)
        await b.clear(token, "owner:b", bool)
        async with b.turn(token, 0, "owner:a") as session:
            session.version += 1
        with self.assertRaisesRegex(SessionError, "turn_limit"):
            async with a.turn(token, 1, "owner:a"):
                self.fail("an exhausted session acquired a new turn")

    async def test_acl_restricts_commands_and_keys(self):
        from redis.asyncio import Redis
        from redis.exceptions import AuthenticationError, NoPermissionError

        async with Redis(
            host=os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            port=int(os.getenv("DEPOSITAR_TEST_SESSION_REDIS_PORT", "6379")),
            protocol=2,
        ) as unauthenticated:
            with self.assertRaises(AuthenticationError):
                await unauthenticated.get("depositar:session:live")

        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.get("unrelated:quota")
        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.config_get("appendonly")

    async def test_the_website_can_list_the_sessions_of_one_visitor_only(
        self,
    ):
        from redis.exceptions import NoPermissionError

        store = self.store_a
        key = store._key(await self.open_owned(store))
        session = store._owned(await store.redis.get(key), "owner:a")
        live, owned, network = store._indexes(session)
        self.assertEqual(
            [key.encode()], await store.redis.zrange(owned, 0, -1)
        )
        script = "return redis.call('ZRANGE', KEYS[1], 0, -1)"
        for name in (live, network, key, redis_sessions.SNAPSHOT_QUEUE):
            with self.subTest(name=name):
                with self.assertRaises(NoPermissionError):
                    await store.redis.zrange(name, 0, -1)
                with self.assertRaisesRegex(ResponseError, "No permissions"):
                    await store.redis.eval(script, 1, name)

    async def test_overview_is_consumed_once_and_bound_to_its_turn_catalog(
        self,
    ):
        token = await self.start(self.a)
        result = await self.turn(self.a, token, 0)
        self.assertEqual(result.status_code, 200, result.text)
        stale = await self.b.post(
            "/api/overview", json={"version": 2}, headers=self.bearer(token)
        )
        self.problem(stale, 409, "overview_unavailable")
        self.upstream_b.catalog = "c" * 64
        for site, status, code in (
            (self.b, 503, "upstream_unavailable"),
            (self.a, 409, "overview_unavailable"),
        ):
            response = await site.post(
                "/api/overview",
                json={"version": 1},
                headers=self.bearer(token),
            )
            self.problem(response, status, code)
        self.assertEqual(self.upstream_a.overviews, [])
        self.assertEqual(
            self.upstream_b.overviews,
            [
                {
                    "query": "河川水質",
                    "catalog_manifest_sha256": "b" * 64,
                    "dataset_ids": ["00000000-0000-4000-8000-000000000001"],
                }
            ],
        )

    async def test_catalog_turn_retires_the_previous_overview(self):
        self.upstream_a.results.cards[0].condition_status = "match"
        for consume in (False, True):
            with self.subTest(consume=consume):
                token = await self.start(self.a)
                first = await self.turn(self.a, token, 0)
                self.assertEqual(200, first.status_code, first.text)
                if consume:
                    response = await self.b.post(
                        "/api/overview",
                        json={"version": 1},
                        headers=self.bearer(token),
                    )
                    self.assertEqual(200, response.status_code, response.text)
                    self.assertEqual(
                        [1], self.upstream_b.overviews[-1]["confirmed_sources"]
                    )

                state = (await self.store_a.read(token, None)).state
                followup = TurnResponse(
                    status="clarification_required",
                    reason="catalog_reference",
                    message="Which dataset do you mean?",
                    state=state,
                    revision="b" * 40,
                )
                with mock.patch.object(
                    self.upstream_b, "turn", return_value=followup
                ):
                    second = await self.turn(self.b, token, 1)
                self.assertEqual(200, second.status_code, second.text)
                saved = await self.store_a.read(token, None)
                self.assertEqual(2, saved.version)
                self.assertIsNone(saved.overview)
                self.assertIsNone(saved.overview_version)

    async def test_unknown_schema_and_store_failure_never_fall_back_to_ram(
        self,
    ):
        token = await self.start(self.a)
        key = self.store_a._key(token)
        raw = await self.store_a.redis.get(key)
        self.assertNotIn(token.encode(), raw)
        value = json.loads(raw)
        value["schema_version"] += 1
        await self.store_a.redis.set(key, json.dumps(value), keepttl=True)
        self.problem(await self.turn(self.b, token, 0), 410, "session_expired")
        self.assertEqual(self.upstream_b.calls, [])

        denied = self.backend(password="0" * 64)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_app(SETTINGS, self.upstream_b, denied)
            ),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )
        async with client as failed:
            self.problem(
                await self.turn(failed, token, 0),
                503,
                "session_store_unavailable",
            )
            self.problem(
                await failed.post("/api/session", json={}),
                503,
                "session_store_unavailable",
            )
        self.assertEqual(self.upstream_b.calls, [])
        cleared = await self.b.delete(
            "/api/session", headers=self.bearer(token)
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(await self.store_a.redis.get(key))


# web-sessions.sh restarts Redis between the next two classes.
def restart_checkpoint():
    return Path(os.environ["DEPOSITAR_TEST_SESSION_RESTART_FILE"])


class RestartCheckpointWriteTests(SharedSessionsFixture):
    async def test_write_restart_checkpoint(self):
        self.upstream_a.retrieval_text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        retired, _ = await self.store_a.open(None)
        self.assertTrue(await self.store_a.clear(retired, None, bool))
        token, session = await self.store_a.open(None)
        scope = self.store_a.score_session(session)
        response = await self.a.post(
            "/api/turn",
            json={"query": "河川水質 CSV", "version": 0},
            headers={**self.bearer(token), "X-Search-Turn": "0:" + "a" * 32},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.upstream_a.error = UpstreamError(503)
        failed = await self.turn(
            self.a, token, 1, attempt="c" * 32, protected=True
        )
        self.problem(failed, 503, "upstream_unavailable")
        restart_checkpoint().write_text(
            json.dumps({"token": token, "key": scope.key})
        )


class RestartCheckpointReadTests(SharedSessionsFixture):
    async def test_read_restart_checkpoint(self):
        data = json.loads(restart_checkpoint().read_text())
        token = data["token"]
        async with self.store_b.turn(token, 1, None) as session:
            scope = self.store_b.score_session(session)
            self.assertGreater(session.cache_generation, 0)
        self.assertEqual(data["key"], scope.key)
        fresh, new_session = await self.store_b.open(None)
        self.addAsyncCleanup(self.store_b.clear, fresh, None, bool)
        self.addAsyncCleanup(self.store_b.clear, token, None, bool)
        self.assertEqual(
            session.cache_generation, new_session.cache_generation
        )
        response = await self.b.get(
            "/api/session",
            headers={**self.bearer(token), "X-Search-Turn": "0:" + "a" * 32},
        )
        self.assertEqual(response.status_code, 200, response.text)
        version = response.json()["result"]["search"]["data_version"]
        self.assertRegex(version, r"^data-[a-f0-9]{24}$")
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertEqual(response.json()["version"], 1)
        state = response.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["formats"]["include"], ["CSV"])
        failed = await self.reconcile(token, version=1, attempt="c" * 32)
        self.assertEqual(failed.json()["status"], "failed")
        self.problem(
            await self.turn(
                self.b, token, 1, attempt="c" * 32, protected=True
            ),
            409,
            "attempt_failed",
        )
        tools = response.json()["condition_editor"]
        edit = {"op": "remove", "id": tools["ids"]["time"]}
        updated = await self.edit(self.b, token, edit, "b" * 32)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(
            ["river water quality"],
            self.upstream_b.calls[-1]["retrieval_text"]["query_en"],
        )
